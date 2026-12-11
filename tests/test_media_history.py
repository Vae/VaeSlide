"""The media history (.media_history.txt): every asset shown, one per line."""

import logging
import os
import types

import pytest

import src.HorizontalStrip as strip_module
import src.SingleScene as single_module
from src.HorizontalStrip import HorizontalStrip, StripConfig
from src.MediaHistory import MediaHistory
from src.SingleScene import SingleConfig, SingleScene
from src.Tile import TileContext
from helpers import meta

WIDTH, HEIGHT = 1000, 100  # 100 x 100 tiles: ten on screen, one in the buffer past the right edge


@pytest.fixture
def clock(monkeypatch):
    c = types.SimpleNamespace(now=0.0)
    fake = types.SimpleNamespace(monotonic=lambda: c.now)
    monkeypatch.setattr(strip_module, "time", fake)
    monkeypatch.setattr(single_module, "time", fake)
    return c


@pytest.fixture
def history(tmp_path):
    return MediaHistory(str(tmp_path / ".media_history.txt"))


def lines(history):
    with open(history.path, encoding="utf-8") as f:
        return f.read().splitlines()


def strip_with(history, metas, swap=(0.0, 0.0)):
    strip = HorizontalStrip(TileContext(history=history),
                            StripConfig(gap_px=0, swap_seconds=swap, swap_edge_margin=100))
    strip.set_meta_tiles(metas)
    strip.resize(WIDTH, HEIGHT)
    return strip


def test_records_one_line_per_asset_in_order(history):
    history.record(meta("C:/pics/a.png"))
    history.record(meta("maze:0"))
    history.record(meta("C:/pics/a.png"))
    assert lines(history) == ["C:/pics/a.png", "maze:0", "C:/pics/a.png"]
    with open(history.path, "rb") as f:
        assert b"\r" not in f.read()  # LF, like every text file here


def test_a_strip_records_each_tile_once_when_it_is_shown(tile_type, history, clock):
    tile_type("fake")
    strip = strip_with(history, [meta(f"m{i}") for i in range(30)])
    strip.scroll(0.0)
    on_screen = [t for t in strip.tiles if t.right > 0 and t.x < WIDTH]
    assert lines(history) == [t.meta_tile.resource_filename for t in on_screen]  # not the buffer tile
    for _ in range(20):
        strip.scroll(5.0)  # the buffer tile comes in
    assert len(lines(history)) == len(on_screen) + 1
    assert lines(history)[-1] == strip.tiles[-2].meta_tile.resource_filename


def test_a_tile_is_recorded_once_its_picture_has_loaded(tile_type, history, clock):
    Fake = tile_type("fake")
    Fake.start_ready = False
    strip = strip_with(history, [meta("a")])
    strip.scroll(0.0)
    assert not os.path.exists(history.path)  # on screen, but nothing to see yet
    strip.tiles[3].ready = True
    strip.scroll(0.0)
    strip.scroll(0.0)
    assert lines(history) == ["a"]


def test_swaps_are_recorded(tile_type, history, clock, use_settings):
    use_settings({"tile transition": {"type": "none"}})
    tile_type("fake")
    strip = strip_with(history, [meta(f"m{i}") for i in range(4)])
    strip.scroll(0.0)
    before = len(lines(history))
    tile = next(t for t in strip.tiles if t.x == 500)
    assert strip.swap_now(tile)
    strip.scroll(0.0)
    strip.scroll(0.0)
    new = next(t for t in strip.tiles if t.x == 500)
    assert new is not tile and lines(history)[before:] == [new.meta_tile.resource_filename]


def test_single_mode_records_each_tile_it_shows(tile_type, history, clock, use_settings):
    use_settings({"tile transition": {"type": "none"}})
    tile_type("fake")
    scene = SingleScene(TileContext(history=history), SingleConfig(None, None, (1.0, 1.0), 0.0))
    scene.set_meta_tiles([meta(f"m{i}") for i in range(4)])
    scene.resize(WIDTH, HEIGHT)
    shown = []
    for _ in range(100):
        clock.now += 0.1
        scene.tick()
        if scene.tile is not None and (not shown or shown[-1] is not scene.tile):
            shown.append(scene.tile)
    assert len(shown) >= 3 and lines(history) == [t.meta_tile.resource_filename for t in shown]


def test_without_a_history_nothing_is_written(tile_type, clock, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tile_type("fake")
    strip = HorizontalStrip(TileContext(), StripConfig(gap_px=0, swap_seconds=(0.0, 0.0), swap_edge_margin=100))
    strip.set_meta_tiles([meta("a")])
    strip.resize(WIDTH, HEIGHT)
    strip.scroll(0.0)
    assert not list(tmp_path.glob("*history*")) and all(not t.recorded for t in strip.tiles)


def test_a_write_failure_is_logged_once_and_recording_stops(tmp_path, caplog):
    history = MediaHistory(str(tmp_path / "missing folder" / ".media_history.txt"))
    with caplog.at_level(logging.WARNING):
        history.record(meta("a"))
        history.record(meta("b"))
    assert caplog.text.count("Could not write to the media history") == 1
