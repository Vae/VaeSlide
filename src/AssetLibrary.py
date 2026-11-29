"""
Collects the MetaTiles every strip picks from: each assets.json source,
scanned by its tile type's scanner, then the procedural types that need no
folder (e.g. mazes).

This lives apart from AssetScanner.py because the tile modules import
AssetScanner, so AssetScanner can't import the tile registry back.
"""

import logging
import os
from typing import Iterable, List, Optional

from src.AssetScanner import AssetSource
from src.MediaCache import MediaCache
from src.Tile import MetaTile
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)

DEFAULT_MEDIA_CACHE_PATH = os.path.join(os.path.dirname(__file__), "..", ".media_cache.json")


def load_meta_tiles(sources: Iterable[AssetSource], media_cache: MediaCache) -> List[MetaTile]:
    """
    The MetaTiles of every source in order, then those of every procedural
    tile type. A file already added by an earlier source of the same type
    (overlapping folders) is skipped, so it isn't picked twice as often.
    """
    meta_tiles: List[MetaTile] = []
    for source in sources:
        _add(meta_tiles, media_cache, source.type, source.path, source.depth)
    for tile_type, cls in TILE_TYPES.items():
        if cls.SCANNER is not None and not cls.SCANNER.NEEDS_PATH:
            _add(meta_tiles, media_cache, tile_type)
    return meta_tiles


def _add(meta_tiles: List[MetaTile], media_cache: MediaCache, tile_type: str,
         path: Optional[str] = None, depth: Optional[int] = 0) -> None:
    """Append the MetaTiles of one tile type, scanning `path` if that type needs a folder."""
    cls = TILE_TYPES.get(tile_type)
    if cls is None or cls.SCANNER is None:
        logger.error("Unknown tile type %r (known: %s); skipping %s.", tile_type, list(TILE_TYPES), path)
        return
    new_tiles = cls.SCANNER().scan(media_cache, path, depth)
    if cls.SCANNER.NEEDS_PATH:
        known = {(m.type, os.path.normcase(m.resource_filename)) for m in meta_tiles}
        unique = [m for m in new_tiles if (m.type, os.path.normcase(m.resource_filename)) not in known]
        if len(unique) < len(new_tiles):
            logger.info("%d %s files in %s were already loaded from another source; skipped.",
                        len(new_tiles) - len(unique), tile_type, path)
        new_tiles = unique
    meta_tiles.extend(new_tiles)
