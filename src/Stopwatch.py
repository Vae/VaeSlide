"""
Stopwatches for finding the cause of brief slowdowns.

Key steps are wrapped in `with timed("create tile", path):`. Every frame adds
up its own, nested as they ran, and normally that's thrown away. But a frame
that took longer than "slow frame ms" is logged with the whole breakdown:

    Slow frame: 84 ms (GPU 3.1 ms; 5 image, 3 video tiles)
      animate 62.1 ms
        layer 1: 61.8 ms
          swap tiles 58.9 ms
            create tile 58.2 ms: C:/Videos/a.mp4
      paint 4.2 ms
      not measured 17.7 ms (Qt, the driver, or waiting for the display)
      meanwhile on other threads: load image 312 ms: C:/Pictures/b.png

A frame runs from the start of one paint to the start of the next, so it also
covers what happens in between, such as video frames arriving. Work on other
threads is listed because it can hold up the GUI thread (Python runs one
thread at a time, and they share the disk and the CPU). Python's garbage
collector is timed too, as it can run in the middle of anything.

main() calls start(). Until then, timed() does nothing. One frame at a time is
measured, on the thread that called start(); use background() on the others.
"""

import contextlib
import gc
import logging
import threading
import time
from collections import deque
from typing import Callable, ContextManager, Deque, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

SHOWN_MS = 1.0       # steps shorter than this are left out of the log
BURST = 5            # at most this many slow frames are logged
BURST_SECONDS = 10.0  # in this long, so a long slowdown doesn't flood the log
IDLE_SECONDS = 2.0   # a longer frame with nothing to show for it: the window was hidden (see ScrollWidgetGL's stalls)

Detail = object  # what a step worked on: anything with a str(), or a function returning it (only called to log it)


class Step:
    """The time spent in one step during a frame, in all its runs, and the steps inside it."""
    __slots__ = ("children", "runs", "seconds", "slowest", "slowest_detail")

    def __init__(self):
        self.seconds = 0.0
        self.runs = 0
        self.slowest = 0.0
        self.slowest_detail: Detail = None
        self.children: Dict[str, "Step"] = {}


class _Timed:
    """Times one run of a step (see timed)."""
    __slots__ = ("_detail", "_name", "_parent", "_recorder", "_start", "_step")

    def __init__(self, recorder: "Recorder", name: str, detail: Detail):
        self._recorder = recorder
        self._name = name
        self._detail = detail

    def __enter__(self) -> None:
        recorder = self._recorder
        self._parent = parent = recorder.current
        step = parent.children.get(self._name)
        if step is None:
            step = parent.children[self._name] = Step()
        self._step = recorder.current = step
        self._start = recorder.clock()

    def __exit__(self, *exc) -> None:
        recorder, step = self._recorder, self._step
        seconds = recorder.clock() - self._start
        step.seconds += seconds
        step.runs += 1
        if seconds >= step.slowest:
            step.slowest, step.slowest_detail = seconds, self._detail
        recorder.current = self._parent


class Recorder:
    """Adds up the steps of the current frame, and logs it if it was slow."""

    def __init__(self, slow_ms: float, clock: Callable[[], float] = time.perf_counter):
        self.slow = slow_ms / 1000.0
        self.clock = clock
        self.thread = threading.get_ident()
        self._started: Optional[float] = None  # when the current frame did
        self._root = self.current = Step()
        self._logged: Deque[float] = deque(maxlen=BURST)  # when the last reports were
        self._skipped = 0  # slow frames not logged since then
        # Garbage collection in this frame: seconds, runs. It's inside whichever step it interrupted
        self._gc_seconds = 0.0
        self._gc_runs = 0
        self._gc_start: Optional[float] = None
        # Other threads: running work, by a unique key, and what finished lately, as (start, end, name, detail)
        self._lock = threading.Lock()
        self._running: Dict[object, Tuple[float, str, Detail]] = {}
        self._finished: Deque[Tuple[float, float, str, Detail]] = deque(maxlen=32)

    def next_frame(self, gpu: str, scene: Callable[[], str]) -> None:
        """The current frame is over: log it if it was slow (see begin_frame), and start the next."""
        if self.current is not self._root:
            return  # painting inside a timed step (e.g. QWidget.grab): not a frame of its own
        now = self.clock()
        if self._started is not None:
            seconds = now - self._started
            measured = sum(step.seconds for step in self._root.children.values())
            idle = seconds > IDLE_SECONDS and measured < seconds / 2
            if seconds > self.slow and not idle:
                self._report(now, self._started, gpu, scene)
        self._started = now
        self._root = self.current = Step()
        self._gc_seconds, self._gc_runs = 0.0, 0

    def _report(self, now: float, started: float, gpu: str, scene: Callable[[], str]) -> None:
        if len(self._logged) == BURST and now - self._logged[0] < BURST_SECONDS:
            self._skipped += 1
            return
        self._logged.append(now)
        seconds = now - started
        about = [text for text in (gpu, scene()) if text]
        if self._skipped:
            about.append(f"{self._skipped} more slow frames before it weren't logged")
            self._skipped = 0
        lines = [f"Slow frame: {1000 * seconds:.0f} ms" + (f" ({'; '.join(about)})" if about else "")]
        lines += _format_steps(self._root, "  ")
        rest = seconds - sum(step.seconds for step in self._root.children.values())
        lines.append(f"  not measured {1000 * rest:.1f} ms (Qt, the driver, or waiting for the display)")
        if 1000 * self._gc_seconds >= SHOWN_MS:
            lines.append(f"  garbage collection, within the above: {1000 * self._gc_seconds:.1f} ms"
                         f" in {self._gc_runs} run(s)")
        lines += self._format_background(started, now)
        logger.warning("%s", "\n".join(lines))

    def _format_background(self, started: float, now: float) -> List[str]:
        """What other threads did during the frame."""
        with self._lock:
            work = [(start, end, name, detail, "") for start, end, name, detail in self._finished if end >= started]
            work += [(start, now, name, detail, " so far") for start, name, detail in self._running.values()]
        lines = []
        for name in dict.fromkeys(name for _, _, name, _, _ in work):
            runs = [(end - start, detail, note) for start, end, n, detail, note in work if n == name]
            seconds, detail, note = max(runs, key=lambda run: run[0])
            if 1000 * seconds >= SHOWN_MS:
                count = f"{len(runs)} runs, the slowest " if len(runs) > 1 else ""
                lines.append(f"  meanwhile on other threads: {name} {count}{1000 * seconds:.0f} ms{note}"
                             f"{_describe(detail)}")
        return lines

    @contextlib.contextmanager
    def background(self, name: str, detail: Detail) -> Iterator[None]:
        key, start = object(), self.clock()
        with self._lock:
            self._running[key] = (start, name, detail)
        try:
            yield
        finally:
            with self._lock:
                del self._running[key]
                self._finished.append((start, self.clock(), name, detail))

    def on_gc(self, phase: str, info: dict) -> None:
        """Python's gc.callbacks hook. It stops every thread, so it counts whichever one it ran on."""
        if phase == "start":
            self._gc_start = self.clock()
        elif self._gc_start is not None:
            self._gc_seconds += self.clock() - self._gc_start
            self._gc_runs += 1
            self._gc_start = None


def _format_steps(step: Step, indent: str) -> List[str]:
    """A line per step inside `step`, slowest first, each followed by its own."""
    lines = []
    for name, child in sorted(step.children.items(), key=lambda item: -item[1].seconds):
        if 1000 * child.seconds < SHOWN_MS:
            break
        line = f"{indent}{name} {1000 * child.seconds:.1f} ms"
        if child.runs > 1:
            line += f" in {child.runs} runs, the slowest {1000 * child.slowest:.1f} ms"
        lines.append(line + _describe(child.slowest_detail))
        lines += _format_steps(child, indent + "  ")
    return lines


def _describe(detail: Detail) -> str:
    if detail is None:
        return ""
    try:
        return f": {detail() if callable(detail) else detail}"
    except Exception as exc:  # e.g. a tile that has been discarded since: never fail over a log line
        return f": (can't describe it: {exc})"


# ----------------------------------------------------------------------
# The process's recorder
# ----------------------------------------------------------------------
_recorder: Optional[Recorder] = None
_OFF: ContextManager[None] = contextlib.nullcontext()


def start(slow_ms: float) -> None:
    """Log frames longer than `slow_ms` from now on; 0 or less turns it off. Call on the GUI thread."""
    global _recorder
    stop()
    if slow_ms > 0:
        _recorder = Recorder(slow_ms)
        gc.callbacks.append(_recorder.on_gc)


def stop() -> None:
    global _recorder
    if _recorder is not None:
        gc.callbacks.remove(_recorder.on_gc)
        _recorder = None


def timed(name: str, detail: Detail = None) -> ContextManager[None]:
    """
    `with timed(name, detail):` times a step of the current frame. Steps with
    the same name and parent are added up, so put what varies (a file, a tile)
    in `detail`; the slowest run's is logged.
    """
    recorder = _recorder
    if recorder is None or threading.get_ident() != recorder.thread:
        return _OFF
    return _Timed(recorder, name, detail)


def background(name: str, detail: Detail = None) -> ContextManager[None]:
    """Like timed(), for work on another thread: it's listed with the slow frames it overlaps."""
    recorder = _recorder
    return _OFF if recorder is None else recorder.background(name, detail)


def begin_frame(gpu: str, scene: Callable[[], str]) -> None:
    """
    Call first thing in every paint. `gpu` says how long the GPU took to draw
    the frame that just ended, if known, and `scene()` says what was on screen.
    """
    if _recorder is not None:
        _recorder.next_frame(gpu, scene)
