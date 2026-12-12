"""The spin transition: the tile turns over like a card, with the new asset on the back."""

import math
import random
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QTransform

from src.Tile import Tile
from src.Transitions import Transition, ease_in_out, tile_rect


class SpinTransition(Transition):
    """
    The tile turns over like a card, around its vertical or horizontal axis
    (chosen at random), with the new asset on the back. The card darkens as
    it turns edge-on.
    """
    NAME = "spin"
    FULLSCREEN_IN_SINGLE = True
    MAX_SHADE = 0.6  # darkness when edge-on

    def __init__(self, rng: Optional[random.Random] = None):
        r = rng or random  # the module's functions, so random.seed() still applies
        self.axis = r.choice((Qt.Axis.YAxis, Qt.Axis.XAxis))
        self.direction = r.choice((-1.0, 1.0))

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        angle = 180.0 * ease_in_out(progress)  # 0..180 degrees
        # First half: the old face turns away. Second half: the new face turns in.
        tile, face_angle = (old, angle) if angle < 90.0 else (new, angle - 180.0)
        rect = tile_rect(new)
        center = rect.center()
        turn = QTransform()
        turn.translate(center.x(), center.y())
        turn.rotate(self.direction * face_angle, self.axis)
        turn.translate(-center.x(), -center.y())

        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)  # perspective may bulge past the rect
        painter.setTransform(turn, combine=True)
        tile.paint(painter)
        shade = self.MAX_SHADE * abs(math.sin(math.radians(face_angle)))
        if shade > 0.0:
            painter.fillRect(rect, QColor(0, 0, 0, round(255 * shade)))
        painter.restore()
