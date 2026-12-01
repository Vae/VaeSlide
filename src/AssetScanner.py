import json
import logging
import os
from typing import Iterable, List, NamedTuple, Optional

from src.AppPaths import app_file
from src.MediaCache import MediaCache
from src.Settings import get_settings
from src.Tile import MetaTile

logger = logging.getLogger(__name__)

DEFAULT_ASSETS_PATH = app_file("assets.json")

_TOP_LEVEL_KEYS = {"sources", "recursive"}  # everything assets.json may contain


class AssetSource(NamedTuple):
    """One folder from assets.json."""
    type: str
    path: str
    depth: Optional[int] = 0  # levels of subfolders to scan: 0 = just the folder, None = all
    pool: Optional[str] = None  # named pool for layers with the same "pool"; None = only layers without one


class AssetScanner:
    """
    Builds the MetaTiles for one tile type, usually by scanning a folder.

    Each Tile subclass names its scanner in its SCANNER attribute.
    """

    # False for procedural types (e.g. mazes) that create entries from
    # settings alone; they are added once at startup without a folder.
    NEEDS_PATH = True

    def scan(self, media_cache: MediaCache, path: Optional[str], depth: Optional[int] = 0) -> List[MetaTile]:
        """MetaTiles for the files in `path`, including `depth` levels of subfolders (None = all)."""
        raise NotImplementedError("Subclasses must implement scan().")


def _same_or_inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def list_media_files(path: str, extensions: Iterable[str], depth: Optional[int] = 0) -> List[str]:
    """
    Files in `path` with one of `extensions` (lower case, with the dot), as
    forward-slash paths in a stable order: each folder's files sorted, then
    its subfolders in sorted order, down to `depth` levels (0 = only `path`,
    None = no limit).

    Subfolders starting with "." (.thumbnails, .git) are skipped, and so is the
    "archive directory" setting, so files archived with a middle click don't
    come back on the next start.
    """
    extensions = set(extensions)
    archive = get_settings().get("archive directory")
    root_level = os.path.abspath(path).rstrip(os.sep).count(os.sep)
    found = []
    for folder, subfolders, files in os.walk(path):  # doesn't follow symlinks, so no loops
        level = os.path.abspath(folder).rstrip(os.sep).count(os.sep) - root_level
        if depth is not None and level >= depth:
            subfolders.clear()
        else:
            subfolders[:] = sorted(
                d for d in subfolders
                if not d.startswith(".") and not (archive and _same_or_inside(os.path.join(folder, d), archive)))
        found.extend(os.path.join(folder, f).replace("\\", "/")
                     for f in sorted(files) if os.path.splitext(f)[1].lower() in extensions)
    return found


def describe_depth(depth: Optional[int]) -> str:
    """How a scan's depth reads in log messages."""
    if depth == 0:
        return ""
    return " and all subfolders" if depth is None else f" and {depth} level(s) of subfolders"


def _parse_recursive(value: object, where: str) -> Optional[int]:
    """assets.json "recursive" -> depth: false = 0, true = None (no limit), n >= 0 = n levels."""
    if isinstance(value, bool):
        return None if value else 0
    if isinstance(value, int) and value >= 0:
        return value
    logger.error("assets.json %s: \"recursive\" must be true, false or a number of levels >= 0, got %r. "
                 "Using false.", where, value)
    return 0


def _parse_pool(value: object, where: str) -> Optional[str]:
    """assets.json "pool": a non-empty name, or None when absent or invalid."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    logger.error("assets.json %s: \"pool\" must be a non-empty name, got %r. "
                 "Using no pool (only layers without a \"pool\" show it).", where, value)
    return None


def read_asset_sources(assets_path: str = DEFAULT_ASSETS_PATH) -> List[AssetSource]:
    """
    Read the asset folders from assets.json.

    Format:
        {"recursive": false,
         "sources": [{"type": "image", "path": "C:/pics", "recursive": true, "pool": "back"}, ...]}
    "recursive" scans subfolders too: true for all of them, a number for that
    many levels, false (the default) for just the folder. The top-level value
    is the default for sources that don't set their own. "pool" puts the
    source's files in a named pool, shown by the layers in settings.json with
    the same "pool" (see AssetLibrary.py). Paths starting with
    "#" are disabled. Folders that don't exist are skipped, and unknown
    top-level keys are reported.
    """
    try:
        with open(assets_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        # The usual first run after cloning (or unpacking a build)
        folder = os.path.dirname(os.path.abspath(assets_path))
        logger.warning("No assets.json in %s, so only mazes and 3D pipes will be shown. To show your "
                       "pictures and videos, copy assets.example.json in that folder to assets.json "
                       "and list your folders in it (see \"Point it at your pictures\" in README.md).",
                       folder)
        return []
    except (OSError, json.JSONDecodeError) as e:
        logger.error("Could not load %s: %s", os.path.abspath(assets_path), e)
        return []
    if not isinstance(data, dict):
        logger.error("%s must contain a JSON object.", os.path.abspath(assets_path))
        return []

    unknown = sorted(set(data) - _TOP_LEVEL_KEYS)
    if unknown:
        logger.warning("Ignoring unknown key(s) in %s: %s (expected %s).", os.path.abspath(assets_path),
                       ", ".join(unknown), " and ".join(f"\"{k}\"" for k in sorted(_TOP_LEVEL_KEYS)))
    default_depth = _parse_recursive(data.get("recursive", False), "top level")
    entries = data.get("sources", [])
    if not isinstance(entries, list):
        logger.error("%s: \"sources\" must be a list, got %r.", os.path.abspath(assets_path), entries)
        return []
    raw: List[tuple] = []
    for entry in entries:
        if isinstance(entry, dict):
            depth = (_parse_recursive(entry["recursive"], f"source {entry.get('path')!r}")
                     if "recursive" in entry else default_depth)
            pool = _parse_pool(entry.get("pool"), f"source {entry.get('path')!r}")
            raw.append((entry.get("type"), entry.get("path"), depth, pool))
        else:
            logger.error("Skipping invalid assets.json source %r (expected {\"type\", \"path\"}).", entry)
    sources = []
    for tile_type, path, depth, pool in raw:
        if not isinstance(tile_type, str) or not isinstance(path, str):
            logger.error("Skipping invalid assets.json source: type %r, path %r.", tile_type, path)
            continue
        if path.startswith("#"):
            continue  # disabled
        if not os.path.isdir(path):
            logger.warning("Skipping %s folder that doesn't exist: %s", tile_type, path)
            continue
        sources.append(AssetSource(tile_type, path.replace("\\", "/"), depth, pool))
    return sources
