"""
Global effects: GPU effects over the whole screen rather than one tile,
such as the ripples of a water drop landing on the screen.

Each enabled effect starts on its own every "interval seconds" (a random
wait in [min, max]) and plays once over "seconds". Every frame the widget
paints its scene as usual; then, while an effect runs, the part of the
screen it covers is copied into a texture and the effect's shader draws
over it. Several running effects chain, each one reading the previous
one's output.

Effects only run on the OpenGL renderer. Everywhere else (the raster
renderer, the offscreen test platform, a shader that fails to compile, or
"global effects" -> "enabled": false) the scene is drawn plainly.

This module is the core: the GlobalEffect base class, helpers for reading
their settings, the shared "global effects" settings, and GlobalEffects,
which the widget owns to start, tick and draw them. Each effect lives in
its own GlobalEffect<Name>.py module and is registered in
GlobalEffectTypes.py.

To add an effect: in a new module, subclass GlobalEffect, set NAME, write
its GLSL file in src/shaders/global/ and name it in SHADER (it defines
`vec4 shade(vec2 uv)` returning a premultiplied colour; see
global/inputs.glsl), add a config dataclass with `enabled`, `interval` and
`seconds` and a read_config() for it, override area()/set_uniforms() as
needed, and add the class to GLOBAL_EFFECTS in GlobalEffectTypes.py. Its
settings go in "global effects" -> NAME.
"""

import logging
import random
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Optional, Tuple, Type

from PySide6.QtCore import QRect, QRectF, QSize
from PySide6.QtGui import QPainter

from src import GLContext, GLDrawing, GLShaders
from src.Settings import SettingsSection, get_settings, section_config

logger = logging.getLogger(__name__)

SETTINGS_SECTION = "global effects"  # this module's section in settings.json


# ----------------------------------------------------------------------
# Base class
# ----------------------------------------------------------------------
class GlobalEffect:
    """
    One run of an effect over the screen. A new instance is made each time
    the effect starts, so it may keep random state (e.g. where a drop lands).
    It plays once: `t` goes 0 -> 1 over `config.seconds`, and its GLSL must
    end exactly on the plain screen at t = 1.

    SHADER is its GLSL file under src/shaders (e.g. "global/water_drop.glsl"),
    which defines `vec4 shade(vec2 uv)`. It comes after global/inputs.glsl:

        vec2 uv;                  // 0..1 across the captured area, (0, 0) at the top left
        uniform sampler2D screen; // the screen so far (unit 0); sample with tile_uv(uv)
        uniform vec2 size;        // the texture's size in device pixels
    """
    NAME: ClassVar[str] = ""
    SHADER: ClassVar[str] = ""
    INPUTS: ClassVar[str] = "global/inputs.glsl"

    @classmethod
    def program_spec(cls) -> GLShaders.ProgramSpec:
        return f"global effect {cls.NAME}", (cls.INPUTS, cls.SHADER)

    def __init__(self, config: Any, rng: random.Random, screen: QRectF, now: float):
        """`screen` is the widget's rect, `now` the GlobalEffects clock when it starts."""
        self.config = config
        self.screen = QRectF(screen)
        self.started = now
        self.t = 0.0
        self.done = False
        self._input = GLDrawing.TileTarget()  # what this effect reads: the screen, or the previous effect's output

    @classmethod
    def read_config(cls, section: SettingsSection) -> Any:
        """Validated settings from this effect's section; must have `enabled`, `interval` and `seconds`."""
        raise NotImplementedError

    def tick(self, now: float) -> None:
        if self.done:
            return
        self.t = min(1.0, (now - self.started) / self.config.seconds)
        if self.t >= 1.0:
            self.done = True
            self.release()  # nothing more to draw; free the texture now

    def active(self) -> bool:
        return not self.done

    def area(self) -> QRectF:
        """The part of the screen (widget coordinates) this effect changes. Smaller is cheaper."""
        return QRectF(self.screen)

    def set_uniforms(self, program, box: QRectF, size: QSize) -> None:
        """
        Set this effect's own uniforms (the program is bound). `box` is the
        captured area in widget coordinates, which uv spans, and `size` its
        texture's size in device pixels.
        """
        GLShaders.set_uniform(program, "t", self.t)

    def release(self) -> None:
        """Done or dropped: free the GL resources (deferred)."""
        self._input.release()


# ----------------------------------------------------------------------
# Helpers for each effect's read_config()
# ----------------------------------------------------------------------
def read_interval(section: SettingsSection) -> Tuple[float, float]:
    """The "interval seconds" key: [min, max] wait between starts, at least 1 s."""
    lo, hi = section.get_range("interval seconds")
    return max(1.0, lo), max(1.0, hi)


def read_seconds(section: SettingsSection) -> float:
    """The "seconds" key, at least 0.1."""
    return max(0.1, section.get_number("seconds"))


def read_fraction(section: SettingsSection, key: str, lo: float, hi: float) -> float:
    """A number clamped to lo..hi."""
    return min(hi, max(lo, section.get_number(key)))


# ----------------------------------------------------------------------
# The registered effects
# ----------------------------------------------------------------------
def global_effect_types() -> Dict[str, Type[GlobalEffect]]:
    """
    GlobalEffectTypes.GLOBAL_EFFECTS: every global effect by NAME.
    Imported here rather than at the top because each effect module imports
    this one for its base class.
    """
    from src.GlobalEffectTypes import GLOBAL_EFFECTS
    return GLOBAL_EFFECTS


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class GlobalEffectsConfig:
    enabled: bool              # master switch
    effects: Dict[str, Any]    # NAME -> that effect's config (has .enabled, .interval and .seconds)


@section_config
def effects_config() -> GlobalEffectsConfig:
    """Validated "global effects" settings, read once."""
    section = get_settings().section(SETTINGS_SECTION)
    return GlobalEffectsConfig(
        enabled=bool(section.get("enabled")),
        effects={name: cls.read_config(section.section(name)) for name, cls in global_effect_types().items()},
    )


def shader_programs() -> List[GLShaders.ProgramSpec]:
    """The programs of the global effects that are switched on, for precompiling."""
    cfg = effects_config()
    if not cfg.enabled:
        return []
    return [cls.program_spec() for name, cls in global_effect_types().items() if cfg.effects[name].enabled]


# ----------------------------------------------------------------------
# The running effects, owned by the widget
# ----------------------------------------------------------------------
class GlobalEffects:
    """
    Starts each enabled effect at random intervals, ticks the running ones,
    and draws them over the painted scene. Time is its own clock, advanced
    by tick(), so it follows the widget's frame steps.
    """

    def __init__(self, rng: Optional[random.Random] = None):
        self._rng = rng or random.Random()
        self.now = 0.0
        self._next: Dict[str, float] = {}  # NAME -> when it starts next
        self.running: List[GlobalEffect] = []  # in the order they started, which is the order they draw

    def tick(self, seconds: float, screen: QRectF, may_start: bool = True) -> None:
        """
        Advance by `seconds`: running effects move on (finished ones are
        dropped), and effects whose time has come start, unless `may_start`
        is False (then they start once it is True again).
        """
        self.now += seconds
        cfg = effects_config()
        if not cfg.enabled:
            self.release()
            return
        for effect in self.running:
            effect.tick(self.now)
        self.running = [e for e in self.running if not e.done]
        if screen.isEmpty():
            return
        for name, effect_cfg in cfg.effects.items():
            if not effect_cfg.enabled:
                self._next.pop(name, None)
                continue
            due = self._next.get(name)
            if due is None:
                self._next[name] = self.now + self._rng.uniform(*effect_cfg.interval)
            elif self.now >= due and may_start:
                self.start(name, screen)

    def start(self, name: str, screen: QRectF) -> GlobalEffect:
        """Start the effect `name` now (whether or not it is due), and schedule its next start."""
        cfg = effects_config().effects[name]
        effect = global_effect_types()[name](cfg, self._rng, screen, self.now)
        self.running.append(effect)
        self._next[name] = self.now + self._rng.uniform(*cfg.interval)
        logger.debug("Global effect %s started.", name)
        return effect

    def release(self) -> None:
        """Drop every running effect, freeing its GL resources (deferred)."""
        for effect in self.running:
            effect.release()
        self.running = []

    def draw(self, painter: QPainter) -> None:
        """
        Draw the running effects over what `painter` has painted so far.
        Call at the end of painting the widget, on the widget's own painter
        (no transform but the device pixel ratio, no clip).
        """
        effects = [e for e in self.running if e.active()] if effects_config().enabled else []
        if effects and GLContext.is_gl_painter(painter):
            _draw_gl(painter, effects)


def _draw_gl(painter: QPainter, effects: List[GlobalEffect]) -> None:
    passes = []
    for effect in effects:
        program = GLShaders.shader_program(*effect.program_spec())
        if program is not None:
            passes.append((effect, program))
    if not passes:
        return

    # The area every pass covers, snapped to whole device pixels so the copy matches the quad
    area = QRectF()
    for effect, _ in passes:
        area = area.united(effect.area())
    whole = GLDrawing.PaintState.of(painter, area)
    device = whole.device_rect.toAlignedRect().intersected(QRect(0, 0, whole.target.width(), whole.target.height()))
    if device.isEmpty():
        return
    inverse, invertible = whole.transform.inverted()
    if not invertible:
        return
    box = inverse.mapRect(QRectF(device))
    state = GLDrawing.PaintState.of(painter, box)
    size = device.size()

    with GLContext.native_painting(painter) as gl:
        passes[0][0]._input.capture(gl, device, state)
        for index, (effect, program) in enumerate(passes):
            source = effect._input

            def set_uniforms(p, effect=effect, source=source) -> None:
                GLShaders.set_sampler(p, "screen", 0)
                GLShaders.set_uniform(p, "size", source.size.width(), source.size.height())
                effect.set_uniforms(p, box, source.size)

            if index + 1 < len(passes):  # into the next effect's input
                with passes[index + 1][0]._input.bound(gl, size):
                    GLDrawing.draw_quad(gl, program, source.offscreen_state(box), (source.texture_id,),
                                        set_uniforms)
            else:  # the last pass goes onto the screen, over the area it was copied from
                GLDrawing.draw_quad(gl, program, state, (source.texture_id,), set_uniforms)

