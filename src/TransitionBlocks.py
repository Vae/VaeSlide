"""
The blocks transition: four-cell pieces fall from the top of the tile and
stack up into a grid, each carrying its own part of the new tile, until the
new picture is complete. Each shape (I, O, T, ...) has a translucent colour,
random for every swap but the same for all its pieces; the colours fade
away with the block edges at the end.

The stack is planned up front (plan_stack): pieces are dropped one at a
time onto the lowest column, and only where their underside fits the
surface exactly, so the stack never has holes or overhangs. That means each
piece can fall straight down into place without passing through another.
"""

import math
import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath

from src.Settings import get_settings, section_config
from src.Tile import Tile
from src.Transitions import SETTINGS_SECTION, Transition, tile_rect

Cell = Tuple[int, int]  # (column, row); row 0 is the top row of the tile


@dataclass(frozen=True)
class BlocksConfig:
    rows: int        # 2..40 rows of blocks across the tile's height
    seconds: float   # > 0 overrides "seconds" for this transition; 0 = use "seconds"
    tint: float = 0.35  # 0..1, opacity of each shape's colour over its pieces; 0 = none


@section_config
def blocks_config() -> BlocksConfig:
    """Validated "tile transition" -> "blocks rows", "blocks seconds" and "blocks tint", read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return BlocksConfig(
        rows=min(40, max(2, section.get_number("blocks rows", int))),
        seconds=max(0.0, section.get_number("blocks seconds")),
        tint=min(1.0, max(0.0, section.get_number("blocks tint"))),
    )


# ----------------------------------------------------------------------
# Pieces
# ----------------------------------------------------------------------
_SHAPES = {
    "I": ((0, 0), (1, 0), (2, 0), (3, 0)),
    "O": ((0, 0), (1, 0), (0, 1), (1, 1)),
    "T": ((0, 0), (1, 0), (2, 0), (1, 1)),
    "S": ((1, 0), (2, 0), (0, 1), (1, 1)),
    "Z": ((0, 0), (1, 0), (1, 1), (2, 1)),
    "L": ((0, 0), (0, 1), (0, 2), (1, 2)),
    "J": ((1, 0), (1, 1), (1, 2), (0, 2)),
}


def _normalized(cells) -> Tuple[Cell, ...]:
    min_x = min(x for x, _ in cells)
    min_y = min(y for _, y in cells)
    return tuple(sorted((x - min_x, y - min_y) for x, y in cells))


def _rotations(cells) -> List[Tuple[Cell, ...]]:
    """The distinct orientations of a shape (quarter turns)."""
    found: List[Tuple[Cell, ...]] = []
    current = _normalized(cells)
    for _ in range(4):
        if current not in found:
            found.append(current)
        current = _normalized([(-y, x) for x, y in current])
    return found


ORIENTATIONS = {name: _rotations(cells) for name, cells in _SHAPES.items()}


@dataclass(frozen=True)
class Piece:
    cells: Tuple[Cell, ...]  # final cells in the grid; rows may be negative (above the tile, never seen)
    drop_rows: int           # how far above its final place it starts, fully above the tile
    shape: str = "I"         # its name in _SHAPES


def shape_colours(rng: random.Random) -> Dict[str, QColor]:
    """A random, saturated colour for each shape, with their hues spread round the colour wheel."""
    names = list(_SHAPES)
    offset = rng.random()
    hues = [(offset + i / len(names)) % 1.0 for i in range(len(names))]
    rng.shuffle(hues)
    return {name: QColor.fromHsvF(hue, rng.uniform(0.75, 1.0), rng.uniform(0.85, 1.0))
            for name, hue in zip(names, hues, strict=True)}


def plan_stack(cols: int, rows: int, rng: random.Random) -> List[Piece]:
    """
    Pieces that fill a cols x rows grid from the bottom up, in landing order.

    Each piece goes onto the lowest column (a random one of the lowest), as
    the first shape of a shuffled bag that has an orientation whose
    underside fits the surface exactly there. If none does, an extra I
    stands up in that column. Pieces may stick out above the top; ones that
    land entirely above it are dropped.
    """
    heights = [0] * cols  # filled cells in each column, from the bottom
    pieces: List[Piece] = []
    bag: List[str] = []
    while min(heights) < rows:
        lowest = min(heights)
        target = rng.choice([c for c, h in enumerate(heights) if h == lowest])
        if not bag:
            bag = list(ORIENTATIONS)
            rng.shuffle(bag)
        # The bag's shapes in order, then an extra I (outside the bag), which always fits standing up
        placements: List[Tuple[Cell, ...]] = []
        shape = "I"
        for shape in [*bag, "I"]:
            placements = [p for cells in ORIENTATIONS[shape] for p in _fits(cells, target, heights, rows)]
            if placements:
                if shape in bag:
                    bag.remove(shape)
                break
        cells = rng.choice(placements)
        for x in {x for x, _ in cells}:
            heights[x] = rows - min(y for cx, y in cells if cx == x)
        bottom = max(y for _, y in cells)
        if bottom >= 0:  # some of it is inside the tile
            pieces.append(Piece(cells, drop_rows=bottom + 1, shape=shape))
    return pieces


def _fits(shape: Sequence[Cell], target: int, heights: List[int], rows: int) -> List[Tuple[Cell, ...]]:
    """Every placement of one orientation that covers column `target` and sits flush on the surface."""
    width = max(x for x, _ in shape) + 1
    bottoms = [max(y for x, y in shape if x == j) for j in range(width)]
    found = []
    for x0 in range(target - width + 1, target + 1):
        if x0 < 0 or x0 + width > len(heights):
            continue
        # The row each column's lowest piece cell must land in, as an offset for the piece's top
        tops = {rows - 1 - heights[x0 + j] - bottoms[j] for j in range(width)}
        if len(tops) == 1:
            y0 = tops.pop()
            found.append(tuple((x0 + x, y0 + y) for x, y in shape))
    return found


# ----------------------------------------------------------------------
# The transition
# ----------------------------------------------------------------------
class BlocksTransition(Transition):
    """Falling four-cell pieces, tinted by shape, stack up into the new tile, then their edges and tints fade."""
    NAME = "blocks"
    FALL = 0.3          # fraction of the transition the longest fall takes
    LANDED = 0.9        # the last piece lands here; the edges fade out from here to the end
    EDGE_ALPHA = 0.35   # strength of the bevel on each block

    def __init__(self, rows: Optional[int] = None, rng: Optional[random.Random] = None,
                 tint: Optional[float] = None):
        self.rows = rows if rows is not None else blocks_config().rows
        self.tint = tint if tint is not None else blocks_config().tint
        # Its own generator, seeded from the module's, so random.seed() still applies
        self._rng = rng or random.Random(random.random())
        # One colour per shape for this swap, the same for all its pieces
        self.colours = shape_colours(random.Random(self._rng.random()))
        self._plan: Optional[Tuple[Tuple[float, float], float, int, List[Piece], List[float], float]] = None

    def duration(self, seconds: float) -> float:
        return blocks_config().seconds or seconds

    def _layout(self, width: float, height: float):
        """(size, cell, cols, pieces, landing times, fall speed in rows per unit of progress), per tile size."""
        if self._plan is None or self._plan[0] != (width, height):
            cell = height / self.rows
            cols = max(1, math.ceil(width / cell - 1e-6))
            pieces = plan_stack(cols, self.rows, self._rng)
            speed = max(p.drop_rows for p in pieces) / self.FALL
            n = len(pieces)
            lands = [self.FALL + (self.LANDED - self.FALL) * (i + 1) / n for i in range(n)]
            self._plan = ((width, height), cell, cols, pieces, lands, speed)
        return self._plan

    def draw(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        if progress >= 1.0:
            new.paint(painter)
            return
        old.paint(painter)
        if progress <= 0.0:
            return
        rect = tile_rect(new)
        _size, cell, _cols, pieces, lands, speed = self._layout(rect.width(), rect.height())

        def cell_rect(c: Cell) -> QRectF:
            return QRectF(rect.x() + c[0] * cell, rect.y() + c[1] * cell, cell, cell)

        landed: List[Piece] = []
        falling: List[Tuple[Piece, float]] = []  # piece, offset in px above its final place
        for piece, land in zip(pieces, lands, strict=True):
            if progress >= land:
                landed.append(piece)
                continue
            # Falls a whole row at a time, landing exactly at `land`
            rows_up = math.ceil((land - progress) * speed - 1e-9)
            if rows_up < piece.drop_rows:
                falling.append((piece, rows_up * cell))

        fade = min(1.0, (1.0 - progress) / (1.0 - self.LANDED))  # edges and tints fade out at the end
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        if landed:
            cells = [(cell_rect(c), self.colours[p.shape]) for p in landed for c in p.cells]
            self._paint_cells(painter, new, cells, self.EDGE_ALPHA * fade, self.tint * fade)
        for piece, offset in falling:
            painter.save()
            painter.translate(0.0, -offset)
            cells = [(cell_rect(c), self.colours[piece.shape]) for c in piece.cells]
            self._paint_cells(painter, new, cells, self.EDGE_ALPHA, self.tint)
            painter.restore()
        painter.restore()

    @staticmethod
    def _paint_cells(painter: QPainter, new: Tile, cells: List[Tuple[QRectF, QColor]], edge: float,
                     tint: float) -> None:
        """
        The new tile inside these cells, each cell's colour over it at `tint`
        opacity, then a bevel on each one (`edge` is its strength).
        """
        path = QPainterPath()
        for r, _ in cells:
            path.addRect(r)
        painter.save()
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        new.paint(painter)
        painter.restore()
        if tint > 0.0:
            for r, colour in cells:
                painter.fillRect(r, QColor(colour.red(), colour.green(), colour.blue(), round(255 * tint)))
        if edge <= 0.0:
            return
        light = QColor(255, 255, 255, round(255 * edge))
        dark = QColor(0, 0, 0, round(255 * edge))
        for r, _ in cells:
            w = max(1.0, r.height() * 0.08)
            painter.fillRect(QRectF(r.left(), r.top(), r.width(), w), light)
            painter.fillRect(QRectF(r.left(), r.top() + w, w, r.height() - w), light)
            painter.fillRect(QRectF(r.left() + w, r.bottom() - w, r.width() - w, w), dark)
            painter.fillRect(QRectF(r.right() - w, r.top() + w, w, r.height() - 2 * w), dark)
