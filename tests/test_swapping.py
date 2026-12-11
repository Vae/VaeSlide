"""Tile swapping, driven by a fake clock so no test has to wait."""

import itertools
import random
import types

import pytest

import src.HorizontalStrip as strip_module
from src.TileSwapper import TileSwapper
from helpers import make_strip, meta

WIDTH, HEIGHT = 1000, 100   # 100x100 tiles: ten fit on screen, at x = 0, 100, ... 900
MARGIN = 100                # so only the tiles at x = 100 ... 800 may swap


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(strip_module, "time", types.SimpleNamespace(monotonic=c))
    return c


def square_metas(n=4):
    return [meta(f"m{i}") for i in range(n)]


def frame(strip, clock, at=None):
    """One frame without moving, so positions stay fixed."""
    if at is not None:
        clock.now = at
    strip.scroll(0.0)


def by_x(strip):
    return {round(t.x): t for t in strip.tiles}


def test_swap_after_random_delay_in_range(tile_type, clock, use_settings):
    use_settings({"tile transition": {"seconds": 1.0, "blocks seconds": 0, "wet plate seconds": 0,
                                        "channel change seconds": 0}})  # every transition takes 1 s
    tile_type("fake")
    random.seed(5)
    strip = make_strip(square_metas(), swap=(2.0, 4.0), margin=MARGIN)
    frame(strip, clock, 0.0)  # starts the clocks of on-screen tiles

    on_screen = [t for t in strip.tiles if t.right > 0 and t.x < WIDTH]
    assert len(on_screen) == 10
    assert all(t.visible_since == 0.0 and 2.0 <= t.swap_after <= 4.0 for t in on_screen)
    assert all(t.visible_since is None for t in strip.tiles if t.x >= WIDTH)  # buffer tiles

    before = by_x(strip)
    frame(strip, clock, 1.99)
    assert by_x(strip) == before  # too early for anyone

    frame(strip, clock, 4.01)  # requests the swaps
    frame(strip, clock)        # replacements are ready, so they go in
    after = by_x(strip)
    assert set(after) == set(before), "swaps must not move tiles"
    for x in range(100, 900, 100):
        assert after[x] is not before[x], f"tile at x={x} should have swapped"
        assert after[x].meta_tile.resource_filename != before[x].meta_tile.resource_filename
        # The old tile stays alive for the transition (default 1 s), then is released
        assert after[x].transition.old is before[x] and not before[x].removed_called
    frame(strip, clock, 5.02)
    for x in range(100, 900, 100):
        assert after[x].transition is None and before[x].removed_called
    # The edge margin protects the tiles at the screen edges
    assert after[0] is before[0]
    assert after[900] is before[900]


def test_delays_are_random_fractions_within_range(tile_type):
    Fake = tile_type("fake")
    tile = Fake(meta("a"), 0, HEIGHT, None)
    delays = []
    for _ in range(500):
        TileSwapper.start_clock(tile, 0.0, 1.25, 1.75)
        delays.append(tile.swap_after)
    assert min(delays) >= 1.25 and max(delays) <= 1.75
    assert len(set(delays)) > 400
    assert any(d != round(d, 1) for d in delays)  # not whole numbers or tenths
    TileSwapper.start_clock(tile, 0.0, -5.0, 0.5)
    assert 0.0 <= tile.swap_after <= 0.5  # a negative minimum is clamped to 0


def test_fixed_delay(tile_type, clock):
    tile_type("fake")
    strip = make_strip(square_metas(), swap=(3.0, 3.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    before = by_x(strip)
    frame(strip, clock, 2.999)
    frame(strip, clock)
    assert by_x(strip)[400] is before[400]
    frame(strip, clock, 3.0)
    frame(strip, clock)
    assert by_x(strip)[400] is not before[400]


@pytest.mark.parametrize("swap", [(0.0, 0.0), (5.0, -1.0)])
def test_max_of_zero_or_less_disables_swapping(tile_type, clock, swap):
    tile_type("fake")
    strip = make_strip(square_metas(), swap=swap, margin=MARGIN)
    frame(strip, clock, 0.0)
    before = by_x(strip)
    frame(strip, clock, 1000.0)
    frame(strip, clock)
    assert by_x(strip) == before


def test_can_swap_holds_the_swap_back(tile_type, clock):
    tile_type("fake")
    strip = make_strip(square_metas(), swap=(1.0, 1.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    held = by_x(strip)[400]
    held.swappable = False  # e.g. a video that hasn't finished playing
    frame(strip, clock, 50.0)
    frame(strip, clock)
    assert by_x(strip)[400] is held
    held.swappable = True
    frame(strip, clock)  # the clock kept running, so it swaps right away
    frame(strip, clock)
    assert by_x(strip)[400] is not held


def test_swap_waits_for_the_replacement_to_be_ready(tile_type, clock):
    Fake = tile_type("fake")
    strip = make_strip(square_metas(), swap=(1.0, 1.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    old = by_x(strip)[400]
    Fake.start_ready = False  # replacements load "in the background"
    frame(strip, clock, 1.5)
    replacement = strip.swapper.pending[old]
    frame(strip, clock)
    assert by_x(strip)[400] is old  # still showing the old tile
    replacement.ready = True
    frame(strip, clock)
    assert by_x(strip)[400] is replacement


def test_failed_replacement_is_dropped(tile_type, clock):
    Fake = tile_type("fake")
    strip = make_strip(square_metas(), swap=(1.0, 1.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    old = by_x(strip)[400]
    Fake.start_ready = False
    frame(strip, clock, 1.5)
    replacement = strip.swapper.pending[old]
    replacement.load_failed = True
    frame(strip, clock)
    assert old not in strip.swapper.pending
    assert by_x(strip)[400] is old
    assert replacement.removed_called
    assert strip.picker.weight(replacement.meta_tile) == 0.0


def test_only_same_aspect_ratio_assets_are_used(tile_type, clock):
    tile_type("fake")
    random.seed(6)
    # 1:1 squares and one 2:1 (also 200x100 == 400x200 reduced)
    metas = [*square_metas(3), meta("wide", width=200, height=100), meta("wide2", width=400, height=200)]
    strip = make_strip(metas, swap=(1.0, 1.0), margin=0)
    frame(strip, clock, 0.0)
    for step in range(1, 20):
        frame(strip, clock, float(step))
        for tile in strip.tiles:
            mt = tile.meta_tile
            assert (mt.width / mt.height) in (1.0, 2.0)
    # A wide tile on screen only ever swaps to the other wide asset
    wide = [t for t in strip.tiles if t.meta_tile.width / t.meta_tile.height == 2.0 and 0 <= t.x < WIDTH]
    for t in wide:
        assert t.meta_tile.resource_filename in ("wide", "wide2")


def test_tile_without_a_match_is_kept(tile_type, clock):
    tile_type("fake")
    strip = make_strip([meta("only")], swap=(1.0, 1.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    before = by_x(strip)
    for step in range(1, 5):
        frame(strip, clock, float(step))
    assert by_x(strip) == before


def test_clock_restarts_when_a_tile_leaves_the_screen(tile_type, clock):
    tile_type("fake")
    strip = make_strip(square_metas(), swap=(5.0, 5.0), margin=0)
    frame(strip, clock, 0.0)
    leaving = by_x(strip)[0]
    clock.now = 1.0
    strip.scroll(50.0)   # half off screen
    assert leaving.visible_since == 0.0
    strip.scroll(50.0)   # fully off screen: culled
    assert leaving not in strip.tiles and leaving.removed_called


def test_resize_drops_pending_swaps(tile_type, clock):
    Fake = tile_type("fake")
    strip = make_strip(square_metas(), swap=(1.0, 1.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    Fake.start_ready = False
    frame(strip, clock, 1.5)
    pending = list(strip.swapper.pending.values())
    assert pending
    strip.resize(WIDTH, 150)
    assert strip.swapper.pending == {}
    assert all(t.removed_called for t in pending)


def test_swap_now_ignores_the_clock_the_edges_and_can_swap(tile_type, clock):
    tile_type("fake")
    strip = make_strip(square_metas(), swap=(100.0, 100.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    for x in (0, 400):  # at the edge, and in the middle
        old = by_x(strip)[x]
        old.swappable = False
        assert strip.swap_now(old)
        assert strip.swap_now(old)  # asking twice is fine
        frame(strip, clock)
        new = by_x(strip)[x]
        assert new is not old and new.transition.old is old
        assert new.meta_tile.resource_filename != old.meta_tile.resource_filename


def test_swap_now_without_a_match_or_tile(tile_type, clock):
    Fake = tile_type("fake")
    strip = make_strip([meta("only")], swap=(1.0, 1.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    assert not strip.swap_now(by_x(strip)[400])
    assert not strip.swap_now(Fake(meta("stranger"), 0.0, HEIGHT, None))


def test_swap_now_waits_while_paused(tile_type, clock):
    tile_type("fake")
    strip = make_strip(square_metas(), swap=(100.0, 100.0), margin=MARGIN)
    frame(strip, clock, 0.0)
    old = by_x(strip)[400]
    strip.pause()
    assert strip.swap_now(old)
    frame(strip, clock)
    assert by_x(strip)[400] is old
    strip.resume()
    frame(strip, clock)
    assert by_x(strip)[400] is not old


# ----------------------------------------------------------------------
# Swapping to a wider or narrower asset
# ----------------------------------------------------------------------
def contiguous(tiles):
    tiles = sorted(tiles, key=lambda t: t.x)
    return all(b.x == pytest.approx(a.right) for a, b in itertools.pairwise(tiles))


def resize_swap(tile_type, clock, direction=1.0, room_seconds=1.0):
    """A strip of 100 px squares and 150 px wide tiles, and the tile at x = 400 swapped for the other kind."""
    tile_type("fake")
    random.seed(3)
    strip = make_strip([meta("square"), meta("wide", width=150)], swap=(100.0, 100.0),
                       tolerance=0.6, room_seconds=room_seconds)
    frame(strip, clock, 0.0)
    if direction < 0:
        strip.scroll(-1e-9)  # scrolling right from now on
    old = min(strip.tiles, key=lambda t: abs(t.x - 400))
    left = [t for t in strip.tiles if t.x < old.x]
    right = [t for t in strip.tiles if t.x > old.x]
    start = {id(t): t.x for t in strip.tiles}
    assert strip.swap_now(old)
    frame(strip, clock)
    new = next(t for t in strip.tiles if t.transition is not None and t.transition.old is old)
    return strip, old, new, left, right, start


def test_a_different_width_moves_the_tiles_coming_in(tile_type, clock):
    strip, old, new, left, right, start = resize_swap(tile_type, clock)
    change = new.width - old.width
    assert abs(change) == 50
    assert new.x == pytest.approx(old.x) and len(strip.rooms) == 1  # scrolling left: keeps its left edge
    strip.scroll(0.0, frames=30)  # half of make room seconds: half way, eased
    assert right[0].x == pytest.approx(start[id(right[0])] + change / 2)
    strip.scroll(0.0, frames=30)
    assert strip.rooms == []
    assert all(t.x == pytest.approx(start[id(t)] + change) for t in right if t in strip.tiles)
    assert all(t.x == pytest.approx(start[id(t)]) for t in left)  # the leaving side doesn't move
    assert contiguous(strip.tiles)


def test_scrolling_right_moves_the_tiles_on_the_left(tile_type, clock):
    strip, old, new, left, right, start = resize_swap(tile_type, clock, direction=-1.0)
    change = new.width - old.width
    assert new.right == pytest.approx(old.right)
    strip.scroll(0.0, frames=60)
    assert all(t.x == pytest.approx(start[id(t)] - change) for t in left if t in strip.tiles)
    assert all(t.x == pytest.approx(start[id(t)]) for t in right)
    assert contiguous(strip.tiles)


def test_make_room_seconds_of_zero_moves_them_at_once(tile_type, clock):
    strip, *_ = resize_swap(tile_type, clock, room_seconds=0.0)
    assert strip.rooms == [] and contiguous(strip.tiles)


def test_the_room_carries_on_after_the_swapped_tile_leaves(tile_type, clock):
    strip, _, new, *_ = resize_swap(tile_type, clock)
    strip.scroll(new.right + 1.0, frames=1)  # the swapped tile scrolls off and is culled
    assert new not in strip.tiles and len(strip.rooms) == 1 and strip.rooms[0].anchor is None
    strip.scroll(0.0, frames=60)
    assert strip.rooms == [] and contiguous(strip.tiles)


# ----------------------------------------------------------------------
# History and rolling back
# ----------------------------------------------------------------------
def history_strip(n=6, history=10):
    from src.HorizontalStrip import HorizontalStrip, StripConfig
    from src.Tile import TileContext
    strip = HorizontalStrip(TileContext(), StripConfig(gap_px=0, swap_seconds=(0.0, 0.0), swap_edge_margin=MARGIN,
                                                       scroll_ease_seconds=0.0, history=history))
    strip.set_meta_tiles(square_metas(n))
    strip.resize(WIDTH, HEIGHT)
    return strip


def swap(strip, clock, x=500):
    """Swap the tile at `x` now and finish its transition; returns the new tile."""
    assert strip.swap_now(by_x(strip)[x])
    frame(strip, clock)
    frame(strip, clock, clock.now + 5.0)
    return by_x(strip)[x]


def names(metas):
    return [m.resource_filename for m in metas]


def test_swaps_keep_a_history_and_roll_back(tile_type, clock, use_settings):
    use_settings({"tile transition": {"type": "none"}})
    tile_type("fake")
    strip = history_strip(history=3)
    frame(strip, clock, 0.0)
    seen = [by_x(strip)[500].meta_tile.resource_filename]
    for _ in range(4):
        seen.append(swap(strip, clock).meta_tile.resource_filename)
    tile = by_x(strip)[500]
    assert names(tile.history) == seen[1:4]  # the last three before it
    assert strip.roll_back(tile)
    frame(strip, clock)
    back = by_x(strip)[500]
    assert back.meta_tile.resource_filename == seen[3] and names(back.history) == seen[1:3]
    assert tile.removed_called
    # Twice before it shows: two steps back
    assert strip.roll_back(back) and strip.roll_back(back)
    frame(strip, clock)
    assert by_x(strip)[500].meta_tile.resource_filename == seen[1] and by_x(strip)[500].history == []
    assert not strip.roll_back(by_x(strip)[500])
    # Swapping on from a rolled-back tile remembers it
    assert names(swap(strip, clock).history) == [seen[1]]
    # Neighbours keep their own (empty) history
    assert by_x(strip)[400].history == []


def test_roll_back_replaces_a_swap_on_its_way_and_skips_a_missing_file(tile_type, clock, use_settings):
    use_settings({"tile transition": {"type": "none"}})
    Fake = tile_type("fake")
    strip = history_strip()
    frame(strip, clock, 0.0)
    first = by_x(strip)[500].meta_tile
    second = swap(strip, clock).meta_tile
    swap(strip, clock)
    tile = by_x(strip)[500]
    Fake.start_ready = False
    strip.swap_now(tile)
    on_its_way = strip.swapper.pending[tile]
    assert strip.roll_back(tile)
    assert on_its_way.removed_called and strip.swapper.pending[tile].meta_tile is second
    strip.swapper.pending[tile].load_failed = True  # e.g. archived since
    frame(strip, clock)
    assert by_x(strip)[500] is tile and tile.history == [first]
    Fake.start_ready = True
    assert strip.roll_back(tile)
    frame(strip, clock)
    assert by_x(strip)[500].meta_tile is first


def test_roll_back_respects_the_video_cap(tile_type, clock, use_settings):
    use_settings({"tile transition": {"type": "none"}})
    Fake = tile_type("fake")
    strip = history_strip()
    frame(strip, clock, 0.0)
    tile = swap(strip, clock)
    Fake.allow = False
    assert not strip.roll_back(tile) and not strip.swapper.pending


def test_no_history(tile_type, clock, use_settings):
    use_settings({"tile transition": {"type": "none"}})
    tile_type("fake")
    strip = history_strip(history=0)
    frame(strip, clock, 0.0)
    assert swap(strip, clock).history == [] and not strip.roll_back(by_x(strip)[500])


def test_the_setting(use_settings):
    from src.HorizontalStrip import strip_config
    assert strip_config().history == 10
    use_settings({"tile history": -3})
    assert strip_config().history == 0
