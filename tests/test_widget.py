"""Smoke tests: the real widget runs its tick loop with procedural (maze) tiles only, and its helpers."""

import logging

import pytest

from src import VaeScroll
from src.AssetLibrary import load_meta_tiles
from src.FrameStats import FrameStats
from src.MediaCache import MediaCache
from src.ScrollLayer import LayerConfig
from src.ScrollWidget import EndlessScrollWidget, archive_file
from src.ScrollWidgetGL import GLEndlessScrollWidget


@pytest.fixture
def procedural_tiles(tmp_path):
    """The MetaTiles of the procedural tile types, as main() loads them with an empty assets.json."""
    return load_meta_tiles([], MediaCache(str(tmp_path / "cache.json")))


@pytest.fixture
def widget(qapp, use_settings):
    use_settings({"tile maze": {"count": 6, "maze size": [8, 5], "speed": 500}})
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
        assert tiles and all(t.meta_tile.type in ("maze", "3d pipes") for t in tiles)
    # Layers overlap by their configured fraction of the screen height
    back, front = widget._layers
    assert front.y < back.y + back.height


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
    use_settings({"tile maze": {"count": 4, "maze size": [8, 5], "speed": 500}})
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
