import logging
import time
from dataclasses import dataclass
from typing import List, Optional

from PySide6.QtGui import QPainter

from src import TileShaders, Transitions
from src.AssetPicker import AssetPicker
from src.FrameClock import REFERENCE_FPS
from src.Settings import get_settings, section_config
from src.Tile import MetaTile, Tile, TileContext
from src.TileSwapper import TileSwapper
from src.TileTypes import create_tile

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StripConfig:
    """Top-level settings.json values that control every strip."""
    gap_px: int                        # px between tiles (0 = seamless, negative = overlap)
    swap_seconds: tuple[float, float]  # (min, max) on-screen seconds before a swap; max <= 0 disables
    swap_edge_margin: float            # px; tiles closer than this to a screen edge aren't swapped
    scroll_ease_seconds: float = 0.75  # seconds to ease between speeds when a tile slows or stops the strip


@section_config
def strip_config() -> StripConfig:
    """Validated strip settings, read once."""
    settings = get_settings()
    return StripConfig(
        gap_px=settings.get_number("tile gap", int),
        swap_seconds=settings.get_range("tile swap seconds"),
        swap_edge_margin=settings.get_number("tile swap edge margin"),
        scroll_ease_seconds=max(0.0, settings.get_number("scroll ease seconds")),
    )


class HorizontalStrip:
    """
    Lays out one horizontal strip of tiles and scrolls it endlessly.

    The strip only handles placement: filling, culling, resizing and
    scrolling. It delegates the other two jobs:
      - picker  (AssetPicker): which asset comes next. Each strip has its
                own, so layers have independent odds.
      - swapper (TileSwapper): when an on-screen tile swaps to another asset.
    """

    def __init__(self, ctx: TileContext, config: Optional[StripConfig] = None):
        """
        ctx:    passed to every tile this strip creates.
        config: gap and swap settings; defaults to strip_config() from settings.json.
        """
        config = config or strip_config()
        self._ctx = ctx
        self._gap_px = config.gap_px
        self.picker = AssetPicker()
        self.swapper = TileSwapper(self.picker, self._create_tile,
                                   config.swap_seconds, config.swap_edge_margin)
        self._tiles: List[Tile] = []  # kept sorted by x
        self._width = 0
        self._height = 0
        # Sign of the last scroll: >0 tiles move left, <0 tiles move right
        self._direction = 1.0
        # Tiles slowing or stopping the scroll (see Tile.scroll_factor), and the
        # fraction of the requested speed the strip currently moves at
        self._holders: List[Tile] = []
        self._speed_factor = 1.0
        self._ease_frames = config.scroll_ease_seconds * REFERENCE_FPS

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def set_meta_tiles(self, meta_tiles: List[MetaTile]) -> None:
        """Use a new asset pool, discarding every current tile."""
        self.picker.set_assets(meta_tiles)
        self.removed()
        self.cull_and_fill()

    @property
    def tiles(self) -> List[Tile]:
        return self._tiles

    # ------------------------------------------------------------------
    # Tile creation
    # ------------------------------------------------------------------
    def _spawn_tile(self, x: float) -> Optional[Tile]:
        if not self.picker or self._height <= 0:
            return None
        meta_tile = self.picker.pick()
        if meta_tile is None:
            # Only capped types left (e.g. a video-only asset set at the video cap).
            # The fill loop stops; it retries next frame once a tile is freed.
            return None
        return self._create_tile(meta_tile, x)

    def _create_tile(self, meta_tile: MetaTile, x: float) -> Optional[Tile]:
        # Returns immediately; images load on the asset_loader threads
        tile = create_tile(meta_tile, x, self._height, self._ctx)
        if tile is not None:
            TileShaders.assign(tile)
        return tile

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def cull_and_fill(self) -> None:
        """
        Drop tiles that are entirely off screen and fill both edges.

        Tiles enter from the leading edge: the right edge when scrolling left
        (positive speed), the left edge when scrolling right (negative speed).
        A buffer of one strip-height is pre-filled past the leading edge so new
        tiles are ready before they come into view; the trailing edge gets no
        buffer, so tiles are dropped as soon as they leave the screen.
        """
        if self._width <= 0 or self._height <= 0:
            return

        # Stop picking assets that failed to load (e.g. a file that was archived)
        for tile in self._tiles:
            if tile.load_failed:
                self.picker.disable(tile.meta_tile)

        buffer = self._height
        scrolling_right = self._direction < 0
        left_limit = -buffer if scrolling_right else 0.0
        right_limit = self._width + (0.0 if scrolling_right else buffer)

        # Cull tiles fully outside [left_limit, right_limit]
        kept = []
        for tile in self._tiles:
            if tile.right <= left_limit or tile.x >= right_limit:
                Transitions.release(tile)
            else:
                kept.append(tile)
        self._tiles = kept

        # Fill the right side
        next_x = self._tiles[-1].right + self._gap_px if self._tiles else 0.0
        while next_x < right_limit:
            tile = self._spawn_tile(next_x)
            if tile is None:
                break
            self._tiles.append(tile)
            next_x += max(1, tile.width + self._gap_px)

        # Fill the left side. A new tile's right edge sits at first.x - gap, so only
        # add one if that edge is inside the limit, otherwise it would be culled
        # next frame and re-spawned every frame.
        while self._tiles and self._tiles[0].x - self._gap_px > left_limit:
            tile = self._spawn_tile(0.0)
            if tile is None:
                break
            tile.x = self._tiles[0].x - self._gap_px - max(1, tile.width)
            self._tiles.insert(0, tile)

    def resize(self, width: int, height: int) -> None:
        """Re-scale and re-flow all tiles for a new viewport size."""
        self._width = width
        self._height = height

        # Pending replacements were requested at the old height; drop them.
        # Running transitions hold tiles at the old height too, so end them.
        self.swapper.cancel_all()
        for tile in self._tiles:
            Transitions.finish(tile)

        if not self._tiles:
            self.cull_and_fill()
            return

        # Re-layout sequentially to respect the gap, keeping the scroll position
        self._tiles.sort(key=lambda t: t.x)
        x = self._tiles[0].x
        for tile in self._tiles:
            tile.set_height(height)
            tile.x = x
            x += tile.width + self._gap_px

        self.cull_and_fill()

    # ------------------------------------------------------------------
    # Animation / painting
    # ------------------------------------------------------------------
    def scroll(self, dx: float, frames: float = 1.0) -> None:
        """
        Move every tile left by dx pixels (a negative dx moves them right),
        scaled down while on-screen tiles hold the scroll. `frames` is how many
        reference frames (1/60 s) this step covers, for easing the speed.
        """
        if dx != 0:
            self._direction = dx
        now = time.monotonic()
        self._ease_speed(self._hold_factor(now), frames)
        dx *= self._speed_factor
        for tile in self._tiles:
            tile.x -= dx
        self.cull_and_fill()
        for tile in self._tiles:
            tile.tick(now, tile.right > 0 and tile.x < self._width)
            TileShaders.tick(tile, now, 0.0 <= tile.x + tile.width / 2 <= self._width)
        self.swapper.update(self._tiles, self._width, now)
        for tile in self._tiles:
            if tile.transition is not None and tile.transition.update(now):
                Transitions.finish(tile)

    @property
    def speed_factor(self) -> float:
        """Fraction of the requested speed the strip moves at (1.0 unless a tile holds it)."""
        return self._speed_factor

    def _hold_factor(self, now: float) -> float:
        """
        The lowest scroll_factor among the tiles holding the scroll, 1.0 if none.
        A tile starts holding once it is fully on screen (or covers the screen),
        and keeps holding while its centre is on screen, so easing to a stop
        can't push it out of the position where it started.
        """
        on_strip = set(map(id, self._tiles))
        candidates = [t for t in self._holders
                      if id(t) in on_strip and 0.0 <= t.x + t.width / 2 <= self._width]
        held = set(map(id, candidates))
        for tile in self._tiles:
            if id(tile) in held:
                continue
            fully_on = tile.x >= 0 and tile.right <= self._width
            covers = tile.x <= 0 and tile.right >= self._width
            if fully_on or covers:
                candidates.append(tile)
        factor = 1.0
        self._holders = []
        for tile in candidates:
            tile_factor = min(1.0, max(0.0, tile.scroll_factor(now)))
            if tile_factor < 1.0:
                self._holders.append(tile)
                factor = min(factor, tile_factor)
        return factor

    def _ease_speed(self, target: float, frames: float) -> None:
        """Move the speed factor linearly toward `target`; a full 0..1 change takes scroll_ease_seconds."""
        if self._ease_frames <= 0:
            self._speed_factor = target
            return
        step = frames / self._ease_frames
        if self._speed_factor < target:
            self._speed_factor = min(target, self._speed_factor + step)
        else:
            self._speed_factor = max(target, self._speed_factor - step)

    def hit_test(self, x: float, y: float) -> Optional[Tile]:
        """Check if the given (x, y) coordinates are within any tile in this layout."""
        for tile in self._tiles:
            if tile.hit_test(x, y):
                return tile
        return None

    def draw(self, painter: QPainter) -> None:
        for tile in self._tiles:
            Transitions.draw_tile(painter, tile)

    def removed(self):
        for tile in self._tiles:
            Transitions.release(tile)
        self._tiles = []
        self._holders = []
        self._speed_factor = 1.0
        self.swapper.cancel_all()
