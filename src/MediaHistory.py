"""
The media history: every asset shown, one per line in .media_history.txt (in
AppPaths.app_dir()), oldest first. Meant for working out selection weights
from what has been shown.

An asset is recorded each time a tile shows it: once its tile is on screen
with its picture loaded (HorizontalStrip.scroll), or becomes single mode's tile
(SingleScene). A tile that scrolls off and comes back is a new tile, so it's
recorded again. Lines are file paths (forward slashes), or names like maze:0
for the procedural tiles.
"""

import logging

from src.AppPaths import app_file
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
