#!/usr/bin/env python3
"""
Endless Scroll Screensaver
==========================
A PySide6-based screensaver featuring seamless horizontal parallax scrolling.
Asset folders come from assets.json and settings from settings.json.

Usage (from the repo root):
    python -m src.VaeScroll # fullscreen across all monitors
    python -m src.VaeScroll --window # windowed mode for testing
    python -m src.VaeScroll --mode single # one tile at a time instead of scrolling layers
    python -m src.VaeScroll --speed 2.0 # override "global speed" from settings.json
    python -m src.VaeScroll --log-level debug
    python -m src.VaeScroll --quit-after 10 # exit by itself (smoke tests)
    python -m src.VaeScroll --version

This module is the entry point: it parses the command line, picks the
renderer and starts the widget. The widget itself is in ScrollWidget.py
(raster) and ScrollWidgetGL.py (OpenGL).
"""

import argparse
import logging
import sys
import time
from typing import Optional

from PySide6.QtCore import QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication

from src import Diagnostics, Stopwatch
from src.AppPaths import app_file, is_frozen
from src.AssetLibrary import DEFAULT_MEDIA_CACHE_PATH, load_asset_pools, with_uses
from src.AssetScanner import read_asset_sources
from src.MediaCache import MediaCache
from src.MediaHistory import MediaHistory, fold_into_cache
from src.ScrollWidget import MODES, EndlessScrollWidget, ScrollWidgetMixin
from src.ScrollWidgetGL import GLEndlessScrollWidget, opengl_available
from src.Settings import SettingsError, get_settings, write_default_settings
from src.Version import VERSION

logger = logging.getLogger(__name__)

LOG_LEVELS = ("debug", "info", "warning", "error")
LOG_FILE_NAME = "VaeSlide.log"  # the packaged build's log, next to the executable


def create_widget(renderer: Optional[str] = None, **kwargs) -> ScrollWidgetMixin:
    """
    Build the widget for `renderer` ("opengl" or "raster"; default: the "renderer"
    setting). OpenGL falls back to raster when no context can be created.
    """
    renderer = (renderer or get_settings().get("renderer") or "opengl").lower()
    if renderer not in ("opengl", "raster"):
        logger.error("Unknown renderer %r (known: opengl, raster); using opengl.", renderer)
        renderer = "opengl"
    if renderer == "opengl" and not opengl_available():
        logger.warning("OpenGL is not available; falling back to the raster renderer.")
        renderer = "raster"
    cls = GLEndlessScrollWidget if renderer == "opengl" else EndlessScrollWidget
    logger.info("Using the %s renderer.", renderer)
    return cls(**kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VaeSlide: a scrolling slideshow screensaver")
    parser.add_argument("--version", action="version", version=f"VaeSlide {VERSION}")
    parser.add_argument("--window", action="store_true",
                        help="Run in a 1280x720 window instead of fullscreen across every monitor")
    parser.add_argument("--mode", choices=MODES, default=None,
                        help="Override \"mode\" from settings.json: \"layers\" scroll, \"single\" shows one tile at a time")
    parser.add_argument("--speed", type=float, default=None,
                        help="Override \"global speed\" from settings.json (multiplier on every layer's speed)")
    parser.add_argument("--renderer", choices=("opengl", "raster"), default=None,
                        help="Override \"renderer\" from settings.json")
    parser.add_argument("--frame-stats", action="store_true",
                        help="Log fps and paint time every few seconds")
    parser.add_argument("--log-level", choices=LOG_LEVELS, default="info",
                        help="Lowest level of log messages to show (default: info)")
    parser.add_argument("--quit-after", type=float, default=None, metavar="SECONDS",
                        help="Quit by itself after this many seconds (used to smoke-test a build)")
    return parser


def main() -> None:
    args = build_parser().parse_args()

    # The packaged build is a windowed app with no console, so its log goes to a file
    Diagnostics.install(level=getattr(logging, args.log_level.upper()),
                        log_file=app_file(LOG_FILE_NAME) if is_frozen() else None)
    logger.info("VaeSlide %s", VERSION)
    write_default_settings()  # on the first run, so there's a settings.json to edit

    surface_format = QSurfaceFormat()
    surface_format.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(surface_format)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)

    media_cache = MediaCache(DEFAULT_MEDIA_CACHE_PATH)
    try:
        widget = create_widget(args.renderer, fullscreen=not args.window, speed_scale=args.speed,
                               frame_stats=args.frame_stats, mode=args.mode, media_history=MediaHistory())
    except SettingsError as e:
        for line in str(e).splitlines():
            logger.error("%s", line)
        logger.info("Exiting: settings.json needs fixing first.")
        sys.exit(1)

    # Asset folders from assets.json (missing and "#"-disabled folders are skipped), then procedural types
    pools = load_asset_pools(read_asset_sources(), media_cache)
    # The last run's uses into the cache's totals, saved, then a fresh history for this run
    fold_into_cache(media_cache)
    # Starting weights from every file's uses so far
    widget.build_layers(with_uses(pools, media_cache))
    widget.show()
    Stopwatch.start(get_settings().get_number("slow frame ms"))  # from here on: loading isn't a slow frame

    if args.quit_after is not None:
        QTimer.singleShot(max(0, round(1000 * args.quit_after)),
                          lambda: widget.shutdown(f"--quit-after {args.quit_after:g} seconds passed"))
    # Windows may still cancel this, so it isn't the reason yet; if it goes ahead, the window is closed
    app.commitDataRequest.connect(lambda _: logger.info("Windows is ending the session (sign-out or shutdown)."))

    logger.info("Slideshow running; press any key to exit.")
    started = time.monotonic()
    code = app.exec()
    # A log without this line means the app crashed or was killed; see crash.log
    logger.info("Exited normally after %.1f minutes (code %d).", (time.monotonic() - started) / 60, code)
    sys.exit(code)


if __name__ == "__main__":
    main()
