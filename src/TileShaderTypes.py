"""
Registry of tile shaders, the way TransitionTypes.py is for transitions.

Each shader lives in its own TileShader<Name>.py module. To add one, add its
class to the tuple below at its place in the running order; its settings go
in "tile shaders" -> its NAME. TileShaders.py reads this registry through
tile_shader_types().
"""

from typing import Dict, Type

from src.TileShaderDevelop import DevelopShader
from src.TileShaderHueRotate import HueRotateShader
from src.TileShaderLightSweep import LightSweepShader
from src.TileShaderPanZoom import PanZoomShader
from src.TileShaderShockwave import ShockwaveShader
from src.TileShaderWaterDrop import WaterDropShader
from src.TileShaders import TileShader

# The order shaders run in when a tile gets several: the view first (pan and
# zoom), then the picture's look, then distortions, and the light on top.
TILE_SHADERS: Dict[str, Type[TileShader]] = {
    cls.NAME: cls for cls in (PanZoomShader, DevelopShader, HueRotateShader, WaterDropShader,
                              ShockwaveShader, LightSweepShader)
}
