"""
Tile shaders (src/TileShaders.py): settings, assignment, animation clocks,
and on OpenGL, what they draw, including inside other transitions.

The GL tests skip under the default offscreen platform; run them with
    $env:QT_QPA_PLATFORM='windows'; .venv\\Scripts\\python -m pytest tests/test_tile_shaders.py
"""

import math
import random
from typing import Any

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage

import helpers
from src import GLContext, TileShaders, Transitions
from src.HorizontalStrip import HorizontalStrip, StripConfig
from src.Tile import TileContext
from src.TileShaderDevelop import DevelopShader
from src.TileShaderHueRotate import HueRotateShader
from src.TileShaderLightSweep import LightSweepShader
from src.TileShaderPanZoom import PanZoomShader
from src.TileShaders import OneShotShader, shaders_config
from src.TileShaderShockwave import ShockwaveShader
from src.TileShaderTypes import TILE_SHADERS
from src.TransitionMask import MaskTransition
from src.TransitionSpin import SpinTransition
from src.TransitionStarSwipe import StarSwipeTransition
from src.TransitionZoom import ZoomTransition
from helpers import make_strip, meta, mismatch, pixels

W, H = 160, 90
X, Y = 20, 5      # the tile sits away from the origin, with a translated painter, like in a layer
CANVAS = (W + 2 * X, H + 2 * Y)


def all_on(use_settings, **overrides):
    """Every shader enabled with chance 1, plus per-shader overrides, e.g. shockwave={"seconds": 1}."""
    section: dict[str, Any] = {"enabled": True}
    for name in TILE_SHADERS:
        section[name] = {"enabled": True, "chance": 1.0, **overrides.get(name.replace(" ", "_"), {})}
    use_settings({"tile shaders": section})


def every_shader(**values) -> dict:
    """The same settings for every tile shader, e.g. every_shader(chance=0.0)."""
    return {name: dict(values) for name in TILE_SHADERS}


ONE_SHOTS = [cls for cls in TILE_SHADERS.values() if issubclass(cls, OneShotShader)]


def one_shot(cls, t: float):
    """A one-shot shader with defaults, started and at `t`."""
    shader = cls(shaders_config().shaders[cls.NAME], random.Random(0))
    shader.started, shader.t = 0.0, t
    if hasattr(shader, "centre"):
        shader.centre = (0.5, 0.5)
    return shader


def pan_zoom(zoom: float, pan=(0.0, 0.0)) -> PanZoomShader:
    """A pan and zoom held at one zoom and pan position (-1..1 each)."""
    shader = PanZoomShader(shaders_config().shaders["pan and zoom"], random.Random(0))
    shader.zooms, shader.pans, shader.t = (zoom, zoom), (pan, pan), 1.0
    return shader


@pytest.fixture
def quad_type(tile_type):
    """Tiles with four differently coloured quadrants, so flips, offsets and hue shifts show."""
    Quads = tile_type("quads")

    def draw(self, painter):
        a, b, c, d = getattr(self, "colors", [QColor(n) for n in ("red", "green", "blue", "yellow")])
        x, w, h = self.x, self.width / 2, self.height / 2
        painter.fillRect(QRectF(x, 0, w, h), a)
        painter.fillRect(QRectF(x + w, 0, w, h), b)
        painter.fillRect(QRectF(x, h, w, h), c)
        painter.fillRect(QRectF(x + w, h, w, h), d)

    Quads.draw = draw
    return Quads


def quads(quad_type, name="q"):
    return quad_type(meta(name, W, H), float(X), H, None)


def hue(degrees: float) -> HueRotateShader:
    shader = HueRotateShader(shaders_config().shaders["hue rotate"], random.Random(0))
    shader.start_degrees, shader.speed, shader.degrees = degrees, 0.0, degrees
    return shader


def wave(t: float) -> ShockwaveShader:
    shader = ShockwaveShader(shaders_config().shaders["shockwave"], random.Random(0))
    shader.centre, shader.started, shader.t = (0.5, 0.5), 0.0, t
    return shader


# ----------------------------------------------------------------------
# Settings and assignment
# ----------------------------------------------------------------------
def test_registry():
    assert list(TILE_SHADERS) == ["pan and zoom", "develop", "hue rotate", "shockwave", "light sweep", "neon border"]
    for name, cls in TILE_SHADERS.items():
        assert cls.NAME == name


def test_config_validation(use_settings):
    use_settings({"tile shaders": {
        "hue rotate": {"chance": 7, "degrees per second": [-20, 10]},
        "shockwave": {"chance": -1, "seconds": 0, "strength": 5, "width": 9},
    }})
    cfg = shaders_config()
    assert cfg.enabled
    hue_cfg, wave_cfg = cfg.shaders["hue rotate"], cfg.shaders["shockwave"]
    assert hue_cfg.chance == 1.0 and hue_cfg.degrees_per_second == (0.0, 10.0)
    assert wave_cfg.chance == 0.0 and wave_cfg.seconds == 0.1
    assert wave_cfg.strength == 0.2 and wave_cfg.width == 1.0


def test_new_shader_config_validation(use_settings):
    use_settings({"tile shaders": {
        "pan and zoom": {"seconds": 0, "zoom": [0.5, 9]},
        "develop": {"seconds": -3, "block size": 2, "tint": False},
        "shockwave": {"strength": -1, "width": 0},
        "light sweep": {"width": 0, "strength": 3},
    }})
    cfg = shaders_config().shaders
    assert cfg["pan and zoom"].seconds == 1.0 and cfg["pan and zoom"].zoom == (1.0, 2.0)
    assert cfg["develop"].seconds == 0.1 and cfg["develop"].block_size == 0.5 and not cfg["develop"].tint
    assert cfg["shockwave"].strength == 0.0 and cfg["shockwave"].width == 0.01
    assert cfg["light sweep"].width == 0.01 and cfg["light sweep"].strength == 1.0


def test_assign_rolls_each_enabled_shader(use_settings, quad_type):
    all_on(use_settings)
    tile = quads(quad_type)
    TileShaders.assign(tile, random.Random(1))
    assert [type(s) for s in tile.shaders] == list(TILE_SHADERS.values())


@pytest.mark.parametrize("section", [
    {"enabled": False, **every_shader(chance=1.0)},   # master switch
    every_shader(enabled=False, chance=1.0),
    every_shader(chance=0.0),
])
def test_shaders_can_be_turned_off(use_settings, quad_type, section):
    use_settings({"tile shaders": section})
    tile = quads(quad_type)
    for seed in range(20):
        TileShaders.assign(tile, random.Random(seed))
    assert tile.shaders == []


def test_chance_is_respected(use_settings, quad_type):
    use_settings({"tile shaders": {**every_shader(enabled=False), "hue rotate": {"chance": 0.25}}})
    rng = random.Random(3)
    hits = 0
    for _ in range(2000):
        tile = quads(quad_type)
        TileShaders.assign(tile, rng)
        hits += len(tile.shaders)
    assert hits / 2000 == pytest.approx(0.25, abs=0.03)


@pytest.mark.parametrize("skipped", ["video", "3d maze"])
def test_hue_rotate_skips_some_tile_types(use_settings, tile_type, skipped):
    all_on(use_settings)
    tile = tile_type(skipped)(meta("v", W, H, type=skipped), float(X), H, None)
    TileShaders.assign(tile, random.Random(0))
    assert [s.NAME for s in tile.shaders] == [name for name in TILE_SHADERS if name != "hue rotate"]


def test_strip_assigns_and_ticks_shaders(use_settings, quad_type, monkeypatch):
    all_on(use_settings, shockwave={"seconds": 2.0})
    import src.HorizontalStrip as strip_module
    clock = [10.0]
    monkeypatch.setattr(strip_module, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
    strip = make_strip([meta(f"m{i}", type="quads") for i in range(3)], width=500, height=100)
    strip.scroll(0.0)
    on_screen = [t for t in strip.tiles if 0 <= t.x + t.width / 2 <= 500]
    off_screen = [t for t in strip.tiles if t not in on_screen]
    assert on_screen and off_screen  # the leading-edge buffer holds tiles beyond the screen
    for tile in strip.tiles:
        assert [s.NAME for s in tile.shaders] == list(TILE_SHADERS)
    wave_index = list(TILE_SHADERS).index("shockwave")
    assert all(t.shaders[wave_index].active() for t in on_screen)
    assert not any(t.shaders[wave_index].active() for t in off_screen)  # waits until the tile appears
    clock[0] = 13.0
    strip.scroll(0.0)
    assert not any(t.shaders[wave_index].active() for t in on_screen)   # finished after 2 s


def test_discarded_tiles_release_their_shaders(use_settings, quad_type):
    all_on(use_settings)
    a, b = quads(quad_type, "a"), quads(quad_type, "b")
    released = []
    for tile in (a, b):
        TileShaders.assign(tile, random.Random(0))
        for shader in tile.shaders:
            shader.release = lambda tile=tile: released.append(tile)
    Transitions.begin(b, a, now=0.0)
    Transitions.release(b)  # ends the transition (releasing a), then releases b
    assert released.count(a) == released.count(b) == len(TILE_SHADERS)
    assert a.removed_called and b.removed_called


# ----------------------------------------------------------------------
# Animation clocks
# ----------------------------------------------------------------------
def test_hue_rotates_over_time(use_settings, quad_type):
    use_settings({"tile shaders": {"hue rotate": {"degrees per second": [30, 30]}}})
    shader = HueRotateShader(shaders_config().shaders["hue rotate"], random.Random(4))
    tile = quads(quad_type)
    shader.tick(tile, 100.0, False)
    start = shader.degrees
    shader.tick(tile, 102.0, False)
    assert abs(shader.speed) == 30.0
    assert (shader.degrees - start) % 360 == pytest.approx(60.0 if shader.speed > 0 else 300.0)


def test_hue_speed_zero_is_a_fixed_shift(use_settings, quad_type):
    use_settings({"tile shaders": {"hue rotate": {"degrees per second": 0}}})
    shader = HueRotateShader(shaders_config().shaders["hue rotate"], random.Random(5))
    tile = quads(quad_type)
    shader.tick(tile, 0.0, True)
    first = shader.degrees
    shader.tick(tile, 50.0, True)
    assert shader.degrees == first == shader.start_degrees


def test_one_shot_waits_for_the_tile_to_appear_and_load(use_settings, quad_type):
    use_settings({"tile shaders": {"shockwave": {"seconds": 2.0}}})
    shader = ShockwaveShader(shaders_config().shaders["shockwave"], random.Random(0))
    tile = quads(quad_type)
    tile.ready = False
    shader.tick(tile, 1.0, True)
    assert not shader.active()           # not loaded yet
    tile.ready = True
    shader.tick(tile, 2.0, False)
    assert not shader.active()           # centre not on screen yet
    shader.tick(tile, 3.0, True)
    assert shader.active() and shader.t == 0.0
    shader.tick(tile, 4.0, True)
    assert shader.t == pytest.approx(0.5)
    shader.tick(tile, 5.0, True)
    assert not shader.active() and shader.done
    shader.tick(tile, 9.0, False)        # never restarts
    assert not shader.active()


@pytest.mark.parametrize("cls", ONE_SHOTS, ids=lambda c: c.NAME)
def test_one_shots_play_once_after_the_tile_appears(use_settings, quad_type, cls):
    use_settings({"tile shaders": {cls.NAME: {"seconds": 2.0}}})
    shader = cls(shaders_config().shaders[cls.NAME], random.Random(0))
    tile = quads(quad_type)
    shader.tick(tile, 1.0, False)
    assert shader.active() == cls.SHOWN_BEFORE_START and shader.t == 0.0
    shader.tick(tile, 2.0, True)
    shader.tick(tile, 3.0, True)
    assert shader.active() and shader.t == pytest.approx(0.5)
    shader.tick(tile, 4.0, True)
    assert not shader.active() and shader.done


def test_develop_is_shown_before_it_starts(use_settings):
    shader = DevelopShader(shaders_config().shaders["develop"], random.Random(0))
    assert shader.active() and shader.started is None


def test_pan_and_zoom_moves_then_holds(use_settings, quad_type):
    use_settings({"tile shaders": {"pan and zoom": {"seconds": 10, "zoom": [1.5, 1.5]}}})
    shader = PanZoomShader(shaders_config().shaders["pan and zoom"], random.Random(1))
    tile = quads(quad_type)
    assert sorted(shader.zooms) == [1.0, 1.5]
    shader.tick(tile, 0.0, False)
    start = shader.view()
    assert shader.started is None and shader.active()  # holds its first framing until the tile appears
    shader.tick(tile, 5.0, True)
    shader.tick(tile, 10.0, True)
    middle = shader.view()
    shader.tick(tile, 15.0, True)
    end = shader.view()
    shader.tick(tile, 100.0, True)
    assert shader.view() == end and shader.active()  # keeps its last framing
    assert len({start, middle, end}) == 3
    assert {start[0], end[0]} == {1.0, 1.5}


@pytest.mark.parametrize("seed", range(20))
def test_pan_and_zoom_stays_inside_the_picture(use_settings, seed):
    use_settings({"tile shaders": {"pan and zoom": {"zoom": [1.0, 2.0]}}})
    shader = PanZoomShader(shaders_config().shaders["pan and zoom"], random.Random(seed))
    for step in range(11):
        shader.t = step / 10
        zoom, (cx, cy) = shader.view()
        half = 0.5 / zoom
        assert 1.0 <= zoom <= 2.0
        assert half - 1e-9 <= cx <= 1 - half + 1e-9 and half - 1e-9 <= cy <= 1 - half + 1e-9


def test_light_sweep_travels_sideways(use_settings):
    for seed in range(20):
        shader = LightSweepShader(shaders_config().shaders["light sweep"], random.Random(seed))
        dx, dy = shader.direction
        assert dx * dx + dy * dy == pytest.approx(1.0)
        assert abs(dx) >= math.cos(math.radians(35)) - 1e-9


# ----------------------------------------------------------------------
# Drawing without OpenGL
# ----------------------------------------------------------------------
def test_without_gl_tiles_draw_plainly(qapp, use_settings, quad_type):
    all_on(use_settings)
    shaded, plain = quads(quad_type), quads(quad_type)
    shaded.shaders = [hue(120.0), pan_zoom(1.5), one_shot(DevelopShader, 0.0),
                      wave(0.4), one_shot(LightSweepShader, 0.5)]
    a = helpers.render_raster(shaded.paint, CANVAS, (0, Y))
    b = helpers.render_raster(plain.draw, CANVAS, (0, Y))
    assert mismatch(a, b, tolerance=0) == 0.0


# ----------------------------------------------------------------------
# Drawing with OpenGL
# ----------------------------------------------------------------------
def gl_image(paint):
    return helpers.render_gl(paint, CANVAS, (0, Y))


def colour(image, x, y) -> tuple:
    c = image.pixelColor(x, y)
    return c.red(), c.green(), c.blue()


def close(a: tuple, b: tuple, tolerance=6) -> bool:
    return all(abs(p - q) <= tolerance for p, q in zip(a, b, strict=True))


# Pixel centres of the four quadrants, in canvas coordinates
QUADRANTS = [(X + W // 4, Y + H // 4), (X + 3 * W // 4, Y + H // 4),
             (X + W // 4, Y + 3 * H // 4), (X + 3 * W // 4, Y + 3 * H // 4)]


def test_hue_rotation_turns_the_colour_wheel(gl, use_settings, quad_type):
    tile = quads(quad_type)
    tile.shaders = [hue(120.0)]
    image = gl_image(tile.paint)
    # Rotating by 120 degrees about the grey axis maps red -> green -> blue -> red
    assert close(colour(image, *QUADRANTS[0]), (0, 255, 0))
    assert close(colour(image, *QUADRANTS[2]), (255, 0, 0))
    assert close(colour(image, *QUADRANTS[3]), (0, 255, 255))   # yellow -> cyan


def test_zero_hue_and_finished_shockwave_match_the_plain_tile(gl, use_settings, quad_type):
    shaded, plain = quads(quad_type), quads(quad_type)
    shaded.shaders = [hue(0.0), wave(1.0)]  # shockwave at t = 1: gone
    assert mismatch(gl_image(shaded.paint), gl_image(plain.draw)) == 0.0


def finished(cls):
    return lambda: one_shot(cls, 1.0)


@pytest.mark.parametrize("make", [finished(cls) for cls in ONE_SHOTS] + [lambda: pan_zoom(1.0, (0.7, -0.3))],
                         ids=[cls.NAME for cls in ONE_SHOTS] + ["pan and zoom at 1x"])
def test_effects_at_rest_match_the_plain_tile(gl, use_settings, quad_type, make):
    """One-shots at t = 1, and pan and zoom at 1x (where panning can't move), draw the plain tile."""
    shaded, plain = quads(quad_type), quads(quad_type)
    shaded.shaders = [make()]
    shaded.shaders[0].done = False  # draw the last frame, rather than skipping a finished effect
    assert mismatch(gl_image(shaded.paint), gl_image(plain.draw)) == 0.0


@pytest.mark.parametrize("make", [
    lambda: one_shot(DevelopShader, 0.0),
    lambda: one_shot(ShockwaveShader, 0.3),
    lambda: one_shot(LightSweepShader, 0.5),
    lambda: pan_zoom(1.5, (0.5, 0.5)),
], ids=["develop", "shockwave", "light sweep", "pan and zoom"])
def test_effects_change_the_tile_and_stay_inside_it(gl, use_settings, quad_type, make):
    shaded, plain = quads(quad_type), quads(quad_type)
    shaded.shaders = [make()]
    image, flat = gl_image(shaded.paint), gl_image(plain.draw)
    assert mismatch(image, flat) > 0.01
    outside = pixels(image).copy()
    outside[Y:Y + H, X:X + W] = 0
    assert outside[..., :3].max() == 0


def test_light_sweep_brightens_under_the_band(gl, use_settings, quad_type):
    tile = quads(quad_type)
    sweep = one_shot(LightSweepShader, 0.5)
    sweep.direction = (1.0, 0.0)  # a vertical band, in the middle of the tile at t = 0.5
    tile.shaders = [sweep]
    image = gl_image(tile.paint)
    r, g, b = colour(image, X + W // 2 - 2, Y + H // 4)  # red quadrant, at the band's centre
    assert r == 255 and g > 60 and b > 60                 # lightened towards white
    assert close(colour(image, X + 4, Y + H // 4), (255, 0, 0), tolerance=12)  # far from the band


def test_pan_and_zoom_shows_a_corner(gl, use_settings, quad_type):
    tile = quads(quad_type)
    tile.shaders = [pan_zoom(2.0, (-1.0, -1.0))]  # 2x on the top left quarter: all red
    image = gl_image(tile.paint)
    for x, y in QUADRANTS:
        assert close(colour(image, x, y), (255, 0, 0))


@pytest.mark.parametrize("gpu, expected", [(True, 138), (False, None)])
def test_tiles_load_enough_detail_for_pan_and_zoom(use_settings, quad_type, gpu, expected):
    """Closest zoom 1.3, rounded up to the 1/8 steps of texture sizes: 1.375. Without GL nothing is magnified."""
    use_settings({"tile shaders": {**every_shader(chance=0.0), "pan and zoom": {"chance": 1.0, "zoom": 1.3}}})
    heights = {}
    quad_type.set_detail_height = lambda self, height: heights.__setitem__(self, height)
    strip = HorizontalStrip(TileContext(gpu=gpu), StripConfig(gap_px=0, swap_seconds=(0, 0), swap_edge_margin=0))
    strip.set_meta_tiles([meta("a", type="quads")])
    strip.resize(300, 100)
    assert [heights[t] for t in strip.tiles] == [expected] * len(strip.tiles)
    strip.request_detail(strip.tiles[0], 200)  # zoomed in by a click as well
    assert heights[strip.tiles[0]] == (275 if gpu else 200)
    strip.resize(300, 200)
    assert heights[strip.tiles[0]] == (275 if gpu else None)


def test_pan_and_zoom_magnifies_a_larger_texture(gl, use_settings, quad_type):
    """Its input has the pixels for the closest zoom, and the shader after it works at the on-screen size."""
    tile = quads(quad_type)
    tile.shaders = [pan_zoom(1.5), hue(0.0)]
    sizes = []

    def paint(painter):
        tile.paint(painter)
        sizes.extend((s._input.size.width(), s._input.size.height()) for s in tile.shaders)

    gl_image(paint)
    assert sizes[:2] == [(W * 3 // 2, H * 3 // 2), (W, H)]


def test_pan_and_zoom_has_no_wrinkles(gl, use_settings, tile_type):
    """Evenly spaced soft stripes stay even when zoomed: no pixel columns are dropped or repeated."""
    Stripes = tile_type("stripes")
    period = 8.0  # px on screen, before the zoom

    def draw(self, painter):
        detail = 4  # the picture is finer than its texture, as a photo is
        image = QImage(W * detail, 1, QImage.Format.Format_RGB32)
        for x in range(W * detail):
            v = round(127.5 + 100 * math.sin(2 * math.pi * (x + 0.5) / detail / period))
            image.setPixelColor(x, 0, QColor(v, v, v))
        image = image.scaled(round(W * shader.detail()), 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        painter.drawImage(QRectF(self.x, 0, self.width, self.height), image)

    Stripes.draw = draw
    tile = Stripes(meta("s", W, H), float(X), H, None)
    zoom = 1.13
    shader = pan_zoom(zoom)
    tile.shaders = [shader]
    row = pixels(gl_image(tile.paint))[Y + H // 2, X:X + W, 0]
    ideal = [127.5 + 100 * math.sin(2 * math.pi * (W / 2 + (x + 0.5 - W / 2) / zoom) / period) for x in range(W)]
    assert max(abs(a - b) for a, b in zip(row[3:-3], ideal[3:-3], strict=True)) < 20


def test_shaded_tiles_stay_sharp_at_fractional_positions(gl, use_settings, quad_type):
    """The texture holds the tile's exact pixels wherever it is on the strip, and so does the screen."""
    tile = quads(quad_type)

    def stripes(painter):
        for i in range(0, W, 2):
            painter.fillRect(QRectF(tile.x + i, 0, 1, H), QColor("white"))

    tile.draw, tile.x = stripes, X + 0.5
    tile.shaders = [hue(0.0)]
    content = []

    def paint(painter):
        tile.paint(painter)
        with GLContext.native_painting(painter):
            content.append(tile.shaders[0]._input._fbo.toImage())

    on_screen = gl_image(paint)
    assert tile.x == X + 0.5
    row = pixels(content[0].convertToFormat(QImage.Format.Format_ARGB32))[H // 2, :, 0]
    assert set(row[0::2]) == {255} and set(row[1::2]) == {0}
    # And it is drawn at whole pixels, so the smooth sampling doesn't blend them
    assert set(pixels(on_screen)[Y + H // 2, X + 2:X + W - 2, 0]) <= {0, 1, 254, 255}


def test_develop_starts_as_blocks(gl, use_settings, quad_type):
    use_settings({"tile shaders": {"develop": {"block size": 0.25, "tint": False}}})
    tile = quads(quad_type)
    tile.colors = [QColor(n) for n in ("red", "red", "red", "red")]
    tile.shaders = [one_shot(DevelopShader, 0.0)]
    image = gl_image(tile.paint)
    assert close(colour(image, *QUADRANTS[0]), (255, 0, 0))  # blocks of one colour stay that colour


def test_shaders_chain_in_order(gl, use_settings, quad_type):
    tile = quads(quad_type)
    tile.shaders = [hue(120.0), hue(120.0)]  # 240 degrees: red -> blue
    image = gl_image(tile.paint)
    assert close(colour(image, *QUADRANTS[0]), (0, 0, 255))


def test_inactive_shaders_cost_nothing(gl, use_settings, quad_type, monkeypatch):
    tile = quads(quad_type)
    waiting = wave(0.0)
    waiting.started = None  # not on screen yet
    tile.shaders = [waiting]
    monkeypatch.setattr(TileShaders, "_draw_gl", lambda *a: pytest.fail("ran a shader pass"))
    gl_image(tile.paint)


def test_master_switch_off_draws_plainly(gl, use_settings, quad_type):
    use_settings({"tile shaders": {"enabled": False}})
    shaded, plain = quads(quad_type), quads(quad_type)
    shaded.shaders = [hue(120.0)]
    assert mismatch(gl_image(shaded.paint), gl_image(plain.draw)) == 0.0


# A shaded tile must follow whatever the painter does in a QPainter transition:
# transforms (zoom, perspective spin), opacity (fade, zoom) and clips (star, zoom, spin).
# With a 0-degree hue shader the shaded tile must look like the plain one.
@pytest.mark.parametrize("make, progress", [
    (lambda: ZoomTransition(), 0.4),
    (lambda: StarSwipeTransition(points=5, rng=random.Random(2)), 0.5),
    (lambda: SpinTransition(rng=random.Random(0)), 0.3),
    (lambda: SpinTransition(rng=random.Random(0)), 0.7),
])
def test_shaded_tiles_follow_painter_transitions(gl, use_settings, quad_type, make, progress):
    def draw(shaded: bool):
        old, new = quads(quad_type, "old"), quads(quad_type, "new")
        new.colors = [QColor(n) for n in ("magenta", "cyan", "white", "darkGreen")]
        if shaded:
            old.shaders, new.shaders = [hue(0.0)], [hue(0.0)]
        return gl_image(lambda p: make().draw(p, old, new, progress))

    # Edges may differ by a pixel (texture sampling vs. QPainter's own rasterising)
    assert mismatch(draw(True), draw(False), tolerance=24) < 0.03


def test_tiles_that_draw_paths_render_correctly_offscreen(gl, use_settings, tile_type):
    """QPainter's GL engine fills paths with the stencil buffer, so offscreen targets need one."""
    Blob = tile_type("blob")

    def draw(self, painter):
        painter.setBrush(QColor("red"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(self.x + 10, 10, self.width - 20, self.height - 20))

    Blob.draw = draw
    shaded, plain = Blob(meta("s", W, H), float(X), H, None), Blob(meta("p", W, H), float(X), H, None)
    shaded.shaders = [hue(0.0)]
    image = gl_image(shaded.paint)
    assert colour(image, X + 2, Y + 2) == (0, 0, 0)  # outside the ellipse, inside its bounding box
    assert mismatch(image, gl_image(plain.draw), tolerance=24) < 0.02


def test_shaded_tile_fades_with_painter_opacity(gl, use_settings, quad_type):
    tile = quads(quad_type)
    tile.shaders = [hue(120.0)]

    def paint(painter):
        painter.setOpacity(0.5)
        tile.paint(painter)

    r, g, b = colour(gl_image(paint), *QUADRANTS[0])
    assert r < 6 and abs(g - 128) <= 6 and b < 6  # green at half strength over black


def test_shaded_tile_respects_a_clip(gl, use_settings, quad_type):
    tile = quads(quad_type)
    tile.shaders = [hue(120.0)]

    def paint(painter):
        painter.setClipRect(QRectF(X, 0, W / 2, H))  # left half only
        tile.paint(painter)

    image = pixels(gl_image(paint))
    assert image[Y:Y + H, X + W // 2 + 2:X + W, :3].max() == 0
    assert image[Y + 10, X + 10, 1] > 200  # green inside (BGRA order: index 1 is green)


def test_shaded_tile_inside_a_shader_transition(gl, use_settings, quad_type):
    """Nested offscreen targets: the old tile's hue shader runs inside the mask transition's texture."""
    old, new = quads(quad_type, "old"), quads(quad_type, "new")
    old.shaders = [hue(120.0)]
    effect = MaskTransition(shape="linear", softness=0.0, rng=random.Random(0))
    image = gl_image(lambda p: effect.draw(p, old, new, 0.0))
    assert close(colour(image, *QUADRANTS[0]), (0, 255, 0))
    effect.release()


def test_transition_shaders_can_be_turned_off(gl, use_settings, quad_type, monkeypatch):
    use_settings({"tile transition": {"use shaders": False}})
    old, new = quads(quad_type, "old"), quads(quad_type, "new")
    effect = MaskTransition(shape="linear", rng=random.Random(0))
    used = []
    monkeypatch.setattr(effect, "draw_fallback", lambda *a: used.append(True))
    gl_image(lambda p: effect.draw(p, old, new, 0.5))
    assert used == [True]


def test_unchanged_content_is_not_redrawn(gl, use_settings, quad_type):
    tile = quads(quad_type)
    tile.shaders = [hue(120.0)]
    key, draws = ["a"], []
    plain_draw = tile.draw
    tile.content_key = lambda: key[0]
    tile.draw = lambda painter: (draws.append(1), plain_draw(painter))
    canvas = helpers.GLCanvas(tile.paint, CANVAS, (0, Y))
    try:
        first = canvas.grabFramebuffer()
        second = canvas.grabFramebuffer()  # same context, same key: the texture is reused
        assert len(draws) == 1 and mismatch(first, second) == 0.0
        key[0] = "b"
        canvas.grabFramebuffer()
        assert len(draws) == 2
        tile.content_key = lambda: None  # unknown: redrawn every frame
        canvas.grabFramebuffer()
        canvas.grabFramebuffer()
        assert len(draws) == 4
    finally:
        canvas.close()


def test_finished_one_shot_frees_its_texture(gl, use_settings, quad_type):
    use_settings({"tile shaders": {"shockwave": {"seconds": 1.0}}})
    tile = quads(quad_type)
    shader = ShockwaveShader(shaders_config().shaders["shockwave"], random.Random(0))
    tile.shaders = [shader]
    shader.tick(tile, 0.0, True)
    shader.tick(tile, 0.5, True)
    gl_image(tile.paint)
    before = GLContext.pending_garbage()
    shader.tick(tile, 1.5, True)  # done
    assert GLContext.pending_garbage() == before + 1
