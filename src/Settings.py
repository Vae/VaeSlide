import copy
import functools
import json
import logging
import os
from typing import Any, Callable, ClassVar, Optional, TypeVar

from src.AppPaths import app_file

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_SETTINGS_PATH = app_file("settings.json")


class SettingsError(Exception):
    """A setting too wrong to run with: main() logs the message and exits."""


class SettingsSection:
    """
    Read access to one level of settings: the top level, or a nested dict
    such as "tile video". Values fall back to the matching defaults.
    """

    def __init__(self, values: dict[str, Any], defaults: dict[str, Any], path: str = ""):
        self._values = values
        self._defaults = defaults
        self._path = path  # e.g. "tile video", used in log messages

    def _name(self, key: str) -> str:
        return f"{self._path}.{key}" if self._path else key

    def get(self, key: str, default: Any = None) -> Any:
        """Return a setting; `default` is used only if the key has no built-in default either."""
        return self._values.get(key, default)

    def get_number(self, key: str, cast: type = float) -> Any:
        """Return a numeric setting converted with `cast`, falling back to the default if invalid."""
        value = self._values.get(key)
        try:
            if isinstance(value, bool):
                raise TypeError("booleans are not numbers")
            return cast(value)
        except (TypeError, ValueError):
            default = self._defaults[key]
            logger.error("Setting \"%s\" must be a number, got %r. Using default %r.",
                         self._name(key), value, default)
            return cast(default)

    def get_range(self, key: str) -> tuple[float, float]:
        """
        Return a [min, max] setting as a (min, max) tuple of floats. A single
        number is accepted as [n, n]. Reversed bounds are swapped. Falls back
        to the default if the value is invalid.
        """
        value = self._values.get(key)
        parsed = _parse_range(value)
        if parsed is None:
            default = self._defaults[key]
            logger.error("Setting \"%s\" must be [min, max] numbers, got %r. Using default %r.",
                         self._name(key), value, default)
            parsed = _parse_range(default)
            assert parsed is not None, f"invalid default for {key!r}"
        return parsed

    def section(self, key: str) -> "SettingsSection":
        """A nested settings dict, e.g. settings.section("tile video")."""
        return SettingsSection(self._values.get(key, {}), self._defaults.get(key, {}), self._name(key))

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __contains__(self, key: str) -> bool:
        return key in self._values


class Settings(SettingsSection):
    """
    User settings loaded from settings.json.

    Values missing from the file fall back to DEFAULTS, so a partial or
    missing settings.json is always valid. Nested dicts (sections) are merged
    key by key, so a section only needs the keys it overrides.
    """

    DEFAULTS: ClassVar[dict[str, Any]] = {
        # "layers": the scrolling layers below. "single": one tile at a time, filling the screen ("single mode" section)
        "mode": "layers",
        # An invalid "mode", "layers", "pool" or "types" stops the app with a logged error, rather than
        # fall back to showing something else; other invalid values fall back to their defaults
        "archive on middle click": True,
        "archive directory": None,  # must be set in settings.json for archiving to work
        "global speed": 1.0,  # multiplier applied to every layer's speed
        "tile gap": -1,       # px between tiles (0 = seamless, negative = overlap)
        "wheel speed step": 0.25,  # px/frame added or removed per mouse wheel notch
        "hide cursor seconds": 8.0,  # the mouse cursor is hidden after this long without moving; 0 = never
        # [min, max] on-screen seconds before a tile swaps to an asset of a similar aspect ratio.
        # Each tile picks a random time in this range (fractions allowed); max <= 0 disables
        "tile swap seconds": [8.0, 12.0],
        "tile swap edge margin": 100,  # px; tiles closer than this to a screen edge (or off it) aren't swapped
        # How far a swapped-in asset's aspect ratio may differ from the old one's, as a fraction:
        # 0.15 = up to 15% wider or narrower at the same height. 0 = exactly the same ratio
        "tile swap aspect tolerance": 0.15,
        # Seconds a tile takes to change width when a swap makes it wider or narrower, its neighbours moving over with it
        "tile swap make room seconds": 1.5,
        # How many earlier assets each tile's place remembers, for the minus key to roll back to; 0 = none
        "tile history": 10,
        # Each time a file has been shown (its count in .media_cache.json), its starting weight is
        # multiplied by this, counted from the least-shown file in the layer: with 0.5, a file shown
        # 3 times more than another is 8 times less likely. Within a run, each pick still halves the
        # weight. More than 0 and up to 1; 1 = past showings don't matter
        "weight per use": 0.5,
        # Seconds a layer takes to slow to a stop (or speed back up) when a tile holds its
        # scroll, e.g. a long video playing through ("tile video" section). 0 = instantly
        "scroll ease seconds": 0.75,
        "asset loader threads": 2,  # worker threads that decode and scale images (minimum 1)
        # "opengl" paints through a QOpenGLWidget (needed for shaders); "raster" uses a plain
        # QWidget. OpenGL falls back to raster when no GL context can be created.
        "renderer": "opengl",
        "opengl samples": 4,  # MSAA samples for the OpenGL renderer (0 = off); QPainter antialiasing needs them
        # Frames that take longer than this many ms are logged with what they spent it on (Stopwatch.py),
        # to track down brief slowdowns. At 60 Hz a frame normally takes 16.7. 0 = off
        "slow frame ms": 40.0,
        # Parallax layers, back to front. speed is in px per frame at 60 fps (motion is
        # time-based, so it's the same at any refresh rate); overlap is a
        # fraction of screen height covered over the previous layer. An optional
        # "pool" (a name or a list of names) shows only the assets.json sources with
        # those pools (plus mazes and pipes); without one, a layer shows every asset. An optional "types"
        # list (e.g. ["image", "video"]) limits the layer to those tile types. An optional "height"
        # is the fraction of the screen height the layer takes (0.75 = 75%); layers without
        # one share the rest equally. Heights that don't fill the screen exactly are scaled to.
        "layers": [
            {"speed": 0.5, "overlap": 0.0},
            {"speed": 1.25, "overlap": 0.0},
            {"speed": 2.0, "overlap": 0.0},
        ],
        # One tile at a time on black, as large as fits (src/SingleScene.py); used when "mode" is "single".
        # The layer, scroll and swap settings don't apply; transitions, shaders and effects do.
        # A right click changes to another asset right away.
        "single mode": {
            # Show only the assets.json sources with this pool (a name or a list of names), plus
            # mazes, pipes and 3D mazes, and only these tile types ("image", "video", "2d maze", "3d pipes", "3d maze"), like a
            # layer's. None = all of them
            "pool": None,
            "types": None,
            # [min, max] seconds a tile stays between transitions; max <= 0 = until a right click.
            # A video also plays through once, and a maze or pipes tile finishes
            "seconds": [8.0, 12.0],
            "video max seconds": 300.0,  # longest to wait for a video to play through; <= 0 = no limit
        },
        # Settings for video tiles (TileVideo)
        "tile video": {
            "tile swap seconds": [8.0, 12.0],  # [min, max], like the top-level one, but for video tiles
            # Video odds are multiplied by this once per video tile currently loaded.
            # 1.0 = no effect; 0.5 = each loaded video halves the odds; 0 = one video at a time
            "weight per loaded video": 1.0,
            # Hard cap on video tiles loaded at once, across all layers
            # (includes off-screen buffer tiles and pending swaps). -1 = no limit; 0 = no videos
            "max loaded videos": -1,
            # A video at least this many seconds long stops its layer's scroll with the video in the middle
            # of the screen, until it has played through once. Negative = never stop the scroll
            "stop scroll min length": 10.0,
            # Longest a video holds the scroll, in seconds, even if it hasn't finished. <= 0 = no limit
            "stop scroll max seconds": 300.0,
        },
        # Settings for procedural maze tiles (Tile2DMaze)
        "tile 2d maze": {
            "count": 2,          # maze entries in the selection pool; 0 = no mazes
            "weight": 1.0,       # selection weight of each entry (like an image's weight)
            "maze size": [32, 18],  # [cols, rows] in cells, 2..500 each
            # "random" or one of: recursive backtracker, prim, kruskal, aldous-broder,
            # wilson, hunt and kill, binary tree, sidewinder
            "algorithm": "random",
            "speed": 120,        # generation/solving steps per second
            "wall size": 0.35,   # wall thickness as a fraction of one cell (0.05..0.9)
            "solve": True,       # animate the solution path after generating
            "hold seconds": 5,   # minimum time a finished maze is shown before it may be swapped
            "flash seconds": 3,  # after solving, flash the solution this long; no swap until it ends
        },
        # Settings for 3D pipes tiles (Tile3DPipes). These tiles never swap;
        # each one clears and starts over with new colors when a cycle is done.
        "tile 3d pipes": {
            "count": 2,              # entries in the selection pool; 0 = none
            "weight": 1.0,           # selection weight of each entry
            "grid size": [16, 10, 10],  # [x, y, z] cells (2..40 each); x:y sets the tile's shape
            "speed": 12,             # cells grown per second
            "turn chance": 0.25,     # chance per step that a pipe turns even when it could go straight
            "pipe radius": 0.18,     # pipe radius as a fraction of a cell (0.05..0.45)
            "pipes per cycle": 8,    # pipes drawn before the tile clears and starts over
            "fill": 0.35,            # ...or once this fraction of the grid is filled (0.05..1)
            "hold seconds": 3,       # finished picture stays this long before clearing
            "color mode": "per pipe",  # "per pipe" or "per cycle" (one color for the whole picture)
        },
        # Settings for 3D maze tiles (Tile3DMaze): a first-person walk through a low-resolution maze to a
        # dance floor, past pictures on the walls from the image cache (images already loaded, so nothing new is read)
        "tile 3d maze": {
            "count": 1,              # entries in the selection pool; 0 = none
            "weight": 1.0,           # selection weight of each entry
            "maze size": [12, 9],    # [cols, rows] in cells, 4..64 each
            "room size": [4, 4],     # [cols, rows] of the dance room at the goal, 2..12 each
            # "random" or one of: recursive backtracker, prim, kruskal, aldous-broder, hunt and kill,
            # binary tree, sidewinder
            "algorithm": "recursive backtracker",
            # "right hand" or "left hand" (follow a wall, into dead ends and back out), "random"
            # (explore at random), or "shortest" (straight to the room)
            "solver": "right hand",
            "aspect ratio": [4, 3],  # [width, height] of the tile
            "render height": 240,    # px rendered, then scaled up to the tile (lower = blockier)
            "fps": 30,               # frames rendered per second
            "texture size": 64,      # px across each wall, floor and ceiling texture (8..256)
            "pixelated": True,       # scale up without smoothing, for crisp big pixels
            "field of view": 66,     # horizontal, in degrees
            "speed": 2.0,            # cells walked per second
            "turn speed": 160,       # degrees turned per second at corners
            # A slightly translucent image from the layer's pool stands in front of the solver at the start,
            # for "start seconds"; then it folds down flat over "fold seconds" and the solver sets off
            "start seconds": 3.0,
            "fold seconds": 1.2,
            "start image opacity": 0.8,  # 0..1; 1 = not see-through
            "pictures": 12,          # pictures hung along the way (from the image cache; none when it's empty)
            "dance seconds": 6.0,    # time on the dance floor before the tile may be swapped
            "restart seconds": 30.0,  # a new maze starts after this long on the dance floor; 0 = never
            "dance spin": 40,        # degrees per second the camera turns while dancing
            "bpm": 124,              # beats per minute of the lights and the bounce; 0 = steady lights
        },
        # How a swapped tile changes to its new asset (src/Transitions.py; each type in src/Transition<Name>.py)
        "tile transition": {
            # "random" (a different pick each swap), "none", or one of: fade, star swipe, zoom, spin, mask, blocks, wet plate,
            # channel change
            "type": "random",
            "seconds": 1.0,      # transition length; 0 = swap instantly
            "star points": 5,    # star swipe: number of points (3..12)
            # mask: "random" or one of: noise, linear, radial, clock, blinds
            "mask shape": "random",
            "mask softness": 0.15,  # mask: width of the soft edge, 0 (hard) .. 1
            "blocks rows": 14,       # blocks: rows of blocks across the tile's height (2..40)
            "blocks seconds": 6.0,  # blocks: its own length, as stacking takes a while; 0 = use "seconds"
            # blocks: 0..1, opacity of the colour each shape is tinted (random per swap, the same for all
            # pieces of a shape); it fades away at the end. 0 = no colour
            "blocks tint": 0.35,
            "wet plate seconds": 5.0,  # wet plate: its own length, to watch it develop; 0 = use "seconds"
            "wet plate flaws": 1.0,    # wet plate: 0..1, strength of the dark margins, streaks and comets
            "channel change seconds": 1.5,  # channel change: its own length; 0 = use "seconds"
            "use shaders": True,    # false: shader transitions (mask, wet plate, channel change) use their QPainter version
        },
        # Left-clicking a tile zooms it to fill its screen (keeping its shape) over the blurred
        # layers, which ease to a stop while every other tile pauses (src/TileFocus.py).
        # Another left click zooms it back early.
        "tile focus": {
            "enabled": True,      # false: a left click only logs the tile
            "seconds": 8.0,       # how long the zoomed tile stays before zooming back
            "zoom seconds": 0.6,  # how long zooming in (and back out) takes
            "blur": 24,           # blur radius on the layers behind, in px; 0 = no blur
            "dim": 0.35,          # 0..1, how much the layers behind are darkened
            # A video at least this many seconds long stays zoomed until it has played through
            # once (if it hasn't already), not just "seconds". Negative = never wait
            "video min length": 10.0,
            "video max seconds": 300.0,  # longest a video keeps the zoom; <= 0 = no limit
            # A 3D maze stays zoomed until it's finished (solved, and danced on for its "dance seconds"),
            # for at most this long; <= 0 = no limit
            "hold max seconds": 300.0,
        },
        # GPU effects on tiles (src/TileShader*.py); only on the "opengl" renderer.
        # Each new tile rolls each enabled shader's chance; a tile can get several.
        # Each shader can be turned off with "enabled": false or "chance": 0. A tile can
        # get several; they run in this order.
        "tile shaders": {
            "enabled": True,  # master switch for every tile shader
            "pan and zoom": {
                "enabled": True,
                "chance": 0.25,  # 0..1 chance per new tile
                # The move (zoom in or out, drifting across the picture) starts once the tile's
                # centre is on screen, takes this long, and then holds its last framing
                "seconds": 20.0,
                "zoom": [1.1, 1.3],  # [min, max] closest zoom, 1..2
            },
            "develop": {
                "enabled": True,
                "chance": 0.1,  # 0..1 chance per new tile
                # The tile arrives as coarse blocks and resolves over this long, starting
                # once its centre is on screen
                "seconds": 2.0,
                "block size": 0.08,  # starting block size as a fraction of the tile's height
                "tint": True,        # also start faded and sepia, like a developing photo
            },
            "hue rotate": {
                "enabled": True,
                "chance": 0.15,  # 0..1 chance per new tile
                # [min, max] hue degrees per second, random direction; 0 = a fixed random hue shift
                "degrees per second": [15.0, 45.0],
            },
            "shockwave": {
                "enabled": True,
                "chance": 0.12,  # 0..1 chance per new tile
                "seconds": 1.2,  # how long the ring takes to cross the tile; starts once its centre is on screen
                "strength": 0.02,  # how far the ring bends the image, as a fraction of the tile's height
                "width": 0.07,     # thickness of the ring as a fraction of the tile's height
            },
            "light sweep": {
                "enabled": True,
                "chance": 0.2,   # 0..1 chance per new tile
                "seconds": 1.2,  # how long the light takes to cross the tile; starts once its centre is on screen
                "width": 0.35,   # width of the band of light as a fraction of the tile's height
                "strength": 0.35,  # 0..1, how close to white the middle of the band gets
            },
            "neon border": {
                "enabled": True,
                # 0..1 chance per new tile. The border stays when its tile swaps, and resizes with it;
                # a tile without one doesn't get one by swapping
                "chance": 0.15,
                "segments": [1, 3],    # [min, max] number of lights, 1..6, each in its own random colour
                "speed": [0.4, 0.8],   # [min, max] how fast they run, in tile heights per second
                "length": 0.15,        # length of a light as a fraction of the tile's height
                "trail": 0.85,         # 0..1, length of its fading trail; 1 = all the way to the next light
                "thickness": 0.007,    # thickness of the line as a fraction of the tile's height
                "bloom": 0.05,         # how far the glow reaches as a fraction of the tile's height
                "idle brightness": 0.15,  # 0..1, brightness of the line where no light is passing
            },
        },
        # GPU effects over the whole screen (src/GlobalEffect*.py); only on the "opengl" renderer.
        # Each enabled effect starts on its own every "interval seconds" and plays once.
        "global effects": {
            "enabled": True,  # master switch for every global effect
            "water drop": {
                "enabled": True,
                # [min, max] seconds between drops; a drop lands at a random spot on the screen
                "interval seconds": [20.0, 60.0],
                "seconds": 3.0,       # how long the ripples run
                "radius": 0.5,        # how far the ripples spread, as a fraction of the screen height
                "strength": 0.01,     # wave height (max displacement) as a fraction of the screen height
                "wavelength": 0.025,  # distance between wave crests as a fraction of the screen height
            },
        },
    }

    def __init__(self, path: str = DEFAULT_SETTINGS_PATH):
        self.path = os.path.abspath(path)
        super().__init__(copy.deepcopy(self.DEFAULTS), self.DEFAULTS)
        self.reload()

    def reload(self) -> None:
        """(Re)read the settings file, keeping defaults for missing keys."""
        self._values = copy.deepcopy(self.DEFAULTS)
        if not os.path.exists(self.path):
            logger.info("No settings file at %s, using defaults.", self.path)
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            logger.error("Could not load settings %s: %s. Using defaults.", self.path, e)
            return
        if not isinstance(data, dict):
            logger.error("Settings file %s must contain a JSON object. Using defaults.", self.path)
            return
        _merge(self._values, data)
        logger.debug("Loaded settings from %s", self.path)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_range(value: Any) -> Optional[tuple[float, float]]:
    """[min, max] or a single number -> (min, max) with min <= max; None if invalid."""
    if _is_number(value):
        return float(value), float(value)
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(_is_number(v) for v in value):
        lo, hi = float(value[0]), float(value[1])
        return (lo, hi) if lo <= hi else (hi, lo)
    return None


def _merge(target: dict[str, Any], overrides: dict[str, Any], path: str = "") -> None:
    """Merge `overrides` into `target`, recursing into sections that are dicts in both."""
    for key, value in overrides.items():
        name = f"{path}.{key}" if path else key
        current = target.get(key)
        if isinstance(current, dict):
            if isinstance(value, dict):
                _merge(current, value, name)
            else:
                logger.error("Setting \"%s\" must be an object, got %r. Using defaults.", name, value)
        else:
            target[key] = value


def format_settings(value: Any, indent: str = "") -> str:
    """JSON laid out for editing by hand: a line per key, with lists like [8.0, 12.0] kept on one line."""
    inner = indent + "  "
    if isinstance(value, dict) and value:
        rows = [f"{inner}{json.dumps(key)}: {format_settings(item, inner)}" for key, item in value.items()]
        return "{\n" + ",\n".join(rows) + f"\n{indent}}}"
    if isinstance(value, list) and any(isinstance(item, dict) for item in value):  # e.g. "layers": one per line
        return "[\n" + ",\n".join(inner + json.dumps(item) for item in value) + f"\n{indent}]"
    return json.dumps(value)


def write_default_settings(path: str = DEFAULT_SETTINGS_PATH) -> bool:
    """
    Write every setting with its default to `path`, as a file for the user to
    edit, unless it already exists. True if it was written. Failing (e.g. in a
    read-only folder) is only logged: the app runs on the defaults anyway.
    """
    text = format_settings(Settings.DEFAULTS) + "\n"
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as f:  # "x": never overwrites
            f.write(text)
    except FileExistsError:
        return False
    except OSError as e:
        logger.warning("Could not write default settings to %s: %s", path, e)
        return False
    logger.info("Wrote default settings to %s", path)
    return True


_instance: Optional[Settings] = None


def get_settings() -> Settings:
    """Shared Settings instance, loaded on first use."""
    global _instance
    if _instance is None:
        _instance = Settings()
    return _instance


# ----------------------------------------------------------------------
# Cached per-module config
# ----------------------------------------------------------------------
_config_caches: list = []


def section_config(fn: Callable[[], T]) -> Callable[[], T]:
    """
    Decorator for a module's config accessor, e.g. `maze_config()`.

    The accessor reads and validates its settings section into a frozen
    dataclass. The decorator runs it once and returns the cached result after
    that. reset_config_caches() clears every cache made by this decorator.
    """
    cached = functools.cache(fn)
    _config_caches.append(cached)
    return cached


def reset_config_caches() -> None:
    """Forget every cached config so the next access re-reads the settings (tests, reloads)."""
    for cached in _config_caches:
        cached.cache_clear()
