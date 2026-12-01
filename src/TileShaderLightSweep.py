"""
The light sweep tile shader: a soft band of light slides across the tile
once. Registered in TileShaderTypes.py; see TileShaders.py for how tile
shaders run.
"""

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src import GLShaders
from src.Settings import SettingsSection
from src.TileShaders import OneShotShader, read_chance, read_fraction, read_seconds

if TYPE_CHECKING:
    from src.Tile import Tile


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
            chance=read_chance(section),
            seconds=read_seconds(section),
            width=read_fraction(section, "width", 0.01, 2.0),
            strength=read_fraction(section, "strength", 0.0, 1.0),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        GLShaders.set_uniform(program, "direction", *self.direction)
        GLShaders.set_uniform(program, "width", self.config.width)
        GLShaders.set_uniform(program, "strength", self.config.strength)
