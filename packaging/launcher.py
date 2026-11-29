"""
Entry script for the packaged build. PyInstaller needs a script file, and the
app's modules import each other as `src.X`, so this runs src.VaeScroll.main()
the same way `python -m src.VaeScroll` does.
"""

from src.VaeScroll import main

if __name__ == "__main__":
    main()
