"""
Single mode ("mode": "single" in settings.json): one tile at a time, as
large as fits on the screen, on black. After "seconds" (a video, maze or
pipes tile finishes first, see Tile.can_leave) it changes to another asset
through a transition.

SingleScene takes the place of the layers: ScrollWidgetMixin ticks it and
paints it. Any asset can follow any other, whatever their shapes, so the
transitions work on StageViews: each tile on a black canvas of the screen's
size.
"""

import logging
import math
import random
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple, cast

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QPainter

from src import TileShaders, Transitions
from src.AssetPicker import AssetPicker
from src.ScrollLayer import parse_pools, parse_types
from src.Settings import get_settings, section_config
from src.Stopwatch import timed
from src.Tile import MetaTile, Tile, TileContext
from src.TileTypes import create_tile

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "single mode"
BACKGROUND = QColor("black")


@dataclass(frozen=True)
class SingleConfig:
    pools: Optional[Tuple[str, ...]]  # the assets.json pools to show, or None for every asset
    types: Optional[Tuple[str, ...]]  # the tile types to show, or None for all
    seconds: Tuple[float, float]      # (min, max) a tile stays, not counting transitions; max <= 0 = until clicked
    video_max_seconds: float          # longest a video is waited for; <= 0 = no limit


@section_config
def single_config() -> SingleConfig:
    """Validated "single mode" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    pools = types = None
    try:
        pools = parse_pools(section.get("pool"))
    except ValueError as e:
        logger.error("Setting \"%s.pool\": %s. Showing every asset.", SETTINGS_SECTION, e)
    try:
        types = parse_types(section.get("types"))
    except ValueError as e:
        logger.error("Setting \"%s.types\": %s. Showing every type.", SETTINGS_SECTION, e)
    return SingleConfig(pools=pools, types=types, seconds=section.get_range("seconds"),
                        video_max_seconds=section.get_number("video max seconds"))


def fitted_height(meta_tile: MetaTile, width: int, height: int) -> int:
    """The height at which the asset just fits in width x height."""
    # Rounded up, so a wide picture reaches both edges; the margin is for an exact fit, which must stay exact
    return max(1, min(height, math.ceil(width * meta_tile.height / meta_tile.width - 1e-6)))


class StageView:
    """
    A tile centred on a black canvas of width x height. To a transition it
    looks like a tile of that size, so tiles of any two shapes can change into
    each other, black bars included. Everything else is the tile's.
    """

    def __init__(self, tile: Tile, width: int, height: int):
        self._tile = tile
        self.x = 0.0
        self.width = width
        self.height = height
        self.right = float(width)

    def __getattr__(self, name: str):
        return getattr(self._tile, name)

    @property
    def corner(self) -> QPoint:
        """The tile's top left corner on the canvas. Whole pixels, so an unscaled picture stays sharp."""
        return QPoint((self.width - self._tile.width) // 2, (self.height - self._tile.height) // 2)

    @property
    def tile_rect(self) -> QRectF:
        corner = self.corner
        return QRectF(corner.x(), corner.y(), self._tile.width, self._tile.height)

    def paint(self, painter: QPainter) -> None:
        painter.save()
        canvas = QRectF(0, 0, self.width, self.height)
        painter.setClipRect(canvas, Qt.ClipOperation.IntersectClip)
        painter.fillRect(canvas, BACKGROUND)
        painter.translate(self.corner)
        self._tile.paint(painter)
        painter.restore()


class SingleScene:
    """The one tile on screen, and the next one while it loads."""

    RETRY_SECONDS = 0.5   # wait before trying another asset after one failed, or there was none to pick
    LOAD_SECONDS = 15.0   # give up on an asset that still isn't ready (a video that can't play never is)

    def __init__(self, ctx: TileContext, config: Optional[SingleConfig] = None):
        self.config = config or single_config()
        self._ctx = ctx
        self._assets: List[MetaTile] = []
        self._picker = AssetPicker()
        self._width = 0
        self._height = 0
        self.tile: Optional[Tile] = None     # at x = 0, as tall as fits; StageView centres it
        self.pending: Optional[Tile] = None  # takes over once it's ready
        self._requested_at = 0.0
        self._retry_at = 0.0
        self._shown_since: Optional[float] = None  # when the tile was fully in view: its transition had ended
        self._stay = 0.0                           # seconds it stays from then

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def set_meta_tiles(self, meta_tiles: List[MetaTile]) -> None:
        """Use a new asset pool, discarding the current tile."""
        self.removed()
        # A size is needed to fit an asset to the screen
        self._assets = [m for m in meta_tiles if m.width > 0 and m.height > 0]
        self._picker.set_assets(self._assets)
        self._retry_at = 0.0

    def resize(self, width: int, height: int) -> None:
        if (width, height) == (self._width, self._height):
            return
        self._width, self._height = width, height
        self._drop_pending()  # made for the old size
        if self.tile is not None:
            Transitions.finish(self.tile)  # its old tile has the old size too
            self.tile.set_height(fitted_height(self.tile.meta_tile, width, height))
            self._request_detail(self.tile)

    def removed(self) -> None:
        """Discard every tile. The next tick starts again with a new one."""
        self._drop_pending()
        tile, self.tile = self.tile, None
        if tile is not None:
            Transitions.release(tile)

    # ------------------------------------------------------------------
    # Animation
    # ------------------------------------------------------------------
    def tick(self) -> None:
        """Once per frame."""
        if self._width <= 0 or self._height <= 0:
            return
        now = time.monotonic()
        tile = self.tile
        if tile is not None:
            with timed("animate tile", tile.describe):
                tile.tick(now, True)
            TileShaders.tick(tile, now, centre_on_screen=True)
            if tile.transition is not None and tile.transition.update(now):
                Transitions.finish(tile)
            if tile.transition is None and self._shown_since is None:
                self._shown_since = now
                self._stay = random.uniform(*self.config.seconds)
        if self.pending is not None:
            self._update_pending(now)
        elif now >= self._retry_at and (tile is None or self._is_due(tile, now)):
            self._request(now)

    def next_tile(self) -> bool:
        """Change to another asset as soon as it has loaded. False if there is none."""
        if self.pending is None:
            self._request(time.monotonic())
        return self.pending is not None

    def _is_due(self, tile: Tile, now: float) -> bool:
        """True once the tile has been shown long enough, and is done with what it was doing."""
        if tile.load_failed:
            return True
        if self._shown_since is None or self.config.seconds[1] <= 0:
            return False
        shown = now - self._shown_since
        if shown < self._stay:
            return False
        return tile.can_leave() or (tile.playback_length() > 0 and 0 < self.config.video_max_seconds <= shown)

    def _request(self, now: float) -> None:
        """Pick the next asset and start loading it."""
        current = self.tile
        self._retry_at = now + self.RETRY_SECONDS  # for when this doesn't work out
        candidates = [m for m in self._assets if current is None or m is not current.meta_tile]
        meta_tile = self._picker.pick(candidates, replacing=current)
        if meta_tile is None or self._width <= 0 or self._height <= 0:
            return
        with timed("create tile", meta_tile.resource_filename):
            tile = create_tile(meta_tile, 0.0, fitted_height(meta_tile, self._width, self._height), self._ctx)
        if tile is None:
            return
        TileShaders.assign(tile)
        self._request_detail(tile)
        self.pending = tile
        self._requested_at = now

    def _request_detail(self, tile: Tile) -> None:
        """
        Like HorizontalStrip.request_detail, but always asks: at its own height a
        video scales its frames roughly, which shows on a whole screen.
        """
        scale = TileShaders.detail_scale(tile) if self._ctx.gpu else 1.0
        tile.set_detail_height(round(tile.height * scale))

    def _update_pending(self, now: float) -> None:
        """Show the next tile if it's ready, or give up on it if it won't be."""
        new, old = self.pending, self.tile
        assert new is not None  # tick() checked
        if new.load_failed or (not new.is_ready() and now - self._requested_at >= self.LOAD_SECONDS):
            logger.warning("Could not show %s; trying another asset.", new.meta_tile.resource_filename)
            self._picker.disable(new.meta_tile)
            self._drop_pending()
            self._retry_at = now + self.RETRY_SECONDS
            return
        if not new.is_ready():
            return
        self.pending = None
        self.tile = new
        self._shown_since = None
        if old is not None:
            # An overlay stays with its picture: this one's rectangle has nothing to do with the last one's
            Transitions.begin(new, old, now, keep_overlays=False)
        logger.debug("Showing %s", new.meta_tile.resource_filename)

    def _drop_pending(self) -> None:
        tile, self.pending = self.pending, None
        if tile is not None:
            Transitions.release(tile)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def draw(self, painter: QPainter) -> None:
        tile = self.tile
        if tile is None:
            painter.fillRect(QRectF(0, 0, self._width, self._height), BACKGROUND)
            return
        view = StageView(tile, self._width, self._height)
        active = tile.transition
        if active is None:
            with timed("draw tile", tile.describe):
                view.paint(painter)
            TileShaders.draw_overlays(painter, tile, view.tile_rect)
            return
        old_view = StageView(active.old, self._width, self._height)
        with timed(f"{active.effect.NAME} transition", tile.describe):
            active.effect.draw(painter, cast(Tile, old_view), cast(Tile, view), active.progress)
        # The old tile's overlays fade out, then the new one's fade in
        for each, opacity in ((old_view, 1.0 - 2.0 * active.progress), (view, 2.0 * active.progress - 1.0)):
            if opacity > 0.0:
                painter.save()
                painter.setOpacity(painter.opacity() * opacity)
                TileShaders.draw_overlays(painter, cast(Tile, each), each.tile_rect)
                painter.restore()

    def describe(self) -> str:
        """What's on screen, for the slow frame log."""
        parts = [f"single tile {self.tile.describe()}" if self.tile is not None else "no tile yet"]
        parts += ["in a transition"] if self.tile is not None and self.tile.transition is not None else []
        parts += [f"loading {self.pending.describe()}"] if self.pending is not None else []
        return ", ".join(parts)
