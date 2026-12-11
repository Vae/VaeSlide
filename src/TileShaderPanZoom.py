"""
The pan and zoom tile shader: a slow camera move inside the tile, the
"Ken Burns" effect. Registered in TileShaderTypes.py; see TileShaders.py
for how tile shaders run.
"""

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, Tuple

from src import GLDrawing, GLShaders
from src.Settings import SettingsSection
from src.TileShaders import TileShader, read_chance

if TYPE_CHECKING:
    from src.Tile import Tile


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
            chance=read_chance(section),
            seconds=max(1.0, section.get_number("seconds")),
            zoom=(min(2.0, max(1.0, lo)), min(2.0, max(1.0, hi))),
        )

    def detail(self) -> float:
        # The closest zoom, so the picture is sharp there. In the steps textures are sized in, so that a
        # picture loaded at this size fills its texture pixel for pixel.
        steps = GLDrawing.SCALE_STEPS
        return math.ceil(max(self.zooms) * steps - 1e-3) / steps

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
        GLShaders.set_uniform(program, "zoom", zoom)
        GLShaders.set_uniform(program, "centre", *centre)
