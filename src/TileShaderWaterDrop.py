"""
The water drop tile shader: rings of ripples spread from where a drop
lands. Registered in TileShaderTypes.py; see TileShaders.py for how tile
shaders run.
"""

import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src import GLShaders
from src.Settings import SettingsSection
from src.TileShaders import OneShotShader, read_chance, read_fraction, read_seconds

if TYPE_CHECKING:
    from src.Tile import Tile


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
            chance=read_chance(section),
            seconds=read_seconds(section),
            strength=read_fraction(section, "strength", 0.0, 0.2),
            wavelength=read_fraction(section, "wavelength", 0.005, 1.0),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        cfg = self.config
        GLShaders.set_uniform(program, "centre", *self.centre)
        GLShaders.set_uniform(program, "strength", cfg.strength)
        GLShaders.set_uniform(program, "wavelength", cfg.wavelength)
