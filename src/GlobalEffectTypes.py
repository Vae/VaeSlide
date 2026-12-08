"""
Registry of global effects, the way TileShaderTypes.py is for tile shaders.

Each effect lives in its own GlobalEffect<Name>.py module. To add one, add
its class to the tuple below; its settings go in "global effects" -> its
NAME. GlobalEffects.py reads this registry through global_effect_types().
"""

from typing import Dict, Type

from src.GlobalEffects import GlobalEffect
from src.GlobalEffectWaterDrop import WaterDropEffect

GLOBAL_EFFECTS: Dict[str, Type[GlobalEffect]] = {
    cls.NAME: cls for cls in (WaterDropEffect,)
}
