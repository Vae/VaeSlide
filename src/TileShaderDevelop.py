"""
The develop tile shader: the tile arrives as coarse, faded sepia blocks
and resolves into the picture. Registered in TileShaderTypes.py; see
TileShaders.py for how tile shaders run.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src import GLShaders
from src.Settings import SettingsSection
from src.TileShaders import OneShotShader, read_chance, read_fraction, read_seconds

if TYPE_CHECKING:
    from src.Tile import Tile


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
            chance=read_chance(section),
            seconds=read_seconds(section),
            block_size=read_fraction(section, "block size", 0.0, 0.5),
            tint=bool(section.get("tint")),
        )

    def set_uniforms(self, program, tile: "Tile") -> None:
        super().set_uniforms(program, tile)
        GLShaders.set_uniform(program, "block_size", self.config.block_size)
        GLShaders.set_uniform(program, "tint", 1.0 if self.config.tint else 0.0)
