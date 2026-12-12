"""
Background image loading: AssetLoader (worker threads, delivery on the GUI
thread, shutdown), ImageCache (caching and purging) and TileImage's use of
both. Every image is generated in tmp_path.
"""

import logging
import threading
import time
from concurrent.futures import Future
from types import SimpleNamespace
from typing import Callable, cast

import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtMultimedia import QVideoFrame

import src.ImageCache as image_cache_module
import src.TileVideo as video_module
from src.AssetLoader import AssetLoader
from src.ImageCache import PURGE_TIMEOUT, ImageCache
from src.Tile import TileContext
from src.TileImage import TileImage
from src.TileVideo import FrameConverter, TileVideo
from tests.helpers import meta


@pytest.fixture
def write_image(qapp, tmp_path):
    """Factory: write a solid-colour PNG of the given size and return its path."""
    def write(name: str = "image.png", size=(200, 100), color: str = "red") -> str:
        image = QImage(size[0], size[1], QImage.Format.Format_ARGB32)
        image.fill(QColor(color))
        path = (tmp_path / name).as_posix()
        assert image.save(path)
        return path
    return write


@pytest.fixture
def make_loader():
    """Factory for AssetLoaders that are all shut down after the test."""
    loaders = []

    def make(threads: int = 2, cache: ImageCache | None = None) -> AssetLoader:
        loader = AssetLoader(cache or ImageCache(), threads)
        loaders.append(loader)
        return loader

    yield make
    for loader in loaders:
        loader.shutdown()


def deliver_until(loader: AssetLoader, done: Callable[[], object], timeout: float = 5.0) -> None:
    """Call process_completed() like the widget's _tick does, until `done()` holds."""
    deadline = time.monotonic() + timeout
    while True:
        loader.process_completed()
        if done():
            return
        if time.monotonic() > deadline:
            pytest.fail("timed out waiting for the asset loader")
        time.sleep(0.005)


class Recorder:
    """An ImageCallback that records each result and the thread it ran on."""

    def __init__(self):
        self.results: list = []
        self.threads: list = []

    def __call__(self, image):
        self.results.append(image)
        self.threads.append(threading.current_thread())


# ----------------------------------------------------------------------
# AssetLoader
# ----------------------------------------------------------------------
def test_loads_scaled_to_the_requested_height(make_loader, write_image):
    loader, got = make_loader(), Recorder()
    loader.request_scaled_image(write_image(size=(200, 100)), 50, got)
    deliver_until(loader, lambda: got.results)
    image = got.results[0]
    assert (image.width(), image.height()) == (100, 50)
    assert image.pixelColor(50, 25) == QColor("red")


def test_callbacks_run_only_inside_process_completed_on_the_calling_thread(make_loader, write_image):
    loader, got = make_loader(), Recorder()
    gate = threading.Event()
    done = threading.Event()

    def transform(image: QImage) -> QImage:
        gate.wait(5)
        done.set()
        return image

    loader.request_scaled_image(write_image(), 50, got, transform=transform)
    gate.set()
    assert done.wait(5)
    time.sleep(0.05)  # the worker has long finished, but nothing is delivered without process_completed
    assert got.results == []

    deliver_until(loader, lambda: got.results)
    assert got.threads == [threading.current_thread()]


def test_transform_runs_on_a_worker_thread_after_scaling(make_loader, write_image):
    loader, got = make_loader(), Recorder()
    seen = {}

    def transform(image: QImage) -> QImage:
        seen["thread"] = threading.current_thread().name
        seen["height"] = image.height()
        out = QImage(image)
        out.fill(QColor("blue"))
        return out

    loader.request_scaled_image(write_image(), 40, got, transform=transform)
    deliver_until(loader, lambda: got.results)
    assert seen["thread"].startswith("asset_loader")
    assert seen["height"] == 40
    assert got.results[0].pixelColor(0, 0) == QColor("blue")


def test_unreadable_file_delivers_none(make_loader, tmp_path, qapp):
    bad = tmp_path / "broken.png"
    bad.write_bytes(b"not an image")
    loader, got = make_loader(), Recorder()
    loader.request_scaled_image(bad.as_posix(), 50, got)
    loader.request_scaled_image((tmp_path / "missing.png").as_posix(), 50, got)
    deliver_until(loader, lambda: len(got.results) == 2)
    assert got.results == [None, None]


def test_exception_in_a_worker_is_logged_and_delivers_none(make_loader, write_image, caplog):
    def transform(image: QImage) -> QImage:
        raise RuntimeError("transform broke")

    loader, got = make_loader(), Recorder()
    with caplog.at_level(logging.ERROR, logger="src.AssetLoader"):
        loader.request_scaled_image(write_image(), 50, got, transform=transform)
        deliver_until(loader, lambda: got.results)
    assert got.results == [None]
    assert "transform broke" in caplog.text


def test_process_completed_delivers_every_finished_load_at_once(make_loader, write_image):
    loader, got = make_loader(threads=3), Recorder()
    paths = [write_image(f"{i}.png") for i in range(6)]
    for path in paths:
        loader.request_scaled_image(path, 20, got)
    deadline = time.monotonic() + 5
    while loader._completed.qsize() < len(paths):  # wait for the workers, without delivering
        assert time.monotonic() < deadline, "loads did not finish"
        time.sleep(0.005)
    loader.process_completed()
    assert len(got.results) == len(paths)
    assert all(image is not None and image.height() == 20 for image in got.results)


def test_thread_count_is_at_least_one(make_loader, write_image):
    loader, got = make_loader(threads=0), Recorder()
    assert loader._num_threads == 1
    loader.request_scaled_image(write_image(), 10, got)
    deliver_until(loader, lambda: got.results)


def test_requests_after_shutdown_are_ignored(make_loader, write_image):
    loader, got = make_loader(), Recorder()
    loader.shutdown()
    loader.request_scaled_image(write_image(), 50, got)  # must not raise on the shut-down executor
    time.sleep(0.05)
    loader.process_completed()
    assert got.results == []


def test_shutdown_drops_queued_loads_and_lets_running_ones_finish(make_loader, write_image):
    loader = make_loader(threads=1)
    running, queued = Recorder(), Recorder()
    started, release = threading.Event(), threading.Event()

    def block(image: QImage) -> QImage:
        started.set()
        release.wait(5)
        return image

    loader.request_scaled_image(write_image("a.png"), 50, running, transform=block)
    assert started.wait(5)
    loader.request_scaled_image(write_image("b.png"), 50, queued)  # waits behind the single worker
    loader.shutdown()
    release.set()

    deliver_until(loader, lambda: running.results)
    assert running.results[0] is not None
    loader.process_completed()
    assert queued.results == []  # cancelled: never delivered, not even as None


# ----------------------------------------------------------------------
# ImageCache
# ----------------------------------------------------------------------
@pytest.fixture
def clock(monkeypatch):
    """A fake time.time() for ImageCache; advance it with clock.now += seconds."""
    fake = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(image_cache_module, "time", SimpleNamespace(time=lambda: fake.now))
    return fake


def test_cache_returns_the_same_image_without_reading_the_file_again(write_image, tmp_path):
    cache = ImageCache()
    path = write_image()
    first = cache.get_image(path)
    assert first is not None
    (tmp_path / "image.png").unlink()
    assert cache.get_image(path) is first


def test_failed_loads_are_not_cached(write_image, tmp_path, qapp):
    cache = ImageCache()
    path = (tmp_path / "late.png").as_posix()
    assert cache.get_image(path) is None
    write_image("late.png")
    assert cache.get_image(path) is not None


def test_unused_images_are_purged_after_the_timeout(write_image, tmp_path, clock):
    cache = ImageCache()
    path = write_image()
    assert cache.get_image(path) is not None
    (tmp_path / "image.png").unlink()

    clock.now += PURGE_TIMEOUT - 1
    assert cache.get_image(path) is not None  # still cached; this access also refreshes it
    clock.now += PURGE_TIMEOUT - 1
    assert cache.get_image(path) is not None
    clock.now += PURGE_TIMEOUT + 1
    assert cache.get_image(path) is None  # purged, and the file is gone


def test_purge_only_drops_expired_entries(write_image, tmp_path, clock):
    cache = ImageCache()
    old, fresh = write_image("old.png"), write_image("fresh.png")
    cache.get_image(old)
    clock.now += PURGE_TIMEOUT / 2
    cache.get_image(fresh)
    (tmp_path / "old.png").unlink()
    (tmp_path / "fresh.png").unlink()

    clock.now += PURGE_TIMEOUT / 2 + 1
    assert cache.get_image(fresh) is not None
    assert cache.get_image(old) is None


def test_cache_is_safe_to_use_from_many_threads(write_image):
    cache = ImageCache()
    paths = [write_image(f"{i}.png", size=(64, 32)) for i in range(4)]
    failures = []

    def work():
        for _ in range(25):
            for path in paths:
                image = cache.get_image(path)
                if image is None or image.size().width() != 64:
                    failures.append(path)

    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert failures == []


# ----------------------------------------------------------------------
# TileImage on a real AssetLoader
# ----------------------------------------------------------------------
def image_tile(loader: AssetLoader, path: str, h: int = 50) -> TileImage:
    return TileImage(meta(path, 200, 100, type="image"), 0.0, h, TileContext(asset_loader=loader))


def flush(loader: AssetLoader, write_image) -> None:
    """On a one-thread loader, deliver everything requested so far (results arrive in order)."""
    marker = Recorder()
    loader.request_scaled_image(write_image("flush.png"), 1, marker)
    deliver_until(loader, lambda: marker.results)


def test_image_tile_becomes_ready_when_its_load_is_delivered(make_loader, write_image):
    loader = make_loader()
    tile = image_tile(loader, write_image())
    assert not tile.is_ready()
    assert tile.content_key() is None
    deliver_until(loader, tile.is_ready)
    assert tile._pixmap.height() == 50
    assert tile.content_key() is not None
    assert not tile.load_failed


def test_image_tile_marks_a_failed_load(make_loader, tmp_path, qapp):
    loader = make_loader()
    tile = image_tile(loader, (tmp_path / "missing.png").as_posix())
    deliver_until(loader, lambda: tile.load_failed)
    assert not tile.is_ready()


def test_image_tile_removed_before_delivery_stays_empty(make_loader, write_image):
    loader = make_loader(threads=1)
    tile = image_tile(loader, write_image())
    tile.removed()
    flush(loader, write_image)
    assert not tile.is_ready()
    assert not tile.load_failed


def test_image_tile_ignores_a_load_for_a_superseded_height(make_loader, write_image):
    loader = make_loader(threads=1)
    tile = image_tile(loader, write_image(), h=100)
    tile.set_height(40)  # before the 100 px load arrives
    flush(loader, write_image)
    assert tile.is_ready()
    assert tile._pixmap.height() == 40


def test_image_tile_keeps_its_pixmap_while_a_new_height_loads(make_loader, write_image):
    loader = make_loader(threads=1)
    tile = image_tile(loader, write_image(), h=50)
    deliver_until(loader, tile.is_ready)
    old_key = tile.content_key()

    tile.set_height(80)
    assert tile.is_ready() and tile.content_key() == old_key  # drawn stretched meanwhile
    deliver_until(loader, lambda: tile.content_key() != old_key)
    assert tile._pixmap.height() == 80


def test_image_tile_set_height_to_the_same_height_does_not_reload(make_loader, write_image):
    loader = make_loader(threads=1)
    tile = image_tile(loader, write_image(), h=50)
    deliver_until(loader, tile.is_ready)
    requests = []
    loader.request_scaled_image = lambda *args, **kwargs: requests.append(args)
    tile.set_height(50)
    assert requests == []


def test_image_tile_loads_its_detail_after_the_normal_copy_and_keeps_it_until_replaced(make_loader, write_image):
    loader = make_loader(threads=1)
    tile = image_tile(loader, write_image(), h=50)
    tile.set_detail_height(70)
    deliver_until(loader, tile.is_ready)
    deliver_until(loader, lambda: tile._detail_pixmap is not None)
    assert tile._pixmap.height() == 50 and tile._detail_pixmap.height() == 70
    tile.set_detail_height(90)
    assert tile._detail_pixmap.height() == 70  # no drop in quality while the next one loads
    deliver_until(loader, lambda: tile._detail_pixmap.height() == 90)
    tile.set_detail_height(None)
    assert tile._detail_pixmap is None


@pytest.mark.parametrize("detail, frame_height, expected", [
    (None, 400, 50),   # scaled to the tile
    (60, 100, 100),    # zoomed in: kept as it is,
    (60, 400, 120),    # but at most twice the height it's shown at
])
def test_video_frames_are_larger_while_zoomed_in(qapp, detail, frame_height, expected):
    video = TileVideo.__new__(TileVideo)  # no player needed
    video.meta_tile, video._height = meta("v", 200, 100), 50
    video.scaled_img, video._frames = QImage(), FrameConverter("v")
    video.set_detail_height(detail)
    image = QImage(2 * frame_height, frame_height, QImage.Format.Format_ARGB32)
    video.process_frame(SimpleNamespace(isValid=lambda: True, toImage=lambda: image))
    assert video.is_ready()  # converted (at once in tests), then picked up
    assert (video.scaled_img.width(), video.scaled_img.height()) == (2 * expected, expected)


# ----------------------------------------------------------------------
# Video frames become images on a worker thread (FrameConverter)
# ----------------------------------------------------------------------
class HeldFrameWorkers:
    """Stands in for the video frame workers: jobs wait until run()."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn, *args):
        future = Future()
        self.jobs.append((future, fn, args))
        return future

    def run(self):
        future, fn, args = self.jobs.pop(0)
        if future.set_running_or_notify_cancel():
            future.set_result(fn(*args))


def fake_frame(width, height=50, color="red"):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    return cast(QVideoFrame, SimpleNamespace(isValid=lambda: True, toImage=lambda: image))


@pytest.fixture
def held_frames(monkeypatch):
    workers = HeldFrameWorkers()
    monkeypatch.setattr(video_module, "_frame_workers", workers)
    return workers


def test_one_frame_converts_at_a_time_and_the_newest_waiting_one_goes_next(qapp, held_frames):
    frames = FrameConverter("v")
    frames.offer(fake_frame(10), 10, 50, None)
    assert len(held_frames.jobs) == 1 and frames.take() is None  # still converting
    frames.offer(fake_frame(20), 20, 50, None)
    frames.offer(fake_frame(30), 30, 50, None)  # replaces the 20 px one, which is never converted
    assert len(held_frames.jobs) == 1
    held_frames.run()
    assert frames.take().width() == 10 and len(held_frames.jobs) == 1  # done: the newest starts
    held_frames.run()
    assert frames.take().width() == 30 and held_frames.jobs == [] and frames.take() is None


def test_frames_are_fitted_to_the_tile_as_it_was_when_offered(qapp, held_frames):
    frames = FrameConverter("v")
    frames.offer(fake_frame(400, 200), 200, 100, None)
    held_frames.run()
    image = frames.take()
    assert (image.width(), image.height()) == (200, 100)


def test_a_video_shows_a_frame_only_once_it_has_been_converted(qapp, held_frames):
    video = TileVideo.__new__(TileVideo)  # no player needed
    video.meta_tile, video._height, video._detail_height = meta("v", 200, 100), 50, None
    video.scaled_img, video._frames = QImage(), FrameConverter("v")
    video.process_frame(fake_frame(100))
    assert not video.is_ready()  # on the worker: the GUI thread doesn't wait for it
    held_frames.run()
    assert video.is_ready() and video.scaled_img.width() == 100
    video.process_frame(fake_frame(100, color="blue"))
    held_frames.run()
    video.tick(0.0, True)  # a shown video picks frames up as it ticks
    assert video.scaled_img.pixelColor(0, 0) == QColor("blue")


def test_a_closed_converter_drops_its_frames(qapp, held_frames):
    frames = FrameConverter("v")
    frames.offer(fake_frame(10), 10, 50, None)
    future = held_frames.jobs[0][0]
    frames.offer(fake_frame(20), 20, 50, None)
    frames.close()
    assert future.cancelled() and frames.take() is None
    frames.offer(fake_frame(30), 30, 50, None)
    assert len(held_frames.jobs) == 1  # only the cancelled one: nothing new starts


def test_a_frame_that_fails_to_convert_is_skipped(qapp, held_frames):
    frames = FrameConverter("v")
    broken = cast(QVideoFrame, SimpleNamespace(isValid=lambda: True, toImage=lambda: QImage()))  # a null image
    frames.offer(broken, 10, 50, None)
    held_frames.run()
    assert frames.take() is None
    frames.offer(fake_frame(10), 10, 50, None)
    held_frames.run()
    assert frames.take() is not None


def test_frames_convert_off_the_gui_thread(qapp, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    workers = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(video_module, "_frame_workers", workers)
    threads = []
    image = QImage(10, 50, QImage.Format.Format_ARGB32)

    def to_image():
        threads.append(threading.current_thread())
        return image

    frames = FrameConverter("v")
    frames.offer(cast(QVideoFrame, SimpleNamespace(isValid=lambda: True, toImage=to_image)), 10, 50, None)
    deadline = time.monotonic() + 10
    result = None
    while result is None and time.monotonic() < deadline:
        result = frames.take()
        time.sleep(0.001)
    workers.shutdown()
    assert result is not None and threads[0] is not threading.main_thread()
