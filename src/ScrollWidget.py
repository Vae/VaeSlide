"""
The screensaver widget's behaviour (ScrollWidgetMixin), shared by both
renderers, and the raster renderer (EndlessScrollWidget). The OpenGL
renderer is in ScrollWidgetGL.py, and VaeScroll.create_widget() picks one.
"""

import logging
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from src.AssetLibrary import AssetPools
from src.AssetLoader import AssetLoader
from src.FrameClock import REFERENCE_FPS, FrameClock
from src.FrameStats import FrameStats
from src.ImageCache import ImageCache
from src.ScrollLayer import LayerConfig, ScrollLayer, layer_heights, parse_layer_configs
from src.Settings import Settings, get_settings
from src.Tile import Tile, TileContext
from src.TileFocus import Backdrop, TileFocus, focus_config
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)


def load_layer_configs() -> List[LayerConfig]:
    """Layer configs from settings.json, falling back to the built-in defaults."""
    configs = parse_layer_configs(get_settings().get("layers"))
    if not configs:
        logger.error("No valid layers in settings.json; using default layers.")
        configs = parse_layer_configs(Settings.DEFAULTS["layers"])
    return configs


def archive_file(filename: str, archive_dir: str) -> bool:
    """Move `filename` into `archive_dir`, creating the folder if needed. Logs and returns False on failure."""
    try:
        # Without this, moving into a missing directory would rename the file instead
        os.makedirs(archive_dir, exist_ok=True)
        shutil.move(filename, archive_dir)
    except (OSError, shutil.Error) as e:
        logger.error("Failed to archive %s to %s: %s", filename, archive_dir, e)
        return False
    logger.info("Archived asset: %s -> %s", filename, archive_dir)
    return True


# The type checker should see the mixin as a QWidget, because it calls QWidget methods.
# At runtime it must stay a plain class: the Qt base comes from each subclass.
if TYPE_CHECKING:
    _MixinBase = QWidget
else:
    _MixinBase = object


class ScrollWidgetMixin(_MixinBase):
    """
    The main screensaver widget's behaviour, shared by the raster and OpenGL widgets.

    Draws several horizontally scrolling layers at different speeds to
    create a parallax effect. Each layer has its own tiles and overlaps
    the previous layer by a percentage of the screen height.

    Must come before the Qt base class, e.g. ``class X(ScrollWidgetMixin, QWidget)``.
    Subclasses call ``_paint_scene(painter)`` from their own paint hook.
    """

    RENDERER = ""
    VSYNCED = False  # whether frames are presented on vsync, so frame times can be snapped to it

    def __init__(self, fullscreen: bool, speed_scale: Optional[float] = None,
                 layers: Optional[List[LayerConfig]] = None, frame_stats: bool = False):
        super().__init__()
        self._frame_stats = FrameStats(self.RENDERER) if frame_stats else None

        self._fullscreen = fullscreen
        self._settings = get_settings()
        # Multiplier on every layer's speed; an explicit argument overrides settings.json
        self._speed_scale = speed_scale if speed_scale is not None else self._settings.get_number("global speed")
        self._image_cache = ImageCache()
        # Image decoding and scaling run on this pool so the GUI thread never blocks on disk
        self._asset_loader = AssetLoader(self._image_cache,
                                         self._settings.get_number("asset loader threads", int))
        # Covers every way out (window close, any-key quit) so queued loads are dropped
        app = QApplication.instance()
        assert app is not None, "create the QApplication first"
        app.aboutToQuit.connect(self._asset_loader.shutdown)

        # Gap and swap settings come from strip_config() in HorizontalStrip.py
        tile_ctx = TileContext(asset_loader=self._asset_loader)
        self._layers: List[ScrollLayer] = [
            ScrollLayer(cfg, tile_ctx) for cfg in (layers or load_layer_configs())
        ]
        # Each layer's band height as a fraction of the screen (see layer_heights)
        self._layer_heights = layer_heights([layer.config for layer in self._layers])

        # Background color visible in gaps (if any)
        self._bg_color = QColor("#0a0a0a")

        # The left-clicked tile while it's zoomed in (see TileFocus.py), and the blurred layers behind it
        self._focus: Optional[TileFocus] = None
        self._backdrop = Backdrop()

        self._configure_window()

        # Animation is time-based: each frame advances by the time it will be on screen.
        # What drives the frames differs per renderer; see _start_animation.
        self._clock = FrameClock(snap=self.VSYNCED)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_timer)
        self._start_animation()

        # Make the widget react to any input
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)

    # ------------------------------------------------------------------
    # Window / monitor setup
    # ------------------------------------------------------------------
    def _configure_window(self) -> None:
        if self._fullscreen:
            screens = QApplication.screens()
            if screens:
                # virtualGeometry covers the union of all monitors
                vg = screens[0].virtualGeometry()
                self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
                self.setGeometry(vg)
            else:
                self.showFullScreen()
        else:
            self.setWindowTitle("Endless Scroll — Test Mode")
            self.resize(1280, 720)

    # ------------------------------------------------------------------
    # Layer management
    # ------------------------------------------------------------------
    def build_layers(self, assets: AssetPools) -> None:
        """Give every layer the assets of its pools and types (see AssetLibrary.load_asset_pools)."""
        for index, layer in enumerate(self._layers):
            pools, types = layer.config.pools, layer.config.types
            unknown_pools = [p for p in pools or () if p not in assets.pools]
            if unknown_pools:
                logger.warning("Layer %d: no assets.json source has pool %s (known: %s); "
                               "it adds only the procedural tiles.", index,
                               ", ".join(map(repr, unknown_pools)), ", ".join(map(repr, assets.pools)) or "none")
            unknown = [t for t in types or () if t not in TILE_TYPES]
            if unknown:
                logger.warning("Layer %d: unknown tile type(s) %s in \"types\" (known: %s).",
                               index, ", ".join(map(repr, unknown)), ", ".join(map(repr, TILE_TYPES)))
            meta_tiles = assets.for_layer(pools, types)
            if not meta_tiles:
                logger.warning("Layer %d has no assets to show%s%s.", index,
                               f" in pools {list(pools)}" if pools is not None else "",
                               f" of types {list(types)}" if types is not None else "")
            layer.set_meta_tiles(meta_tiles)
        self._layout_layers()

    def _layout_layers(self) -> None:
        """
        Stack the layers vertically, each with its share of the screen height,
        so that layer i overlaps layer i-1 by overlap_i * screen height and the
        whole stack exactly fills the screen.
        """
        screen_w = self.width()
        screen_h = self.height()
        if screen_w <= 0 or screen_h <= 0 or not self._layers:
            return

        # Edges are rounded from exact positions, so the rounding never adds up into a gap
        y = 0.0
        for i, (layer, fraction) in enumerate(zip(self._layers, self._layer_heights, strict=True)):
            if i > 0:
                y -= layer.config.overlap * screen_h
            top, bottom = round(y), round(y + fraction * screen_h)
            layer.set_geometry(top, screen_w, max(1, bottom - top))
            y += fraction * screen_h

    # ------------------------------------------------------------------
    # Animation loop
    # ------------------------------------------------------------------
    def _refresh_period(self) -> float:
        """Seconds per display refresh of the screen the window is on (60 Hz if unknown)."""
        screen = self.screen()
        rate = screen.refreshRate() if screen is not None else 0.0
        return 1.0 / (rate if rate >= 20.0 else REFERENCE_FPS)

    def _start_animation(self) -> None:
        """Raster: a precise timer at the refresh rate. Not vsynced, so steps use real time."""
        self._timer.start(max(1, round(1000 * self._refresh_period())))

    def _on_timer(self) -> None:
        self._advance()

    def _advance(self) -> None:
        """Step the animation by the time since the last frame and repaint."""
        seconds = self._clock.advance(time.perf_counter(), self._refresh_period())
        self._tick(seconds * REFERENCE_FPS)

    def _tick(self, frames: float = 1.0) -> None:
        """Advance everything by `frames` reference frames (1/60 s each) and repaint."""
        # Hand finished background loads to their tiles before moving anything
        self._asset_loader.process_completed()
        for layer in self._layers:
            layer.tick(self._speed_scale, frames)
        if self._focus is not None and self._focus.advance(frames / REFERENCE_FPS):
            self._end_focus()
        self.update()  # trigger repaint

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def _paint_scene(self) -> None:
        """Paint every layer onto this widget; called from the subclass's paint hook."""
        start = time.perf_counter()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), self._bg_color)

        focus = self._focus
        if focus is None:
            self._paint_layers(painter)
        else:
            self._paint_focus(painter, focus)

        painter.end()
        if self._frame_stats:
            self._frame_stats.record(start, time.perf_counter(), self._clock.late_frames)

    def _paint_layers(self, painter: QPainter) -> None:
        for layer in self._layers:  # back to front
            layer.draw(painter)

    def _paint_focus(self, painter: QPainter, focus: TileFocus) -> None:
        """The layers, the blurred backdrop fading in over them, and the zoomed tile on top."""
        amount = focus.amount
        if amount < 1.0 or focus.config.blur <= 0:
            self._paint_layers(painter)  # hidden under the backdrop once it's fully in
        if focus.config.blur > 0:
            # Re-render only while the layers still move: once stopped, they stay as they are
            moving = any(layer.layout.speed_factor > 0 for layer in self._layers)
            if moving or self._backdrop.image is None:
                self._backdrop.update(self.width(), self.height(), focus.config.blur, self._paint_layers)
        self._backdrop.draw(painter, QRectF(self.rect()), amount, focus.config.dim)
        focus.draw_tile(painter)

    # ------------------------------------------------------------------
    # Tile focus (left click)
    # ------------------------------------------------------------------
    def _start_focus(self, tile: Tile, layer: ScrollLayer, position: QPointF) -> None:
        """Zoom `tile` to fill the screen under `position`, stopping and blurring everything else."""
        focus = TileFocus(tile, layer, self._screen_rect_at(position))
        for each in self._layers:
            each.pause(tile if each is layer else None)
        tile.set_detail_height(round(focus.target.height()))
        self._backdrop.image = None
        self._focus = focus

    def _end_focus(self) -> None:
        """The zoom is back out: let everything move again."""
        focus = self._focus
        if focus is None:
            return
        self._focus = None
        focus.tile.set_detail_height(None)
        for layer in self._layers:
            layer.resume()
        self._backdrop.image = None

    def _screen_rect_at(self, position: QPointF) -> QRectF:
        """The monitor under `position` (widget coordinates), within this widget; the whole widget if unknown."""
        whole = QRectF(self.rect())
        screen = QGuiApplication.screenAt(self.mapToGlobal(position.toPoint()))
        if screen is None:
            return whole
        geometry = screen.geometry()
        rect = QRectF(QPointF(self.mapFromGlobal(geometry.topLeft())), geometry.size().toSizeF())
        rect = rect.intersected(whole)
        return rect if not rect.isEmpty() else whole

    def resizeEvent(self, event) -> None:  # noqa: N802
        """Re-scale and re-flow every layer when the window is resized."""
        super().resizeEvent(event)
        self._layout_layers()

    # ------------------------------------------------------------------
    # Close on any input (screensaver behaviour)
    # ------------------------------------------------------------------
    def keyPressEvent(self, event) -> None:  # noqa: N802
        self._shutdown()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._focus is not None:
            # While a tile is zoomed in, clicks are about that tile
            if event.button() == Qt.MouseButton.LeftButton:
                self._focus.leave()
                return
            if event.button() == Qt.MouseButton.MiddleButton and self._settings.get("archive on middle click"):
                self._archive_tile(self._focus.tile)
                return
            if event.button() == Qt.MouseButton.RightButton:
                return  # swapping the zoomed tile would end the zoom; ignore it rather than quit
        # Hit test all layers from front to back
        for layer in reversed(self._layers):
            tile = layer.hit_test(event.position().x(), event.position().y())
            if tile and event.button() == Qt.MouseButton.LeftButton:
                logger.info("Clicked tile: %s", tile.describe())
                if focus_config().enabled and self._focus is None:
                    self._start_focus(tile, layer, event.position())
                return
            if tile and event.button() == Qt.MouseButton.RightButton:
                self._swap_tile(tile, layer)
                return
            if (tile and event.button() == Qt.MouseButton.MiddleButton
                    and self._settings.get("archive on middle click")):
                self._archive_tile(tile)
                return

        self._shutdown()

    def _swap_tile(self, tile: Tile, layer: ScrollLayer) -> None:
        """Right click: swap the tile to another asset now, through a transition."""
        if layer.layout.swap_now(tile):
            logger.info("Swapping tile: %s", tile.describe())
        else:
            logger.info("Tile %s has nothing to swap to: no other asset has its shape.",
                        tile.meta_tile.resource_filename)

    def _archive_tile(self, tile: Tile) -> None:
        """Middle click: archive the tile's file."""
        if Path(tile.meta_tile.resource_filename).is_file():
            self._archive(tile.meta_tile.resource_filename)
        else:
            # e.g. procedural maze tiles have no file; don't fall through to quitting
            logger.info("Tile %s has no file to archive.", tile.meta_tile.resource_filename)

    def _archive(self, filename: str) -> None:
        """Move an asset into the archive directory configured in settings.json."""
        archive_dir = self._settings.get("archive directory")
        if not archive_dir:
            logger.warning("Cannot archive %s: no \"archive directory\" set in settings.json.", filename)
            return
        archive_file(filename, archive_dir)

    def wheelEvent(self, event) -> None:  # noqa: N802
        """Wheel up speeds up the layer under the cursor; wheel down slows it down."""
        notches = event.angleDelta().y() / 120.0  # 120 = one standard wheel notch
        if notches == 0:
            return

        y = event.position().y()
        # Front to back, so the visible layer wins where layers overlap
        for index in reversed(range(len(self._layers))):
            layer = self._layers[index]
            if layer.contains_y(y):
                old_speed = layer.speed
                layer.adjust_speed(notches * self._settings.get_number("wheel speed step"))
                logger.info("Layer %d speed: %.2f -> %.2f px/frame (x%.2f global speed)",
                            index, old_speed, layer.speed, self._speed_scale)
                return

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        self._shutdown()

    def dropEvent(self, event) -> None:  # noqa: N802
        self._shutdown()

    def _shutdown(self) -> None:
        self._timer.stop()
        QApplication.quit()


class EndlessScrollWidget(ScrollWidgetMixin, QWidget):
    """Raster renderer: QPainter on a plain QWidget, all on the CPU."""

    RENDERER = "raster"

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self._paint_scene()
