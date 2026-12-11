"""
The OpenGL renderer (GLEndlessScrollWidget), and opengl_available() to
check whether it can run here. Everything that needs a GL context at the
widget level is in this file.
"""

import logging
import time

from PySide6.QtCore import QTimer
from PySide6.QtGui import QOffscreenSurface, QOpenGLContext, QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from src import GLContext, GLShaders, GlobalEffects, TileFocus, TileShaders, Transitions
from src.ScrollWidget import ScrollWidgetMixin
from src.Settings import get_settings
from src.Stopwatch import timed

logger = logging.getLogger(__name__)

# glGetString names (PySide6 has no GL enum constants without PyOpenGL)
GL_VENDOR, GL_RENDERER, GL_VERSION = 0x1F00, 0x1F01, 0x1F02


class GLEndlessScrollWidget(ScrollWidgetMixin, QOpenGLWidget):
    """
    OpenGL renderer: the same QPainter drawing, but through Qt's OpenGL paint
    engine on a QOpenGLWidget. Raw GL (shaders) can be mixed in between
    painter.beginNativePainting() and endNativePainting().
    """

    RENDERER = "opengl"
    VSYNCED = True

    # The frame loop runs off frameSwapped; this timer only restarts it if frames stop
    # being presented (e.g. the window is hidden, so update() never paints)
    WATCHDOG_MS = 100
    # Frames not presented for this long are logged as a stall (and again when they come back)
    STALL_SECONDS = 2.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        surface_format = QSurfaceFormat.defaultFormat()
        surface_format.setSamples(max(0, get_settings().get_number("opengl samples", int)))
        surface_format.setSwapInterval(1)  # vsync: the swap waits for the display, which paces the loop
        self.setFormat(surface_format)
        # paintGL draws the whole frame, so Qt needn't clear or keep the old one
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.NoPartialUpdate)
        self._last_swap = time.perf_counter()
        self._stalled = False
        self._gpu_timer = GLContext.GpuTimer()

    def _start_animation(self) -> None:
        """
        One frame per display refresh: each presented frame (frameSwapped) steps the
        animation and asks for the next paint. A fixed timer can't do this: a 16 ms
        timer against a 16.7 ms refresh puts two steps into one refresh about once a
        second, which shows as a hitch.
        """
        self.frameSwapped.connect(self._on_frame_swapped)
        self._timer.start(self.WATCHDOG_MS)
        self.update()

    def _resume_animation(self) -> None:
        self._last_swap = time.perf_counter()  # no frames while minimised isn't a stall
        self._stalled = False
        super()._resume_animation()

    def _on_frame_swapped(self) -> None:
        now = time.perf_counter()
        if self._stalled:
            logger.info("Frames are presented again after %.1f s.", now - self._last_swap)
            self._stalled = False
        self._last_swap = now
        # If the driver ignores vsync, swaps return immediately; hold the loop back
        # instead of spinning. Short enough not to matter when vsync works: the
        # compositor can return a swap a few ms after the one before it.
        period = self._refresh_period()
        wait = 0.25 * period - self._clock.since_last(time.perf_counter())
        if wait > 0:
            QTimer.singleShot(max(1, round(1000 * wait)), self._advance)
        else:
            self._advance()

    def _on_timer(self) -> None:
        now = time.perf_counter()
        if not self._stalled and self.isVisible() and now - self._last_swap >= self.STALL_SECONDS:
            # The animation goes on, but nothing reaches the screen (e.g. a lost GL context)
            logger.warning("No frame presented for %.1f s; the watchdog keeps the animation going.",
                           now - self._last_swap)
            self._stalled = True
        if self._clock.since_last(now) * 1000 >= self.WATCHDOG_MS:
            self._advance()

    def initializeGL(self) -> None:  # noqa: N802
        functions = self.context().functions()
        logger.info("OpenGL renderer: %s | %s | %s",
                    functions.glGetString(GL_VENDOR), functions.glGetString(GL_RENDERER),
                    functions.glGetString(GL_VERSION))
        # Compile now rather than on first use: no hitch the first time an effect
        # shows, and a broken shader is reported at launch
        GLShaders.precompile(Transitions.shader_programs() + TileShaders.shader_programs()
                             + GlobalEffects.shader_programs() + TileFocus.shader_programs())

    def paintGL(self) -> None:  # noqa: N802
        self._begin_frame(self._gpu_timer.result())
        with timed("free GL objects"):
            GLContext.collect_garbage()  # released since the last frame (context is current now)
        with self._gpu_timer:
            self._paint_scene()


def opengl_available() -> bool:
    """True when this platform can create an OpenGL context (False e.g. under QT_QPA_PLATFORM=offscreen)."""
    surface = QOffscreenSurface()
    surface.create()
    context = QOpenGLContext()
    ok = context.create() and context.makeCurrent(surface)
    if ok:
        context.doneCurrent()
    return ok
