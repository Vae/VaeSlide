"""
Shared fixtures.

Every test runs against its own settings (built-in defaults unless the test
overrides them), never the user's settings.json. Qt runs headless, where
there's no OpenGL, so tests that take the `gl` fixture skip; `pytest --gl`
runs on the desktop platform instead and fails them if GL is missing.
"""

import json
import os
from concurrent.futures import Future
from typing import ClassVar

import pytest
from PySide6.QtWidgets import QApplication

import src.Settings as settings_module
import src.Tile3DMaze as maze3d_module
import src.TileVideo as video_module
import src.TransitionWetPlate as wet_plate_module
from src.Settings import Settings, reset_config_caches
from src.Tile import Tile
from src.TileTypes import TILE_TYPES
from src.TileVideo import TileVideo


GL_SKIP_REASON = "no OpenGL context on this platform (e.g. QT_QPA_PLATFORM=offscreen)"


def pytest_addoption(parser):
    parser.addoption("--gl", action="store_true",
                     help="Run on the desktop platform so the GL tests run; fail them if there's no OpenGL.")


def pytest_configure(config):
    # Before any test creates the QApplication. An explicit QT_QPA_PLATFORM always wins.
    if not config.getoption("--gl"):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def pytest_collection_modifyitems(config, items):
    # `pytest -m gl` selects the GL tests, `-m "not gl"` the rest
    for item in items:
        if "gl" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.gl)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    skipped = [r for r in terminalreporter.stats.get("skipped", [])
               if isinstance(r.longrepr, tuple) and GL_SKIP_REASON in r.longrepr[2]]
    if skipped:
        terminalreporter.write_line(
            f"{len(skipped)} GL test(s) skipped: no OpenGL here. Run `pytest --gl` on a desktop to include them.",
            yellow=True)


@pytest.fixture(scope="session")
def gl_available(qapp) -> bool:
    from src.ScrollWidgetGL import opengl_available
    return opengl_available()


@pytest.fixture
def gl(request, gl_available):
    """Take this in any test that needs an OpenGL context: it skips without one, or fails under --gl."""
    if not gl_available:
        if request.config.getoption("--gl"):
            pytest.fail(f"--gl was given, but there is {GL_SKIP_REASON}")
        pytest.skip(GL_SKIP_REASON)


@pytest.fixture(scope="session")
def qapp():
    """The QApplication; needed by tests that paint or create widgets."""
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def use_settings(tmp_path, monkeypatch):
    """
    Install isolated settings. Call the fixture with a dict to override
    values, e.g. use_settings({"tile 2d maze": {"speed": 50}}). Without a call,
    the test sees the built-in defaults.
    """
    def install(values: dict | None = None) -> Settings:
        path = tmp_path / "settings.json"
        path.write_text(json.dumps(values or {}), encoding="utf-8")
        settings = Settings(str(path))
        monkeypatch.setattr(settings_module, "_instance", settings)
        reset_config_caches()
        return settings

    install()
    yield install
    reset_config_caches()


@pytest.fixture(autouse=True)
def reset_video_count(monkeypatch):
    """TileVideo.active_count is process-wide; start every test at 0."""
    monkeypatch.setattr(TileVideo, "active_count", 0)


class InlineWorkers:
    """Stands in for a ThreadPoolExecutor: runs each job as it's submitted, so tests don't wait on threads."""

    def submit(self, fn, *args, **kwargs) -> Future:
        future: Future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as e:  # handed over like a real worker's
            future.set_exception(e)
        return future


@pytest.fixture(autouse=True)
def inline_workers(monkeypatch):
    """
    The worker threads (the wet plate's, video frames' and 3D maze frames') run their jobs at
    once: fake clocks then see them done straight away.
    """
    monkeypatch.setattr(wet_plate_module, "_workers", InlineWorkers())
    monkeypatch.setattr(video_module, "_frame_workers", InlineWorkers())
    monkeypatch.setattr(maze3d_module, "_render_workers", InlineWorkers())


@pytest.fixture
def tile_type(monkeypatch):
    """
    Factory that registers a lightweight Tile type (no Qt, no files) in
    TILE_TYPES for the duration of the test, e.g. Fake = tile_type("fake").

    Class attributes control its behaviour: allow (can_select), multiplier
    (selection_weight_multiplier), start_ready (is_ready of new tiles).
    Every instance is recorded in `created`.
    """
    def make(name: str = "fake") -> type:
        class FakeTile(Tile):
            TYPE = name
            SCANNER = None
            allow = True
            multiplier = 1.0
            start_ready = True
            created: ClassVar[list] = []

            def __init__(self, meta_tile, x, h, ctx):
                super().__init__(meta_tile, x, h, ctx)
                self.ready = type(self).start_ready
                self.swappable = True
                self.removed_called = False
                type(self).created.append(self)

            @classmethod
            def can_select(cls, replacing=None):
                return cls.allow

            @classmethod
            def selection_weight_multiplier(cls):
                return cls.multiplier

            def is_ready(self):
                return self.ready

            def can_swap(self):
                return self.swappable

            def removed(self):
                self.removed_called = True

        FakeTile.created = []
        FakeTile.__name__ = f"FakeTile_{name}"
        monkeypatch.setitem(TILE_TYPES, name, FakeTile)
        return FakeTile

    return make

