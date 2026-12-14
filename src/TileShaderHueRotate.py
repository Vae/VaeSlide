"""
The hue rotate tile shader: turns every colour's hue around the colour
wheel. Registered in TileShaderTypes.py; see TileShaders.py for how tile
shaders run.
"""

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, Tuple

from src import GLShaders
from src.Settings import SettingsSection
from src.TileShaders import TileShader, read_chance

if TYPE_CHECKING:
    from src.Tile import Tile


@dataclass(frozen=True)
class HueRotateConfig:
    enabled: bool
    chance: float                            # 0..1 per new tile
    degrees_per_second: Tuple[float, float]  # (min, max) speed, >= 0; direction is random


class HueRotateShader(TileShader):
    """Turns every colour's hue around the colour wheel, slowly, or by a fixed random amount at speed 0."""
    NAME = "hue rotate"
    SHADER = "tile/hue_rotate.glsl"
    SKIP_TILE_TYPES = frozenset({"video", "3d maze"})

    def __init__(self, config: HueRotateConfig, rng: random.Random):
        super().__init__(config, rng)
        self.start_degrees = rng.uniform(0.0, 360.0)
        self.speed = rng.uniform(*config.degrees_per_second) * rng.choice((-1.0, 1.0))
        self.degrees = self.start_degrees
        self._born: Optional[float] = None

    @classmethod
    def read_config(cls, section: SettingsSection) -> HueRotateConfig:
        lo, hi = section.get_range("degrees per second")
        return HueRotateConfig(bool(section.get("enabled")), read_chance(section), (max(0.0, lo), max(0.0, hi)))

    def tick(self, tile: "Tile", now: float, centre_on_screen: bool) -> None:
        if self._born is None:
            self._born = now
        self.degrees = (self.start_degrees + self.speed * (now - self._born)) % 360.0

    def set_uniforms(self, program, tile: "Tile") -> None:
        GLShaders.set_uniform(program, "angle", math.radians(self.degrees))
