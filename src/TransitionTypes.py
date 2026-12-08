"""
Registry of transition types, the way TileTypes.py is for tiles.

Each transition lives in its own Transition<Name>.py module. To add one, add
its class to the tuple below; it then becomes selectable in settings.json
under "tile transition" -> "type". Transitions.py reads this registry through
transition_types().
"""

from typing import Dict, Type

from src.TransitionBlocks import BlocksTransition
from src.TransitionChannelChange import ChannelChangeTransition
from src.TransitionFade import FadeTransition
from src.TransitionMask import MaskTransition
from src.Transitions import Transition
from src.TransitionSpin import SpinTransition
from src.TransitionStarSwipe import StarSwipeTransition
from src.TransitionWetPlate import WetPlateTransition
from src.TransitionZoom import ZoomTransition

TRANSITIONS: Dict[str, Type[Transition]] = {
    cls.NAME: cls for cls in (FadeTransition, StarSwipeTransition, ZoomTransition, SpinTransition, MaskTransition,
                BlocksTransition, WetPlateTransition, ChannelChangeTransition)
}
