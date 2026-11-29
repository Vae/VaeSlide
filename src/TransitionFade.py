"""The fade transition: the new tile fades in over the old one."""

from PySide6.QtGui import QPainter

from src.Tile import Tile
from src.Transitions import Transition, draw_fade


class FadeTransition(Transition):
    """The new tile fades in over the old one."""
    NAME = "fade"

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        draw_fade(painter, old, new, progress)
