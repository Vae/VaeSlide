# PyInstaller spec for VaeSlide. Build from the repo root:
#     python -m PyInstaller packaging/VaeSlide.spec --noconfirm
# The app ends up in dist/VaeSlide/: the executable, its _internal folder,
# assets.example.json, README.md, LICENSE and THIRD-PARTY-NOTICES.md. Users put
# assets.json and settings.json next to the executable (see src/AppPaths.py).
#
# It's a windowed app (no console window); the log goes to VaeSlide.log next
# to the executable instead.
#
# One folder rather than one file: a one-file build unpacks itself to a temp
# folder on every start, which is slow for a bundle of Qt's size.
#
# Only Windows is built so far. The parts that differ per platform are marked
# below; macOS would also need a BUNDLE() step to make a .app.

import ast
import os
import re
import shutil
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (SPECPATH is set by PyInstaller)
NAME = "VaeSlide"


def read_version() -> str:
    """VERSION from src/Version.py, read without importing the app."""
    with open(os.path.join(ROOT, "src", "Version.py"), encoding="utf-8") as f:
        for node in ast.parse(f.read()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "VERSION":
                return node.value.value
    raise SystemExit("VERSION not found in src/Version.py")


VERSION = read_version()


def windows_version_info():
    """The exe's file properties (right-click > Properties > Details)."""
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)
    numbers = [int(n) for n in re.findall(r"\d+", VERSION)[:3]]
    numbers = tuple(numbers + [0] * (4 - len(numbers)))
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("ProductName", NAME),
                StringStruct("FileDescription", "VaeSlide scrolling slideshow"),
                StringStruct("FileVersion", VERSION),
                StringStruct("ProductVersion", VERSION),
                StringStruct("OriginalFilename", f"{NAME}.exe"),
                StringStruct("LegalCopyright", "GPL-3.0; see LICENSE"),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 0x04B0])]),
        ],
    )


a = Analysis(  # noqa: F821
    [os.path.join(SPECPATH, "launcher.py")],  # noqa: F821
    pathex=[ROOT],
    # Shipped with the app and read next to the code (GLSupport.SHADER_DIR)
    datas=[(os.path.join(ROOT, "src", "shaders"), "src/shaders")],
    # Never imported by the app; some are pulled in by optional imports in its dependencies
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    # Windowed: no console window. The log goes to VaeSlide.log (src/VaeScroll.py)
    console=False,
    upx=False,
    version=windows_version_info() if sys.platform == "win32" else None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name=NAME,
    upx=False,
)

# Next to the executable: the example config (the user's own copies go there
# too), the docs, and the licenses of the app and of everything bundled with it
for source in ("assets.example.json", "README.md", "LICENSE", "packaging/THIRD-PARTY-NOTICES.md"):
    shutil.copy2(os.path.join(ROOT, source), os.path.join(DISTPATH, NAME, os.path.basename(source)))  # noqa: F821

if sys.platform == "darwin":
    pass  # later: app = BUNDLE(coll, name=f"{NAME}.app", ...)
