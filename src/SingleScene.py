"""
Single mode ("mode": "single" in settings.json): one tile at a time, as
large as fits on the screen, on black. After "seconds" (a video, maze or
pipes tile finishes first, see Tile.can_leave) it changes to another asset
through a transition.

SingleScene takes the place of the layers: ScrollWidgetMixin ticks it and
paints it. Any asset can follow any other, whatever their shapes: each
picture is drawn on a black canvas of the screen's size (a StageView). A
transition with FULLSCREEN_IN_SINGLE works on the two canvases, over the whole
screen. Any other covers the new picture's rectangle: it sees two CropViews of
that size, the canvases seen through the rectangle, and whatever of the old
picture lies outside fades to black meanwhile.
"""

import logging
import math
import random
import time
from dataclasses import dataclass, replace
from typing import List, Optional, Tuple, cast

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QRegion

from src import TileShaders, Transitions
from src.AssetPicker import AssetPicker
from src.FrameClock import FreezableClock
from src.ScrollLayer import parse_pools, parse_types
from src.Settings import SettingsError, get_settings, section_config
from src.Stopwatch import timed
from src.Tile import MetaTile, Tile, TileContext
from src.TileTypes import TILE_TYPES, create_tile

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "single mode"
BACKGROUND = QColor("black")


@dataclass(frozen=True)
class SingleConfig:
    pools: Optional[Tuple[str, ...]]  # the assets.json pools to show, or None for every asset
    types: Optional[Tuple[str, ...]]  # the tile types to show, or None for all
    seconds: Tuple[float, float]      # (min, max) a tile stays, not counting transitions; max <= 0 = until clicked
    video_max_seconds: float          # longest a video is waited for; <= 0 = no limit
    history: int = 0                  # earlier assets remembered, for rolling back ("tile history")


@section_config
def single_config() -> SingleConfig:
    """
    Validated "single mode" settings, read once. An invalid "pool" or "types"
    raises SettingsError: falling back to everything would show what they were set to keep out.
    """
    section = get_settings().section(SETTINGS_SECTION)
    try:
        pools = parse_pools(section.get("pool"))
        types = parse_types(section.get("types"))
    except ValueError as e:
        raise SettingsError(f"Setting \"{SETTINGS_SECTION}\": {e}") from e
    return SingleConfig(pools=pools, types=types, seconds=section.get_range("seconds"),
                        video_max_seconds=section.get_number("video max seconds"),
                        history=max(0, get_settings().get_number("tile history", int)))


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


class CropView:
    """
    A StageView seen through `rect`, a part of the screen: to a transition, a
    tile of rect's size at the origin. Everything else is the tile's.
    """

    def __init__(self, stage: StageView, rect: QRect):
        self._stage = stage
        self._rect = rect
        self.x = 0.0
        self.width = rect.width()
        self.height = rect.height()
        self.right = float(rect.width())

    def __getattr__(self, name: str):
        return getattr(self._stage, name)

    def paint(self, painter: QPainter) -> None:
        painter.save()
        painter.setClipRect(QRectF(0, 0, self.width, self.height), Qt.ClipOperation.IntersectClip)
        painter.translate(-self._rect.topLeft())
        self._stage.paint(painter)
        painter.restore()


class SingleScene:
    """The one tile on screen, and the next one while it loads."""

    RETRY_SECONDS = 0.5   # wait before trying another asset after one failed, or there was none to pick
    LOAD_SECONDS = 15.0   # give up on an asset that still isn't ready (a video that can't play never is)

    def __init__(self, ctx: TileContext, config: Optional[SingleConfig] = None):
        self.config = config or single_config()
        self._assets: List[MetaTile] = []
        self._picker = AssetPicker()
        self._content_pool = AssetPicker()  # the pools' assets before the "types" filter, as TileContext.pool
        self._ctx = replace(ctx, pool=self._content_pool)
        self._width = 0
        self._height = 0
        self.tile: Optional[Tile] = None     # at x = 0, as tall as fits; StageView centres it
        self.pending: Optional[Tile] = None  # takes over once it's ready
        self._rolling_back = False           # the pending tile is a rollback (see roll_back)
        self._requested_at = 0.0
        self._retry_at = 0.0
        self._shown_since: Optional[float] = None  # when the tile was fully in view: its transition had ended
        self._stay = 0.0                           # seconds it stays from then
        self._time = FreezableClock(lambda: time.monotonic())  # stands still while frozen (see freeze)
        self._frozen_tiles: List[Tile] = []

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def set_meta_tiles(self, meta_tiles: List[MetaTile], content: Optional[List[MetaTile]] = None) -> None:
        """
        Use a new asset pool, discarding the current tile. `content` is the pool
        before the "types" filter (TileContext.pool); None = the same.
        """
        self.removed()
        # A size is needed to fit an asset to the screen
        self._assets = [m for m in meta_tiles if m.width > 0 and m.height > 0]
        self._picker.set_assets(self._assets)
        self._content_pool.set_assets(self._assets if content is None else content)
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
        self._frozen_tiles = []  # being discarded: don't start them again on thaw()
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
        now = self._time()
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
            self._request(self._time())
        return self.pending is not None

    def roll_back(self) -> bool:
        """
        Change back to the last asset in the tile's history, as soon as it has
        loaded; pressed again before then, one further back. Like
        TileSwapper.roll_back. False (and logged) if there's none, or its type
        can't be loaded now.
        """
        tile = self.tile
        if tile is None:
            return False
        base = self.pending if self.pending is not None and self._rolling_back else tile
        if not base.history:
            logger.info("Tile %s has no earlier asset to roll back to.", tile.meta_tile.resource_filename)
            return False
        meta_tile = base.history[-1]
        cls = TILE_TYPES.get(meta_tile.type)
        if cls is not None and not cls.can_select(replacing=tile):
            logger.info("Can't roll back to %s now: no more %s tiles may be loaded.",
                        meta_tile.resource_filename, meta_tile.type)
            return False
        history = base.history[:-1]
        self._drop_pending()  # a change on its way, or a rollback this one goes past
        if not self._load(meta_tile, self._time()):
            return False
        assert self.pending is not None  # _load() set it
        self.pending.history = history
        self._rolling_back = True
        logger.info("Rolling back %s to %s.", tile.meta_tile.resource_filename, meta_tile.resource_filename)
        return True

    def freeze(self) -> None:
        """Stop the clock and pause every tile, while the window is minimised; thaw() carries on from there."""
        if self._time.frozen:
            return
        self._time.freeze()
        tile = self.tile
        self._frozen_tiles = [t for t in (tile, tile.transition.old if tile and tile.transition else None,
                                          self.pending) if t is not None]
        for each in self._frozen_tiles:
            each.set_paused(True)

    def thaw(self) -> None:
        """Undo freeze()."""
        if not self._time.frozen:
            return
        self._time.thaw()
        for each in self._frozen_tiles:
            each.set_paused(False)
        self._frozen_tiles = []

    @property
    def frozen(self) -> bool:
        return self._time.frozen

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
        if meta_tile is None or not self._load(meta_tile, now):
            return
        assert self.pending is not None  # _load() set it
        if current is not None and self.config.history > 0:
            self.pending.history = [*current.history, current.meta_tile][-self.config.history:]

    def _load(self, meta_tile: MetaTile, now: float) -> bool:
        """Make the pending tile for `meta_tile`, which starts loading. False if it can't be made."""
        if self._width <= 0 or self._height <= 0:
            return False
        with timed("create tile", meta_tile.resource_filename):
            tile = create_tile(meta_tile, 0.0, fitted_height(meta_tile, self._width, self._height), self._ctx)
        if tile is None:
            return False
        TileShaders.assign(tile)
        self._request_detail(tile)
        if self.tile is not None:  # a transition from it, in the new picture's rectangle or the whole screen
            Transitions.plan(tile, tile.width, tile.height, screen=(self._width, self._height))
        self.pending = tile
        self._rolling_back = False
        self._requested_at = now
        return True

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
            if old is not None:  # e.g. archived since: rolling back again goes past it
                old.history = [m for m in old.history if m is not new.meta_tile]
            self._drop_pending()
            self._retry_at = now + self.RETRY_SECONDS
            return
        if not new.is_ready():
            return
        self.pending = None
        self._rolling_back = False
        self.tile = new
        self._shown_since = None
        if self._ctx.history is not None:
            new.recorded = True
            self._ctx.history.record(new.meta_tile)
        if old is not None:
            # An overlay stays with its picture: this one's rectangle has nothing to do with the last one's
            Transitions.begin(new, old, now, keep_overlays=False)
        logger.debug("Showing %s", new.meta_tile.resource_filename)

    def _drop_pending(self) -> None:
        tile, self.pending = self.pending, None
        self._rolling_back = False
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
            self._draw_transition(painter, active, old_view, view)
        # The old tile's overlays fade out, then the new one's fade in
        for each, opacity in ((old_view, 1.0 - 2.0 * active.progress), (view, 2.0 * active.progress - 1.0)):
            if opacity > 0.0:
                painter.save()
                painter.setOpacity(painter.opacity() * opacity)
                TileShaders.draw_overlays(painter, cast(Tile, each), each.tile_rect)
                painter.restore()

    def _draw_transition(self, painter: QPainter, active: Transitions.ActiveTransition,
                         old_view: StageView, view: StageView) -> None:
        """
        A FULLSCREEN_IN_SINGLE effect runs on the whole screen. Any other runs
        in the new picture's rectangle, and outside it the old picture fades to
        black over the same time, so its sides are gone by the end. Until the
        effect is ready, the old picture stays as it is.
        """
        if not active.effect.ready():
            old_view.paint(painter)
            return
        if active.effect.FULLSCREEN_IN_SINGLE:
            active.effect.draw(painter, cast(Tile, old_view), cast(Tile, view), active.progress)
            return
        rect = view.tile_rect.toRect()
        screen = QRect(0, 0, self._width, self._height)
        painter.fillRect(screen, BACKGROUND)
        fade = 1.0 - Transitions.ease_in_out(active.progress)
        if fade > 0.0:
            painter.save()
            painter.setClipRegion(QRegion(screen).subtracted(QRegion(rect)), Qt.ClipOperation.IntersectClip)
            painter.setOpacity(painter.opacity() * fade)
            old_view.paint(painter)
            painter.restore()
        painter.save()
        painter.translate(rect.topLeft())
        active.effect.draw(painter, cast(Tile, CropView(old_view, rect)), cast(Tile, CropView(view, rect)),
                           active.progress)
        painter.restore()

    def describe(self) -> str:
        """What's on screen, for the slow frame log."""
        parts = [f"single tile {self.tile.describe()}" if self.tile is not None else "no tile yet"]
        parts += ["in a transition"] if self.tile is not None and self.tile.transition is not None else []
        parts += [f"loading {self.pending.describe()}"] if self.pending is not None else []
        return ", ".join(parts)
