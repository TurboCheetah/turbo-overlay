import json
import runpy
from pathlib import Path

import pytest

from overlay_tools.cli import runtime

ROOT = Path(__file__).resolve().parents[4]
runner = runpy.run_path(str(ROOT / ".agents/skills/overlay-tools/docker/runtime.py"))


def test_every_package_has_a_recipe():
    recipes = runner["recipes"](ROOT / "metadata/runtime.json")
    assert set(recipes) == {str(p.parent.relative_to(ROOT)) for p in ROOT.glob("*/*/*.ebuild")}


@pytest.mark.parametrize(
    "recipe",
    [
        {"exempt": " "},
        {"install_only": "service", "command": ["ignore"]},
        {"command": "sh -c bad", "timeout": 1, "env": {}, "output": "pass"},
        {"command": ["app", "--no-sandbox"], "timeout": 2, "env": {}, "survive": 1},
        {"command": ["app"], "timeout": True, "env": {}, "output": "ok"},
        {"command": ["app"], "timeout": 1, "env": {}, "output": "ok", "window": "app"},
    ],
)
def test_invalid_recipe(tmp_path, recipe):
    registry = tmp_path / "runtime.json"
    registry.write_text(json.dumps({"version": 1, "packages": {"cat/pkg": recipe}}))
    with pytest.raises(ValueError):
        runner["recipes"](registry)


def test_runtime_selection(tmp_path, monkeypatch):
    package = tmp_path / "cat/pkg"
    package.mkdir(parents=True)
    for version in ("1", "2", "3", "9999"):
        (package / f"pkg-{version}.ebuild").touch()
    monkeypatch.setattr(runtime, "select_changed", lambda *_: ["cat/pkg"])
    monkeypatch.setattr(
        runtime, "git_output", lambda *_: b"cat/pkg/pkg-1.ebuild\0cat/pkg/pkg-2.ebuild\0"
    )
    assert runtime.targets(tmp_path, "base") == [
        Path("cat/pkg/pkg-1.ebuild"),
        Path("cat/pkg/pkg-2.ebuild"),
    ]
    monkeypatch.setattr(runtime, "git_output", lambda *_: b"cat/pkg/files/fix-\xff\0")
    assert runtime.targets(tmp_path, "base") == [Path("cat/pkg/pkg-3.ebuild")]


def test_adjacent_dlopen_strings(tmp_path):
    binary = tmp_path / "hex"
    binary.write_bytes(b"libEGL.so.1libEGL.so\0libwayland-egl.so.1libwayland-egl.so")
    assert runner["candidates"]([binary]) == {
        "libEGL.so.1",
        "libEGL.so",
        "libwayland-egl.so.1",
        "libwayland-egl.so",
    }
