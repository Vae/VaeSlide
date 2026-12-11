"""
The OpenGL context side of shader effects drawn in the middle of QPainter
painting: telling whether a painter draws through GL, stepping QPainter
aside for raw GL, per-context state, and deleting GL objects safely.

Everything GL works only while painting on the OpenGL renderer
(GLEndlessScrollWidget). Callers check is_gl_painter() first and fall back
to plain QPainter drawing otherwise (the raster renderer, the offscreen
test platform, a driver that fails to compile a shader).

GL objects must be deleted while their context is current, which isn't the
case when a transition ends or a tile is culled (that happens in the tick,
not while painting). So owners hand them to defer_delete(), and the widget
calls collect_garbage() at the start of every paintGL.

GLShaders builds the programs and GLDrawing draws with them.
"""

import contextlib
from typing import TYPE_CHECKING, Dict, Iterator, List, Optional, Set, Tuple, cast

import shiboken6
from PySide6.QtGui import QOffscreenSurface, QOpenGLContext, QOpenGLFunctions, QPaintEngine, QPainter
from PySide6.QtOpenGL import QOpenGLTexture, QOpenGLTimerQuery, QOpenGLVertexArrayObject

if TYPE_CHECKING:
    from src.GLDrawing import TileTarget
    from src.GLShaders import CachedProgram


def is_gl_painter(painter: QPainter) -> bool:
    """True when `painter` draws through Qt's OpenGL paint engine with a current context."""
    engine = painter.paintEngine()
    return (engine is not None and engine.type() == QPaintEngine.Type.OpenGL2
            and QOpenGLContext.currentContext() is not None)



# ----------------------------------------------------------------------
# Per-context state: compiled programs, the empty VAO, deferred deletes
# ----------------------------------------------------------------------
class ContextState:
    """What is cached per GL context. GLShaders and GLDrawing fill it in."""

    def __init__(self, context: QOpenGLContext):
        self.context = context  # keeps the Python wrapper alive while we cache things for it
        self.programs: Dict[str, "CachedProgram"] = {}  # by name; see GLShaders.shader_program
        self.uniforms: Dict[Tuple[int, str], int] = {}  # (id(program), name) -> location
        self.vao: Optional[QOpenGLVertexArrayObject] = None
        self.clip_target: Optional["TileTarget"] = None  # reused for every clipped quad
        # Every live QOpenGLTexture made in this context. One that outlived it would crash when it's
        # destroyed: Qt then looks at the context it came from
        self.textures: Set[QOpenGLTexture] = set()
        self.gpu_query: Optional[QOpenGLTimerQuery] = None  # GpuTimer's; None if not made or not supported
        self.gpu_query_made = False


# Keyed by the C++ context's address: PySide may hand out a new Python wrapper
# for the same context on each currentContext() call, so id() would not match.
_states: Dict[int, ContextState] = {}
_garbage: List[object] = []


def context_state() -> ContextState:
    """The state of the current context. Call with a context current."""
    context = QOpenGLContext.currentContext()
    key = shiboken6.getCppPointer(context)[0]
    state = _states.get(key)
    if state is None:
        state = _states[key] = ContextState(context)
        # Drop the programs (with the context current) before the context goes away
        context.aboutToBeDestroyed.connect(lambda: _forget_context(key))
    return state


def _forget_context(key: int) -> None:
    """The context is about to be destroyed: free everything made in it while it still exists."""
    state = _states.pop(key, None)
    if state is None:
        return
    # A new wrapper: when its widget is being destroyed, PySide has already given up on state.context,
    # though the C++ context is still there until this returns
    context = cast(QOpenGLContext, shiboken6.wrapInstance(key, QOpenGLContext))
    # Qt doesn't promise that it's current now, and deleting GL objects needs it to be
    previous = QOpenGLContext.currentContext()
    previous_surface = previous.surface() if previous is not None else None
    surface = QOffscreenSurface()
    surface.setFormat(context.format())
    surface.create()
    if context.makeCurrent(surface):
        for texture in state.textures:
            texture.destroy()  # its owner may still refer to it; destroying it again does nothing
        state.textures.clear()
        state.programs.clear()
        state.uniforms.clear()
        state.vao = None
        if state.gpu_query is not None:
            # Deleted here, not by Python later: its C++ destructor crashes unless its context is current
            # (even after destroy()). GpuTimer may still refer to it, but checks before using it
            shiboken6.delete(state.gpu_query)
            state.gpu_query = None
        if state.clip_target is not None:
            state.clip_target.release()
        collect_garbage()
        context.doneCurrent()
    if previous is not None and previous_surface is not None and shiboken6.getCppPointer(previous)[0] != key:
        previous.makeCurrent(previous_surface)


def defer_delete(*objects: object) -> None:
    """Keep GL objects alive until collect_garbage() runs with their context current."""
    _garbage.extend(o for o in objects if o is not None)


def collect_garbage() -> None:
    """Delete everything handed to defer_delete(). Call with the GL context current."""
    for obj in _garbage:
        if isinstance(obj, QOpenGLTexture):
            obj.destroy()
            for state in _states.values():
                state.textures.discard(obj)
    _garbage.clear()  # dropping the last Python reference runs the C++ destructors


def pending_garbage() -> int:
    """How many objects are waiting for collect_garbage() (for tests)."""
    return len(_garbage)


@contextlib.contextmanager
def native_painting(painter: QPainter) -> Iterator[QOpenGLFunctions]:
    """
    Suspend QPainter so raw GL can run; yields the context's GL functions.
    QPainter restores its own state afterwards, but the GL state it doesn't
    track (bound textures, VAO) is ours to reset, which the helpers here do.
    """
    painter.beginNativePainting()
    try:
        yield QOpenGLContext.currentContext().functions()
    finally:
        painter.endNativePainting()


# ----------------------------------------------------------------------
# How long the GPU takes
# ----------------------------------------------------------------------
class GpuTimer:
    """
    Times the GPU's work on what is drawn inside `with gpu_timer:`. The GPU
    runs behind the CPU, so the answer is only asked for a frame later, and
    never waited for. Does nothing where the driver has no timer queries.
    Use it with the context current. The query itself belongs to the context's
    state, which deletes it with the context (see _forget_context).
    """

    def __init__(self):
        self._asked: Optional[QOpenGLTimerQuery] = None  # a result is on its way from it
        self._timing: Optional[QOpenGLTimerQuery] = None  # between __enter__ and __exit__
        self._late = False  # the result wasn't there a frame later

    def result(self) -> str:
        """How long the GPU took for the last frame, for the slow frame log; "" if it can't tell."""
        query = self._asked
        if query is None or query is not context_state().gpu_query:  # or the context was replaced
            self._asked, self._late = None, False
            return ""
        if not query.isResultAvailable():
            self._late = True
            return "GPU not finished yet"
        earlier = " for an earlier frame" if self._late else ""
        self._asked, self._late = None, False
        return f"GPU {query.waitForResult() / 1e6:.1f} ms{earlier}"  # available, so this doesn't wait

    def __enter__(self) -> None:
        if self._asked is not None:
            return  # still waiting for an earlier frame's result
        state = context_state()
        if not state.gpu_query_made:
            state.gpu_query_made = True
            query = QOpenGLTimerQuery()
            state.gpu_query = query if query.create() else None
        if state.gpu_query is not None:
            state.gpu_query.begin()
            self._timing = state.gpu_query

    def __exit__(self, *exc) -> None:
        if self._timing is not None:
            self._timing.end()
            self._asked, self._timing = self._timing, None
