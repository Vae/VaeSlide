"""
Process-wide logging and crash reporting. Call install() once, early in main(),
before the QApplication is created. Nothing happens on import, so tests and
tools can import the widget without opening crash.log or replacing hooks.

The log goes to the console when there is one. The packaged build has no
console (it's a windowed app), so main() also gives it a log file.
"""

import faulthandler
import logging
import logging.handlers
import os
import sys
import threading
from typing import List, Optional

from PySide6 import QtCore

from src.AppPaths import app_file

_crash_log = None

LOG_FILE_BYTES = 2 * 1024 * 1024  # a log file is rotated at this size,
LOG_FILE_BACKUPS = 2              # keeping this many old ones (VaeSlide.log.1, .2)


# Qt's shader compile warnings repeat the error with the whole composed source.
# GLShaders.shader_program logs the same error mapped to file:line, so these are dropped.
_QT_DUPLICATES = ("QOpenGLShader::compile", "*** Problematic", "QOpenGLShaderProgram::link")


def _qt_handler(mode, ctx, msg):
    """Route Qt's own warnings (which often precede a crash) into the log."""
    if msg.startswith(_QT_DUPLICATES):
        return
    logging.warning("Qt[%s] %s (%s:%s)", mode.name, msg, ctx.file, ctx.line)


def log_handlers(log_file: Optional[str] = None) -> List[logging.Handler]:
    """
    The console, when there is one (a windowed app has no sys.stderr), and
    `log_file` if given. The file is rotated so it can't grow without limit,
    and its lines carry a timestamp.
    """
    handlers: List[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    if log_file:
        file_handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=LOG_FILE_BYTES, backupCount=LOG_FILE_BACKUPS, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s:%(name)s:%(message)s"))
        handlers.append(file_handler)
    return handlers


def install(level: int = logging.DEBUG, crash_log_path: Optional[str] = None,
            log_file: Optional[str] = None) -> None:
    """
    `crash_log_path` defaults to crash.log in AppPaths.app_dir(). `log_file`
    also writes the log to that file (see log_handlers).
    """
    global _crash_log
    handlers = log_handlers(log_file)
    if handlers:
        logging.basicConfig(level=level, handlers=handlers)
    else:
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
