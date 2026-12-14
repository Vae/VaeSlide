"""
Collects the MetaTiles the strips pick from, grouped into pools.

Each assets.json source is scanned by its tile type's scanner. A source with
a "pool" name goes into that pool; a layer in settings.json whose "pool"
names it (one name or a list) shows only those pools. A layer without a
"pool" shows every asset, pooled or not. The procedural types (e.g. mazes), which have no source, are
in every pool.

Each file gets one MetaTile, even when sources in different pools both
cover it, so the full list doesn't hold it twice. Within one pool (or among
the sources without a pool), a file covered by two overlapping sources is
added once, so it isn't picked twice as often.

This lives apart from AssetScanner.py because the tile modules import
AssetScanner, so AssetScanner can't import the tile registry back.
"""

import logging
import os
from dataclasses import dataclass, field, replace
from typing import Collection, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from src.AppPaths import app_file
from src.AssetScanner import AssetSource
from src.MediaCache import MediaCache
from src.Tile import MetaTile
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)

DEFAULT_MEDIA_CACHE_PATH = app_file(".media_cache.json")


@dataclass
class AssetPools:
    """Every asset, and the named pools of them."""
    all: List[MetaTile] = field(default_factory=list)  # every asset, each file once
    pools: Dict[str, List[MetaTile]] = field(default_factory=dict)  # pool name -> its assets
    procedural: List[MetaTile] = field(default_factory=list)  # in `all` and in every pool

    def content_for(self, pools: Optional[Sequence[str]]) -> List[MetaTile]:
        """
        The assets a layer's tiles may show inside themselves (TileContext.pool,
        e.g. a 3D maze's start image): its pools' assets, whatever its "types".
        When those pools hold only procedural tiles (e.g. a pool no source has),
        every asset, so there are files to show.
        """
        assets = self.for_layer(pools)
        procedural = {id(mt) for mt in self.procedural}
        if all(id(mt) in procedural for mt in assets):
            return self.all
        return assets

    def for_layer(self, pools: Optional[Sequence[str]],
                  types: Optional[Collection[str]] = None) -> List[MetaTile]:
        """
        The assets a layer with these "pool" and "types" settings picks from:
        everything for no pools, otherwise those pools combined (an unknown
        pool has only the procedural tiles), then only the given tile types,
        if any. An asset in several of the pools is listed once, so it keeps
        its normal odds.
        """
        if pools is None:
            assets = self.all
        elif len(pools) == 1:
            assets = self.pools.get(pools[0], self.procedural)
        else:
            combined: Dict[int, MetaTile] = {}  # by identity, in order
            for name in pools:
                for meta_tile in self.pools.get(name, self.procedural):
                    combined.setdefault(id(meta_tile), meta_tile)
            assets = list(combined.values())
        if types is None:
            return assets
        allowed = set(types)
        return [m for m in assets if m.type in allowed]


def with_uses(pools: AssetPools, media_cache: MediaCache) -> AssetPools:
    """
    The same pools, with each file's MetaTile.uses read from the media cache
    (0 if it isn't there), for the pickers' starting weights. Call once the
    media history has been counted into the cache. Files keep one MetaTile
    each, shared by every pool; procedural tiles are left untracked.
    """
    procedural = {id(mt) for mt in pools.procedural}
    updated: Dict[int, MetaTile] = {}

    def tracked(meta_tile: MetaTile) -> MetaTile:
        if id(meta_tile) in procedural:
            return meta_tile
        if id(meta_tile) not in updated:
            updated[id(meta_tile)] = replace(meta_tile, uses=media_cache.uses(meta_tile.resource_filename))
        return updated[id(meta_tile)]

    result = AssetPools(all=[tracked(mt) for mt in pools.all],
                        pools={name: [tracked(mt) for mt in assets] for name, assets in pools.pools.items()},
                        procedural=list(pools.procedural))
    shown = [mt.uses for mt in updated.values() if mt.uses]
    logger.info("Weights from past showings: %d of %d files shown before, %d times in all, at most %d.",
                len(shown), len(updated), sum(shown), max(shown, default=0))
    return result


FileKey = Tuple[str, str]  # (tile type, normalized path)


def load_asset_pools(sources: Iterable[AssetSource], media_cache: MediaCache) -> AssetPools:
    """Scan every source in order, then add the procedural tile types to every pool."""
    result = AssetPools()
    by_file: Dict[FileKey, MetaTile] = {}  # the one MetaTile of each file
    in_pool: Dict[Optional[str], Set[FileKey]] = {}  # files already in each pool (None = no pool)

    for source in sources:
        cls = TILE_TYPES.get(source.type)
        if cls is None or cls.SCANNER is None:
            logger.error("Unknown tile type %r (known: %s); skipping %s.",
                         source.type, list(TILE_TYPES), source.path)
            continue
        scanned = cls.SCANNER().scan(media_cache, source.path, source.depth)
        target = result.pools.setdefault(source.pool, []) if source.pool is not None else None
        if not cls.SCANNER.NEEDS_PATH:  # a procedural type listed as a source: no files to compare
            result.all.extend(scanned)
            if target is not None:
                target.extend(scanned)
            continue

        seen = in_pool.setdefault(source.pool, set())
        skipped = 0
        for meta_tile in scanned:
            key = (meta_tile.type, os.path.normcase(meta_tile.resource_filename))
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            shared = by_file.get(key)
            if shared is None:
                by_file[key] = shared = meta_tile
                result.all.append(meta_tile)
            if target is not None:
                target.append(shared)
        if skipped:
            logger.info("%d %s files in %s were already loaded from another source%s; skipped.",
                        skipped, source.type, source.path,
                        f" in pool {source.pool!r}" if source.pool is not None else "")

    for cls in TILE_TYPES.values():
        if cls.SCANNER is not None and not cls.SCANNER.NEEDS_PATH:
            result.procedural.extend(cls.SCANNER().scan(media_cache, None, 0))
    result.all.extend(result.procedural)
    for pool in result.pools.values():
        pool.extend(result.procedural)

    for name, pool in result.pools.items():
        logger.info("Pool %r: %d assets.", name, len(pool))
    return result
