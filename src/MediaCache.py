import json
import os
import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


def cache_key(path: str) -> str:
    """The absolute path with forward slashes, like every media path in the app."""
    return os.path.abspath(path).replace("\\", "/")


class MediaCache:
    """
    Persistent cache for media dimensions (width, height) to avoid
    expensive file loading during startup, and how many times each file has
    been shown. Keyed by absolute path with forward slashes; each entry is
    saved as [width, height, uses].

    Uses are added at startup from the media history (MediaHistory.fold_into_cache):
    one each time a tile showed the file.
    """

    def __init__(self, cache_file: str):
        self.cache_file = cache_file
        self._cache: dict[str, Tuple[int, int]] = {}
        self._uses: dict[str, int] = {}
        self._load_cache()

    def _load_cache(self):
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, 'r', encoding='utf-8') as f:
                    entries = json.load(f)
                cache, uses = {}, {}
                for key, value in entries.items():
                    # Older caches have backslashed Windows paths, and no use count: convert them
                    key = key.replace("\\", "/")
                    cache[key] = (int(value[0]), int(value[1]))
                    if len(value) > 2 and int(value[2]) > 0:
                        uses[key] = int(value[2])
                self._cache, self._uses = cache, uses
                logger.debug("Loaded media cache from %s", self.cache_file)
            except (json.JSONDecodeError, OSError, AttributeError, TypeError, ValueError, IndexError) as e:
                logger.warning("Failed to load media cache %s: %s. Starting with empty cache.", self.cache_file, e)
                self._cache, self._uses = {}, {}
        else:
            self._cache, self._uses = {}, {}

    def save_cache(self) -> bool:
        """Write the cache to its file. False if it couldn't be (logged)."""
        try:
            # Ensure directory exists
            os.makedirs(os.path.dirname(self.cache_file), exist_ok=True)
            entries = {key: [w, h, self._uses.get(key, 0)] for key, (w, h) in self._cache.items()}
            # Written beside it, then swapped in: quitting or crashing halfway never leaves half a cache
            temp_file = self.cache_file + ".tmp"
            with open(temp_file, 'w', encoding='utf-8', newline='\n') as f:
                json.dump(entries, f, indent=4)
            os.replace(temp_file, self.cache_file)
            logger.debug("Saved media cache to %s", self.cache_file)
            return True
        except OSError as e:
            logger.error("Failed to save media cache %s: %s", self.cache_file, e)
            return False

    def get_dimensions(self, path: str) -> Optional[Tuple[int, int]]:
        """Returns (width, height) if found in cache, else None."""
        return self._cache.get(cache_key(path))

    def add_dimensions(self, path: str, width: int, height: int):
        """Adds dimensions to the cache and persists it."""
        self._cache[cache_key(path)] = (width, height)

    def uses(self, path: str) -> int:
        """How many times the file has been shown."""
        return self._uses.get(cache_key(path), 0)

    def add_use(self, path: str) -> bool:
        """
        Count one more showing of a file in the cache. Others (procedural tiles
        like maze:0, files never scanned) aren't counted: returns False.
        """
        if "/" not in path.replace("\\", "/"):
            return False  # not a file: cache_key would make it a path in the current folder
        key = cache_key(path)
        if key not in self._cache:
            return False
        self._uses[key] = self._uses.get(key, 0) + 1
        return True

    def clear(self):
        """Clears the cache."""
        self._cache, self._uses = {}, {}
        if os.path.exists(self.cache_file):
            os.remove(self.cache_file)
        logger.info("Media cache cleared.")
