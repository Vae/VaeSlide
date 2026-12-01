# Third-party software in VaeSlide

VaeSlide is free software under the GNU General Public License v3.0 (see `LICENSE`).
Its source code is at https://github.com/Vae/VaeSlide.

This download also contains the following software, each under its own license.
The libraries are in the `_internal` folder as separate files, so they can be
replaced with other compatible versions.

| Component | License | Source |
|---|---|---|
| Python 3.12 (interpreter and standard library) | PSF License | https://www.python.org |
| Qt 6 and Qt for Python (PySide6, Shiboken6) | LGPL-3.0 (also offered under GPL-2.0/GPL-3.0) | https://code.qt.io, https://www.qt.io/qt-for-python |
| FFmpeg libraries used by Qt Multimedia (`avcodec`, `avformat`, `avutil`, ...) | LGPL-2.1 or later | https://ffmpeg.org |
| FFmpeg program shipped with imageio-ffmpeg (`ffmpeg-win-x86_64-*.exe`), a build by gyan.dev | GPL-3.0 (built with `--enable-gpl --enable-version3`) | https://ffmpeg.org, https://www.gyan.dev/ffmpeg/builds |
| NumPy | BSD-3-Clause (with parts under 0BSD, MIT, Zlib and CC0-1.0) | https://numpy.org |
| Pillow | MIT-CMU (HPND) | https://python-pillow.org |
| MoviePy | MIT | https://github.com/Zulko/moviepy |
| imageio, imageio-ffmpeg | BSD-2-Clause | https://github.com/imageio |
| tqdm | MPL-2.0 and MIT | https://github.com/tqdm/tqdm |
| proglog | MIT | https://github.com/Edinburgh-Genome-Foundry/Proglog |
| decorator | BSD-2-Clause | https://github.com/micheles/decorator |
| python-dotenv | BSD-3-Clause | https://github.com/theskumar/python-dotenv |
| OpenSSL (`libssl`, `libcrypto`) | Apache-2.0 | https://www.openssl.org |
| libffi | MIT | https://sourceware.org/libffi |
| Microsoft Visual C++ runtime (`VCRUNTIME140*.dll`) | Microsoft Visual C++ Redistributable license | https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist |

The full license texts are on the linked sites, and for the Python packages also
in their `*.dist-info` folders where the package ships one.
