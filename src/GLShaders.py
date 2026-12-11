"""
Shader programs for the effects: composed from the GLSL files in
src/shaders, compiled once per context, rebuilt when the files change, and
their uniforms set.

common/ holds the vertex shader and the start (header.glsl) and end
(main.glsl) of every fragment shader; tile/, overlay/, transition/ and global/
hold the effects, and focus/ the blur behind a zoomed tile. A fragment shader is header.glsl + the effect's files (its kind's
inputs.glsl, then its own file, which defines `vec4 shade(vec2 uv)`
returning a premultiplied colour) + main.glsl. main.glsl applies the
painter's opacity and clip, so a shader quad (GLDrawing.draw_quad) behaves
like any QPainter drawing.
"""

import logging
import os
import re
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PySide6.QtGui import QVector2D, QVector3D, QVector4D
from PySide6.QtOpenGL import QOpenGLShader, QOpenGLShaderProgram

from src.GLContext import ContextState, context_state
from src.Stopwatch import timed

logger = logging.getLogger(__name__)

# GLSL lives in src/shaders. Paths given to shader_program() are relative to it
# (an absolute path works too, e.g. a test's temporary file).
SHADER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders")
GLSL_VERSION = "#version 330"
# Every shader quad uses this vertex shader; fragment shaders are HEADER + the
# shader's own files + MAIN (which calls their `vec4 shade(vec2 uv)`).
VERTEX_FILE = "common/quad.vert"
HEADER_FILE = "common/header.glsl"
MAIN_FILE = "common/main.glsl"
# Each file in a composed shader gets this source-string number plus its index
# in `#line`, so driver errors can be mapped back to file:line (see _readable_log)
SOURCE_NUMBER_BASE = 100
RELOAD_SECONDS = 1.0  # how often a program checks whether its files changed


def uniform_location(program: QOpenGLShaderProgram, name: str) -> int:
    """program.uniformLocation(name), cached (the lookup is a string search in the driver)."""
    cache = context_state().uniforms
    key = (id(program), name)  # programs live in the cache as long as the context does
    location = cache.get(key)
    if location is None:
        location = cache[key] = program.uniformLocation(name)
    return location


# ----------------------------------------------------------------------
# Shader programs: composed from files, compiled once, rebuilt when edited
# ----------------------------------------------------------------------
ProgramSpec = Tuple[str, Tuple[str, ...]]  # (name, fragment files between HEADER_FILE and MAIN_FILE)


@dataclass
class CachedProgram:
    program: Optional[QOpenGLShaderProgram]  # None: never built successfully
    signature: tuple  # the files' (mtime, size) when last built (or tried)
    checked: float    # time.monotonic() of the last check for changes


def shader_path(name: str) -> str:
    return os.path.normpath(os.path.join(SHADER_DIR, name))


def _display_path(name: str) -> str:
    """How a shader file is named in log messages: relative to the repo when it's ours."""
    path = shader_path(name)
    repo = os.path.dirname(os.path.dirname(SHADER_DIR))
    if os.path.normcase(path).startswith(os.path.normcase(repo) + os.sep):
        path = os.path.relpath(path, repo)
    return path.replace("\\", "/")


def _signature(files: Tuple[str, ...]) -> tuple:
    result = []
    for name in files:
        try:
            info = os.stat(shader_path(name))
            result.append((info.st_mtime_ns, info.st_size))
        except OSError:
            result.append(None)
    return tuple(result)


def compose_source(files: Tuple[str, ...]) -> str:
    """
    One shader's source from several files, in order. The files' own #version
    lines (there for editors) are blanked and one goes first; each file starts
    with `#line 1 <SOURCE_NUMBER_BASE + index>`, so compile errors say which
    file and line they're from. Raises OSError for a missing file.
    """
    parts = [GLSL_VERSION]
    for index, name in enumerate(files):
        with open(shader_path(name), encoding="utf-8") as f:
            text = f.read()
        lines = ["" if line.lstrip().startswith("#version") else line for line in text.splitlines()]
        parts.append(f"#line 1 {SOURCE_NUMBER_BASE + index}")
        parts.extend(lines)
    return "\n".join(parts) + "\n"


# A source-string number and a line, in the formats drivers use:
# NVIDIA "101(12) : error", Mesa "101:12(5): error", AMD/Intel "ERROR: 101:12: ..."
_LOCATION = re.compile(r"(?<![\w.])(\d{3})(?:\((\d+)\)|:(\d+))")


def _readable_log(log: str, files: Tuple[str, ...]) -> str:
    """Replace source-string numbers in a compile log with file:line."""
    def replace(match: re.Match) -> str:
        index = int(match.group(1)) - SOURCE_NUMBER_BASE
        if not 0 <= index < len(files):
            return match.group(0)
        return f"{_display_path(files[index])}:{match.group(2) or match.group(3)}"
    return _LOCATION.sub(replace, log)


def _build(fragment_files: Tuple[str, ...]) -> Tuple[Optional[QOpenGLShaderProgram], str]:
    """Compile and link; returns (program, "") or (None, error message)."""
    vertex_files = (VERTEX_FILE,)
    fragment_files = (HEADER_FILE, *fragment_files, MAIN_FILE)
    try:
        vertex, fragment = compose_source(vertex_files), compose_source(fragment_files)
    except OSError as exc:
        return None, f"can't read {exc.filename}: {exc.strerror}"
    program = QOpenGLShaderProgram()
    if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vertex):
        return None, _readable_log(program.log(), vertex_files)
    if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fragment):
        return None, _readable_log(program.log(), fragment_files)
    if not program.link():
        return None, _readable_log(program.log(), fragment_files)
    return program, ""


def _drop_program(state: ContextState, program: Optional[QOpenGLShaderProgram]) -> None:
    """Forget a replaced program's uniform locations (a new program could reuse its id())."""
    if program is not None:
        stale = [key for key in state.uniforms if key[0] == id(program)]
        for key in stale:
            del state.uniforms[key]


def shader_program(name: str, files: Tuple[str, ...]) -> Optional[QOpenGLShaderProgram]:
    """
    The program for VERTEX_FILE and a fragment shader made of HEADER_FILE +
    `files` (paths under src/shaders; together they define
    `vec4 shade(vec2 uv)`) + MAIN_FILE. Built once per context and cached
    under `name`.

    Every RELOAD_SECONDS it checks whether any of its files changed and, if
    so, rebuilds. A rebuild that fails is logged and the previous program is
    kept, so a typo while editing doesn't knock the effect out. Returns None
    (logged once) when it has never built, so callers can fall back.
    """
    state = context_state()
    entry = state.programs.get(name)
    now = time.monotonic()
    if entry is not None and now - entry.checked < RELOAD_SECONDS:
        return entry.program
    all_files = (VERTEX_FILE, HEADER_FILE, *files, MAIN_FILE)
    signature = _signature(all_files)
    if entry is not None:
        entry.checked = now
        if signature == entry.signature:
            return entry.program

    with timed("compile shader", name):
        program, error = _build(tuple(files))
    if program is not None:
        if entry is not None:
            logger.info("Shader %r reloaded.", name)
            _drop_program(state, entry.program)
        state.programs[name] = CachedProgram(program, signature, now)
    elif entry is not None and entry.program is not None:
        logger.error("Shader %r failed to rebuild; keeping the previous version.\n%s", name, error)
        entry.signature = signature
    else:
        logger.error("Shader %r failed to build; using the QPainter fallback.\n%s", name, error)
        state.programs[name] = CachedProgram(None, signature, now)
    return state.programs[name].program


def precompile(specs: List[ProgramSpec]) -> int:
    """Build every program in `specs` now (call with the context current); returns how many built."""
    start = time.perf_counter()
    built = sum(shader_program(name, files) is not None for name, files in specs)
    logger.info("Compiled %d of %d shaders in %.0f ms.", built, len(specs), 1000 * (time.perf_counter() - start))
    return built


def set_uniform(program: QOpenGLShaderProgram, name: str, *values: float) -> None:
    """Set a float / vec2 / vec3 / vec4 uniform (PySide6's own overloads are ambiguous for plain numbers)."""
    location = uniform_location(program, name)
    if location < 0:
        return  # unused uniforms are compiled away; not an error
    if len(values) == 1:
        program.setUniformValue1f(location, float(values[0]))
    else:
        vector = (QVector2D, QVector3D, QVector4D)[len(values) - 2]
        program.setUniformValue(location, vector(*(float(v) for v in values)))


def set_sampler(program: QOpenGLShaderProgram, name: str, unit: int) -> None:
    """Point a sampler uniform at texture unit `unit` (also used for bool/int uniforms)."""
    location = uniform_location(program, name)
    if location >= 0:
        program.setUniformValue1i(location, int(unit))

