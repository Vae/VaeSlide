"""
The OpenGL context side of shader effects drawn in the middle of QPainter
painting: telling whether a painter draws through GL, stepping QPainter
aside for raw GL, per-context state, and deleting GL objects safely.

Everything GL works only while painting on the OpenGL renderer
(GLEndlessScrollWidget). Callers check is_gl_painter() first and fall back
to plain QPainter drawing otherwise (the raster renderer, the offscreen
test platform, a driver that fails to compile a shader).

GL objects must be deleted while their context is current, which isn't the
case when a transition ends or a tile is culled (that happens in the tick,
not while painting). So owners hand them to defer_delete(), and the widget
calls collect_garbage() at the start of every paintGL.

GLShaders builds the programs and GLDrawing draws with them.
"""

import contextlib
from typing import TYPE_CHECKING, Dict, Iterator, List, Optional, Tuple

import shiboken6
from PySide6.QtGui import QOpenGLContext, QOpenGLFunctions, QPaintEngine, QPainter
from PySide6.QtOpenGL import QOpenGLTexture, QOpenGLVertexArrayObject

if TYPE_CHECKING:
    from src.GLDrawing import TileTarget
    from src.GLShaders import CachedProgram


def is_gl_painter(painter: QPainter) -> bool:
    """True when `painter` draws through Qt's OpenGL paint engine with a current context."""
    engine = painter.paintEngine()
    return (engine is not None and engine.type() == QPaintEngine.Type.OpenGL2
            and QOpenGLContext.currentContext() is not None)



# ----------------------------------------------------------------------
# Per-context state: compiled programs, the empty VAO, deferred deletes
# ----------------------------------------------------------------------
class ContextState:
    """What is cached per GL context. GLShaders and GLDrawing fill it in."""

    def __init__(self, context: QOpenGLContext):
        self.context = context  # keeps the Python wrapper alive while we cache things for it
        self.programs: Dict[str, "CachedProgram"] = {}  # by name; see GLShaders.shader_program
        self.uniforms: Dict[Tuple[int, str], int] = {}  # (id(program), name) -> location
        self.vao: Optional[QOpenGLVertexArrayObject] = None
        self.clip_target: Optional["TileTarget"] = None  # reused for every clipped quad


# Keyed by the C++ context's address: PySide may hand out a new Python wrapper
# for the same context on each currentContext() call, so id() would not match.
_states: Dict[int, ContextState] = {}
_garbage: List[object] = []


def context_state() -> ContextState:
    """The state of the current context. Call with a context current."""
    context = QOpenGLContext.currentContext()
    key = shiboken6.getCppPointer(context)[0]
    state = _states.get(key)
    if state is None:
        state = _states[key] = ContextState(context)
        # Drop the programs (with the context current) before the context goes away
        context.aboutToBeDestroyed.connect(lambda: _forget_context(key))
    return state


def _forget_context(key: int) -> None:
    state = _states.pop(key, None)
    if state is not None:
        state.programs.clear()
        state.uniforms.clear()
        state.vao = None
        if state.clip_target is not None:
            state.clip_target.release()
    collect_garbage()


def defer_delete(*objects: object) -> None:
    """Keep GL objects alive until collect_garbage() runs with their context current."""
    _garbage.extend(o for o in objects if o is not None)


def collect_garbage() -> None:
    """Delete everything handed to defer_delete(). Call with the GL context current."""
    for obj in _garbage:
        if isinstance(obj, QOpenGLTexture):
            obj.destroy()
    _garbage.clear()  # dropping the last Python reference runs the C++ destructors


def pending_garbage() -> int:
    """How many objects are waiting for collect_garbage() (for tests)."""
    return len(_garbage)


@contextlib.contextmanager
def native_painting(painter: QPainter) -> Iterator[QOpenGLFunctions]:
    """
    Suspend QPainter so raw GL can run; yields the context's GL functions.
    QPainter restores its own state afterwards, but the GL state it doesn't
    track (bound textures, VAO) is ours to reset, which the helpers here do.
    """
    painter.beginNativePainting()
    try:
        yield QOpenGLContext.currentContext().functions()
    finally:
        painter.endNativePainting()
