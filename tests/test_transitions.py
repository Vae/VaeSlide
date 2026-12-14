"""Transitions between a swapped tile's old and new asset."""

import itertools
import time
from concurrent.futures import Future
import random
import types

import numpy as np
import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QTransform

import src.HorizontalStrip as strip_module
import src.TransitionWetPlate as wet_plate_module
from src import Transitions
from src.GLDrawing import PaintState
from src.TransitionBlocks import ORIENTATIONS, BlocksTransition, blocks_config, plan_stack, shape_colours
from src.TransitionChannelChange import (LOCK_START, LOSE_END, ChannelChangeTransition, channel_change_config,
                                         crt_frame, disturbance, roll)
from src.TransitionFade import FadeTransition
from src.TransitionMask import MASKS, MaskTransition, equalize, mask_config, mask_noise
from src.Transitions import ActiveTransition, Transition, ease_in_out, new_transition, transition_config
from src.TransitionSpin import SpinTransition
from src.TransitionStarSwipe import StarSwipeTransition, star_config
from src.TransitionTypes import TRANSITIONS
from src.TransitionWetPlate import FIX_START, WetPlateTransition, fix_field, flaw_field, plate_layer, pour_field, wet_plate_config
from src.TransitionZoom import ZoomTransition
from helpers import make_strip, meta

OLD_COLOR, NEW_COLOR = QColor("red"), QColor("blue")


@pytest.fixture
def clock(monkeypatch):
    c = types.SimpleNamespace(now=0.0)
    monkeypatch.setattr(strip_module, "time", types.SimpleNamespace(monotonic=lambda: c.now))
    return c


@pytest.fixture
def solid_type(tile_type):
    """Fake tiles that paint their rectangle in one colour (red unless told otherwise)."""
    Solid = tile_type("fake")

    def draw(self, painter):
        painter.fillRect(QRectF(self.x, 0, self.width, self.height), getattr(self, "color", OLD_COLOR))

    Solid.draw = draw
    return Solid


def render(effect: Transition, old, new, progress: float, size=(100, 100)) -> QImage:
    image = QImage(size[0], size[1], QImage.Format.Format_ARGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    effect.draw(painter, old, new, progress)
    painter.end()
    return image


def pair(solid_type, w=100, h=100):
    old = solid_type(meta("old", w, h), 0.0, h, None)
    new = solid_type(meta("new", w, h), 0.0, h, None)
    old.color, new.color = OLD_COLOR, NEW_COLOR
    return old, new


def color_at(image: QImage, x: int, y: int) -> QColor:
    return image.pixelColor(x, y)


# ----------------------------------------------------------------------
# Settings and selection
# ----------------------------------------------------------------------
def test_registry():
    assert set(TRANSITIONS) == {"fade", "star swipe", "zoom", "spin", "mask", "blocks", "wet plate",
                                "channel change"}
    for name, cls in TRANSITIONS.items():
        assert cls.NAME == name and issubclass(cls, Transition)


def test_config_validation(use_settings):
    use_settings({"tile transition": {"type": "wobble", "seconds": -2, "star points": 50,
                                      "mask shape": "hexagons", "mask softness": 3,
                                      "blocks rows": 1, "blocks seconds": -1, "blocks tint": 3,
                                      "wet plate seconds": -3, "wet plate flaws": 2,
                                      "channel change seconds": -1}})
    cfg = transition_config()
    assert (cfg.type, cfg.seconds) == ("random", 0.0)
    assert star_config().points == 12
    assert (mask_config().shape, mask_config().softness) == ("random", 1.0)
    assert (blocks_config().rows, blocks_config().seconds, blocks_config().tint) == (2, 0.0, 1.0)
    assert (wet_plate_config().seconds, wet_plate_config().flaws) == (0.0, 1.0)
    assert channel_change_config().seconds == 0.0


# ----------------------------------------------------------------------
# Every transition
# ----------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(TRANSITIONS))
def test_starts_with_old_and_ends_with_new(qapp, solid_type, name):
    old, new = pair(solid_type, 160, 90)
    effect = TRANSITIONS[name]()
    start = render(effect, old, new, 0.0, (160, 90))
    end = render(effect, old, new, 1.0, (160, 90))
    for x, y in [(0, 0), (159, 0), (0, 89), (159, 89), (80, 45), (30, 60)]:
        assert color_at(start, x, y) == OLD_COLOR, f"{name}: ({x}, {y}) at progress 0"
        assert color_at(end, x, y) == NEW_COLOR, f"{name}: ({x}, {y}) at progress 1"


@pytest.mark.parametrize("name", sorted(TRANSITIONS))
@pytest.mark.parametrize("progress", [0.25, 0.5, 0.75])
def test_only_draws_inside_the_tile(qapp, solid_type, name, progress):
    """A transition must not spill onto the neighbouring tiles."""
    old, new = pair(solid_type, 50, 100)
    old.x = new.x = 25.0
    image = render(TRANSITIONS[name](), old, new, progress)
    for x in (0, 10, 24, 75, 80, 99):
        for y in (0, 50, 99):
            assert color_at(image, x, y) == QColor("black"), f"{name} drew at ({x}, {y})"


@pytest.mark.parametrize("name", sorted(TRANSITIONS))
@pytest.mark.parametrize("old_width", [40, 60])
def test_an_old_tile_of_another_width_is_fitted_to_the_new_one(qapp, solid_type, name, old_width):
    """After a swap within the aspect tolerance: the old tile covers the new tile's place, and no more."""
    old, new = pair(solid_type, 50, 100)
    old = solid_type(meta("old", old_width, 100), 0.0, 100, None)
    old.color = OLD_COLOR
    new.x = 25.0
    active = ActiveTransition(TRANSITIONS[name](), old, 0.0, 1.0)
    image = QImage(100, 100, QImage.Format.Format_ARGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    active.draw(painter, new)
    painter.end()
    for x in (26, 50, 73):
        assert color_at(image, x, 50) == OLD_COLOR, f"{name}: ({x}, 50) at the start"
    for x in (0, 24, 75, 99):
        assert color_at(image, x, 50) == QColor("black"), f"{name} drew at ({x}, 50)"


def striped(solid_type, name, width, middle, sides):
    """A tile 100 px high with 10 px of `sides` at its left and right edges, so crops and distortion show."""
    tile = solid_type(meta(name, width, 100), 0.0, 100, None)

    def draw(painter):
        painter.fillRect(QRectF(tile.x, 0, width, 100), QColor(sides))
        painter.fillRect(QRectF(tile.x + 10, 0, width - 20, 100), QColor(middle))

    tile.draw = draw
    return tile


def row(paint) -> list:
    """Colour names along the middle of a 200 x 100 image painted by `paint`."""
    image = QImage(200, 100, QImage.Format.Format_ARGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    paint(painter)
    painter.end()
    return [image.pixelColor(x, 50).name() for x in range(200)]


RED, YELLOW, BLUE, CYAN, BLACK = (QColor(c).name() for c in ("red", "yellow", "blue", "cyan", "black"))


@pytest.mark.parametrize("name", sorted(TRANSITIONS))
@pytest.mark.parametrize("old_width, new_width", [(100, 140), (140, 100)])
def test_a_swap_starts_with_the_old_tile_in_its_own_shape(qapp, solid_type, name, old_width, new_width):
    old = striped(solid_type, "old", old_width, "red", "yellow")
    new = striped(solid_type, "new", new_width, "blue", "cyan")
    old.x = new.x = 20.0
    before = row(old.paint)
    new.transition = ActiveTransition(TRANSITIONS[name](), old, 0.0, 1.0)
    during = row(lambda p: Transitions.draw_tile(p, new, QRectF(20, 0, old_width, 100)))
    # Effects with a QImage in between may blend a pixel at each edge
    assert sum(a != b for a, b in zip(before, during, strict=True)) <= 4


@pytest.mark.parametrize("name", sorted(TRANSITIONS))
@pytest.mark.parametrize("progress", [0.0, 0.5, 1.0])
def test_a_transition_stays_inside_the_slot(qapp, solid_type, name, progress):
    old = striped(solid_type, "old", 100, "red", "red")
    new = striped(solid_type, "new", 140, "blue", "blue")
    new.x = 20.0
    new.transition = ActiveTransition(TRANSITIONS[name](), old, 0.0, 1.0)
    new.transition.progress = progress
    colors = row(lambda p: Transitions.draw_tile(p, new, QRectF(20, 0, 120, 100)))
    assert all(c == BLACK for c in colors[:20] + colors[140:])


def test_pictures_are_cropped_or_enlarged_to_the_slot_but_not_distorted(qapp, solid_type):
    tile = striped(solid_type, "new", 140, "blue", "cyan")
    tile.x = 20.0
    narrower = row(lambda p: Transitions.draw_tile(p, tile, QRectF(20, 0, 130, 100)))  # 5 px cropped from each side
    assert (narrower.count(CYAN), narrower.count(BLUE)) == (10, 120)
    wider = row(lambda p: Transitions.draw_tile(p, tile, QRectF(20, 0, 154, 100)))     # 10% larger
    assert (wider.count(CYAN), wider.count(BLUE)) == (22, 132)
    assert tile.x == 20.0


@pytest.mark.parametrize("direction", [1.0, -1.0])
def test_a_swapped_tile_resizes_gradually_on_the_strip(qapp, solid_type, clock, use_settings, direction):
    """No jump in the strip's picture from the swap until the slot has its new width, after the transition too."""
    use_settings({"tile transition": {"type": "fade", "seconds": 0.5}})
    solid_type.draw = lambda self, painter: painter.fillRect(  # at whole pixels, like images and videos
        QRectF(int(self.x), 0, self.width, self.height), self.color)
    random.seed(3)
    strip = make_strip([meta("square"), meta("wide", width=150)], swap=(100.0, 100.0), tolerance=0.6)
    strip.scroll(direction * 1e-9)
    old = min(strip.tiles, key=lambda t: abs(t.x - 400))
    for t in strip.tiles:
        t.color = QColor("green")
    old.color = QColor("red")
    assert strip.swap_now(old)
    strip.scroll(0.0, frames=0.0)
    new = next(t for t in strip.tiles if t.transition is not None)
    new.color = QColor("red")
    green = QColor("green").name()
    widths = []
    for _ in range(61):
        image = QImage(1000, 100, QImage.Format.Format_ARGB32)
        image.fill(QColor("black"))
        painter = QPainter(image)
        strip.draw(painter)
        painter.end()
        colors = [image.pixelColor(x, 50).name() for x in range(int(new.x) - 60, int(new.x) + 220)]
        assert BLACK not in colors  # no gaps
        widths.append(sum(c != green for c in colors))
        clock.now += 1 / 60
        strip.scroll(0.0, frames=1.0)
    assert new.transition is None
    assert widths[0] == old.width and widths[-1] == new.width
    assert widths == sorted(widths, reverse=new.width < old.width)
    assert max(abs(b - a) for a, b in itertools.pairwise(widths)) <= 3


@pytest.mark.parametrize("name", sorted(TRANSITIONS))
def test_leaves_the_painter_as_it_found_it(qapp, solid_type, name):
    old, new = pair(solid_type)
    image = QImage(100, 100, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    painter.translate(3, 4)
    before = (painter.transform(), painter.opacity(), painter.hasClipping(), painter.compositionMode())
    TRANSITIONS[name]().draw(painter, old, new, 0.4)
    after = (painter.transform(), painter.opacity(), painter.hasClipping(), painter.compositionMode())
    painter.end()
    assert before == after


@pytest.mark.parametrize("kind, expected", sorted(TRANSITIONS.items()))
def test_named_transition(use_settings, kind, expected):
    use_settings({"tile transition": {"type": kind}})
    assert all(isinstance(new_transition(), expected) for _ in range(10))


def test_random_uses_every_transition(use_settings):
    use_settings({"tile transition": {"type": "random"}})
    random.seed(7)
    assert {type(new_transition()) for _ in range(40)} == set(TRANSITIONS.values())


@pytest.mark.parametrize("section", [{"type": "none"}, {"type": "fade", "seconds": 0}])
def test_transitions_can_be_turned_off(use_settings, section):
    use_settings({"tile transition": section})
    assert new_transition() is None


def test_ease_in_out():
    assert ease_in_out(-1) == 0.0 and ease_in_out(0) == 0.0
    assert ease_in_out(0.5) == 0.5
    assert ease_in_out(1) == 1.0 and ease_in_out(2) == 1.0
    assert ease_in_out(0.1) < 0.1 and ease_in_out(0.9) > 0.9  # slow start, slow finish


# ----------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------
def test_fade_blends(qapp, solid_type):
    old, new = pair(solid_type)
    effect = FadeTransition()
    assert color_at(render(effect, old, new, 0.0), 50, 50) == OLD_COLOR
    assert color_at(render(effect, old, new, 1.0), 50, 50) == NEW_COLOR
    mid = color_at(render(effect, old, new, 0.5), 50, 50)
    assert 100 < mid.red() < 155 and 100 < mid.blue() < 155


def test_star_swipe_grows_from_the_center(qapp, solid_type):
    old, new = pair(solid_type, 160, 90)
    effect = StarSwipeTransition(points=5, rng=random.Random(1))
    start = render(effect, old, new, 0.0, (160, 90))
    assert color_at(start, 80, 45) == OLD_COLOR
    mid = render(effect, old, new, 0.5, (160, 90))
    assert color_at(mid, 80, 45) == NEW_COLOR   # the centre is revealed first
    assert color_at(mid, 1, 1) == OLD_COLOR     # the corners last
    end = render(effect, old, new, 1.0, (160, 90))
    for x, y in [(0, 0), (159, 0), (0, 89), (159, 89), (80, 45)]:
        assert color_at(end, x, y) == NEW_COLOR, f"({x}, {y}) not covered at the end"


@pytest.mark.parametrize("points", [3, 5, 8, 12])
def test_star_path_covers_the_tile_at_the_end(points):
    rect = QRectF(10, 0, 300, 100)
    path = StarSwipeTransition(points=points, rng=random.Random(points)).star_path(rect, 1.0)
    for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
        assert path.contains(corner)
    assert path.elementCount() >= 2 * points
    assert not StarSwipeTransition(points=points).star_path(rect, 0.0).contains(QPointF(150, 50))


def test_zoom_blends_with_the_new_tile_on_top(qapp, solid_type):
    old, new = pair(solid_type)
    mid = color_at(render(ZoomTransition(), old, new, 0.5), 50, 50)
    assert 100 < mid.red() < 155 and 100 < mid.blue() < 155


def test_zoom_scales_the_tiles(qapp, tile_type):
    """The old tile grows as it zooms; a small centred square gets bigger."""
    Dot = tile_type("dot")

    def draw(self, painter):
        painter.fillRect(QRectF(self.x, 0, self.width, self.height), QColor("black"))
        painter.fillRect(QRectF(self.x + 40, 40, 20, 20), getattr(self, "color", OLD_COLOR))

    Dot.draw = draw
    old = Dot(meta("o"), 0.0, 100, None)
    new = Dot(meta("n"), 0.0, 100, None)
    new.color = QColor("black")
    image = render(ZoomTransition(), old, new, 0.5)
    assert color_at(image, 50, 50).red() > 0
    # At progress 0.5 the old tile is zoomed 1.3x, so its square spans 37..63 instead of 40..60
    assert color_at(image, 38, 50).red() > 0
    assert color_at(image, 35, 50).red() == 0


@pytest.mark.parametrize("axis", [Qt.Axis.YAxis, Qt.Axis.XAxis])
def test_spin_turns_edge_on_halfway(qapp, solid_type, axis):
    old, new = pair(solid_type, 160, 90)
    effect = SpinTransition(rng=random.Random(0))
    effect.axis = axis
    mid = render(effect, old, new, 0.5, (160, 90))
    # Edge-on: the card is a sliver and the background shows almost everywhere
    edge = (5, 45) if axis == Qt.Axis.YAxis else (80, 5)
    assert color_at(mid, *edge) == QColor("black")
    early = render(effect, old, new, 0.3, (160, 90))
    late = render(effect, old, new, 0.7, (160, 90))
    center_early, center_late = color_at(early, 80, 45), color_at(late, 80, 45)
    assert center_early.red() > center_early.blue()   # still the old face
    assert center_late.blue() > center_late.red()     # now the new face
    assert center_early.red() < 255                   # darkened while turning


# ----------------------------------------------------------------------
# Masks
# ----------------------------------------------------------------------
@pytest.mark.parametrize("shape", sorted(MASKS))
def test_mask_shapes(shape):
    mask = MASKS[shape](120, 70, random.Random(3))
    assert mask.shape == (70, 120)
    assert np.isfinite(mask).all()
    assert mask.std() > 0


def test_equalize_spreads_values_evenly():
    values = np.array([[5.0, 5.0, 100.0], [-3.0, 7.0, 1e6]], dtype=np.float32)
    ranks = equalize(values)
    assert ranks.min() == 0.0 and ranks.max() == 1.0
    assert sorted(ranks.ravel().tolist()) == pytest.approx([0, 0.2, 0.4, 0.6, 0.8, 1.0])
    assert ranks[1, 0] == 0.0 and ranks[1, 2] == 1.0  # order is kept


@pytest.mark.parametrize("shape", sorted(MASKS))
@pytest.mark.parametrize("progress", [0.25, 0.5, 0.75])
def test_mask_reveals_area_steadily(shape, progress):
    effect = MaskTransition(shape=shape, softness=0.0, rng=random.Random(5))
    revealed = effect.alpha(160, 90, progress).mean()
    assert revealed == pytest.approx(progress, abs=0.01)


def test_mask_soft_edge(qapp):
    effect = MaskTransition(shape="linear", softness=0.2, rng=random.Random(1))
    alpha = effect.alpha(100, 60, 0.5)
    partial = ((alpha > 0) & (alpha < 1)).mean()
    assert 0.1 < partial < 0.3  # about `softness` of the tile is mid-blend
    assert effect.alpha(100, 60, 0.0).max() == 0.0
    assert effect.alpha(100, 60, 1.0).min() == 1.0


def test_mask_noise_has_no_raster_ties():
    """Equal mask values are revealed in row order, which shows up as hard lines."""
    mask = mask_noise(200, 120, random.Random(2))
    assert len(np.unique(mask)) > 0.95 * mask.size


def test_mask_random_shape_and_size_change(qapp, solid_type):
    random.seed(11)
    shapes = {MaskTransition(shape="random").shape for _ in range(60)}
    assert shapes == set(MASKS)
    effect = MaskTransition(shape="radial", rng=random.Random(0))
    assert effect.mask_for(40, 30).shape == (30, 40)
    assert effect.mask_for(80, 60).shape == (60, 80)  # rebuilt for a new size


def test_mask_resolution_is_capped_for_big_tiles(qapp, solid_type):
    effect = MaskTransition(shape="noise", rng=random.Random(0))
    assert effect.mask_for(1920, 1080).shape == (180, 320)
    assert MaskTransition.mask_size(100, 3000) == (11, 320)
    # Still fully old at the start and fully new at the end when scaled up
    old, new = pair(solid_type, 1000, 400)
    start = render(effect, old, new, 0.0, (1000, 400))
    end = render(effect, old, new, 1.0, (1000, 400))
    for x, y in [(0, 0), (999, 399), (500, 200), (3, 397)]:
        assert color_at(start, x, y) == OLD_COLOR and color_at(end, x, y) == NEW_COLOR


def test_mask_draws_new_tile_where_revealed(qapp, solid_type):
    old, new = pair(solid_type, 160, 90)
    effect = MaskTransition(shape="linear", softness=0.0, rng=random.Random(4))
    image = render(effect, old, new, 0.5, (160, 90))
    alpha = effect.alpha(160, 90, 0.5)
    for x, y in [(5, 5), (150, 80), (80, 10), (20, 70), (140, 20)]:
        expected = NEW_COLOR if alpha[y, x] == 1.0 else OLD_COLOR
        assert color_at(image, x, y) == expected


# ----------------------------------------------------------------------
# Lifecycle in a strip
# ----------------------------------------------------------------------
def swapped_strip(solid_type, clock, use_settings, seconds=1.0):
    use_settings({"tile transition": {"type": "fade", "seconds": seconds}})
    strip = make_strip([meta(f"m{i}") for i in range(4)], swap=(1.0, 1.0), margin=100)
    clock.now = 0.0
    strip.scroll(0.0)
    old = next(t for t in strip.tiles if round(t.x) == 400)
    clock.now = 1.5
    strip.scroll(0.0)  # requests the swap
    strip.scroll(0.0)  # replacement is ready: transition starts
    new = next(t for t in strip.tiles if round(t.x) == 400)
    assert new is not old
    return strip, old, new


def test_transition_runs_then_releases_the_old_tile(qapp, solid_type, clock, use_settings):
    strip, old, new = swapped_strip(solid_type, clock, use_settings, seconds=2.0)
    assert new.transition.old is old and new.transition.progress == 0.0
    clock.now = 2.5
    strip.scroll(0.0)
    assert new.transition.progress == pytest.approx(0.5)
    assert not old.removed_called
    clock.now = 3.6
    strip.scroll(0.0)
    assert new.transition is None and old.removed_called


def test_old_tile_follows_the_slot_while_scrolling(qapp, solid_type, clock, use_settings):
    strip, old, new = swapped_strip(solid_type, clock, use_settings)
    strip.scroll(30.0)
    image = QImage(1000, 100, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    strip.draw(painter)
    painter.end()
    assert old.x == new.x


def test_culled_tile_releases_its_old_tile(qapp, solid_type, clock, use_settings):
    strip, old, new = swapped_strip(solid_type, clock, use_settings, seconds=100.0)
    for _ in range(20):
        strip.scroll(50.0)  # scroll the pair off screen
    assert new not in strip.tiles
    assert new.removed_called and old.removed_called


def test_resize_finishes_transitions(qapp, solid_type, clock, use_settings):
    strip, old, new = swapped_strip(solid_type, clock, use_settings, seconds=100.0)
    strip.resize(1000, 150)
    assert new.transition is None and old.removed_called


def test_strip_removed_releases_everything(qapp, solid_type, clock, use_settings):
    strip, old, new = swapped_strip(solid_type, clock, use_settings, seconds=100.0)
    strip.removed()
    assert old.removed_called and new.removed_called


def test_no_transition_swaps_instantly(qapp, solid_type, clock, use_settings):
    _strip, old, new = swapped_strip(solid_type, clock, use_settings, seconds=0.0)
    assert new.transition is None and old.removed_called


def test_swapping_again_mid_transition(solid_type):
    a, b, c = (solid_type(meta(n), 0.0, 100, None) for n in "abc")
    Transitions.begin(b, a, now=0.0)
    Transitions.begin(c, b, now=0.1)  # b is replaced before its own transition ended
    assert a.removed_called            # b's old tile was released
    assert c.transition.old is b and not b.removed_called
    assert b.transition is None


def test_active_transition_progress(solid_type):
    old = solid_type(meta("o"), 0, 100, None)
    active = ActiveTransition(FadeTransition(), old, start=10.0, duration=4.0)
    assert not active.update(9.0) and active.progress == 0.0
    assert not active.update(11.0) and active.progress == 0.25
    assert active.update(14.0) and active.progress == 1.0
    assert ActiveTransition(FadeTransition(), old, 0.0, 0.0).update(0.0)


# ----------------------------------------------------------------------
# Blocks
# ----------------------------------------------------------------------
@pytest.mark.parametrize("cols, rows, seed", [(1, 2, 0), (3, 5, 1), (10, 6, 2), (17, 8, 3), (40, 6, 4)])
def test_blocks_stack_fills_the_grid_without_holes_or_overhangs(cols, rows, seed):
    pieces = plan_stack(cols, rows, random.Random(seed))
    filled = set()
    for piece in pieces:
        assert len(piece.cells) == 4 and not filled & set(piece.cells)
        for x, y in piece.cells:
            assert 0 <= x < cols and y < rows
            # Rests on the floor, an earlier piece or itself: it can fall straight into place
            assert y == rows - 1 or (x, y + 1) in filled or (x, y + 1) in piece.cells
            # Nothing above it yet, so its way down is clear
            assert not any((x, above) in filled for above in range(y))
        filled |= set(piece.cells)
        assert max(y for _, y in piece.cells) + 1 == piece.drop_rows
    assert {(x, y) for x in range(cols) for y in range(rows)} <= filled


def test_blocks_uses_every_shape():
    pieces = plan_stack(30, 12, random.Random(5))
    widths = {(max(x for x, _ in p.cells) - min(x for x, _ in p.cells) + 1,
               max(y for _, y in p.cells) - min(y for _, y in p.cells) + 1) for p in pieces}
    assert {(4, 1), (2, 2), (3, 2), (2, 3)} <= widths


def test_blocks_builds_up_from_the_bottom(qapp, solid_type):
    old, new = pair(solid_type, 160, 90)
    effect = BlocksTransition(rows=6, rng=random.Random(3))

    def built(image, y0, y1):  # fraction of the band showing the new tile
        px = [color_at(image, x, y) for x in range(2, 160, 5) for y in range(y0, y1, 3)]
        return sum(c.blue() > c.red() for c in px) / len(px)

    for progress in (0.4, 0.6):
        image = render(effect, old, new, progress, (160, 90))
        assert built(image, 60, 90) > built(image, 0, 30)
    assert 0.0 < built(render(effect, old, new, 0.6, (160, 90)), 0, 90) < 1.0
    late = render(effect, old, new, 0.95, (160, 90))
    assert all(color_at(late, x, y).blue() > 150 and color_at(late, x, y).red() < 100
               for x in range(3, 160, 13) for y in range(3, 90, 11))


def test_blocks_pieces_know_their_shape():
    for piece in plan_stack(20, 10, random.Random(7)):
        min_x, min_y = min(x for x, _ in piece.cells), min(y for _, y in piece.cells)
        cells = tuple(sorted((x - min_x, y - min_y) for x, y in piece.cells))
        assert cells in ORIENTATIONS[piece.shape]


def test_every_shape_gets_its_own_random_colour():
    colours = shape_colours(random.Random(1))
    assert set(colours) == set(ORIENTATIONS)
    assert len({c.rgb() for c in colours.values()}) == len(colours)
    assert shape_colours(random.Random(2))["T"].rgb() != colours["T"].rgb(), "random per swap"
    assert all(c.hsvSaturationF() >= 0.7 for c in colours.values())


def test_blocks_pieces_of_a_shape_share_its_colour(qapp, solid_type):
    old, new = pair(solid_type, 160, 90)
    effect = BlocksTransition(rows=6, rng=random.Random(3), tint=1.0)  # opaque, so the colour shows exactly
    image = render(effect, old, new, 0.85, (160, 90))  # most pieces have landed; nothing has faded yet
    _size, cell, _cols, pieces, lands, _speed = effect._layout(160, 90)
    checked = set()
    for piece, land in zip(pieces, lands, strict=True):
        if land > 0.85:
            continue
        for x, y in piece.cells:
            cx, cy = int((x + 0.5) * cell), int((y + 0.5) * cell)
            if y >= 0 and cx < 160:
                assert color_at(image, cx, cy).rgb() == effect.colours[piece.shape].rgb()
                checked.add(piece.shape)
    assert len(checked) >= 4


def test_blocks_tint_is_translucent_and_fades_out(qapp, solid_type):
    old, new = pair(solid_type, 160, 90)
    effect = BlocksTransition(rows=6, rng=random.Random(3), tint=0.35)
    plain = BlocksTransition(rows=6, rng=random.Random(3), tint=0.0)
    tinted, untinted = (render(e, old, new, 0.85, (160, 90)) for e in (effect, plain))
    middle = (80, 75)
    assert color_at(tinted, *middle) != color_at(untinted, *middle)
    assert color_at(tinted, *middle).blue() > 100, "the picture still shows through"
    assert render(effect, old, new, 1.0, (160, 90)) == render(plain, old, new, 1.0, (160, 90))


def test_blocks_runs_for_its_own_seconds(use_settings, solid_type):
    use_settings({"tile transition": {"type": "blocks", "seconds": 1.0, "blocks seconds": 4.0}})
    a, b = (solid_type(meta(n), 0.0, 100, None) for n in "ab")
    Transitions.begin(b, a, now=0.0)
    assert b.transition.duration == 4.0
    use_settings({"tile transition": {"type": "blocks", "seconds": 1.5, "blocks seconds": 0}})
    assert BlocksTransition().duration(1.5) == 1.5


# ----------------------------------------------------------------------
# Wet plate
# ----------------------------------------------------------------------
def test_wet_plate_fields():
    rng = random.Random(4)
    pour = pour_field(120, 70, (0.0, 0.0), rng)
    assert pour.shape == (70, 120) and pour.min() == 0.0 and pour.max() == 1.0
    assert pour[2, 2] < 0.1 and pour[-3, -3] > 0.9  # spreads from the corner it's poured on
    flaws = flaw_field(120, 70, (0.0, 0.0), rng)
    assert flaws.shape == (70, 120) and 0.0 <= flaws.min() and flaws.max() <= 1.0
    assert flaws[0].mean() > 0.6 and flaws[30:40, 50:70].mean() < 0.3  # dark margins, a mostly clean middle


def test_wet_plate_phases():
    """Coated black, developed into a cream-and-black positive with a wet edge, then left for the colour."""
    pour = np.linspace(0.0, 1.0, 11, dtype=np.float32)[None, :]
    flaws = np.zeros_like(pour)
    white, red = np.ones((1, 11, 4), np.float32), np.tile(np.array([1, 0, 0, 1], np.float32), (1, 11, 1))

    coating = plate_layer(white, pour, flaws, 0.1)[0]
    assert coating[0, 3] == 1.0 and coating[-1, 3] == 0.0  # the collodion is half way across
    assert plate_layer(white, pour, flaws, 0.21)[0, :, 3].min() == 1.0  # covered
    assert plate_layer(white, pour, flaws, 0.21)[0, :, :3].max() < 0.1  # and black

    developing = plate_layer(white, pour, flaws, 0.45)[0]
    assert developing[0, 0] > 0.8 and developing[-1, 0] < 0.1  # rising out of the black from the start
    developed = plate_layer(white, pour, flaws, 0.75)[0]
    assert np.allclose(developed[:, :3], [0.88, 0.84, 0.74], atol=0.01)  # all cream
    assert plate_layer(red, pour, flaws, 0.75)[0, :, 0].max() < 0.2  # red comes out dark
    assert plate_layer(white, pour, np.ones_like(pour), 0.75)[0, :, 0].max() < 0.1  # and flaws darken it

    wet = plate_layer(np.tile(np.array([0, 0, 0, 1], np.float32), (1, 11, 1)), pour, flaws, 0.45)[0]
    assert wet[:, 0].max() > 0.2  # a silvery edge even over black


def test_wet_plate_colour_spreads_like_the_development():
    pour = np.linspace(0.0, 1.0, 11, dtype=np.float32)
    assert fix_field(pour, FIX_START).max() == 0.0  # not started
    spreading = fix_field(pour, 0.8)
    assert spreading[0] > 0.9 and spreading[-1] == 0.0  # from where the liquid came first
    assert np.all(np.diff(spreading) <= 0.0)
    assert fix_field(pour, 1.0).min() == 1.0  # every pixel in colour at the end


def test_wet_plate_runs_for_its_own_seconds(use_settings):
    use_settings({"tile transition": {"seconds": 1.0, "wet plate seconds": 4.0}})
    assert WetPlateTransition().duration(1.0) == 4.0
    use_settings({"tile transition": {"seconds": 1.5, "wet plate seconds": 0}})
    assert WetPlateTransition().duration(1.5) == 1.5


def test_wet_plate_fields_are_capped_and_follow_the_size(qapp):
    effect = WetPlateTransition(rng=random.Random(1))
    assert effect.fields_for(1920, 1080)[0].shape == (360, 640)
    assert effect.fields_for(80, 60)[1].shape == (60, 80)


def test_wet_plate_without_flaws(qapp):
    effect = WetPlateTransition(flaws=0.0, rng=random.Random(1))
    assert effect.fields_for(50, 40)[1].max() == 0.0


# ----------------------------------------------------------------------
# Channel change
# ----------------------------------------------------------------------
def test_channel_change_disturbance_and_roll_are_clean_at_both_ends():
    assert disturbance(0.0) == disturbance(1.0) == 0.0 and roll(0.0) == roll(1.0) == 0.0
    assert all(disturbance(p) == 1.0 for p in (LOSE_END, 0.5, LOCK_START))
    early = [disturbance(p / 20) for p in range(0, 8)]
    late = [disturbance(LOCK_START + (1 - LOCK_START) * p / 10) for p in range(11)]
    assert early == sorted(early) and late == sorted(late, reverse=True)


def test_channel_change_frame_is_the_plain_picture_when_undisturbed():
    picture = np.random.default_rng(0).random((30, 40, 4), dtype=np.float32)
    picture[..., :3] *= picture[..., 3:4]  # premultiplied
    noise = np.random.default_rng(1).random((256, 256), dtype=np.float32)
    assert np.allclose(crt_frame(picture, noise, 0.0, 15), picture, atol=1e-5)
    assert np.allclose(crt_frame(picture, noise, 1.0, 15), picture, atol=1e-5)


def test_channel_change_phases(qapp, solid_type):
    """Old picture, torn; then snow; then the new picture rolling in; then the new picture."""
    old, new = pair(solid_type, 160, 90)
    effect = ChannelChangeTransition(rng=random.Random(4))

    def counts(progress):
        image = render(effect, old, new, progress, (160, 90))
        colours = [color_at(image, x, y) for x in range(2, 160, 7) for y in range(1, 90, 3)]
        reds = sum(c.red() > 120 and c.blue() < 60 for c in colours)
        blues = sum(c.blue() > 120 and c.red() < 60 for c in colours)
        greys = sum(abs(c.red() - c.blue()) < 8 and abs(c.red() - c.green()) < 8 for c in colours)
        return reds / len(colours), blues / len(colours), greys / len(colours)

    assert counts(0.1)[0] > 0.8                     # still the old picture, mostly
    assert counts(0.5)[2] == 1.0                    # nothing but snow
    snow = render(effect, old, new, 0.5, (160, 90))
    assert len({color_at(snow, x, 40).red() for x in range(160)}) > 10  # and it is noisy
    reds, blues, _ = counts(0.85)
    assert reds == 0.0 and blues > 0.6             # the new picture, still settling


def test_channel_change_snow_moves(qapp, solid_type):
    old, new = pair(solid_type, 160, 90)
    effect = ChannelChangeTransition(rng=random.Random(4))
    a, b = render(effect, old, new, 0.45, (160, 90)), render(effect, old, new, 0.5, (160, 90))
    assert a != b


def test_channel_change_runs_for_its_own_seconds(use_settings):
    use_settings({"tile transition": {"seconds": 1.0, "channel change seconds": 2.5}})
    assert ChannelChangeTransition().duration(1.0) == 2.5
    use_settings({"tile transition": {"seconds": 1.0, "channel change seconds": 0}})
    assert ChannelChangeTransition().duration(1.0) == 1.0


@pytest.mark.parametrize("angle", [82.825, -82.865, 45.0, 0.0])
def test_a_spinning_tile_s_clip_is_read_quickly_and_whole(qapp, angle):
    """
    Spin turns the painter with a perspective transform. Asking Qt for the clip
    through it took seconds near these angles (a narrow tile in a band), then
    gave an empty clip, so a tile with shaders wasn't drawn at all.
    """
    image = QImage(1920, 1080, QImage.Format.Format_ARGB32_Premultiplied)
    rect = QRectF(733.37, 0, 256, 384)
    painter = QPainter(image)
    try:
        painter.translate(0, 312)  # the layer's place on screen
        painter.setClipRect(QRectF(0, 0, 1920, 384))  # its band
        center = rect.center()
        turn = QTransform()
        turn.translate(center.x(), center.y())
        turn.rotate(angle, Qt.Axis.YAxis)
        turn.translate(-center.x(), -center.y())
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        painter.setTransform(turn, combine=True)
        before = painter.deviceTransform()
        start = time.perf_counter()
        state = PaintState.of(painter, rect)
        seconds = time.perf_counter() - start
        assert painter.deviceTransform() == before  # left as it was
    finally:
        painter.end()
    assert seconds < 0.5  # it was 8 s
    assert state.clip is not None
    box = state.clip.boundingRect()
    assert (box.top(), box.height()) == (312, 384) and 733 <= box.left() <= 734 and 255 <= box.width() <= 257


# ----------------------------------------------------------------------
# Preparing while the new tile loads (Transitions.plan, Transition.prepare)
# ----------------------------------------------------------------------
class HeldWorkers:
    """Stands in for the wet plate's worker thread: jobs wait until run_all()."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn, *args):
        future = Future()
        self.jobs.append((future, fn, args))
        return future

    def run_all(self):
        for future, fn, args in self.jobs:
            if future.set_running_or_notify_cancel():
                future.set_result(fn(*args))
        self.jobs.clear()


@pytest.fixture
def held(monkeypatch):
    workers = HeldWorkers()
    monkeypatch.setattr(wet_plate_module, "_workers", workers)
    return workers


def test_a_wet_plate_is_made_on_the_worker_when_the_swap_is_requested(qapp, solid_type, held, use_settings):
    use_settings({"tile transition": {"type": "wet plate"}})
    old, new = pair(solid_type, 160, 90)
    Transitions.plan(new, new.width, new.height)
    effect = new.planned_transition
    assert isinstance(effect, WetPlateTransition) and len(held.jobs) == 1 and not effect.ready()
    held.run_all()
    assert effect.ready()
    Transitions.begin(new, old, 0.0)
    assert new.transition.effect is effect and new.planned_transition is None  # the planned one runs
    assert effect.fields_for(160, 90)[0].shape == (90, 160)


def test_a_transition_waits_for_its_preparation_showing_the_old_tile(qapp, solid_type, held, use_settings):
    use_settings({"tile transition": {"type": "wet plate", "wet plate seconds": 2.0}})
    old, new = pair(solid_type, 160, 90)
    Transitions.plan(new, new.width, new.height)
    Transitions.begin(new, old, 10.0)
    active = new.transition
    assert not active.update(10.5) and active.progress == 0.0
    image = QImage(160, 90, QImage.Format.Format_ARGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    active.draw(painter, new)
    painter.end()
    assert image.pixelColor(80, 45) == OLD_COLOR and len(held.jobs) == 1  # drawn without making it here
    held.run_all()
    active.update(11.0)  # ready: it runs from the last frame it waited on, so nothing is skipped
    assert active.progress == pytest.approx(0.25)
    assert active.update(12.5) and active.progress == 1.0


def test_a_dropped_replacement_releases_its_planned_transition(qapp, solid_type, held, use_settings):
    use_settings({"tile transition": {"type": "wet plate"}})
    _, new = pair(solid_type, 160, 90)
    Transitions.plan(new, new.width, new.height)
    future = held.jobs[0][0]
    Transitions.release(new)
    assert new.planned_transition is None and future.cancelled()
    held.run_all()  # a cancelled job never runs


def test_swaps_on_a_strip_plan_their_transition_at_the_new_tile_s_size(tile_type, clock, held, use_settings):
    use_settings({"tile transition": {"type": "wet plate"}})
    Fake = tile_type("fake")
    Fake.start_ready = False
    strip = make_strip([meta(f"m{i}", 100, 100) for i in range(6)], swap=(1.0, 1.0), margin=0.0)
    strip.scroll(0.0)
    for tile in strip.tiles:
        tile.ready = True
    clock.now = 2.0
    strip.scroll(0.0)
    pending = list(strip.swapper.pending.values())
    assert pending and all(isinstance(t.planned_transition, WetPlateTransition) for t in pending)
    assert len(held.jobs) == len(pending) and all(args == (100, 100) for _, _, args in held.jobs)


def test_the_plate_is_made_off_the_gui_thread(qapp, monkeypatch, use_settings):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    workers = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wet plate")
    monkeypatch.setattr(wet_plate_module, "_workers", workers)
    effect = WetPlateTransition(rng=random.Random(1))
    threads = []
    make = effect._make_fields
    monkeypatch.setattr(effect, "_make_fields", lambda fw, fh: (threads.append(threading.current_thread()), make(fw, fh))[1])
    effect.prepare(160, 90)
    assert effect._making is not None
    effect._making.result(timeout=10)
    assert effect.ready() and threads == [threads[0]] and threads[0] is not threading.main_thread()
    assert effect.fields_for(160, 90)[0].shape == (90, 160) and len(threads) == 1  # not made again
    workers.shutdown()
