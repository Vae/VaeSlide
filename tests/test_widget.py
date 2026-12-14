"""Smoke tests: the real widget runs its tick loop with procedural (maze) tiles only, and its helpers."""

import logging

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent

from src import VaeScroll
from src.AssetLibrary import AssetPools, load_asset_pools
from src.FrameStats import FrameStats
from src.MediaCache import MediaCache
from src.ScrollLayer import LayerConfig
from src.AssetArchive import archive_file
from src.ScrollWidget import EndlessScrollWidget
from src.ScrollWidgetGL import GLEndlessScrollWidget
from helpers import meta


@pytest.fixture
def procedural_tiles(tmp_path):
    """The procedural tile types' assets, as main() loads them with an empty assets.json."""
    return load_asset_pools([], MediaCache(str(tmp_path / "cache.json")))


@pytest.fixture
def widget(qapp, use_settings):
    use_settings({"tile 2d maze": {"count": 6, "maze size": [8, 5], "speed": 500}})
    w = EndlessScrollWidget(fullscreen=False, speed_scale=1.0,
                            layers=[LayerConfig(speed=3.0), LayerConfig(speed=-2.0, overlap=0.1)])
    w._timer.stop()  # the test drives _tick() itself
    w.resize(800, 400)
    yield w
    w._asset_loader.shutdown()
    w.close()


def test_ticks_fill_every_layer(widget, procedural_tiles):
    widget.build_layers(procedural_tiles)
    for _ in range(120):
        widget._tick()
    widget.grab()  # paints once through paintEvent
    for layer in widget._layers:
        tiles = layer.layout.tiles
        assert tiles and all(t.meta_tile.type in ("2d maze", "3d pipes", "3d maze") for t in tiles)
    # Layers overlap by their configured fraction of the screen height
    back, front = widget._layers
    assert front.y < back.y + back.height


@pytest.mark.parametrize("configs, expected", [
    ([LayerConfig(speed=1.0, height=0.75), LayerConfig(speed=1.0, height=0.25)], [(0, 300), (300, 100)]),
    ([LayerConfig(speed=1.0, height=0.25), LayerConfig(speed=1.0)], [(0, 100), (100, 300)]),
    ([LayerConfig(speed=1.0)] * 3, [(0, 133), (133, 134), (267, 133)]),  # rounding leaves no gaps
    ([LayerConfig(speed=1.0, height=0.5), LayerConfig(speed=1.0, overlap=0.1)], [(0, 200), (160, 240)]),
])
def test_layers_take_their_share_of_the_height(qapp, configs, expected):
    w = EndlessScrollWidget(fullscreen=False, layers=configs)
    try:
        w._timer.stop()
        w.resize(800, 400)
        w._layout_layers()
        assert [(layer.y, layer.height) for layer in w._layers] == expected
    finally:
        w._asset_loader.shutdown()
        w.close()


def test_each_layer_gets_its_pool(qapp, tile_type, caplog):
    tile_type("fake")
    back, front, shared = meta("back.png"), meta("front.png"), meta("shared.png")
    maze = meta("maze:0")
    assets = AssetPools(all=[back, front, shared, maze],
                        pools={"back": [back, maze], "front": [front, maze]}, procedural=[maze])
    w = EndlessScrollWidget(fullscreen=False, layers=[
        LayerConfig(speed=1.0, pools=("back",)), LayerConfig(speed=1.0, pools=("front",)),
        LayerConfig(speed=1.0), LayerConfig(speed=1.0, pools=("typo",)),
        LayerConfig(speed=1.0, pools=("back", "front"))])
    try:
        w._timer.stop()
        with caplog.at_level(logging.WARNING):
            w.build_layers(assets)
        pools = [{m.resource_filename for m in layer.layout.picker._assets} for layer in w._layers]
        assert pools == [{"back.png", "maze:0"}, {"front.png", "maze:0"},
                         {"back.png", "front.png", "shared.png", "maze:0"}, {"maze:0"},
                         {"back.png", "front.png", "maze:0"}]
        assert "Layer 3: no assets.json source has pool 'typo' (known: 'back', 'front')" in caplog.text
    finally:
        w._asset_loader.shutdown()
        w.close()


def test_layer_types_filter_what_a_layer_shows(qapp, tile_type, caplog):
    tile_type("fake")
    tile_type("other")
    a, b = meta("a.png"), meta("b.png", type="other")
    assets = AssetPools(all=[a, b], pools={"back": [a, b]})
    w = EndlessScrollWidget(fullscreen=False, layers=[
        LayerConfig(speed=1.0, types=("other",)), LayerConfig(speed=1.0, pools=("back",), types=("fake",)),
        LayerConfig(speed=1.0, types=("hologram",))])
    try:
        w._timer.stop()
        with caplog.at_level(logging.WARNING):
            w.build_layers(assets)
        pools = [{m.resource_filename for m in layer.layout.picker._assets} for layer in w._layers]
        assert pools == [{"b.png"}, {"a.png"}, set()]
        assert "Layer 2: unknown tile type(s) 'hologram'" in caplog.text
        assert "Layer 2 has no assets to show of types ['hologram']" in caplog.text
    finally:
        w._asset_loader.shutdown()
        w.close()


def test_opengl_falls_back_to_raster_without_a_context(qapp, monkeypatch):
    monkeypatch.setattr(VaeScroll, "opengl_available", lambda: False)
    w = VaeScroll.create_widget("opengl", fullscreen=False, layers=[LayerConfig(speed=1.0)])
    try:
        assert type(w) is EndlessScrollWidget
    finally:
        w._timer.stop()
        w._asset_loader.shutdown()
        w.close()


def test_renderer_setting_selects_the_widget(qapp, use_settings):
    use_settings({"renderer": "raster"})
    w = VaeScroll.create_widget(fullscreen=False, layers=[LayerConfig(speed=1.0)])
    try:
        assert w.RENDERER == "raster"
    finally:
        w._timer.stop()
        w._asset_loader.shutdown()
        w.close()


def test_opengl_widget_paints(qapp, gl, use_settings, procedural_tiles):
    use_settings({"tile 2d maze": {"count": 4, "maze size": [8, 5], "speed": 500}})
    w = GLEndlessScrollWidget(fullscreen=False, layers=[LayerConfig(speed=3.0)])
    try:
        w._timer.stop()
        w.resize(400, 200)
        w.build_layers(procedural_tiles)
        for _ in range(30):
            w._tick()
        image = w.grabFramebuffer()
        assert not image.isNull() and image.width() == 400
    finally:
        w._asset_loader.shutdown()
        w.close()


def test_wheel_speed_change(widget):
    layer = widget._layers[1]  # negative speed: "faster" means more negative
    layer.adjust_speed(0.5)
    assert layer.speed == pytest.approx(-2.5)
    layer.adjust_speed(-3.0)
    assert layer.speed == pytest.approx(0.5)  # slowing past zero reverses


# ----------------------------------------------------------------------
# Archiving (middle click)
# ----------------------------------------------------------------------
def test_archive_file_moves_into_a_new_folder(tmp_path):
    asset = tmp_path / "pic.png"
    asset.write_bytes(b"x")
    archive = tmp_path / "archive" / "nested"
    assert archive_file(str(asset), str(archive))
    assert not asset.exists()
    assert (archive / "pic.png").read_bytes() == b"x"


def test_archive_file_reports_a_failed_move(tmp_path, caplog):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "pic.png").write_bytes(b"old")
    asset = tmp_path / "pic.png"
    asset.write_bytes(b"new")
    with caplog.at_level(logging.ERROR):
        assert not archive_file(str(asset), str(archive))  # already archived: shutil refuses to overwrite
    assert asset.exists()
    assert "Failed to archive" in caplog.text


# ----------------------------------------------------------------------
# --frame-stats
# ----------------------------------------------------------------------
def test_frame_stats_logs_once_per_window(caplog):
    stats = FrameStats("raster", every_seconds=1.0)
    with caplog.at_level(logging.INFO, logger="src.FrameStats"):
        for i in range(61):  # 0 s .. 1 s at 60 fps, painting 2 ms each
            t = i / 60
            stats.record(t, t + 0.002, late_frames=3 if i > 30 else 0)
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert message.startswith("[raster] 60.0 fps, paint avg 2.00 ms")
    assert "late frames 3" in message


def test_a_failing_layer_does_not_freeze_the_others(qapp, use_settings, tile_type, caplog):
    """An exception in one layer's tick used to skip every later layer and the repaint, every frame."""
    tile_type("good")
    bad = tile_type("bad")
    bad.fail = True

    def tick(self, now, visible):
        if type(self).fail:
            raise RuntimeError("boom")
    bad.tick = tick

    w = EndlessScrollWidget(fullscreen=False, layers=[
        LayerConfig(speed=3.0, types=("bad",)), LayerConfig(speed=3.0, types=("good",))])
    try:
        w._timer.stop()
        w.resize(800, 400)
        w.build_layers(AssetPools(all=[meta("b.png", type="bad"), meta("g.png", type="good")]))
        tile = w._layers[1].layout.tiles[-1]  # one that stays on the strip
        before = tile.x
        with caplog.at_level(logging.ERROR):
            for _ in range(3):
                w._tick()
        assert tile.x < before  # the good layer kept scrolling
        assert "boom" in caplog.text
        # The failing layer is rebuilt, and runs again once the cause is gone
        bad.fail = False
        tile = w._layers[0].layout.tiles[-1]
        x = tile.x
        w._tick()
        assert tile.x < x
    finally:
        w._asset_loader.shutdown()
        w.close()


# ----------------------------------------------------------------------
# Why the app exited
# ----------------------------------------------------------------------
@pytest.fixture
def exits(widget, monkeypatch, caplog):
    """The widget, and a function returning the exit reasons logged. Quitting does nothing."""
    monkeypatch.setattr("src.ScrollWidget.QApplication.quit", lambda: None)
    caplog.set_level(logging.INFO, logger="src.ScrollWidget")
    return widget, lambda: [r.getMessage() for r in caplog.records if r.getMessage().startswith("Exiting")]


@pytest.mark.parametrize("key, modifiers, expected", [
    (Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier, "Escape"),
    (Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier, "ControlModifier+C"),
    (0x7654321, Qt.KeyboardModifier.NoModifier, "unknown key 124076833"),
])
def test_exit_by_key_is_logged_once(exits, key, modifiers, expected):
    w, reasons = exits
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, modifiers))
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, modifiers))
    w.close()  # what quitting does next
    assert reasons() == [f"Exiting: key pressed ({expected})."]


def test_exit_by_click_is_logged(exits):
    w, reasons = exits
    position = QPointF(30, 5000)  # below every layer
    w.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, position, position, Qt.MouseButton.BackButton,
                                  Qt.MouseButton.BackButton, Qt.KeyboardModifier.NoModifier))
    assert reasons() == ["Exiting: BackButton clicked at (30, 5000)."]


def test_exit_by_closing_the_window_is_logged(exits):
    w, reasons = exits
    w.close()
    w._on_about_to_quit()
    assert reasons() == ["Exiting: the window was closed."]


def test_an_exit_from_elsewhere_is_logged(exits):
    w, reasons = exits
    w._on_about_to_quit()
    assert reasons() == ["Exiting: Qt was told to quit, but not by the slideshow."]


# ----------------------------------------------------------------------
# Minus: rolling a tile back
# ----------------------------------------------------------------------
@pytest.mark.parametrize("modifiers", [Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier])
def test_minus_rolls_back_the_tile_under_the_cursor_and_never_quits(exits, procedural_tiles, monkeypatch, modifiers):
    w, reasons = exits
    w.build_layers(procedural_tiles)
    w._tick()
    layer = w._layers[0]
    tile = next(t for t in layer.layout.tiles if t.x >= 0 and t.right <= w.width())
    position = QPointF(tile.x + tile.width / 2, layer.y + 5)
    called = []
    monkeypatch.setattr(layer.layout, "roll_back", lambda t: called.append(t) or True)
    for where in (position, QPointF(30, 5000)):  # on the tile, then below every layer
        monkeypatch.setattr(w, "_cursor_position", lambda where=where: where)
        w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Minus, modifiers))
    assert called == [tile] and reasons() == []


# ----------------------------------------------------------------------
# Hiding the cursor
# ----------------------------------------------------------------------
def move_mouse(w, x, y):
    position = QPointF(x, y)
    w.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, position, w.mapToGlobal(position), Qt.MouseButton.NoButton,
                                 Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))


def test_the_cursor_hides_when_the_mouse_stands_still(widget):
    shape = lambda: widget.cursor().shape()  # noqa: E731
    assert widget._cursor_timer.isActive() and widget._cursor_timer.interval() == 8000
    assert shape() == Qt.CursorShape.ArrowCursor
    widget._cursor_timer.timeout.emit()  # 8 s later
    assert shape() == Qt.CursorShape.BlankCursor
    move_mouse(widget, 10, 10)
    assert shape() == Qt.CursorShape.ArrowCursor and widget._cursor_timer.isActive()
    widget._cursor_timer.timeout.emit()
    move_mouse(widget, 10, 10)  # not a move: still hidden
    assert shape() == Qt.CursorShape.BlankCursor
    move_mouse(widget, 11, 10)
    assert shape() == Qt.CursorShape.ArrowCursor


@pytest.mark.parametrize("seconds", [0, -1])
def test_the_cursor_can_stay(qapp, use_settings, seconds):
    use_settings({"hide cursor seconds": seconds})
    w = EndlessScrollWidget(fullscreen=False, layers=[LayerConfig(speed=1.0)])
    try:
        w._timer.stop()
        move_mouse(w, 10, 10)
        assert not w._cursor_timer.isActive()
    finally:
        w._asset_loader.shutdown()
        w.close()


# ----------------------------------------------------------------------
# Switching away: Alt+Tab
# ----------------------------------------------------------------------
@pytest.mark.parametrize("key", [Qt.Key.Key_Alt, Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Meta])
def test_a_modifier_alone_does_not_quit(exits, key):
    w, reasons = exits
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.AltModifier))
    assert reasons() == []
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.AltModifier))
    assert reasons() == ["Exiting: key pressed (AltModifier+Tab)."]


def test_minimised_freezes_everything_until_shown_again(widget, procedural_tiles, monkeypatch):
    widget.build_layers(procedural_tiles)
    widget._timer.start()
    widget._tick()
    advanced = []
    monkeypatch.setattr(widget, "_tick", advanced.append)
    widget._set_background(True)
    assert not widget._timer.isActive() and all(layer.layout.frozen for layer in widget._layers)
    widget._advance()  # a frame queued before it was minimised
    assert advanced == []
    widget._clock.last = 1.0
    widget._set_background(False)
    assert widget._timer.isActive() and not any(layer.layout.frozen for layer in widget._layers)
    assert widget._clock.last is None  # the time away isn't a frame to catch up on
    widget._advance()
    assert len(advanced) == 1


def test_window_state_changes_freeze_and_thaw(widget, monkeypatch):
    calls = []
    monkeypatch.setattr(widget, "_set_background", calls.append)
    for minimised in (True, False):
        monkeypatch.setattr(widget, "isMinimized", lambda minimised=minimised: minimised)
        widget.changeEvent(QEvent(QEvent.Type.WindowStateChange))
    assert calls == [True, False]


@pytest.mark.parametrize("fullscreen, was_active, expected", [(True, True, 1), (False, True, 0), (True, False, 0)])
def test_losing_focus_minimises_only_fullscreen(widget, monkeypatch, fullscreen, was_active, expected):
    """Only in fullscreen, and only once it has been the active window (not if it never got focus at startup)."""
    minimised = []
    monkeypatch.setattr(widget, "_fullscreen", fullscreen)
    monkeypatch.setattr(widget, "_was_active", was_active)
    monkeypatch.setattr(widget, "isActiveWindow", lambda: False)
    monkeypatch.setattr(widget, "showMinimized", lambda: minimised.append(True))
    monkeypatch.setattr("src.ScrollWidget.QTimer.singleShot", lambda ms, fn: fn())
    widget.changeEvent(QEvent(QEvent.Type.ActivationChange))
    assert len(minimised) == expected


@pytest.mark.parametrize("key", [Qt.Key.Key_VolumeUp, Qt.Key.Key_VolumeDown, Qt.Key.Key_VolumeMute,
                                 Qt.Key.Key_MediaTogglePlayPause, Qt.Key.Key_MediaPlay, Qt.Key.Key_MediaPause,
                                 Qt.Key.Key_MediaStop, Qt.Key.Key_MediaNext, Qt.Key.Key_MediaPrevious])
def test_media_keys_do_not_quit(exits, key):
    w, reasons = exits
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
    assert reasons() == []


def test_the_pause_break_key_still_quits(exits):
    w, reasons = exits
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Pause, Qt.KeyboardModifier.NoModifier))
    assert reasons() == ["Exiting: key pressed (Pause)."]
