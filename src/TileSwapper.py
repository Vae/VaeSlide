"""
TileSwapper: decides when an on-screen tile swaps to another asset, and
puts the replacement in place once it has loaded.
"""

import logging
import random
from typing import Callable, Dict, List, Optional, Set, Tuple

from src import Transitions
from src.AssetPicker import AssetPicker
from src.Tile import MetaTile, Tile
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)

# Makes a new tile for an asset at an x position (the strip's create function)
CreateTile = Callable[[MetaTile, float], Optional[Tile]]


class TileSwapper:
    """
    Swaps tiles in place for a different asset with a similar aspect ratio:
    within `aspect_tolerance` (0 = exactly the same). The new tile takes the
    old one's place; when its width differs, the strip moves the
    neighbouring tiles to make room (see HorizontalStrip).

    A tile swaps once it has been on screen for a random time drawn from
    `swap_seconds` (per tile type, via Tile.swap_seconds), it is at least
    `edge_margin` px from both screen edges, and Tile.can_swap() allows it.
    The replacement loads in the background; the old tile stays until the
    replacement is ready, so the slot never flashes blank.

    Each swap hands the replacement the old tile's history with the old asset
    added, keeping the last `history` assets. roll_back() swaps a tile to the
    last asset in its history, which the replacement doesn't keep.
    """

    def __init__(self, picker: AssetPicker, create_tile: CreateTile,
                 swap_seconds: tuple[float, float], edge_margin: float, aspect_tolerance: float = 0.0,
                 history: int = 0):
        self._picker = picker
        self._create_tile = create_tile
        self._swap_seconds = swap_seconds
        self._edge_margin = edge_margin
        self._aspect_tolerance = aspect_tolerance
        # Swaps waiting for the replacement's asset to load: old tile -> new tile
        self.pending: Dict[Tile, Tile] = {}
        self._history = max(0, history)
        self._rollbacks: Set[int] = set()  # id() of the pending tiles that roll back

    @staticmethod
    def start_clock(tile: Tile, now: float, swap_min: float, swap_max: float) -> None:
        """Start the tile's swap clock with a fresh random delay in [swap_min, swap_max]."""
        tile.visible_since = now
        tile.swap_after = random.uniform(max(0.0, swap_min), swap_max)

    def update(self, tiles: List[Tile], screen_width: float, now: float) -> List[Tuple[Tile, Tile]]:
        """
        Once per frame. `tiles` is the strip's list; finished swaps replace
        entries in it in place, at the old tile's x, and are returned as
        (old, new) pairs.
        """
        swapped = self._complete_pending(tiles, now)
        for tile in tiles:
            if tile not in self.pending and self._is_due(tile, screen_width, now):
                self._request_swap(tile)
        return swapped

    def swap_now(self, tile: Tile, now: float) -> bool:
        """
        Swap `tile` as soon as a replacement has loaded, whatever its clock,
        position or can_swap() say (e.g. the user asked for it). False if no
        other asset has a close enough aspect ratio.
        """
        if tile in self.pending:
            return True  # already on its way
        swap_min, swap_max = tile.swap_seconds(self._swap_seconds)
        if swap_max > 0:
            self.start_clock(tile, now, swap_min, swap_max)
        self._request_swap(tile)
        return tile in self.pending

    def roll_back(self, tile: Tile) -> bool:
        """
        Swap `tile` back to the last asset in its history, as soon as that has
        loaded. Pressed again before then, it goes one further back. False
        (and logged) if there's nothing to go back to, or its type can't be
        loaded now (e.g. the video cap).
        """
        pending = self.pending.get(tile)
        base = pending if pending is not None and id(pending) in self._rollbacks else tile
        if not base.history:
            logger.info("Tile %s has no earlier asset to roll back to.", tile.meta_tile.resource_filename)
            return False
        meta_tile = base.history[-1]
        cls = TILE_TYPES.get(meta_tile.type)
        if cls is not None and not cls.can_select(replacing=tile):
            logger.info("Can't roll back to %s now: no more %s tiles may be loaded.",
                        meta_tile.resource_filename, meta_tile.type)
            return False
        new_tile = self._create_tile(meta_tile, tile.x)
        if new_tile is None:
            return False
        Transitions.plan(new_tile, new_tile.width, new_tile.height)
        new_tile.history = base.history[:-1]
        self._drop(tile)  # a swap on its way, or a rollback this one goes past
        self.pending[tile] = new_tile
        self._rollbacks.add(id(new_tile))
        logger.info("Rolling back %s to %s.", tile.meta_tile.resource_filename, meta_tile.resource_filename)
        return True

    def cancel_all(self) -> None:
        """Drop every pending replacement (e.g. after a resize or when the strip is cleared)."""
        for old_tile in list(self.pending):
            self._drop(old_tile)

    def _drop(self, old_tile: Tile) -> None:
        """Forget old_tile's pending replacement, if any, and discard it."""
        new_tile = self.pending.pop(old_tile, None)
        if new_tile is not None:
            self._rollbacks.discard(id(new_tile))
            Transitions.release(new_tile)

    def _history_after(self, old_tile: Tile) -> List[MetaTile]:
        """The history a tile replacing old_tile gets: old's, with its asset added, the last `history` kept."""
        if self._history <= 0:
            return []
        return [*old_tile.history, old_tile.meta_tile][-self._history:]

    # ------------------------------------------------------------------
    def _is_due(self, tile: Tile, screen_width: float, now: float) -> bool:
        """Advance the tile's swap clock; True if it should swap now."""
        # Per tile type: videos use "tile video" -> "tile swap seconds"
        swap_min, swap_max = tile.swap_seconds(self._swap_seconds)
        if swap_max <= 0:
            return False
        if tile.right <= 0 or tile.x >= screen_width:
            tile.visible_since = None  # off screen: restart the clock when it comes back
            return False
        if tile.visible_since is None or tile.swap_after is None:
            self.start_clock(tile, now, swap_min, swap_max)
            return False
        if now - tile.visible_since < tile.swap_after:
            return False
        # Don't swap tiles that are near or past an edge. The clock keeps
        # running, so an entering tile swaps once it is far enough in.
        if tile.x < self._edge_margin or tile.right > screen_width - self._edge_margin:
            return False
        # e.g. videos must finish a full playthrough first; the clock keeps
        # running so the swap happens as soon as the video finishes
        if not tile.can_swap():
            return False
        # Restart the clock either way, so a tile with no match isn't re-checked every frame
        self.start_clock(tile, now, swap_min, swap_max)
        return True

    def _request_swap(self, tile: Tile) -> None:
        candidates = self._picker.alternatives(tile.meta_tile, self._aspect_tolerance)
        if not candidates:
            return  # no other asset has a close enough aspect ratio: keep the tile
        new_meta = self._picker.pick(candidates, replacing=tile)
        if new_meta is None:
            return
        new_tile = self._create_tile(new_meta, tile.x)
        if new_tile is not None:
            Transitions.plan(new_tile, new_tile.width, new_tile.height)
            new_tile.history = self._history_after(tile)
            self.pending[tile] = new_tile

    def _complete_pending(self, tiles: List[Tile], now: float) -> List[Tuple[Tile, Tile]]:
        """Put replacement tiles in place once their assets have loaded, starting a transition."""
        swapped: List[Tuple[Tile, Tile]] = []
        if not self.pending:
            return swapped
        index_of = {id(t): i for i, t in enumerate(tiles)}
        for old_tile, new_tile in list(self.pending.items()):
            i = index_of.get(id(old_tile))
            if i is None or new_tile.load_failed:
                # Old tile was culled before the replacement loaded, or the load failed
                if new_tile.load_failed:
                    self._picker.disable(new_tile.meta_tile)
                    # e.g. archived since: rolling back again goes past it
                    old_tile.history = [m for m in old_tile.history if m is not new_tile.meta_tile]
                self._drop(old_tile)
                continue
            if not new_tile.is_ready():
                continue
            new_tile.x = old_tile.x  # the old tile kept scrolling while we waited
            new_tile.visible_since = None  # next frame starts its clock with a fresh random delay
            # The new tile takes the slot now; the old one stays alive until the transition ends
            Transitions.begin(new_tile, old_tile, now)
            tiles[i] = new_tile
            del self.pending[old_tile]
            self._rollbacks.discard(id(new_tile))
            swapped.append((old_tile, new_tile))
            logger.debug("Swapped tile %s -> %s",
                         old_tile.meta_tile.resource_filename, new_tile.meta_tile.resource_filename)
        return swapped
