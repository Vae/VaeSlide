"""Tile focus: pausing strips, the zoom's timing, the blur, and left-clicking a tile in the widget."""

import types

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter

import src.HorizontalStrip as strip_module
import src.ScrollWidget as widget_module
from src.AssetLibrary import AssetPools
from src.ScrollLayer import LayerConfig
from src.ScrollWidget import EndlessScrollWidget
from src.TileFocus import Backdrop, FocusConfig, TileFocus, box_blur, fit_rect
from src.TileVideo import TileVideo
from helpers import make_strip, meta, mismatch, render_gl, render_raster


@pytest.fixture
def clock(monkeypatch):
    c = types.SimpleNamespace(now=100.0)
    monkeypatch.setattr(strip_module, "time", types.SimpleNamespace(monotonic=lambda: c.now))
    return c


@pytest.fixture
def Recording(tile_type):  # noqa: N802 (a class)
    """Fake tiles that record the times they're ticked with and whether they're paused."""
    Fake = tile_type("fake")
    Fake.paused = False

    def tick(self, now, visible):
        self.ticks = [*getattr(self, "ticks", []), now]

    def set_paused(self, paused):
        self.paused = paused

    Fake.tick = tick
    Fake.set_paused = set_paused
    return Fake


# ----------------------------------------------------------------------
# Pausing a strip
# ----------------------------------------------------------------------
def test_pause_stops_the_scroll_and_every_clock_but_the_kept_tiles(Recording, clock):
    strip = make_strip([meta("a")])
    strip.scroll(5.0)
    keep, other = strip.tiles[2], strip.tiles[3]
    strip.pause(keep)
    assert other.paused and not keep.paused
    positions = [t.x for t in strip.tiles]
    clock.now = 103.0
    strip.scroll(5.0)
    assert [t.x for t in strip.tiles] == positions  # no easing configured: stopped at once
    assert other.ticks[-1] == 100.0                   # its clock stood still
    assert keep.ticks[-1] == 103.0                    # the kept tile's didn't

    strip.resume()
    assert not other.paused
    clock.now = 104.0
    strip.scroll(5.0)
    assert other.ticks[-1] == 101.0  # carries on from where it stopped: the 3 s pause doesn't count
    assert keep.ticks[-1] == 104.0   # and the kept tile carries on from where it got to
    assert strip.tiles[0].x < positions[0]


def test_freeze_stops_every_clock_even_the_kept_tiles(Recording, clock):
    """Minimised: nothing moves or plays, and after thawing, no time has passed for the strip."""
    strip = make_strip([meta("a")])
    strip.scroll(5.0)
    keep, other = strip.tiles[2], strip.tiles[3]
    strip.pause(keep)          # zoomed in on `keep`...
    clock.now = 101.0
    strip.scroll(0.0)
    strip.freeze()             # ...then minimised
    assert keep.paused and other.paused and strip.frozen
    clock.now = 500.0          # away for a while; no frames run meanwhile
    strip.thaw()
    assert not keep.paused and other.paused  # the zoom's pause is still on
    clock.now = 501.0
    strip.scroll(0.0)
    assert keep.ticks[-1] == 102.0 and other.ticks[-1] == 100.0
    strip.resume()
    assert not other.paused
    clock.now = 502.0
    strip.scroll(0.0)
    assert other.ticks[-1] == 101.0 and keep.ticks[-1] == 103.0


def test_freeze_holds_swaps_and_never_restarts_discarded_tiles(Recording, clock):
    strip = make_strip([meta("a"), meta("b")], swap=(2.0, 2.0))
    strip.scroll(0.0)
    tiles = list(strip.tiles)
    strip.freeze()
    clock.now = 1000.0
    strip.thaw()
    strip.scroll(0.0)
    assert strip.tiles == tiles  # 900 s away didn't make every swap due
    strip.freeze()
    strip.removed()
    strip.thaw()
    assert all(t.paused for t in tiles)


def test_pause_eases_to_a_stop(Recording, clock):
    strip = make_strip([meta("a")], ease=0.5)  # 30 frames from full speed to a stop
    strip.scroll(5.0)
    strip.pause()
    speeds = []
    for _ in range(31):
        strip.scroll(5.0)
        speeds.append(strip.speed_factor)
    assert speeds[0] > 0.9 and speeds == sorted(speeds, reverse=True) and speeds[-1] == 0.0
    strip.resume()
    strip.scroll(5.0)
    assert 0.0 < strip.speed_factor < 0.1  # and back up


def test_the_kept_tile_is_never_culled(Recording, clock):
    strip = make_strip([meta("a")])
    keep = strip.tiles[0]
    strip.pause(keep)
    keep.x = -500.0  # far off screen
    strip.scroll(0.0)
    assert keep in strip.tiles and not keep.removed_called


def test_swaps_wait_while_paused(Recording, clock):
    strip = make_strip([meta(f"m{i}") for i in range(4)], swap=(1.0, 1.0))
    strip.scroll(0.0)  # starts the swap clocks
    before = list(strip.tiles)
    strip.pause()
    clock.now = 110.0
    strip.scroll(0.0)
    strip.scroll(0.0)
    assert strip.tiles == before
    strip.resume()
    clock.now = 110.5
    strip.scroll(0.0)
    assert strip.tiles == before  # only 0.5 s on screen, not counting the pause
    clock.now = 111.5
    strip.scroll(0.0)
    strip.scroll(0.0)
    assert strip.tiles != before


def test_tiles_made_while_paused_start_paused(Recording, clock):
    strip = make_strip([meta("a")])
    strip.pause()
    strip.resize(2000, 100)  # more tiles to fill the wider strip
    new = [t for t in strip.tiles if t.x >= 1000]
    assert new and all(t.paused for t in new)
    strip.resume()
    assert not any(t.paused for t in strip.tiles)


# ----------------------------------------------------------------------
# The zoom
# ----------------------------------------------------------------------
def focus_on(tile, seconds=2.0, zoom_seconds=0.5, video_min_length=10.0, video_max_seconds=300.0,
             hold_max_seconds=300.0):
    layer = types.SimpleNamespace(y=50, layout=types.SimpleNamespace(tiles=[tile]))
    config = FocusConfig(enabled=True, seconds=seconds, zoom_seconds=zoom_seconds, blur=10, dim=0.3,
                         video_min_length=video_min_length, video_max_seconds=video_max_seconds,
                         hold_max_seconds=hold_max_seconds)
    return TileFocus(tile, layer, QRectF(0, 0, 800, 600), config), layer  # pyright: ignore[reportArgumentType]


def test_fit_rect_keeps_the_shape_and_centres_it():
    assert fit_rect(200, 100, QRectF(0, 0, 800, 600)) == QRectF(0, 100, 800, 400)
    assert fit_rect(100, 200, QRectF(100, 0, 800, 600)) == QRectF(350, 0, 300, 600)


def test_focus_zooms_in_holds_and_zooms_out(Recording):
    tile = Recording(meta("a", 200, 100), 10.0, 100, None)
    focus, _ = focus_on(tile)
    assert focus.current_rect() == QRectF(10, 50, 200, 100)
    assert not focus.advance(0.25) and 0.0 < focus.amount < 1.0
    assert not focus.advance(0.25) and focus.amount == 1.0
    assert focus.current_rect() == QRectF(0, 100, 800, 400)
    assert not focus.advance(1.9) and not focus.leaving
    assert not focus.advance(0.2) and focus.leaving
    assert not focus.advance(0.25)
    assert focus.advance(0.25) and focus.amount == 0.0


def test_focus_can_be_left_early_and_ends_if_the_tile_goes(Recording):
    tile = Recording(meta("a"), 0.0, 100, None)
    focus, layer = focus_on(tile)
    focus.advance(0.25)
    focus.leave()
    assert focus.advance(0.25)  # zooms back out from where it got to
    focus, layer = focus_on(tile)
    layer.layout.tiles = []
    assert focus.advance(0.01)


def video_like(Recording, length, played=False):
    """A fake tile that plays `length` seconds of media, and has played through if `played`."""
    tile = Recording(meta("v"), 0.0, 100, None)
    tile.playback_length = lambda: length
    tile.played_through = lambda: tile.played
    tile.played = played
    return tile


def zoomed_in_for(focus, seconds):
    """Advance in 0.1 s steps past the zoom-in; True if it started zooming out by then."""
    focus.advance(0.5)
    for _ in range(round(seconds * 10)):
        focus.advance(0.1)
    return focus.leaving


def test_a_long_video_keeps_the_focus_until_it_has_played_through(Recording):
    tile = video_like(Recording, 60.0)
    focus, _ = focus_on(tile)
    assert not zoomed_in_for(focus, 30.0)  # well past "seconds"
    tile.played = True
    focus.advance(0.1)
    assert focus.leaving


@pytest.mark.parametrize("length, played, min_length", [
    (60.0, True, 10.0),   # already played through before the click
    (5.0, False, 10.0),   # short
    (0.0, False, 10.0),   # length not known yet
    (60.0, False, -1.0),  # waiting turned off
])
def test_other_tiles_leave_after_seconds(Recording, length, played, min_length):
    focus, _ = focus_on(video_like(Recording, length, played), video_min_length=min_length)
    assert not zoomed_in_for(focus, 1.9)
    focus.advance(0.2)
    assert focus.leaving


def test_a_video_keeps_the_focus_at_most_max_seconds(Recording):
    focus, _ = focus_on(video_like(Recording, 600.0), video_max_seconds=20.0)
    assert not zoomed_in_for(focus, 19.5)
    focus.advance(0.6)
    assert focus.leaving


def test_a_left_click_still_ends_a_videos_focus(Recording):
    focus, _ = focus_on(video_like(Recording, 60.0))
    zoomed_in_for(focus, 5.0)
    focus.leave()
    assert focus.advance(0.5)


def test_a_tile_that_holds_the_focus_stays_until_it_lets_go(Recording):
    tile = Recording(meta("m"), 0.0, 100, None)
    tile.holding = True
    tile.holds_focus = lambda: tile.holding
    focus, _ = focus_on(tile)
    assert not zoomed_in_for(focus, 30.0)  # well past "seconds"
    tile.holding = False
    focus.advance(0.1)
    assert focus.leaving


def test_holding_the_focus_lasts_at_most_hold_max_seconds(Recording):
    tile = Recording(meta("m"), 0.0, 100, None)
    tile.holds_focus = lambda: True
    focus, _ = focus_on(tile, hold_max_seconds=20.0)
    assert not zoomed_in_for(focus, 19.5)
    focus.advance(0.6)
    assert focus.leaving


def test_video_tiles_report_their_playback():
    video = TileVideo.__new__(TileVideo)  # no player needed
    video.played_once = False
    video.duration_seconds = lambda: 42.0
    assert (video.playback_length(), video.played_through()) == (42.0, False)
    video.played_once = True
    assert video.played_through()


# ----------------------------------------------------------------------
# The blur
# ----------------------------------------------------------------------
def pixel_array(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    return np.array([[QColor(image.pixel(x, y)).red() for x in range(image.width())]
                     for y in range(image.height())])


def test_box_blur_softens_edges_and_keeps_flat_areas(qapp):
    image = QImage(40, 20, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor("black"))
    for x in range(20, 40):
        for y in range(20):
            image.setPixelColor(x, y, QColor("red"))
    out = box_blur(image, 3)
    assert (out.width(), out.height()) == (40, 20)
    reds = pixel_array(out)[10]
    assert reds[0] == 0 and reds[39] == 255            # far from the edge: unchanged
    assert 0 < reds[19] < 255 and 0 < reds[20] < 255   # at the edge: blended
    assert list(reds) == sorted(reds)                  # a smooth ramp
    assert box_blur(image, 0) is image


# In one part, and cut up like a desktop too wide for one texture (into sizes that shrink evenly: QPainter
# rounds the edges of rectangles to whole pixels, the shader averages them)
@pytest.mark.parametrize("part_size", [4096, 120])
@pytest.mark.parametrize("blur", [3, 24])
def test_gpu_backdrop_matches_the_cpu_one(gl, monkeypatch, part_size, blur):
    size = (240, 160)
    rect = QRectF(0, 0, *size)
    cpu_renders = []
    monkeypatch.setattr("src.GLDrawing.MAX_TARGET_SIZE", part_size)
    render = Backdrop._render

    def counted(rect, size, radius, paint_layers):
        cpu_renders.append(size)
        return render(rect, size, radius, paint_layers)

    monkeypatch.setattr(Backdrop, "_render", staticmethod(counted))

    def layers(painter: QPainter) -> None:  # different in every corner, so a flip or a shifted part shows
        painter.fillRect(rect, QColor("#202040"))
        painter.fillRect(QRectF(0, 0, 90, 60), QColor("red"))
        painter.fillRect(QRectF(150, 30, 90, 60), QColor("white"))
        painter.fillRect(QRectF(60, 100, 120, 60), QColor("lime"))

    def paint(painter: QPainter) -> None:
        layers(painter)
        backdrop = Backdrop()
        backdrop.update(painter, rect, blur, layers)
        assert backdrop.ready
        backdrop.draw(painter, rect, 0.8, 0.3)
        backdrop.clear()
        assert not backdrop.ready

    on_gpu = render_gl(paint, size)
    assert not cpu_renders
    assert mismatch(on_gpu, render_raster(paint, size), tolerance=10) < 0.01
    assert cpu_renders


# ----------------------------------------------------------------------
# In the widget
# ----------------------------------------------------------------------
@pytest.fixture
def widget(qapp, use_settings, tile_type):
    use_settings({"tile focus": {"seconds": 1.0, "zoom seconds": 0.5, "blur": 8}})
    Fake = tile_type("fake")
    w = EndlessScrollWidget(fullscreen=False, speed_scale=1.0,
                            layers=[LayerConfig(speed=3.0), LayerConfig(speed=2.0)])
    w._timer.stop()  # the test drives _tick() itself
    w.resize(800, 400)
    asset = meta("a", 160, 100)
    w.build_layers(AssetPools(all=[asset], pools={}, procedural=[]))
    w._tick()
    yield w, Fake
    w._asset_loader.shutdown()
    w.close()


def click(widget, x, y, button=Qt.MouseButton.LeftButton):
    pos = QPointF(x, y)
    event = QMouseEvent(QEvent.Type.MouseButtonPress, pos, widget.mapToGlobal(pos), button, button,
                        Qt.KeyboardModifier.NoModifier)
    widget.mousePressEvent(event)


def test_left_click_focuses_the_tile_then_everything_carries_on(widget):
    w, _Fake = widget
    front = w._layers[1]
    click(w, 100, front.y + 10)
    focus = w._focus
    assert focus is not None and focus.layer is front and focus.tile.hit_test(100, 10)
    assert all(layer.layout.paused for layer in w._layers)
    w.grab()  # paints the layers, the backdrop and the zooming tile
    for _ in range(30):
        w._tick()
    assert focus.amount == 1.0
    w.grab()
    for _ in range(93):  # 1 s held, then 0.5 s back out (plus a little for float rounding)
        w._tick()
    assert w._focus is None
    assert not any(layer.layout.paused for layer in w._layers)


def test_another_left_click_zooms_back_early(widget):
    w, _Fake = widget
    click(w, 100, 300)
    for _ in range(30):
        w._tick()
    click(w, 5, 5)  # anywhere
    assert w._focus is not None and w._focus.leaving
    for _ in range(31):
        w._tick()
    assert w._focus is None


def test_focus_can_be_turned_off(widget, use_settings):
    w, _Fake = widget
    use_settings({"tile focus": {"enabled": False}})
    click(w, 100, 300)
    assert w._focus is None


def test_right_click_swaps_the_tile_and_doesnt_quit(widget, monkeypatch):
    w, _Fake = widget
    asked = []
    for layer in w._layers:
        monkeypatch.setattr(layer.layout, "swap_now", lambda tile, layer=layer: asked.append((tile, layer)) or True)
    monkeypatch.setattr(w, "shutdown", lambda reason: pytest.fail("quit"))
    front = w._layers[1]
    click(w, 100, front.y + 10, Qt.MouseButton.RightButton)
    assert len(asked) == 1 and asked[0][1] is front and asked[0][0].hit_test(100, 10)
    click(w, 100, front.y + 10)  # zoom it...
    click(w, 100, front.y + 10, Qt.MouseButton.RightButton)  # ...and a right click is ignored meanwhile
    assert len(asked) == 1


@pytest.fixture
def quits(widget, monkeypatch):
    w, _Fake = widget
    calls = []
    monkeypatch.setattr(w, "shutdown", lambda reason: calls.append(True))
    return calls


def test_middle_click_archives_the_tile_or_the_zoomed_one(widget, quits, monkeypatch, use_settings):
    w, _Fake = widget
    w._settings = use_settings({"archive on middle click": True, "archive directory": "somewhere"})
    archived = []
    monkeypatch.setattr(widget_module, "archive_tile", lambda tile, folder: archived.append((tile, folder)))
    click(w, 100, 300, Qt.MouseButton.MiddleButton)
    assert len(archived) == 1 and archived[0][1] == "somewhere" and archived[0][0].hit_test(100, 300 - w._layers[1].y)
    click(w, 100, 300)  # zoom it, then middle-click anywhere
    click(w, 5, 5, Qt.MouseButton.MiddleButton)
    assert archived[-1][0] is w._focus.tile and not quits


@pytest.mark.parametrize("zoomed", [False, True])
def test_buttons_with_a_function_never_quit(widget, quits, monkeypatch, use_settings, zoomed):
    w, _Fake = widget
    w._settings = use_settings({"archive on middle click": True})
    monkeypatch.setattr(widget_module, "archive_tile", lambda tile, folder: None)
    for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
        if zoomed and w._focus is None:
            click(w, 100, 300)
        click(w, 100, 5000, button)  # below every layer
    assert not quits


def test_left_clicks_do_not_quit_with_the_zoom_turned_off(widget, quits, use_settings):
    w, _Fake = widget
    use_settings({"tile focus": {"enabled": False}})
    click(w, 100, 300)
    click(w, 100, 5000)
    assert not quits


def test_buttons_without_a_function_quit(widget, quits, use_settings):
    w, _Fake = widget
    w._settings = use_settings({"archive on middle click": False})
    click(w, 100, 300, Qt.MouseButton.MiddleButton)  # archiving is off
    assert quits == [True]
    click(w, 100, 300, Qt.MouseButton.BackButton)
    assert quits == [True, True]
