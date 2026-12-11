"""
The media history: every asset shown since the app last started, one per line
in .media_history.txt (in AppPaths.app_dir()), oldest first. A journal for the
use counts in the media cache, which keep the totals.

An asset is recorded each time a tile shows it: once its tile is on screen
with its picture loaded (HorizontalStrip.scroll), or becomes single mode's tile
(SingleScene). A tile that scrolls off and comes back is a new tile, so it's
recorded again. Lines are file paths (forward slashes), or names like maze:0
for the procedural tiles.

At startup, once the assets are loaded, main() calls fold_into_cache(): every
line naming a file in the media cache adds one to that file's uses, the cache
is saved, and the history is emptied. So each use is counted once, at the next
start, and the running app doesn't touch the counts.
"""

import logging
import os

from src.AppPaths import app_file
from src.MediaCache import MediaCache
from src.Stopwatch import timed
from src.Tile import MetaTile

logger = logging.getLogger(__name__)

DEFAULT_MEDIA_HISTORY_PATH = app_file(".media_history.txt")


class MediaHistory:
    """Appends each shown asset to a text file. main() makes one; without one (as in tests), nothing is recorded."""

    def __init__(self, path: str = DEFAULT_MEDIA_HISTORY_PATH):
        self.path = path
        self._failed = False

    def record(self, meta_tile: MetaTile) -> None:
        """Add a line for the asset. A failure is logged once, then recording stops."""
        if self._failed:
            return
        try:
            with timed("media history", meta_tile.resource_filename), \
                    open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(meta_tile.resource_filename + "\n")
        except OSError as e:
            self._failed = True
            logger.warning("Could not write to the media history %s, so it stops here: %s", self.path, e)


def fold_into_cache(media_cache: MediaCache, path: str = DEFAULT_MEDIA_HISTORY_PATH) -> None:
    """
    Add the history's uses to the media cache, save it, then empty the history.
    Lines that name no file in the cache (procedural tiles, files never scanned)
    are dropped with it. If the cache can't be saved, the history is kept, so
    its uses are counted next time instead.
    """
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line for line in f.read().splitlines() if line]
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Could not read the media history %s, so its uses aren't counted yet: %s", path, e)
        return
    counted = sum(media_cache.add_use(line) for line in lines)
    if not media_cache.save_cache():
        logger.warning("Kept the media history %s: its uses are counted at the next start.", path)
        return
    try:
        with open(path, "w", encoding="utf-8"):
            pass
    except OSError as e:
        # Its uses are saved; left as it is, they would be counted again at the next start
        logger.error("Could not empty the media history %s, so its uses will be counted twice: %s", path, e)
        return
    logger.info("Counted %d of %d media history lines in the media cache, then emptied the history.",
                counted, len(lines))
