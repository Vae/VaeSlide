"""The zoom transition: a dolly-through from the old tile to the new one."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter

from src.Tile import Tile
from src.Transitions import Transition, ease_in_out, tile_rect


def _draw_scaled(painter: QPainter, tile: Tile, center: QPointF, scale: float, opacity: float = 1.0) -> None:
    """Draw a tile scaled about `center`, at `opacity` (on top of the painter's own)."""
    painter.save()
    painter.translate(center)
    painter.scale(scale, scale)
    painter.translate(-center)
    painter.setOpacity(painter.opacity() * opacity)
    tile.paint(painter)
    painter.restore()


class ZoomTransition(Transition):
    """
    Dolly through: the old tile zooms in towards the viewer while the new
    tile pulls back from a close-up into place, fading in on top.
    """
    NAME = "zoom"
    FULLSCREEN_IN_SINGLE = True
    OLD_ZOOM = 0.6   # the old tile grows to 1 + OLD_ZOOM times its size
    NEW_ZOOM = 0.4   # the new tile starts at 1 + NEW_ZOOM times its size

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        e = ease_in_out(progress)
        rect = tile_rect(new)
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)  # zoomed tiles must not cover neighbours
        _draw_scaled(painter, old, rect.center(), 1.0 + self.OLD_ZOOM * e)
        _draw_scaled(painter, new, rect.center(), 1.0 + self.NEW_ZOOM * (1.0 - e), opacity=e)
        painter.restore()
