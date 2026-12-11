"""Tiles slowing or stopping their strip's scroll (Tile.scroll_factor), and long videos doing so."""

import itertools

import pytest

from src.TileVideo import TileVideo
from helpers import make_strip, meta

WIDTH = 1000


@pytest.fixture
def Holding(tile_type):  # noqa: N802 (a class)
    """
    A fake tile type whose instances hold the scroll by their `hold` attribute
    (1.0 = not at all); 0.0 also stops the scroll, in the middle of the screen.
    """
    Fake = tile_type("fake")
    Fake.hold = 1.0
    Fake.scroll_factor = lambda self, now: self.hold
    Fake.stops_scroll = lambda self: self.hold == 0.0
    return Fake


def entering_tile(strip):
    """The first tile that hasn't fully come in past the right edge yet."""
    return next(t for t in strip.tiles if t.x > 0 and t.right > WIDTH)


def centre(tile):
    return tile.x + tile.width / 2


def scroll_until_stopped(strip, tile, dx=5.0, limit=1000):
    """Scroll until the strip stands still; returns how far `tile` moved each frame."""
    steps = []
    for _ in range(limit):
        before = tile.x
        strip.scroll(dx)
        if strip.speed_factor == 0.0:
            return steps
        steps.append(abs(tile.x - before))
    raise AssertionError("the strip never stopped")


def test_a_tile_stops_the_strip_in_the_middle(Holding):
    strip = make_strip([meta("a")])  # 100 px wide tiles; no easing
    tile = entering_tile(strip)
    tile.hold = 0.0
    scroll_until_stopped(strip, tile)
    assert centre(tile) == pytest.approx(WIDTH / 2)
    stopped_at = [t.x for t in strip.tiles]
    strip.scroll(5.0)
    assert [t.x for t in strip.tiles] == stopped_at

    tile.hold = 1.0  # done: the strip moves on
    strip.scroll(5.0)
    assert tile.x == pytest.approx(stopped_at[strip.tiles.index(tile)] - 5.0)
    assert strip.speed_factor == 1.0


def test_it_brakes_smoothly_into_the_middle(Holding):
    strip = make_strip([meta("a")], ease=1.0)  # 60 frames from full speed to a stop
    tile = entering_tile(strip)
    tile.hold = 0.0
    steps = scroll_until_stopped(strip, tile)
    assert centre(tile) == pytest.approx(WIDTH / 2, abs=0.5)
    braking = steps[next(i for i, step in enumerate(steps) if step < 5.0 - 1e-9):]
    assert all(b <= a + 1e-9 for a, b in itertools.pairwise(braking)), "only slows down"
    assert 55 <= len(braking) <= 65  # about the ease time
    assert max(a - b for a, b in itertools.pairwise(braking)) < 0.2  # no sudden jolt


def test_reversed_scroll_stops_in_the_middle_too(Holding):
    strip = make_strip([meta("a")], ease=0.5)
    strip.scroll(-5.0)  # fills the left buffer
    tile = next(t for t in reversed(strip.tiles) if t.right <= 0)
    tile.hold = 0.0
    scroll_until_stopped(strip, tile, -5.0)
    assert centre(tile) == pytest.approx(WIDTH / 2, abs=0.5)


@pytest.mark.parametrize("width", [950, 1500])
def test_wide_tiles_stop_in_the_middle(Holding, width):
    strip = make_strip([meta("wide", width=width)], ease=1.0)
    while len(strip.tiles) < 2 or strip.tiles[-1].x <= WIDTH:
        strip.scroll(5.0)
    tile = strip.tiles[-1]
    tile.hold = 0.0
    scroll_until_stopped(strip, tile)
    assert centre(tile) == pytest.approx(WIDTH / 2, abs=0.5)


def test_a_tile_that_stops_stopping_lets_the_strip_speed_up(Holding):
    """e.g. a video that played through before it got to the middle."""
    strip = make_strip([meta("a")], ease=1.0)
    tile = entering_tile(strip)
    tile.hold = 0.0
    while strip.speed_factor > 0.5:
        strip.scroll(5.0)
    tile.hold = 1.0
    factor = strip.speed_factor
    for _ in range(80):
        strip.scroll(5.0)
    assert strip.speed_factor == 1.0 > factor and centre(tile) < WIDTH / 2


def test_a_slowing_tile_scales_the_speed_from_the_middle_until_it_leaves(Holding):
    strip = make_strip([meta("a")])
    tile = entering_tile(strip)
    tile.hold = 0.5  # slows, but doesn't stop: no braking
    while centre(tile) > WIDTH / 2 + 0.5:
        strip.scroll(4.0)
        assert strip.speed_factor == 1.0
    x = tile.x
    strip.scroll(4.0)
    assert tile.x == pytest.approx(x - 2.0)
    # It keeps holding until its centre leaves the screen, then the speed is back to normal
    while centre(tile) >= 0:
        strip.scroll(4.0)
    strip.scroll(4.0)
    assert strip.speed_factor == 1.0


# ----------------------------------------------------------------------
# Long videos
# ----------------------------------------------------------------------
@pytest.fixture
def video(monkeypatch):
    """A TileVideo without a player, `length` seconds long."""
    def make(length: float) -> TileVideo:
        v = TileVideo.__new__(TileVideo)
        v.played_once = False
        v._hold_started = None
        v._hold_expired = False
        v._videoFilePath = "long.mp4"
        monkeypatch.setattr(v, "duration_seconds", lambda: length)
        return v
    return make


def test_a_long_video_stops_the_scroll_until_it_has_played(use_settings, video):
    use_settings({"tile video": {"stop scroll min length": 10, "stop scroll max seconds": 0}})
    v = video(30.0)
    assert v.stops_scroll() and v._hold_started is None  # asking doesn't start the time limit
    assert v.scroll_factor(100.0) == 0.0
    assert v.scroll_factor(1000.0) == 0.0  # no time limit
    v.played_once = True
    assert v.scroll_factor(1001.0) == 1.0


@pytest.mark.parametrize("length", [0.0, 9.9])  # duration not known yet, or too short
def test_short_videos_dont_stop_the_scroll(use_settings, video, length):
    use_settings({"tile video": {"stop scroll min length": 10}})
    assert video(length).scroll_factor(0.0) == 1.0
    assert not video(length).stops_scroll()


def test_stopping_the_scroll_can_be_turned_off(use_settings, video):
    use_settings({"tile video": {"stop scroll min length": -1}})
    assert video(600.0).scroll_factor(0.0) == 1.0


def test_a_video_holds_the_scroll_at_most_max_seconds(use_settings, video):
    use_settings({"tile video": {"stop scroll min length": 10, "stop scroll max seconds": 60}})
    v = video(600.0)
    assert v.scroll_factor(100.0) == 0.0
    assert v.scroll_factor(159.0) == 0.0
    assert v.scroll_factor(160.0) == 1.0
    assert v.scroll_factor(161.0) == 1.0  # and it doesn't start holding again
    assert not v.stops_scroll()
