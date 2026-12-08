"""
The water drop global effect: a drop lands somewhere on the screen and
rings of ripples spread out across everything there, whichever tiles and
layers it crosses. Registered in GlobalEffectTypes.py; see GlobalEffects.py
for how global effects run.
"""

import random
from dataclasses import dataclass
from typing import Tuple

from PySide6.QtCore import QPointF, QRectF, QSize

from src import GLShaders
from src.GlobalEffects import GlobalEffect, read_fraction, read_interval, read_seconds
from src.Settings import SettingsSection


@dataclass(frozen=True)
class WaterDropConfig:
    enabled: bool
    interval: Tuple[float, float]  # [min, max] seconds between drops
    seconds: float     # > 0
    radius: float      # how far the ripples spread, fraction of the screen height
    strength: float    # max displacement, fraction of the screen height
    wavelength: float  # crest to crest, fraction of the screen height


class WaterDropEffect(GlobalEffect):
    """
    Rings of ripples spread out from a random point on the screen, bending
    the picture and catching the light, and die away.
    """
    NAME = "water drop"
    SHADER = "global/water_drop.glsl"

    def __init__(self, config: WaterDropConfig, rng: random.Random, screen: QRectF, now: float):
        super().__init__(config, rng, screen, now)
        self.centre = QPointF(screen.x() + rng.uniform(0.1, 0.9) * screen.width(),
                              screen.y() + rng.uniform(0.1, 0.9) * screen.height())

    @classmethod
    def read_config(cls, section: SettingsSection) -> WaterDropConfig:
        return WaterDropConfig(
            enabled=bool(section.get("enabled")),
            interval=read_interval(section),
            seconds=read_seconds(section),
            radius=read_fraction(section, "radius", 0.05, 4.0),
            strength=read_fraction(section, "strength", 0.0, 0.1),
            wavelength=read_fraction(section, "wavelength", 0.002, 0.5),
        )

    def _lengths(self) -> Tuple[float, float, float]:
        """(radius, strength, wavelength) in widget units."""
        h, cfg = self.screen.height(), self.config
        return cfg.radius * h, cfg.strength * h, max(1.0, cfg.wavelength * h)

    def area(self) -> QRectF:
        # The front runs 3 wavelengths past the radius by t = 1 and its lead fades
        # within one more; sampling reaches `strength` further in
        radius, strength, wavelength = self._lengths()
        r = radius + 4.0 * wavelength + strength + 2.0
        return QRectF(self.centre.x() - r, self.centre.y() - r, 2 * r, 2 * r).intersected(self.screen)

    def set_uniforms(self, program, box: QRectF, size: QSize) -> None:
        super().set_uniforms(program, box, size)
        scale = size.height() / box.height() if box.height() > 0 else 1.0  # texture px per widget unit
        radius, strength, wavelength = self._lengths()
        GLShaders.set_uniform(program, "centre", (self.centre.x() - box.x()) * size.width() / box.width(),
                              (self.centre.y() - box.y()) * scale)
        GLShaders.set_uniform(program, "reach", radius * scale)
        GLShaders.set_uniform(program, "strength", strength * scale)
        GLShaders.set_uniform(program, "wavelength", max(1.0, wavelength * scale))

