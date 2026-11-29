"""assets.json parsing, the image/video scanners and the tile type registry."""

import json

import pytest
from PIL import Image

from src.AssetLibrary import load_meta_tiles
from src.AssetScanner import AssetScanner, AssetSource, list_media_files, read_asset_sources
from src.MediaCache import MediaCache
from src.Tile import TileContext
from src.TileImage import TileImageScanner
from src.TileTypes import TILE_TYPES, create_tile
from src.TileVideo import TileVideoScanner
from helpers import meta


def posix(path) -> str:
    return str(path).replace("\\", "/")


# ----------------------------------------------------------------------
# assets.json
# ----------------------------------------------------------------------
def write_assets(tmp_path, data) -> str:
    path = tmp_path / "assets.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_sources_in_order(tmp_path):
    pics, vids = tmp_path / "pics", tmp_path / "vids"
    pics.mkdir()
    vids.mkdir()
    path = write_assets(tmp_path, {"sources": [
        {"type": "maze", "path": posix(pics)},
        {"type": "image", "path": posix(pics)},
        {"type": "video", "path": str(vids)},  # backslashes are normalized
    ]})
    assert read_asset_sources(path) == [
        AssetSource("maze", posix(pics), 0),
        AssetSource("image", posix(pics), 0),
        AssetSource("video", posix(vids), 0),
    ]


def test_unknown_top_level_keys_are_reported_and_ignored(tmp_path, caplog):
    # e.g. the old "image_paths" list, which is no longer read
    pics = tmp_path / "pics"
    pics.mkdir()
    path = write_assets(tmp_path, {"image_paths": [posix(pics)], "sources": [{"type": "video", "path": posix(pics)}]})
    assert read_asset_sources(path) == [AssetSource("video", posix(pics), 0)]
    assert "Ignoring unknown key(s)" in caplog.text and "image_paths" in caplog.text


def test_sources_must_be_a_list(tmp_path, caplog):
    path = write_assets(tmp_path, {"sources": {"type": "image", "path": "C:/pics"}})
    assert read_asset_sources(path) == []
    assert "must be a list" in caplog.text


def test_recursive_per_source_and_default(tmp_path, caplog):
    pics = tmp_path / "pics"
    pics.mkdir()
    p = posix(pics)
    path = write_assets(tmp_path, {
        "recursive": 2,  # default for sources without their own
        "sources": [
            {"type": "image", "path": p, "recursive": True},
            {"type": "image", "path": p, "recursive": False},
            {"type": "image", "path": p, "recursive": 1},
            {"type": "image", "path": p},
            {"type": "image", "path": p, "recursive": "yes"},  # invalid: logged, not recursive
            {"type": "image", "path": p, "recursive": -1},
        ],
    })
    depths = [s.depth for s in read_asset_sources(path)]
    assert depths == [None, 0, 1, 2, 0, 0]
    assert caplog.text.count("\"recursive\" must be") == 2


def test_recursive_defaults_to_off(tmp_path):
    pics = tmp_path / "pics"
    pics.mkdir()
    path = write_assets(tmp_path, {"sources": [{"type": "image", "path": posix(pics)}]})
    assert read_asset_sources(path)[0].depth == 0


# ----------------------------------------------------------------------
# Walking folders
# ----------------------------------------------------------------------
@pytest.fixture
def tree(tmp_path):
    """
    root/a.png, root/z.txt
    root/sub/b.png
    root/sub/deeper/c.png
    root/.thumbnails/t.png
    root/archive/old.png
    """
    root = tmp_path / "root"
    for folder in ("sub/deeper", ".thumbnails", "archive"):
        (root / folder).mkdir(parents=True)
    for name in ("a.png", "z.txt", "sub/b.png", "sub/deeper/c.png", ".thumbnails/t.png", "archive/old.png"):
        (root / name).write_bytes(b"")
    return root


def names(files, root):
    return [f[len(posix(root)) + 1:] for f in files]


def test_depth_limits_how_far_down_files_are_found(tree):
    assert names(list_media_files(str(tree), {".png"}, 0), tree) == ["a.png"]
    assert names(list_media_files(str(tree), {".png"}, 1), tree) == ["a.png", "archive/old.png", "sub/b.png"]
    assert names(list_media_files(str(tree), {".png"}, None), tree) == [
        "a.png", "archive/old.png", "sub/b.png", "sub/deeper/c.png"]


def test_dot_folders_and_the_archive_directory_are_skipped(tree, use_settings):
    use_settings({"archive directory": str(tree / "archive")})
    assert names(list_media_files(str(tree), {".png"}, None), tree) == ["a.png", "sub/b.png", "sub/deeper/c.png"]


def test_the_archive_directory_itself_can_still_be_a_source(tree, use_settings):
    # Only subfolders are pruned; listing the archive directly is a deliberate choice
    use_settings({"archive directory": str(tree / "archive")})
    assert names(list_media_files(str(tree / "archive"), {".png"}, None), tree / "archive") == ["old.png"]


def test_recursive_image_scan_finds_sidecars_next_to_each_image(tmp_path, media_cache):
    sub = tmp_path / "sub"
    sub.mkdir()
    make_image(tmp_path, "top.png", (300, 200))
    make_image(sub, "nested.png", (300, 200), sidecar={"weight": 7})
    found = {m.resource_filename.rsplit("/", 1)[1]: m for m in TileImageScanner().scan(media_cache, posix(tmp_path), None)}
    assert sorted(found) == ["nested.png", "top.png"]
    assert found["nested.png"].weight == 7
    assert found["nested.png"].json_filename == posix(sub / "nested.json")
    assert sorted(scan_images(tmp_path, media_cache)) == ["top.png"]  # not recursive by default


# ----------------------------------------------------------------------
# Collecting every source's MetaTiles (AssetLibrary)
# ----------------------------------------------------------------------
def image_names(meta_tiles):
    return sorted(m.resource_filename.rsplit("/", 1)[1] for m in meta_tiles if m.type == "image")


def test_overlapping_sources_load_each_file_once(tmp_path, media_cache, caplog):
    sub = tmp_path / "sub"
    sub.mkdir()
    make_image(tmp_path, "top.png")
    make_image(sub, "nested.png")
    sources = [AssetSource("image", posix(tmp_path), None),
               AssetSource("image", posix(sub), 0)]  # inside the first source
    with caplog.at_level("INFO"):
        meta_tiles = load_meta_tiles(sources, media_cache)
    assert image_names(meta_tiles) == ["nested.png", "top.png"]
    assert "already loaded from another source" in caplog.text


def test_sources_load_in_order_then_the_procedural_types(tmp_path, media_cache):
    make_image(tmp_path, "a.png")
    meta_tiles = load_meta_tiles([AssetSource("image", posix(tmp_path))], media_cache)
    assert meta_tiles[0].type == "image"
    procedural = {name for name, cls in TILE_TYPES.items() if cls.SCANNER and not cls.SCANNER.NEEDS_PATH}
    assert procedural and procedural <= {m.type for m in meta_tiles[1:]}


def test_unknown_tile_type_is_reported(media_cache, caplog):
    with caplog.at_level("ERROR"):
        meta_tiles = load_meta_tiles([AssetSource("hologram", "C:/somewhere")], media_cache)
    assert "Unknown tile type" in caplog.text
    assert all(m.type != "hologram" for m in meta_tiles)


def test_disabled_missing_and_invalid_sources_are_skipped(tmp_path):
    pics = tmp_path / "pics"
    pics.mkdir()
    path = write_assets(tmp_path, {
        "sources": ["not an object", {"type": "image"}, {"path": posix(pics)}, {"type": 3, "path": posix(pics)},
                    {"type": "image", "path": "#" + posix(pics)},
                    {"type": "image", "path": posix(tmp_path / "missing")},
                    {"type": "image", "path": 42}],
    })
    assert read_asset_sources(path) == []


@pytest.mark.parametrize("contents", [None, "{broken", "[]"])
def test_missing_or_invalid_assets_file(tmp_path, contents):
    path = tmp_path / "assets.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    assert read_asset_sources(str(path)) == []


# ----------------------------------------------------------------------
# Image scanner
# ----------------------------------------------------------------------
@pytest.fixture
def media_cache(tmp_path):
    return MediaCache(str(tmp_path / "cache" / "media.json"))


def make_image(folder, name, size=(300, 200), sidecar=None):
    Image.new("RGB", size, "red").save(folder / name)
    if sidecar is not None:
        stem = name.rsplit(".", 1)[0]
        (folder / f"{stem}.json").write_text(
            sidecar if isinstance(sidecar, str) else json.dumps(sidecar), encoding="utf-8")


def scan_images(folder, media_cache):
    return {m.resource_filename.rsplit("/", 1)[1]: m for m in TileImageScanner().scan(media_cache, posix(folder))}


def test_image_scan_reads_sizes_and_filters_extensions(tmp_path, media_cache):
    make_image(tmp_path, "a.png", (300, 200))
    make_image(tmp_path, "b.JPG", (64, 48))
    make_image(tmp_path, "c.bmp", (10, 20))
    (tmp_path / "notes.txt").write_text("not an image")
    found = scan_images(tmp_path, media_cache)
    assert sorted(found) == ["a.png", "b.JPG", "c.bmp"]
    assert (found["a.png"].width, found["a.png"].height) == (300, 200)
    assert found["a.png"].type == "image"
    assert found["a.png"].weight == 10000.0  # default weight without a sidecar
    # Sizes are cached for the next startup
    assert media_cache.get_dimensions(found["b.JPG"].resource_filename) == (64, 48)


def test_sidecar_weight_and_dimensions(tmp_path, media_cache):
    make_image(tmp_path, "a.png", (300, 200), sidecar={"weight": 5, "width": 1920, "height": 1080})
    a = scan_images(tmp_path, media_cache)["a.png"]
    assert a.weight == 5
    assert (a.width, a.height) == (1920, 1080)  # the sidecar wins over the file


@pytest.mark.parametrize("sidecar", [{"weight": 5}, {"weight": 5, "width": "x", "height": 0}])
def test_sidecar_without_usable_dimensions_falls_back_to_the_file(tmp_path, media_cache, sidecar):
    make_image(tmp_path, "a.png", (300, 200), sidecar=sidecar)
    a = scan_images(tmp_path, media_cache)["a.png"]
    assert a.weight == 5
    assert (a.width, a.height) == (300, 200)


def test_bad_sidecar_json_defaults_weight_to_1(tmp_path, media_cache):
    make_image(tmp_path, "a.png", (300, 200), sidecar="{broken")
    a = scan_images(tmp_path, media_cache)["a.png"]
    assert a.weight == 1
    assert (a.width, a.height) == (300, 200)


def test_unreadable_image_is_skipped(tmp_path, media_cache):
    (tmp_path / "broken.png").write_bytes(b"not a png")
    make_image(tmp_path, "ok.png")
    assert list(scan_images(tmp_path, media_cache)) == ["ok.png"]


@pytest.mark.parametrize("scanner", [TileImageScanner, TileVideoScanner])
def test_missing_folder_returns_empty_list(tmp_path, media_cache, scanner):
    assert scanner().scan(media_cache, posix(tmp_path / "missing")) == []


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------
def test_registry_entries_are_consistent():
    assert set(TILE_TYPES) == {"image", "video", "maze", "3d pipes"}
    for name, cls in TILE_TYPES.items():
        assert cls.TYPE == name
        assert cls.SCANNER is not None and issubclass(cls.SCANNER, AssetScanner)


def test_create_tile_uses_the_registry(tile_type):
    Fake = tile_type("fake")
    tile = create_tile(meta("m"), 5.0, 50, TileContext())
    assert isinstance(tile, Fake)
    assert (tile.x, tile.height, tile.width) == (5.0, 50, 50)
    assert create_tile(meta("m", type="unknown"), 0, 50, TileContext()) is None
