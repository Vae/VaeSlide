# VaeScroll: Not just a slideshow, a sliding slideshow!

[![CI](https://github.com/Vae/VaeSlide/actions/workflows/ci.yml/badge.svg)](https://github.com/Vae/VaeSlide/actions/workflows/ci.yml)

A scrolling screensaver written in Python with PySide6. Images, videos and procedurally generated scenes scroll sideways across several parallax layers. Tiles swap in place through animated transitions, and on the OpenGL renderer they can pick up GPU shader effects.

### Why?

- Learning how to use AI in my personal projects and how it fits into IDE workflows. Plus, I want to see what AI can do and how far I can push it
- Experimenting with Python. I'm mostly a C++ developer, but I'm interested in expanding my skillset and Python is extremely popular
- Creating a fun project I'll personally use
- Publishing something someone might want to use

## Features

### Scrolling
- Any number of parallax layers, each with its own speed, height and vertical overlap
- An endless strip on each layer that fills and culls tiles in either direction
- The mouse wheel speeds up or slows down the layer under the cursor; slowing past zero reverses it
- Tiles can slow down or stop their own layer: a long video stops it until it has played through once. The layer slows down as the video comes in, so it stops with the video in the middle of the screen, then speeds back up. A long video that swaps in already past the middle stops where it is
- A global speed multiplier, plus adjustable gaps (or overlaps) between tiles
- Smooth, time-based motion synced to the display's refresh, so scrolling is the same speed at any refresh rate

### Single mode
- With `"mode": "single"` (or `--mode single`), one tile at a time is shown as large as fits on the screen, on black, instead of the scrolling layers of the default `"mode": "layers"`
- It changes to another asset of any shape every so often, through the same transitions, shaders and global effects. Most transitions cover the new picture, and whatever of the old one is outside it fades to black; spin, zoom and channel change cover the whole screen. Videos play through once first, mazes and pipes finish, and a 3D maze reaches its dance floor

### Tiles
- **Images** from any number of folders (optionally including their subfolders), loaded and scaled on background threads so scrolling never stalls
- **Videos** (mp4, webm, mkv, mov, avi, ogv, gif) that loop, and are only swapped out after playing through once. The number of videos loaded at once can be capped or weighted down
- **Mazes**, generated live by one of eight algorithms (recursive backtracker, Prim, Kruskal, Aldous-Broder, Wilson, hunt and kill, binary tree, sidewinder), then solved with an animated path
- **3D pipes**, a software-rendered homage to the classic screensaver: lit pipes grow through a 3D grid, then clear and start again with new colours and a new camera angle
- **3D mazes**, a low-resolution first-person walk in the spirit of the old 3D maze screensaver: red brick walls, a wooden floor and ceiling blocks. It starts with a slightly see-through image from the layer's pools (or from every folder, when those pools hold no files) standing in front of the solver. Once the whole tile is on screen, the image folds down flat after a few seconds. Then the solver walks the maze past framed pictures on the walls, all of them images already in the image cache, so nothing extra is read from disk. The goal is a nightclub room with a black ceiling full of colourful lights over a glowing dance floor. After a few seconds of dancing the tile may be swapped; left alone longer, it starts a new maze (`"tile 3d maze"` in settings.json: maze and room size, solver, speed, start image timing and opacity, resolution, texture size, beat and more)
- Weighted random selection per layer, so recently shown assets come up less often
- Optional `<name>.json` sidecar next to an image to set its weight or size
- The tile system is extensible: a new kind of tile is a `Tile` subclass plus a scanner

### Swaps and transitions
- After a random time on screen, a tile swaps in place for another asset of a similar aspect ratio (within `"tile swap aspect tolerance"`, 15% by default; 0 means exactly the same ratio).
- When the new asset is wider or narrower, the tiles on the side new tiles come in from slide over to make room, over `"tile swap make room seconds"`. The swapped tile changes width in step with them: neither picture is distorted, only cropped or slightly enlarged to fit
- A swap waits until the new asset has loaded, so a slot never flashes blank
- Transitions: **fade**, **star swipe**, **zoom** (dolly-through), **spin** (perspective card flip), **mask** (luma wipes shaped as noise, linear, radial, clock or blinds, with a soft edge), **blocks** (falling four-cell pieces stack up into the new picture, each shape tinted its own translucent colour, random for every swap), **wet plate** (the old tile is coated black, then the new one develops out of it as a silvery collodion positive with dark ragged margins and comets, and its colour then spreads back the same way), and **channel change** (an old CRT switching channels: the picture tears, splits and rolls away into snow, then the new one catches with a flash and rolls into place)
- On OpenGL the mask, wet plate and channel change transitions run as GPU shaders; elsewhere they use equivalent QPainter versions

### OpenGL and shaders
- An OpenGL renderer with MSAA, falling back to plain raster painting when OpenGL isn't available
- Per-tile GPU effects, rolled by chance as each tile is created (a tile can get several):
  - **Pan and zoom**: a slow camera move inside the tile, zooming in or out while drifting across the picture
  - **Develop**: the tile arrives as coarse, faded sepia blocks and resolves into the picture as it comes on screen
  - **Hue rotate**: the tile's colours slowly cycle around the colour wheel
  - **Shockwave**: one sharp ring bursts across the tile, bending the image with a slight colour split
  - **Light sweep**: a soft band of light glints across the tile, like light catching a glossy photo
  - **Neon border**: a thin neon line around the tile, with one or more lights in random colours chasing each other clockwise, each with a glowing, fading trail. It stays when the tile swaps, gradually resizing to fit the new one
- Shaded tiles keep their effect through every transition, including perspective, opacity and clipping
- Effects over the whole screen, each starting on its own every so often:
  - **Water drop**: a drop lands somewhere on the screen and ripples spread out across whatever is there, bending and lighting the picture
- Every effect can be turned off, one at a time or all together

### Other
- Left-click a tile to log what it is (a file path, or a maze's algorithm and state) and zoom it to fill its screen, keeping its shape. The layers behind ease to a stop, blur and darken, and every other video, maze and pipes tile pauses. After a few seconds (a long video stays until it has played through once, and a 3D maze until it has reached its dance floor and danced), or another left click, it zooms back and everything carries on (`"tile focus"` in settings.json)
- Middle-click a tile to move its file into an archive folder
- Every asset shown is added to `.media_history.txt`, one per line (a file path, or a name like `maze:0`), next to `settings.json`. At the next start, once the folders are scanned, each line naming a file in `.media_cache.json` adds one to that file's use count (the third number of its entry), the cache is saved, and the history is emptied before the slideshow begins. Those counts set each file's starting odds: every past showing multiplies its weight by `"weight per use"` (0.5 by default), counted from the least-shown file in the layer, so files you've seen less come up first, across restarts
- Alt+Tab (or anything else that switches to another window) works in fullscreen: the slideshow minimises instead of quitting, and pauses completely while it's minimised, videos included. Switch back to it and it carries on exactly where it was. Alt, Ctrl, Shift and the Windows key alone don't quit, and nor do media and volume keys (play, pause, next track, volume up and so on)
- The mouse cursor hides after `"hide cursor seconds"` (8 by default; 0 never hides it) without moving, and comes back when the mouse moves
- Right-click a tile to swap it right away, through a transition, to another asset of a similar shape
- Press minus (either one) to roll the tile under the mouse cursor back to the asset it showed before, through a transition. Each tile's place remembers its last `"tile history"` assets (10 by default; 0 turns it off), and pressing again goes further back. In single mode it rolls back the one tile, wherever the cursor is
- Optional frame stats (fps and paint time) in the log, and a breakdown of every frame that took longer than `"slow frame ms"` (40 by default, 0 turns it off): which step was slow, on which file, the GPU's time, and what was loading meanwhile
- A pytest suite covering layout, selection, swapping, transitions and shaders, with pixel-by-pixel comparisons of the GPU output against the QPainter versions

## Download

Windows builds are on the [Releases page](https://github.com/Vae/VaeSlide/releases/latest); no Python needed.

1. Download `VaeSlide-<version>-windows.zip` and unzip it anywhere.
2. In the `VaeSlide` folder, copy `assets.example.json` to `assets.json` and list your picture and video folders in it (see [Point it at your pictures](#point-it-at-your-pictures)).
3. Run `VaeSlide.exe`. It takes the same [options](#run) and [settings](#settings) as running from source, with `settings.json` next to the exe (written on the first run).

Windows may say it "protected your PC", because the app isn't code-signed: choose **More info**, then **Run anyway**. The app has no console window; its log goes to `VaeSlide.log` next to the exe.

## Running from source

### Requirements
- Python 3.12 (other recent 3.x versions probably work, but aren't tested)
- Windows. Other platforms supported by PySide6 should work, but haven't been tried
- A GPU with OpenGL 3.3 for the shader effects (optional)

### Install

```
git clone <this repo>
cd VaeSlide
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt          # or requirements-dev.txt to also run the tests
```

### Point it at your pictures

Copy `assets.example.json` to `assets.json` in the repo root and list the folders to show. Your `assets.json` and `settings.json` are personal and gitignored.

```json
{
  "sources": [
    {"type": "image", "path": "C:/Pictures/slideshow"},
    {"type": "image", "path": "C:/Pictures/albums", "recursive": true},
    {"type": "video", "path": "C:/Videos/loops", "recursive": 1},
    {"type": "image", "path": "#C:/Pictures/disabled"}
  ]
}
```

A path starting with `#` is skipped, and a folder that doesn't exist is skipped with a warning.

`"recursive"` also scans subfolders:
- `true` scans all of them, and a number scans only that many levels down.
- It's off by default. A top-level `"recursive"` sets the default for every source.
- Folders starting with `.` and your archive folder are skipped.
- If two sources overlap, each file is still only shown at its normal odds. Mazes, 3D pipes and 3D mazes need no folder. The first run reads every file's size and caches it in `.media_cache.json`, so later starts are fast.

#### Different pictures per layer

Give sources a `"pool"` name, and give a layer in `settings.json` the same `"pool"` to show only those. A layer can also list several pools:

```jsonc
// assets.json
{"sources": [
  {"type": "image", "path": "C:/Pictures/skies",  "pool": "back"},
  {"type": "image", "path": "C:/Pictures/people", "pool": "front"},
  {"type": "image", "path": "C:/Pictures/pets",   "pool": "pets"},
  {"type": "video", "path": "C:/Videos/loops"}
]}

// settings.json
{"layers": [
  {"speed": 0.5, "pool": "back"},
  {"speed": 2.0, "overlap": 0.1, "pool": ["front", "pets"], "types": ["image"]},
  {"speed": 3.0, "overlap": 0.1, "types": ["video", "2d maze"]}
]}
```

- A layer without a `"pool"` shows everything, pooled or not. A source without a `"pool"` is only shown on those layers.
- A layer with a list of pools shows all of them together. A picture in more than one of them still only has its normal odds.
- Mazes, 3D pipes and 3D mazes are in every pool.
- A layer's `"types"` limits it to those tile types (`"image"`, `"video"`, `"2d maze"`, `"3d pipes"`, `"3d maze"`), on top of its pool. Without `"types"`, every type can appear. For example, `"types": ["image", "video"]` keeps mazes and pipes off a layer.
- Swaps stay within the layer's pool, and the video limits still count videos across all layers.
- A folder can be in several pools.

### Run

Run from the repo root as a module. It covers every monitor; use `--window` for a 1280x720 window instead.

```
.venv\Scripts\python -m src.VaeScroll
```

| Option | Effect |
|---|---|
| `--speed <multiplier>` | Overrides `"global speed"` |
| `--mode layers\|single` | Overrides `"mode"` |
| `--renderer opengl\|raster` | Overrides `"renderer"` |
| `--frame-stats` | Logs fps and paint time every 5 seconds |
| `--window` | Runs in a window instead of fullscreen |
| `--log-level debug\|info\|warning\|error` | Lowest level of log messages shown (default `info`) |
| `--quit-after <seconds>` | Quits by itself after that long (used to smoke-test builds) |
| `--version` | Prints the version and exits |

Any key but minus quits, and so does dragging something over the window or a mouse button that does nothing else. The buttons that do something to a tile (left, right, and middle while archiving is on) never quit, even when they miss it. The log says why the app exited (which key or button, the window being closed); a log that just stops means it crashed or was killed, and a crash leaves its details in `crash.log`.

### Settings

Settings are in `settings.json` in the repo root. If there isn't one, the app writes it at startup with every setting at its default, ready to edit; an existing file is never changed. Every key has a built-in default, so you can also cut the file down to just what you want to change; keys you leave out follow the defaults of newer versions. The defaults, with comments, are in `Settings.DEFAULTS` in `src/Settings.py`. For example:

```json
{
  "global speed": 1.5,
  "layers": [
    {"speed": 0.5, "height": 0.75},
    {"speed": 2.0, "overlap": 0.1}
  ],
  "tile swap seconds": [8, 12],
  "archive directory": "C:/Pictures/archive",
  "tile transition": {"type": "random", "seconds": 1.0},
  "tile video": {"max loaded videos": 3, "stop scroll min length": 20},
  "tile 2d maze": {"count": 0},
  "tile shaders": {
    "hue rotate": {"enabled": true, "chance": 0.15}
  },
  "global effects": {
    "water drop": {"interval seconds": [30, 90]}
  }
}
```

An invalid `"mode"`, `"layers"`, `"pool"` or `"types"`, such as `"types": "image"` instead of `["image"]` or a misspelled type, stops the app at startup. The log says what's wrong with each one, and lists the valid tile types. A pool name that no `assets.json` source has is only a warning.

Each layer can have a `"height"`, the fraction of the screen height it takes: in the example above, the back layer takes 75% and the front layer gets the rest. Layers without a `"height"` share whatever is left equally, so with none set every layer gets the same share. If the heights don't fill the screen exactly (for example `0.3` and `0.1`), they're scaled until they do, and a warning is logged. An `"overlap"` makes a layer cover the bottom of the one behind it, and the layers' heights grow so the stack still fills the screen.

#### Single mode

```json
{
  "mode": "single",
  "single mode": {
    "pool": ["front", "pets"],
    "types": ["image", "video"],
    "seconds": [8, 12],
    "video max seconds": 300
  }
}
```

- `"pool"` and `"types"` work like a [layer's](#different-pictures-per-layer): leave them out (or `null`) to show everything.
- `"seconds"` is how long a tile stays between transitions, picked at random from the range. `0` keeps it until you right-click.
- `"video max seconds"` is the longest a video is waited for before it has played through; `0` is no limit.
- A right click anywhere changes the tile right away, minus changes it back, and a middle click archives its file. A left click does nothing.
- The layer, scrolling, swap and tile focus settings aren't used. The tile is fitted to the whole window, so on several monitors it spans them.

Turning effects off:

| Setting | Turns off |
|---|---|
| `"renderer": "raster"` | Every GPU effect |
| `"tile shaders": {"enabled": false}` | All tile shaders |
| `"tile shaders": {"hue rotate": {"enabled": false}}` | One tile shader (or set its `"chance"` to 0) |
| `"global effects": {"enabled": false}` | All global effects |
| `"global effects": {"water drop": {"enabled": false}}` | One global effect |
| `"tile transition": {"use shaders": false}` | GPU transitions; the QPainter versions are used instead |
| `"tile transition": {"type": "none"}` | Transitions; swaps happen instantly |
| `"tile swap seconds": 0` | Swapping |
| `"tile video": {"stop scroll min length": -1}` | Long videos stopping their layer |

### Tests

```
.venv\Scripts\python -m pytest
```

The tests run offscreen, where there's no OpenGL, so the GL tests are skipped (the summary says how many). To run them too, use `--gl`, which runs on the desktop platform and fails the GL tests if there's no OpenGL; `-m gl` runs only those:

```
.venv\Scripts\python -m pytest --gl
```

Lint and type checks, configured in `pyproject.toml` (installed by `requirements-dev.txt`):

```
.venv\Scripts\ruff check
.venv\Scripts\pyright
```

GitHub Actions runs all three (ruff, pyright and the offscreen tests) on Windows for every push to `master` and every pull request. The runners have no GPU, so the GL tests only run locally.

### Build

A standalone Windows build, made with PyInstaller (`packaging/VaeSlide.spec`):

```
.venv\Scripts\python -m pip install -r requirements-build.txt
.venv\Scripts\python -m PyInstaller packaging/VaeSlide.spec --noconfirm
```

The app ends up in `dist\VaeSlide\`: run `VaeSlide.exe`, with `assets.json` next to it (start from the included `assets.example.json`). It writes a `settings.json` there on its first run. It takes the same options as above. It's a windowed app with no console, so it logs to `VaeSlide.log` next to the exe (rotated at 2 MB). `LICENSE` and `THIRD-PARTY-NOTICES.md` (the licenses of everything bundled with it) are copied in too.

To smoke-test a build the way CI does (it starts the app headless for a few seconds and checks its log, version and files):

```
$env:QT_QPA_PLATFORM = "offscreen"; powershell -File packaging/smoke_test.ps1
```

Every push to `master` also builds it on GitHub Actions once the checks pass, and runs that smoke test. The build is attached to the workflow run as the `VaeSlide-windows-<commit>` artifact for 30 days. Only Windows is built for now.

#### Publishing a release

Releases are made by pushing a version tag; ordinary pushes never publish one.

1. Set the new version in `src/Version.py` (e.g. `VERSION = "0.2.0"`) and commit it.
2. Tag that commit, with the release notes as the tag's message, and push both:

   ```
   git tag -a v0.2.0 -m "What's new in 0.2.0"
   git push origin master v0.2.0
   ```

CI then checks that the tag matches `src/Version.py`, runs the checks, builds and smoke-tests the app, and publishes `VaeSlide-v0.2.0-windows.zip` as a GitHub Release with the tag's message as its notes (plus install instructions). A tag with a suffix, such as `v0.2.0-beta.1`, is published as a pre-release. If the tag doesn't match the version, nothing is published: delete the tag (`git tag -d v0.2.0` and `git push origin :v0.2.0`), fix the version, and tag again.

## Future features
- More tile shaders and shader transitions
- Text composing with the ability to fetch text from external sources
- HTML composing (this seems like a stretch)
- AI image generation for automated tile generation
- Support for multiple monitors with independent scrolling
- Ability to disable scrolling and compose a static scene

## License

GPL-3.0. See `LICENSE`.
