"""
The app's version, shown by --version, in the log, and in the packaged exe's
file properties (packaging/VaeSlide.spec reads it from this file).

To release, bump it, commit, and push a matching tag (vX.Y.Z): CI refuses
to publish a release whose tag doesn't match. See "Publishing a release"
in README.md.
"""

VERSION = "0.2.0"
