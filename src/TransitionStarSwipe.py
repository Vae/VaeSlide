"""The star swipe transition: a growing, turning star reveals the new tile."""

import math
import random
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPolygonF

from src.Settings import get_settings, section_config
from src.Tile import Tile
from src.Transitions import SETTINGS_SECTION, Transition, ease_in_out, tile_rect


@dataclass(frozen=True)
class StarConfig:
    points: int  # 3..12


@section_config
def star_config() -> StarConfig:
    """Validated "tile transition" -> "star points", read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return StarConfig(points=min(12, max(3, section.get_number("star points", int))))


class StarSwipeTransition(Transition):
    """A star grows (and turns) from the middle of the tile, revealing the new tile inside it."""
    NAME = "star swipe"
    INNER_RATIO = 0.45   # inner vertex radius as a fraction of the outer radius
    TURN_DEGREES = 72.0  # how far the star rotates over the whole transition

    def __init__(self, points: Optional[int] = None, rng: Optional[random.Random] = None):
        self.points = points if points is not None else star_config().points
        r = rng or random  # the module's functions, so random.seed() still applies
        self._start_angle = r.uniform(0.0, 360.0)
        self._spin = r.choice((-1.0, 1.0))

    def star_path(self, rect: QRectF, progress: float) -> QPainterPath:
        """The star at `progress`, centred on `rect`. At 1 it covers the whole rect."""
        # Nearest star edge to the centre is an inner vertex, so the rect is
        # fully covered once the inner radius reaches the rect's half-diagonal.
        half_diagonal = math.hypot(rect.width(), rect.height()) / 2.0
        outer = ease_in_out(progress) * half_diagonal / self.INNER_RATIO
        inner = outer * self.INNER_RATIO
        angle0 = math.radians(self._start_angle + self._spin * self.TURN_DEGREES * progress)
        center = rect.center()
        step = math.pi / self.points
        polygon = QPolygonF([
            QPointF(center.x() + r * math.cos(angle0 + i * step), center.y() + r * math.sin(angle0 + i * step))
            for i, r in ((i, outer if i % 2 == 0 else inner) for i in range(2 * self.points))
        ])
        path = QPainterPath()
        path.addPolygon(polygon)
        path.closeSubpath()
        return path

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        old.paint(painter)
        if progress <= 0.0:
            return
        rect = tile_rect(new)
        clip = QPainterPath()
        clip.addRect(rect)
        clip = clip.intersected(self.star_path(rect, progress))
        painter.save()
        painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        new.paint(painter)
        painter.restore()
