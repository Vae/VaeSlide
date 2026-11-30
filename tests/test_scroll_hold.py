"""Tiles slowing or stopping their strip's scroll (Tile.scroll_factor), and long videos doing so."""

import pytest

from src.TileVideo import TileVideo
from helpers import make_strip, meta

WIDTH = 1000


@pytest.fixture
def Holding(tile_type):  # noqa: N802 (a class)
    """A fake tile type whose instances hold the scroll by their `hold` attribute (1.0 = not at all)."""
    Fake = tile_type("fake")
    Fake.hold = 1.0
    Fake.scroll_factor = lambda self, now: self.hold
    return Fake


def entering_tile(strip):
    """The first tile that hasn't fully come in past the right edge yet."""
    return next(t for t in strip.tiles if t.x > 0 and t.right > WIDTH)


def test_a_tile_stops_the_strip_once_fully_on_screen(Holding):
    strip = make_strip([meta("a")])  # 100 px wide tiles
    tile = entering_tile(strip)
    tile.hold = 0.0
    for _ in range(100):
        strip.scroll(5.0)
    assert WIDTH - tile.width - 5.0 < tile.x <= WIDTH - tile.width  # stopped as soon as it was fully in
    assert strip.speed_factor == 0.0
    stopped_at = [t.x for t in strip.tiles]
    strip.scroll(5.0)
    assert [t.x for t in strip.tiles] == stopped_at

    tile.hold = 1.0  # done: the strip moves on
    strip.scroll(5.0)
    assert tile.x == pytest.approx(stopped_at[strip.tiles.index(tile)] - 5.0)
    assert strip.speed_factor == 1.0


def test_a_slowing_tile_scales_the_speed_until_it_leaves(Holding):
    strip = make_strip([meta("a")])
    tile = entering_tile(strip)
    tile.hold = 0.5
    while tile.right > WIDTH:
        strip.scroll(4.0)
    x = tile.x
    strip.scroll(4.0)
    assert tile.x == pytest.approx(x - 2.0)
    # It keeps holding until its centre leaves the screen, then the speed is back to normal
    while tile.x + tile.width / 2 >= 0:
        strip.scroll(4.0)
    strip.scroll(4.0)
    assert strip.speed_factor == 1.0


def test_easing_to_a_stop_keeps_holding_while_the_centre_is_on_screen(Holding):
    strip = make_strip([meta("wide", width=950)], ease=1.0)  # 60 frames from full speed to a stop
    tile = entering_tile(strip)
    tile.hold = 0.0
    frames = 0
    while strip.speed_factor > 0.0:
        strip.scroll(5.0)
        frames += 1
    assert frames <= 61 + (WIDTH + 100) // 5  # time to come fully on screen, then the ease
    # It slid partly off the left edge while slowing down, but kept the strip stopped
    assert tile.x < 0 <= tile.x + tile.width / 2
    x = tile.x
    strip.scroll(5.0)
    assert tile.x == x

    tile.hold = 1.0
    strip.scroll(5.0)
    assert 0.0 < strip.speed_factor < 0.1  # speeds back up gradually


def test_a_tile_wider_than_the_screen_holds_once_it_covers_it(Holding):
    strip = make_strip([meta("huge", width=1500)])
    while len(strip.tiles) < 2:  # the next one spawns once the first leaves room in the buffer
        strip.scroll(5.0)
    tile = entering_tile(strip)
    tile.hold = 0.0
    for _ in range(400):
        strip.scroll(5.0)
    assert tile.x <= 0 and tile.right >= WIDTH
    assert strip.speed_factor == 0.0


def test_reversed_scroll_holds_too(Holding):
    strip = make_strip([meta("a")])
    strip.scroll(-5.0)  # fills the left buffer
    tile = next(t for t in reversed(strip.tiles) if t.right <= 0)
    tile.hold = 0.0
    for _ in range(100):
        strip.scroll(-5.0)
    assert 0 <= tile.x < 5.0
    assert strip.speed_factor == 0.0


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
    assert v.scroll_factor(100.0) == 0.0
    assert v.scroll_factor(1000.0) == 0.0  # no time limit
    v.played_once = True
    assert v.scroll_factor(1001.0) == 1.0


@pytest.mark.parametrize("length", [0.0, 9.9])  # duration not known yet, or too short
def test_short_videos_dont_stop_the_scroll(use_settings, video, length):
    use_settings({"tile video": {"stop scroll min length": 10}})
    assert video(length).scroll_factor(0.0) == 1.0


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
