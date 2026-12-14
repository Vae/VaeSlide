"""
Tile3DMaze: a first-person walk through a 3D maze, in the spirit of the old
3D maze screensavers. It's rendered in software (a numpy raycaster) at a low
resolution, with low-resolution procedural textures: red brick walls, a
wooden floor and ceiling blocks.

Each maze starts in a dead end, looking down the corridor through a slightly
translucent image that stands in front of the solver: an image from the
tile's own asset pool (TileContext.pool). After "start seconds" it folds down
flat, away from the viewer, and the solver sets off, past framed pictures on
the walls along its way. Those are images already in the image cache
(ImageCache), so nothing new is read from disk for them. The goal
is a large room laid out as a nightclub dance floor: a black ceiling with
colourful lights, and a dark floor glowing where they shine. Once the solver
has been in the room for "dance seconds" the tile may be swapped; if it's
still there after "restart seconds", a new maze starts.

Settings live in the "tile 3d maze" section of settings.json.
"""

import colorsys
import logging
import math
import random
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QImage, QPainter

from src.AssetScanner import AssetScanner
from src.MazeGenerators import ALGORITHMS, Cell
from src.MediaCache import MediaCache
from src.Settings import get_settings, section_config
from src.Stopwatch import background, timed
from src.Tile import MetaTile, Tile, TileContext

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "tile 3d maze"  # this module's section in settings.json
SOLVERS = ("right hand", "left hand", "random", "shortest")
MAX_STEP_SECONDS = 0.25  # longest time one tick advances the walk (e.g. after a hitch)

# Frames render here, off the GUI thread (numpy lets go of the GIL for most of the work)
_render_workers = ThreadPoolExecutor(max_workers=1, thread_name_prefix="3d maze")

# Fixed slots in the texture atlas; pictures follow
BRICK, WOOD, CEILING, DANCE_WALL = 0, 1, 2, 3
FIRST_PICTURE = 4

START_BACK = 0.3  # the camera starts this far behind its cell's centre, towards the dead end's back wall
SIGN_DISTANCE = 0.75  # the start image stands this far in front of the camera
SIGN_BOX = (0.9, 0.8)  # the largest the start image may be (width, height), in cells; it keeps its shape
DANCE_TILE = 0.5  # the dance floor's light-up tiles, in cells
ROOM_MAP_RES = 16  # texels per cell of the dance room's floor and ceiling light maps
EYE_HEIGHT = 0.5  # as a fraction of the wall height

Direction = Tuple[int, int]
DIRECTIONS: Tuple[Direction, ...] = ((1, 0), (0, 1), (-1, 0), (0, -1))  # east, south, west, north (y down)
Face = Tuple[Cell, Direction]  # a cell's wall, seen from inside the cell


@dataclass(frozen=True)
class Maze3DConfig:
    count: int
    weight: float
    cols: int
    rows: int
    room_cols: int
    room_rows: int
    algorithm: str
    aspect: float  # width / height
    render_height: int
    fps: float
    texture_size: int
    fov: float  # horizontal field of view, degrees
    speed: float  # cells per second
    turn_speed: float  # degrees per second
    solver: str
    start_seconds: float
    fold_seconds: float
    start_opacity: float
    pictures: int
    dance_seconds: float
    restart_seconds: float
    dance_spin: float  # degrees per second
    bpm: float
    pixelated: bool


def _int_pair(section, defaults: dict, key: str, lo: int, hi: int) -> Tuple[int, int]:
    """A [a, b] setting of whole numbers, each lo..hi; the default if invalid (logged)."""
    value = section.get(key)
    try:
        a, b = (int(v) for v in value)
        if not (lo <= a <= hi and lo <= b <= hi):
            raise ValueError(f"each must be {lo}..{hi}")
    except (TypeError, ValueError) as e:
        logger.error("Setting \"%s.%s\" must be [a, b] (%d..%d each), got %r (%s). Using %r.",
                     SETTINGS_SECTION, key, lo, hi, value, e, defaults[key])
        a, b = defaults[key]
    return a, b


def _positive(section, defaults: dict, key: str) -> float:
    value = section.get_number(key)
    if value <= 0:
        logger.error("Setting \"%s.%s\" must be > 0, got %r. Using %r.", SETTINGS_SECTION, key, value, defaults[key])
        value = float(defaults[key])
    return value


@section_config
def maze3d_config() -> Maze3DConfig:
    """Validated "tile 3d maze" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    defaults = get_settings().DEFAULTS[SETTINGS_SECTION]

    cols, rows = _int_pair(section, defaults, "maze size", 4, 64)
    room_cols, room_rows = _int_pair(section, defaults, "room size", 2, 12)
    # Leave the start a column or row outside the room
    room_cols, room_rows = min(room_cols, cols - 1), min(room_rows, rows - 1)
    aspect_w, aspect_h = _int_pair(section, defaults, "aspect ratio", 1, 100)

    algorithm = section.get("algorithm")
    if algorithm != "random" and algorithm not in ALGORITHMS:
        logger.error("Setting \"%s.algorithm\" must be \"random\" or one of %s, got %r. Using \"random\".",
                     SETTINGS_SECTION, list(ALGORITHMS), algorithm)
        algorithm = "random"

    solver = section.get("solver")
    if solver not in SOLVERS:
        logger.error("Setting \"%s.solver\" must be one of %s, got %r. Using %r.",
                     SETTINGS_SECTION, list(SOLVERS), solver, defaults["solver"])
        solver = defaults["solver"]

    return Maze3DConfig(
        count=max(0, section.get_number("count", int)),
        weight=max(0.0, section.get_number("weight")),
        cols=cols,
        rows=rows,
        room_cols=room_cols,
        room_rows=room_rows,
        algorithm=algorithm,
        aspect=aspect_w / aspect_h,
        render_height=min(2160, max(32, section.get_number("render height", int))),
        fps=_positive(section, defaults, "fps"),
        texture_size=min(256, max(8, section.get_number("texture size", int))),
        fov=min(150.0, max(20.0, section.get_number("field of view"))),
        speed=_positive(section, defaults, "speed"),
        turn_speed=_positive(section, defaults, "turn speed"),
        solver=solver,
        start_seconds=max(0.0, section.get_number("start seconds")),
        fold_seconds=max(0.0, section.get_number("fold seconds")),
        start_opacity=min(1.0, max(0.0, section.get_number("start image opacity"))),
        pictures=max(0, section.get_number("pictures", int)),
        dance_seconds=max(0.0, section.get_number("dance seconds")),
        restart_seconds=max(0.0, section.get_number("restart seconds")),
        dance_spin=section.get_number("dance spin"),
        bpm=max(0.0, section.get_number("bpm")),
        pixelated=bool(section.get("pixelated")),
    )


# ----------------------------------------------------------------------
# Textures: T x T x 3 uint8 arrays, u across (column), v down (row)
# ----------------------------------------------------------------------
def _noise(rng: np.random.Generator, size: int, amount: float) -> np.ndarray:
    return rng.uniform(-amount, amount, (size, size, 1))


def brick_texture(size: int, rng: np.random.Generator) -> np.ndarray:
    """Red bricks in running bond, with mortar lines."""
    v, u = np.mgrid[0:size, 0:size]
    rows = 8
    brick_h = size / rows
    row = (v / brick_h).astype(int)
    shifted = u + (row % 2) * (size / 8)  # every other row is offset by half a brick
    brick_w = size / 4
    col = (shifted / brick_w).astype(int) % 4
    mortar_px = max(1, size // 32)
    mortar = ((v % brick_h) < mortar_px) | ((shifted % brick_w) < mortar_px)

    shades = rng.uniform(0.75, 1.15, (rows, 4))  # every brick a little different
    base = np.array([150, 46, 32], np.float32)
    tex = base * shades[row, col][..., None]
    # A lighter top edge and darker bottom edge on each brick
    in_brick = (v % brick_h) / brick_h
    tex *= (1.12 - 0.25 * in_brick)[..., None]
    tex += _noise(rng, size, 14)
    tex[mortar] = np.array([150, 142, 128], np.float32) + _noise(rng, size, 10)[mortar]
    return np.clip(tex, 0, 255).astype(np.uint8)


def wood_texture(size: int, rng: np.random.Generator) -> np.ndarray:
    """Floorboards: four planks with grain, end joints and dark gaps."""
    v, u = np.mgrid[0:size, 0:size].astype(np.float32)
    planks = 4
    plank_h = size / planks
    plank = (v / plank_h).astype(int)
    shades = rng.uniform(0.8, 1.15, planks)
    phases = rng.uniform(0, 2 * math.pi, planks)
    base = np.array([128, 78, 40], np.float32)
    grain = 0.88 + 0.12 * np.sin(u / size * 2 * math.pi * 3 + phases[plank] + 3 * np.sin(v / plank_h * 2.3))
    tex = base * (shades[plank] * grain)[..., None]
    tex += _noise(rng, size, 8)
    gap_px = max(1, size // 32)
    gap = (v % plank_h) < gap_px
    joints = rng.integers(0, size, planks)  # where each plank meets the next one along
    gap |= np.abs(u - joints[plank]) < gap_px
    tex[gap] = np.array([52, 30, 16], np.float32)
    return np.clip(tex, 0, 255).astype(np.uint8)


def ceiling_texture(size: int, rng: np.random.Generator) -> np.ndarray:
    """Pale ceiling blocks, two by two, bevelled and speckled."""
    v, u = np.mgrid[0:size, 0:size].astype(np.float32)
    block = size / 2
    bu, bv = (u % block) / block, (v % block) / block
    edge = max(1.0, size / 32) / block
    tex = np.empty((size, size, 3), np.float32)
    tex[:] = (172, 170, 158)
    tex[(bu < edge) | (bv < edge)] = (210, 208, 196)  # lit bevel, top and left
    tex[(bu > 1 - edge) | (bv > 1 - edge)] = (110, 108, 100)  # shaded bevel, bottom and right
    speckle = rng.random((size, size)) < 0.08
    tex[speckle] *= 0.82
    tex += _noise(rng, size, 5)
    return np.clip(tex, 0, 255).astype(np.uint8)


def dance_wall_texture(size: int, rng: np.random.Generator) -> np.ndarray:
    """Dark panels for the dance room's walls, lit by its lights as it renders."""
    v, u = np.mgrid[0:size, 0:size]
    tex = np.empty((size, size, 3), np.float32)
    tex[:] = (22, 18, 30)
    seam = max(1, size // 32)
    tex[(u % (size // 2)) < seam] = (8, 6, 12)
    tex[np.abs(v - size * 0.82) < seam] = (60, 56, 70)  # a chrome rail
    tex += _noise(rng, size, 3)
    return np.clip(tex, 0, 255).astype(np.uint8)


def picture_box(size: int) -> Tuple[int, int, int, int]:
    """(left, top, width, height) of the picture on a wall texture, inside its frame."""
    w, h = round(size * 0.62), round(size * 0.48)
    return (size - w) // 2, round(size * 0.45 - h / 2), w, h


def framed(base: np.ndarray, picture: Optional[np.ndarray], box: Tuple[int, int, int, int]) -> np.ndarray:
    """`base` with a gilt frame around `box`, and `picture` centred in it on a black mat (or an empty mat)."""
    size = base.shape[0]
    tex = base.copy()
    left, top, w, h = box
    frame = max(1, size // 32)
    tex[top - frame:top + h + frame, left - frame:left + w + frame] = (176, 136, 52)
    tex[top - frame:top, left - frame:left + w + frame] = (214, 178, 88)  # lit top edge
    tex[top + h:top + h + frame, left - frame:left + w + frame] = (110, 80, 28)  # shaded bottom edge
    tex[top:top + h, left:left + w] = (12, 12, 12)
    if picture is not None:
        ph, pw = min(h, picture.shape[0]), min(w, picture.shape[1])
        y0, x0 = top + (h - ph) // 2, left + (w - pw) // 2
        tex[y0:y0 + ph, x0:x0 + pw] = picture[:ph, :pw]
    return tex


def qimage_to_rgb(image: QImage) -> np.ndarray:
    """An h x w x 3 uint8 copy of `image`."""
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    data = np.frombuffer(image.constBits(), np.uint8, count=stride * h)  # pyright: ignore[reportArgumentType]  # constBits is a buffer; the stubs don't say so
    return data.reshape(h, stride)[:, :w * 3].reshape(h, w, 3).copy()


def rgb_to_qimage(rgb: np.ndarray) -> QImage:
    """A QImage that owns a copy of an h x w x 3 uint8 array."""
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()


def _fit_into(w: int, h: int):
    """A worker-thread transform that shrinks an image, keeping its shape, to fit w x h."""
    def fit(image: QImage) -> QImage:
        if image.width() > w or image.height() > h:
            image = image.scaled(QSize(w, h), Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        return image.convertToFormat(QImage.Format.Format_RGB888)
    return fit


# ----------------------------------------------------------------------
# The maze
# ----------------------------------------------------------------------
class Maze:
    """
    A perfect maze with a rectangular room carved into it, as thin walls on
    the edges between cells. Cell (c, r) spans [c, c+1] x [r, r+1], y down.

    vwall[x, r] is the wall on the vertical line x beside row r; hwall[c, y]
    the wall on the horizontal line y above column c. Every wall has a
    texture per side: [..., 0] seen looking +x or +y, [..., 1] looking -x or -y.
    """

    def __init__(self, cols: int, rows: int, room_size: Tuple[int, int], algorithm: str, rng: random.Random):
        self.cols, self.rows = cols, rows
        self.vwall = np.ones((cols + 1, rows), bool)
        self.hwall = np.ones((cols, rows + 1), bool)
        self.vtex = np.full((cols + 1, rows, 2), BRICK, np.int16)
        self.htex = np.full((cols, rows + 1, 2), BRICK, np.int16)
        for event in ALGORITHMS[algorithm](cols, rows, rng):
            if event[0] == "link":
                self.open(event[1], event[2])

        rw, rh = room_size
        self.room = (rng.randrange(cols - rw + 1), rng.randrange(rows - rh + 1), rw, rh)
        rx, ry = self.room[:2]
        self.room_mask = np.zeros((cols, rows), bool)
        self.room_mask[rx:rx + rw, ry:ry + rh] = True
        for c in range(rx, rx + rw):
            for r in range(ry, ry + rh):
                if c + 1 < rx + rw:
                    self.open((c, r), (c + 1, r))
                if r + 1 < ry + rh:
                    self.open((c, r), (c, r + 1))
                for d in DIRECTIONS:  # the room's walls are dark panels inside
                    if self.has_wall((c, r), d):
                        self.set_texture(((c, r), d), DANCE_WALL)

    def open(self, a: Cell, b: Cell) -> None:
        """Remove the wall between neighbouring cells a and b."""
        if a[1] == b[1]:
            self.vwall[max(a[0], b[0]), a[1]] = False
        else:
            self.hwall[a[0], max(a[1], b[1])] = False

    @staticmethod
    def _wall_index(face: Face) -> Tuple[bool, int, int, int]:
        """(vertical, x, y, side) of a face in vwall/hwall and their textures."""
        (c, r), (dx, dy) = face
        if dx:
            return True, c + (dx > 0), r, int(dx < 0)
        return False, c, r + (dy > 0), int(dy < 0)

    def has_wall(self, cell: Cell, d: Direction) -> bool:
        vertical, x, y, _ = self._wall_index((cell, d))
        return bool(self.vwall[x, y] if vertical else self.hwall[x, y])

    def set_texture(self, face: Face, texture: int) -> None:
        vertical, x, y, side = self._wall_index(face)
        (self.vtex if vertical else self.htex)[x, y, side] = texture

    def texture(self, face: Face) -> int:
        vertical, x, y, side = self._wall_index(face)
        return int((self.vtex if vertical else self.htex)[x, y, side])

    def in_room(self, cell: Cell) -> bool:
        return bool(self.room_mask[cell])

    def room_centre(self) -> Tuple[float, float]:
        rx, ry, rw, rh = self.room
        return rx + rw / 2.0, ry + rh / 2.0

    def neighbours(self, cell: Cell) -> List[Cell]:
        return [(cell[0] + d[0], cell[1] + d[1]) for d in DIRECTIONS if not self.has_wall(cell, d)]

    def distances_from_room(self) -> Dict[Cell, int]:
        """Steps from every cell to the nearest room cell."""
        rx, ry, rw, rh = self.room
        dist = {(c, r): 0 for c in range(rx, rx + rw) for r in range(ry, ry + rh)}
        queue = deque(dist)
        while queue:
            cell = queue.popleft()
            for n in self.neighbours(cell):
                if n not in dist:
                    dist[n] = dist[cell] + 1
                    queue.append(n)
        return dist

    def pick_start(self, rng: random.Random) -> Tuple[Cell, Direction]:
        """
        A dead end far from the room, and the direction of its way out. The
        camera starts there facing its back wall.
        """
        dist = self.distances_from_room()
        ends = [cell for cell in dist if dist[cell] > 0 and len(self.neighbours(cell)) == 1]
        if not ends:  # can't happen in a perfect maze, but be safe
            ends = [cell for cell in dist if dist[cell] > 0]
        far = max(dist[cell] for cell in ends)
        cell = rng.choice([c for c in ends if dist[c] >= 0.7 * far])
        exits = [d for d in DIRECTIONS if not self.has_wall(cell, d)]
        return cell, rng.choice(exits)

    def solve(self, start: Cell, heading: Direction, solver: str, rng: random.Random) -> List[Cell]:
        """
        The cells the solver walks through, from `start` to the first room
        cell. The hand rules and "random" explore depth first, so they go into
        dead ends and back out of them; "shortest" goes straight there.
        """
        if solver == "shortest":
            came_from: Dict[Cell, Optional[Cell]] = {start: None}
            queue = deque([start])
            goal = start
            while queue:
                goal = queue.popleft()
                if self.in_room(goal):
                    break
                for n in self.neighbours(goal):
                    if n not in came_from:
                        came_from[n] = goal
                        queue.append(n)
            path: List[Cell] = []
            at: Optional[Cell] = goal
            while at is not None:
                path.append(at)
                at = came_from[at]
            return path[::-1]

        path = [start]
        stack = [start]
        visited: Set[Cell] = {start}
        while not self.in_room(path[-1]):
            cell = stack[-1]
            dx, dy = heading
            # Turn order relative to the heading (y down: right of (dx, dy) is (-dy, dx))
            if solver == "right hand":
                order = [(-dy, dx), (dx, dy), (dy, -dx)]
            elif solver == "left hand":
                order = [(dy, -dx), (dx, dy), (-dy, dx)]
            else:
                order = [(-dy, dx), (dx, dy), (dy, -dx)]
                rng.shuffle(order)
            order.append((-dx, -dy))  # only the start can still have its way back unexplored
            nxt = None
            for d in order:
                n = (cell[0] + d[0], cell[1] + d[1])
                if not self.has_wall(cell, d) and n not in visited:
                    nxt, heading = n, d
                    break
            if nxt is None:  # dead end: back out
                stack.pop()
                nxt = stack[-1]
                heading = (nxt[0] - cell[0], nxt[1] - cell[1])
            else:
                visited.add(nxt)
                stack.append(nxt)
            path.append(nxt)
        return path

    def picture_faces(self, path: List[Cell], count: int, start: Cell) -> List[Face]:
        """Up to `count` walls along `path`, spread out, for pictures."""
        faces: List[Face] = []
        seen: Set[Face] = set()
        for cell in path:
            if cell == start or self.in_room(cell):
                continue
            for d in DIRECTIONS:
                if (cell, d) not in seen and self.has_wall(cell, d):
                    seen.add((cell, d))
                    faces.append((cell, d))
        if count <= 0 or not faces:
            return []
        if count >= len(faces):
            return faces
        step = len(faces) / count
        return [faces[int(i * step + step / 2)] for i in range(count)]


# ----------------------------------------------------------------------
# The dance floor's lights
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Light:
    x: float  # on the ceiling, in cells
    y: float
    hue: float
    beat_phase: float  # which part of the beat it flashes on
    orbit: float  # radius of the circle its beam sweeps on the floor
    orbit_speed: float  # radians per second


def make_lights(room: Tuple[int, int, int, int], rng: random.Random) -> List[Light]:
    rx, ry, rw, rh = room
    lights = []
    hues = [(i / (rw * rh) + rng.random()) % 1.0 for i in range(rw * rh)]  # spread round the colour wheel
    rng.shuffle(hues)
    for c in range(rw):
        for r in range(rh):
            lights.append(Light(x=rx + c + 0.5 + rng.uniform(-0.15, 0.15), y=ry + r + 0.5 + rng.uniform(-0.15, 0.15),
                                hue=hues.pop(), beat_phase=rng.choice((0.0, 0.25, 0.5, 0.75)),
                                orbit=rng.uniform(0.2, 0.7), orbit_speed=rng.uniform(0.6, 1.6) * rng.choice((-1, 1))))
    return lights


def light_states(lights: List[Light], t: float, bpm: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(colours n x 3 in 0..1, brightness n, beam spots on the floor n x 2) at time t."""
    beat = t * bpm / 60.0
    colours = np.array([colorsys.hsv_to_rgb((lt.hue + t * 0.04) % 1.0, 0.9, 1.0) for lt in lights], np.float32)
    if bpm > 0:
        flash = np.array([math.cos(math.pi * (beat + lt.beat_phase)) ** 8 for lt in lights], np.float32)
    else:
        flash = np.ones(len(lights), np.float32)
    brightness = 0.35 + 0.65 * flash
    spots = np.array([(lt.x + lt.orbit * math.cos(t * lt.orbit_speed), lt.y + lt.orbit * math.sin(t * lt.orbit_speed))
                      for lt in lights], np.float32)
    return colours, brightness, spots


# ----------------------------------------------------------------------
# The renderer
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Camera:
    x: float
    y: float
    angle: float  # radians; 0 = east (+x), pi/2 = south (+y)
    eye: float = EYE_HEIGHT


@dataclass(frozen=True)
class Sign:
    """
    The start image: a panel standing on the line of its bottom edge, which
    folds down about that edge (its top falling away along `facing`).
    """
    image: np.ndarray  # h x w x 3 uint8, never changed once made
    x: float  # the middle of its bottom edge, in cells
    y: float
    bottom: float  # height of the bottom edge, as a fraction of the wall height
    facing: float  # radians: the way it faces, and falls
    width: float  # in cells
    height: float  # as a fraction of the wall height
    fold: float = 0.0  # radians: 0 = upright, pi/2 = lying flat
    opacity: float = 1.0


def draw_sign(image: np.ndarray, sign: Sign, camera: Camera, ray_x: np.ndarray, ray_y: np.ndarray,
              focal: float, wall_dist: np.ndarray) -> None:
    """
    Blend `sign` into `image` (float, height x width x 3) in place, where it's
    nearer than the walls. Each pixel's ray meets the sign's plane, and the
    point it meets gives the texel.
    """
    if sign.opacity <= 0.0:
        return
    height = image.shape[0]
    fx, fy = math.cos(sign.facing), math.sin(sign.facing)
    right = np.array([-fy, fx, 0.0])  # y down: the right of the way it faces
    up = np.array([math.sin(sign.fold) * fx, math.sin(sign.fold) * fy, math.cos(sign.fold)])
    normal = np.cross(right, up)
    origin = np.array([camera.x, camera.y, camera.eye])
    base = np.array([sign.x, sign.y, sign.bottom])
    # Rays: (ray_x, ray_y) per column, rising (horizon - y) / focal per unit forward
    ray_z = (height / 2.0 - (np.arange(height) + 0.5)) / focal
    denom = normal[0] * ray_x[None, :] + normal[1] * ray_y[None, :] + normal[2] * ray_z[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        t = float(normal @ (base - origin)) / denom  # forward distance to the plane
    rel_x = origin[0] - base[0] + t * ray_x[None, :]
    rel_y = origin[1] - base[1] + t * ray_y[None, :]
    rel_z = origin[2] - base[2] + t * ray_z[:, None]
    s = (rel_x * right[0] + rel_y * right[1]) / sign.width + 0.5
    u = (rel_x * up[0] + rel_y * up[1] + rel_z * up[2]) / sign.height
    hit = (t > 1e-3) & (t < wall_dist[None, :]) & (s >= 0) & (s < 1) & (u >= 0) & (u < 1)
    if not hit.any():
        return
    ih, iw = sign.image.shape[:2]
    rows = np.clip(((1.0 - u[hit]) * ih).astype(np.int64), 0, ih - 1)
    cols = np.clip((s[hit] * iw).astype(np.int64), 0, iw - 1)
    texels = sign.image[rows, cols].astype(np.float32)
    image[hit] = image[hit] * (1.0 - sign.opacity) + texels * sign.opacity


def render(maze: Maze, atlas: np.ndarray, camera: Camera, width: int, height: int, fov: float,
           lights: List[Light], t: float, bpm: float, sign: Optional[Sign] = None) -> np.ndarray:
    """
    One frame, height x width x 3 uint8. Walls are found per column with a
    grid walk (DDA) along the cell edges; floor and ceiling are cast per
    pixel. Dance room surfaces are lit by its lights instead of textured.
    """
    tex_size = atlas.shape[1]
    half_plane = math.tan(math.radians(fov) / 2.0)
    dx, dy = math.cos(camera.angle), math.sin(camera.angle)
    px_, py_ = -dy * half_plane, dx * half_plane  # the camera's right (y down)
    cam_x = (np.arange(width, dtype=np.float64) + 0.5) * 2.0 / width - 1.0
    ray_x = dx + px_ * cam_x
    ray_y = dy + py_ * cam_x
    focal = (width / 2.0) / half_plane  # px per unit at distance 1

    # --- Walls: DDA over cell edges, all columns at once ---
    map_x = np.full(width, math.floor(camera.x), np.int64)
    map_y = np.full(width, math.floor(camera.y), np.int64)
    with np.errstate(divide="ignore"):
        delta_x = np.abs(1.0 / ray_x)
        delta_y = np.abs(1.0 / ray_y)
    step_x = np.where(ray_x < 0, -1, 1)
    step_y = np.where(ray_y < 0, -1, 1)
    side_x = np.where(ray_x < 0, camera.x - map_x, map_x + 1.0 - camera.x) * delta_x
    side_y = np.where(ray_y < 0, camera.y - map_y, map_y + 1.0 - camera.y) * delta_y
    dist = np.full(width, 1e6)
    side = np.zeros(width, np.int8)  # 0: a vertical wall (crossed in x), 1: horizontal
    wall_tex = np.zeros(width, np.int64)
    active = np.ones(width, bool)
    for _ in range(maze.cols + maze.rows + 4):
        if not active.any():
            break
        go_x = active & (side_x < side_y)
        go_y = active & ~go_x
        idx = np.nonzero(go_x)[0]
        if idx.size:
            edge = np.clip(map_x[idx] + (step_x[idx] > 0), 0, maze.cols)
            row = np.clip(map_y[idx], 0, maze.rows - 1)
            hit = maze.vwall[edge, row]
            h = idx[hit]
            dist[h], side[h] = side_x[h], 0
            wall_tex[h] = maze.vtex[edge[hit], row[hit], (step_x[h] < 0).astype(np.int64)]
            active[h] = False
            m = idx[~hit]
            side_x[m] += delta_x[m]
            map_x[m] += step_x[m]
        idx = np.nonzero(go_y)[0]
        if idx.size:
            edge = np.clip(map_y[idx] + (step_y[idx] > 0), 0, maze.rows)
            col = np.clip(map_x[idx], 0, maze.cols - 1)
            hit = maze.hwall[col, edge]
            h = idx[hit]
            dist[h], side[h] = side_y[h], 1
            wall_tex[h] = maze.htex[col[hit], edge[hit], (step_y[h] < 0).astype(np.int64)]
            active[h] = False
            m = idx[~hit]
            side_y[m] += delta_y[m]
            map_y[m] += step_y[m]
    dist = np.maximum(dist, 1e-4)

    # Where along the wall each ray hit, 0..1 left to right as seen
    along = np.where(side == 0, camera.y + dist * ray_y, camera.x + dist * ray_x)
    u = along - np.floor(along)
    flip = ((side == 0) & (ray_x < 0)) | ((side == 1) & (ray_y > 0))
    u = np.where(flip, 1.0 - u, u)

    horizon = height / 2.0
    line = focal / dist  # wall height on screen, px
    top = horizon - (1.0 - camera.eye) * line
    rows_y = np.arange(height, dtype=np.float64)[:, None] + 0.5
    v = (rows_y - top[None, :]) / line[None, :]  # height x width
    is_wall = (v >= 0.0) & (v < 1.0)

    # --- Floor and ceiling: distance per screen row ---
    below = rows_y[:, 0] > horizon
    offset = np.abs(rows_y[:, 0] - horizon)
    offset = np.maximum(offset, 0.5)
    row_dist = np.where(below, camera.eye, 1.0 - camera.eye) * focal / offset
    world_x = camera.x + row_dist[:, None] * ray_x[None, :]
    world_y = camera.y + row_dist[:, None] * ray_y[None, :]

    # --- One lookup per pixel in the atlas, as a flat table of texels; then, while the
    # dance room is in view, its floor and ceiling as lit this frame ---
    cell_x = np.clip(np.floor(world_x).astype(np.int64), 0, maze.cols - 1)
    cell_y = np.clip(np.floor(world_y).astype(np.int64), 0, maze.rows - 1)
    in_room = ~is_wall & maze.room_mask[cell_x, cell_y]
    lit_room = bool(lights) and bool(in_room.any())

    tex_area = tex_size * tex_size
    tu = ((world_x - np.floor(world_x)) * tex_size).astype(np.int64)
    tv = ((world_y - np.floor(world_y)) * tex_size).astype(np.int64)
    texel = np.where(below[:, None], WOOD * tex_area, CEILING * tex_area) + tv * tex_size + tu
    wall_u = (u * tex_size).astype(np.int64)[None, :]
    wall_v = np.clip((v * tex_size).astype(np.int64), 0, tex_size - 1)
    texel = np.where(is_wall, wall_tex[None, :] * tex_area + wall_v * tex_size + wall_u, texel)
    image = atlas.reshape(-1, 3)[texel].astype(np.float32)
    if lit_room:
        # Its floor and ceiling come from this frame's light maps instead (the texels looked up
        # above for those pixels are simply replaced)
        floor_map, ceiling_map = room_light_maps(maze.room, lights, t, bpm)
        map_w, map_h = floor_map.shape[:2]
        rx, ry = maze.room[:2]
        maps = np.concatenate([floor_map.reshape(-1, 3), ceiling_map.reshape(-1, 3)])
        room_px = np.nonzero(in_room)
        mx = np.clip(((world_x[room_px] - rx) * ROOM_MAP_RES).astype(np.int64), 0, map_w - 1)
        my = np.clip(((world_y[room_px] - ry) * ROOM_MAP_RES).astype(np.int64), 0, map_h - 1)
        first = np.where(below[room_px[0]], 0, map_w * map_h)
        image[room_px] = maps[first + mx * map_h + my]

    # Light falls off a little with distance, and walls facing north/south are darker.
    # The dance room's floor and ceiling make their own light
    depth = np.where(is_wall, dist[None, :], row_dist[:, None])
    shade = np.clip(1.05 - 0.045 * depth, 0.45, 1.0)
    shade = np.where(is_wall & (side[None, :] == 1), shade * 0.8, shade)
    if lit_room:
        shade = np.where(in_room, 1.0, shade)
    image *= shade[..., None]

    room_walls = is_wall & (wall_tex[None, :] == DANCE_WALL)
    if lights and room_walls.any():
        # Each wall column is washed with the colours of the lights near where its ray hit,
        # brightest towards the ceiling
        colours, brightness, _ = light_states(lights, t, bpm)
        hit_x, hit_y = camera.x + dist * ray_x, camera.y + dist * ray_y
        lx = np.array([lt.x for lt in lights], np.float32)
        ly = np.array([lt.y for lt in lights], np.float32)
        near = np.exp(-((hit_x[:, None] - lx) ** 2 + (hit_y[:, None] - ly) ** 2) / 0.6)  # width x lights
        wash = near @ (colours * brightness[:, None]) * 55.0  # width x 3
        fade = np.where(room_walls, np.clip(1.3 - v, 0.2, 1.3), 0.0)
        image += wash[None, :, :] * fade[..., None]

    if sign is not None:
        draw_sign(image, sign, camera, ray_x, ray_y, focal, dist)
    return np.clip(image, 0, 255).astype(np.uint8)


def room_light_maps(room: Tuple[int, int, int, int], lights: List[Light], t: float,
                    bpm: float) -> Tuple[np.ndarray, np.ndarray]:
    """
    The dance room's floor and ceiling as they look at time t: two uint8
    (room cols * ROOM_MAP_RES) x (room rows * ROOM_MAP_RES) x 3 maps, indexed
    [x, y]. Lit once per frame, then looked up per pixel.
    """
    rx, ry, rw, rh = room
    res = ROOM_MAP_RES
    x = rx + (np.arange(rw * res, dtype=np.float32)[:, None] + 0.5) / res + np.zeros((1, rh * res), np.float32)
    y = ry + (np.arange(rh * res, dtype=np.float32)[None, :] + 0.5) / res + np.zeros((rw * res, 1), np.float32)
    colours, brightness, spots = light_states(lights, t, bpm)

    # Floor: light-up tiles, each glowing with the light at its centre (so the glow is blocky),
    # plus the bright spots where the beams land
    per_tile = round(res * DANCE_TILE)
    tiles_x = rx + (np.arange(rw * res // per_tile, dtype=np.float32)[:, None] + 0.5) * DANCE_TILE
    tiles_y = ry + (np.arange(rh * res // per_tile, dtype=np.float32)[None, :] + 0.5) * DANCE_TILE
    glow_tile = np.zeros((tiles_x.shape[0], tiles_y.shape[1], 3), np.float32)
    glow_spot = np.zeros((*x.shape, 3), np.float32)
    ceiling = np.full((*x.shape, 3), 4.0, np.float32)
    for i, lt in enumerate(lights):
        sx, sy = spots[i]
        k = colours[i] * brightness[i]
        glow_tile += np.exp(-((tiles_x - sx) ** 2 + (tiles_y - sy) ** 2) / 0.3)[..., None] * k
        glow_spot += np.exp(-((x - sx) ** 2 + (y - sy) ** 2) / 0.06)[..., None] * k
        # Ceiling: black, with a lamp at each light and a halo round it
        d2 = (x - lt.x) ** 2 + (y - lt.y) ** 2
        ceiling += np.exp(-d2 / 0.05)[..., None] * k * 150
        ceiling[d2 < 0.14 ** 2] = 70 + k * 185
    glow_tile = np.repeat(np.repeat(glow_tile, per_tile, axis=0), per_tile, axis=1)
    floor = 6 + glow_tile * 170 + glow_spot * 150
    in_tile = (np.arange(rw * res) % per_tile)[:, None], (np.arange(rh * res) % per_tile)[None, :]
    grout = (in_tile[0] == 0) | (in_tile[1] == 0)
    grout = grout & np.ones(x.shape, bool)
    floor[grout] = 3 + glow_spot[grout] * 50
    return (np.clip(floor, 0, 255).astype(np.uint8), np.clip(ceiling, 0, 255).astype(np.uint8))


# ----------------------------------------------------------------------
# The tile
# ----------------------------------------------------------------------
class Tile3DMazeScanner(AssetScanner):
    """Creates the 3D maze entries for the selection pool from settings (there are no files)."""

    NEEDS_PATH = False

    def scan(self, media_cache: Optional[MediaCache], path: Optional[str] = None, depth: Optional[int] = 0) -> list[MetaTile]:
        cfg = maze3d_config()
        meta_tiles = [
            MetaTile(weight=cfg.weight, type=Tile3DMaze.TYPE, width=round(cfg.aspect * 1000), height=1000,
                     resource_filename=f"3d maze:{i}", json_filename="")
            for i in range(cfg.count)
        ]
        logger.info("Added %d 3D maze tile(s) (%dx%d, room %dx%d).",
                    len(meta_tiles), cfg.cols, cfg.rows, cfg.room_cols, cfg.room_rows)
        return meta_tiles


class Tile3DMaze(Tile):
    """
    Walks a 3D maze, starting once it first comes on screen.
    Phases: "start" (behind the start image) -> "fold" (it folds down) -> "walk" -> "dance"
    -> (a new maze) "start" ...
    """

    TYPE = "3d maze"
    SCANNER = Tile3DMazeScanner

    def __init__(self, meta_tile: MetaTile, x: float, h: int, ctx: TileContext,
                 rng: Optional[random.Random] = None):
        super().__init__(meta_tile, x, h, ctx)
        self._cfg = maze3d_config()
        self._rng = rng or random.Random()
        self._asset_loader = ctx.asset_loader
        self._removed = False
        self._generation = 0  # counts mazes, so pictures loading for an old one are dropped
        self._pending_pictures = 0
        self._ready = False
        self._pool = ctx.pool
        self._now = 0.0
        self._last_time: Optional[float] = None  # None until first visible
        self._image: Optional[QImage] = None  # the latest frame
        self._frame = 0  # counts frames: the content key
        self._job: Optional[Future] = None  # a frame rendering on the worker
        self._stale = True  # something changed that the next frame should show, even facing the start
        self._rendered_at: Optional[float] = None  # when the latest frame was started
        self.cycles = 0
        self._new_maze()

    # ------------------------------------------------------------------
    # Set-up
    # ------------------------------------------------------------------
    def _new_maze(self) -> None:
        cfg = self._cfg
        rng = self._rng
        self._generation += 1
        self.algorithm = rng.choice(list(ALGORITHMS)) if cfg.algorithm == "random" else cfg.algorithm
        self.maze = Maze(cfg.cols, cfg.rows, (cfg.room_cols, cfg.room_rows), self.algorithm, rng)
        self.start, way_out = self.maze.pick_start(rng)
        self.path = self.maze.solve(self.start, way_out, cfg.solver, rng)
        self.lights = make_lights(self.maze.room, rng)

        # The camera starts behind the cell's centre, looking down the corridor out of the dead end
        sx, sy = self.start[0] + 0.5 - way_out[0] * START_BACK, self.start[1] + 0.5 - way_out[1] * START_BACK
        self._pos = (sx, sy)
        self._angle = math.atan2(way_out[1], way_out[0])
        self._way_out = way_out
        self._waypoints = [(c + 0.5, r + 0.5) for c, r in self.path[1:]] + [self.maze.room_centre()]
        self._waypoint = 0
        self.phase = "start"
        self._phase_since: Optional[float] = None  # set on the first tick that runs
        self.room_since: Optional[float] = None
        self.cell = self.start

        # Textures
        np_rng = np.random.default_rng(rng.randrange(2 ** 32))
        size = self._cfg.texture_size
        faces = self.maze.picture_faces(self.path, cfg.pictures, self.start)
        atlas = np.empty((FIRST_PICTURE + len(faces), size, size, 3), np.uint8)
        atlas[BRICK] = brick_texture(size, np_rng)
        atlas[WOOD] = wood_texture(size, np_rng)
        atlas[CEILING] = ceiling_texture(size, np_rng)
        atlas[DANCE_WALL] = dance_wall_texture(size, np_rng)
        atlas[FIRST_PICTURE:] = atlas[BRICK]  # plain brick until a picture arrives
        self.atlas = atlas
        slots = [(face, FIRST_PICTURE + i) for i, face in enumerate(faces)]
        for face, slot in slots:
            self.maze.set_texture(face, slot)
        self.picture_paths: Dict[int, str] = {}
        self.start_image_path: Optional[str] = None
        self._sign_image: Optional[np.ndarray] = None
        self._start_seen = False  # the start image has been seen whole: its countdown is running
        self._pending_pictures = 0
        self._request_start_image()
        self._request_pictures(slots)
        if self._pending_pictures == 0:
            self._ready = True  # nothing to wait for
        self._stale = True

    def _request_start_image(self) -> None:
        """Ask the asset loader for an image from the tile's pool, to stand in front of the solver."""
        loader, pool = self._asset_loader, self._pool
        meta_tile = pool.peek(["image"], self._rng) if pool is not None else None
        if loader is None or meta_tile is None:
            if loader is not None:
                logger.info("%s: no images in its pool, so no start image.", self.meta_tile.resource_filename)
            return  # no start image: the solver sets off at once
        self.start_image_path = meta_tile.resource_filename
        generation = self._generation
        self._pending_pictures += 1
        height = max(16, 2 * self._cfg.texture_size)

        def loaded(image: Optional[QImage]) -> None:
            if self._removed or generation != self._generation:
                return
            self._pending_pictures -= 1
            if image is not None and not image.isNull():
                self._sign_image = qimage_to_rgb(image)
                self._stale = True
            else:
                self.start_image_path = None
            if self._pending_pictures <= 0:
                self._ready = True

        loader.request_scaled_image(meta_tile.resource_filename, height, loaded,
                                    transform=_fit_into(height * 4, height))

    def _request_pictures(self, slots: List[Tuple[Face, int]]) -> None:
        """Ask the asset loader for images already in its cache, scaled to fit each slot's frame."""
        loader = self._asset_loader
        paths = loader.cached_paths() if loader is not None else []
        if loader is None or not paths:
            return  # the walls stay plain brick
        self._rng.shuffle(paths)
        generation = self._generation
        box = picture_box(self._cfg.texture_size)
        for i, (_, slot) in enumerate(slots):
            path = paths[i % len(paths)]
            self._pending_pictures += 1
            self.picture_paths[slot] = path

            def loaded(image: Optional[QImage], slot=slot) -> None:
                self._on_picture(image, generation, slot, box)

            loader.request_scaled_image(path, box[3], loaded, transform=_fit_into(box[2], box[3]))

    def _on_picture(self, image: Optional[QImage], generation: int, slot: int,
                    box: Tuple[int, int, int, int]) -> None:
        """Runs on the GUI thread (via AssetLoader.process_completed)."""
        if self._removed or generation != self._generation:
            return
        self._pending_pictures -= 1
        if image is not None and not image.isNull():
            atlas = self.atlas.copy()  # replaced, not changed, as the worker may be reading it
            atlas[slot] = framed(atlas[BRICK], qimage_to_rgb(image), box)
            self.atlas = atlas
            self._stale = True
        else:
            self.picture_paths.pop(slot, None)  # stays plain brick
        if self._pending_pictures <= 0:
            self._ready = True

    # ------------------------------------------------------------------
    # Walking
    # ------------------------------------------------------------------
    def tick(self, now: float, visible: bool) -> None:
        self._now = now
        self._collect_frame()
        if self._last_time is None:
            if not visible:
                return
            self._last_time = now  # start once the viewer can see it
        if self._phase_since is None:
            self._phase_since = now
        dt = min(MAX_STEP_SECONDS, max(0.0, now - self._last_time))
        self._last_time = now

        if self.phase == "start":
            if self.start_image_path is None:
                self._set_phase("walk", now)  # no start image (or it failed to load): set off at once
            elif not self._start_seen:
                # The countdown starts the first time it's loaded and the whole tile is on screen
                self._phase_since = now
                self._start_seen = self._sign_image is not None and self.fully_visible
            elif now - self._phase_since >= self._cfg.start_seconds:
                self._set_phase("fold", now)
        if self.phase == "fold":
            if now - self._phase_since >= self._cfg.fold_seconds:
                self._set_phase("walk", now)
        elif self.phase == "walk":
            self._walk(dt, now)
        elif self.phase == "dance":
            self._angle += math.radians(self._cfg.dance_spin) * dt
            if (self._cfg.restart_seconds > 0 and self.room_since is not None
                    and now - self.room_since >= self._cfg.restart_seconds):
                self.cycles += 1
                self._new_maze()
                self._phase_since = now

        # Behind the start image nothing moves, so it's only rendered again when something changed.
        # A frame is due a little early, so rounding never makes it wait a whole tick longer
        frame_due = self._rendered_at is None or (self.phase != "start"
                                                  and now - self._rendered_at >= 0.9 / self._cfg.fps)
        if visible and (self._stale or frame_due) and self._job is None:
            self._rendered_at = now
            self._stale = False
            w, h = self.render_size()
            self._job = _render_workers.submit(_render_frame, self.meta_tile.resource_filename, self.maze,
                                               self.atlas, self.camera, w, h, self._cfg.fov, self.lights,
                                               now, self._cfg.bpm, self.sign)
            self._collect_frame()  # done already when tests run jobs inline

    def _collect_frame(self) -> None:
        """Take the frame the worker finished, if it has."""
        job = self._job
        if job is None or not job.done():
            return
        self._job = None
        try:
            self._image = job.result()
            self._frame += 1
        except Exception:
            logger.exception("Rendering %s failed", self.meta_tile.resource_filename)

    def _set_phase(self, phase: str, now: float) -> None:
        self.phase = phase
        self._phase_since = now

    def _walk(self, dt: float, now: float) -> None:
        """Turn on the spot to face the next waypoint, then walk to it; repeat until dt is used up."""
        turn_rate = math.radians(self._cfg.turn_speed)
        while dt > 1e-9 and self._waypoint < len(self._waypoints):
            tx, ty = self._waypoints[self._waypoint]
            x, y = self._pos
            distance = math.hypot(tx - x, ty - y)
            if distance > 1e-6:
                want = math.atan2(ty - y, tx - x)
                diff = (want - self._angle + math.pi) % (2 * math.pi) - math.pi
                if abs(diff) > 1e-4:
                    turn = min(abs(diff), turn_rate * dt)
                    self._angle += math.copysign(turn, diff)
                    dt -= turn / turn_rate
                    continue
                self._angle = want
            move = min(distance, self._cfg.speed * dt)
            if distance > 1e-6:
                self._pos = (x + (tx - x) * move / distance, y + (ty - y) * move / distance)
            dt -= move / self._cfg.speed
            if move >= distance - 1e-9:
                self._pos = (tx, ty)
                self._waypoint += 1
                self.cell = (min(self.maze.cols - 1, int(tx)), min(self.maze.rows - 1, int(ty)))
                if self.room_since is None and self.maze.in_room(self.cell):
                    self.room_since = now
        if self._waypoint >= len(self._waypoints):
            if self.room_since is None:
                self.room_since = now
            self._set_phase("dance", now)

    @property
    def camera(self) -> Camera:
        eye = EYE_HEIGHT
        if self.phase == "dance" and self._cfg.bpm > 0:  # bounce to the beat
            eye += 0.035 * abs(math.sin(math.pi * self._now * self._cfg.bpm / 60.0))
        return Camera(self._pos[0], self._pos[1], self._angle, eye)

    @property
    def sign(self) -> Optional[Sign]:
        """The start image as it stands now, or None once it has folded away (or there's none)."""
        image = self._sign_image
        if image is None or self.phase not in ("start", "fold"):
            return None
        fold, opacity = 0.0, self._cfg.start_opacity
        if self.phase == "fold" and self._phase_since is not None:
            p = min(1.0, (self._now - self._phase_since) / self._cfg.fold_seconds) if self._cfg.fold_seconds > 0 else 1.0
            fold = math.pi / 2 * p * p  # falling: slow at first, then faster
            opacity *= min(1.0, (1.0 - p) / 0.3)  # fades out as it lands
        ih, iw = image.shape[:2]
        box_w, box_h = SIGN_BOX
        scale = min(box_w / iw, box_h / ih)
        width, height = iw * scale, ih * scale
        dx, dy = self._way_out
        return Sign(image=image, x=self._pos[0] + dx * SIGN_DISTANCE, y=self._pos[1] + dy * SIGN_DISTANCE,
                    bottom=EYE_HEIGHT - height / 2, facing=math.atan2(dy, dx), width=width, height=height,
                    fold=fold, opacity=opacity)

    @property
    def position(self) -> Tuple[float, float]:
        return self._pos

    # ------------------------------------------------------------------
    # Tile interface
    # ------------------------------------------------------------------
    def is_ready(self) -> bool:
        return self._ready

    def can_swap(self) -> bool:
        """Only once the solver has been on the dance floor for "dance seconds"."""
        return self.room_since is not None and self._now - self.room_since >= self._cfg.dance_seconds

    def holds_focus(self) -> bool:
        """Zoomed in, the maze stays until it's finished: solved, and danced on for "dance seconds"."""
        return not self.can_swap()

    def describe(self) -> str:
        cfg = self._cfg
        return (f"{self.meta_tile.resource_filename}: {cfg.cols}x{cfg.rows} maze, algorithm \"{self.algorithm}\", "
                f"solver \"{cfg.solver}\", {len(self.path)} steps, at {self.cell}, phase {self.phase}")

    def set_height(self, target_h: int):
        if target_h != self._height:
            self._height = target_h
            self._stale = True  # until then the last frame is scaled to fit

    def content_key(self) -> object:
        return self._frame

    def render_size(self) -> Tuple[int, int]:
        """Pixels rendered: at most "render height" tall, in the tile's shape."""
        h = max(1, min(self._cfg.render_height, self._height))
        return max(1, round(h * self.meta_tile.width / self.meta_tile.height)), h

    def render_image(self) -> QImage:
        """A frame rendered now, on this thread."""
        w, h = self.render_size()
        with timed("render 3d maze", self.meta_tile.resource_filename):
            rgb = render(self.maze, self.atlas, self.camera, w, h, self._cfg.fov, self.lights, self._now,
                         self._cfg.bpm, self.sign)
        return rgb_to_qimage(rgb)

    def draw(self, painter: QPainter) -> None:
        if self._image is None:  # drawn before the first tick's frame is back
            self._image = self.render_image()
            self._frame += 1
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not self._cfg.pixelated)
        painter.drawImage(QRect(int(self.x), 0, self.width, self._height), self._image)
        painter.restore()

    def removed(self):
        self._removed = True
        self._image = None
        if self._job is not None:
            self._job.cancel()
            self._job = None


def _render_frame(name: str, maze: Maze, atlas: np.ndarray, camera: Camera, width: int, height: int, fov: float,
                  lights: List[Light], t: float, bpm: float, sign: Optional[Sign]) -> QImage:
    """Runs on a render worker. Everything it reads is replaced, never changed, by the tile."""
    with background("render 3d maze", name):
        return rgb_to_qimage(render(maze, atlas, camera, width, height, fov, lights, t, bpm, sign))
