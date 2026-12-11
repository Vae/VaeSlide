"""
Drawing shader effects in the middle of QPainter painting on the OpenGL
renderer: the painter's state, offscreen targets, float textures, and the
shader quad itself.

A shader draw goes:

    state = PaintState.of(painter, rect)      # transform, opacity, clip: before QPainter steps aside
    program = shader_program(name, files)     # GLShaders: built once per context, rebuilt when edited
    with native_painting(painter) as gl:      # GLContext: QPainter hands GL over to us
        target.render(gl, tile.draw, rect, state.scale)  # draw a tile into a texture (FBO)
        draw_quad(gl, program, state, (target.texture_id,), set_uniforms)  # run the shader over the rect

The quad follows the painter's transform (even a perspective one), fades
with its opacity and respects its clip.

Offscreen targets nest (a shaded tile inside a shader transition): each
TileTarget binds itself on a stack and rebinds whatever was bound before.
"""

import contextlib
import math
from dataclasses import dataclass, replace
from typing import Callable, Iterator, List, Optional, Tuple

import numpy as np
from PySide6.QtCore import QPoint, QRect, QRectF, QSize
from PySide6.QtGui import QColor, QOpenGLFunctions, QPainter, QPainterPath, QTransform
from PySide6.QtOpenGL import (QOpenGLFramebufferObject, QOpenGLPaintDevice, QOpenGLShaderProgram, QOpenGLTexture,
                              QOpenGLVertexArrayObject)

from src.GLContext import context_state, defer_delete
from src.GLShaders import set_sampler, set_uniform, uniform_location
from src.Stopwatch import timed

# GL enums (PySide6 has no GL constants without PyOpenGL)
GL_TRIANGLE_STRIP = 0x0005
GL_BLEND = 0x0BE2
GL_SCISSOR_TEST = 0x0C11
GL_STENCIL_TEST = 0x0B90
GL_DEPTH_TEST = 0x0B71
GL_ONE = 1
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_COLOR_BUFFER_BIT = 0x4000
GL_NEAREST = 0x2600
GL_LINEAR = 0x2601
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_MIN_FILTER = 0x2801

MAX_TARGET_SIZE = 4096  # px; offscreen targets are capped to this on each side
SCALE_STEPS = 8         # tile textures are rendered at scales rounded up to 1/SCALE_STEPS
CLIP_GRANULARITY = 128  # px; clip masks are rounded up to multiples of this (a growing clip reuses its buffer)
CLIP_UNIT = 7           # texture unit of the clip coverage mask; shaders use units below it

_bound: List[QOpenGLFramebufferObject] = []  # offscreen targets currently bound, innermost last


# ----------------------------------------------------------------------
# Where a quad goes: the painter's state, captured before native painting
# ----------------------------------------------------------------------
def _device_clip(painter: QPainter) -> QPainterPath:
    """
    The painter's clip in device pixels. Read with the world transform set
    aside: clipPath() maps the clip back through it, and through a perspective
    transform (the spin transition) Qt can take seconds near some angles, then
    return an empty path. With no world transform, there is nothing to map.
    """
    painter.save()
    try:
        painter.setWorldTransform(QTransform())
        return painter.deviceTransform().map(painter.clipPath())
    finally:
        painter.restore()


@dataclass(frozen=True)
class PaintState:
    """
    How a quad over `rect` is put on the current target: the painter's
    device transform, opacity and clip (in device pixels), plus the target's
    size in device pixels.
    """
    rect: QRectF               # painter coordinates
    transform: QTransform      # painter coordinates -> device pixels
    opacity: float
    clip: Optional[QPainterPath]  # device pixels; None = unclipped
    target: QSize

    @classmethod
    def of(cls, painter: QPainter, rect: QRectF) -> "PaintState":
        transform = painter.deviceTransform()
        device = painter.device()
        ratio = device.devicePixelRatio()
        clip = _device_clip(painter) if painter.hasClipping() else None
        return cls(rect, transform, painter.opacity(), clip,
                   QSize(round(device.width() * ratio), round(device.height() * ratio)))

    @property
    def device_rect(self) -> QRectF:
        """Bounding box of the quad in device pixels."""
        return self.transform.mapRect(self.rect)

    @property
    def scale(self) -> float:
        """Device pixels per painter unit, to render textures at on-screen resolution."""
        mapped = self.device_rect
        w, h = max(1e-6, self.rect.width()), max(1e-6, self.rect.height())
        return max(0.01, mapped.width() / w, mapped.height() / h)

    def snapped(self) -> "PaintState":
        """
        This state moved to the nearest whole device pixel, if it isn't scaled
        or turned. Tiles scroll at fractional positions, where a tile's texture
        would be blurred by a different part of a pixel every frame.
        """
        kinds = QTransform.TransformationType
        if self.transform.type() not in (kinds.TxNone, kinds.TxTranslate):
            return self
        corner = self.device_rect.topLeft()
        move = QTransform.fromTranslate(round(corner.x()) - corner.x(), round(corner.y()) - corner.y())
        return replace(self, transform=self.transform * move)

    def visible(self) -> bool:
        """False when the quad is empty, fully transparent, outside the target or clipped away."""
        box = self.device_rect.intersected(QRectF(0, 0, self.target.width(), self.target.height()))
        if self.clip is not None:
            box = box.intersected(self.clip.boundingRect())
        return self.opacity > 0.0 and box.width() >= 0.5 and box.height() >= 0.5


# ----------------------------------------------------------------------
# Offscreen targets
# ----------------------------------------------------------------------
def _bind_previous() -> None:
    if _bound:
        _bound[-1].bind()
    else:
        QOpenGLFramebufferObject.bindDefault()


def texture_size(rect: QRectF, scale: float) -> QSize:
    """
    The size of a texture holding `rect` at `scale` device pixels per unit. The
    scale is rounded up to steps of 1/SCALE_STEPS, so a zoom or spin (a new
    scale every frame) doesn't reallocate every frame.
    """
    scale = math.ceil(scale * SCALE_STEPS - 1e-3) / SCALE_STEPS
    return QSize(round(rect.width() * scale), round(rect.height() * scale))


class TileTarget:
    """
    An offscreen framebuffer to draw into, so a shader can sample the result
    as a texture. Reallocated when the needed size changes. Release with
    release() (deferred delete).
    """

    def __init__(self):
        self._fbo: Optional[QOpenGLFramebufferObject] = None
        self._content: Optional[tuple] = None  # (key, rect size) of what render() last drew, if keyed

    @property
    def texture_id(self) -> int:
        return self._fbo.texture() if self._fbo is not None else 0

    @property
    def size(self) -> QSize:
        return self._fbo.size() if self._fbo is not None else QSize()

    @contextlib.contextmanager
    def bound(self, gl: QOpenGLFunctions, size: QSize) -> Iterator[None]:
        """Bind (and clear) this target at `size` for drawing; rebinds the previous target afterwards."""
        size = QSize(min(MAX_TARGET_SIZE, max(1, size.width())), min(MAX_TARGET_SIZE, max(1, size.height())))
        if self._fbo is None or self._fbo.size() != size:
            self._content = None
            defer_delete(self._fbo)
            # RGBA8 colour texture. QPainter's GL engine needs a stencil buffer to fill
            # anything but rectangles (paths, polygons, ellipses); without one it fills bounding boxes.
            with timed("allocate texture", f"{size.width()}x{size.height()}"):
                self._fbo = QOpenGLFramebufferObject(size, QOpenGLFramebufferObject.Attachment.CombinedDepthStencil)
            # Qt makes it nearest-neighbour. A shader that moves or scales the picture would then drop and
            # repeat whole rows and columns of pixels, which show as wrinkles drifting over it
            gl.glBindTexture(GL_TEXTURE_2D, self._fbo.texture())
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            gl.glBindTexture(GL_TEXTURE_2D, 0)
        self._fbo.bind()
        _bound.append(self._fbo)
        try:
            gl.glViewport(0, 0, size.width(), size.height())
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glClear(GL_COLOR_BUFFER_BIT)
            yield
        finally:
            _bound.pop()
            _bind_previous()

    def render(self, gl: QOpenGLFunctions, draw: Callable[[QPainter], None], rect: QRectF, scale: float,
               key: object = None) -> None:
        """
        Run `draw(painter)` into this target. `rect` is the area to capture,
        in the coordinates `draw` paints in, and `scale` the device pixels per
        unit, so the texture has the on-screen resolution. Call inside
        native_painting(). `draw` may itself use shaders (targets nest).

        `key` identifies what `draw` paints (see Tile.content_key): when it
        and the size match the last render, the texture is kept as it is.
        None always redraws.
        """
        size = texture_size(rect, scale)
        content = None if key is None else (key, size.width(), size.height(), rect.width(), rect.height())
        if content is not None and content == self._content and self._fbo is not None:
            return
        self._content = None
        with self.bound(gl, size):
            assert self._fbo is not None  # bound() created it
            size = self._fbo.size()  # after capping
            with timed("render into texture", f"{size.width()}x{size.height()}"):
                device = QOpenGLPaintDevice(size)
                painter = QPainter(device)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.scale(size.width() / rect.width(), size.height() / rect.height())
                painter.translate(-rect.x(), -rect.y())
                draw(painter)
                painter.end()
        self._content = content

    def capture(self, gl: QOpenGLFunctions, device: QRect, state: PaintState) -> None:
        """
        Copy `device` (device pixels, (0, 0) at the top left) of the target
        being drawn to, whose painter's state is `state`, into this one. The
        source is the innermost bound TileTarget, or else the widget's own
        framebuffer. The texture ends up the same way up as one made by
        render(). Call inside native_painting().
        """
        source = _bound[-1] if _bound else None  # None: the context's default, the widget's framebuffer
        source_height = state.target.height()
        with self.bound(gl, device.size()):
            assert self._fbo is not None  # bound() created it
            size = self._fbo.size()
            # GL rects start at the bottom left. Same size: a multisampled source resolves as it copies.
            flipped = QRect(device.x(), source_height - device.y() - device.height(), device.width(), device.height())
            # The stubs don't allow None for `source`, but Qt takes it as the default framebuffer
            QOpenGLFramebufferObject.blitFramebuffer(self._fbo, QRect(QPoint(0, 0), size),
                                                     source,  # pyright: ignore[reportArgumentType]
                                                     flipped, GL_COLOR_BUFFER_BIT, GL_NEAREST)
        self._content = None

    def offscreen_state(self, rect: QRectF) -> PaintState:
        """A PaintState that fills this whole target with `rect` (after render(..., rect, ...))."""
        size = self.size
        transform = QTransform().scale(size.width() / rect.width(), size.height() / rect.height()) \
            .translate(-rect.x(), -rect.y())
        return PaintState(rect, transform, 1.0, None, size)

    def release(self) -> None:
        defer_delete(self._fbo)
        self._fbo = None
        self._content = None


def float_texture(values: np.ndarray) -> QOpenGLTexture:
    """A single-channel 32-bit float texture of a (h, w) array, row 0 at the top, linearly filtered."""
    values = np.ascontiguousarray(values, dtype=np.float32)
    h, w = values.shape
    texture = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
    texture.setFormat(QOpenGLTexture.TextureFormat.R32F)
    texture.setSize(w, h)
    texture.setMipLevels(1)
    texture.allocateStorage(QOpenGLTexture.PixelFormat.Red, QOpenGLTexture.PixelType.Float32)
    # The stubs only list the overload taking a mip level first; bytes work at runtime
    with timed("upload texture", f"{w}x{h} floats"):
        texture.setData(QOpenGLTexture.PixelFormat.Red, QOpenGLTexture.PixelType.Float32,
                        values.tobytes())  # pyright: ignore[reportArgumentType]
    texture.setMinMagFilters(QOpenGLTexture.Filter.Linear, QOpenGLTexture.Filter.Linear)
    texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
    context_state().textures.add(texture)  # so it can't outlive the context
    return texture


# ----------------------------------------------------------------------
# Drawing a shader quad
# ----------------------------------------------------------------------
def _clip_coverage(gl: QOpenGLFunctions, state: PaintState) -> Tuple[int, QRectF]:
    """Render the clip path into the shared clip target; returns (texture id, its box in device px)."""
    clip = state.clip
    assert clip is not None  # only called for clipped draws
    box = state.device_rect.intersected(clip.boundingRect()) \
        .intersected(QRectF(0, 0, state.target.width(), state.target.height()))
    box = box.toAlignedRect()
    # Same origin, size rounded up: the extra area is simply outside the clip (coverage 0)
    step = CLIP_GRANULARITY
    box = QRectF(box.x(), box.y(), max(1, -(-box.width() // step)) * step, max(1, -(-box.height() // step)) * step)
    shared = context_state()
    if shared.clip_target is None:
        shared.clip_target = TileTarget()

    def fill(painter: QPainter) -> None:
        painter.fillPath(clip, QColor("white"))

    with timed("clip mask", f"{box.width():.0f}x{box.height():.0f}, {clip.elementCount()} points"):
        shared.clip_target.render(gl, fill, box, 1.0)
    return shared.clip_target.texture_id, box


def draw_quad(gl: QOpenGLFunctions, program: QOpenGLShaderProgram, state: PaintState,
              textures: Tuple[int, ...] = (),
              set_uniforms: Optional[Callable[[QOpenGLShaderProgram], None]] = None) -> None:
    """
    Run `program` over `state.rect` on the currently bound target, blending
    its premultiplied output over what's there, with the painter's
    transform, opacity and clip from `state`. `textures` are bound to units
    0, 1, ... in order, and `set_uniforms(program)` sets the shader's own
    uniforms once it is bound. Call inside native_painting().
    """
    # Before binding the program: rendering the clip runs a QPainter, which binds its own
    clip_texture, clip_box = (0, QRectF()) if state.clip is None else _clip_coverage(gl, state)

    program.bind()
    if set_uniforms is not None:
        set_uniforms(program)
    rect, target = state.rect, state.target
    set_uniform(program, "rect", rect.x(), rect.y(), rect.width(), rect.height())
    location = uniform_location(program, "transform")
    if location >= 0:
        program.setUniformValue(location, state.transform)  # QTransform -> mat3, column-major like GLSL
    set_uniform(program, "target", target.width(), target.height())
    set_uniform(program, "opacity", state.opacity)
    set_sampler(program, "clipped", 1 if state.clip is not None else 0)
    set_sampler(program, "clip_mask", CLIP_UNIT)
    set_uniform(program, "clip_box", clip_box.x(), clip_box.y(), max(1.0, clip_box.width()),
                max(1.0, clip_box.height()))

    shared = context_state()
    if shared.vao is None:
        shared.vao = QOpenGLVertexArrayObject()
        shared.vao.create()  # core profiles need a VAO bound to draw, even with no attributes

    gl.glViewport(0, 0, target.width(), target.height())
    for flag in (GL_SCISSOR_TEST, GL_STENCIL_TEST, GL_DEPTH_TEST):
        gl.glDisable(flag)
    gl.glEnable(GL_BLEND)
    gl.glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
    units = list(enumerate(textures)) + ([(CLIP_UNIT, clip_texture)] if clip_texture else [])
    for unit, texture_id in units:
        gl.glActiveTexture(GL_TEXTURE0 + unit)
        gl.glBindTexture(GL_TEXTURE_2D, texture_id)

    shared.vao.bind()
    gl.glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
    shared.vao.release()

    for unit, _ in reversed(units):
        gl.glActiveTexture(GL_TEXTURE0 + unit)
        gl.glBindTexture(GL_TEXTURE_2D, 0)
    program.release()
