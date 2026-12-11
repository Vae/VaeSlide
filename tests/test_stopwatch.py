"""The slow frame log: timed steps, what is logged and when, and the widget feeding it."""

import gc
import logging
import threading
import time

import pytest
import shiboken6

from src import GLContext, Stopwatch
from src.AssetLibrary import AssetPools
from src.ScrollLayer import LayerConfig
from src.ScrollWidget import EndlessScrollWidget
from src.Stopwatch import Recorder, background, begin_frame, timed
from helpers import GLCanvas, meta


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def wait(self, ms: float) -> None:
        self.now += ms / 1000


@pytest.fixture
def clock(monkeypatch):
    """A running recorder with a 40 ms threshold on a fake clock, one frame already begun."""
    c = Clock()
    Stopwatch.start(40.0)
    recorder = Stopwatch._recorder
    assert recorder is not None
    gc.callbacks.remove(recorder.on_gc)  # a real collection would read the fake clock: harmless, but keep it out
    recorder.clock = c
    begin_frame("", lambda: "")
    yield c
    gc.callbacks.append(recorder.on_gc)
    Stopwatch.stop()


@pytest.fixture
def reports(caplog):
    caplog.set_level(logging.WARNING, logger="src.Stopwatch")
    return lambda: [r.getMessage() for r in caplog.records if r.name == "src.Stopwatch"]


def end_frame(gpu="", scene=""):
    begin_frame(gpu, lambda: scene)


def test_a_slow_frame_is_logged_with_its_steps(clock, reports):
    with timed("animate"):
        for name, ms in (("a.png", 5), ("b.mp4", 50), ("c.png", 2)):
            with timed("create tile", name):
                clock.wait(ms)
        with timed("trivial"):
            clock.wait(0.1)
    with timed("paint"):
        clock.wait(3)
    clock.wait(10)
    end_frame("GPU 2.0 ms", "3 image tiles")
    assert [line.strip() for line in reports()[0].splitlines()] == [
        "Slow frame: 70 ms (GPU 2.0 ms; 3 image tiles)",
        "animate 57.1 ms",
        "create tile 57.0 ms in 3 runs, the slowest 50.0 ms: b.mp4",
        "paint 3.0 ms",
        "not measured 10.0 ms (Qt, the driver, or waiting for the display)",
    ]


def test_normal_frames_are_not_logged_and_start_afresh(clock, reports):
    for _ in range(10):
        with timed("paint"):
            clock.wait(16.7)
        end_frame()
    assert not reports()
    clock.wait(50)
    end_frame()
    assert "paint" not in reports()[0]


def test_a_long_slowdown_does_not_flood_the_log(clock, reports):
    for _ in range(20):
        clock.wait(100)
        end_frame()
    assert len(reports()) == Stopwatch.BURST
    clock.wait(16)
    end_frame()
    clock.now += Stopwatch.BURST_SECONDS
    end_frame()  # idle: nothing was measured in all that time
    clock.wait(100)
    end_frame()
    assert len(reports()) == Stopwatch.BURST + 1
    assert "15 more slow frames before it weren't logged" in reports()[-1]


def test_a_long_frame_is_only_idle_if_nothing_was_measured(clock, reports):
    clock.now += 60.0  # minimized
    end_frame()
    assert not reports()
    with timed("paint"):
        clock.now += 3.0
    end_frame()
    assert len(reports()) == 1


def test_steps_survive_exceptions(clock, reports):
    with pytest.raises(ValueError), timed("animate"), timed("create tile"):
        clock.wait(50)
        raise ValueError
    with timed("paint"):
        clock.wait(5)
    end_frame()
    assert "\n  paint 5.0 ms" in reports()[0]  # not inside the steps that failed


def test_painting_inside_a_step_does_not_end_the_frame(clock, reports):
    with timed("click"):
        clock.wait(30)
        end_frame()
        clock.wait(30)
    end_frame()
    assert len(reports()) == 1 and "click 60.0 ms" in reports()[0]


def test_details_are_only_made_for_the_log_and_cannot_break_it(clock, reports):
    made = []
    with timed("paint", lambda: made.append(1)):
        clock.wait(10)
    end_frame()
    assert not made
    with timed("paint", lambda: 1 / 0):
        clock.wait(50)
    end_frame()
    assert "can't describe it" in reports()[0]


def test_garbage_collection_is_logged(clock, reports):
    recorder = Stopwatch._recorder
    with timed("paint"):
        recorder.on_gc("start", {})
        clock.wait(45)
        recorder.on_gc("stop", {})
    end_frame()
    assert "garbage collection, within the above: 45.0 ms in 1 run(s)" in reports()[0]


def test_work_on_other_threads_is_listed_with_the_frames_it_overlaps(clock, reports):
    loading, go_on = threading.Event(), threading.Event()

    def work():
        with timed("not a step of the frame"), background("load image", "big.png"):
            loading.set()
            go_on.wait(5)

    thread = threading.Thread(target=work)
    thread.start()
    assert loading.wait(5)
    clock.wait(50)
    end_frame()
    clock.wait(20)
    go_on.set()
    thread.join()
    clock.wait(30)
    end_frame()
    clock.wait(50)
    end_frame()
    first, second, third = reports()
    assert "meanwhile on other threads: load image 50 ms so far: big.png" in first
    assert "meanwhile on other threads: load image 70 ms: big.png" in second
    assert "load image" not in third
    assert "not a step" not in first + second + third


def test_off_until_started_and_with_a_threshold_of_zero(reports):
    assert timed("a") is background("b") is Stopwatch._OFF
    hooks = list(gc.callbacks)
    Stopwatch.start(0)
    assert timed("a") is Stopwatch._OFF and gc.callbacks == hooks
    begin_frame("", lambda: pytest.fail("described"))
    Stopwatch.start(10)
    Stopwatch.start(10)  # again: replaces the first
    Stopwatch.stop()
    assert gc.callbacks == hooks


def test_timing_costs_next_to_nothing():
    recorder = Recorder(40.0)
    start = time.perf_counter()
    for _ in range(1000):
        with Stopwatch._Timed(recorder, "draw tile", None):
            pass
    assert time.perf_counter() - start < 0.05  # 50 us each would still be fine; it's about 1


def test_the_widget_reports_its_frames(qapp, use_settings, tile_type, reports):
    Fake = tile_type("fake")
    Fake.tick = lambda self, now, visible: time.sleep(0.005)
    w = EndlessScrollWidget(fullscreen=False, speed_scale=1.0, layers=[LayerConfig(speed=3.0)])
    w._timer.stop()
    w.resize(800, 400)
    w.build_layers(AssetPools(all=[meta("slow.png", 160, 100)], pools={}, procedural=[]))
    Stopwatch.start(1.0)
    try:
        w.grab()
        w._advance()
        w.grab()
    finally:
        Stopwatch.stop()
        w._asset_loader.shutdown()
        w.close()
    report = reports()[0]
    assert "fake tiles)" in report.splitlines()[0]
    for step in ("animate", "layer 0", "animate tile", "slow.png", "not measured"):
        assert step in report


def test_the_gpu_timer_reports_a_frame_later(gl):
    """And carries on when the context is replaced."""
    timer = GLContext.GpuTimer()
    results = []

    def paint(painter):
        results.append(timer.result())
        with timer:
            painter.fillRect(0, 0, 50, 50, "red")

    for _ in range(2):
        canvas = GLCanvas(paint, (50, 50))
        results.clear()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not any(" ms" in r for r in results):
            canvas.grabFramebuffer()
            time.sleep(0.005)
        assert results[0] == "" and results[-1].startswith("GPU ") and " ms" in results[-1]
        canvas.close()
        shiboken6.delete(canvas)  # and its context
        gc.collect()
