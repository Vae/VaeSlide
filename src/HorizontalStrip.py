import logging
import math
import time
from dataclasses import dataclass, replace
from typing import List, Optional

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter

from src import TileShaders, Transitions
from src.AssetPicker import AssetPicker
from src.FrameClock import REFERENCE_FPS, FreezableClock
from src.Settings import get_settings, section_config
from src.Stopwatch import timed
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
    swap_aspect_tolerance: float = 0.0  # how far a swap's new aspect ratio may differ, as a fraction
    make_room_seconds: float = 1.5     # seconds the neighbours take to move when a swap changes a tile's width
    history: int = 0                   # earlier assets each tile's place remembers, for rolling back


@section_config
def strip_config() -> StripConfig:
    """Validated strip settings, read once."""
    settings = get_settings()
    return StripConfig(
        gap_px=settings.get_number("tile gap", int),
        swap_seconds=settings.get_range("tile swap seconds"),
        swap_edge_margin=settings.get_number("tile swap edge margin"),
        scroll_ease_seconds=max(0.0, settings.get_number("scroll ease seconds")),
        swap_aspect_tolerance=max(0.0, settings.get_number("tile swap aspect tolerance")),
        make_room_seconds=max(0.0, settings.get_number("tile swap make room seconds")),
        history=max(0, settings.get_number("tile history", int)),
    )


@dataclass(eq=False)
class MakeRoom:
    """
    The tiles beside a swapped tile moving over, because its new asset is
    wider or narrower than the old one. They move on the side tiles enter
    from, so tiles that are leaving keep their places.
    """
    anchor: Optional[Tile]  # the swapped-in tile; None once it's culled and every tile is on `side`
    side: int               # +1: the tiles right of the anchor move; -1: those left of it
    distance: float         # px to move them in all, + = right
    frames: float           # reference frames the move takes
    done: float = 0.0       # frames so far
    moved: float = 0.0      # px moved so far

    def step(self, frames: float) -> float:
        """Advance by `frames`; returns how far to move the tiles this time (eased in and out)."""
        self.done = min(self.frames, self.done + frames)
        target = self.distance * (Transitions.ease_in_out(self.done / self.frames) if self.frames > 0 else 1.0)
        step, self.moved = target - self.moved, target
        return step

    @property
    def remaining(self) -> float:
        """px the tiles still have to move, + = right."""
        return self.distance - self.moved

    @property
    def finished(self) -> bool:
        return self.done >= self.frames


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
        self._gap_px = config.gap_px
        self.picker = AssetPicker()
        # Its pools' assets before the "types" filter, for tiles that show assets inside themselves
        self.content_pool = AssetPicker()
        self._ctx = replace(ctx, pool=self.content_pool)
        self.swapper = TileSwapper(self.picker, self._create_tile, config.swap_seconds,
                                   config.swap_edge_margin, config.swap_aspect_tolerance, config.history)
        self._make_room_frames = config.make_room_seconds * REFERENCE_FPS
        self.rooms: List[MakeRoom] = []  # neighbours moving to fit swapped tiles of a new width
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
        # Pausing (see pause): the strip's clock is time.monotonic() minus the time spent
        # paused, so it stands still while paused and tile animation stops with it
        self._clock_offset = 0.0
        self._paused_at: Optional[float] = None
        self._keep: Optional[Tile] = None       # the tile that keeps running while paused
        self._paused_tiles: List[Tile] = []     # tiles told to set_paused(True)
        # Freezing (see freeze) stops even that clock: it's time.monotonic() minus the time spent frozen
        self._time = FreezableClock(lambda: time.monotonic())
        self._frozen_tiles: List[Tile] = []     # tiles freeze() told to set_paused(True)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def set_meta_tiles(self, meta_tiles: List[MetaTile], content: Optional[List[MetaTile]] = None) -> None:
        """
        Use a new asset pool, discarding every current tile. `content` is the
        pool before the layer's "types" filter (TileContext.pool); None = the same.
        """
        self.picker.set_assets(meta_tiles)
        self.content_pool.set_assets(meta_tiles if content is None else content)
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
        with timed("create tile", meta_tile.resource_filename):
            tile = create_tile(meta_tile, x, self._height, self._ctx)
        if tile is not None:
            TileShaders.assign(tile)
            self.request_detail(tile)
            if self.paused:
                tile.set_paused(True)
                self._paused_tiles.append(tile)
        return tile

    def request_detail(self, tile: Tile, shown_height: Optional[float] = None) -> None:
        """
        Have the tile load content sharp enough to be shown `shown_height` px
        tall (None = its own height), and for any shader that magnifies it.
        """
        scale = TileShaders.detail_scale(tile) if self._ctx.gpu else 1.0
        height = round((shown_height or tile.height) * scale)
        tile.set_detail_height(height if height > tile.height else None)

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

        # Cull tiles fully outside [left_limit, right_limit], except the one kept while paused
        kept = []
        for tile in self._tiles:
            if tile is not self._keep and (tile.right <= left_limit or tile.x >= right_limit):
                self._forget_anchor(tile, gone_left=tile.right <= left_limit)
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
        self.rooms = []  # the re-layout below closes every gap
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
            self.request_detail(tile)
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
        real = self._time()
        now = self._now(real)
        # Paused: ease to a stop. Swaps wait, and tiles see a stopped clock (but the kept one)
        self._ease_speed(0.0 if self.paused else self._hold_factor(now), frames)
        if not self.paused and dx != 0 and frames > 0:
            self._speed_factor = min(self._speed_factor, self._brake_factor(dx, frames))
        dx *= self._speed_factor
        for tile in self._tiles:
            tile.x -= dx
        if not self.paused:
            self._move_neighbours(frames)
        with timed("cull and fill"):
            self.cull_and_fill()
        history = self._ctx.history
        for tile in self._tiles:
            tile_now = self._tile_time(tile, now, real)
            visible = tile.right > 0 and tile.x < self._width
            tile.fully_visible = (tile.x >= 0 and tile.right <= self._width) or (tile.x <= 0 and tile.right >= self._width)
            with timed("animate tile", tile.describe):
                tile.tick(tile_now, visible)
            if history is not None and visible and not tile.recorded and tile.is_ready():
                tile.recorded = True  # shown: in the media history
                history.record(tile.meta_tile)
            TileShaders.tick(tile, tile_now, 0.0 <= tile.x + tile.width / 2 <= self._width)
        if not self.paused:
            with timed("swap tiles"):
                for old, new in self.swapper.update(self._tiles, self._width, now):
                    self._make_room(old, new)
        for tile in self._tiles:
            if tile.transition is not None and tile.transition.update(self._tile_time(tile, now, real)):
                Transitions.finish(tile)

    # ------------------------------------------------------------------
    # Making room for a swapped tile of a different width
    # ------------------------------------------------------------------
    def _make_room(self, old: Tile, new: Tile) -> None:
        """
        `new` has just replaced `old` at old.x. If it's wider or narrower,
        keep the edge on the side tiles leave from where it was, and start
        moving the tiles on the side they enter from over to fit it. Until
        they get there, both tiles are drawn fitted to the slot (see slot_rect).
        """
        for room in self.rooms:
            if room.anchor is old:
                room.anchor = new  # a swapped tile swapped again
        change = new.width - old.width
        if change == 0:
            return
        if self._direction < 0:  # scrolling right: tiles enter from the left, so keep the right edge
            new.x = old.right - new.width
            room = MakeRoom(new, -1, -change, self._make_room_frames)
        else:
            room = MakeRoom(new, 1, change, self._make_room_frames)
        self.rooms.append(room)
        self._move_neighbours(0.0)  # moves them at once when make room seconds is 0

    def slot_rect(self, tile: Tile) -> QRectF:
        """
        The tile's place on the strip. That's its own rectangle, except while its
        neighbours are making room after a swap: then it runs up to where they
        are now, so it goes smoothly from the old tile's width to the new one's.
        """
        left, right = tile.x, tile.right
        for room in self.rooms:
            if room.anchor is tile:
                if room.side > 0:
                    right -= room.remaining
                else:
                    left -= room.remaining
        return QRectF(left, 0.0, right - left, tile.height)

    def _move_neighbours(self, frames: float) -> None:
        for room in self.rooms:
            step = room.step(frames)
            for tile in self._beside(room):
                tile.x += step
        self.rooms = [room for room in self.rooms if not room.finished]

    def _beside(self, room: MakeRoom) -> List[Tile]:
        """The tiles a room moves: those on its side of its anchor."""
        if room.anchor is None:
            return self._tiles
        index = next((i for i, t in enumerate(self._tiles) if t is room.anchor), None)
        if index is None:
            return []
        return self._tiles[index + 1:] if room.side > 0 else self._tiles[:index]

    def _forget_anchor(self, tile: Tile, gone_left: bool) -> None:
        """`tile` is being culled: rooms it anchors now move every tile, or none if none are on their side."""
        for room in self.rooms:
            if room.anchor is tile:
                room.anchor = None
                if gone_left != (room.side > 0):
                    room.done = room.frames  # nothing left on its side: finished
        self.rooms = [room for room in self.rooms if not room.finished]

    # ------------------------------------------------------------------
    # Pausing
    # ------------------------------------------------------------------
    @property
    def paused(self) -> bool:
        return self._paused_at is not None

    def pause(self, keep: Optional[Tile] = None) -> None:
        """
        Ease the scroll to a stop and freeze every tile: the strip's clock
        stops, so tick-driven animation, shaders, transitions and swap timers
        stand still, and each tile's set_paused(True) pauses the rest (e.g.
        video). `keep` (one of the strip's tiles) keeps running and is never
        culled. resume() undoes it.
        """
        if self.paused:
            return
        self._paused_at = self._time()
        self._keep = keep
        kept = {id(keep), id(keep.transition.old) if keep and keep.transition else None}
        self._paused_tiles = [t for t in self._all_tiles() if id(t) not in kept]
        for tile in self._paused_tiles:
            tile.set_paused(True)

    def resume(self) -> None:
        """Start the clock and the paused tiles again; the scroll eases back up to speed."""
        if self._paused_at is None:
            return
        paused_for = self._time() - self._paused_at
        self._clock_offset += paused_for
        if self._keep is not None:
            self._keep.clock_lead += paused_for  # it kept running while the strip's clock stood still
        for tile in self._paused_tiles:
            tile.set_paused(False)
        self._paused_at = None
        self._keep = None
        self._paused_tiles = []

    @property
    def frozen(self) -> bool:
        return self._time.frozen

    def freeze(self) -> None:
        """
        Stop everything at once, while nothing is shown (the window is
        minimised): every clock stands still, the one pause() keeps running
        too, and every playing tile pauses. thaw() carries on from there, so
        nothing jumps forward. Unlike pause(), it doesn't ease to a stop: no
        frames run until thaw().
        """
        if self._time.frozen:
            return
        self._time.freeze()
        paused = set(map(id, self._paused_tiles))
        self._frozen_tiles = [t for t in self._all_tiles() if id(t) not in paused]
        for tile in self._frozen_tiles:
            tile.set_paused(True)

    def thaw(self) -> None:
        """Undo freeze()."""
        if not self._time.frozen:
            return
        self._time.thaw()
        for tile in self._frozen_tiles:
            tile.set_paused(False)
        self._frozen_tiles = []

    def _all_tiles(self) -> List[Tile]:
        """Every live tile: on the strip, held by a transition, or waiting to swap in."""
        tiles = list(self._tiles)
        tiles += [t.transition.old for t in self._tiles if t.transition is not None]
        tiles += list(self.swapper.pending.values())
        return tiles

    def _now(self, real: float) -> float:
        """The strip's clock: real time minus the time spent paused, standing still while paused."""
        return (self._paused_at if self._paused_at is not None else real) - self._clock_offset

    def _tile_time(self, tile: Tile, now: float, real: float) -> float:
        """A tile's clock: the strip's, plus its lead, and still running for the kept tile while paused."""
        if tile is self._keep and self._paused_at is not None:
            return now + tile.clock_lead + (real - self._paused_at)
        return now + tile.clock_lead

    @property
    def speed_factor(self) -> float:
        """Fraction of the requested speed the strip moves at (1.0 unless a tile holds it)."""
        return self._speed_factor

    def _to_middle(self, tile: Tile) -> float:
        """How far the tile's centre still has to go to the middle of the screen, in px; < 0 once past it."""
        sign = 1.0 if self._direction > 0 else -1.0  # > 0: tiles move left
        return (tile.x + tile.width / 2 - self._width / 2) * sign

    def _hold_factor(self, now: float) -> float:
        """
        The lowest scroll_factor among the tiles holding the scroll, 1.0 if none.
        A tile starts holding once its centre reaches the middle of the screen
        (where _brake_factor stops one that stops the scroll), and keeps holding
        while its centre is on screen.
        """
        on_strip = set(map(id, self._tiles))
        candidates = [t for t in self._holders
                      if id(t) in on_strip and 0.0 <= t.x + t.width / 2 <= self._width]
        held = set(map(id, candidates))
        for tile in self._tiles:
            if id(tile) in held:
                continue
            if self._to_middle(tile) <= self.MIDDLE_SLACK and 0.0 <= tile.x + tile.width / 2 <= self._width:
                candidates.append(tile)
        factor = 1.0
        self._holders = []
        for tile in candidates:
            tile_factor = min(1.0, max(0.0, tile.scroll_factor(now)))
            if tile_factor < 1.0:
                self._holders.append(tile)
                factor = min(factor, tile_factor)
        return factor

    MIDDLE_SLACK = 0.5  # px: a centre this close to the middle has reached it

    def _brake_factor(self, dx: float, frames: float) -> float:
        """
        The fastest the strip may go, as a fraction of `dx`, so that the next
        tile that stops the scroll (Tile.stops_scroll) comes to rest with its
        centre in the middle of the screen. It slows down as hard as easing
        does ("scroll ease seconds" from full speed to a stop), starting just
        in time, and never passes the middle.
        """
        distances = [d for d in map(self._to_middle, (t for t in self._tiles if t.stops_scroll()))
                     if d >= -self.MIDDLE_SLACK]
        if not distances:
            return 1.0
        distance = max(0.0, min(distances))
        step = abs(dx)
        factor = distance / step  # not past the middle this step
        if self._ease_frames > 0:
            # Constant deceleration from full speed to 0 over ease_frames covers step / frames * ease_frames / 2 px
            factor = min(factor, math.sqrt(2.0 * distance * frames / (step * self._ease_frames)))
        return min(1.0, factor)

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

    def swap_now(self, tile: Tile) -> bool:
        """
        Swap one of this strip's tiles to another asset right away, through a
        transition; see TileSwapper.swap_now. While paused, it waits for the
        resume like every other swap.
        """
        if tile not in self._tiles:
            return False
        return self.swapper.swap_now(tile, self._now(self._time()))

    def roll_back(self, tile: Tile) -> bool:
        """
        Swap one of this strip's tiles back to its previous asset, through a
        transition; see TileSwapper.roll_back. While paused, it waits for the resume.
        """
        if tile not in self._tiles:
            return False
        return self.swapper.roll_back(tile)

    def hit_test(self, x: float, y: float) -> Optional[Tile]:
        """Check if the given (x, y) coordinates are within any tile in this layout."""
        for tile in self._tiles:
            if tile.hit_test(x, y):
                return tile
        return None

    def draw(self, painter: QPainter) -> None:
        for tile in self._tiles:
            slot = self.slot_rect(tile)
            if any(room.anchor is tile for room in self.rooms):
                # Tiles are drawn at whole pixels (rounded down), so this meets its neighbours exactly
                left, right = math.floor(slot.left()), math.floor(slot.right())
                slot = QRectF(left, 0.0, right - left, slot.height())
            Transitions.draw_tile(painter, tile, slot)
        for tile in self._tiles:  # over every tile, so neighbours don't cover them
            TileShaders.draw_overlays(painter, tile, self.slot_rect(tile))

    def removed(self):
        self.resume()
        self._frozen_tiles = []  # they're being discarded: don't start them again on thaw()
        for tile in self._tiles:
            Transitions.release(tile)
        self._tiles = []
        self._holders = []
        self._speed_factor = 1.0
        self.rooms = []
        self.swapper.cancel_all()
