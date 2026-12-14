"""
The screensaver widget's behaviour (ScrollWidgetMixin), shared by both
renderers, and the raster renderer (EndlessScrollWidget). The OpenGL
renderer is in ScrollWidgetGL.py, and VaeScroll.create_widget() picks one.
"""

import logging
import time
from collections import Counter
from typing import TYPE_CHECKING, List, Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from src.AssetArchive import archive_tile
from src.AssetLibrary import AssetPools
from src.AssetLoader import AssetLoader
from src.FrameClock import REFERENCE_FPS, FrameClock
from src.FrameStats import FrameStats
from src.GlobalEffects import GlobalEffects
from src.ImageCache import ImageCache
from src.MediaHistory import MediaHistory
from src.ScrollLayer import LayerConfig, ScrollLayer, layer_heights, parse_layer_configs
from src.Settings import SettingsError, get_settings
from src.SingleScene import SingleScene
from src.Stopwatch import begin_frame, timed
from src.Tile import MetaTile, Tile, TileContext
from src.TileFocus import Backdrop, TileFocus, focus_config
from src.TileTypes import TILE_TYPES

logger = logging.getLogger(__name__)

MODES = ("layers", "single")  # the "mode" setting


def load_mode() -> str:
    """The "mode" setting. SettingsError if it's invalid."""
    mode = get_settings().get("mode")
    if mode not in MODES:
        raise SettingsError(f"Setting \"mode\" must be one of {', '.join(map(repr, MODES))}, got {mode!r}.")
    return mode


def load_layer_configs() -> List[LayerConfig]:
    """Layer configs from settings.json. SettingsError if they're invalid."""
    return parse_layer_configs(get_settings().get("layers"))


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

    In single mode there are no layers: `_single`, a SingleScene, shows one
    tile at a time instead.

    Must come before the Qt base class, e.g. ``class X(ScrollWidgetMixin, QWidget)``.
    Subclasses call ``_paint_scene(painter)`` from their own paint hook.
    """

    RENDERER = ""
    VSYNCED = False  # whether frames are presented on vsync, so frame times can be snapped to it

    def __init__(self, fullscreen: bool, speed_scale: Optional[float] = None,
                 layers: Optional[List[LayerConfig]] = None, frame_stats: bool = False,
                 mode: Optional[str] = None, media_history: Optional[MediaHistory] = None):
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
        self._exit_reason: Optional[str] = None  # why the app is exiting, once it is (see _log_exit)
        app.aboutToQuit.connect(self._on_about_to_quit)

        # Gap and swap settings come from strip_config() in HorizontalStrip.py
        # media_history: main() passes one, so tests never write to the user's .media_history.txt
        tile_ctx = TileContext(asset_loader=self._asset_loader, gpu=self.RENDERER == "opengl", history=media_history)
        # Single mode's scene, in place of the layers; None in layers mode
        self._single = SingleScene(tile_ctx) if (mode or load_mode()) == "single" else None
        self._layers: List[ScrollLayer] = [] if self._single is not None else [
            ScrollLayer(cfg, tile_ctx) for cfg in (layers or load_layer_configs())
        ]
        # Each layer's band height as a fraction of the screen (see layer_heights)
        self._layer_heights = layer_heights([layer.config for layer in self._layers])

        # Background color visible in gaps (if any)
        self._bg_color = QColor("#0a0a0a")

        # The left-clicked tile while it's zoomed in (see TileFocus.py), and the blurred layers behind it
        self._focus: Optional[TileFocus] = None
        self._backdrop = Backdrop()
        # Effects over the whole screen, such as a water drop (see GlobalEffects.py)
        self._effects = GlobalEffects()

        self._configure_window()

        # Animation is time-based: each frame advances by the time it will be on screen.
        # What drives the frames differs per renderer; see _start_animation.
        self._clock = FrameClock(snap=self.VSYNCED)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_timer)
        self._tick_errors = 0  # exceptions caught in _tick (see _log_tick_error)
        # Minimised: nothing animates or plays until it's shown again (see _set_background)
        self._in_background = False
        self._was_active = False  # the window has been the active one (see changeEvent)
        self._start_animation()

        # The cursor hides once the mouse has stood still this long (see mouseMoveEvent)
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setSingleShot(True)
        self._cursor_timer.timeout.connect(self._hide_cursor)
        self._cursor_seconds = max(0.0, self._settings.get_number("hide cursor seconds"))
        self._last_cursor: Optional[QPointF] = None  # where the last move ended, in global coordinates
        self._restart_cursor_timer()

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
        """Give every layer (or single mode) the assets of its pools and types (see AssetLibrary.load_asset_pools)."""
        if self._single is not None:
            config = self._single.config
            self._single.set_meta_tiles(self._assets_for("Single mode", assets, config.pools, config.types),
                                        assets.content_for(config.pools))
        for index, layer in enumerate(self._layers):
            layer.set_meta_tiles(self._assets_for(f"Layer {index}", assets, layer.config.pools, layer.config.types),
                                 assets.content_for(layer.config.pools))
        self._layout_layers()

    @staticmethod
    def _assets_for(name: str, assets: AssetPools, pools: Optional[Sequence[str]],
                    types: Optional[Sequence[str]]) -> List[MetaTile]:
        """The assets of these pools and types, with a warning for what doesn't exist. `name` is who they're for."""
        unknown_pools = [p for p in pools or () if p not in assets.pools]
        if unknown_pools:
            logger.warning("%s: no assets.json source has pool %s (known: %s); "
                           "it adds only the procedural tiles.", name,
                           ", ".join(map(repr, unknown_pools)), ", ".join(map(repr, assets.pools)) or "none")
        unknown = [t for t in types or () if t not in TILE_TYPES]
        if unknown:
            logger.warning("%s: unknown tile type(s) %s in \"types\" (known: %s).",
                           name, ", ".join(map(repr, unknown)), ", ".join(map(repr, TILE_TYPES)))
        meta_tiles = assets.for_layer(pools, types)
        if not meta_tiles:
            logger.warning("%s has no assets to show%s%s.", name,
                           f" in pools {list(pools)}" if pools is not None else "",
                           f" of types {list(types)}" if types is not None else "")
        return meta_tiles

    def _layout_layers(self) -> None:
        """
        Stack the layers vertically, each with its share of the screen height,
        so that layer i overlaps layer i-1 by overlap_i * screen height and the
        whole stack exactly fills the screen. Single mode's scene gets all of it.
        """
        screen_w = self.width()
        screen_h = self.height()
        if screen_w <= 0 or screen_h <= 0:
            return
        if self._single is not None:
            self._single.resize(screen_w, screen_h)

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
        if self._in_background:
            return  # e.g. a frame already queued when the window was minimised
        seconds = self._clock.advance(time.perf_counter(), self._refresh_period())
        with timed("animate"):
            self._tick(seconds * REFERENCE_FPS)

    def _tick(self, frames: float = 1.0) -> None:
        """
        Advance everything by `frames` reference frames (1/60 s each) and repaint.

        An exception here must not escape: Qt would log it and call the next
        frame, which would fail the same way before reaching update(), freezing
        the whole screen while input still works. So each part is guarded, a
        failing layer is rebuilt, and the repaint always happens.
        """
        try:
            try:
                # Hand finished background loads to their tiles before moving anything
                with timed("finished loads"):
                    self._asset_loader.process_completed()
            except Exception:
                self._log_tick_error("Loading a tile failed")
            if self._single is not None:
                try:
                    with timed("single tile"):
                        self._single.tick()
                except Exception:
                    self._log_tick_error("The single tile failed; starting over with another")
                    self._single.removed()
            for index, layer in enumerate(self._layers):
                try:
                    with timed(f"layer {index}"):
                        layer.tick(self._speed_scale, frames)
                except Exception:
                    self._log_tick_error(f"Layer {index} failed; rebuilding it")
                    self._rebuild_layer(index, layer)
            focus = self._focus
            if focus is not None:
                try:
                    done = focus.advance(frames / REFERENCE_FPS)
                except Exception:
                    self._log_tick_error("Zooming a tile failed; ending the zoom")
                    done = True
                if done:
                    self._end_focus()
            try:
                # No new effects start while a tile is zoomed in; running ones play out
                self._effects.tick(frames / REFERENCE_FPS, QRectF(self.rect()), may_start=focus is None)
            except Exception:
                self._log_tick_error("A global effect failed; dropping the running ones")
                self._effects.release()
        finally:
            self.update()  # trigger repaint

    # The first few errors are logged with their traceback, then only every Nth,
    # so an error that repeats every frame can't flood the log
    TICK_ERRORS_LOGGED = 5
    TICK_ERRORS_EVERY = 600

    def _log_tick_error(self, message: str) -> None:
        self._tick_errors += 1
        count = self._tick_errors
        if count <= self.TICK_ERRORS_LOGGED or count % self.TICK_ERRORS_EVERY == 0:
            logger.exception("%s (error %d in the frame loop)", message, count)

    def _rebuild_layer(self, index: int, layer: ScrollLayer) -> None:
        """Drop every tile of a layer whose tick raised, so the state that raised goes too, and refill it."""
        strip = layer.layout
        try:
            strip.removed()
            strip.cull_and_fill()
            focus = self._focus
            if focus is not None and focus.layer is not layer:
                layer.pause()  # removed() resumed it; the zoom keeps the other layers still
        except Exception:
            self._log_tick_error(f"Rebuilding layer {index} failed")

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def _begin_frame(self, gpu: str = "") -> None:
        """Call first in the subclass's paint hook: the last frame ends here, and is logged if it was slow."""
        begin_frame(gpu, self._describe_scene)

    def _describe_scene(self) -> str:
        """What's on screen, for the slow frame log."""
        if self._single is not None:
            return self._single.describe()
        tiles = [tile for layer in self._layers for tile in layer.layout.tiles]
        swapping = sum(tile.transition is not None for tile in tiles)
        waiting = sum(len(layer.layout.swapper.pending) for layer in self._layers)
        parts = [", ".join(f"{n} {kind}" for kind, n in Counter(t.meta_tile.type for t in tiles).items()) + " tiles"]
        parts += [f"{swapping} in a transition"] if swapping else []
        parts += [f"{waiting} waiting to swap"] if waiting else []
        parts += [f"zoomed on {self._focus.tile.describe()}"] if self._focus is not None else []
        return ", ".join(parts)

    def _paint_scene(self) -> None:
        with timed("paint"):
            self._paint_frame()

    def _paint_frame(self) -> None:
        """Paint every layer, then the global effects, onto this widget; called from the subclass's paint hook."""
        start = time.perf_counter()
        painter = QPainter(self)
        # Always end the painter: one left active on the widget would make every later paint fail
        try:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.fillRect(self.rect(), self._bg_color)

            focus = self._focus
            if self._single is not None:
                self._single.draw(painter)
            elif focus is None:
                self._paint_layers(painter)
            else:
                self._paint_focus(painter, focus)
            with timed("global effects"):
                self._effects.draw(painter)  # over everything painted so far
        finally:
            with timed("finish painting"):
                painter.end()
        if self._frame_stats:
            self._frame_stats.record(start, time.perf_counter(), self._clock.late_frames)

    def _paint_layers(self, painter: QPainter) -> None:
        for index, layer in enumerate(self._layers):  # back to front
            with timed(f"layer {index}"):
                layer.draw(painter)

    def _paint_focus(self, painter: QPainter, focus: TileFocus) -> None:
        """The layers, the blurred backdrop fading in over them, and the zoomed tile on top."""
        amount, blur, rect = focus.amount, focus.config.blur, QRectF(self.rect())
        # Make the backdrop again only while the layers still move: once stopped, they stay as they are
        moving = any(layer.layout.speed_factor > 0 for layer in self._layers)
        update = blur > 0 and (moving or not self._backdrop.ready)
        if amount < 1.0 or blur <= 0 or update:  # else they're hidden under the backdrop
            self._paint_layers(painter)
        if update:
            with timed("update backdrop"):
                self._backdrop.update(painter, rect, blur, self._paint_layers)  # from the layers just painted
        with timed("draw backdrop"):
            self._backdrop.draw(painter, rect, amount, focus.config.dim)
        with timed("zoomed tile"):
            focus.draw_tile(painter)

    # ------------------------------------------------------------------
    # Tile focus (left click)
    # ------------------------------------------------------------------
    def _start_focus(self, tile: Tile, layer: ScrollLayer, position: QPointF) -> None:
        """Zoom `tile` to fill the screen under `position`, stopping and blurring everything else."""
        focus = TileFocus(tile, layer, self._screen_rect_at(position))
        for each in self._layers:
            each.pause(tile if each is layer else None)
        layer.layout.request_detail(tile, focus.target.height())
        self._backdrop.clear()
        self._focus = focus

    def _end_focus(self) -> None:
        """The zoom is back out: let everything move again."""
        focus = self._focus
        if focus is None:
            return
        self._focus = None
        focus.layer.layout.request_detail(focus.tile)
        for layer in self._layers:
            layer.resume()
        self._backdrop.clear()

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

    # ------------------------------------------------------------------
    # Switching away (e.g. Alt+Tab)
    # ------------------------------------------------------------------
    def changeEvent(self, event) -> None:  # noqa: N802
        """
        Fullscreen, losing focus (switching to another window) minimises the
        window, which is always on top and would cover the other one. While
        minimised, in either mode, everything is frozen (see _set_background).
        """
        super().changeEvent(event)
        kind = event.type()
        if kind == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                self._was_active = True
            elif self._fullscreen and self._was_active:
                # Not from inside the event that reports it: Windows is still switching
                QTimer.singleShot(0, self._minimize_if_inactive)
        elif kind == QEvent.Type.WindowStateChange:
            self._set_background(self.isMinimized())

    def _minimize_if_inactive(self) -> None:
        if not self.isActiveWindow() and not self.isMinimized() and self._exit_reason is None:
            logger.info("Another window was activated; minimising.")
            self.showMinimized()

    def _set_background(self, background: bool) -> None:
        """
        Minimised: stop the frames and freeze every layer (or single mode), so
        nothing plays and no time passes for the scene. Shown again: carry on
        exactly from where it stopped.
        """
        if background == self._in_background:
            return
        self._in_background = background
        if background:
            logger.info("Minimised: pausing everything.")
            self._timer.stop()
            for layer in self._layers:
                layer.layout.freeze()
            if self._single is not None:
                self._single.freeze()
            return
        logger.info("Shown again: carrying on.")
        for layer in self._layers:
            layer.layout.thaw()
        if self._single is not None:
            self._single.thaw()
        self._clock.reset()  # the time away isn't a dropped frame to catch up on
        self._resume_animation()

    def _resume_animation(self) -> None:
        """Restart the frames _set_background stopped."""
        self._timer.start()  # with the interval _start_animation gave it
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        """Re-scale and re-flow every layer when the window is resized."""
        super().resizeEvent(event)
        self._layout_layers()

    # ------------------------------------------------------------------
    # Close on any input (screensaver behaviour)
    # ------------------------------------------------------------------
    # Keys that do nothing alone, so shortcuts like Alt+Tab, Win+Tab or the Start menu work.
    # The key pressed with them still quits (Tab doesn't arrive: Windows takes Alt+Tab).
    MODIFIER_KEYS = frozenset({Qt.Key.Key_Alt, Qt.Key.Key_AltGr, Qt.Key.Key_Control, Qt.Key.Key_Shift,
                               Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R})
    # Media and volume keys, meant for whatever is playing music: Windows acts on them, the slideshow
    # ignores them. Not the keyboard's Pause/Break key, an ordinary key that quits
    MEDIA_KEYS = frozenset({
        Qt.Key.Key_VolumeDown, Qt.Key.Key_VolumeUp, Qt.Key.Key_VolumeMute,
        Qt.Key.Key_MediaPlay, Qt.Key.Key_MediaPause, Qt.Key.Key_MediaTogglePlayPause, Qt.Key.Key_MediaStop,
        Qt.Key.Key_MediaPrevious, Qt.Key.Key_MediaNext, Qt.Key.Key_MediaLast, Qt.Key.Key_MediaRecord, Qt.Key.Key_Play,
        Qt.Key.Key_AudioRewind, Qt.Key.Key_AudioRepeat, Qt.Key.Key_AudioRandomPlay, Qt.Key.Key_AudioCycleTrack,
        Qt.Key.Key_BassBoost, Qt.Key.Key_BassUp, Qt.Key.Key_BassDown, Qt.Key.Key_TrebleUp, Qt.Key.Key_TrebleDown,
        Qt.Key.Key_MicMute, Qt.Key.Key_MicVolumeUp, Qt.Key.Key_MicVolumeDown, Qt.Key.Key_LaunchMedia,
    })

    def keyPressEvent(self, event) -> None:  # noqa: N802
        """
        Minus (either one) rolls the tile under the cursor back. A modifier key
        alone, or a media or volume key, does nothing. Any other key quits.
        """
        if event.key() in self.MODIFIER_KEYS or event.key() in self.MEDIA_KEYS:
            return
        if event.key() == Qt.Key.Key_Minus:
            with timed("key"):
                self._roll_back_at(self._cursor_position())
            return
        self.shutdown(f"key pressed ({_key_name(event)})")

    def _cursor_position(self) -> QPointF:
        """Where the mouse cursor is, in widget coordinates."""
        return QPointF(self.mapFromGlobal(QCursor.pos()))

    def _roll_back_at(self, position: QPointF) -> None:
        """Roll the tile at `position` back to its previous asset; in single mode, the one tile, wherever it is."""
        if self._single is not None:
            self._single.roll_back()
            return
        if self._focus is not None:
            # Like a right click: swapping the zoomed tile would end the zoom
            logger.info("Rolling back is off while a tile is zoomed in.")
            return
        hit = self._tile_at(position)
        if hit is None:
            logger.info("Minus pressed at (%.0f, %.0f): no tile there, nothing to roll back.", position.x(), position.y())
            return
        tile, layer = hit
        layer.layout.roll_back(tile)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        button = event.button()
        with timed("click"):
            if self._single is not None and self._click_single(button):
                return
            if self._focus is not None and self._click_while_focused(button):
                return
            if self._click_tile(button, event.position()):
                return
            position = event.position()
            where = f"{button.name} clicked at ({position.x():.0f}, {position.y():.0f})"
            if self._has_function(button):
                logger.info("%s: no tile there, nothing to do.", where)  # a near miss shouldn't quit
                return
            self.shutdown(where)  # any other button quits, like any key

    def _has_function(self, button: Qt.MouseButton) -> bool:
        """True for the buttons that do something to a tile (see _click_tile). They never quit, wherever they click."""
        if button == Qt.MouseButton.MiddleButton:
            return bool(self._settings.get("archive on middle click"))
        return button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton)

    def _click_while_focused(self, button: Qt.MouseButton) -> bool:
        """While a tile is zoomed in, clicks are about that tile. True if handled."""
        assert self._focus is not None
        if button == Qt.MouseButton.LeftButton:
            self._focus.leave()  # anywhere
            return True
        if button == Qt.MouseButton.MiddleButton and self._has_function(button):
            archive_tile(self._focus.tile, self._settings.get("archive directory"))
            return True
        # Swapping the zoomed tile would end the zoom; ignore it rather than quit
        return button == Qt.MouseButton.RightButton

    def _click_single(self, button: Qt.MouseButton) -> bool:
        """
        Single mode: clicks are about the one tile, wherever they land. Right:
        change it now. Middle: archive its file, if enabled. Left does nothing yet.
        True unless the button has no function at all.
        """
        assert self._single is not None
        if not self._has_function(button):
            return False
        tile = self._single.tile
        if button == Qt.MouseButton.RightButton:
            if self._single.next_tile():
                logger.info("Changing tile: %s", tile.describe() if tile is not None else "none yet")
            else:
                logger.info("There is no other asset to change to.")
        elif button == Qt.MouseButton.MiddleButton and tile is not None:
            archive_tile(tile, self._settings.get("archive directory"))
        return True

    def _click_tile(self, button: Qt.MouseButton, position: QPointF) -> bool:
        """
        Left: log the tile and zoom it (see TileFocus). Right: swap it now.
        Middle: archive its file, if enabled. True if the click was on a tile
        and did one of these.
        """
        hit = self._tile_at(position)
        if hit is None:
            return False
        tile, layer = hit
        if button == Qt.MouseButton.LeftButton:
            logger.info("Clicked tile: %s", tile.describe())
            if focus_config().enabled and self._focus is None:
                self._start_focus(tile, layer, position)
            return True
        if button == Qt.MouseButton.RightButton:
            if layer.layout.swap_now(tile):
                logger.info("Swapping tile: %s", tile.describe())
            else:
                logger.info("Tile %s has nothing to swap to: no other asset has its shape.",
                            tile.meta_tile.resource_filename)
            return True
        if button == Qt.MouseButton.MiddleButton and self._has_function(button):
            archive_tile(tile, self._settings.get("archive directory"))
            return True  # even when it can't, rather than quit
        return False

    def _tile_at(self, position: QPointF) -> Optional[Tuple[Tile, ScrollLayer]]:
        """The tile under `position` and its layer, front layers first."""
        for layer in reversed(self._layers):
            tile = layer.hit_test(position.x(), position.y())
            if tile is not None:
                return tile, layer
        return None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        """Moving the mouse shows the cursor again, until it stands still for "hide cursor seconds"."""
        position = event.globalPosition()
        # Qt can send a move without one (e.g. when the cursor changes); only a real move counts
        if position == self._last_cursor:
            return
        self._last_cursor = position
        self.unsetCursor()
        self._restart_cursor_timer()

    def _restart_cursor_timer(self) -> None:
        if self._cursor_seconds > 0:
            self._cursor_timer.start(max(1, round(1000 * self._cursor_seconds)))

    def _hide_cursor(self) -> None:
        self.setCursor(Qt.CursorShape.BlankCursor)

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
        self.shutdown("something was dragged over the window")

    def dropEvent(self, event) -> None:  # noqa: N802
        self.shutdown("something was dropped on the window")

    def closeEvent(self, event) -> None:  # noqa: N802
        # Quitting closes the window too, but then the reason has been logged already
        self._log_exit("the window was closed" + (" (e.g. Alt+F4 or the taskbar)" if event.spontaneous() else ""))
        super().closeEvent(event)

    def shutdown(self, reason: str) -> None:
        """Quit the app; `reason` goes in the log."""
        self._log_exit(reason)
        self._timer.stop()
        QApplication.quit()

    def _log_exit(self, reason: str) -> None:
        """Log why the app is exiting. Only the first reason counts: the rest follows from it."""
        if self._exit_reason is None:
            self._exit_reason = reason
            logger.info("Exiting: %s.", reason)

    def _on_about_to_quit(self) -> None:
        self._log_exit("Qt was told to quit, but not by the slideshow")


def _key_name(event: QKeyEvent) -> str:
    """e.g. "Escape" or "ControlModifier+C"."""
    key = event.key()
    # For a number that isn't a key, PySide makes up a member named after the number, and
    # whether `key in Qt.Key` is True for it depends on the Python version: go by the name
    try:
        name = Qt.Key(key).name or ""
    except ValueError:
        name = ""
    name = name.removeprefix("Key_") if name.startswith("Key_") else f"unknown key {key}"
    modifiers = event.modifiers()
    held = [m.name or "" for m in Qt.KeyboardModifier
            if m not in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeyboardModifierMask) and m in modifiers]
    return "+".join([*held, name])


class EndlessScrollWidget(ScrollWidgetMixin, QWidget):
    """Raster renderer: QPainter on a plain QWidget, all on the CPU."""

    RENDERER = "raster"

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self._begin_frame()
        self._paint_scene()
