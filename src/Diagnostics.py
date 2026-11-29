"""
Process-wide logging and crash reporting. Call install() once, early in main(),
before the QApplication is created. Nothing happens on import, so tests and
tools can import the widget without opening crash.log or replacing hooks.
"""

import faulthandler
import logging
import os
import sys
import threading
from typing import Optional

from PySide6 import QtCore

from src.AppPaths import app_file

_crash_log = None


# Qt's shader compile warnings repeat the error with the whole composed source.
# GLSupport.shader_program logs the same error mapped to file:line, so these are dropped.
_QT_DUPLICATES = ("QOpenGLShader::compile", "*** Problematic", "QOpenGLShaderProgram::link")


def _qt_handler(mode, ctx, msg):
    """Route Qt's own warnings (which often precede a crash) into the log."""
    if msg.startswith(_QT_DUPLICATES):
        return
    logging.warning("Qt[%s] %s (%s:%s)", mode.name, msg, ctx.file, ctx.line)


def install(level: int = logging.DEBUG, crash_log_path: Optional[str] = None) -> None:
    """`crash_log_path` defaults to crash.log in AppPaths.app_dir()."""
    global _crash_log
    logging.basicConfig(level=level)

    # Dumps the Python stack of ALL threads on SIGSEGV/SIGABRT/etc.
    if _crash_log is None:
        _crash_log = open(crash_log_path or app_file("crash.log"), "a", buffering=1)  # noqa: SIM115 -- stays open for faulthandler
        faulthandler.enable(file=_crash_log, all_threads=True)
    # Optional: dump all stacks every 60s, which helps if it hangs rather than crashes
    # faulthandler.dump_traceback_later(60, repeat=True, file=_crash_log)

    # Make sure uncaught exceptions in any thread are logged
    sys.excepthook = lambda *a: logging.critical("Uncaught", exc_info=a)
    threading.excepthook = lambda args: logging.critical(
        "Uncaught in thread %s", args.thread, exc_info=args.exc_value)  # carries its own __traceback__

    QtCore.qInstallMessageHandler(_qt_handler)

    # Silence Qt's debug categories (set "qt.multimedia.*=true" here for verbose multimedia logs)
    os.environ["QT_LOGGING_RULES"] = "*.debug=false"
