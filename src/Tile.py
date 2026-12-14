from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, List, Optional

from PySide6.QtGui import QPainter

from src import TileShaders

if TYPE_CHECKING:
    from src.AssetLoader import AssetLoader
    from src.AssetPicker import AssetPicker
    from src.MediaHistory import MediaHistory
    from src.TileShaders import TileShader
    from src.Transitions import ActiveTransition, Transition


@dataclass(eq=False)  # compared and hashed by identity, so it can key per-strip weight tables
class MetaTile:
    """
    One asset in the selection pool. Shared by every strip and never modified;
    each strip's AssetPicker tracks its own current weight.
    """
    weight: float  # starting selection weight
    type: str

    width: int
    height: int

    resource_filename: str
    json_filename: str

    # Times the file was shown before this run, from .media_cache.json (AssetLibrary.with_uses).
    # None = not tracked: procedural tiles, which aren't files
    uses: Optional[int] = None


@dataclass(frozen=True)
class TileContext:
    """Shared services handed to every tile constructor by its strip."""
    asset_loader: Optional["AssetLoader"] = None  # background image loading (TileImage)
    gpu: bool = False  # painting with OpenGL, so tile shaders run and can need larger content (detail_scale)
    history: Optional["MediaHistory"] = None  # records every asset shown (.media_history.txt); None = not recorded
    # The assets of the pools of the strip (or single mode) making the tile, before its "types" filter, for a
    # tile that shows some inside itself (a 3D maze's start image). Each strip hands its tiles a copy of the
    # context with its own (HorizontalStrip.content_pool)
    pool: Optional["AssetPicker"] = None


class Tile:
    """
    A single tile being scrolled across the screen.

    Subclasses set TYPE (the MetaTile.type they handle) and SCANNER (their
    AssetScanner class), and are listed in src/TileTypes.py.
    """
    TYPE: ClassVar[str] = ""
    SCANNER: ClassVar[Optional[type]] = None  # AssetScanner subclass that builds this type's MetaTiles

    x: float  # left-edge position in pixels (can be fractional)
    meta_tile: MetaTile  # just in case

    def __init__(self, meta_tile: MetaTile, x: float, h: int, ctx: TileContext):
        self.x = x
        self.meta_tile = meta_tile
        self._height = h
        # time.monotonic() when the tile last came on screen; None while off screen
        self.visible_since: float | None = None
        # Random on-screen seconds before a swap, picked by the strip each time the clock starts
        self.swap_after: float | None = None
        # Set when the tile's asset could not be loaded; it will never become ready
        self.load_failed = False
        # Set while this tile is transitioning in over the tile it replaced (src/Transitions.py)
        self.transition: Optional["ActiveTransition"] = None
        # The transition chosen when this tile was requested as a replacement, preparing while it
        # loads (Transitions.plan); begin() runs it. None = none chosen yet
        self.planned_transition: Optional["Transition"] = None
        # GPU effects drawn over this tile, in order (src/TileShaders.py); assigned by the strip
        self.shaders: List["TileShader"] = []
        # Seconds this tile's clock runs ahead of its strip's, from running while the strip was
        # paused (the focused tile; see HorizontalStrip.pause)
        self.clock_lead = 0.0
        # The assets this tile's place showed before it, oldest first: a swap hands it on with the old
        # asset added, and rolling back (the minus key) goes to the last one (see TileSwapper)
        self.history: List[MetaTile] = []
        # Set once the tile has been shown and its asset added to the media history (MediaHistory.py)
        self.recorded = False
        # The whole tile is on screen (or it covers the screen). The strip sets it each frame before
        # tick(), for a tile that waits until it can be seen whole (a 3D maze's start image)
        self.fully_visible = True

    def describe(self) -> str:
        """One-line description, logged when the tile is left-clicked."""
        return self.meta_tile.resource_filename

    def tick(self, now: float, visible: bool) -> None:
        """
        Called once per frame by the strip. `now` is time.monotonic(), and
        `visible` is True when any part of the tile is on screen. Animated tiles override it.
        """
        pass

    def is_ready(self) -> bool:
        """True once the tile has content to draw (assets load asynchronously)."""
        return True

    @classmethod
    def can_select(cls, replacing: "Tile | None" = None) -> bool:
        """
        Hard limit: False if no new tile of this type may be created right now.
        `replacing` is a tile that a swap is about to remove, so it shouldn't
        count against a cap.
        """
        return True

    @classmethod
    def selection_weight_multiplier(cls) -> float:
        """
        Multiplier applied to the weight of every asset of this tile type when
        picking the next asset. Lets a type adjust its odds from live state,
        e.g. how many tiles of that type are currently loaded.
        """
        return 1.0

    def swap_seconds(self, default: tuple[float, float]) -> tuple[float, float]:
        """
        (min, max) on-screen seconds before this tile is swapped; the strip
        picks a random time in this range. max <= 0 means never.
        `default` is the strip's top-level "tile swap seconds". Subclasses
        can override it with a value from their own settings section.
        """
        return default

    def can_swap(self) -> bool:
        """False while the tile must not be swapped out yet (e.g. a video mid-playthrough)."""
        return True

    def can_leave(self) -> bool:
        """
        Like can_swap(), but for single mode: False while the one tile on
        screen should stay for now. Override it for a tile that never swaps
        on a strip, or single mode would never move on from it.
        """
        return self.can_swap()

    def scroll_factor(self, now: float) -> float:
        """
        How fast this tile lets its strip scroll while it's on screen: 1.0 =
        normal speed, 0.0 = stopped, in between = slowed down. The strip asks
        once the tile's centre reaches the middle of the screen, and keeps
        asking while it holds the scroll and its centre is on screen. The
        strip eases between speeds; to stop with the tile in the middle, also
        override stops_scroll. `now` is the strip's clock.
        """
        return 1.0

    def stops_scroll(self) -> bool:
        """
        True while the tile will stop its strip (a scroll_factor of 0) once its
        centre reaches the middle of the screen, so the strip slows down in time
        to stop it there. Unlike scroll_factor, asking has no side effects.
        """
        return False

    def playback_length(self) -> float:
        """Seconds of media the tile plays through (a video's length), or 0 if none or not known yet."""
        return 0.0

    def played_through(self) -> bool:
        """True once the tile's media has played to the end at least once (always, without media)."""
        return True

    def holds_focus(self) -> bool:
        """
        True while the tile, zoomed in by a left click, should stay zoomed past
        the usual "tile focus" seconds, to show something through to its end
        (a 3D maze reaching its dance floor). The focus waits at most "tile
        focus"."hold max seconds". Long videos wait through played_through()
        instead.
        """
        return False

    def set_paused(self, paused: bool) -> None:
        """
        Pause or resume playback that doesn't follow the strip's clock (e.g. a
        video's player). Animation driven by tick() pauses by itself, because a
        paused strip stops its clock.
        """

    def set_detail_height(self, height: Optional[int]) -> None:
        """
        A hint that the tile is being shown `height` px tall (zoomed in, by the
        tile focus or a shader), so it can draw from sharper content; None goes
        back to its own height. Called by HorizontalStrip.request_detail. The
        tile still draws in its own rectangle; the painter does the scaling.
        """

    def draw(self, painter: QPainter):
        """Draw the tile's own content. Subclasses override this; everyone else calls paint()."""
        pass

    def content_key(self) -> object:
        """
        A value that changes whenever draw() would draw different pixels
        (apart from moving with x). Shaders keep the tile's texture while it
        stays the same instead of redrawing it every frame. None (the
        default) means "unknown": the texture is redrawn every frame.
        """
        return None

    def paint(self, painter: QPainter) -> None:
        """Draw the tile with its shader effects (plain draw() when it has none or GL is off)."""
        TileShaders.draw(painter, self)

    def hit_test(self, x: float, y: float) -> bool:
        """Check if the given (x, y) coordinates are within the tile."""
        return self.x <= x <= self.right and 0 <= y <= self.height

    @property
    def width(self) -> int:
        return int(self.meta_tile.width * self._height / self.meta_tile.height)

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def height(self) -> int:
        return self._height

    def set_height(self, target_h: int):
        self._height = target_h

    def removed(self):
        pass
