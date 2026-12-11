#!/usr/bin/env python3
"""
Endless Scroll Screensaver
==========================
A PySide6-based screensaver featuring seamless horizontal parallax scrolling.
Asset folders come from assets.json and settings from settings.json.

Usage (from the repo root):
    python -m src.VaeScroll # fullscreen across all monitors
    python -m src.VaeScroll --window # windowed mode for testing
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
from typing import Optional

from PySide6.QtCore import QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication

from src import Diagnostics
from src.AppPaths import app_file, is_frozen
from src.AssetLibrary import DEFAULT_MEDIA_CACHE_PATH, load_asset_pools
from src.AssetScanner import read_asset_sources
from src.MediaCache import MediaCache
from src.ScrollWidget import EndlessScrollWidget, ScrollWidgetMixin
from src.ScrollWidgetGL import GLEndlessScrollWidget, opengl_available
from src.Settings import get_settings, write_default_settings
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

    widget = create_widget(args.renderer, fullscreen=not args.window, speed_scale=args.speed,
                           frame_stats=args.frame_stats)

    # Asset folders from assets.json (missing and "#"-disabled folders are skipped), then procedural types
    widget.build_layers(load_asset_pools(read_asset_sources(), MediaCache(DEFAULT_MEDIA_CACHE_PATH)))
    widget.show()

    if args.quit_after is not None:
        QTimer.singleShot(max(0, round(1000 * args.quit_after)), app.quit)

    logger.info("Slideshow running; press any key to exit.")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
