"""
Global effects (src/GlobalEffects.py): settings, scheduling, animation
clocks, and on OpenGL, what they draw over the screen.

The GL tests skip under the default offscreen platform; run them with
    .venv\\Scripts\\python -m pytest --gl tests/test_global_effects.py
"""

import gc
import random

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor

import helpers
from src import GLContext, GlobalEffects
from src.GlobalEffects import GlobalEffect, effects_config
from src.GlobalEffectTypes import GLOBAL_EFFECTS
from src.GlobalEffectWaterDrop import WaterDropEffect
from src.ScrollLayer import LayerConfig
from src.ScrollWidget import EndlessScrollWidget
from src.ScrollWidgetGL import GLEndlessScrollWidget
from helpers import mismatch, pixels

W, H = 240, 160
SCREEN = QRectF(0, 0, W, H)


def every_effect(**values) -> dict:
    """The same settings for every global effect, e.g. every_effect(enabled=False)."""
    return {name: dict(values) for name in GLOBAL_EFFECTS}


def drop(t: float, centre=(W / 2, H / 2)) -> WaterDropEffect:
    """A water drop at `centre`, at `t`."""
    effect = WaterDropEffect(effects_config().effects["water drop"], random.Random(0), SCREEN, 0.0)
    effect.centre, effect.t = QPointF(*centre), t
    return effect


def scene(painter) -> None:
    """Four coloured quadrants, so any bending of their edges shows."""
    colours = [QColor(n) for n in ("red", "green", "blue", "yellow")]
    w, h = W / 2, H / 2
    for index, colour in enumerate(colours):
        painter.fillRect(QRectF((index % 2) * w, (index // 2) * h, w, h), colour)


def with_effects(*effects: GlobalEffect):
    """A paint function: the scene, then the effects over it, the way the widget paints."""
    manager = GlobalEffects.GlobalEffects()
    manager.running = list(effects)

    def paint(painter) -> None:
        scene(painter)
        manager.draw(painter)
    return paint


# ----------------------------------------------------------------------
# Settings and scheduling
# ----------------------------------------------------------------------
def test_registry():
    assert list(GLOBAL_EFFECTS) == ["water drop"]
    for name, cls in GLOBAL_EFFECTS.items():
        assert cls.NAME == name and issubclass(cls, GlobalEffect)


def test_config_validation(use_settings):
    use_settings({"global effects": {"water drop": {
        "interval seconds": [30, -5], "seconds": 0, "radius": 0, "strength": 5, "wavelength": 0}}})
    cfg = effects_config()
    assert cfg.enabled
    drop_cfg = cfg.effects["water drop"]
    assert drop_cfg.interval == (1.0, 30.0) and drop_cfg.seconds == 0.1
    assert drop_cfg.radius == 0.05 and drop_cfg.strength == 0.1 and drop_cfg.wavelength == 0.002


def test_effects_start_at_their_interval(use_settings):
    use_settings({"global effects": {"water drop": {"interval seconds": [5, 5], "seconds": 2}}})
    effects = GlobalEffects.GlobalEffects(random.Random(0))
    effects.tick(0.0, SCREEN)          # schedules the first drop 5 s from now
    effects.tick(4.9, SCREEN)
    assert effects.running == []
    effects.tick(0.2, SCREEN)
    assert [e.NAME for e in effects.running] == ["water drop"]
    first = effects.running[0]
    assert SCREEN.contains(first.centre)
    effects.tick(1.0, SCREEN)
    assert first.t == pytest.approx(0.5)
    effects.tick(1.5, SCREEN)          # finished after 2 s and dropped
    assert first.done and effects.running == []
    effects.tick(2.4, SCREEN)          # the next one is due 5 s after the first started (at 5.1 s)
    assert effects.running == []
    effects.tick(0.2, SCREEN)
    assert len(effects.running) == 1 and effects.running[0] is not first


def test_effects_wait_while_they_may_not_start(use_settings):
    use_settings({"global effects": {"water drop": {"interval seconds": [1, 1]}}})
    effects = GlobalEffects.GlobalEffects(random.Random(0))
    effects.tick(0.0, SCREEN)
    effects.tick(3.0, SCREEN, may_start=False)
    assert effects.running == []
    effects.tick(0.0, SCREEN)          # overdue: starts as soon as it may
    assert len(effects.running) == 1


SOON = {"interval seconds": [1, 1]}


@pytest.mark.parametrize("section", [
    {"enabled": False, **every_effect(**SOON)},   # master switch
    every_effect(enabled=False, **SOON),
])
def test_effects_can_be_turned_off(use_settings, section):
    use_settings({"global effects": section})
    effects = GlobalEffects.GlobalEffects(random.Random(0))
    for _ in range(10):
        effects.tick(1.0, SCREEN)
    assert effects.running == []


def test_turning_effects_off_drops_the_running_ones(use_settings):
    effects = GlobalEffects.GlobalEffects(random.Random(0))
    effect = effects.start("water drop", SCREEN)
    released = []
    effect.release = lambda: released.append(effect)
    use_settings({"global effects": {"enabled": False}})
    effects.tick(0.1, SCREEN)
    assert effects.running == [] and released == [effect]


def test_finished_effect_frees_its_texture(use_settings):
    use_settings({"global effects": {"water drop": {"seconds": 1.0}}})
    effects = GlobalEffects.GlobalEffects(random.Random(0))
    effect = effects.start("water drop", SCREEN)
    released = []
    effect.release = lambda: released.append(effect)
    effects.tick(0.5, SCREEN)
    assert released == []
    effects.tick(0.6, SCREEN)
    assert released == [effect]


@pytest.mark.parametrize("seed", range(10))
def test_water_drop_area_holds_the_drop_and_stays_on_screen(use_settings, seed):
    effect = WaterDropEffect(effects_config().effects["water drop"], random.Random(seed), SCREEN, 0.0)
    area = effect.area()
    assert area.contains(effect.centre) and SCREEN.contains(area)


def test_widget_ticks_the_effects(qapp, use_settings):
    use_settings({"global effects": {"water drop": {"interval seconds": [1, 1]}}})
    w = EndlessScrollWidget(fullscreen=False, layers=[LayerConfig(speed=1.0)])
    try:
        w._timer.stop()
        w.resize(400, 200)
        for _ in range(70):  # a little over a second of reference frames
            w._tick()
        assert [e.NAME for e in w._effects.running] == ["water drop"]
        w.grab()  # raster: the effect isn't drawn, and painting doesn't fail
    finally:
        w._asset_loader.shutdown()
        w.close()


# ----------------------------------------------------------------------
# Drawing
# ----------------------------------------------------------------------
def test_without_gl_the_scene_is_drawn_plainly(qapp, use_settings):
    a = helpers.render_raster(with_effects(drop(0.3)), (W, H))
    b = helpers.render_raster(scene, (W, H))
    assert mismatch(a, b, tolerance=0) == 0.0


def gl_image(paint):
    return helpers.render_gl(paint, (W, H))


def test_water_drop_ripples_the_screen_inside_its_area(gl, use_settings):
    effect = drop(0.3)
    rippled, flat = gl_image(with_effects(effect)), gl_image(scene)
    assert mismatch(rippled, flat) > 0.005  # the quadrant edges are bent
    # Nothing outside the drop's area changes
    area = effect.area().toAlignedRect()
    changed = (abs(pixels(rippled) - pixels(flat)).max(axis=2) > 0)
    changed[area.top():area.bottom() + 1, area.left():area.right() + 1] = False
    assert not changed.any()


def test_water_drop_crosses_what_lies_under_it(gl, use_settings):
    """Dropped where the four quadrants meet, the ripples bend all four of them: it isn't one tile's effect."""
    rippled, flat = gl_image(with_effects(drop(0.25))), gl_image(scene)
    diff = abs(pixels(rippled) - pixels(flat)).max(axis=2) > 8
    for top, left in ((0, 0), (0, W // 2), (H // 2, 0), (H // 2, W // 2)):
        assert diff[top:top + H // 2, left:left + W // 2].any()


def test_finished_water_drop_matches_the_plain_screen(gl, use_settings):
    assert mismatch(gl_image(with_effects(drop(1.0))), gl_image(scene)) == 0.0


def test_effects_chain(gl, use_settings):
    one = gl_image(with_effects(drop(0.3, centre=(60, 50))))
    two = gl_image(with_effects(drop(0.3, centre=(60, 50)), drop(0.3, centre=(180, 110))))
    assert mismatch(one, two) > 0.002  # the second drop shows too
    # ...and the first one is still there, where only it reaches
    assert mismatch(one.copy(0, 0, 100, 80), two.copy(0, 0, 100, 80)) == 0.0


def test_inactive_effects_cost_nothing(gl, use_settings, monkeypatch):
    effect = drop(1.0)
    effect.done = True
    monkeypatch.setattr(GlobalEffects, "_draw_gl", lambda *a: pytest.fail("ran a shader pass"))
    gl_image(with_effects(effect))


def test_master_switch_off_draws_plainly(gl, use_settings):
    use_settings({"global effects": {"enabled": False}})
    assert mismatch(gl_image(with_effects(drop(0.3))), gl_image(scene)) == 0.0


def test_release_defers_the_texture(gl, use_settings):
    effect = drop(0.3)
    gl_image(with_effects(effect))
    before = GLContext.pending_garbage()
    effect.release()
    assert GLContext.pending_garbage() == before + 1


def test_destroying_the_opengl_widget_frees_its_gl_objects(qapp, gl, use_settings, capfd):
    gc.collect()  # other tests' widgets
    before = set(GLContext._states)
    w = GLEndlessScrollWidget(fullscreen=False, layers=[LayerConfig(speed=0.0)])
    w._timer.stop()
    w.resize(W, H)
    for _ in range(3):
        w.grabFramebuffer()  # compiles the shaders, and uses the GPU timer
    assert set(GLContext._states) != before
    w._asset_loader.shutdown()
    w.close()
    del w
    gc.collect()
    assert set(GLContext._states) <= before
    assert "Traceback" not in capfd.readouterr().err  # an exception in a Qt signal is only printed


def test_opengl_widget_draws_a_running_drop(qapp, gl, use_settings):
    """In the real widget (multisampled), the drop changes the frame and ends on the plain one."""
    use_settings({"global effects": {"water drop": {"interval seconds": [1000, 1000]}}})
    w = GLEndlessScrollWidget(fullscreen=False, layers=[LayerConfig(speed=0.0)])
    try:
        w._timer.stop()
        w.resize(W, H)
        w._paint_layers = scene  # a still, known picture in place of the layers
        flat = w.grabFramebuffer()
        effect = w._effects.start("water drop", QRectF(w.rect()))
        effect.centre, effect.t = QPointF(W / 2, H / 2), 0.3
        rippled = w.grabFramebuffer()
        assert mismatch(rippled, flat) > 0.005
        effect.t = 1.0
        assert mismatch(w.grabFramebuffer(), flat) == 0.0
    finally:
        w._asset_loader.shutdown()
        w.close()
