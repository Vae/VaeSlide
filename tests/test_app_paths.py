"""Where the user's files are found: the repo root from source, next to the executable when packaged."""

import os
import sys
from pathlib import Path

from src import AppPaths
from src.AssetScanner import DEFAULT_ASSETS_PATH
from src.Settings import DEFAULT_SETTINGS_PATH

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_from_source_files_are_in_the_repo_root():
    assert Path(AppPaths.app_dir()) == REPO_ROOT
    assert Path(DEFAULT_SETTINGS_PATH) == REPO_ROOT / "settings.json"
    assert Path(DEFAULT_ASSETS_PATH) == REPO_ROOT / "assets.json"


def test_packaged_files_are_next_to_the_executable(monkeypatch, tmp_path):
    exe = tmp_path / "VaeSlide" / "VaeSlide.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert AppPaths.app_dir() == str(exe.parent)
    assert AppPaths.app_file("assets.json") == os.path.join(str(exe.parent), "assets.json")
