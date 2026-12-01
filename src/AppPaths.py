"""
Where the user's files live: settings.json, assets.json, .media_cache.json,
crash.log, and in a packaged build VaeSlide.log.

From source that's the repo root. In a packaged build (PyInstaller sets
sys.frozen) it's the folder holding the executable, so the user edits the
files next to VaeSlide.exe rather than inside the bundle. Files that ship
with the app, such as the shaders, are found next to the code instead
(GLSupport.SHADER_DIR).
"""

import os
import sys


def is_frozen() -> bool:
    """True in a packaged build (PyInstaller sets sys.frozen)."""
    return bool(getattr(sys, "frozen", False))


def app_dir() -> str:
    """The folder holding the user's config files and the app's generated files."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_file(name: str) -> str:
    """Path of `name` in app_dir()."""
    return os.path.join(app_dir(), name)
