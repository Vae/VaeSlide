"""
Tile shaders: GPU effects drawn over a tile, such as a hue rotation,
ripples from a water drop or a slow pan and zoom.

Each new tile rolls every enabled shader's "chance" (HorizontalStrip calls
assign()); a tile can get several, which run in order, each one reading
the previous one's output. Tiles draw through Tile.paint(), which comes
here: the tile is drawn into a texture with its own draw(), then each
shader runs over it. The last pass goes straight onto the screen (or into
a transition's texture), following the painter's transform, opacity and
clip, so shaded tiles look right inside every transition.

Shaders only run on the OpenGL renderer. Everywhere else (the raster
renderer, the offscreen test platform, a shader that fails to compile, or
"tile shaders" -> "enabled": false) the tile is drawn plainly.

To add a shader: subclass TileShader, set NAME, write its GLSL file in
src/shaders/tile/ and name it in SHADER (it defines `vec4 shade(vec2 uv)`
returning a premultiplied colour; see tile/inputs.glsl), add a config
dataclass with `enabled` and `chance` and a read_config() for it, override
tick()/active()/set_uniforms() as needed, and add the class to
TILE_SHADERS. Its settings go in "tile shaders" -> NAME.
"""

import logging
import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Dict, List, Optional, Tuple, Type

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter

from src import GLSupport
from src.Settings import SettingsSection, get_settings, section_config

if TYPE_CHECKING:
    from src.Tile import Tile

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "tile shaders"  # this module's section in settings.json


def _chance(section: SettingsSection) -> float:
    return min(1.0, max(0.0, section.get_number("chance")))


# ----------------------------------------------------------------------
# Base class
# ----------------------------------------------------------------------
class TileShader:
    """
    One effect on one tile. Instances are made per tile, so they may keep
    random per-tile state and animation clocks.

    SHADER is its GLSL file under src/shaders (e.g. "tile/water_drop.glsl"),
    which defines `vec4 shade(vec2 uv)`. It comes after tile/inputs.glsl:

        vec2 uv;                // 0..1 across the tile, (0, 0) at the top left
        uniform sampler2D tile; // the tile so far (unit 0); sample with tile_uv(uv)
        uniform vec2 size;      // the texture's size in device pixels
    """
    NAME: ClassVar[str] = ""
    SHADER: ClassVar[str] = ""
    INPUTS: ClassVar[str] = "tile/inputs.glsl"

    @classmethod
    def program_spec(cls) -> GLSupport.ProgramSpec:
        return f"tile shader {cls.NAME}", (cls.INPUTS, cls.SHADER)

    def __init__(self, config: Any, rng: random.Random):
        self.config = config
        self._input = GLSupport.TileTarget()  # what this shader reads: the tile, or the previous shader's output

    @classmethod
    def read_config(cls, section: SettingsSection) -> Any:
        """Validated settings from this shader's section; must have `enabled` and `chance`."""
        raise NotImplementedError

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        """Once per frame. `now` is time.monotonic(); `centre_on_screen` is True once the tile's middle is in view."""

    def active(self) -> bool:
        """False while the shader has nothing to do (not started yet, or finished): the pass is skipped."""
        return True

    def set_uniforms(self, program, tile: "Tile") -> None:
        """Set this shader's own uniforms (the program is bound)."""

    def release(self) -> None:
        """The tile is gone: free the GL resources (deferred)."""
        self._input.release()


class OneShotShader(TileShader):
    """
    An effect that plays once: it starts when the tile appears (its centre
    is on screen and its image has loaded), runs for `config.seconds` with
    `t` going 0 -> 1, then is done and frees its texture. Its GLSL must end
    exactly on the plain tile at t = 1.

    With SHOWN_BEFORE_START, the effect is drawn at t = 0 until it starts,
    so the tile arrives already affected (e.g. Develop).
    """
    SHOWN_BEFORE_START: ClassVar[bool] = False

    def __init__(self, config: Any, rng: random.Random):
        super().__init__(config, rng)
        self.started: Optional[float] = None
        self.t = 0.0
        self.done = False

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        if self.done:
            return
        if self.started is None:
            if centre_on_screen and tile.is_ready():
                self.started = now
            return
        self.t = min(1.0, (now - self.started) / self.config.seconds)
        if self.t >= 1.0:
            self.done = True
            self.release()  # nothing more to draw; free the texture now

    def active(self) -> bool:
        return not self.done and (self.started is not None or self.SHOWN_BEFORE_START)

    def set_uniforms(self, program, tile: "Tile") -> None:
        GLSupport.set_uniform(program, "t", self.t)


def _seconds(section: SettingsSection) -> float:
    return max(0.1, section.get_number("seconds"))


def _fraction(section: SettingsSection, key: str, lo: float, hi: float) -> float:
    return min(hi, max(lo, section.get_number(key)))


# ----------------------------------------------------------------------
# Pan and zoom
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class PanZoomConfig:
    enabled: bool
    chance: float               # 0..1 per new tile
    seconds: float              # >= 1; how long the move takes, then it holds the last framing
    zoom: Tuple[float, float]   # (min, max) of the closest zoom, each 1..2


class PanZoomShader(TileShader):
    """
    A slow camera move inside the tile (the "Ken Burns" effect): it zooms in
    or out between 1x and a random zoom, while drifting from one point of the
    picture to another. It only ever zooms in, so the view stays inside the
    picture. The move starts once the tile's centre is on screen, eases in
    and out, and then holds its last framing.
    """
    NAME = "pan and zoom"
    SHADER = "tile/pan_zoom.glsl"

    def __init__(self, config: PanZoomConfig, rng: random.Random):
        super().__init__(config, rng)
        closest = rng.uniform(*config.zoom)
        self.zooms = (1.0, closest) if rng.random() < 0.5 else (closest, 1.0)
        # Where the view looks, from -1 (left/top edge) to 1 (right/bottom edge), at the start and end
        self.pans = ((rng.uniform(-1, 1), rng.uniform(-1, 1)), (rng.uniform(-1, 1), rng.uniform(-1, 1)))
        self.started: Optional[float] = None
        self.t = 0.0

    @classmethod
    def read_config(cls, section: SettingsSection) -> PanZoomConfig:
        lo, hi = section.get_range("zoom")
        return PanZoomConfig(
            enabled=bool(section.get("enabled")),
            chance=_chance(section),
            seconds=max(1.0, section.get_number("seconds")),
            zoom=(min(2.0, max(1.0, lo)), min(2.0, max(1.0, hi))),
        )

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        if self.started is None:
            if not centre_on_screen:
                return
            self.started = now
        self.t = min(1.0, (now - self.started) / self.config.seconds)

    def view(self) -> Tuple[float, Tuple[float, float]]:
        """The zoom, and the centre of the view (0..1 across the tile, from the top left), at the current t."""
        e = self.t * self.t * (3.0 - 2.0 * self.t)  # ease in and out
        zoom = self.zooms[0] + (self.zooms[1] - self.zooms[0]) * e
        margin = 0.5 - 0.5 / zoom  # how far the centre can move from 0.5 with the view still inside
        (ax, ay), (bx, by) = self.pans
        return zoom, (0.5 + margin * (ax + (bx - ax) * e), 0.5 + margin * (ay + (by - ay) * e))

    def set_uniforms(self, program, tile: "Tile") -> None:
        zoom, centre = self.view()
        GLSupport.set_uniform(program, "zoom", zoom)
        GLSupport.set_uniform(program, "centre", *centre)


# ----------------------------------------------------------------------
# Develop
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class DevelopConfig:
    enabled: bool
    chance: float      # 0..1 per new tile
    seconds: float     # > 0
    block_size: float  # starting pixel block size, fraction of the tile height
    tint: bool         # also start washed out and sepia


class DevelopShader(OneShotShader):
    """
    The tile arrives as coarse blocks, faded and sepia like a developing
    photo, and resolves into the real picture once its centre is on screen.
    """
    NAME = "develop"
    SHADER = "tile/develop.glsl"
    SHOWN_BEFORE_START = True

    @classmethod
    def read_config(cls, section: SettingsSection) -> DevelopConfig:
        return DevelopConfig(
            enabled=bool(section.get("enabled")),
            chance=_chance(section),
            seconds=_seconds(section),
            block_size=_fraction(section, "block size", 0.0, 0.5),
            tint=bool(section.get("tint")),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        GLSupport.set_uniform(program, "block_size", self.config.block_size)
        GLSupport.set_uniform(program, "tint", 1.0 if self.config.tint else 0.0)


# ----------------------------------------------------------------------
# Hue rotation
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class HueRotateConfig:
    enabled: bool
    chance: float                            # 0..1 per new tile
    degrees_per_second: Tuple[float, float]  # (min, max) speed, >= 0; direction is random


class HueRotateShader(TileShader):
    """Turns every colour's hue around the colour wheel, slowly, or by a fixed random amount at speed 0."""
    NAME = "hue rotate"
    SHADER = "tile/hue_rotate.glsl"

    def __init__(self, config: HueRotateConfig, rng: random.Random):
        super().__init__(config, rng)
        self.start_degrees = rng.uniform(0.0, 360.0)
        self.speed = rng.uniform(*config.degrees_per_second) * rng.choice((-1.0, 1.0))
        self.degrees = self.start_degrees
        self._born: Optional[float] = None

    @classmethod
    def read_config(cls, section: SettingsSection) -> HueRotateConfig:
        lo, hi = section.get_range("degrees per second")
        return HueRotateConfig(bool(section.get("enabled")), _chance(section), (max(0.0, lo), max(0.0, hi)))

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        if self._born is None:
            self._born = now
        self.degrees = (self.start_degrees + self.speed * (now - self._born)) % 360.0

    def set_uniforms(self, program, tile: "Tile") -> None:
        GLSupport.set_uniform(program, "angle", math.radians(self.degrees))


# ----------------------------------------------------------------------
# Water drop
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class WaterDropConfig:
    enabled: bool
    chance: float      # 0..1 per new tile
    seconds: float     # > 0
    strength: float    # max displacement, fraction of the tile height
    wavelength: float  # crest to crest, fraction of the tile height


class WaterDropShader(OneShotShader):
    """
    A drop lands on the tile when it appears (once its centre is on screen
    and its image has loaded): rings of ripples spread out from a random
    point, bending the image and catching the light, and die away.
    """
    NAME = "water drop"
    SHADER = "tile/water_drop.glsl"

    def __init__(self, config: WaterDropConfig, rng: random.Random):
        super().__init__(config, rng)
        self.centre = (rng.uniform(0.3, 0.7), rng.uniform(0.3, 0.7))

    @classmethod
    def read_config(cls, section: SettingsSection) -> WaterDropConfig:
        return WaterDropConfig(
            enabled=bool(section.get("enabled")),
            chance=_chance(section),
            seconds=_seconds(section),
            strength=_fraction(section, "strength", 0.0, 0.2),
            wavelength=_fraction(section, "wavelength", 0.005, 1.0),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        cfg = self.config
        GLSupport.set_uniform(program, "centre", *self.centre)
        GLSupport.set_uniform(program, "strength", cfg.strength)
        GLSupport.set_uniform(program, "wavelength", cfg.wavelength)


# ----------------------------------------------------------------------
# Shockwave
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class ShockwaveConfig:
    enabled: bool
    chance: float      # 0..1 per new tile
    seconds: float     # > 0
    strength: float    # max displacement, fraction of the tile height
    width: float       # thickness of the ring, fraction of the tile height


class ShockwaveShader(OneShotShader):
    """
    One sharp ring bursts out from a random point when the tile appears,
    bending the image like a lens as it passes, with the colours splitting
    slightly at its edge.
    """
    NAME = "shockwave"
    SHADER = "tile/shockwave.glsl"

    def __init__(self, config: ShockwaveConfig, rng: random.Random):
        super().__init__(config, rng)
        self.centre = (rng.uniform(0.25, 0.75), rng.uniform(0.25, 0.75))

    @classmethod
    def read_config(cls, section: SettingsSection) -> ShockwaveConfig:
        return ShockwaveConfig(
            enabled=bool(section.get("enabled")),
            chance=_chance(section),
            seconds=_seconds(section),
            strength=_fraction(section, "strength", 0.0, 0.2),
            width=_fraction(section, "width", 0.01, 1.0),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        GLSupport.set_uniform(program, "centre", *self.centre)
        GLSupport.set_uniform(program, "strength", self.config.strength)
        GLSupport.set_uniform(program, "width", self.config.width)


# ----------------------------------------------------------------------
# Light sweep
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class LightSweepConfig:
    enabled: bool
    chance: float      # 0..1 per new tile
    seconds: float     # > 0
    width: float       # width of the band of light, fraction of the tile height
    strength: float    # 0..1; how close to white the middle of the band gets


class LightSweepShader(OneShotShader):
    """
    A soft diagonal band of light slides across the tile once when it
    appears, like light catching a glossy photo.
    """
    NAME = "light sweep"
    SHADER = "tile/light_sweep.glsl"

    def __init__(self, config: LightSweepConfig, rng: random.Random):
        super().__init__(config, rng)
        # Travels left or right, tilted up to 35 degrees, so the band leans either way
        angle = math.radians(rng.uniform(-35.0, 35.0))
        sign = rng.choice((-1.0, 1.0))
        self.direction = (sign * math.cos(angle), math.sin(angle))

    @classmethod
    def read_config(cls, section: SettingsSection) -> LightSweepConfig:
        return LightSweepConfig(
            enabled=bool(section.get("enabled")),
            chance=_chance(section),
            seconds=_seconds(section),
            width=_fraction(section, "width", 0.01, 2.0),
            strength=_fraction(section, "strength", 0.0, 1.0),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        GLSupport.set_uniform(program, "direction", *self.direction)
        GLSupport.set_uniform(program, "width", self.config.width)
        GLSupport.set_uniform(program, "strength", self.config.strength)


# The order shaders run in when a tile gets several: the view first (pan and
# zoom), then the picture's look, then distortions, and the light on top.
TILE_SHADERS: Dict[str, Type[TileShader]] = {
    cls.NAME: cls for cls in (PanZoomShader, DevelopShader, HueRotateShader, WaterDropShader,
                              ShockwaveShader, LightSweepShader)
}


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class TileShadersConfig:
    enabled: bool              # master switch
    shaders: Dict[str, Any]    # NAME -> that shader's config (has .enabled and .chance)


@section_config
def shaders_config() -> TileShadersConfig:
    """Validated "tile shaders" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return TileShadersConfig(
        enabled=bool(section.get("enabled")),
        shaders={name: cls.read_config(section.section(name)) for name, cls in TILE_SHADERS.items()},
    )


# ----------------------------------------------------------------------
# Per-tile lifecycle, called by HorizontalStrip, Transitions and Tile.paint
# ----------------------------------------------------------------------
def assign(tile: "Tile", rng: Optional[random.Random] = None) -> None:
    """Give a new tile its shaders: each enabled one, with its chance."""
    cfg = shaders_config()
    if not cfg.enabled:
        return
    rng = rng or random.Random()
    for name, cls in TILE_SHADERS.items():
        shader_cfg = cfg.shaders[name]
        if shader_cfg.enabled and rng.random() < shader_cfg.chance:
            tile.shaders.append(cls(shader_cfg, rng))


def shader_programs() -> List[GLSupport.ProgramSpec]:
    """The programs of the tile shaders that are switched on, for precompiling."""
    cfg = shaders_config()
    if not cfg.enabled:
        return []
    return [cls.program_spec() for name, cls in TILE_SHADERS.items() if cfg.shaders[name].enabled]


def tick(tile: "Tile", now: float, centre_on_screen: bool) -> None:
    for shader in tile.shaders:
        shader.tick(tile, now, centre_on_screen)


def release(tile: "Tile") -> None:
    """The tile is being discarded: free its shaders' GL resources."""
    for shader in tile.shaders:
        shader.release()


def paint_key(tile: "Tile") -> object:
    """Like Tile.content_key(), but for what tile.paint() draws: None while a shader is animating it."""
    if shaders_config().enabled and any(s.active() for s in tile.shaders):
        return None
    return tile.content_key()


def draw(painter: QPainter, tile: "Tile") -> None:
    """Draw `tile` through its active shaders, or plainly when there are none or GL isn't available."""
    shaders = [s for s in tile.shaders if s.active()] if shaders_config().enabled else []
    if not shaders or not GLSupport.is_gl_painter(painter) or not _draw_gl(painter, tile, shaders):
        tile.draw(painter)


def _draw_gl(painter: QPainter, tile: "Tile", shaders: list) -> bool:
    passes = []
    for shader in shaders:
        program = GLSupport.shader_program(*shader.program_spec())
        if program is not None:
            passes.append((shader, program))
    if not passes:
        return False
    rect = QRectF(tile.x, 0.0, tile.width, tile.height)
    state = GLSupport.PaintState.of(painter, rect)
    if not state.visible():
        return True

    with GLSupport.native_painting(painter) as gl:
        passes[0][0]._input.render(gl, tile.draw, rect, state.scale, key=tile.content_key())
        for index, (shader, program) in enumerate(passes):
            source = shader._input

            def set_uniforms(p, shader=shader, source=source) -> None:
                size = source.size
                GLSupport.set_sampler(p, "tile", 0)
                GLSupport.set_uniform(p, "size", size.width(), size.height())
                shader.set_uniforms(p, tile)

            if index + 1 < len(passes):  # into the next shader's input
                with passes[index + 1][0]._input.bound(gl, source.size):
                    GLSupport.draw_quad(gl, program, source.offscreen_state(rect), (source.texture_id,),
                                        set_uniforms)
            else:  # the last pass goes where the painter is drawing
                GLSupport.draw_quad(gl, program, state, (source.texture_id,), set_uniforms)
    return True
