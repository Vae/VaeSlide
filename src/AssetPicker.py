"""
AssetPicker: decides which asset a strip shows next.

Each strip has its own picker, so each layer has independent odds. The
MetaTiles themselves are shared between strips and never modified; the
picker keeps its own current weight for each one.

Weights carry over between runs: a file's starting weight is its
MetaTile.weight times "weight per use" for each time it was shown before
(MetaTile.uses, from .media_cache.json), counted from the least-shown file in
the pool. Counting from there keeps weights from shrinking to 0 as the counts
grow, and only the differences matter to the odds.
"""

import bisect
import logging
import math
import random
from typing import Dict, Iterable, List, Optional, Tuple

from src.Settings import Settings, get_settings
from src.Tile import MetaTile, Tile
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)

AspectKey = Tuple[int, int]


def weight_per_use() -> float:
    """The "weight per use" setting: more than 0 and up to 1, or the default."""
    factor = get_settings().get_number("weight per use", float)
    if 0 < factor <= 1:
        return factor
    default = Settings.DEFAULTS["weight per use"]
    logger.warning('Setting "weight per use" must be more than 0 and at most 1, got %r. Using %r.', factor, default)
    return default


def starting_weights(assets: List[MetaTile]) -> Dict[MetaTile, float]:
    """Each asset's MetaTile.weight, times "weight per use" per showing more than the least-shown file's."""
    floor = min((mt.uses for mt in assets if mt.uses is not None), default=0)
    factor = weight_per_use()
    return {mt: float(mt.weight) * (1.0 if mt.uses is None else factor ** (mt.uses - floor)) for mt in assets}


def aspect_key(meta_tile: MetaTile) -> Optional[AspectKey]:
    """Exact aspect ratio as a reduced (w, h) fraction, e.g. 1920x1080 -> (16, 9)."""
    try:
        w, h = int(meta_tile.width), int(meta_tile.height)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    g = math.gcd(w, h)
    return w // g, h // g


def log_aspect(meta_tile: MetaTile) -> Optional[float]:
    """log(width / height), or None for an invalid size. Equal ratios give exactly equal values."""
    key = aspect_key(meta_tile)
    return None if key is None else math.log(key[0] / key[1])


class AssetPicker:
    """
    Weighted random choice of assets, where every pick halves the picked
    asset's weight so recent assets are less likely to come up again.

    Each tile type (looked up in TILE_TYPES) can also veto its assets with
    can_select() (e.g. the video cap) and scale their odds with
    selection_weight_multiplier() (e.g. fewer videos when many are loaded).
    """

    def __init__(self, assets: Iterable[MetaTile] = ()):
        self._assets: List[MetaTile] = []
        self._weights: Dict[MetaTile, float] = {}
        # Every asset with a valid size, sorted by log aspect ratio, for alternatives()
        self._by_aspect: List[Tuple[float, MetaTile]] = []
        self._aspects: List[float] = []
        self.set_assets(assets)

    def set_assets(self, assets: Iterable[MetaTile]) -> None:
        """Replace the pool; every asset starts at its MetaTile.weight, lowered by its past uses."""
        self._assets = list(assets)
        self._weights = starting_weights(self._assets)
        aspects = ((log_aspect(mt), mt) for mt in self._assets)
        self._by_aspect = sorted(((a, mt) for a, mt in aspects if a is not None), key=lambda pair: pair[0])
        self._aspects = [a for a, _ in self._by_aspect]

    def __bool__(self) -> bool:
        return bool(self._assets)

    def weight(self, meta_tile: MetaTile) -> float:
        """Current weight of an asset in this picker (0 if it isn't in the pool)."""
        return self._weights.get(meta_tile, 0.0)

    def disable(self, meta_tile: MetaTile) -> None:
        """Stop picking an asset, e.g. after it failed to load. Only a uniform fallback can still pick it."""
        if meta_tile in self._weights:
            self._weights[meta_tile] = 0.0

    def peek(self, types: Iterable[str], rng: Optional[random.Random] = None) -> Optional[MetaTile]:
        """
        A weighted random asset of one of `types`, for a tile to show inside
        itself (a 3D maze's start image). Unlike pick(), it changes no weights.
        None if the pool has none with a weight above 0.
        """
        wanted = set(types)
        candidates = [mt for mt in self._assets if mt.type in wanted and self.weight(mt) > 0]
        if not candidates:
            return None
        return (rng or random).choices(candidates, weights=[self.weight(mt) for mt in candidates])[0]

    def alternatives(self, meta_tile: MetaTile, tolerance: float = 0.0) -> List[MetaTile]:
        """
        Other assets (a different file) for an in-place swap: those whose
        aspect ratio is within `tolerance` of this one's, as a fraction (0.1:
        up to 10% wider or narrower at the same height). 0 = exactly the same.
        """
        aspect = log_aspect(meta_tile)
        if aspect is None:
            return []
        reach = math.log1p(max(0.0, tolerance)) + 1e-9
        lo = bisect.bisect_left(self._aspects, aspect - reach)
        hi = bisect.bisect_right(self._aspects, aspect + reach)
        return [
            mt for _, mt in self._by_aspect[lo:hi]
            if mt is not meta_tile and mt.resource_filename != meta_tile.resource_filename
        ]

    def pick(self, candidates: Optional[List[MetaTile]] = None,
             replacing: Optional[Tile] = None) -> Optional[MetaTile]:
        """
        Weighted random pick from `candidates` (default: the whole pool).
        Returns None if every candidate's tile type is unavailable right now
        (e.g. the video cap is reached). `replacing` is the tile a swap will
        remove, so it doesn't count toward caps.
        """
        candidates = self._assets if candidates is None else candidates
        types = {mt.type for mt in candidates}

        # Hard limits first: drop types that can't be selected right now.
        # Types missing from TILE_TYPES aren't filtered.
        blocked = {t for t in types if t in TILE_TYPES and not TILE_TYPES[t].can_select(replacing)}
        candidates = [mt for mt in candidates if mt.type not in blocked]
        if not candidates:
            return None

        # Each tile type can scale its assets' odds from live state
        multipliers = {t: TILE_TYPES[t].selection_weight_multiplier() for t in types - blocked if t in TILE_TYPES}
        weights = [self.weight(mt) * multipliers.get(mt.type, 1.0) for mt in candidates]
        if sum(weights) > 0:
            mt = random.choices(candidates, weights=weights, k=1)[0]
        else:
            # All weights are 0: failed loads, float underflow after a long run
            # of halving, or a 0 multiplier. random.choices would raise, so pick uniformly.
            mt = random.choice(candidates)
        if mt in self._weights:
            self._weights[mt] /= 2
        return mt
