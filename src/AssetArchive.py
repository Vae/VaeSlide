"""
Archiving assets: a middle click on a tile moves its file into the
"archive directory" from settings.json, so it stops showing up.
list_media_files skips that folder when scanning.
"""

import logging
import os
import shutil
from pathlib import Path
from typing import Optional

from src.Tile import Tile

logger = logging.getLogger(__name__)


def archive_file(filename: str, archive_dir: str) -> bool:
    """Move `filename` into `archive_dir`, creating the folder if needed. Logs and returns False on failure."""
    try:
        # Without this, moving into a missing directory would rename the file instead
        os.makedirs(archive_dir, exist_ok=True)
        shutil.move(filename, archive_dir)
    except (OSError, shutil.Error) as e:
        logger.error("Failed to archive %s to %s: %s", filename, archive_dir, e)
        return False
    logger.info("Archived asset: %s -> %s", filename, archive_dir)
    return True


def archive_tile(tile: Tile, archive_dir: Optional[str]) -> bool:
    """Archive the tile's file into `archive_dir`. Logs why not and returns False when it can't."""
    filename = tile.meta_tile.resource_filename
    if not Path(filename).is_file():
        # e.g. procedural maze tiles have no file
        logger.info("Tile %s has no file to archive.", filename)
        return False
    if not archive_dir:
        logger.warning("Cannot archive %s: no \"archive directory\" set in settings.json.", filename)
        return False
    return archive_file(filename, archive_dir)
