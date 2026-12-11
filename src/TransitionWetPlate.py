"""
The wet plate transition, after wet plate collodion photography: the old
tile is coated over by the black plate as collodion flows across it, then
developer washes over the plate from the same corner, with a silvery wet
edge, and the new tile rises out of the black as a cream-and-silver
positive with dark, ragged margins, flow streaks and comets. Finally the
plate is "fixed": the colour comes back in a third wave from the same
corner, following the same wavering edge.

Per swap, two fields are made with numpy at up to MAX_FIELD_SIZE px:
`pour` (when the liquid reaches each pixel, 0..1) and `flaws` (how much
each pixel is spoiled, 0..1). They take up to about 100 ms, so prepare()
makes them on a worker thread while the new tile loads (numpy lets the GUI
thread run meanwhile); a transition that wasn't prepared makes them on its
first draw. On OpenGL they are float textures for the
shader (transition/wet_plate.glsl); elsewhere draw_fallback computes the
same formula with numpy.
"""

import logging
import math
import random
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

from src import GLContext, GLDrawing, GLShaders
from src.Settings import get_settings, section_config
from src.Stopwatch import background, timed
from src.Tile import Tile
from src.TransitionMask import equalize, grid, value_noise
from src.Transitions import SETTINGS_SECTION, ShaderTransition, tile_rect

logger = logging.getLogger(__name__)

# One worker: the plates of swaps requested together are made one after another
_workers = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wet plate")

Fields = Tuple[np.ndarray, np.ndarray]  # (pour, flaws)

# The phases, as fractions of the progress. wet_plate.glsl has the same constants.
COAT_END = 0.2     # the collodion has covered the old tile by here
COAT_SOFT = 0.25   # width of the collodion's edge, in pour units
DEV_START = 0.22   # the developer starts to flow...
DEV_END = 0.7      # ...and every pixel is fully developed by here
DEV_SOFT = 0.5     # how long a pixel takes to develop after the developer reaches it, in pour units
SHEEN = 0.06       # width of the wet, silvery edge of the developer, in pour units
FIX_START = 0.65   # then the colour comes back, reaching the last pixel at the end...
FIX_SOFT = 0.8     # ...each pixel taking this long after the wave reaches it, in pour units

PLATE = np.array([0.06, 0.05, 0.045], dtype=np.float32)  # the bare black plate
CREAM = np.array([0.88, 0.84, 0.74], dtype=np.float32)   # the developed highlights
SILVER = np.array([0.30, 0.31, 0.33], dtype=np.float32)  # added along the wet edge
# Collodion is sensitive to blue light, hardly to red: reds come out dark, blues pale
LUMA = np.array([0.2, 0.3, 0.5], dtype=np.float32)


@dataclass(frozen=True)
class WetPlateConfig:
    seconds: float  # > 0 overrides "seconds" for this transition; 0 = use "seconds"
    flaws: float    # 0..1, how strong the margins, streaks and comets are


@section_config
def wet_plate_config() -> WetPlateConfig:
    """Validated "tile transition" -> "wet plate seconds" and "wet plate flaws", read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return WetPlateConfig(
        seconds=max(0.0, section.get_number("wet plate seconds")),
        flaws=min(1.0, max(0.0, section.get_number("wet plate flaws"))),
    )


def smoothstep(edge0: float, edge1: float, x):
    """GLSL's smoothstep, for floats or arrays."""
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


# ----------------------------------------------------------------------
# The fields
# ----------------------------------------------------------------------
def pour_origin(w: int, h: int, rng: random.Random) -> Tuple[float, float]:
    """A point near a random corner, in grid() units: where the liquids are poured on."""
    size = max(w, h)
    width, height = w / size, h / size
    x = rng.uniform(0.0, 0.2) * width
    y = rng.uniform(0.0, 0.2) * height
    if rng.random() < 0.5:
        x = width - x
    if rng.random() < 0.5:
        y = height - y
    return x, y


def pour_field(w: int, h: int, origin: Tuple[float, float], rng: random.Random) -> np.ndarray:
    """When the poured liquid reaches each pixel, 0..1: spreading from `origin` with a wavering edge."""
    xs, ys = grid(w, h)
    distance = np.hypot(xs - origin[0], ys - origin[1])
    wobble = 0.2 * value_noise(w, h, 5, rng) + 0.06 * value_noise(w, h, 14, rng)
    return equalize(distance + wobble)  # so the covered area grows steadily


def flaw_field(w: int, h: int, origin: Tuple[float, float], rng: random.Random) -> np.ndarray:
    """How spoiled each pixel is, 0..1: dark ragged margins, streaks along the flow, and comets."""
    size = max(w, h)
    width, height = w / size, h / size
    xs, ys = grid(w, h)

    # Margins where the collodion thinned out, darker towards the edge, of uneven depth
    edge = np.minimum(np.minimum(xs, width - xs), np.minimum(ys, height - ys)) / min(width, height)
    depth = 0.05 + 0.1 * value_noise(w, h, 9, rng)
    flaws = 0.9 * (1.0 - smoothstep(0.0, 1.0, edge / depth))

    # Streaks running the way the liquid flowed: from the corner towards the middle
    dx, dy = width / 2 - origin[0], height / 2 - origin[1]
    length = math.hypot(dx, dy) or 1.0
    dx, dy = dx / length, dy / length
    across = xs * -dy + ys * dx
    knots = np.array([rng.random() for _ in range(81)], dtype=np.float32)
    streaks = np.interp((across + 1.0) * 40.0, np.arange(81), knots)
    flaws += 0.3 * streaks ** 6

    # Comets: specks of dust with a tail trailing downstream
    for _ in range(rng.randint(3, 10)):
        cx, cy = rng.uniform(0.0, width), rng.uniform(0.0, height)
        radius = rng.uniform(0.003, 0.01)
        tail = rng.uniform(2.0, 7.0)
        along = (xs - cx) * dx + (ys - cy) * dy
        side = (xs - cx) * -dy + (ys - cy) * dx
        along = np.where(along < 0.0, along / radius, along / (radius * tail))
        flaws += rng.uniform(0.5, 1.0) * np.exp(-(along * along + (side / radius) ** 2))
    return np.clip(flaws, 0.0, 1.0).astype(np.float32)


# ----------------------------------------------------------------------
# The formula
# ----------------------------------------------------------------------
def fix_field(pour: np.ndarray, progress: float) -> np.ndarray:
    """How far the colour has come back at each pixel, 0..1: the new tile's opacity over the plate."""
    f = (progress - FIX_START) / (1.0 - FIX_START)
    return smoothstep(0.0, 1.0, (f * (1.0 + FIX_SOFT) - pour) / FIX_SOFT).astype(np.float32)


def plate_layer(new: np.ndarray, pour: np.ndarray, flaws: np.ndarray, progress: float) -> np.ndarray:
    """
    The plate over the old tile, before the colour comes back: premultiplied
    RGBA floats (h, w, 4), from the new tile `new` (the same) and the fields.
    Drawn over an opaque old tile, it gives the shader's colour before its
    final mix with the new tile.
    """
    coat = np.clip((progress / COAT_END * (1.0 + COAT_SOFT) - pour) / COAT_SOFT, 0.0, 1.0)[..., None]
    d = (progress - DEV_START) / (DEV_END - DEV_START)
    x = d * (1.0 + DEV_SOFT) - pour
    dev = np.clip(x / DEV_SOFT, 0.0, 1.0)[..., None]
    sheen = (np.exp(-(x / SHEEN) ** 2) * min(1.0, max(0.0, d * 20.0)) * (1.0 - fix_field(pour, progress)))[..., None]

    alpha = new[..., 3:4]
    rgb = np.divide(new[..., :3], alpha, out=np.zeros_like(new[..., :3]), where=alpha > 0)
    lum = smoothstep(0.08, 0.85, rgb @ LUMA)[..., None]
    tone = PLATE + (CREAM - PLATE) * lum
    tone = tone + (PLATE - tone) * flaws[..., None]

    layer_alpha = coat * (1.0 - dev) + alpha * dev
    layer_rgb = PLATE * coat * (1.0 - dev) + tone * alpha * dev
    layer_rgb = np.minimum(layer_rgb + SILVER * sheen * layer_alpha, layer_alpha)
    return np.concatenate([layer_rgb, layer_alpha], axis=2)


# ----------------------------------------------------------------------
# The transition
# ----------------------------------------------------------------------
class WetPlateTransition(ShaderTransition):
    """See the module docstring."""
    NAME = "wet plate"
    SHADER = "transition/wet_plate.glsl"
    MAX_FIELD_SIZE = 640  # the fields are smooth, apart from the comets; the fallback also works at this size

    def __init__(self, flaws: Optional[float] = None, rng: Optional[random.Random] = None):
        super().__init__()
        self._rng = rng or random.Random()
        self.flaws = wet_plate_config().flaws if flaws is None else flaws
        self._fields: Optional[Fields] = None  # (pour, flaws), made by prepare() or on the first draw
        self._making: Optional[Future] = None  # prepare()'s, until fields_for() takes its result
        self._textures = None  # their GL textures, made on the first GL draw
        self._textures_of = None

    def duration(self, seconds: float) -> float:
        return wet_plate_config().seconds or seconds

    @classmethod
    def field_size(cls, w: int, h: int) -> Tuple[int, int]:
        """(width, height) the fields are made at for a w x h tile."""
        scale = min(1.0, cls.MAX_FIELD_SIZE / max(w, h, 1))
        return max(1, round(w * scale)), max(1, round(h * scale))

    def prepare(self, width: int, height: int) -> None:
        """Start making the fields for a width x height tile on the worker thread."""
        if self._making is None and self._fields is None:
            self._making = _workers.submit(self._make_in_background, *self.field_size(width, height))

    def ready(self) -> bool:
        return self._making is None or self._making.done()

    def _make_in_background(self, fw: int, fh: int) -> Fields:
        with background("make plate", f"{fw}x{fh}"):
            return self._make_fields(fw, fh)

    def _make_fields(self, fw: int, fh: int) -> Fields:
        origin = pour_origin(fw, fh, self._rng)
        pour = pour_field(fw, fh, origin, self._rng)
        flaws = flaw_field(fw, fh, origin, self._rng) * np.float32(self.flaws)
        return pour, flaws

    def fields_for(self, w: int, h: int) -> Fields:
        """(pour, flaws) for a w x h tile, at field_size(); flaws already scaled by the setting."""
        fw, fh = self.field_size(w, h)
        if self._making is not None:
            making, self._making = self._making, None
            try:
                self._fields = making.result()  # at once, unless drawn before ready() (then it waits)
            except Exception:  # made again below, on this thread
                logger.exception("Making a wet plate on the worker thread failed")
        if self._fields is None or self._fields[0].shape != (fh, fw):
            with timed("make plate", f"{fw}x{fh}"):
                self._fields = self._make_fields(fw, fh)
        return self._fields

    # --- OpenGL ---
    def extra_textures(self, new: Tile) -> Tuple[int, ...]:
        fields = self.fields_for(int(new.width), int(new.height))
        if self._textures_of is not fields:  # first draw, or rebuilt for a new size
            self._delete_textures()
            self._textures = tuple(GLDrawing.float_texture(f) for f in fields)
            self._textures_of = fields
        assert self._textures is not None
        return tuple(t.textureId() for t in self._textures)

    def set_uniforms(self, program, new: Tile, progress: float) -> None:
        GLShaders.set_sampler(program, "pour", 2)
        GLShaders.set_sampler(program, "flaws", 3)

    def _delete_textures(self) -> None:
        for texture in self._textures or ():
            GLContext.defer_delete(texture)
        self._textures = self._textures_of = None

    def release(self) -> None:
        super().release()
        self._delete_textures()
        if self._making is not None:
            self._making.cancel()  # not started yet: never made. Already running: it finishes unused
            self._making = None

    # --- QPainter ---
    def draw_fallback(self, painter: QPainter, old: Tile, new: Tile, progress: float) -> None:
        w, h = int(new.width), int(new.height)
        if progress >= 1.0 or w <= 0 or h <= 0:
            new.paint(painter)
            return
        fixing = progress > FIX_START
        # Before the fix: the plate over the old tile. During it the plate covers
        # the old tile completely, so: the new tile, under the plate faded per pixel.
        (new if fixing else old).paint(painter)
        if progress <= 0.0:
            return
        pour, flaws = self.fields_for(w, h)
        fh, fw = pour.shape
        layer = plate_layer(render_small(new, fw, fh), pour, flaws, progress)
        if fixing:
            layer *= (1.0 - fix_field(pour, progress))[..., None]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(tile_rect(new), to_image(layer))
        painter.restore()


def render_small(tile: Tile, w: int, h: int) -> np.ndarray:
    """The tile painted at w x h, as premultiplied RGBA floats 0..1."""
    image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.scale(w / tile.width, h / tile.height)
    painter.translate(-tile.x, 0.0)
    tile.paint(painter)
    painter.end()
    data = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(h, image.bytesPerLine())
    bgra = data[:, :w * 4].reshape(h, w, 4).astype(np.float32) / 255.0
    return bgra[..., [2, 1, 0, 3]]


def to_image(rgba: np.ndarray) -> QImage:
    """Premultiplied RGBA floats 0..1 as a QImage."""
    h, w = rgba.shape[:2]
    bgra = np.ascontiguousarray((np.clip(rgba[..., [2, 1, 0, 3]], 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8))
    return QImage(bgra.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()
