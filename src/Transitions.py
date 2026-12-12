"""
Transitions: how a swapped tile changes from its old asset to its new one.

When TileSwapper puts a replacement in place, the new tile takes the slot
immediately and carries an ActiveTransition that keeps the old tile alive.
Until the transition ends, the strip draws the pair through it instead of
drawing the new tile directly. Then the old tile is released.

This module is the core: the Transition and ShaderTransition base classes,
the shared "tile transition" settings, choosing a transition for a swap, and
the lifecycle of a running one. Each transition type lives in its own
Transition<Name>.py module and is registered in TransitionTypes.py.

To add a transition: subclass Transition (or ShaderTransition) in a new
module, set NAME, implement draw() (or SHADER and draw_fallback()), and add
the class to TransitionTypes.py. It becomes selectable in settings.json
under "tile transition" -> "type".
"""

import logging
import random
from dataclasses import dataclass
from typing import ClassVar, Dict, List, Optional, Tuple, Type, cast

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter

from src import GLContext, GLDrawing, GLShaders, TileShaders
from src.Settings import get_settings, section_config
from src.Stopwatch import timed
from src.Tile import Tile

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "tile transition"  # the section in settings.json, shared by every transition type


def ease_in_out(t: float) -> float:
    """Smoothstep: slow start, slow finish. t and the result are 0..1."""
    t = min(1.0, max(0.0, t))
    return t * t * (3.0 - 2.0 * t)


def tile_rect(tile: Tile) -> QRectF:
    """The tile's on-strip rectangle, in the painter's (strip) coordinates."""
    return QRectF(tile.x, 0.0, tile.width, tile.height)


def draw_fade(painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
    """The new tile fading in over the old one: the fade transition, and the default shader fallback."""
    old.paint(painter)
    painter.save()
    painter.setOpacity(painter.opacity() * ease_in_out(progress))
    new.paint(painter)
    painter.restore()


# ----------------------------------------------------------------------
# Base classes
# ----------------------------------------------------------------------
class Transition:
    """
    One kind of transition. Instances are created per swap, so a transition
    may keep random per-swap state (e.g. a rotation) in __init__.
    """
    NAME: ClassVar[str] = ""
    # In single mode: True covers the whole screen, False only the new picture (see SingleScene)
    FULLSCREEN_IN_SINGLE: ClassVar[bool] = False

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        """
        Draw the pair at `progress` (0 = only the old tile, 1 = only the new
        one). Both tiles occupy the same rectangle (see tile_rect). Leave the
        painter's state as it was (use save/restore).
        """
        raise NotImplementedError

    def duration(self, seconds: float) -> float:
        """How long this transition runs, given the "seconds" setting. Override to run longer or shorter."""
        return seconds

    def prepare(self, width: int, height: int) -> None:
        """
        Called when the swap is requested (plan()), while the new tile loads:
        start slow set-up for a width x height rectangle here, on another
        thread, so the first frame doesn't wait for it. Optional: a transition
        that was never prepared still works.
        """

    def ready(self) -> bool:
        """False while prepare()'s work is still running: the transition then waits, showing the old tile."""
        return True

    def release(self) -> None:
        """Called once when the transition ends; free per-swap resources (e.g. GL textures) here."""


class ShaderTransition(Transition):
    """
    A transition computed by a GLSL fragment shader when painting on the
    OpenGL renderer, with a QPainter fallback (draw_fallback) everywhere else.

    The shader gets both tiles (drawn with their own tile shaders) as
    textures. SHADER is its GLSL file under src/shaders (e.g.
    "transition/mask.glsl"), which defines `vec4 shade(vec2 uv)`, returning
    the blended, premultiplied colour (see GLShaders for what comes before
    and after it). It comes after transition/inputs.glsl:

        vec2 uv;                    // 0..1 across the tile, (0, 0) at the top left
        uniform sampler2D old_tile; // unit 0; sample with tile_uv(uv)
        uniform sampler2D new_tile; // unit 1; sample with tile_uv(uv)
        uniform float progress;     // 0..1
        uniform vec2 size;          // tile size in device pixels
        vec2 tile_uv(vec2 uv);      // flips uv for the tile textures (rendered upside down by GL)

    Extra uniforms and textures (units 2+) come from set_uniforms() /
    extra_textures(). The "tile transition" -> "use shaders" setting turns
    the shader off, so draw_fallback is always used.
    """
    SHADER: ClassVar[str] = ""
    INPUTS: ClassVar[str] = "transition/inputs.glsl"

    @classmethod
    def program_spec(cls) -> GLShaders.ProgramSpec:
        return f"transition {cls.NAME}", (cls.INPUTS, cls.SHADER)

    def __init__(self):
        self._targets = None  # (old TileTarget, new TileTarget), made on the first GL draw

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        use_gl = transition_config().use_shaders and GLContext.is_gl_painter(painter)
        if not (use_gl and self._draw_gl(painter, old, new, progress)):
            self.draw_fallback(painter, old, new, progress)

    def draw_fallback(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        """The QPainter version, for the raster renderer. Defaults to a fade."""
        draw_fade(painter, old, new, progress)

    def set_uniforms(self, program, new: Tile, progress: float) -> None:
        """Set this transition's own uniforms, including samplers for units 2+ (the program is bound)."""

    def extra_textures(self, new: Tile) -> Tuple[int, ...]:
        """Texture ids for units 2, 3, ... Create them lazily here (the context is current)."""
        return ()

    def _draw_gl(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> bool:
        rect = tile_rect(new)
        state = GLDrawing.PaintState.of(painter, rect).snapped()
        if not state.visible():
            return True  # nothing to draw
        program = GLShaders.shader_program(*self.program_spec())
        if program is None:
            return False
        if self._targets is None:
            self._targets = (GLDrawing.TileTarget(), GLDrawing.TileTarget())
        old_target, new_target = self._targets

        def set_uniforms(p) -> None:
            size = old_target.size
            GLShaders.set_sampler(p, "old_tile", 0)
            GLShaders.set_sampler(p, "new_tile", 1)
            GLShaders.set_uniform(p, "progress", progress)
            GLShaders.set_uniform(p, "size", size.width(), size.height())
            self.set_uniforms(p, new, progress)

        with GLContext.native_painting(painter) as gl:
            old_target.render(gl, old.paint, rect, state.scale, key=TileShaders.paint_key(old))
            new_target.render(gl, new.paint, rect, state.scale, key=TileShaders.paint_key(new))
            extra = self.extra_textures(new)
            GLDrawing.draw_quad(gl, program, state, (old_target.texture_id, new_target.texture_id, *extra),
                                set_uniforms)
        return True

    def release(self) -> None:
        if self._targets is not None:
            for target in self._targets:
                target.release()
            self._targets = None


# ----------------------------------------------------------------------
# The registered types
# ----------------------------------------------------------------------
def transition_types() -> Dict[str, Type[Transition]]:
    """
    TransitionTypes.TRANSITIONS: every transition type by NAME. Imported here
    rather than at the top because each transition module imports this one
    for its base class.
    """
    from src.TransitionTypes import TRANSITIONS
    return TRANSITIONS


# ----------------------------------------------------------------------
# Settings shared by every transition (each type reads its own keys too)
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class TransitionConfig:
    type: str             # "random", "none", or a key of TRANSITIONS
    seconds: float        # >= 0; 0 = no transition
    use_shaders: bool = True  # False: shader transitions always use their QPainter fallback


@section_config
def transition_config() -> TransitionConfig:
    """Validated "tile transition" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    types = transition_types()
    kind = section.get("type")
    if kind not in ("random", "none") and kind not in types:
        logger.error("Setting \"%s.type\" must be \"random\", \"none\" or one of %s, got %r. Using \"random\".",
                     SETTINGS_SECTION, list(types), kind)
        kind = "random"
    return TransitionConfig(
        type=kind,
        seconds=max(0.0, section.get_number("seconds")),
        use_shaders=bool(section.get("use shaders", True)),
    )


def shader_programs() -> List[GLShaders.ProgramSpec]:
    """The programs of the shader transitions that can be picked, for precompiling."""
    cfg = transition_config()
    if not cfg.use_shaders or cfg.type == "none" or cfg.seconds <= 0:
        return []
    types = transition_types()
    kinds = types.values() if cfg.type == "random" else [types[cfg.type]]
    return [cls.program_spec() for cls in kinds if issubclass(cls, ShaderTransition)]


def plan(new: Tile, width: float, height: float, screen: Optional[Tuple[int, int]] = None) -> None:
    """
    Choose the transition for a replacement tile as soon as it's requested, and
    let it prepare for a width x height rectangle (the one it will draw in)
    while the tile loads. begin() then runs it. In single mode `screen` is the
    screen's size, which a FULLSCREEN_IN_SINGLE transition draws in instead.
    """
    effect = new_transition()
    if effect is not None:
        if screen is not None and effect.FULLSCREEN_IN_SINGLE:
            width, height = screen
        effect.prepare(max(1, int(width)), max(1, int(height)))
    new.planned_transition = effect


def new_transition() -> Optional[Transition]:
    """A transition for one swap, following the settings; None means swap instantly."""
    cfg = transition_config()
    types = transition_types()
    if cfg.type == "none" or cfg.seconds <= 0 or not types:
        return None
    cls = random.choice(list(types.values())) if cfg.type == "random" else types[cfg.type]
    return cls()


# ----------------------------------------------------------------------
# A transition in progress
# ----------------------------------------------------------------------
class ActiveTransition:
    """A running transition, attached to the new tile as `tile.transition`."""

    def __init__(self, effect: Transition, old: Tile, start: float, duration: float):
        self.effect = effect
        self.old = old
        self.start = start
        self.duration = duration
        self.progress = 0.0

    def update(self, now: float) -> bool:
        """Advance to `now`. Returns True once the transition has finished."""
        # The old tile has left the strip, so its animated shaders are ticked from here
        TileShaders.tick(self.old, now, centre_on_screen=True)
        if not self.effect.ready():
            self.start = now  # it starts once ready: its first frames aren't skipped
            self.progress = 0.0
            return False
        self.progress = 1.0 if self.duration <= 0 else min(1.0, max(0.0, (now - self.start) / self.duration))
        return self.progress >= 1.0

    def draw(self, painter: QPainter, new: Tile, slot: Optional[QRectF] = None) -> None:
        """
        Draw the pair in `slot`, the place they have on the strip now (None =
        the new tile's own rectangle). The effect always works in the new
        tile's rectangle, which is then squeezed or stretched onto the slot:
        effects prepare things for one size (a random mask, falling blocks),
        so the size they see must not change while the slot's does. The
        pictures themselves aren't distorted; SlotView makes up for it.
        """
        rect = tile_rect(new)
        if slot is None or _same_rect(slot, rect):
            # The old tile rides along with the new one as it scrolls
            self.old.x = new.x
            old = self.old if self.old.width == new.width else cast(Tile, SlotView(self.old, rect, rect))
            self._draw_effect(painter, old, new)
            return
        painter.save()
        painter.translate(slot.x(), 0.0)
        painter.scale(slot.width() / rect.width(), 1.0)
        painter.translate(-rect.x(), 0.0)
        self._draw_effect(painter, cast(Tile, SlotView(self.old, rect, slot)), cast(Tile, SlotView(new, rect, slot)))
        painter.restore()

    def _draw_effect(self, painter: QPainter, old: Tile, new: Tile) -> None:
        if self.effect.ready():
            self.effect.draw(painter, old, new, self.progress)
            return
        # Still preparing: the old tile stays as it is, in the new tile's rectangle
        painter.save()
        painter.setClipRect(tile_rect(new), Qt.ClipOperation.IntersectClip)
        old.paint(painter)
        painter.restore()


class SlotView:
    """
    A tile shown in a slot of another width than its own: during and after a
    swap within the aspect tolerance, while the slot goes from the old tile's
    width to the new one's. The picture is centred in the slot and keeps its
    shape: cropped when the slot is narrower, scaled up to cover it when it's wider.

    To a transition it looks like a tile with the rectangle `rect`, which the
    painter maps onto `slot`. Everything else is the tile's.
    """

    def __init__(self, tile: Tile, rect: QRectF, slot: QRectF):
        self._tile = tile
        self._rect = rect
        self._slot = slot

    def __getattr__(self, name: str):
        return getattr(self._tile, name)

    @property
    def x(self) -> float:
        return self._rect.x()

    @property
    def width(self) -> int:
        return round(self._rect.width())

    @property
    def right(self) -> float:
        return self._rect.right()

    def content_key(self) -> object:
        key = self._tile.content_key()
        return None if key is None else (key, self._slot.width())  # the crop changes with the slot

    def paint(self, painter: QPainter) -> None:
        tile, rect = self._tile, self._rect
        scale = max(1.0, self._slot.width() / max(1, tile.width))
        squeeze = self._slot.width() / rect.width()  # what the painter does to the width on the way to the slot
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        painter.translate(rect.center())
        painter.scale(scale / squeeze, scale)
        painter.translate(-tile.width / 2, -tile.height / 2)
        # At the origin: tiles round their position to whole pixels, which could leave a gap at an edge
        x, tile.x = tile.x, 0.0
        try:
            tile.paint(painter)
        finally:
            tile.x = x
            painter.restore()


def _same_rect(a: QRectF, b: QRectF) -> bool:
    return abs(a.left() - b.left()) < 0.01 and abs(a.right() - b.right()) < 0.01


def begin(new: Tile, old: Tile, now: float, keep_overlays: bool = True) -> None:
    """
    Make `new` replace `old` with a transition, or instantly if transitions
    are off. Takes ownership of `old`: it is released when the transition ends.
    Old's overlay shaders (e.g. a neon border) move to `new`, unless
    `keep_overlays` is False: then each tile keeps its own.
    """
    if keep_overlays:
        TileShaders.carry_overlays(old, new)
    finish(old)  # `old` may itself still be mid-transition
    # Chosen when the swap was requested (plan), or now
    effect, new.planned_transition = new.planned_transition or new_transition(), None
    if effect is None:
        _discard(old)
        return
    new.transition = ActiveTransition(effect, old, now, effect.duration(transition_config().seconds))


def finish(tile: Tile) -> None:
    """End the tile's transition, if any, and release the old tile it was holding."""
    active = tile.transition
    if active is not None:
        tile.transition = None
        active.effect.release()
        _discard(active.old)


def release(tile: Tile) -> None:
    """Discard a tile for good: end its transition, then free its shaders and call removed()."""
    finish(tile)
    _discard(tile)


def _discard(tile: Tile) -> None:
    with timed("discard tile", tile.describe):
        if tile.planned_transition is not None:  # a replacement dropped before it took over
            tile.planned_transition.release()
            tile.planned_transition = None
        TileShaders.release(tile)
        tile.removed()


def draw_tile(painter: QPainter, tile: Tile, slot: Optional[QRectF] = None) -> None:
    """
    Draw a tile in `slot`, its place on the strip (None = its own rectangle; see
    HorizontalStrip.slot_rect), through its transition if one is running. Its
    overlays go on top: TileShaders.draw_overlays.
    """
    if slot is not None and slot.width() < 1.0:
        return
    if tile.transition is not None:
        effect = tile.transition.effect.NAME
        with timed(f"{effect} transition", tile.describe):
            tile.transition.draw(painter, tile, slot)
        return
    with timed("draw tile", tile.describe):
        if slot is None or _same_rect(slot, tile_rect(tile)):
            tile.paint(painter)
        else:
            SlotView(tile, slot, slot).paint(painter)  # the transition is over, but the slot is still resizing
