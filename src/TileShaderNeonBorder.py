"""
The neon border tile shader: coloured lights chasing each other around the
tile's edge. Registered in TileShaderTypes.py; see TileShaders.py for how
tile shaders run.
"""

import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, List, Optional, Tuple

from PySide6.QtGui import QColor

from src import GLShaders
from src.Settings import SettingsSection
from src.TileShaders import OverlayShader, read_chance, read_fraction

if TYPE_CHECKING:
    from src.Tile import Tile

MAX_SEGMENTS = 6  # the size of the shader's colour array


@dataclass(frozen=True)
class NeonBorderConfig:
    enabled: bool
    chance: float                # 0..1 per new tile
    segments: Tuple[int, int]    # (min, max) number of lights, each 1..MAX_SEGMENTS
    speed: Tuple[float, float]   # (min, max) tile heights per second, >= 0
    length: float                # length of a light, fraction of the tile height
    trail: float                 # 0..1; length of its trail, fraction of the distance to the next light
    thickness: float             # thickness of the line, fraction of the tile height
    bloom: float                 # how far the glow reaches, fraction of the tile height
    idle: float                  # 0..1; brightness of the line between the lights


class NeonBorderShader(OverlayShader):
    """
    A thin neon line around the tile, with one or more bright lights in
    random colours running clockwise along it, each dragging a fading trail.
    Being an overlay, it stays in place while its tile swaps, and resizes
    with the tile's slot.
    """
    NAME = "neon border"
    SHADER = "overlay/neon_border.glsl"

    def __init__(self, config: NeonBorderConfig, rng: random.Random):
        super().__init__(config, rng)
        self.colors = neon_colors(rng.randint(*config.segments), rng)
        self.speed = rng.uniform(*config.speed)
        self.phase = rng.random()  # where the first light is: 0..1 around the tile, clockwise from the top left
        self._last: Optional[float] = None

    @classmethod
    def read_config(cls, section: SettingsSection) -> NeonBorderConfig:
        fewest, most = (int(min(MAX_SEGMENTS, max(1, n))) for n in section.get_range("segments"))
        slowest, fastest = section.get_range("speed")
        return NeonBorderConfig(
            enabled=bool(section.get("enabled")),
            chance=read_chance(section),
            segments=(fewest, most),
            speed=(max(0.0, slowest), max(0.0, fastest)),
            length=read_fraction(section, "length", 0.0, 2.0),
            trail=read_fraction(section, "trail", 0.0, 1.0),
            thickness=read_fraction(section, "thickness", 0.001, 0.1),
            bloom=read_fraction(section, "bloom", 0.0, 0.5),
            idle=read_fraction(section, "idle brightness", 0.0, 1.0),
        )

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        # Step by step rather than from a start time: the perimeter changes when the tile swaps,
        # and the new tile's clock may be behind the old one's (Tile.clock_lead)
        elapsed = max(0.0, now - self._last) if self._last is not None else 0.0
        self._last = now
        perimeter = 2.0 * (tile.width + tile.height) / max(1, tile.height)  # in tile heights, like the speed
        self.phase = (self.phase + elapsed * self.speed / perimeter) % 1.0

    def margin(self, tile: "Tile") -> float:
        return self.config.bloom * tile.height

    def set_uniforms(self, program, tile: "Tile") -> None:
        cfg, height = self.config, tile.height
        GLShaders.set_sampler(program, "count", len(self.colors))
        for i, color in enumerate(self.colors):
            GLShaders.set_uniform(program, f"colors[{i}]", *color)
        GLShaders.set_uniform(program, "phase", self.phase)
        GLShaders.set_uniform(program, "thickness", max(1.0, cfg.thickness * height))
        GLShaders.set_uniform(program, "segment_length", max(1.0, cfg.length * height))
        GLShaders.set_uniform(program, "trail", cfg.trail)
        GLShaders.set_uniform(program, "bloom", max(0.01, cfg.bloom * height))
        GLShaders.set_uniform(program, "idle", cfg.idle)


def neon_colors(count: int, rng: random.Random) -> List[Tuple[float, float, float]]:
    """`count` random saturated colours (r, g, b, each 0..1), with hues spread out so they're easy to tell apart."""
    first = rng.random()
    colors = []
    for i in range(count):
        hue = (first + (i + rng.uniform(-0.25, 0.25)) / count) % 1.0
        color = QColor.fromHsvF(hue, rng.uniform(0.88, 1.0), 1.0)
        colors.append((color.redF(), color.greenF(), color.blueF()))
    rng.shuffle(colors)
    return colors
