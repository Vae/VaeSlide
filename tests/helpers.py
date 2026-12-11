"""Plain helpers shared by the tests (fixtures live in conftest.py)."""

from typing import Optional

import numpy as np
import shiboken6
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from src import GLContext
from src.HorizontalStrip import HorizontalStrip, StripConfig
from src.Tile import MetaTile, TileContext


def meta(name: str, width: int = 100, height: int = 100, type: str = "fake", weight: float = 1.0,
         uses: Optional[int] = None) -> MetaTile:
    """A MetaTile for tests."""
    return MetaTile(weight=weight, type=type, width=width, height=height,
                    resource_filename=name, json_filename="", uses=uses)


def make_strip(metas, width=1000, height=100, gap=0, swap=(0.0, 0.0), margin=0.0, ease=0.0,
               tolerance=0.0, room_seconds=1.0) -> HorizontalStrip:
    """A strip laid out at width x height, with the given gap, swap, scroll easing and make-room settings."""
    strip = HorizontalStrip(TileContext(), StripConfig(gap_px=gap, swap_seconds=swap, swap_edge_margin=margin,
                                                scroll_ease_seconds=ease, swap_aspect_tolerance=tolerance,
                                                make_room_seconds=room_seconds))
    strip.set_meta_tiles(metas)
    strip.resize(width, height)
    return strip


# ----------------------------------------------------------------------
# Rendering through OpenGL vs. QPainter (GL tests skip without a context)
# ----------------------------------------------------------------------
class GLCanvas(QOpenGLWidget):
    """Runs `paint(painter)` inside paintGL on a black background, like GLEndlessScrollWidget does."""

    def __init__(self, paint, size, origin=(0, 0)):
        super().__init__()
        self._paint = paint
        self._origin = origin
        self.resize(*size)

    def paintGL(self):  # noqa: N802
        GLContext.collect_garbage()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("black"))
        painter.translate(*self._origin)
        self._paint(painter)
        painter.end()


def render_gl(paint, size, origin=(0, 0)) -> QImage:
    """`paint(painter)` drawn through the OpenGL paint engine."""
    canvas = GLCanvas(paint, size, origin)
    try:
        return canvas.grabFramebuffer().convertToFormat(QImage.Format.Format_ARGB32)
    finally:
        canvas.close()
        shiboken6.delete(canvas)  # with its context, now: deleteLater() needs an event loop


def render_raster(paint, size, origin=(0, 0)) -> QImage:
    """`paint(painter)` drawn on a QImage (no GL: shaders fall back)."""
    image = QImage(size[0], size[1], QImage.Format.Format_ARGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    painter.translate(*origin)
    paint(painter)
    painter.end()
    return image


def pixels(image: QImage) -> np.ndarray:
    """(h, w, 4) int16 array of an ARGB32 image, channels in BGRA memory order."""
    data = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    return data[:, :image.width() * 4].reshape(image.height(), image.width(), 4).astype(np.int16)


def mismatch(a: QImage, b: QImage, tolerance: int = 8, blur: int = 0) -> float:
    """
    Fraction of pixels whose channels differ by more than `tolerance`. With
    `blur`, both images are box-blurred that many px first: for pictures
    resampled differently on each path: single pixels can't match there, but
    where everything is still must.
    """
    pa, pb = pixels(a), pixels(b)
    if blur > 0:
        pa, pb = box_blur(pa, blur), box_blur(pb, blur)
    return float((np.abs(pa - pb).max(axis=2) > tolerance).mean())


def box_blur(values: np.ndarray, radius: int) -> np.ndarray:
    """The mean over a (2 * radius + 1)-pixel square around each pixel of an (h, w, channels) array; edges repeat."""
    out = values.astype(np.float32)
    size = 2 * radius + 1
    for axis in (0, 1):
        pad = [(0, 0)] * out.ndim
        pad[axis] = (radius + 1, radius)
        sums = np.cumsum(np.pad(out, pad, mode="edge"), axis=axis)
        n = out.shape[axis]
        out = (np.take(sums, np.arange(size, size + n), axis=axis) - np.take(sums, np.arange(n), axis=axis)) / size
    return out
