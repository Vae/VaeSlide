import logging
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Tuple

from PySide6.QtGui import QPainter

from src.Tile import MetaTile, Tile, TileContext
from src.HorizontalStrip import HorizontalStrip, StripConfig
from src.Settings import SettingsError
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LayerConfig:
    """
    speed:   scroll speed of this layer in pixels per frame at 60 fps
             (motion is time-based, so it's the same at any refresh rate).
    overlap: fraction of the screen height this layer overlaps the
             previous (further back) layer. Ignored for the first layer.
    pools:   the assets.json pools this layer shows (plus the procedural
             tiles), or None for every asset. See AssetLibrary.py.
    types:   the tile types this layer may show (e.g. ("image", "video")),
             applied on top of the pools; None for every type.
    height:  fraction of the screen height this layer's band takes (0..1],
             or None to share what the other layers leave. See layer_heights().
    """
    speed: float
    overlap: float = 0.0
    pools: Optional[Tuple[str, ...]] = None
    types: Optional[Tuple[str, ...]] = None
    height: Optional[float] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LayerConfig":
        """
        Build from a settings.json entry like
        {"speed": 2.0, "overlap": 0.1, "height": 0.25, "pool": "back", "types": ["image", "video"]}.
        "pool" is one name or a list of them.
        """
        pools = parse_pools(data.get("pool"))
        types = parse_types(data.get("types"))
        height = data.get("height")
        if height is not None:
            if isinstance(height, bool) or not isinstance(height, (int, float)) or not 0 < height <= 1:
                raise ValueError(f"\"height\" must be a fraction of the screen height above 0 and "
                                 f"at most 1 (e.g. 0.25 for 25%), got {height!r}")
            height = float(height)
        return cls(speed=float(data["speed"]), overlap=float(data.get("overlap", 0.0)),
                   height=height, pools=pools, types=types)


def parse_pools(pool: Any) -> Optional[Tuple[str, ...]]:
    """A "pool" setting, one name or a list of them, as a tuple; None if it isn't set. ValueError if it's invalid."""
    if pool is None:
        return None
    if not (_is_name(pool) or (isinstance(pool, list) and pool and all(_is_name(p) for p in pool))):
        raise ValueError(f"\"pool\" must be a pool name or a non-empty list of them, got {pool!r}")
    return _unique(p.strip() for p in ([pool] if isinstance(pool, str) else pool))


def parse_types(types: Any) -> Optional[Tuple[str, ...]]:
    """
    A "types" setting, a list of tile types, as a tuple; None if it isn't set.
    ValueError if it's invalid or names a type that doesn't exist; the message lists the valid ones.
    """
    if types is None:
        return None
    valid = f"Valid tile types: {', '.join(map(repr, TILE_TYPES))}."
    if not (isinstance(types, list) and all(_is_name(t) for t in types)):
        raise ValueError(f"\"types\" must be a list of tile type names, got {types!r}. {valid}")
    names = tuple(t.strip() for t in types)
    unknown = [t for t in names if t not in TILE_TYPES]
    if unknown:
        raise ValueError(f"\"types\" has unknown tile type(s) {', '.join(map(repr, unknown))}. {valid}")
    return names


def _is_name(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _unique(names: Iterable[str]) -> Tuple[str, ...]:
    """The names in order, each once."""
    return tuple(dict.fromkeys(names))


def layer_heights(configs: List[LayerConfig]) -> List[float]:
    """
    Each layer's band height as a fraction of the screen height. The bands
    stack so that each overlaps the one before it by its `overlap`, and
    together they exactly fill the screen: the heights add up to 1 plus the
    overlaps.

    Layers with a "height" get it; the others share what's left equally.
    When the heights can't fill the screen exactly (they add up to more or
    less than it, or leave nothing for the layers without one), every layer
    is scaled to fit, with a warning.
    """
    if not configs:
        return []
    total = 1.0 + sum(c.overlap for c in configs[1:])
    given = [c.height for c in configs]
    fixed = sum(h for h in given if h is not None)
    shared = sum(1 for h in given if h is None)

    if shared:
        left = total - fixed
        if left <= 1e-6:
            logger.warning("Layer heights add up to %.0f%% of the screen, leaving nothing for the %d "
                           "layer(s) without a \"height\"; giving those an equal share and scaling "
                           "every layer to fit.", 100 * fixed, shared)
            left = total / len(configs) * shared
        heights = [h if h is not None else left / shared for h in given]
    else:
        heights = [h for h in given if h is not None]
        if abs(fixed - total) > 1e-6:
            logger.warning("Layer heights add up to %.0f%% of the screen, not %.0f%% (100%% plus the "
                           "overlaps); scaling them to fill it.", 100 * fixed, 100 * total)

    scale = total / sum(heights)
    return [h * scale for h in heights]


def parse_layer_configs(raw: Any) -> List[LayerConfig]:
    """
    Convert the "layers" list from settings.json into LayerConfigs. Raises
    SettingsError, with a line per problem, if it isn't a non-empty list of valid layers.
    """
    if not isinstance(raw, list) or not raw:
        raise SettingsError(f"Setting \"layers\" must be a list of at least one layer, got {raw!r}.")

    configs, problems = [], []
    for i, entry in enumerate(raw):
        try:
            if not isinstance(entry, dict):
                raise TypeError("entry must be an object")
            configs.append(LayerConfig.from_dict(entry))
        except KeyError as e:
            problems.append(f"Invalid layer {i} in settings.json ({entry!r}): missing {e}")
        except (TypeError, ValueError) as e:
            problems.append(f"Invalid layer {i} in settings.json ({entry!r}): {e}")
    if problems:
        raise SettingsError("\n".join(problems))
    return configs


class ScrollLayer:
    """One parallax layer: a HorizontalStrip, a vertical offset and a speed."""

    def __init__(self, config: LayerConfig, ctx: TileContext, strip_config: Optional[StripConfig] = None):
        self.config = config
        self.layout = HorizontalStrip(ctx, strip_config)
        self.y = 0
        self.height = 0
        # Current speed in px/frame; starts at config.speed and can change at runtime
        self.speed = config.speed

    def set_meta_tiles(self, meta_tiles: List[MetaTile], content: Optional[List[MetaTile]] = None) -> None:
        """The layer's assets, and its pools' assets before the "types" filter (see HorizontalStrip)."""
        self.layout.set_meta_tiles(meta_tiles, content)

    def set_geometry(self, y: int, width: int, height: int) -> None:
        self.y = y
        self.height = height
        self.layout.resize(width, height)

    def contains_y(self, y: float) -> bool:
        """True if the widget-space y coordinate falls inside this layer's band."""
        return self.y <= y < self.y + self.height

    def adjust_speed(self, amount: float) -> None:
        """
        Speed up (amount > 0) or slow down (amount < 0) in the layer's configured
        direction. Slowing down past zero reverses the layer.
        """
        direction = -1.0 if self.config.speed < 0 else 1.0
        self.speed += amount * direction

    def tick(self, speed_scale: float = 1.0, frames: float = 1.0) -> None:
        """Scroll by `frames` reference frames (1/60 s each; fractions allowed)."""
        self.layout.scroll(self.speed * speed_scale * frames, frames)

    def pause(self, keep: Optional[Tile] = None) -> None:
        """Ease to a stop and freeze every tile but `keep` (see HorizontalStrip.pause)."""
        self.layout.pause(keep)

    def resume(self) -> None:
        self.layout.resume()

    def hit_test(self, x: float, y: float) -> Optional[Tile]:
        """Check if the given (x, y) coordinates are within any tile in this layer."""
        tile = self.layout.hit_test(x, y - self.y)
        return tile

    def draw(self, painter: QPainter) -> None:
        painter.save()
        painter.translate(0, self.y)
        self.layout.draw(painter)
        painter.restore()

    def removed(self):
        self.layout.removed()
