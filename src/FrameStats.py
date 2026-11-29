import logging
from typing import Optional

logger = logging.getLogger(__name__)


class FrameStats:
    """Logs the average frame interval and paint time every few seconds (--frame-stats)."""

    def __init__(self, label: str, every_seconds: float = 5.0):
        self._label = label
        self._every = every_seconds
        self._window_start: Optional[float] = None  # set by the first frame

    def record(self, paint_start: float, paint_end: float, late_frames: int = 0) -> None:
        """late_frames: the FrameClock's running count of missed vsyncs."""
        if self._window_start is None:
            self._start_window(paint_start, late_frames)
            return
        self._frames += 1
        paint = paint_end - paint_start
        self._paint_total += paint
        self._paint_max = max(self._paint_max, paint)
        self._interval_max = max(self._interval_max, paint_start - self._last_start)
        self._last_start = paint_start
        elapsed = paint_start - self._window_start
        if elapsed >= self._every:
            # Paint time is CPU time only; with OpenGL the GPU work finishes later, so fps matters more
            logger.info("[%s] %.1f fps, paint avg %.2f ms, max %.2f ms, frame interval max %.1f ms, "
                        "late frames %d",
                        self._label, self._frames / elapsed,
                        1000 * self._paint_total / self._frames, 1000 * self._paint_max,
                        1000 * self._interval_max, late_frames - self._late_at_start)
            self._start_window(paint_start, late_frames)

    def _start_window(self, now: float, late_frames: int) -> None:
        self._window_start = now
        self._last_start = now
        self._late_at_start = late_frames
        self._frames = 0
        self._paint_total = 0.0
        self._paint_max = 0.0
        self._interval_max = 0.0
