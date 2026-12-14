# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository. It covers what the code doesn't make obvious: how to run and check things, where things live, and the rules that cause bugs when broken. Features and settings are described in `README.md`, and every setting's default and meaning is in `Settings.DEFAULTS` (`src/Settings.py`).

## Project

VaeSlide / VaeScroll: a scrolling screensaver written in Python with PySide6. Images, videos and procedural scenes scroll horizontally across several parallax layers. The author is mainly a C++ developer who is learning Python, and also uses this project to see how far AI-assisted development can go.

## Running

```
.venv\Scripts\python -m src.VaeScroll    # fullscreen over every monitor; --window, --mode, --speed, --renderer, --frame-stats, --log-level, --version
```

- Run from the repo root as a module: every import is written `from src.X import ...`.
- `requirements.txt` pins only direct imports. It uses `PySide6-Essentials` and `PySide6-Addons`, not the `PySide6` meta-package, which would add the unused QtWebEngine and QtPdf. When importing a new Qt module, check which wheel ships it. `requirements-dev.txt` adds pytest, ruff and pyright.
- Personal config is gitignored: `assets.json` (start from `assets.example.json`) and `settings.json`, which `main()` writes with every default when it's missing (`Settings.write_default_settings()`; nothing else writes it). `.media_cache.json`, `.media_history.txt` and `crash.log` are generated, plus `VaeSlide.log` in a build. They all live in `AppPaths.app_dir()`: the repo root from source, next to the exe in a build. Look them up with `app_file()`, never relative to `__file__`. Shipped files such as the shaders stay next to the code.

## Checks and CI

```
.venv\Scripts\ruff check          # --fix applies the safe fixes
.venv\Scripts\pyright             # standard mode, src and tests
.venv\Scripts\python -m pytest    # about 2 s; --gl to include the GL tests
```

Keep ruff and pyright at zero findings; both are configured in `pyproject.toml`. CI (`.github/workflows/ci.yml`) runs all three on `windows-latest` for pushes to `master` and for pull requests. CI has no GPU, so the GL tests skip there: run `pytest --gl` locally after GL changes.

**Build:** `python -m PyInstaller packaging/VaeSlide.spec --noconfirm` (from `requirements-build.txt`) makes `dist/VaeSlide/`. On pushes to `master`, CI's `build` job runs it after the checks, runs `packaging/smoke_test.ps1` offscreen, and uploads the folder as an artifact. It's a matrix with only Windows so far. New data files the app reads at runtime must be added to the spec's `datas`, or the build won't have them. A new import gets picked up automatically.

- The build is windowed (`console=False`): there's no `sys.stdout`/`sys.stderr`, so nothing may rely on `print()` or a console. `main()` sends the log to `VaeSlide.log` when `AppPaths.is_frozen()`.
- A new bundled dependency needs a row in `packaging/THIRD-PARTY-NOTICES.md`.
- **Releases:** `src/Version.py` holds `VERSION`, used by `--version`, the log and the exe's file properties. Pushing a tag `v<VERSION>` makes CI check the tag matches it, build, and publish a GitHub Release (the `release` job, the only one with write permission) with the tag message as the notes.

- Ruff doesn't sort imports or enforce line length.
- pyright turns off the attribute and Optional rules for `tests/` only, because of the fakes there.
- In `src`, narrow an Optional with an early return or an `assert x is not None` that states the invariant. Use `# pyright: ignore[rule]` only for a gap in the stubs, with a comment saying so.
- Use scoped Qt enum names (`Qt.MouseButton.LeftButton`, not `Qt.LeftButton`); the PySide6 stubs only know those.

## Tests

- **Platform:** `tests/conftest.py` sets `QT_QPA_PLATFORM=offscreen`, which has no OpenGL. A test that needs GL takes the `gl` fixture: it skips without a context, fails under `--gl` (which uses the desktop platform), and marks the test `gl` (`-m gl`).
- **Settings:** the autouse `use_settings` fixture gives every test isolated defaults, never the real settings.json. Call `use_settings({...})` to override values. The autouse `reset_video_count` fixture zeroes `TileVideo.active_count`, and the autouse `inline_workers` runs the wet plate's worker-thread jobs at once, so fake clocks never wait on a thread (`tests/test_transitions.py` has `HeldWorkers` to test the waiting).
- **Fake tiles:** `tile_type("name")` registers a fake `Tile` type. Its `allow`, `multiplier` and `start_ready` class attributes, and each instance's `ready` and `swappable`, control selection, caps, loading and swapping. Every instance is recorded in `created`. Strip tests use it instead of real media.
- **Helpers:** `tests/helpers.py` has `meta()`, `make_strip()`, `render_gl`/`GLCanvas`, `render_raster`, `pixels` and `mismatch`. GL tests compare shader output pixel by pixel with the QPainter fallback.
- **GL contexts:** each `render_gl` call makes a new context. To test something cached across frames, call `grabFramebuffer()` repeatedly on one `GLCanvas`.
- **Swap tests:** they replace `src.HorizontalStrip.time` with a fake clock and scroll by 0. Tests drive animation with `widget._tick()`, one reference frame per call.
- **Test data:** tests make every file they need in `tmp_path`; no real media is used.

## Where things are

| Module | Role |
|---|---|
| `VaeScroll.py` | Entry point only: `main()` parses arguments, loads the assets and starts the widget. `create_widget()` picks the renderer and falls back to raster when GL is unavailable; it lives here because `ScrollWidgetGL` imports `ScrollWidget`. |
| `ScrollWidget.py` | `ScrollWidgetMixin` holds the widget's behaviour (layout, tick loop, `_paint_scene()`, input), plus the raster `EndlessScrollWidget`. Clicks go to `_click_while_focused` while a tile is zoomed, then `_click_tile`; a button neither has a use for (`_has_function()`) quits, but one that has never does, even when it misses a tile. The same goes for keys: minus rolls back the tile under the cursor (`_roll_back_at`, with `_cursor_position()`, which tests replace) and never quits; modifier keys alone (`MODIFIER_KEYS`) do nothing, so Alt+Tab works, and nor do media and volume keys (`MEDIA_KEYS`); any other key quits. Fullscreen, losing activation minimises the window (`changeEvent`), and while minimised `_set_background` stops the frames and freezes everything. Quit with `shutdown(reason)`, which logs the reason. `build_layers(assets)` gives each layer the assets of its `LayerConfig.pools`, filtered to its `LayerConfig.types`. |
| `SingleScene.py` | Single mode (`"mode": "single"`): `SingleScene` takes the place of the layers in `ScrollWidgetMixin` (`_single`; `_layers` is then empty, and both are driven from `_tick`, `_paint_frame` and `_layout_layers`). It shows one tile, fitted to the whole widget, and picks, loads and times the next, with its own `AssetPicker` and no strip or swapper. Any shape can follow any other: each tile is drawn on an opaque black canvas of the screen's size (`StageView`), and a transition covers the new picture's rectangle, seeing both canvases through it (`CropView`), while the old picture outside it fades to black over the same time, so its sides are gone by the end. A transition class with `FULLSCREEN_IN_SINGLE = True` (spin, zoom, channel change) works on the two whole canvases instead; `plan()` gets the screen's size as `screen` for those. `_draw_transition` also shows the old picture as it is until the effect is `ready()`, since single mode calls the effect directly rather than through `ActiveTransition.draw`. Clicks go to `_click_single`. |
| `ScrollWidgetGL.py` | `GLEndlessScrollWidget`, which paints through the same `_paint_scene()` with QPainter on Qt's GL engine, and `opengl_available()`. |
| `FrameStats.py` | The `--frame-stats` logger. |
| `Stopwatch.py` | The slow frame log: `timed(name, detail)` around key steps on the GUI thread, `background()` on other threads. `begin_frame()`, first thing in each paint, logs the frame that just ended if it took over `"slow frame ms"`. Off until `main()` calls `start()`. Wrap new work that could hold up a frame, with what varies (a file) as the detail, not in the name. The GPU's time comes from `GLContext.GpuTimer`. |
| `TileFocus.py` | Left-click zoom: `TileFocus` (one focused tile's zoom timing and drawing), `Backdrop` (the blurred layers behind it: copied from the screen and blurred by the `focus/` shaders, or painted small and blurred with numpy without GL, which is too slow to animate on large screens). The widget pauses every strip (`HorizontalStrip.pause(keep)`) while it runs. |
| `AssetArchive.py` | Middle-click archiving: `archive_file()` and `archive_tile()`. |
| `AssetLibrary.py` | `load_asset_pools(sources, media_cache)` returns `AssetPools`: every asset, the named pools, and the procedural tiles, which are in every pool. `for_layer(pools, types)` returns a layer's assets. Kept out of `AssetScanner.py`, which the tile modules import, so it can import `TILE_TYPES`. |
| `FrameClock.py` | How much time a frame advances; see Animation. |
| `ScrollLayer.py` | One parallax band: a `LayerConfig(speed, overlap, pools, types, height)`, a y offset and a strip. `layer_heights()` turns the configs into each band's fraction of the screen, which `ScrollWidgetMixin._layout_layers()` stacks. |
| `HorizontalStrip.py` | Placement only: `_tiles` sorted by x, cull and fill in both directions, tile ticks, and scaling its scroll by the tiles that hold it (`Tile.scroll_factor`, asked once a tile's centre reaches the middle, eased by `"scroll ease seconds"`). A tile whose `stops_scroll()` is True (a long video) is braked into the middle by `_brake_factor`, which slows down as hard as the easing does, starting just in time. It delegates choosing to its `picker` and swapping to its `swapper`. |
| `AssetPicker.py` | Weighted random choice per strip; each pick halves that asset's weight. Starting weights carry over between runs (`starting_weights`): `MetaTile.weight` times `"weight per use"` per past showing (`MetaTile.uses`) more than the pool's least-shown file. Tile classes can veto (`can_select`) or scale (`selection_weight_multiplier`) candidates; video uses both for its caps. `alternatives()` lists other assets with the same reduced aspect ratio, for swaps. |
| `TileSwapper.py` | When an on-screen tile swaps in place for an `alternatives()` asset (aspect ratio within `"tile swap aspect tolerance"`). Each swap hands the replacement `Tile.history`, the old tile's plus its asset (the last `"tile history"`); `roll_back()` swaps to the last of them, and its replacement keeps the rest. A rollback pressed again before it shows steps further back from the pending tile. `SingleScene` does the same for its one tile. `update()` returns the finished swaps; the strip then moves the neighbours on the incoming side over (`MakeRoom` in `HorizontalStrip.py`) when the width changed. |
| `Transitions.py` | Core of how a swapped tile changes: the `Transition` and `ShaderTransition` base classes, the shared `"tile transition"` settings, picking a transition per swap, and the running `ActiveTransition` (`begin`/`finish`/`release`). The transition is picked when the swap is requested (`plan()`, from `TileSwapper` and `SingleScene`, at the size it will draw in: the new picture's in single mode too, or the screen's for a `FULLSCREEN_IN_SINGLE` transition) and kept on the pending tile as `planned_transition`, so its `prepare()` can do slow set-up on another thread while the tile loads. `ActiveTransition` holds at progress 0, showing the old tile, until `ready()`. A replacement dropped before it takes over releases its planned transition in `_discard`. |
| `TransitionTypes.py` | The `TRANSITIONS` registry. `Transitions.transition_types()` imports it inside the function, because every transition module imports `Transitions` for its base class; keep it that way to avoid an import cycle. |
| `TransitionFade.py`, `TransitionStarSwipe.py`, `TransitionZoom.py`, `TransitionSpin.py`, `TransitionMask.py`, `TransitionBlocks.py`, `TransitionWetPlate.py`, `TransitionChannelChange.py` | One transition each, with its own settings accessor where it has keys (`star_config()`, `mask_config()`, `blocks_config()`, `wet_plate_config()`, `channel_change_config()`). `TransitionMask.py` also holds the `MASKS` shapes and the `value_noise` and `equalize` helpers. `TransitionWetPlate.py`'s and `TransitionChannelChange.py`'s constants are repeated in `wet_plate.glsl` and `channel_change.glsl`; `test_gl_transitions.py` catches them drifting apart. Channel change's random numbers are a texture read with `texelFetch`, so its snow matches the fallback exactly. |
| `TileShaders.py` | Core of the per-tile GPU effects: the `TileShader`, `OneShotShader` and `OverlayShader` base classes (`OneShotShader` plays once as the tile appears, `t` 0→1 over `seconds`; `OverlayShader` draws over the finished tile), the `read_chance`/`read_seconds`/`read_fraction` helpers for each shader's `read_config`, the shared `"tile shaders"` settings, and the per-tile lifecycle (`assign`, `tick`, `draw`, `draw_overlays`, `carry_overlays`, `release`). |
| `TileShaderTypes.py` | The `TILE_SHADERS` registry, in the order shaders run on a tile. `TileShaders.tile_shader_types()` imports it inside the function, because every shader module imports `TileShaders` for its base class; keep it that way to avoid an import cycle. |
| `TileShaderPanZoom.py`, `TileShaderDevelop.py`, `TileShaderHueRotate.py`, `TileShaderShockwave.py`, `TileShaderLightSweep.py`, `TileShaderNeonBorder.py` | One tile shader each, with its config dataclass. |
| `GlobalEffects.py` | Core of the whole-screen GPU effects: the `GlobalEffect` base class (one run of an effect, `t` 0→1 over `seconds`, with an `area()` it changes), the `read_interval`/`read_seconds`/`read_fraction` helpers, the shared `"global effects"` settings, and `GlobalEffects`, which the widget owns: `tick()` starts each enabled effect every `"interval seconds"` (not while a tile is zoomed) and plays the running ones; `draw()` runs at the end of `_paint_scene()`, copies the effects' area of the frame into a texture (`TileTarget.capture`) and shades it back. |
| `GlobalEffectTypes.py` | The `GLOBAL_EFFECTS` registry. `GlobalEffects.global_effect_types()` imports it inside the function, for the same import-cycle reason as the other registries. |
| `GlobalEffectWaterDrop.py` | One global effect per `GlobalEffect<Name>.py`, with its config dataclass. |
| `GLContext.py` | GL plumbing shared by the two below: `is_gl_painter`, `native_painting`, the per-context state (`context_state()`), and deferred deletion. |
| `GLShaders.py` | Shader programs: composing the GLSL files, building and caching per context, reloading on change, `precompile`, and `set_uniform`/`set_sampler`. |
| `GLDrawing.py` | Drawing with them: `PaintState`, `TileTarget` (FBO; `render()` draws into it, `capture()` copies part of the frame being drawn), `float_texture`, and `draw_quad`. |
| `Tile.py`, `TileTypes.py` | `MetaTile` (an asset), `Tile` (a placed instance), `TileContext` (shared services), and the `TILE_TYPES` registry. |
| `TileImage.py`, `TileVideo.py`, `Tile2DMaze.py` + `MazeGenerators.py`, `Tile3DPipes.py`, `Tile3DMaze.py` | The tile types, each with its scanner. `Tile3DMaze` is a numpy raycaster: frames render on its own worker thread (`_render_workers`), from a maze, texture atlas and camera that the tile replaces rather than changes, its wall pictures come from `AssetLoader.cached_paths()` (images already in the `ImageCache`), and its start image from `TileContext.pool`. That is each strip's (or single mode's) `content_pool`: its pools' assets before the `"types"` filter (`AssetPools.content_for`, every asset when those pools hold only procedural tiles), so a maze-only layer still has images; `AssetPicker.peek()` picks from it without spending weight. The start countdown begins the first time the tile is whole on screen (`Tile.fully_visible`, which the strip sets before each tick). |
| `AssetScanner.py` | Scanner base class, `read_asset_sources()` for assets.json, and `list_media_files()` (depth-limited, skips dot-folders and the archive folder). |
| `MediaHistory.py` | `.media_history.txt`: every asset shown since the last start, one per line, for working out weights later. At startup, after the scan and before `show()`, `main()` calls `fold_into_cache()`: each line naming a cached file adds a use to its `.media_cache.json` entry (`[width, height, uses]`, `MediaCache.add_use`), the cache is saved, and only then is the history emptied. The running app never changes the counts, so each use counts once. Then `with_uses()` (`AssetLibrary.py`) gives each file's `MetaTile` its `uses`, as new `MetaTile`s (one per file, shared by its pools) before the widget gets them; procedural tiles keep `uses=None`. Images sized by a sidecar are cached too, so their uses count. `HorizontalStrip.scroll` records a tile once it's on screen and ready (`Tile.recorded`), `SingleScene` when a tile takes over. Only through `TileContext.history`, which `main()` passes to the widget: widgets and strips made in tests record nothing. |
| `AssetLoader.py`, `ImageCache.py`, `MediaCache.py` | Background image loading, the full-resolution image cache, and the persisted dimensions cache. |
| `Settings.py` | `get_settings()`, sections, `@section_config`. |
| `AppPaths.py` | `app_dir()` and `app_file()`: where the user's files are (see Running). |
| `Diagnostics.py` | Logging (to the console and/or a rotating log file, see `log_handlers()`), excepthooks, faulthandler to `crash.log`, the Qt message handler. `main()` calls `install()`; importing any module has no side effects. |
| `Version.py` | `VERSION`; see Releases under Checks and CI. |
| `src/shaders/` | All GLSL: `common/` (the vertex shader, the fragment header and main), `tile/`, `overlay/`, `transition/` and `global/` (an `inputs.glsl` each, plus one file per effect), and `focus/` (the zoom backdrop's passes). |

## Rules that matter

### Animation
- Motion is in reference frames of 1/60 s (`REFERENCE_FPS`). Layer speeds are px per 1/60 s at any refresh rate.
- The OpenGL widget runs one frame per display refresh off `frameSwapped` (swap interval 1), with `_timer` as a 100 ms watchdog. Its `FrameClock` snaps each frame to exactly one refresh period, and keeps real time only as a leaky `lag` that adds a catch-up step after a dropped frame.
- Don't drive motion from raw swap timestamps. The Windows compositor returns swaps unevenly (e.g. 26 ms then 7 ms), and that shows up as jitter.
- Raster isn't vsynced. It uses a precise timer at the refresh rate, with measured time.

### Assets and loading
- `MetaTile`s are shared by every strip and never modified. Pickers keep their own weights in dicts keyed by MetaTile identity (`eq=False`).
- `AssetLoader` scales images to **QImage** on worker threads. Callbacks run on the GUI thread in `process_completed()`, which `_tick` calls first. Never create a QPixmap off the GUI thread.
- A tile holds its layout slot immediately but may not be ready (`is_ready()`, `load_failed`). A swap waits in `TileSwapper.pending` until its replacement is ready, so a slot never flashes blank. Failed assets get weight 0 in that strip's picker.
- `assets.json` has one format, `{"sources": [{"type", "path", "recursive"?, "pool"?}]}`, read into `AssetSource(type, path, depth, pool)`. Depth 0 means just the folder, and None means no limit. Every scanner's `scan(media_cache, path, depth)` accepts depth; the procedural ones ignore it.
- **Pools and types:** a layer's `"pool"` (a name or a list, parsed into `LayerConfig.pools`) limits it to those pools combined, each asset once; a layer without one shows every asset. A layer's `"types"` then filters by tile type (None = all). Each file has one `MetaTile`, even when it is in several pools, because pickers key weights by identity. `load_asset_pools` skips a file already added to the same pool (or, for sources without a pool, among those) by an overlapping source.

### Pausing
- `HorizontalStrip.freeze()` / `SingleScene.freeze()` (the window is minimised) stop everything, the paused strip's kept tile too: their clock is a `FrameClock.FreezableClock`, and every playing tile gets `set_paused(True)`. Read the strip's time through `self._time()`, never `time.monotonic()` directly, or it would jump forward after a thaw. No frames run while frozen; `_set_background` also resets the `FrameClock`.
- `HorizontalStrip.pause(keep)` stops the strip's clock, so everything a tile drives from `now` (tick, shaders, transitions, swap timers) freezes with no extra code. Playback that runs on its own, like a video's `QMediaPlayer`, pauses in `Tile.set_paused()`. The kept tile runs on and carries the difference afterwards as `Tile.clock_lead`, so its clock never jumps back.

### Discarding tiles
- Wherever the strip culls a tile, also call `_forget_anchor` for it, so a `MakeRoom` anchored on it carries on.
- Wherever the strip discards a tile, call `Transitions.release(tile)`, not `tile.removed()`. It also releases an old tile held by a transition, and the tile's shaders.
- `TileVideo` owns a `QMediaPlayer`, which leaks unless `removed()` runs.

### Settings
- Every key needs a default in `Settings.DEFAULTS`, so a missing or partial file still works. Read numbers with `get_number(key, cast)` and ranges with `get_range(key)`; both fall back to the default when a value is invalid.
- Settings that choose what is shown (`"mode"`, `"layers"`, and a `"pool"` or `"types"`) don't fall back: an invalid one raises `SettingsError`, and `main()` logs each line of its message and exits with code 1. Falling back would show what the setting was meant to keep out. Say what's valid in the message when there's a fixed set, as `parse_types` does. A pool name no `assets.json` source has is only warned about, since a pool's folders may be disabled with `#`.
- A module's settings live in a section (e.g. `"tile video"`). The module names it in `SETTINGS_SECTION` and reads it through one `@section_config` accessor that returns a frozen, validated dataclass (e.g. `video_config()`). `reset_config_caches()` clears every accessor's cache.

### Drawing, transitions and shaders
- Draw tiles with `tile.paint()`, which applies the tile's shaders, not `tile.draw()`. Inside transitions too.
- `Tile.content_key()` must change whenever `draw()`'s pixels change. None means redraw every frame. Shader passes skip the tile redraw while the key is unchanged.
- A shader that magnifies the picture (pan and zoom) overrides `TileShader.detail()` with the most it zooms in. Its input texture is made that much larger, and `HorizontalStrip.request_detail()` has the tile load content to match through `Tile.set_detail_height()` (only with `TileContext.gpu`). On a strip, always go through `request_detail()`, as the click zoom does, so the two zooms combine. Single mode has its own `_request_detail()`, which also asks at the tile's own height, because a video scales its frames roughly without it.
- Overlay shaders (`OverlayShader`, e.g. the neon border) aren't part of `paint()`: `HorizontalStrip.draw` and `TileFocus.draw_tile` draw them with `TileShaders.draw_overlays()` after the tiles, so transitions don't distort them and neighbours don't cover them. They belong to the slot: `Transitions.begin` moves them from the old tile to the new one, dropping the new tile's own (except in single mode, which passes `keep_overlays=False` and fades between them). They follow `HorizontalStrip.slot_rect()`, which resizes in step with `MakeRoom`.
- A swap can change the tile's width. The pair is then drawn in `HorizontalStrip.slot_rect()`, which goes from the old width to the new one in step with `MakeRoom`, and the new tile stays fitted to it if the transition ends first. Effects still see two tiles with the new tile's rectangle, of constant size (they cache masks and layouts per size): `ActiveTransition.draw` scales the painter from that rectangle to the slot, and hands them `SlotView`s, which undo the distortion and crop or enlarge each picture to cover the slot.
- In a transition's `draw`: use `save()`/`restore()`, clip with `IntersectClip` (never replace the clip), and stay inside `tile_rect(new)`. `tests/test_transitions.py` checks every registered transition for this automatically.
- A shader file defines `vec4 shade(vec2 uv)`, returning a premultiplied colour. It goes after its folder's `inputs.glsl`.
  - Sample tile textures with `tile_uv(uv)`, because GL renders them upside down.
  - Transition textures: units 0 and 1 are the old and new tiles, 2–6 are for `extra_textures()`, and 7 is the clip mask.
  - Global effect lengths are fractions of the screen height in settings; convert them to texture pixels in `set_uniforms(program, box, size)`, since the captured `box` is only the effect's `area()`.
  - Set uniforms with `GLShaders.set_uniform`/`set_sampler`, never PySide's `setUniformValue` with plain numbers; its overloads are ambiguous.
- Shader programs are cached per context, keyed by the C++ context pointer (`shiboken6.getCppPointer`), not by `id()` of a PySide wrapper. The wrappers aren't stable, and keying by `id()` recompiled every shader on every draw.
  - Files are checked for changes every second and rebuilt. A failed rebuild keeps the previous program; a program that never built returns None, and callers fall back.
  - `initializeGL` precompiles `Transitions.shader_programs() + TileShaders.shader_programs() + GlobalEffects.shader_programs() + TileFocus.shader_programs()`. All four lists follow the settings.
- `draw_quad` applies the painter's full transform (perspective included), opacity and clip. A shader quad therefore behaves like normal QPainter drawing inside any transition.
- `TileTarget` textures are sampled linearly (Qt's default for an FBO is nearest, which wrinkles anything moved or scaled). Draw a tile's texture with `PaintState.of(...).snapped()`, so an unscaled one lands on whole pixels and stays sharp while it scrolls.
- `TileTarget` FBOs need a depth/stencil attachment. QPainter's GL engine fills paths with the stencil buffer; without it, every non-rectangle fills its bounding box.
- Delete GL objects only while their context is current: hand them to `defer_delete()`. Whatever still exists when its context goes away is freed by `GLContext._forget_context`; a `QOpenGLTexture` (make them with `float_texture()`) or `QOpenGLTimerQuery` that outlives its context crashes when Python frees it, so keep new kinds of those in `ContextState` too. `paintGL` calls `collect_garbage()` first thing each frame.
- `Tile3DPipes` paints incrementally into depth slabs. `test_incremental_render_matches_a_full_render` checks that this stays pixel-exact.

### Typing
- `ScrollWidgetMixin` derives from `QWidget` only under `TYPE_CHECKING`. At runtime its Qt base comes from each subclass, which must list the mixin first: `class X(ScrollWidgetMixin, QWidget)`.

## Extending

- **New tile type:** subclass `Tile` with `TYPE` and `SCANNER` set, and subclass `AssetScanner` (`NEEDS_PATH = False` if it needs no folder). The constructor is `(meta_tile, x, h, ctx)`. Folder scanners list files with `list_media_files` so they honour depth. Add the class to `src/TileTypes.py` and give it a `@section_config` settings section. Override `tick`, `can_swap`, `can_leave` (single mode's `can_swap`; needed if the tile never swaps, as pipes), `swap_seconds`, `scroll_factor` and `stops_scroll` (to slow or stop its layer while on screen, as long videos do, stopping in the middle) or `describe` as needed. `Tile2DMaze` is the simplest complete example.
- **New transition:** in a new `src/Transition<Name>.py`, subclass `Transition` with `NAME` and `draw(painter, old, new, progress)`, where progress goes 0→1. For a shader transition, subclass `ShaderTransition` instead, with a `SHADER` file in `src/shaders/transition/` and a `draw_fallback` (by default a fade). Add it to the tuple in `src/TransitionTypes.py`, and free per-swap resources in `release()`. Override `duration(seconds)` if it needs a different length from `"seconds"`, as blocks does. Set `FULLSCREEN_IN_SINGLE = True` for it to cover the whole screen in single mode rather than only the new picture. Slow per-swap set-up (wet plate's numpy fields) goes in `prepare(width, height)` on a worker thread, with `ready()` saying when it's done; it must still work unprepared, built on the first draw.
- **New global effect:** in a new `src/GlobalEffect<Name>.py`, subclass `GlobalEffect` with `NAME`, a config dataclass that has `enabled`, `interval` and `seconds` (built by `read_config`), and a `SHADER` file in `src/shaders/global/` whose GLSL ends exactly on the plain screen at `t` = 1. Override `area()` to keep the captured part of the screen small, and `set_uniforms`. Register it in `GLOBAL_EFFECTS` (`src/GlobalEffectTypes.py`) and add its defaults to `"global effects"`.
- **New tile shader:** in a new `src/TileShader<Name>.py`, subclass `TileShader` (or `OneShotShader` for a one-off effect, whose GLSL must end exactly on the plain tile at `t` = 1; or `OverlayShader` for something drawn over the tile that survives swaps, with its `SHADER` in `src/shaders/overlay/` and a `margin()` for what it draws outside the slot) with `NAME`, a config dataclass that has `enabled` and `chance` (built by `read_config`), and a `SHADER` file in `src/shaders/tile/`. Override `tick`, `active` or `set_uniforms` as needed, register it in `TILE_SHADERS` (`src/TileShaderTypes.py`) at its place in the running order, and add its defaults to `"tile shaders"`. `tests/test_tile_shaders.py` checks every one-shot's timing and its final frame automatically.

## Notes

- Paths are normalized to forward slashes throughout the code.
- Text files are UTF-8 with LF line endings (`.gitattributes` enforces LF). Don't write files with PowerShell 5.1's `Set-Content` or `>`, which produce UTF-16 or a BOM.
