import json

import pytest

from src.Settings import (Settings, SettingsSection, get_settings, reset_config_caches, section_config,
                          write_default_settings)


def write_settings(tmp_path, data) -> Settings:
    path = tmp_path / "s.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return Settings(str(path))


def test_missing_file_uses_defaults(tmp_path):
    settings = Settings(str(tmp_path / "nope.json"))
    assert settings.get("global speed") == Settings.DEFAULTS["global speed"]
    assert settings.section("tile 2d maze").get("algorithm") == "random"


def test_missing_file_is_written_with_the_defaults(tmp_path):
    path = tmp_path / "new.json"
    assert write_default_settings(str(path))
    text = path.read_text(encoding="utf-8")
    assert json.loads(text) == Settings.DEFAULTS
    assert '\n  "tile swap seconds": [8.0, 12.0],\n' in text  # short lists stay on one line


def test_an_existing_file_is_never_overwritten(tmp_path):
    path = tmp_path / "new.json"
    path.write_text("{broken", encoding="utf-8")
    assert not write_default_settings(str(path))
    assert path.read_text(encoding="utf-8") == "{broken"


def test_failing_to_write_the_defaults_is_only_logged(tmp_path, caplog):
    assert not write_default_settings(str(tmp_path / "no such folder" / "settings.json"))
    assert "Could not write default settings" in caplog.text


@pytest.mark.parametrize("contents", ["{not json", "[1, 2, 3]"])
def test_invalid_file_uses_defaults(tmp_path, contents):
    settings = write_settings(tmp_path, contents)
    assert settings.get("tile gap") == Settings.DEFAULTS["tile gap"]


def test_partial_file_overrides_only_given_keys(tmp_path):
    settings = write_settings(tmp_path, {"global speed": 2.5, "tile video": {"max loaded videos": 3}})
    assert settings.get("global speed") == 2.5
    assert settings.get("tile gap") == Settings.DEFAULTS["tile gap"]
    video = settings.section("tile video")
    assert video.get("max loaded videos") == 3
    # Other keys in the same section keep their defaults (merged key by key)
    assert video.get("weight per loaded video") == Settings.DEFAULTS["tile video"]["weight per loaded video"]


def test_section_that_is_not_an_object_keeps_defaults(tmp_path):
    settings = write_settings(tmp_path, {"tile video": 5})
    assert settings.section("tile video").get("max loaded videos") == -1


def test_defaults_are_not_mutated_by_overrides(tmp_path):
    write_settings(tmp_path, {"tile 2d maze": {"count": 99}})
    assert Settings.DEFAULTS["tile 2d maze"]["count"] == 2


def test_unknown_keys_are_kept(tmp_path):
    settings = write_settings(tmp_path, {"my new key": [1, 2]})
    assert settings.get("my new key") == [1, 2]
    assert "my new key" in settings


@pytest.mark.parametrize("value, expected", [
    (3, 3.0),
    (2.5, 2.5),
    ("4", 4.0),     # strings that parse as numbers are accepted
    ("abc", 1.0),   # falls back to the default
    (None, 1.0),
    (True, 1.0),    # booleans are not numbers
])
def test_get_number(value, expected):
    section = SettingsSection({"k": value}, {"k": 1.0})
    assert section.get_number("k") == expected


def test_get_number_int_cast():
    assert SettingsSection({"k": 7.9}, {"k": 1}).get_number("k", int) == 7


@pytest.mark.parametrize("value, expected", [
    ([0.5, 1.5], (0.5, 1.5)),
    ([3, 1], (1.0, 3.0)),      # reversed bounds are swapped
    (4, (4.0, 4.0)),           # a single number means a fixed value
    (2.25, (2.25, 2.25)),
    ([1], (8.0, 12.0)),        # everything below falls back to the default
    ([1, 2, 3], (8.0, 12.0)),
    ([1, "x"], (8.0, 12.0)),
    ("x", (8.0, 12.0)),
    (True, (8.0, 12.0)),
    ([True, 2], (8.0, 12.0)),
    (None, (8.0, 12.0)),
])
def test_get_range(value, expected):
    section = SettingsSection({"k": value}, {"k": [8.0, 12.0]})
    assert section.get_range("k") == expected


def test_section_config_caches_until_reset(use_settings):
    calls = []

    @section_config
    def config():
        calls.append(1)
        return get_settings().get("global speed")

    use_settings({"global speed": 3.0})
    assert config() == 3.0
    assert config() == 3.0
    assert len(calls) == 1

    use_settings({"global speed": 4.0})  # installs new settings and resets every cache
    assert config() == 4.0
    reset_config_caches()
    config()
    assert len(calls) == 3


# ----------------------------------------------------------------------
# "layers"
# ----------------------------------------------------------------------
def invalid_layers(layers):
    """The SettingsError's lines for these "layers", which must have none that are valid."""
    from src.ScrollLayer import parse_layer_configs
    from src.Settings import SettingsError
    with pytest.raises(SettingsError) as error:
        parse_layer_configs(layers)
    return str(error.value).splitlines()


def test_layers_parse_speed_overlap_and_pools():
    from src.ScrollLayer import LayerConfig, parse_layer_configs
    layers = parse_layer_configs([
        {"speed": 0.5},
        {"speed": 2, "overlap": 0.1, "pool": " front "},
        {"speed": 1, "pool": ["back", " front", "back"]},  # several pools, each kept once
    ])
    assert layers == [LayerConfig(speed=0.5), LayerConfig(speed=2.0, overlap=0.1, pools=("front",)),
                      LayerConfig(speed=1.0, pools=("back", "front"))]


def test_invalid_layers_are_all_reported():
    lines = invalid_layers([
        {"speed": 1},                      # valid, but the others stop the app
        {"speed": 1, "pool": ""},
        {"speed": 1, "pool": []},
        {"speed": 1, "pool": ["back", 3]},
        {"overlap": 0.1},                  # no speed
        {"speed": "fast"},
        "not an object",
    ])
    assert [line.split(" in settings.json")[0] for line in lines] == [f"Invalid layer {i}" for i in range(1, 7)]
    assert sum("\"pool\" must be a pool name or a non-empty list of them" in line for line in lines) == 3
    assert lines[3].endswith("missing 'speed'")


def test_layers_parse_types():
    from src.ScrollLayer import LayerConfig, parse_layer_configs
    layers = parse_layer_configs([
        {"speed": 1, "types": ["image", " video "]},
        {"speed": 1, "types": []},           # allowed: the layer shows nothing (warned when built)
        {"speed": 1},
    ])
    assert [layer.types for layer in layers] == [("image", "video"), (), None]
    assert layers[0] == LayerConfig(speed=1.0, types=("image", "video"))


def test_invalid_layer_types_list_the_valid_ones():
    lines = invalid_layers([
        {"speed": 1, "types": "image"},          # not a list
        {"speed": 1, "types": ["image", 3]},     # not all names
        {"speed": 1, "types": ["image", "imgae", "vidoe"]},  # misspelled
    ])
    assert len(lines) == 3 and all(line.endswith("Valid tile types: 'image', 'video', '2d maze', '3d pipes', '3d maze'.") for line in lines)
    assert sum("\"types\" must be a list of tile type names" in line for line in lines) == 2
    assert "\"types\" has unknown tile type(s) 'imgae', 'vidoe'." in lines[2]


@pytest.mark.parametrize("layers", [{"speed": 1}, [], None, "layers"])
def test_layers_must_be_a_list_of_at_least_one(layers):
    assert invalid_layers(layers) == [f"Setting \"layers\" must be a list of at least one layer, got {layers!r}."]


def test_layers_parse_height():
    from src.ScrollLayer import parse_layer_configs
    layers = parse_layer_configs([
        {"speed": 1, "height": 0.75},
        {"speed": 1, "height": 1},
        {"speed": 1},
    ])
    assert [layer.height for layer in layers] == [0.75, 1.0, None]
    lines = invalid_layers([
        {"speed": 1, "height": 0},
        {"speed": 1, "height": 75},     # a percentage, not a fraction
        {"speed": 1, "height": "25%"},
        {"speed": 1, "height": True},
    ])
    assert len(lines) == 4 and all("\"height\" must be a fraction of the screen height" in line for line in lines)


# ----------------------------------------------------------------------
# layer_heights(): each layer's share of the screen
# ----------------------------------------------------------------------
def heights(*layers):
    from src.ScrollLayer import LayerConfig, layer_heights
    return layer_heights([LayerConfig(speed=1.0, **kwargs) for kwargs in layers])


def test_layers_without_heights_share_the_screen_equally():
    assert heights({}, {}, {}) == pytest.approx([1 / 3] * 3)
    assert heights({}, {"overlap": 0.1}) == pytest.approx([0.55, 0.55])  # overlaps make the bands taller
    assert heights() == []


def test_layer_heights_split_the_screen():
    assert heights({"height": 0.75}, {"height": 0.25}) == pytest.approx([0.75, 0.25])
    assert heights({"height": 0.75}, {}) == pytest.approx([0.75, 0.25])           # the rest goes to the other
    assert heights({}, {"height": 0.5}, {}) == pytest.approx([0.25, 0.5, 0.25])
    assert heights({"height": 0.7}, {"overlap": 0.1}) == pytest.approx([0.7, 0.4])  # 0.7 + 0.4 - 0.1 overlap


def test_layer_heights_that_dont_fill_the_screen_are_scaled(caplog):
    assert heights({"height": 0.3}, {"height": 0.1}) == pytest.approx([0.75, 0.25])
    assert "add up to 40% of the screen, not 100%" in caplog.text


def test_layer_heights_that_leave_nothing_for_the_others(caplog):
    # The layer without a height gets an equal share (1/3), then everything is scaled to fit
    assert heights({"height": 0.6}, {"height": 0.6}, {}) == pytest.approx([0.6 / 1.53333, 0.6 / 1.53333,
                                                                             0.33333 / 1.53333], rel=1e-4)
    assert "leaving nothing for the 1 layer(s) without a \"height\"" in caplog.text
