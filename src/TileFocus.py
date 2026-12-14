"""
Tile focus: left-clicking a tile zooms it to fill the screen it's on
(keeping its aspect ratio) over blurred, darkened layers, while every layer
eases to a stop and every other tile pauses. After "seconds" it zooms back
and everything carries on. Another left click ends it early.

TileFocus is the state of one focus. The widget (ScrollWidgetMixin) starts
it, advances it each frame, and paints it with paint_focus().
"""

import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, List, Optional, Tuple

import numpy as np
from PySide6.QtCore import QRect, QRectF, QSize
from PySide6.QtGui import QColor, QImage, QOpenGLFunctions, QPainter, QTransform
from PySide6.QtOpenGL import QOpenGLShaderProgram

from src import GLContext, GLDrawing, GLShaders, TileShaders, Transitions
from src.Settings import get_settings, section_config
from src.Tile import Tile
from src.Transitions import ease_in_out

if TYPE_CHECKING:
    from src.ScrollLayer import ScrollLayer

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "tile focus"


@dataclass(frozen=True)
class FocusConfig:
    enabled: bool
    seconds: float       # how long the zoomed tile stays, >= 0
    zoom_seconds: float  # how long zooming in (and back out) takes, >= 0
    blur: float          # blur radius on the layers behind, in px (0 = none)
    dim: float           # 0..1, how much the layers behind are darkened
    video_min_length: float = 10.0  # videos this long stay until played through; < 0 = never wait
    video_max_seconds: float = 300.0  # longest a video holds the zoom; <= 0 = no limit
    hold_max_seconds: float = 300.0  # longest a tile's holds_focus() keeps the zoom (a 3D maze); <= 0 = no limit


@section_config
def focus_config() -> FocusConfig:
    """Validated "tile focus" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return FocusConfig(
        enabled=bool(section.get("enabled", True)),
        seconds=max(0.0, section.get_number("seconds")),
        zoom_seconds=max(0.0, section.get_number("zoom seconds")),
        blur=max(0.0, section.get_number("blur")),
        dim=min(1.0, max(0.0, section.get_number("dim"))),
        video_min_length=section.get_number("video min length"),
        video_max_seconds=section.get_number("video max seconds"),
        hold_max_seconds=section.get_number("hold max seconds"),
    )


# ----------------------------------------------------------------------
# One focus
# ----------------------------------------------------------------------
class TileFocus:
    """
    A focused tile, from zooming in to zooming back out. `zoom` goes 0 -> 1
    over "zoom seconds", holds for "seconds" (longer for a long video that
    hasn't played through yet, or a tile whose holds_focus() says so, such as
    an unfinished 3D maze; see waiting_for_tile), then goes back to 0.
    """

    def __init__(self, tile: Tile, layer: "ScrollLayer", target: QRectF, config: Optional[FocusConfig] = None):
        self.tile = tile
        self.layer = layer
        self.config = config or focus_config()
        self.target = fit_rect(tile.width, tile.height, target)  # where the zoomed tile ends up
        self.zoom = 0.0
        self.leaving = False
        self._held = 0.0  # seconds spent fully zoomed in

    @property
    def amount(self) -> float:
        """The eased zoom, 0..1: how far the tile has moved and how blurred the layers are."""
        return ease_in_out(self.zoom)

    def leave(self) -> None:
        """Start zooming back out now."""
        self.leaving = True

    def advance(self, seconds: float) -> bool:
        """Advance by `seconds`; True once it has zoomed all the way back out."""
        if self.tile not in self.layer.layout.tiles:
            return True  # the tile went away (e.g. its layer was rebuilt)
        step = seconds / self.config.zoom_seconds if self.config.zoom_seconds > 0 else 1.0
        if not self.leaving:
            if self.zoom < 1.0:
                self.zoom = min(1.0, self.zoom + step)
            else:
                self._held += seconds
                if self._held >= self.config.seconds and not self.waiting_for_tile():
                    self.leaving = True
            return False
        self.zoom = max(0.0, self.zoom - step)
        return self.zoom <= 0.0

    def waiting_for_tile(self) -> bool:
        """True while the tile keeps the zoom past "seconds": waiting_for_playback(), or holds_focus()."""
        if self.waiting_for_playback():
            return True
        max_seconds = self.config.hold_max_seconds
        return self.tile.holds_focus() and not (0 < max_seconds <= self._held)

    def waiting_for_playback(self) -> bool:
        """
        True while the tile is a long video (at least "video min length") that
        hasn't played through once yet, for up to "video max seconds" zoomed in.
        """
        cfg = self.config
        if cfg.video_min_length < 0 or self.tile.played_through():
            return False
        length = self.tile.playback_length()
        if length <= 0 or length < cfg.video_min_length:
            return False  # no media, not loaded yet, or short
        return not (0 < cfg.video_max_seconds <= self._held)

    def source_rect(self) -> QRectF:
        """The tile's rectangle in its layer, in widget coordinates."""
        return QRectF(self.tile.x, self.layer.y, self.tile.width, self.tile.height)

    def current_rect(self) -> QRectF:
        """Where the tile is drawn now: between its own rectangle and the target."""
        return lerp_rect(self.source_rect(), self.target, self.amount)

    def draw_tile(self, painter: QPainter) -> None:
        """The tile at current_rect(), through its transition and shaders like anywhere else."""
        rect = self.current_rect()
        if self.tile.width <= 0 or self.tile.height <= 0:
            return
        painter.save()
        painter.translate(rect.x(), rect.y())
        painter.scale(rect.width() / self.tile.width, rect.height() / self.tile.height)
        painter.translate(-self.tile.x, 0.0)
        # The slot may have been caught mid-resize by the pause: ease to the tile's own rectangle
        own = Transitions.tile_rect(self.tile)
        slot = lerp_rect(self.layer.layout.slot_rect(self.tile), own, self.amount)
        Transitions.draw_tile(painter, self.tile, slot)
        TileShaders.draw_overlays(painter, self.tile, slot)
        painter.restore()


def lerp_rect(a: QRectF, b: QRectF, t: float) -> QRectF:
    """The rectangle `t` (0..1) of the way from `a` to `b`."""
    return QRectF(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t,
                  a.width() + (b.width() - a.width()) * t, a.height() + (b.height() - a.height()) * t)


def fit_rect(width: float, height: float, bounds: QRectF) -> QRectF:
    """The largest width x height rectangle (same aspect ratio) centred in `bounds`."""
    if width <= 0 or height <= 0:
        return QRectF(bounds)
    scale = min(bounds.width() / width, bounds.height() / height)
    w, h = width * scale, height * scale
    return QRectF(bounds.center().x() - w / 2, bounds.center().y() - h / 2, w, h)


# ----------------------------------------------------------------------
# The blurred backdrop
# ----------------------------------------------------------------------
class Backdrop:
    """
    A blurred copy of the layers, drawn over them as a tile is focused. It's
    made small (the blur hides the lost detail) and stretched back up, and
    only made again while the layers still move.

    On the OpenGL renderer that all happens on the GPU: the layers already
    painted this frame are copied from the screen, shrunk and blurred by
    shaders (src/shaders/focus/). Otherwise, the layers are painted again into
    a small image, blurred with numpy. That takes around 100 ms on large
    screens, far too slow for every frame of an animation.
    """
    TARGET_RADIUS = 4.0  # blur radius in the small image's pixels; the downscale follows from it

    def __init__(self):
        self.image: Optional[QImage] = None      # made on the CPU...
        self._on_gpu = False                     # ...or in _small[0]
        self._screen: List[GLDrawing.TileTarget] = []  # the copied layers, in parts (see _parts)
        self._small = (GLDrawing.TileTarget(), GLDrawing.TileTarget())

    @property
    def ready(self) -> bool:
        """True once update() has made a backdrop, until clear()."""
        return self._on_gpu or self.image is not None

    def clear(self) -> None:
        """Forget the backdrop, and free its GL resources (deferred)."""
        self.image = None
        self._on_gpu = False
        for target in (*self._screen, *self._small):
            target.release()
        self._screen = []

    def update(self, painter: QPainter, rect: QRectF, blur: float, paint_layers: Callable[[QPainter], None]) -> None:
        """
        Make the backdrop for `rect`, the whole widget, with a blur radius of
        `blur` px, > 0. `painter` is the widget's, and must have just painted the
        layers: the GPU version copies them from the screen.
        """
        # No larger than a texture can be, either: that matters for a small blur on several monitors
        scale = min(1.0, self.TARGET_RADIUS / blur, GLDrawing.MAX_TARGET_SIZE / max(rect.width(), rect.height()))
        size = QSize(max(1, round(rect.width() * scale)), max(1, round(rect.height() * scale)))
        radius = max(1, round(blur * scale))
        self._on_gpu = GLContext.is_gl_painter(painter) and self._update_gl(painter, rect, size, radius)
        self.image = None if self._on_gpu else self._render(rect, size, radius, paint_layers)

    @staticmethod
    def _render(rect: QRectF, size: QSize, radius: int, paint_layers: Callable[[QPainter], None]) -> QImage:
        """The CPU version."""
        image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor("black"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(size.width() / rect.width(), size.height() / rect.height())
        paint_layers(painter)
        painter.end()
        return box_blur(image, radius)

    def _update_gl(self, painter: QPainter, rect: QRectF, size: QSize, radius: int) -> bool:
        """The GPU version, into _small[0]. False if a shader doesn't build."""
        shrink, blur, stretch = (GLShaders.shader_program(*spec) for spec in BACKDROP_PROGRAMS)
        if shrink is None or blur is None or stretch is None:
            return False
        state = GLDrawing.PaintState.of(painter, rect)
        parts = _parts(state.target)
        while len(self._screen) < len(parts):
            self._screen.append(GLDrawing.TileTarget())
        # Small pixels per screen pixel
        sx, sy = size.width() / state.target.width(), size.height() / state.target.height()
        sigma = math.sqrt(radius * (radius + 1))  # as wide as box_blur's three passes
        whole = QRectF(0, 0, size.width(), size.height())
        first, second = self._small

        with GLContext.native_painting(painter) as gl:
            # All the copies first: a bound target would be what capture() copies from
            for target, part in zip(self._screen, parts, strict=False):
                target.capture(gl, part, state)
            with first.bound(gl, size):
                for target, part in zip(self._screen, parts, strict=False):
                    area = QRectF(part.x() * sx, part.y() * sy, part.width() * sx, part.height() * sy)
                    _run(gl, shrink, target, GLDrawing.PaintState(area, QTransform(), 1.0, None, size),
                         cell=(1.0 / sx, 1.0 / sy))
            for source, target, direction in ((first, second, (1.0, 0.0)), (second, first, (0.0, 1.0))):
                with target.bound(gl, size):
                    _run(gl, blur, source, target.offscreen_state(whole), direction=direction, sigma=(sigma,))
        return True

    def draw(self, painter: QPainter, rect: QRectF, amount: float, dim: float) -> None:
        """
        Fade the backdrop in over what's painted, by `amount` (0..1), darkened
        by `dim`. Without one (no blur), it only darkens.
        """
        if amount <= 0.0:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(painter.opacity() * amount)
        if self._on_gpu:
            stretch = GLShaders.shader_program(*BACKDROP_PROGRAMS[2])
            if stretch is not None:
                state = GLDrawing.PaintState.of(painter, rect)
                with GLContext.native_painting(painter) as gl:
                    _run(gl, stretch, self._small[0], state)
        elif self.image is not None:
            painter.drawImage(rect, self.image)
        painter.fillRect(rect, QColor(0, 0, 0, round(255 * dim)))
        painter.restore()


# Backdrop's passes, in order: shrink the copied layers, blur them (once per direction), stretch them back up
BACKDROP_PROGRAMS: Tuple[GLShaders.ProgramSpec, ...] = tuple(
    (f"focus {name}", ("focus/inputs.glsl", f"focus/{name}.glsl")) for name in ("shrink", "blur", "stretch"))


def shader_programs() -> List[GLShaders.ProgramSpec]:
    """The programs the backdrop needs with the current settings, for precompiling."""
    cfg = focus_config()
    return list(BACKDROP_PROGRAMS) if cfg.enabled and cfg.blur > 0 else []


def _parts(size: QSize) -> List[QRect]:
    """`size` cut into parts that each fit a TileTarget: several monitors together can be larger than one."""
    step = GLDrawing.MAX_TARGET_SIZE
    return [QRect(x, y, min(step, size.width() - x), min(step, size.height() - y))
            for y in range(0, size.height(), step) for x in range(0, size.width(), step)]


def _run(gl: QOpenGLFunctions, program: QOpenGLShaderProgram, source: GLDrawing.TileTarget,
         state: GLDrawing.PaintState, **uniforms: Tuple[float, ...]) -> None:
    """One backdrop pass: `program` reading `source`, drawn as `state` says."""
    def set_uniforms(p: QOpenGLShaderProgram) -> None:
        GLShaders.set_sampler(p, "source", 0)
        GLShaders.set_uniform(p, "size", source.size.width(), source.size.height())
        for name, values in uniforms.items():
            GLShaders.set_uniform(p, name, *values)

    GLDrawing.draw_quad(gl, program, state, (source.texture_id,), set_uniforms)


def box_blur(image: QImage, radius: int, passes: int = 3) -> QImage:
    """Three box blurs of `radius` px in each direction: close to a gaussian. Edges are clamped."""
    if radius <= 0:
        return image
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    w, h = image.width(), image.height()
    stride = image.bytesPerLine() // 4
    data = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(h, stride, 4)[:, :w]
    pixels = data.astype(np.float32)
    for _ in range(passes):
        pixels = _box_1d(_box_1d(pixels, radius, axis=0), radius, axis=1)
    out = np.ascontiguousarray(np.clip(pixels + 0.5, 0, 255).astype(np.uint8))
    result = QImage(out.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied)
    return result.copy()  # own the pixels; `out` goes away


def _box_1d(a: np.ndarray, radius: int, axis: int) -> np.ndarray:
    """Mean over a window of 2 * radius + 1 along `axis`, with the edge pixels repeated."""
    pad = [(0, 0)] * a.ndim
    pad[axis] = (radius + 1, radius)
    padded = np.pad(a, pad, mode="edge")
    sums = np.cumsum(padded, axis=axis, dtype=np.float32)
    n = a.shape[axis]
    upper = np.take(sums, np.arange(2 * radius + 1, 2 * radius + 1 + n), axis=axis)
    lower = np.take(sums, np.arange(0, n), axis=axis)
    return (upper - lower) / (2 * radius + 1)
