"""
Tile shaders: GPU effects drawn over a tile, such as a hue rotation,
a shockwave or a slow pan and zoom. Effects over the whole screen are
global effects (GlobalEffects.py).

Each new tile rolls every enabled shader's "chance" (HorizontalStrip calls
assign()); a tile can get several, which run in order, each one reading
the previous one's output. Tiles draw through Tile.paint(), which comes
here: the tile is drawn into a texture with its own draw(), then each
shader runs over it. The last pass goes straight onto the screen (or into
a transition's texture), following the painter's transform, opacity and
clip, so shaded tiles look right inside every transition.

Overlay shaders (OverlayShader, e.g. the neon border) are the exception:
they don't change the tile's picture but draw over it. HorizontalStrip draws
them after all its tiles, with draw_overlays(), so transitions don't affect
them and neighbouring tiles don't cover them. They belong to the tile's
place on the strip: a swap hands them to the replacement.

Shaders only run on the OpenGL renderer. Everywhere else (the raster
renderer, the offscreen test platform, a shader that fails to compile, or
"tile shaders" -> "enabled": false) the tile is drawn plainly.

This module is the core: the TileShader, OneShotShader and OverlayShader base classes,
helpers for reading their settings, the shared "tile shaders" settings,
and the per-tile lifecycle. Each shader lives in its own TileShader<Name>.py
module and is registered in TileShaderTypes.py.

To add a shader: in a new module, subclass TileShader (or OneShotShader or
OverlayShader), set NAME, write its GLSL file in src/shaders/tile/ (or
overlay/) and name it in SHADER (it defines `vec4 shade(vec2 uv)` returning a premultiplied colour; see
tile/inputs.glsl), add a config dataclass with `enabled` and `chance` and a
read_config() for it, override tick()/active()/set_uniforms() as needed,
and add the class to TILE_SHADERS in TileShaderTypes.py. Its settings go
in "tile shaders" -> NAME.
"""

import logging
import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Dict, FrozenSet, List, Optional, Type

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter

from src import GLContext, GLDrawing, GLShaders
from src.Stopwatch import timed
from src.Settings import SettingsSection, get_settings, section_config

if TYPE_CHECKING:
    from src.Tile import Tile

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "tile shaders"  # this module's section in settings.json


# ----------------------------------------------------------------------
# Base class
# ----------------------------------------------------------------------
class TileShader:
    """
    One effect on one tile. Instances are made per tile, so they may keep
    random per-tile state and animation clocks.

    SHADER is its GLSL file under src/shaders (e.g. "tile/shockwave.glsl"),
    which defines `vec4 shade(vec2 uv)`. It comes after tile/inputs.glsl:

        vec2 uv;                // 0..1 across the tile, (0, 0) at the top left
        uniform sampler2D tile; // the tile so far (unit 0); sample with tile_uv(uv)
        uniform vec2 size;      // the texture's size in device pixels
    """
    NAME: ClassVar[str] = ""
    SHADER: ClassVar[str] = ""
    INPUTS: ClassVar[str] = "tile/inputs.glsl"
    SKIP_TILE_TYPES: ClassVar[FrozenSet[str]] = frozenset()  # Tile.TYPEs this shader is never given to

    @classmethod
    def program_spec(cls) -> GLShaders.ProgramSpec:
        return f"tile shader {cls.NAME}", (cls.INPUTS, cls.SHADER)

    def __init__(self, config: Any, rng: random.Random):
        self.config = config
        self._input = GLDrawing.TileTarget()  # what this shader reads: the tile, or the previous shader's output

    @classmethod
    def read_config(cls, section: SettingsSection) -> Any:
        """Validated settings from this shader's section; must have `enabled` and `chance`."""
        raise NotImplementedError

    def detail(self) -> float:
        """
        How much larger than on screen the shader needs its input, >= 1: the
        most it ever magnifies the picture. Keep it constant, because the tile's
        content is loaded at this size (see detail_scale).
        """
        return 1.0

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        """Once per frame. `now` is time.monotonic(); `centre_on_screen` is True once the tile's middle is in view."""

    def active(self) -> bool:
        """False while the shader has nothing to do (not started yet, or finished): the pass is skipped."""
        return True

    def set_uniforms(self, program, tile: "Tile") -> None:
        """Set this shader's own uniforms (the program is bound)."""

    def release(self) -> None:
        """The tile is gone: free the GL resources (deferred)."""
        self._input.release()


class OneShotShader(TileShader):
    """
    An effect that plays once: it starts when the tile appears (its centre
    is on screen and its image has loaded), runs for `config.seconds` with
    `t` going 0 -> 1, then is done and frees its texture. Its GLSL must end
    exactly on the plain tile at t = 1.

    With SHOWN_BEFORE_START, the effect is drawn at t = 0 until it starts,
    so the tile arrives already affected (e.g. Develop).
    """
    SHOWN_BEFORE_START: ClassVar[bool] = False

    def __init__(self, config: Any, rng: random.Random):
        super().__init__(config, rng)
        self.started: Optional[float] = None
        self.t = 0.0
        self.done = False

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        if self.done:
            return
        if self.started is None:
            if centre_on_screen and tile.is_ready():
                self.started = now
            return
        self.t = min(1.0, (now - self.started) / self.config.seconds)
        if self.t >= 1.0:
            self.done = True
            self.release()  # nothing more to draw; free the texture now

    def active(self) -> bool:
        return not self.done and (self.started is not None or self.SHOWN_BEFORE_START)

    def set_uniforms(self, program, tile: "Tile") -> None:
        GLShaders.set_uniform(program, "t", self.t)


class OverlayShader(TileShader):
    """
    An effect drawn over the tile instead of changing its picture. It covers
    the tile's slot (its place on the strip, see HorizontalStrip.slot_rect)
    plus margin() on every side, on top of the neighbouring tiles. When the
    tile swaps, the replacement takes it over (carry_overlays), so it keeps
    running over the transition and follows the slot as its width changes.

    Its GLSL comes after overlay/inputs.glsl and gets no tile texture:

        uniform vec2 size;    // the quad, in strip px
        uniform vec4 slot;    // the slot within the quad (x, y, w, h)
        uniform float pixel;  // the size of a device pixel, in strip px
    """
    INPUTS: ClassVar[str] = "overlay/inputs.glsl"

    def margin(self, tile: "Tile") -> float:
        """How far it draws outside the slot, in strip px."""
        return 0.0


# ----------------------------------------------------------------------
# Helpers for each shader's read_config()
# ----------------------------------------------------------------------
def read_chance(section: SettingsSection) -> float:
    """The "chance" key, 0..1."""
    return min(1.0, max(0.0, section.get_number("chance")))


def read_seconds(section: SettingsSection) -> float:
    """The "seconds" key, at least 0.1."""
    return max(0.1, section.get_number("seconds"))


def read_fraction(section: SettingsSection, key: str, lo: float, hi: float) -> float:
    """A number clamped to lo..hi."""
    return min(hi, max(lo, section.get_number(key)))


# ----------------------------------------------------------------------
# The registered shaders
# ----------------------------------------------------------------------
def tile_shader_types() -> Dict[str, Type[TileShader]]:
    """
    TileShaderTypes.TILE_SHADERS: every tile shader by NAME, in running
    order. Imported here rather than at the top because each shader module
    imports this one for its base class.
    """
    from src.TileShaderTypes import TILE_SHADERS
    return TILE_SHADERS


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class TileShadersConfig:
    enabled: bool              # master switch
    shaders: Dict[str, Any]    # NAME -> that shader's config (has .enabled and .chance)


@section_config
def shaders_config() -> TileShadersConfig:
    """Validated "tile shaders" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return TileShadersConfig(
        enabled=bool(section.get("enabled")),
        shaders={name: cls.read_config(section.section(name)) for name, cls in tile_shader_types().items()},
    )


# ----------------------------------------------------------------------
# Per-tile lifecycle, called by HorizontalStrip, Transitions and Tile.paint
# ----------------------------------------------------------------------
def assign(tile: "Tile", rng: Optional[random.Random] = None) -> None:
    """Give a new tile its shaders: each enabled one that doesn't skip its type, with its chance."""
    cfg = shaders_config()
    if not cfg.enabled:
        return
    rng = rng or random.Random()
    for name, cls in tile_shader_types().items():
        shader_cfg = cfg.shaders[name]
        if tile.TYPE in cls.SKIP_TILE_TYPES:
            continue
        if shader_cfg.enabled and rng.random() < shader_cfg.chance:
            tile.shaders.append(cls(shader_cfg, rng))


def shader_programs() -> List[GLShaders.ProgramSpec]:
    """The programs of the tile shaders that are switched on, for precompiling."""
    cfg = shaders_config()
    if not cfg.enabled:
        return []
    return [cls.program_spec() for name, cls in tile_shader_types().items() if cfg.shaders[name].enabled]


def tick(tile: "Tile", now: float, centre_on_screen: bool) -> None:
    for shader in tile.shaders:
        shader.tick(tile, now, centre_on_screen)


def release(tile: "Tile") -> None:
    """The tile is being discarded: free its shaders' GL resources."""
    for shader in tile.shaders:
        shader.release()


def carry_overlays(old: "Tile", new: "Tile") -> None:
    """
    `new` is replacing `old`: it takes over old's overlay shaders, in place of
    any it was given itself. So an overlay lasts as long as the tile's place on
    the strip, and "chance" stays the share of places that have it.
    """
    for shader in _overlays(new):
        shader.release()
    new.shaders = [s for s in new.shaders if not isinstance(s, OverlayShader)] + _overlays(old)
    old.shaders = [s for s in old.shaders if not isinstance(s, OverlayShader)]


def _overlays(tile: "Tile") -> List[OverlayShader]:
    return [s for s in tile.shaders if isinstance(s, OverlayShader)]


def _picture_shaders(tile: "Tile") -> List[TileShader]:
    """The active shaders that change the tile's picture: all but the overlays."""
    if not shaders_config().enabled:
        return []
    return [s for s in tile.shaders if s.active() and not isinstance(s, OverlayShader)]


def detail_scale(tile: "Tile") -> float:
    """How much larger than it's shown the tile should be loaded, for shaders that magnify it; 1.0 = no larger."""
    return math.prod(s.detail() for s in _picture_shaders(tile))


def paint_key(tile: "Tile") -> object:
    """Like Tile.content_key(), but for what tile.paint() draws: None while a shader is animating it."""
    return None if _picture_shaders(tile) else tile.content_key()


def draw(painter: QPainter, tile: "Tile") -> None:
    """Draw `tile` through its active shaders, or plainly when there are none or GL isn't available."""
    shaders = _picture_shaders(tile)
    if not shaders or not GLContext.is_gl_painter(painter) or not _draw_gl(painter, tile, shaders):
        tile.draw(painter)


def draw_overlays(painter: QPainter, tile: "Tile", slot: QRectF) -> None:
    """Draw the tile's overlay shaders around `slot`, in the painter's coordinates. Nothing without GL."""
    overlays = [s for s in _overlays(tile) if s.active()]
    if not overlays or not shaders_config().enabled or slot.isEmpty() or not GLContext.is_gl_painter(painter):
        return
    for shader in overlays:
        margin = shader.margin(tile)
        rect = slot.adjusted(-margin, -margin, margin, margin)
        state = GLDrawing.PaintState.of(painter, rect)
        program = GLShaders.shader_program(*shader.program_spec()) if state.visible() else None
        if program is None:
            continue

        def set_uniforms(p, shader=shader, margin=margin, rect=rect, state=state) -> None:
            GLShaders.set_uniform(p, "size", rect.width(), rect.height())
            GLShaders.set_uniform(p, "slot", margin, margin, slot.width(), slot.height())
            GLShaders.set_uniform(p, "pixel", 1.0 / state.scale)
            shader.set_uniforms(p, tile)

        with GLContext.native_painting(painter) as gl:
            GLDrawing.draw_quad(gl, program, state, (), set_uniforms)


def _draw_gl(painter: QPainter, tile: "Tile", shaders: list) -> bool:
    passes = []
    for shader in shaders:
        program = GLShaders.shader_program(*shader.program_spec())
        if program is not None:
            passes.append((shader, program))
    if not passes:
        return False
    rect = QRectF(tile.x, 0.0, tile.width, tile.height)
    state = GLDrawing.PaintState.of(painter, rect).snapped()
    if not state.visible():
        return True

    # Each input is as large as the passes from there on need it: a shader that magnifies reads a
    # larger one, and the ones after it work at the on-screen size again
    scales = [state.scale * math.prod(s.detail() for s, _ in passes[i:]) for i in range(len(passes))]

    def draw_at_origin(p: QPainter) -> None:
        # Tiles are at fractional positions, where drawing into a texture would blur them by part of a pixel
        x, tile.x = tile.x, 0.0
        try:
            tile.draw(p)
        finally:
            tile.x = x

    with GLContext.native_painting(painter) as gl:
        passes[0][0]._input.render(gl, draw_at_origin, QRectF(0.0, 0.0, tile.width, tile.height), scales[0],
                                   key=tile.content_key())
        for index, (shader, program) in enumerate(passes):
            source = shader._input

            def set_uniforms(p, shader=shader, source=source) -> None:
                size = source.size
                GLShaders.set_sampler(p, "tile", 0)
                GLShaders.set_uniform(p, "size", size.width(), size.height())
                shader.set_uniforms(p, tile)

            with timed("tile shader", shader.NAME):
                if index + 1 < len(passes):  # into the next shader's input
                    target = passes[index + 1][0]._input
                    with target.bound(gl, GLDrawing.texture_size(rect, scales[index + 1])):
                        GLDrawing.draw_quad(gl, program, target.offscreen_state(rect), (source.texture_id,),
                                            set_uniforms)
                else:  # the last pass goes where the painter is drawing
                    GLDrawing.draw_quad(gl, program, state, (source.texture_id,), set_uniforms)
    return True
