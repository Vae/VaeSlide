# PyInstaller spec for VaeSlide. Build from the repo root:
#     python -m PyInstaller packaging/VaeSlide.spec --noconfirm
# The app ends up in dist/VaeSlide/: the executable, its _internal folder, and
# assets.example.json. Users put assets.json and settings.json next to the
# executable (see src/AppPaths.py).
#
# One folder rather than one file: a one-file build unpacks itself to a temp
# folder on every start, which is slow for a bundle of Qt's size.
#
# Only Windows is built so far. The parts that differ per platform are marked
# below; macOS would also need a BUNDLE() step to make a .app.

import os
import shutil
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (SPECPATH is set by PyInstaller)
NAME = "VaeSlide"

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
    # A console window shows the log, and print() needs a console. A windowed
    # build (console=False) would need logging to go to a file first.
    console=True,
    upx=False,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name=NAME,
    upx=False,
)

# Next to the executable, where the user's own copies go
for name in ("assets.example.json", "README.md"):
    shutil.copy2(os.path.join(ROOT, name), os.path.join(DISTPATH, NAME, name))  # noqa: F821

if sys.platform == "darwin":
    pass  # later: app = BUNDLE(coll, name=f"{NAME}.app", ...)
