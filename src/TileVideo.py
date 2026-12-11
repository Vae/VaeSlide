import logging
import os
from dataclasses import dataclass
from typing import Optional

from PySide6 import QtCore
from PySide6.QtCore import QEventLoop, QTimer, QUrl
from PySide6.QtMultimedia import QMediaMetaData, QMediaPlayer, QVideoSink

from PySide6.QtGui import QPainter, QImage

from src.AssetScanner import AssetScanner, describe_depth, list_media_files
from src.MediaCache import MediaCache
from src.Settings import get_settings, section_config
from src.Stopwatch import timed
from src.Tile import Tile, TileContext, MetaTile

# .gif is played through QMediaPlayer like the others
VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".mkv", ".mov", ".avi", ".gif"}
SETTINGS_SECTION = "tile video"  # this module's section in settings.json
# How long the scanner waits for a video's metadata (a slow network drive, say)
PROBE_TIMEOUT_MS = 5000

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoConfig:
    swap_seconds: tuple[float, float]  # (min, max) on-screen seconds before a swap
    weight_per_loaded_video: float     # >= 0; 1.0 = no effect
    max_loaded_videos: int             # < 0 = no limit
    stop_scroll_min_length: float      # seconds; shorter videos don't stop the scroll; < 0 = never
    stop_scroll_max_seconds: float     # longest hold; <= 0 = no limit


@section_config
def video_config() -> VideoConfig:
    """Validated "tile video" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    factor = section.get_number("weight per loaded video")
    if factor < 0:
        logger.error("Setting \"%s.weight per loaded video\" must be >= 0, got %r. Using 0.",
                     SETTINGS_SECTION, factor)
        factor = 0.0
    return VideoConfig(
        swap_seconds=section.get_range("tile swap seconds"),
        weight_per_loaded_video=factor,
        max_loaded_videos=section.get_number("max loaded videos", int),
        stop_scroll_min_length=section.get_number("stop scroll min length"),
        stop_scroll_max_seconds=section.get_number("stop scroll max seconds"),
    )


def read_video_size(file_path: str) -> tuple[int, int]:
    """
    The size a video plays at, from its metadata, read with a QMediaPlayer.

    The player's FFmpeg backend only opens the file and reads its headers, which
    takes a few milliseconds; no frame is decoded. Rotated videos (phone videos,
    usually) are stored on their side and played upright, so a quarter turn
    swaps width and height. Needs a QCoreApplication; it runs a local event loop
    until the player has loaded the file. Raises ValueError for a file without a
    readable video stream.
    """
    player = QMediaPlayer()
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    finished = (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.InvalidMedia)
    player.mediaStatusChanged.connect(lambda status: loop.quit() if status in finished else None)
    player.errorOccurred.connect(loop.quit)

    player.setSource(QUrl.fromLocalFile(file_path))
    if player.mediaStatus() not in finished and player.error() == QMediaPlayer.Error.NoError:
        timeout.start(PROBE_TIMEOUT_MS)
        loop.exec()
        timeout.stop()

    if player.error() != QMediaPlayer.Error.NoError:
        raise ValueError(player.errorString() or player.error().name)
    if player.mediaStatus() != QMediaPlayer.MediaStatus.LoadedMedia:
        raise ValueError(f"not loaded after {PROBE_TIMEOUT_MS} ms")
    metadata = player.metaData()
    size = metadata.value(QMediaMetaData.Key.Resolution)
    if not player.hasVideo() or not isinstance(size, QtCore.QSize) or size.isEmpty():
        raise ValueError("no video stream")
    # PySide6 can't convert the QtVideo.Rotation value itself, but its name comes through
    if metadata.stringValue(QMediaMetaData.Key.Orientation) in ("Clockwise90", "Clockwise270"):
        return size.height(), size.width()
    return size.width(), size.height()


def get_video_dim(file_path: str, media_cache: Optional[MediaCache] = None) -> tuple[int, int]:
    """Video dimensions from the media cache, or by reading the file's metadata."""
    if media_cache:
        cached = media_cache.get_dimensions(file_path)
        if cached:
            return cached

    width, height = read_video_size(file_path)
    if media_cache:
        media_cache.add_dimensions(file_path, width, height)
    return width, height


class TileVideoScanner(AssetScanner):
    """Builds video MetaTiles from a folder; dimensions come from the files' metadata (cached)."""

    def scan(self, media_cache: MediaCache, path: Optional[str], depth: Optional[int] = 0) -> list[MetaTile]:
        if not path or not os.path.isdir(path):
            logger.warning("Video folder '%s' not found.", path)
            return []

        meta_tiles = []
        for full_path in list_media_files(path, VIDEO_EXTENSIONS, depth):
            try:
                width, height = get_video_dim(full_path, media_cache)
            except ValueError as exc:
                logger.warning("Skipping %s: could not read its size (%s)", full_path, exc)
                continue
            meta_tiles.append(MetaTile(weight=10000.0, type=TileVideo.TYPE, json_filename="",
                                       resource_filename=full_path, width=width, height=height))

        logger.info("Loaded %d video files from %s%s", len(meta_tiles), path, describe_depth(depth))
        media_cache.save_cache()
        return meta_tiles


class TileVideo(Tile):
    """Plays a looping video with its own QMediaPlayer and draws the latest frame."""

    TYPE = "video"
    SCANNER = TileVideoScanner

    # Number of TileVideo instances that exist and haven't been removed, across
    # all strips (each one owns a QMediaPlayer, so this tracks decoding load)
    active_count = 0

    def __init__(self, meta_tile: MetaTile, x: float, h: int, ctx: TileContext):
        super().__init__(meta_tile, x, h, ctx)
        TileVideo.active_count += 1
        self._counted = True

        video_filename = meta_tile.resource_filename
        self._videoFilePath = video_filename

        self.scaled_img = QImage()
        # While zoomed in (set_detail_height), frames are kept larger and scaled smoothly when drawn
        self._detail_height: Optional[int] = None
        with timed("create video player"):
            self.player = QMediaPlayer()

        # Set up the video sink to intercept frames
        self.video_sink = QVideoSink()
        self.player.setVideoSink(self.video_sink)

        # Connect frame updates to our processing method
        self.video_sink.videoFrameChanged.connect(self.process_frame)

        # Track whether the video has played all the way through at least once,
        # so it isn't swapped out mid-playback (see can_swap)
        self.played_once = False
        self._last_position = 0
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_error)
        # When this video started holding its layer's scroll, and whether it ran out of time (see scroll_factor)
        self._hold_started: Optional[float] = None
        self._hold_expired = False

        # Load and play source
        with timed("open video"):
            self.player.setSource(QUrl.fromLocalFile(video_filename))
        self.player.setLoops(-1)
        self.player.play()

    def process_frame(self, frame):
        """Converts incoming QVideoFrame into a paintable QImage."""
        with timed("video frames", self.meta_tile.resource_filename):  # arrives between paints
            self._process_frame(frame)

    def _process_frame(self, frame) -> None:
        if frame.isValid():
            with timed("convert"):
                img = frame.toImage()
            if img.isNull():
                return

            target_size = QtCore.QSize(self.width, self._height)
            keep = img.size() == target_size
            if self._detail_height is not None:
                # Up to twice the height it's shown at: drawing smooths that, but a 4K frame in a
                # small tile would cost a large upload for nothing
                height = 2 * self._detail_height
                target_size = QtCore.QSize(round(height * self.width / self._height), height)
                keep = img.height() <= height
            if keep:
                # Avoid the expensive scaling operation
                self.scaled_img = img
            else:
                # Use FastTransformation to reduce CPU load during scaling
                with timed("scale"):
                    self.scaled_img = img.scaled(
                        target_size,
                        QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        QtCore.Qt.TransformationMode.FastTransformation
                    )

    def _on_position_changed(self, position: int) -> None:
        # Playback loops forever (setLoops(-1)), so a full playthrough shows up
        # as the position jumping back towards the start.
        if position < self._last_position:
            if not self.played_once:
                logger.debug("Video played through once: %s", self._videoFilePath)
            self.played_once = True
        self._last_position = position

    def _on_media_status_changed(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.played_once = True
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self.played_once = True  # will never play; don't block swapping

    def _on_error(self, error, error_string: str) -> None:
        logger.warning("Video error for %s: %s", self._videoFilePath, error_string)
        self.played_once = True  # don't keep a broken video on screen forever

    @classmethod
    def can_select(cls, replacing: Tile | None = None) -> bool:
        cap = video_config().max_loaded_videos
        if cap < 0:
            return True
        count = TileVideo.active_count
        if isinstance(replacing, TileVideo) and replacing._counted:
            count -= 1  # a video -> video swap frees its own slot
        return count < cap

    @classmethod
    def selection_weight_multiplier(cls) -> float:
        """
        weight_per_loaded_video ** active_count: each video already loaded
        multiplies the chance of picking another video by the setting.
        1.0 leaves weights unchanged; 0.5 halves the odds per loaded video.
        """
        return video_config().weight_per_loaded_video ** TileVideo.active_count

    def swap_seconds(self, default: tuple[float, float]) -> tuple[float, float]:
        return video_config().swap_seconds  # from settings.json "tile video" section

    def can_swap(self) -> bool:
        return self.played_once

    def duration_seconds(self) -> float:
        """The video's length, or 0 until the player knows it."""
        return self.player.duration() / 1000.0

    def stops_scroll(self) -> bool:
        """True while it's a long video that hasn't played through once (nor held the scroll its longest)."""
        config = video_config()
        if self.played_once or self._hold_expired or config.stop_scroll_min_length < 0:
            return False
        length = self.duration_seconds()
        # 0: not loaded yet (then the strip asks again next frame)
        return length > 0 and length >= config.stop_scroll_min_length

    def scroll_factor(self, now: float) -> float:
        """Stop the scroll, in the middle of the screen, while a long video plays through for the first time (up to a time limit)."""
        if not self.stops_scroll():
            return 1.0
        config = video_config()
        if self._hold_started is None:
            self._hold_started = now
            logger.debug("Holding the scroll until this %.0f s video has played: %s",
                         self.duration_seconds(), self._videoFilePath)
        limit = config.stop_scroll_max_seconds
        if 0 < limit <= now - self._hold_started:
            self._hold_expired = True
            logger.debug("Video held the scroll for the %.0f s limit; moving on: %s", limit, self._videoFilePath)
            return 1.0
        return 0.0

    def is_ready(self) -> bool:
        return self.scaled_img is not None and not self.scaled_img.isNull()

    def content_key(self) -> object:
        # A new QImage per decoded frame, so its key changes at the video's frame rate
        return self.scaled_img.cacheKey() if self.scaled_img is not None else None

    def playback_length(self) -> float:
        return self.duration_seconds()

    def played_through(self) -> bool:
        return self.played_once

    def set_paused(self, paused: bool) -> None:
        if paused:
            self.player.pause()
        else:
            self.player.play()

    def set_detail_height(self, height: Optional[int]) -> None:
        self._detail_height = height

    def draw(self, painter: QPainter) -> None:
        if self.scaled_img is None or self.scaled_img.isNull():
            return
        if self.scaled_img.height() == self._height:
            painter.drawImage(int(self.x), 0, self.scaled_img)
        else:
            # A larger frame while zoomed in (set_detail_height)
            painter.drawImage(QtCore.QRect(int(self.x), 0, self.width, self._height), self.scaled_img)

    def removed(self):
        if self._counted:
            self._counted = False
            TileVideo.active_count -= 1
        self.player.stop()
        self.scaled_img = None
