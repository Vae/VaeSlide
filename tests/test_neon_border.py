"""
The neon border (src/TileShaderNeonBorder.py) and what every overlay shader
does: drawn over the tiles, kept through swaps, and following the tile's slot.
"""

import random
import types
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor

import helpers
import src.HorizontalStrip as strip_module
from src import TileShaders, Transitions
from src.TileFocus import FocusConfig, TileFocus
from src.TileShaderHueRotate import HueRotateShader
from src.TileShaderNeonBorder import MAX_SEGMENTS, NeonBorderShader, neon_colors
from src.TileShaders import shaders_config
from src.TileShaderTypes import TILE_SHADERS
from helpers import make_strip, meta, mismatch, pixels

W, H = 200, 100
X, Y = 30, 20
CANVAS = (W + 2 * X, H + 2 * Y)


def only_border(use_settings, **values):
    use_settings({"tile shaders": {
        **{name: {"enabled": False} for name in TILE_SHADERS},
        "neon border": {"enabled": True, "chance": 1.0, **values},
    }})


def border(seed=0) -> NeonBorderShader:
    return NeonBorderShader(shaders_config().shaders["neon border"], random.Random(seed))


@pytest.fixture
def clock(monkeypatch):
    c = types.SimpleNamespace(now=0.0)
    monkeypatch.setattr(strip_module, "time", types.SimpleNamespace(monotonic=lambda: c.now))
    return c


# ----------------------------------------------------------------------
# Settings, colours and movement
# ----------------------------------------------------------------------
def test_config_validation(use_settings):
    only_border(use_settings, segments=[0, 99], speed=[-1, 2], trail=5, thickness=0, bloom=-1,
                **{"idle brightness": 3})
    cfg = shaders_config().shaders["neon border"]
    assert cfg.segments == (1, MAX_SEGMENTS) and cfg.speed == (0.0, 2.0)
    assert (cfg.trail, cfg.thickness, cfg.bloom, cfg.idle) == (1.0, 0.001, 0.0, 1.0)


def test_segment_counts_and_colours_are_random(use_settings):
    only_border(use_settings, segments=[1, 3])
    borders = [border(seed) for seed in range(60)]
    assert {len(b.colors) for b in borders} == {1, 2, 3}
    assert len({b.colors[0] for b in borders}) == 60


@pytest.mark.parametrize("seed", range(20))
def test_colours_are_bright_and_saturated(seed):
    for color in neon_colors(MAX_SEGMENTS, random.Random(seed)):
        assert max(color) == pytest.approx(1.0) and min(color) <= 0.13


def test_lights_move_forward_at_their_speed(use_settings, tile_type):
    only_border(use_settings, speed=0.6)
    tile = tile_type("fake")(meta("a", W, H), 0.0, H, None)  # perimeter: 6 tile heights
    shader = border()
    shader.phase = 0.5
    shader.tick(tile, 10.0, True)
    assert shader.phase == 0.5
    shader.tick(tile, 12.0, True)
    assert shader.phase == pytest.approx(0.7)
    shader.tick(tile, 11.0, True)  # the clock stepped back (a swap away from a focused tile)
    assert shader.phase == pytest.approx(0.7)
    shader.tick(tile, 16.0, True)
    assert shader.phase == pytest.approx(0.2)  # wraps around


# ----------------------------------------------------------------------
# Swapping
# ----------------------------------------------------------------------
@pytest.mark.parametrize("transition", ["fade", "none"])
def test_a_swap_hands_the_border_over(use_settings, tile_type, transition):
    use_settings({"tile transition": {"type": transition}})
    Fake = tile_type("fake")
    old, new = (Fake(meta(n, W, H), 0.0, H, None) for n in "ab")
    kept, dropped = border(1), border(2)
    hues = [HueRotateShader(shaders_config().shaders["hue rotate"], random.Random(0)) for _ in range(2)]
    old.shaders, new.shaders = [hues[0], kept], [hues[1], dropped]
    Transitions.begin(new, old, now=0.0)
    assert new.shaders == [hues[1], kept] and old.shaders == [hues[0]]


def test_a_tile_without_a_border_does_not_gain_one(tile_type):
    Fake = tile_type("fake")
    old, new = (Fake(meta(n, W, H), 0.0, H, None) for n in "ab")
    new.shaders = [border()]
    Transitions.begin(new, old, now=0.0)
    assert new.shaders == []


@pytest.mark.parametrize("direction", [1.0, -1.0])
def test_the_slot_resizes_smoothly_with_the_neighbours(tile_type, clock, direction):
    tile_type("fake")
    random.seed(3)
    strip = make_strip([meta("square"), meta("wide", width=150)], swap=(100.0, 100.0), tolerance=0.6)
    strip.scroll(direction * 1e-9)
    old = min(strip.tiles, key=lambda t: abs(t.x - 400))
    before = strip.slot_rect(old)
    assert before == QRectF(old.x, 0.0, old.width, old.height)
    assert strip.swap_now(old)
    strip.scroll(0.0, frames=0.0)
    index = next(i for i, t in enumerate(strip.tiles) if t.transition is not None)
    new = strip.tiles[index]
    assert new.width != old.width

    def slot():
        rect = strip.slot_rect(new)
        # Always reaches exactly to the neighbours
        assert rect.left() == pytest.approx(strip.tiles[index - 1].right)
        assert rect.right() == pytest.approx(strip.tiles[index + 1].x)
        return rect.width()

    assert slot() == pytest.approx(old.width)
    strip.scroll(0.0, frames=30)
    assert slot() == pytest.approx((old.width + new.width) / 2)
    strip.scroll(0.0, frames=30)
    assert slot() == pytest.approx(new.width)


# ----------------------------------------------------------------------
# Drawing
# ----------------------------------------------------------------------
@pytest.fixture
def plain_type(tile_type):
    Plain = tile_type("plain")

    def draw(self, painter):
        painter.fillRect(QRectF(self.x, 0, self.width, self.height), QColor(getattr(self, "color", "black")))

    Plain.draw = draw
    return Plain


def bordered(plain_type, phase=0.0, colors=((1.0, 0.0, 0.0),), x=X):
    tile = plain_type(meta("a", W, H), float(x), H, None)
    shader = border()
    shader.colors, shader.phase = list(colors), phase
    tile.shaders = [shader]
    return tile


def paint_bordered(tile):
    def paint(painter):
        tile.paint(painter)
        TileShaders.draw_overlays(painter, tile, Transitions.tile_rect(tile))
    return paint


def test_nothing_is_drawn_without_gl(qapp, plain_type):
    tile = bordered(plain_type)
    tile.color = "gray"
    assert mismatch(helpers.render_raster(paint_bordered(tile), CANVAS, (0, Y)),
                    helpers.render_raster(tile.draw, CANVAS, (0, Y)), tolerance=0) == 0.0


def test_an_overlay_leaves_the_tiles_texture_cacheable(plain_type):
    tile = bordered(plain_type)
    tile.content_key = lambda: "a"
    assert TileShaders.paint_key(tile) == "a"


def red(image) -> np.ndarray:
    return pixels(image)[Y - 10:Y + H + 10, X - 10:X + W + 10, 2]  # BGRA; 10 px around the tile


def test_the_light_runs_clockwise_with_its_trail_behind(gl, use_settings, plain_type):
    only_border(use_settings, trail=0.5, thickness=0.04, bloom=0.05, **{"idle brightness": 0.0})
    # The perimeter is about 600 px, so a head at 1/6 is in the middle of the top side
    image = red(helpers.render_gl(paint_bordered(bordered(plain_type, 1 / 6)), CANVAS, (0, Y)))
    top, middle = image[12], 10 + W // 2
    assert top[middle - 5] > 200                          # the light
    assert 5 < top[middle - 80] < top[middle - 30] < 200  # its trail fades out to the left
    assert top[middle + 15] == 0                          # nothing ahead of it
    # Half way between the top left and bottom right corners, the right side; then the bottom, then the left
    for phase, (row, column), step in [(250 / 600, (10 + H // 2, 10 + W - 2), (-1, 0)),
                                       (400 / 600, (10 + H - 2, middle), (0, 1)),
                                       (550 / 600, (10 + H // 2, 12), (1, 0))]:
        image = red(helpers.render_gl(paint_bordered(bordered(plain_type, phase)), CANVAS, (0, Y)))
        assert image[row + 6 * step[0], column + 6 * step[1]] > 200
        assert image[row - 15 * step[0], column - 15 * step[1]] == 0


def test_the_glow_reaches_just_outside_the_tile(gl, use_settings, plain_type):
    only_border(use_settings, bloom=0.05)
    image = red(helpers.render_gl(paint_bordered(bordered(plain_type, 1 / 6)), CANVAS, (0, Y)))
    at = 10 + W // 2 - 5
    assert image[10, at] > image[7, at] > 0 and image[3, at] == 0  # 5 px of bloom
    assert image[10 + H // 2, 10 + W // 2] == 0                    # and nothing in the middle of the tile


def test_the_border_shows_on_white(gl, plain_type):
    tile = bordered(plain_type, 1 / 6)
    tile.color = "white"
    b, g, r, _ = pixels(helpers.render_gl(paint_bordered(tile), CANVAS, (0, Y)))[Y, X + W // 2 - 5]
    assert r > 240 and g < 190 and b < 190


def test_the_strip_draws_borders_over_the_neighbours(gl, plain_type, clock):
    strip = make_strip([meta("a", type="plain")], width=300, height=100)
    for tile in strip.tiles:
        tile.shaders = []
    tile = strip.tiles[1]  # x = 100..200, and the next tile is drawn after it
    shader = border()
    shader.colors, shader.phase = [(1.0, 0.0, 0.0)], 0.375  # middle of the right side
    tile.shaders = [shader]
    image = pixels(helpers.render_gl(strip.draw, (300, 100)))
    assert image[45, 201, 2] > 20


def test_the_focused_tile_keeps_its_border(gl, plain_type, clock):
    strip = make_strip([meta("a", type="plain")], width=300, height=100)
    tile = strip.tiles[0]
    shader = border()
    shader.colors, shader.phase = [(1.0, 0.0, 0.0)], 0.375
    tile.shaders = [shader]
    layer: Any = types.SimpleNamespace(layout=strip, y=0)
    focus = TileFocus(tile, layer, QRectF(0, 0, 300, 300), FocusConfig(True, 5.0, 1.0, 0.0, 0.0))
    focus.zoom = 1.0
    image = pixels(helpers.render_gl(focus.draw_tile, (300, 300)))
    assert image[140, 298, 2] > 200
