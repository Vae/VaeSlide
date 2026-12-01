"""The log destinations (Diagnostics.log_handlers), --version, and the version itself."""

import logging
import logging.handlers
import re
import sys

import pytest

from src import AppPaths, Diagnostics, VaeScroll
from src.Version import VERSION


def test_console_only_from_source():
    handlers = Diagnostics.log_handlers(None)
    assert [type(h) for h in handlers] == [logging.StreamHandler]


def test_a_log_file_is_rotated_and_timestamped(tmp_path):
    path = tmp_path / "VaeSlide.log"
    handlers = Diagnostics.log_handlers(str(path))
    try:
        file_handler = handlers[-1]
        assert isinstance(file_handler, logging.handlers.RotatingFileHandler)
        assert file_handler.maxBytes == Diagnostics.LOG_FILE_BYTES
        assert file_handler.backupCount == Diagnostics.LOG_FILE_BACKUPS
        file_handler.handle(logging.makeLogRecord({"name": "src.X", "levelname": "INFO", "msg": "héllo"}))
        file_handler.flush()
        line = path.read_text(encoding="utf-8")
        assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ INFO:src.X:héllo", line)
    finally:
        for handler in handlers:
            handler.close()


def test_a_windowed_app_logs_only_to_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)  # what a windowed (console=False) build has
    handlers = Diagnostics.log_handlers(str(tmp_path / "VaeSlide.log"))
    try:
        assert [type(h) for h in handlers] == [logging.handlers.RotatingFileHandler]
    finally:
        for handler in handlers:
            handler.close()


def test_is_frozen(monkeypatch):
    assert not AppPaths.is_frozen()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert AppPaths.is_frozen()


def test_version_option(capsys):
    with pytest.raises(SystemExit) as exit_info:
        VaeScroll.build_parser().parse_args(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"VaeSlide {VERSION}"


def test_version_is_numbered_for_release_tags():
    # Release tags are v + VERSION (CI checks they match), and the exe's file properties need numbers
    assert re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?", VERSION)
