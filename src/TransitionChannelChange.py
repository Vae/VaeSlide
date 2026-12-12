"""
The channel change transition, after an old CRT television switching
channels: the old picture loses its sync (lines tear sideways, the colours
split, the frame starts rolling down through a black blanking bar, and
scanlines show), dissolves into snow with a hum bar drifting through it,
then the new picture catches, flashes, rolls in from above and settles.

Per swap, one texture of random numbers is made with numpy. The shader
(transition/channel_change.glsl) reads it with texelFetch, so it sees
exactly the numbers draw_fallback() does: the snow and the torn lines are
the same on both paths. The fallback computes the same formula with numpy
(crt_frame()) at up to MAX_FIELD_SIZE px.
"""

import math
import random
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
from PySide6.QtGui import QPainter
from PySide6.QtOpenGL import QOpenGLTexture

from src import GLContext, GLDrawing, GLShaders
from src.Settings import get_settings, section_config
from src.Tile import Tile
from src.TransitionWetPlate import render_small, smoothstep, to_image
from src.Transitions import SETTINGS_SECTION, ShaderTransition, tile_rect

# The phases, as fractions of the progress. channel_change.glsl has the same constants.
LOSE_END = 0.35    # the old picture has dissolved into snow by here...
LOCK_START = 0.6   # ...and the new one starts to catch here
FRAMES = 48        # snow and tears change this many times over the transition
ROLL_OUT = 0.6     # tile heights the old picture rolls down as it loses sync
ROLL_IN = 1.3      # tile heights the new picture rolls in from before it settles
TEAR = 0.08        # how far lines shift sideways, fraction of the tile width
TEAR_BIG = 0.25    # ...and the few badly torn ones
WOBBLE = 0.015     # the sideways hum wave, fraction of the tile width
SPLIT = 0.01       # red and blue drift apart by this, fraction of the tile width
BLANK = 0.1        # height of the blanking bar at full disturbance, fraction of the tile height
SCAN = 0.5         # how dark the gaps between scanlines get
FLASH = 0.5        # brightening as the new picture catches
NOISE_SIZE = 256   # the random texture is NOISE_SIZE x NOISE_SIZE


@dataclass(frozen=True)
class ChannelChangeConfig:
    seconds: float  # > 0 overrides "seconds" for this transition; 0 = use "seconds"


@section_config
def channel_change_config() -> ChannelChangeConfig:
    """Validated "tile transition" -> "channel change seconds", read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return ChannelChangeConfig(seconds=max(0.0, section.get_number("channel change seconds")))


def scanlines(tile_height: float) -> int:
    """How many TV lines the tile has: about one per 2 px, at most 240, like a real set."""
    return max(8, min(240, round(tile_height / 2)))


# ----------------------------------------------------------------------
# The formula
# ----------------------------------------------------------------------
def disturbance(progress: float) -> float:
    """0 with a clean picture (the start and the end) .. 1 with no picture at all (the middle)."""
    if progress < 0.5:
        return float(smoothstep(0.0, LOSE_END, progress))
    return 1.0 - float(smoothstep(LOCK_START, 1.0, progress))


def roll(progress: float) -> float:
    """How far down the picture has rolled, in tile heights."""
    if progress < 0.5:
        return float(smoothstep(0.0, LOSE_END, progress)) ** 2 * ROLL_OUT
    return (1.0 - float(smoothstep(LOCK_START, 1.0, progress))) ** 2 * ROLL_IN


def _bilinear(image: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Sample `image` (h, w, c) at uv (x, y) like GL_LINEAR with clamp to edge."""
    h, w = image.shape[:2]
    fx = np.clip(x * w - 0.5, 0.0, w - 1.0)
    fy = np.clip(y * h - 0.5, 0.0, h - 1.0)
    x0, y0 = np.floor(fx).astype(np.int64), np.floor(fy).astype(np.int64)
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    tx, ty = (fx - x0)[..., None], (fy - y0)[..., None]
    top = image[y0, x0] * (1 - tx) + image[y0, x1] * tx
    bottom = image[y1, x0] * (1 - tx) + image[y1, x1] * tx
    return top * (1 - ty) + bottom * ty


def crt_frame(picture: np.ndarray, noise: np.ndarray, progress: float, lines: int) -> np.ndarray:
    """
    The frame at `progress`: premultiplied RGBA floats (h, w, 4), from the
    picture on screen (the old tile before the middle, the new one after),
    rendered at the frame's size, and the per-swap `noise`.
    """
    h, w = picture.shape[:2]
    p = progress
    d = disturbance(p)
    frame = math.floor(p * FRAMES)
    u = ((np.arange(w, dtype=np.float32) + 0.5) / w)[None, :]
    v = ((np.arange(h, dtype=np.float32) + 0.5) / h)[:, None]
    n = NOISE_SIZE

    # The picture, torn, rolled and split
    line = np.floor(v * lines).astype(np.int64)
    torn = noise[line % n, (frame * 7 + 128) % n]
    tear = d * d * (TEAR * (torn - 0.5) + np.where(torn > 0.92, TEAR_BIG * (torn - 0.92) / 0.08, 0.0))
    x = u + tear + WOBBLE * d * np.sin(v * 25.0 + p * 70.0)
    rolled = v - roll(p)
    y = rolled - np.floor(rolled)
    x, y = np.broadcast_arrays(x, y)
    split = SPLIT * d
    pic = _bilinear(picture, x, y)
    pic[..., 0] = _bilinear(picture, x + split, y)[..., 0]
    pic[..., 2] = _bilinear(picture, x - split, y)[..., 2]
    shown = (x >= 0.0) & (x <= 1.0) & (y <= 1.0 - BLANK * d)
    pic = np.where(shown[..., None], pic, np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32))
    scan = 1.0 - SCAN * d * (0.5 - 0.5 * np.cos(2.0 * math.pi * v * lines))
    flash = FLASH * math.exp(-((p - LOCK_START) / 0.05) ** 2)
    alpha = pic[..., 3:4]
    pic[..., :3] = np.minimum(pic[..., :3] * scan[..., None] + flash * alpha, alpha)

    # Snow, in cells one line high and about as wide, with a hum bar drifting down
    cols = max(1, math.floor(lines * w / h + 0.5))
    row = line
    col = np.floor(u * cols).astype(np.int64)
    grain = noise[(row + frame * 61) % n, (col + frame * 37) % n] ** 1.5
    band = v - p * 2.5
    hum = 1.0 - 0.35 * np.exp(-(((band - np.floor(band)) - 0.5) / 0.12) ** 2)
    level = (0.9 * grain * hum).astype(np.float32)
    snow = np.stack([level, level, level, np.ones_like(level)], axis=2)

    s = float(smoothstep(0.5, 1.0, d))
    return (pic * (1.0 - s) + snow * s).astype(np.float32)


# ----------------------------------------------------------------------
# The transition
# ----------------------------------------------------------------------
class ChannelChangeTransition(ShaderTransition):
    """See the module docstring."""
    NAME = "channel change"
    FULLSCREEN_IN_SINGLE = True
    SHADER = "transition/channel_change.glsl"
    MAX_FIELD_SIZE = 640  # the fallback's resolution limit

    def __init__(self, rng: Optional[random.Random] = None):
        super().__init__()
        seed = (rng or random.Random()).getrandbits(32)
        self.noise = np.random.default_rng(seed).random((NOISE_SIZE, NOISE_SIZE), dtype=np.float32)
        self._texture: Optional[QOpenGLTexture] = None  # the noise as a GL texture, made on the first GL draw

    def duration(self, seconds: float) -> float:
        return channel_change_config().seconds or seconds

    # --- OpenGL ---
    def extra_textures(self, new: Tile) -> Tuple[int, ...]:
        texture = self._texture
        if texture is None:
            texture = self._texture = GLDrawing.float_texture(self.noise)
        return (texture.textureId(),)

    def set_uniforms(self, program, new: Tile, progress: float) -> None:
        GLShaders.set_sampler(program, "noise", 2)
        GLShaders.set_uniform(program, "lines", float(scanlines(new.height)))

    def release(self) -> None:
        super().release()
        GLContext.defer_delete(self._texture)
        self._texture = None

    # --- QPainter ---
    def draw_fallback(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        w, h = int(new.width), int(new.height)
        if progress <= 0.0:
            old.paint(painter)
            return
        if progress >= 1.0 or w <= 0 or h <= 0:
            new.paint(painter)
            return
        scale = min(1.0, self.MAX_FIELD_SIZE / max(w, h))
        fw, fh = max(1, round(w * scale)), max(1, round(h * scale))
        picture = render_small(old if progress < 0.5 else new, fw, fh)
        frame = crt_frame(picture, self.noise, progress, scanlines(new.height))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(tile_rect(new), to_image(frame))
        painter.restore()
