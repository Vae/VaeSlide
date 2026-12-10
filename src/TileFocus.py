"""
Tile focus: left-clicking a tile zooms it to fill the screen it's on
(keeping its aspect ratio) over blurred, darkened layers, while every layer
eases to a stop and every other tile pauses. After "seconds" it zooms back
and everything carries on. Another left click ends it early.

TileFocus is the state of one focus. The widget (ScrollWidgetMixin) starts
it, advances it each frame, and paints it with paint_focus().
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from src import TileShaders, Transitions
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
    )


# ----------------------------------------------------------------------
# One focus
# ----------------------------------------------------------------------
class TileFocus:
    """
    A focused tile, from zooming in to zooming back out. `zoom` goes 0 -> 1
    over "zoom seconds", holds for "seconds" (longer for a long video that
    hasn't played through yet, see waiting_for_playback), then goes back to 0.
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
                if self._held >= self.config.seconds and not self.waiting_for_playback():
                    self.leaving = True
            return False
        self.zoom = max(0.0, self.zoom - step)
        return self.zoom <= 0.0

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
        Transitions.draw_tile(painter, self.tile)
        # The slot may have been caught mid-resize by the pause: ease to the tile's own rectangle
        slot, own = self.layer.layout.slot_rect(self.tile), Transitions.tile_rect(self.tile)
        TileShaders.draw_overlays(painter, self.tile, lerp_rect(slot, own, self.amount))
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
    rendered small (the blur hides the lost detail), blurred with numpy and
    stretched back up. It is only re-rendered while the layers still move.
    """
    TARGET_RADIUS = 4.0  # blur radius in the small image's pixels; the downscale follows from it

    def __init__(self):
        self.image: Optional[QImage] = None

    def update(self, width: int, height: int, blur: float, paint_layers: Callable[[QPainter], None]) -> None:
        scale = min(1.0, self.TARGET_RADIUS / blur) if blur > 0 else 1.0
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor("black"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(w / width, h / height)
        paint_layers(painter)
        painter.end()
        self.image = box_blur(image, round(blur * scale))

    def draw(self, painter: QPainter, rect: QRectF, amount: float, dim: float) -> None:
        """
        Fade the backdrop in over what's painted, by `amount` (0..1), darkened
        by `dim`. Without an image (no blur), it only darkens.
        """
        if amount <= 0.0:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(painter.opacity() * amount)
        if self.image is not None:
            painter.drawImage(rect, self.image)
        painter.fillRect(rect, QColor(0, 0, 0, round(255 * dim)))
        painter.restore()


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
