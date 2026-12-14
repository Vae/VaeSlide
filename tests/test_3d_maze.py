"""Tile3DMaze: settings, the maze and its room, the solvers, the walk, pictures and the raycaster."""

import itertools
import math
import random
from collections import deque
from typing import Any, List, Optional

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter

from src.Settings import Settings
from src.Tile import TileContext
from src.Tile3DMaze import (BRICK, CEILING, DANCE_WALL, DIRECTIONS, FIRST_PICTURE, SOLVERS, START_PICTURE, WOOD,
                            Camera, Maze, Tile3DMaze, Tile3DMazeScanner, maze3d_config, render)

SMALL = {"maze size": [8, 6], "room size": [3, 2], "render height": 60, "texture size": 16,
         "speed": 4.0, "turn speed": 360, "start seconds": 1.0, "dance seconds": 2.0, "restart seconds": 5.0}


def make_tile(use_settings, seed: int = 0, ctx: Optional[TileContext] = None, /, **overrides: Any) -> Tile3DMaze:
    """Overrides are "tile 3d maze" keys."""
    use_settings({"tile 3d maze": dict(SMALL, **overrides)})
    meta = Tile3DMazeScanner().scan(None)[0]
    return Tile3DMaze(meta, 0.0, 90, ctx or TileContext(), rng=random.Random(seed))


def run_until(tile: Tile3DMaze, phase: str, now: float = 0.0, step: float = 1 / 30, limit: float = 600.0) -> float:
    """Tick (visible) until the tile reaches `phase`; returns the time."""
    while tile.phase != phase:
        assert now < limit, f"never reached {phase}"
        now += step
        tile.tick(now, True)
    return now


# ----------------------------------------------------------------------
# Settings and the pool
# ----------------------------------------------------------------------
def test_config_validation(use_settings):
    use_settings({"tile 3d maze": {"maze size": [2, 900], "room size": "big", "solver": "teleport",
                                   "algorithm": "magic", "speed": 0, "fps": -3, "count": -1,
                                   "texture size": 1, "field of view": 500}})
    cfg = maze3d_config()
    defaults = Settings.DEFAULTS["tile 3d maze"]
    assert (cfg.cols, cfg.rows) == tuple(defaults["maze size"])
    assert (cfg.room_cols, cfg.room_rows) == tuple(defaults["room size"])
    assert cfg.solver == defaults["solver"] and cfg.algorithm == "random"
    assert cfg.speed == defaults["speed"] and cfg.fps == defaults["fps"]
    assert (cfg.count, cfg.texture_size, cfg.fov) == (0, 8, 150.0)


def test_room_leaves_space_outside_it(use_settings):
    use_settings({"tile 3d maze": {"maze size": [5, 4], "room size": [12, 12]}})
    cfg = maze3d_config()
    assert (cfg.room_cols, cfg.room_rows) == (4, 3)


def test_scanner_entries(use_settings):
    use_settings({"tile 3d maze": {"count": 3, "weight": 2.5, "aspect ratio": [16, 9]}})
    metas = Tile3DMazeScanner().scan(None)
    assert [m.resource_filename for m in metas] == ["3d maze:0", "3d maze:1", "3d maze:2"]
    assert all(m.type == "3d maze" and m.weight == 2.5 for m in metas)
    assert metas[0].width / metas[0].height == pytest.approx(16 / 9, abs=0.01)
    assert not Tile3DMazeScanner.NEEDS_PATH


# ----------------------------------------------------------------------
# The maze and its room
# ----------------------------------------------------------------------
def reachable(maze: Maze, start) -> set:
    seen, queue = {start}, deque([start])
    while queue:
        for n in maze.neighbours(queue.popleft()):
            if n not in seen:
                seen.add(n)
                queue.append(n)
    return seen


@pytest.mark.parametrize("seed", range(5))
def test_maze_has_an_open_room_and_reaches_everywhere(seed):
    maze = Maze(9, 7, (3, 3), "recursive backtracker", random.Random(seed))
    assert reachable(maze, (0, 0)) == {(c, r) for c in range(9) for r in range(7)}
    rx, ry, rw, rh = maze.room
    assert 0 <= rx and rx + rw <= 9 and 0 <= ry and ry + rh <= 7
    room = {(c, r) for c in range(rx, rx + rw) for r in range(ry, ry + rh)}
    assert {cell for cell in np.argwhere(maze.room_mask).tolist() for cell in [tuple(cell)]} == room
    for cell in room:  # open inside, dark panels on its walls
        for d in DIRECTIONS:
            n = (cell[0] + d[0], cell[1] + d[1])
            if n in room:
                assert not maze.has_wall(cell, d)
            elif maze.has_wall(cell, d):
                assert maze.texture((cell, d)) == DANCE_WALL
    # The outside of the maze is closed
    assert maze.vwall[0].all() and maze.vwall[-1].all() and maze.hwall[:, 0].all() and maze.hwall[:, -1].all()


@pytest.mark.parametrize("seed", range(5))
def test_start_is_a_dead_end_outside_the_room(seed):
    rng = random.Random(seed)
    maze = Maze(9, 7, (3, 3), "prim", rng)
    start, way_out = maze.pick_start(rng)
    assert not maze.in_room(start)
    assert maze.neighbours(start) == [(start[0] + way_out[0], start[1] + way_out[1])]


@pytest.mark.parametrize("solver", SOLVERS)
@pytest.mark.parametrize("seed", range(4))
def test_solvers_walk_through_open_walls_to_the_room(solver, seed):
    rng = random.Random(seed)
    maze = Maze(10, 8, (3, 2), "recursive backtracker", rng)
    start, way_out = maze.pick_start(rng)
    path = maze.solve(start, way_out, solver, rng)
    assert path[0] == start and maze.in_room(path[-1])
    assert not any(maze.in_room(cell) for cell in path[:-1]), "stops at the first room cell"
    for a, b in itertools.pairwise(path):
        d = (b[0] - a[0], b[1] - a[1])
        assert d in DIRECTIONS and not maze.has_wall(a, d)
    if solver == "shortest":
        dist = maze.distances_from_room()
        assert len(path) - 1 == dist[start]


def test_right_hand_explores_dead_ends_and_comes_back(use_settings):
    rng = random.Random(1)
    maze = Maze(12, 9, (2, 2), "recursive backtracker", rng)
    start, way_out = maze.pick_start(rng)
    wander = maze.solve(start, way_out, "right hand", random.Random(0))
    straight = maze.solve(start, way_out, "shortest", random.Random(0))
    assert len(wander) >= len(straight)
    assert len(wander) > len(set(wander)) or len(wander) == len(straight)  # backtracks visit cells twice


def test_pictures_hang_along_the_path():
    rng = random.Random(2)
    maze = Maze(10, 8, (3, 3), "recursive backtracker", rng)
    start, way_out = maze.pick_start(rng)
    path = maze.solve(start, way_out, "right hand", rng)
    faces = maze.picture_faces(path, 5, start)
    assert len(faces) == 5 and len(set(faces)) == 5
    for cell, d in faces:
        assert cell in path and cell != start and not maze.in_room(cell) and maze.has_wall(cell, d)


# ----------------------------------------------------------------------
# Walking
# ----------------------------------------------------------------------
def test_waits_until_visible_then_faces_the_start_picture(use_settings):
    tile = make_tile(use_settings)
    position = tile.position
    for now in (1.0, 5.0, 50.0):
        tile.tick(now, False)
    assert tile.phase == "start" and tile.position == position
    tile.tick(60.0, True)
    tile.tick(60.9, True)
    assert tile.phase == "start"
    # Facing the start picture on the wall ahead
    cam = tile.camera
    d = (round(math.cos(cam.angle)), round(math.sin(cam.angle)))
    assert tile.maze.texture((tile.start, d)) == START_PICTURE
    tile.tick(61.1, True)
    assert tile.phase == "walk"


@pytest.mark.parametrize("solver", SOLVERS)
def test_walks_the_path_into_the_room_then_dances(use_settings, solver):
    tile = make_tile(use_settings, 3, solver=solver)
    visited = []
    now = 0.0
    while tile.phase != "dance":
        now += 1 / 30
        tile.tick(now, True)
        x, y = tile.position
        assert 0 <= x <= tile.maze.cols and 0 <= y <= tile.maze.rows
        if not visited or visited[-1] != tile.cell:
            visited.append(tile.cell)
        assert now < 300
    assert visited[:len(tile.path)] == tile.path  # then maybe the cell at the room's centre
    assert tile.position == pytest.approx(tile.maze.room_centre())
    assert tile.room_since is not None


def test_swappable_after_dancing_then_restarts(use_settings):
    tile = make_tile(use_settings, 4)
    now = run_until(tile, "dance")
    assert tile.room_since is not None
    entered = tile.room_since
    assert not tile.can_swap()
    angle = tile.camera.angle
    tile.tick(entered + 1.9, True)
    assert not tile.can_swap() and tile.camera.angle != angle  # spinning on the dance floor
    tile.tick(entered + 2.0, True)
    assert tile.can_swap() and tile.can_leave()
    old_maze = tile.maze
    now = entered + 5.0
    tile.tick(now, True)
    assert tile.cycles == 1 and tile.phase == "start" and tile.maze is not old_maze
    assert not tile.can_swap()


def test_never_restarts_with_zero_restart_seconds(use_settings):
    tile = make_tile(use_settings, 5, **{"restart seconds": 0})
    now = run_until(tile, "dance")
    for _ in range(100):
        now += 1.0
        tile.tick(now, True)
    assert tile.phase == "dance" and tile.cycles == 0


def test_a_long_stall_does_not_jump_ahead(use_settings):
    tile = make_tile(use_settings, 6)
    now = run_until(tile, "walk")
    before = tile.position
    tile.tick(now + 30.0, True)
    moved = math.hypot(tile.position[0] - before[0], tile.position[1] - before[1])
    assert moved <= SMALL["speed"] * 0.25 + 1e-6


# ----------------------------------------------------------------------
# Pictures from the image cache
# ----------------------------------------------------------------------
class FakeLoader:
    """Hands out solid-colour images for the cached paths; callbacks wait until deliver()."""

    def __init__(self, cached: List[str], fail: bool = False):
        self.cached = cached
        self.fail = fail
        self.requests: List[tuple] = []

    def cached_paths(self) -> List[str]:
        return list(self.cached)

    def request_scaled_image(self, path, height, callback, transform=None):
        self.requests.append((path, height, callback, transform))

    def deliver(self):
        requests, self.requests = self.requests, []
        for _path, height, callback, transform in requests:
            if self.fail:
                callback(None)
                continue
            image = QImage(height * 2, height, QImage.Format.Format_RGB32)
            image.fill(QColor(0, 255, 0))
            callback(transform(image) if transform else image)


def test_pictures_come_from_the_image_cache(use_settings):
    loader = FakeLoader(["a.png", "b.png"])
    tile = make_tile(use_settings, 0, TileContext(asset_loader=loader), pictures=4)  # type: ignore[arg-type]
    assert not tile.is_ready()
    assert {path for path, *_ in loader.requests} <= {"a.png", "b.png"}
    assert len(loader.requests) == 5  # the start picture and four on the walls
    loader.deliver()
    assert tile.is_ready()
    for slot in [START_PICTURE] + [FIRST_PICTURE + i for i in range(4)]:
        texture = tile.atlas[slot]
        assert (texture == (0, 255, 0)).all(axis=-1).any(), "the picture is in its frame"
        assert texture.shape[:2] == (16, 16)


def test_failed_pictures_stay_brick_and_the_tile_is_ready(use_settings):
    loader = FakeLoader(["a.png"], fail=True)
    tile = make_tile(use_settings, 0, TileContext(asset_loader=loader), pictures=3)  # type: ignore[arg-type]
    loader.deliver()
    assert tile.is_ready()
    assert (tile.atlas[FIRST_PICTURE] == tile.atlas[BRICK]).all()


def test_no_cached_images_means_empty_frames(use_settings):
    loader = FakeLoader([])
    tile = make_tile(use_settings, 0, TileContext(asset_loader=loader))  # type: ignore[arg-type]
    assert tile.is_ready() and loader.requests == []


def test_pictures_for_an_old_maze_are_dropped(use_settings):
    loader = FakeLoader(["a.png"])
    tile = make_tile(use_settings, 0, TileContext(asset_loader=loader), pictures=2)  # type: ignore[arg-type]
    old, loader.requests = loader.requests, []  # still loading when the maze is replaced
    run_until(tile, "dance")
    assert tile.room_since is not None
    tile.tick(tile.room_since + SMALL["restart seconds"], True)  # a new maze asks for new pictures
    assert tile.cycles == 1 and len(loader.requests) == 3
    atlas = tile.atlas
    green = QImage(8, 4, QImage.Format.Format_RGB32)
    green.fill(QColor(0, 255, 0))
    for *_, callback, _transform in old:
        callback(green)
    assert tile.atlas is atlas and not tile.is_ready()
    loader.deliver()
    assert tile.is_ready()


# ----------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------
def solid_atlas(size: int = 8) -> np.ndarray:
    """Brick red, wood green, ceiling blue; brick's left half dark red so mirroring shows."""
    atlas = np.zeros((FIRST_PICTURE, size, size, 3), np.uint8)
    atlas[BRICK] = (250, 0, 0)
    atlas[BRICK, :, :size // 2] = (100, 0, 0)
    atlas[WOOD] = (0, 250, 0)
    atlas[CEILING] = (0, 0, 250)
    return atlas


def open_hall(cols: int = 8, rows: int = 8) -> Maze:
    """A maze with every inside wall removed and no room."""
    maze = Maze(cols, rows, (2, 2), "binary tree", random.Random(0))
    maze.vwall[1:-1, :] = False
    maze.hwall[:, 1:-1] = False
    maze.room_mask[:] = False
    maze.vtex[:] = BRICK
    maze.htex[:] = BRICK
    return maze


def dominant(pixel) -> str:
    return "rgb"[int(np.argmax(pixel))]


def test_render_shows_ceiling_wall_and_floor():
    image = render(open_hall(), solid_atlas(), Camera(4.0, 4.0, 0.0), 160, 120, 66, [], 0.0, 0)
    assert image.shape == (120, 160, 3) and image.dtype == np.uint8
    column = image[:, 80]
    assert dominant(column[0]) == "b" and dominant(column[60]) == "r" and dominant(column[-1]) == "g"
    # A wall 4 cells away: its height on screen is focal / distance
    focal = 80 / math.tan(math.radians(33))
    wall_rows = int((column[:, 0] > 0).sum())
    assert wall_rows == pytest.approx(focal / 4, abs=2)


def test_a_close_wall_fills_the_screen():
    image = render(open_hall(), solid_atlas(), Camera(0.6, 4.0, math.pi), 64, 48, 66, [], 0.0, 0)
    assert (image[:, :, 0] > 0).all() and (image[:, :, 1:] == 0).all()


@pytest.mark.parametrize("angle", [0.0, math.pi / 2, math.pi, -math.pi / 2])
def test_walls_are_not_mirrored(angle):
    """Facing any wall, the texture's left half is on the screen's left."""
    cx, cy = 4.0 + 3.4 * math.cos(angle), 4.0 + 3.4 * math.sin(angle)  # 0.6 from the wall it faces
    # Put the camera where the texture's halves land either side of the centre
    if abs(math.cos(angle)) > 0.5:
        cy = 4.5
    else:
        cx = 4.5
    image = render(open_hall(), solid_atlas(), Camera(cx, cy, angle), 64, 48, 66, [], 0.0, 0)
    left, right = int(image[24, 4, 0]), int(image[24, 59, 0])
    assert left < right, f"facing {angle}: left {left}, right {right}"


def test_the_dance_room_is_lit(use_settings):
    tile = make_tile(use_settings, 7)
    run_until(tile, "dance")
    image = render(tile.maze, tile.atlas, tile.camera, 80, 60, 66, tile.lights, 1.0, 124)
    hsv = [QColor(*map(int, image[y, x])).hsvSaturation() for y in range(0, 60, 3) for x in range(0, 80, 4)]
    assert max(hsv) > 150, "colourful light somewhere"
    assert image[:5].mean() < 80, "a dark ceiling"


def test_tile_renders_frames_while_moving_and_holds_still_at_the_start(use_settings, qapp):
    tile = make_tile(use_settings, 8, **{"fps": 10})
    tile.tick(0.0, True)
    first = tile.content_key()
    assert tile.render_size() == (80, 60)
    for i in range(1, 9):
        tile.tick(i * 0.1, True)
    assert tile.content_key() == first, "nothing moves facing the start picture"
    now = run_until(tile, "walk", 0.8)
    keys = set()
    for i in range(10):
        tile.tick(now + i * 0.1, True)
        keys.add(tile.content_key())
    assert len(keys) >= 9

    canvas = QImage(200, 90, QImage.Format.Format_RGB32)
    canvas.fill(Qt.GlobalColor.black)
    painter = QPainter(canvas)
    tile.x = 10
    tile.draw(painter)
    painter.end()
    assert canvas.pixelColor(5, 45) == QColor(Qt.GlobalColor.black)
    assert canvas.pixelColor(60, 45) != QColor(Qt.GlobalColor.black)


def test_draw_before_any_tick_renders_once(use_settings, qapp):
    tile = make_tile(use_settings, 9)
    canvas = QImage(120, 90, QImage.Format.Format_RGB32)
    painter = QPainter(canvas)
    tile.draw(painter)
    painter.end()
    assert tile.content_key() == 1
