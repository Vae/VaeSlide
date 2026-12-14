"""Single mode: choosing, timing and changing the one tile, fitting it to the screen, and the widget's clicks."""

import logging
import types

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent

import src.SingleScene as single_module
from src.Settings import SettingsError
from src import ScrollWidget, VaeScroll
from src.AssetLibrary import AssetPools
from src.ScrollWidget import EndlessScrollWidget
from src.SingleScene import SingleConfig, SingleScene, StageView, fitted_height, single_config
from src.Tile import TileContext
from src.Transitions import Transition
from src.TransitionTypes import TRANSITIONS
from helpers import meta, mismatch, render_gl, render_raster

W, H = 800, 400


@pytest.fixture
def clock(monkeypatch):
    """A fake time.monotonic() for the scene."""
    fake = types.SimpleNamespace(now=100.0)
    monkeypatch.setattr(single_module, "time", types.SimpleNamespace(monotonic=lambda: fake.now))
    return fake


@pytest.fixture
def fake(tile_type):
    """A fake tile type that fills itself with a colour."""
    cls = tile_type("fake")
    colors = {"tall": "red", "wide": "blue"}
    cls.draw = lambda self, p: p.fillRect(int(self.x), 0, self.width, self.height,
                                          QColor(colors.get(self.meta_tile.resource_filename, "green")))
    cls.content_key = lambda self: self.meta_tile.resource_filename
    return cls


def make_scene(metas, seconds=(5.0, 5.0), video_max=0.0, history=10) -> SingleScene:
    scene = SingleScene(TileContext(), SingleConfig(pools=None, types=None, seconds=seconds,
                                                    video_max_seconds=video_max, history=history))
    scene.set_meta_tiles(metas)
    scene.resize(W, H)
    return scene


def run(scene, clock, seconds, step=0.1):
    for _ in range(round(seconds / step)):
        clock.now += step
        scene.tick()


def name(scene):
    return scene.tile.meta_tile.resource_filename


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------
def test_config_defaults_and_pools(use_settings):
    assert single_config() == SingleConfig(None, None, (8.0, 12.0), 300.0, history=10)
    use_settings({"single mode": {"pool": ["a", "b"], "types": ["image"], "seconds": 3}, "tile history": 4})
    assert single_config() == SingleConfig(("a", "b"), ("image",), (3.0, 3.0), 300.0, history=4)
    use_settings({"single mode": {"pool": "a"}})
    assert single_config().pools == ("a",)


@pytest.mark.parametrize("types", ["image", [""], ["image", 3], ["image", "imgae"]])
def test_invalid_types_list_every_type_and_stop(use_settings, types):
    use_settings({"single mode": {"types": types}})
    with pytest.raises(SettingsError) as error:
        single_config()
    message = str(error.value)
    assert message.startswith("Setting \"single mode\": \"types\" ")
    assert message.endswith("Valid tile types: 'image', 'video', '2d maze', '3d pipes', '3d maze'.")


@pytest.mark.parametrize("pool", [5, "", [], ["a", 3]])
def test_an_invalid_pool_stops(use_settings, pool):
    use_settings({"single mode": {"pool": pool}})
    with pytest.raises(SettingsError, match="Setting \"single mode\": \"pool\" must be a pool name"):
        single_config()


@pytest.mark.parametrize("settings, errors", [
    ({"mode": "single", "single mode": {"types": "image"}}, ["Valid tile types: 'image', 'video', '2d maze', '3d pipes', '3d maze'."]),
    ({"mode": "slideshow"}, ["Setting \"mode\" must be one of"]),
    ({"layers": [{"speed": 1, "types": ["imgae"]}, {"overlap": 0.1}]}, ["Invalid layer 0", "Invalid layer 1"]),
])
def test_main_exits_on_invalid_settings(qapp, use_settings, monkeypatch, caplog, settings, errors):
    use_settings(settings)
    monkeypatch.setattr(VaeScroll.sys, "argv", ["VaeSlide", "--window"])
    monkeypatch.setattr(VaeScroll.Diagnostics, "install", lambda **kwargs: None)
    monkeypatch.setattr(VaeScroll, "write_default_settings", lambda: False)
    monkeypatch.setattr(VaeScroll, "QApplication", lambda argv: qapp)
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as exited:
        VaeScroll.main()
    assert exited.value.code == 1
    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(logged) == len(errors) and all(e in line for e, line in zip(errors, logged, strict=True))
    assert "Exiting: settings.json needs fixing first." in caplog.text


def test_an_invalid_mode_stops(use_settings):
    assert ScrollWidget.load_mode() == "layers"
    use_settings({"mode": "single"})
    assert ScrollWidget.load_mode() == "single"
    use_settings({"mode": ["single"]})
    with pytest.raises(SettingsError, match="Setting \"mode\" must be one of 'layers', 'single', got \\['single'\\]"):
        ScrollWidget.load_mode()


# ----------------------------------------------------------------------
# Choosing and timing
# ----------------------------------------------------------------------
def test_changes_to_any_shape_after_its_time(use_settings, fake, clock):
    use_settings({"tile transition": {"type": "fade", "seconds": 1.0}})
    scene = make_scene([meta("tall", 100, 300), meta("wide", 300, 100)])
    run(scene, clock, 0.3)
    first, first_name = scene.tile, name(scene)
    assert first.transition is None  # nothing to change from
    run(scene, clock, 4.5)
    assert scene.tile is first
    run(scene, clock, 1.0)
    assert name(scene) != first_name
    assert scene.tile.transition is not None and not first.removed_called
    run(scene, clock, 1.0)
    assert scene.tile.transition is None and first.removed_called
    # "seconds" starts once the transition is over
    second = scene.tile
    run(scene, clock, 4.0)
    assert scene.tile is second


def test_keeps_the_tile_until_the_next_is_ready(fake, clock):
    scene = make_scene([meta("tall"), meta("wide")])
    run(scene, clock, 0.3)
    first = scene.tile
    fake.start_ready = False
    run(scene, clock, 8.0)
    assert scene.tile is first and scene.pending is not None
    scene.pending.ready = True
    run(scene, clock, 0.1)
    assert scene.tile is not first


@pytest.mark.parametrize("stuck", [True, False], ids=["never ready", "load failed"])
def test_moves_on_from_an_asset_that_does_not_load(fake, clock, stuck):
    scene = make_scene([meta("tall"), meta("wide")])
    fake.start_ready = False
    run(scene, clock, 0.1)
    bad = scene.pending
    bad.load_failed = not stuck
    fake.start_ready = True
    run(scene, clock, SingleScene.LOAD_SECONDS + 1.0)
    assert bad.removed_called
    assert scene.tile is not None and scene.tile.meta_tile is not bad.meta_tile


def test_waits_for_the_tile_to_finish(fake, clock):
    scene = make_scene([meta("tall"), meta("wide")], video_max=20.0)
    run(scene, clock, 0.3)
    first = scene.tile
    first.swappable = False
    run(scene, clock, 30.0)
    assert scene.tile is first  # the limit is for videos only
    first.playback_length = lambda: 1000.0
    run(scene, clock, 0.3)
    assert scene.tile is not first


def test_zero_seconds_only_changes_on_request(fake, clock):
    scene = make_scene([meta("tall"), meta("wide")], seconds=(0.0, 0.0))
    run(scene, clock, 60.0)
    assert len(fake.created) == 1
    assert scene.next_tile()
    run(scene, clock, 0.1)
    assert scene.tile is fake.created[1]


def test_a_lone_asset_stays(fake, clock):
    scene = make_scene([meta("tall")])
    run(scene, clock, 30.0)
    assert len(fake.created) == 1 and not scene.next_tile()


def test_no_assets(qapp, clock):
    scene = make_scene([])
    run(scene, clock, 1.0)
    assert scene.tile is None and not scene.next_tile()
    image = render_raster(scene.draw, (W, H))
    assert image.pixelColor(W // 2, H // 2) == QColor("black")


def test_every_tile_is_released(fake, clock):
    scene = make_scene([meta("tall"), meta("wide"), meta("other")], seconds=(1.0, 1.0))
    run(scene, clock, 20.0)
    scene.next_tile()
    scene.removed()
    assert len(fake.created) > 5 and all(tile.removed_called for tile in fake.created)


# ----------------------------------------------------------------------
# History
# ----------------------------------------------------------------------
def shown(scene, clock, count):
    """The names of the next `count` tiles, each left to change by itself."""
    names = []
    for _ in range(count):
        before = scene.tile
        while scene.tile is before:
            run(scene, clock, 0.5)
        names.append(name(scene))
    return names


def test_rolls_back_through_its_history(fake, clock):
    scene = make_scene([meta(f"m{i}") for i in range(6)], seconds=(1.0, 1.0), history=3)
    seen = shown(scene, clock, 5)
    assert [m.resource_filename for m in scene.tile.history] == seen[1:4]  # the last 3 before it
    assert scene.roll_back()
    run(scene, clock, 0.1)
    assert name(scene) == seen[3] and [m.resource_filename for m in scene.tile.history] == seen[1:3]
    # Pressed again before the rollback shows, it goes one further back
    assert scene.roll_back()
    assert scene.roll_back()
    run(scene, clock, 0.1)
    assert name(scene) == seen[1] and scene.tile.history == []
    assert not scene.roll_back()
    # A rolled-back tile moves on by itself, and remembers where it came from
    nxt = shown(scene, clock, 1)
    assert nxt[0] != seen[1] and [m.resource_filename for m in scene.tile.history] == [seen[1]]
    scene.removed()
    assert all(tile.removed_called for tile in fake.created)


def test_roll_back_replaces_a_change_on_its_way(fake, clock):
    scene = make_scene([meta(f"m{i}") for i in range(4)], seconds=(1.0, 1.0))
    first, _ = shown(scene, clock, 2)
    fake.start_ready = False
    scene.next_tile()
    on_its_way = scene.pending
    assert scene.roll_back()
    assert on_its_way.removed_called and scene.pending.meta_tile.resource_filename == first
    scene.pending.ready = True
    run(scene, clock, 0.1)
    assert name(scene) == first


def test_rolling_back_to_a_missing_file_skips_it(fake, clock):
    scene = make_scene([meta(f"m{i}") for i in range(5)], seconds=(1.0, 1.0))
    seen = shown(scene, clock, 3)
    assert scene.roll_back()
    scene.pending.load_failed = True  # e.g. archived since
    run(scene, clock, 0.1)
    assert name(scene) == seen[2] and [m.resource_filename for m in scene.tile.history] == seen[:1]
    assert scene.roll_back()
    run(scene, clock, 0.1)
    assert name(scene) == seen[0]


def test_freeze_stops_the_clock_and_the_tiles(fake, clock):
    fake.paused = False
    fake.set_paused = lambda self, paused: setattr(self, "paused", paused)
    scene = make_scene([meta("tall"), meta("wide")])
    run(scene, clock, 0.3)
    first = scene.tile
    scene.freeze()
    assert first.paused and scene.frozen
    clock.now += 1000.0
    scene.thaw()
    assert not first.paused
    run(scene, clock, 4.0)
    assert scene.tile is first  # the time away didn't count
    run(scene, clock, 1.5)
    assert scene.tile is not first


def test_no_history(fake, clock):
    scene = make_scene([meta(f"m{i}") for i in range(4)], seconds=(1.0, 1.0), history=0)
    shown(scene, clock, 3)
    assert scene.tile.history == [] and not scene.roll_back()


def test_pipes_can_leave_near_the_end_of_their_hold(use_settings):
    from src.Tile3DPipes import Tile3DPipes, Tile3DPipesScanner
    use_settings({"tile 3d pipes": {"grid size": [6, 4, 4], "speed": 100, "pipes per cycle": 2, "hold seconds": 3}})
    tile = Tile3DPipes(Tile3DPipesScanner().scan(None)[0], 0.0, 100, TileContext())
    now = 0.0
    while tile.phase == "grow":
        assert not tile.can_leave()
        now += 0.02
        tile.tick(now, True)
    tile.tick(now + 1.5, True)
    assert not tile.can_leave()
    tile.tick(now + 2.5, True)
    assert tile.can_leave() and tile.phase == "hold"


# ----------------------------------------------------------------------
# Fitting and painting
# ----------------------------------------------------------------------
@pytest.mark.parametrize("size, screen, expected", [
    ((1920, 1080), (1920, 1080), (1920, 1080)),
    ((3840, 2160), (2560, 1440), (2560, 1440)),
    ((1000, 2000), (1920, 1080), (540, 1080)),
    ((3000, 1000), (1920, 1080), (1920, 640)),
])
def test_fits_the_screen(fake, size, screen, expected):
    asset = meta("a", *size)
    tile = fake(asset, 0.0, fitted_height(asset, *screen), TileContext())
    assert (tile.width, tile.height) == expected


def test_a_wide_picture_reaches_both_edges(fake):
    for width in range(1001, 1100, 7):
        asset = meta("a", width, 333)
        assert fake(asset, 0.0, fitted_height(asset, 1920, 1080), TileContext()).width >= 1920


def test_resize_refits_the_tile_and_drops_the_pending_one(fake, clock):
    scene = make_scene([meta("wide", 400, 100), meta("tall", 100, 400)])
    run(scene, clock, 0.2)
    scene.next_tile()
    pending = scene.pending
    scene.resize(400, 400)
    assert pending.removed_called and scene.pending is None
    assert scene.tile is not None
    rect = StageView(scene.tile, 400, 400).tile_rect
    assert max(rect.width(), rect.height()) == 400 and rect.center() == QPointF(200, 200)


def check_bars(image):
    """`tall` alone: a 100 px wide red picture in the middle, with black on both sides."""
    assert image.pixelColor(W // 2, H // 2) == QColor("red")
    assert image.pixelColor(W // 2 - 60, H // 2) == QColor("black")
    assert image.pixelColor(W // 2 + 60, H // 2) == QColor("black")


def in_transition(use_settings, fake, clock, kind):
    """A scene in the middle of changing from `wide` (the full screen) to `tall`."""
    use_settings({"tile transition": {"type": kind, "seconds": 1.0, "blocks seconds": 0, "wet plate seconds": 0,
                                      "channel change seconds": 0},
                  "tile shaders": {"enabled": False}})
    tall, wide = meta("tall", 100, 400), meta("wide", 800, 400)
    scene = make_scene([wide], seconds=(0.0, 0.0))
    run(scene, clock, 0.2)  # one tick picks it, the next shows it
    scene._assets.append(tall)
    scene.next_tile()
    run(scene, clock, 0.1)
    assert name(scene) == "tall" and scene.tile.transition is not None
    return scene


@pytest.mark.parametrize("kind", list(TRANSITIONS))
def test_transitions_start_and_end_on_the_plain_pictures(qapp, use_settings, fake, clock, kind):
    """The old picture's sides must be gone by the end, not pop off after it."""
    scene = in_transition(use_settings, fake, clock, kind)
    active = scene.tile.transition
    active.progress = 0.0
    assert render_raster(scene.draw, (W, H)).pixelColor(50, 50) == QColor("blue")
    active.progress = 1.0
    last = render_raster(scene.draw, (W, H))
    scene.tile.transition = None
    plain = render_raster(scene.draw, (W, H))
    check_bars(plain)
    assert mismatch(last, plain) < 0.01


FULLSCREEN = [k for k, cls in TRANSITIONS.items() if cls.FULLSCREEN_IN_SINGLE]
CROPPED = [k for k, cls in TRANSITIONS.items() if not cls.FULLSCREEN_IN_SINGLE]


@pytest.mark.parametrize("kind", CROPPED)
def test_transitions_cover_only_the_new_picture(qapp, use_settings, fake, clock, kind):
    """Outside the new picture's rectangle, the old picture fades to black, whatever the effect."""
    scene = in_transition(use_settings, fake, clock, kind)
    scene.tile.transition.progress = 0.5
    image = render_raster(scene.draw, (W, H))
    for x in (50, W // 2 - 60, W // 2 + 60, W - 50):
        colour = image.pixelColor(x, H // 2)
        assert (colour.red(), colour.green()) == (0, 0) and 110 <= colour.blue() <= 145, (x, colour.name())


@pytest.mark.parametrize("kind, size", [("fade", (100, 400)), ("spin", (W, H))])
def test_the_transition_is_planned_and_drawn_at_its_size(qapp, use_settings, fake, clock, monkeypatch, kind, size):
    """Tall's rectangle for most transitions, the screen for the full-screen ones."""
    assert TRANSITIONS[kind].FULLSCREEN_IN_SINGLE == (size == (W, H))
    prepared, drawn = [], []
    monkeypatch.setattr(Transition, "prepare", lambda self, w, h: prepared.append((w, h)))
    effect = TRANSITIONS[kind]
    monkeypatch.setattr(effect, "draw", lambda self, painter, old, new, progress: drawn.append(
        {(old.width, old.height), (new.width, new.height)}))
    scene = in_transition(use_settings, fake, clock, kind)
    render_raster(scene.draw, (W, H))
    assert prepared == [size] and drawn == [{size}]


@pytest.mark.parametrize("kind", list(TRANSITIONS))
def test_transitions_on_opengl(gl, use_settings, fake, clock, kind):
    scene = in_transition(use_settings, fake, clock, kind)
    scene.tile.transition.progress = 1.0
    last = render_gl(scene.draw, (W, H))
    scene.tile.transition = None
    plain = render_gl(scene.draw, (W, H))
    check_bars(plain)
    assert mismatch(last, plain) < 0.01


# ----------------------------------------------------------------------
# The widget
# ----------------------------------------------------------------------
@pytest.fixture
def widget(qapp, use_settings, fake, clock):
    use_settings({"mode": "single", "single mode": {"pool": "mine"}})
    w = EndlessScrollWidget(fullscreen=False)
    w._timer.stop()
    w.resize(W, H)
    ours = [meta("tall", 100, 300), meta("wide", 300, 100)]
    w.build_layers(AssetPools(all=[*ours, meta("elsewhere")], pools={"mine": ours}))
    yield w
    w._asset_loader.shutdown()
    w.close()


def click(w, button, x=5, y=5):
    w.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(x, y), QPointF(x, y), button, button,
                                  Qt.KeyboardModifier.NoModifier))


def test_widget_shows_one_tile_of_the_pool(widget):
    assert widget._layers == []
    assert {m.resource_filename for m in widget._single._assets} == {"tall", "wide"}
    widget._tick()
    widget._tick()
    assert widget._single.tile is not None
    widget.grab()
    assert widget._describe_scene().startswith("single tile")


def test_clicks(widget, tmp_path, monkeypatch):
    reasons = []
    monkeypatch.setattr(widget, "shutdown", reasons.append)
    widget._tick()
    widget._tick()
    first = widget._single.tile
    click(widget, Qt.MouseButton.LeftButton)  # does nothing, in the black bars or on the tile
    click(widget, Qt.MouseButton.LeftButton, W // 2, H // 2)
    widget._tick()
    assert widget._single.tile is first and widget._single.pending is None and widget._focus is None
    click(widget, Qt.MouseButton.RightButton)
    widget._tick()
    assert widget._single.tile is not first
    click(widget, Qt.MouseButton.MiddleButton)  # no file to archive, but it doesn't quit either
    assert reasons == []
    click(widget, Qt.MouseButton.BackButton)
    assert len(reasons) == 1


def test_minus_rolls_back_anywhere(widget, clock, monkeypatch):
    reasons = []
    monkeypatch.setattr(widget, "shutdown", reasons.append)
    monkeypatch.setattr(widget, "_cursor_position", lambda: QPointF(1, 1))  # on the black bars
    widget._tick()
    widget._tick()
    first = widget._single.tile
    click(widget, Qt.MouseButton.RightButton)
    widget._tick()
    assert widget._single.tile is not first
    for modifiers in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
        widget.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Minus, modifiers))
    widget._tick()
    assert widget._single.tile.meta_tile is first.meta_tile and reasons == []


def test_a_failing_tile_is_replaced(widget, clock, caplog):
    widget._tick()
    widget._tick()
    broken = widget._single.tile

    def fail(now, visible):
        raise RuntimeError("broken")

    broken.tick = fail
    with caplog.at_level(logging.ERROR):
        widget._tick()
    assert broken.removed_called and "The single tile failed" in caplog.text
    clock.now += 1.0
    widget._tick()
    widget._tick()
    assert widget._single.tile not in (None, broken)


def test_the_command_line_overrides_the_mode(qapp, use_settings):
    use_settings({"mode": "single"})
    w = VaeScroll.create_widget("raster", fullscreen=False, mode="layers")
    try:
        assert w._single is None and w._layers
    finally:
        w._timer.stop()
        w._asset_loader.shutdown()
        w.close()
    assert VaeScroll.build_parser().parse_args(["--mode", "single"]).mode == "single"
