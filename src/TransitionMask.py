"""
The mask transition: a luma wipe that reveals the new tile through a
grayscale mask, with a soft edge. A shader on OpenGL, numpy and QImage
composition elsewhere.

Mask shapes are pluggable in MASKS.
"""

import logging
import math
import random
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter

from src import GLContext, GLDrawing, GLShaders
from src.Settings import get_settings, section_config
from src.Stopwatch import timed
from src.Tile import Tile
from src.Transitions import SETTINGS_SECTION, ShaderTransition

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Masks: (width, height, rng) -> float32 array (h, w) where low values are
# revealed first. Values needn't be spread evenly: MaskTransition equalizes
# them so the revealed area grows steadily.
# ----------------------------------------------------------------------
MaskFn = Callable[[int, int, random.Random], np.ndarray]


def grid(w: int, h: int) -> Tuple[np.ndarray, np.ndarray]:
    """Pixel-centre coordinates scaled to 0..1 on the longer side (so shapes aren't stretched)."""
    size = max(w, h)
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    return (xs + 0.5) / size, (ys + 0.5) / size


def value_noise(w: int, h: int, cells: int, rng: random.Random) -> np.ndarray:
    """
    Smooth random values: random numbers on a coarse grid (`cells` across the
    longer side), blended between grid points with smoothstep. Kept in
    float32 so neighbouring pixels practically never tie (ties would be
    revealed in raster order, as hard lines).
    """
    cells_x = max(1, round(cells * w / max(w, h)))
    cells_y = max(1, round(cells * h / max(w, h)))
    grid = np.array([[rng.random() for _ in range(cells_x + 1)] for _ in range(cells_y + 1)], dtype=np.float32)

    def axis(n_pixels: int, n_cells: int):
        pos = (np.arange(n_pixels, dtype=np.float32) + 0.5) * n_cells / n_pixels
        i = np.minimum(pos.astype(np.int32), n_cells - 1)
        t = pos - i
        return i, t * t * (3.0 - 2.0 * t)

    ix, tx = axis(w, cells_x)
    iy, ty = axis(h, cells_y)
    tx, ty = tx[None, :], ty[:, None]
    top = grid[iy][:, ix] * (1 - tx) + grid[iy][:, ix + 1] * tx
    bottom = grid[iy + 1][:, ix] * (1 - tx) + grid[iy + 1][:, ix + 1] * tx
    return top * (1 - ty) + bottom * ty


def mask_noise(w: int, h: int, rng: random.Random) -> np.ndarray:
    """Soft random blobs: a dissolve that blooms in patches."""
    return value_noise(w, h, 6, rng) + 0.35 * value_noise(w, h, 17, rng)


def mask_linear(w: int, h: int, rng: random.Random) -> np.ndarray:
    """A straight wipe at a random angle."""
    xs, ys = grid(w, h)
    angle = rng.uniform(0.0, 2.0 * math.pi)
    return xs * math.cos(angle) + ys * math.sin(angle)


def mask_radial(w: int, h: int, rng: random.Random) -> np.ndarray:
    """A circle opening from a random point (or closing in on it)."""
    xs, ys = grid(w, h)
    cx, cy = rng.uniform(0.2, 0.8) * w / max(w, h), rng.uniform(0.2, 0.8) * h / max(w, h)
    distance = np.hypot(xs - cx, ys - cy)
    return distance if rng.random() < 0.5 else -distance


def mask_clock(w: int, h: int, rng: random.Random) -> np.ndarray:
    """A clock-hand sweep around the centre, from a random start, either way round."""
    xs, ys = grid(w, h)
    cx, cy = 0.5 * w / max(w, h), 0.5 * h / max(w, h)
    angle = np.arctan2(ys - cy, xs - cx) - rng.uniform(0.0, 2.0 * math.pi)
    angle = np.mod(angle, 2.0 * math.pi)
    return angle if rng.random() < 0.5 else -angle


def mask_blinds(w: int, h: int, rng: random.Random) -> np.ndarray:
    """Venetian blinds: stripes that all open at once, vertical or horizontal."""
    xs, ys = grid(w, h)
    bands = rng.randint(5, 10)
    coord = xs * max(w, h) / w if rng.random() < 0.5 else ys * max(w, h) / h  # 0..1 across the tile
    # Small tie-breaker so each stripe opens from one side, not all pixels at once
    return np.mod(coord * bands, 1.0) + coord * 1e-3


MASKS: Dict[str, MaskFn] = {
    "noise": mask_noise,
    "linear": mask_linear,
    "radial": mask_radial,
    "clock": mask_clock,
    "blinds": mask_blinds,
}


def equalize(values: np.ndarray) -> np.ndarray:
    """Replace values by their rank, scaled to 0..1, so any mask reveals area at a steady rate."""
    flat = values.ravel()
    ranks = np.empty(flat.size, dtype=np.float32)
    ranks[np.argsort(flat, kind="stable")] = np.arange(flat.size, dtype=np.float32)
    return (ranks / max(1, flat.size - 1)).reshape(values.shape)


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class MaskConfig:
    shape: str       # "random" or a key of MASKS
    softness: float  # 0..1; width of the soft edge


@section_config
def mask_config() -> MaskConfig:
    """Validated "tile transition" -> "mask shape" and "mask softness", read once."""
    section = get_settings().section(SETTINGS_SECTION)
    shape = section.get("mask shape")
    if shape != "random" and shape not in MASKS:
        logger.error("Setting \"%s.mask shape\" must be \"random\" or one of %s, got %r. Using \"random\".",
                     SETTINGS_SECTION, list(MASKS), shape)
        shape = "random"
    return MaskConfig(shape=shape, softness=min(1.0, max(0.0, section.get_number("mask softness"))))


# ----------------------------------------------------------------------
# The transition
# ----------------------------------------------------------------------
class MaskTransition(ShaderTransition):
    """
    Reveals the new tile through a grayscale mask (see MASKS): pixels whose
    mask value is below the progress show the new tile, with a soft edge.

    On OpenGL the mask is uploaded once per swap as a float texture and the
    shader does the per-pixel blend; elsewhere draw_fallback does it with
    numpy and QImage composition.
    """
    NAME = "mask"
    # Masks are computed at most this many px on the long side and scaled up
    # smoothly when drawn; they're smooth, so this costs no visible detail and
    # keeps large tiles cheap.
    MAX_MASK_SIZE = 320

    SHADER = "transition/mask.glsl"  # same formula as alpha(), per pixel

    def __init__(self, shape: Optional[str] = None, softness: Optional[float] = None,
                 rng: Optional[random.Random] = None):
        super().__init__()
        self._mask_texture = None  # GL texture of self._mask, made on the first GL draw
        self._mask_texture_of: Optional[np.ndarray] = None
        cfg = mask_config()
        self._rng = rng or random.Random()
        shape = shape or cfg.shape
        self.shape = self._rng.choice(list(MASKS)) if shape == "random" else shape
        self.softness = cfg.softness if softness is None else softness
        self._mask: Optional[np.ndarray] = None  # built on first draw

    @classmethod
    def mask_size(cls, w: int, h: int) -> Tuple[int, int]:
        """(width, height) the mask is computed at for a w x h tile."""
        scale = min(1.0, cls.MAX_MASK_SIZE / max(w, h))
        return max(1, round(w * scale)), max(1, round(h * scale))

    def mask_for(self, w: int, h: int) -> np.ndarray:
        """The equalized mask for a w x h tile, at mask_size() resolution."""
        mw, mh = self.mask_size(w, h)
        if self._mask is None or self._mask.shape != (mh, mw):
            with timed("make mask", self.shape):
                self._mask = equalize(MASKS[self.shape](mw, mh, self._rng))
        return self._mask

    def alpha(self, w: int, h: int, progress: float) -> np.ndarray:
        """Opacity of the new tile, 0..1, per mask pixel (mask_size() resolution)."""
        mask = self.mask_for(w, h)
        soft = self.softness
        if soft <= 0.0:
            return (mask < progress).astype(np.float32)
        # Stretched so the soft edge starts fully outside at 0 and ends fully inside at 1
        return np.clip((progress * (1.0 + soft) - mask) / soft, 0.0, 1.0)

    def extra_textures(self, new: Tile) -> Tuple[int, ...]:
        mask = self.mask_for(int(new.width), int(new.height))
        if self._mask_texture_of is not mask:  # first draw, or rebuilt for a new size
            GLContext.defer_delete(self._mask_texture)
            self._mask_texture = GLDrawing.float_texture(mask)
            self._mask_texture_of = mask
        assert self._mask_texture is not None
        return (self._mask_texture.textureId(),)

    def set_uniforms(self, program, new: Tile, progress: float) -> None:
        GLShaders.set_sampler(program, "mask", 2)
        GLShaders.set_uniform(program, "softness", self.softness)

    def release(self) -> None:
        super().release()
        GLContext.defer_delete(self._mask_texture)
        self._mask_texture = self._mask_texture_of = None

    def draw_fallback(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        old.paint(painter)
        w, h = int(new.width), int(new.height)
        if progress <= 0.0 or w <= 0 or h <= 0:
            return
        x = int(new.x)

        alpha = self.alpha(w, h, progress)
        mh, mw = alpha.shape
        stride = (mw + 3) // 4 * 4  # QImage rows are 32-bit aligned
        alpha8 = np.zeros((mh, stride), dtype=np.uint8)
        alpha8[:, :mw] = (alpha * 255.0 + 0.5).astype(np.uint8)
        alpha_image = QImage(alpha8.data, mw, mh, stride, QImage.Format.Format_Alpha8)

        # Draw the new tile into its own layer, cut it out with the mask, then put it on top
        layer = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        layer_painter = QPainter(layer)
        layer_painter.translate(-x, 0)
        new.paint(layer_painter)
        layer_painter.resetTransform()
        layer_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        layer_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        layer_painter.drawImage(QRectF(0, 0, w, h), alpha_image)  # scaled up to the tile
        layer_painter.end()
        painter.drawImage(x, 0, layer)
