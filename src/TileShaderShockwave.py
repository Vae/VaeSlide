"""
The shockwave tile shader: one sharp ring bursts out, bending the image
like a lens. Registered in TileShaderTypes.py; see TileShaders.py for how
tile shaders run.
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
            chance=read_chance(section),
            seconds=read_seconds(section),
            strength=read_fraction(section, "strength", 0.0, 0.2),
            width=read_fraction(section, "width", 0.01, 1.0),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        GLShaders.set_uniform(program, "centre", *self.centre)
        GLShaders.set_uniform(program, "strength", self.config.strength)
        GLShaders.set_uniform(program, "width", self.config.width)
