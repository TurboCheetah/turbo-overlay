"""Generated checkout context tested only through overlay-info's public CLI."""

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest


def make_overlay(root: Path, *, name: str = "fixture-overlay") -> Path:
    (root / "profiles").mkdir(parents=True)
    (root / "profiles/repo_name").write_text(name + "\n")
    (root / "metadata").mkdir()
    (root / "metadata/layout.conf").write_text("masters = gentoo\n")
    for atom, versions in {"dev-util/editor": ["1", "2"], "net-im/chat": ["3"]}.items():
        package = root / atom
        package.mkdir(parents=True)
        for version in versions:
            (package / f"{package.name}-{version}.ebuild").write_text("EAPI=8\n")
    return root


def invoke(root: Path, capsys, *flags: str):
    from overlay_tools.cli.overlay_info import main

    code = main(["--overlay-path", str(root), *flags])
    return code, capsys.readouterr()


def test_json_reports_actual_inventory_and_configuration(tmp_path, capsys):
    root = make_overlay(tmp_path)

    code, output = invoke(root, capsys, "--json")

    assert code == 0
    assert output.err == ""
    data = json.loads(output.out)
    assert data["schema_version"] == 1
    assert data["mode"] == "summary"
    assert data["checkout"]["root"] == str(root.resolve())
    assert data["checkout"]["name"] == "fixture-overlay"
    assert data["inventory"]["category_count"] == 2
    assert data["inventory"]["package_count"] == 2
    assert data["inventory"]["ebuild_count"] == 3
    assert data["inventory"]["packages"] == {
        "total": 2,
        "truncated": 0,
        "items": [
            {"atom": "dev-util/editor", "ebuild_count": 2},
            {"atom": "net-im/chat", "ebuild_count": 1},
        ],
    }
    assert data["configuration"]["masters"]["items"] == ["gentoo"]
    assert data["configuration"]["eapi"]["ebuilds"]["items"] == [{"value": "8", "count": 3}]
    assert data["configuration"]["eapi"]["profile"] is None
    assert data["configuration"]["manifest"]["thin_manifests"] is None
    assert "full_configuration" not in data
    assert "pkgcheck scan ." in [item["command"] for item in data["verification"]]
    assert data["verification"] == [
        {"cwd": str(root), "command": "pkgcheck scan ."},
        {"cwd": str(root), "command": "pkgcheck scan -f latest category/package"},
    ]


def copy_tools_project(tools: Path, destination: Path) -> Path:
    shutil.copytree(
        tools / "src", destination / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    shutil.copytree(tools / "bin", destination / "bin")
    shutil.copytree(
        tools / "autopilot",
        destination / "autopilot",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copy2(tools / "pyproject.toml", destination / "pyproject.toml")
    return destination


@pytest.fixture(params=["source", "copied"])
def public_wrapper(request, tmp_path):
    tools = Path(__file__).resolve().parents[1]
    if request.param == "copied":
        tools = copy_tools_project(tools, tmp_path / "external-tools")
    return tools / "bin/overlay-info"


def run_public_wrapper(wrapper: Path, root: Path, flags: list[str]):
    return subprocess.run(
        [str(wrapper), "--overlay-path", str(root), *flags],
        cwd=root / "net-im/chat",
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_OFFLINE": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


@pytest.mark.parametrize(
    "flags",
    [[], ["--json"], ["--full"], ["--json", "--full"]],
    ids=["text", "json", "full-text", "full-json"],
)
@pytest.mark.parametrize("target_tools", ["standalone", "copied-project", "linked-project"])
def test_wrapper_verification_suggestions_use_only_available_target_tools(
    tmp_path, public_wrapper, flags, target_tools
):
    root = make_overlay(tmp_path / "overlay")
    tools_path = root / ".agents/skills/overlay-tools"
    marker = root / "verification-executed"
    if target_tools != "standalone":
        tools = Path(__file__).resolve().parents[1]
        if target_tools == "linked-project":
            outside_tools = copy_tools_project(tools, tmp_path / "other-checkout-tools")
            tools_path.parent.mkdir(parents=True)
            tools_path.symlink_to(outside_tools)
        else:
            copy_tools_project(tools, tools_path)
        (tools_path / "bin/test-ebuild").write_text(
            f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 99\n"
        )
        (tools_path / "tests").mkdir()
        (tools_path / "tests/conftest.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
            "raise RuntimeError('QA ran')\n"
        )
    before = {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }

    result = run_public_wrapper(public_wrapper, root, flags)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if "--json" in flags:
        data = json.loads(result.stdout)
        assert data["checkout"]["root"] == str(root)
        verification = data["verification"]
    else:
        assert f'root: "{root}"' in result.stdout
        verification = [
            json.loads(line.strip())
            for line in result.stdout.split("\nverification:\n", 1)[1].splitlines()
            if line.lstrip().startswith("{")
        ]
    expected: list[dict[str, str | bool]] = [
        {"cwd": str(root), "command": "pkgcheck scan ."},
        {"cwd": str(root), "command": "pkgcheck scan -f latest category/package"},
    ]
    if target_tools == "copied-project":
        expected.extend(
            [
                {
                    "cwd": str(root),
                    "command": (
                        ".agents/skills/overlay-tools/bin/test-ebuild --overlay-path "
                        f"{shlex.quote(str(root))} category/package/package-version.ebuild"
                    ),
                    "requires_trusted_ebuild": True,
                },
                {"cwd": str(tools_path), "command": "uv run ruff check ."},
                {"cwd": str(tools_path), "command": "uv run ruff format --check ."},
                {"cwd": str(tools_path), "command": "uv run ty check src autopilot"},
                {"cwd": str(tools_path), "command": "uv run pytest -q"},
            ]
        )
    assert verification == expected
    assert all(Path(item["cwd"]).is_dir() for item in verification)
    assert not marker.exists()
    assert before == {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize(
    "flags",
    [[], ["--json"], ["--full"], ["--json", "--full"]],
    ids=["text", "json", "full-text", "full-json"],
)
@pytest.mark.parametrize("content", [b"EAPI=7\n", b"\xff"], ids=["literal", "no-content-read"])
def test_wrapper_reserved_trees_never_contribute_packages_or_eapi(
    tmp_path, public_wrapper, flags, content
):
    parent = make_overlay(tmp_path / "parent", name="parent-overlay")
    root = make_overlay(parent / "nested", name="nested-overlay")
    for reserved in ["eclass", "profiles", "metadata"]:
        package = root / reserved / "pkg"
        package.mkdir(parents=True)
        (package / "foo-1.ebuild").write_bytes(content)
    (root / "eclass/foo.eclass").write_bytes(b"\xff")

    result = run_public_wrapper(public_wrapper, root, flags)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if "--json" in flags:
        data = json.loads(result.stdout)
        assert data["checkout"]["root"] == str(root)
        assert data["checkout"]["name"] == "nested-overlay"
        inventory = data["inventory"]
        assert inventory["category_count"] == 2
        assert inventory["package_count"] == 2
        assert inventory["ebuild_count"] == 3
        assert inventory["packages"]["items"] == [
            {"atom": "dev-util/editor", "ebuild_count": 2},
            {"atom": "net-im/chat", "ebuild_count": 1},
        ]
        assert data["configuration"]["eapi"]["ebuilds"]["items"] == [{"value": "8", "count": 3}]
        assert data["configuration"]["eapi"]["unresolved_count"] == 0
        assert data["local_eclasses"] == {"total": 1, "truncated": 0, "items": ["foo.eclass"]}
        if "--full" in flags:
            assert inventory["ebuilds"] == {
                "total": 3,
                "truncated": 0,
                "items": [
                    "dev-util/editor/editor-1.ebuild",
                    "dev-util/editor/editor-2.ebuild",
                    "net-im/chat/chat-3.ebuild",
                ],
            }
    else:
        assert f'root: "{root}"' in result.stdout
        assert 'name: "nested-overlay"' in result.stdout
        assert "category count: 2" in result.stdout
        assert "package count: 2" in result.stdout
        assert "ebuild count: 3" in result.stdout
        assert '{"value": "8", "count": 3}' in result.stdout
        assert "unresolved count: 0" in result.stdout
        assert '"foo.eclass"' in result.stdout
    for reserved in ["eclass", "profiles", "metadata"]:
        assert f"{reserved}/pkg" not in result.stdout


@pytest.mark.parametrize(
    "flags",
    [[], ["--json"], ["--full"], ["--json", "--full"]],
    ids=["text", "json", "full-text", "full-json"],
)
@pytest.mark.parametrize("kind", ["directory-link", "broken-link", "loop-link", "nested-directory"])
def test_wrapper_ignores_non_eclass_entries_without_traversal(
    tmp_path, public_wrapper, flags, kind
):
    root = make_overlay(tmp_path / "overlay")
    eclass = root / "eclass"
    eclass.mkdir()
    (eclass / "foo.eclass").write_bytes(b"\xff")
    ignored = eclass / "ignored"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.eclass").write_bytes(b"\xff")
    (outside / "foo-1.ebuild").write_bytes(b"\xff")
    if kind == "directory-link":
        ignored.symlink_to(outside)
    elif kind == "broken-link":
        ignored.symlink_to(tmp_path / "absent")
    elif kind == "loop-link":
        ignored.symlink_to(ignored)
    else:
        ignored.mkdir()
        (ignored / "foo-1.ebuild").write_bytes(b"\xff")
        (ignored / "nested-link").symlink_to(outside)

    result = run_public_wrapper(public_wrapper, root, flags)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if "--json" in flags:
        data = json.loads(result.stdout)
        assert data["inventory"]["category_count"] == 2
        assert data["inventory"]["package_count"] == 2
        assert data["inventory"]["ebuild_count"] == 3
        assert data["local_eclasses"] == {"total": 1, "truncated": 0, "items": ["foo.eclass"]}
    else:
        assert "category count: 2" in result.stdout
        assert "package count: 2" in result.stdout
        assert "ebuild count: 3" in result.stdout
        assert '"foo.eclass"' in result.stdout
    assert "outside.eclass" not in result.stdout
    assert "ignored" not in result.stdout


def test_guide_states_the_public_eclass_scan_boundary():
    guide = (Path(__file__).resolve().parents[1] / "docs/overlay-info.md").read_text()
    paragraph = guide.split("Local eclass scanning", 1)[1].split("Unreadable inventory", 1)[0]
    assert "also rejects directory and" not in paragraph
    assert "requires a real, non-link `eclass` root" in paragraph
    assert "rejects nonregular or linked `.eclass` entries" in paragraph
    assert "ignores other entries without traversing them" in paragraph


@pytest.mark.parametrize(
    ("relative_path", "content"),
    [
        ("profiles/repo_name", ""),
        ("profiles/repo_name", "two names\n"),
        ("profiles/repo_name", "bad/name\n"),
        ("profiles/eapi", "not-an-eapi\n"),
        ("metadata/layout.conf", "masters gentoo\n"),
        ("metadata/layout.conf", "masters = gentoo\nmasters = other\n"),
        ("metadata/layout.conf", "thin-manifests = perhaps\n"),
        ("metadata/layout.conf", "use-manifests = perhaps\n"),
        ("metadata/layout.conf", " = gentoo\n"),
        ("metadata/layout.conf", "masters = ../bad\n"),
    ],
)
def test_invalid_configuration_fails_without_partial_json(tmp_path, capsys, relative_path, content):
    root = make_overlay(tmp_path)
    (root / relative_path).write_text(content)

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert relative_path in output.err


@pytest.mark.parametrize(
    "relative", ["", "absent", "profiles/repo_name", "absent/..", "profiles/repo_name/.."]
)
def test_invalid_explicit_start_is_not_rescued_by_parent_overlay(
    tmp_path, capsys, relative, monkeypatch
):
    from overlay_tools.cli.overlay_info import main

    monkeypatch.chdir(make_overlay(tmp_path))
    code = main(["--overlay-path", relative, "--json"])
    output = capsys.readouterr()

    assert code == 2
    assert output.out == ""
    assert "valid Gentoo overlay" in output.err


@pytest.mark.parametrize("selection", ["explicit", "cwd"])
@pytest.mark.parametrize(
    "kind", ["broken-symlink", "directory", "invalid-utf8", "unreadable", "symlink-loop"]
)
def test_nearest_invalid_marker_is_not_rescued_by_ancestor(
    tmp_path, monkeypatch, capsys, selection, kind
):
    parent = make_overlay(tmp_path / "parent", name="parent-overlay")
    nested = parent / "nested"
    (nested / "profiles").mkdir(parents=True)
    marker = nested / "profiles/repo_name"
    if kind == "broken-symlink":
        marker.symlink_to(nested / "missing")
    elif kind == "directory":
        marker.mkdir()
    elif kind == "invalid-utf8":
        marker.write_bytes(b"\xff")
    elif kind == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("Root bypasses read permissions")
        marker.write_text("nested-overlay\n")
        marker.chmod(0)
    else:
        marker.symlink_to(marker)
    start = nested / "deep/inside"
    start.mkdir(parents=True)

    if selection == "explicit":
        code, output = invoke(start, capsys, "--json")
    else:
        from overlay_tools.cli.overlay_info import main

        monkeypatch.chdir(start)
        code = main(["--json"])
        output = capsys.readouterr()

    assert code == 2
    assert output.out == ""
    assert str(marker) in output.err


@pytest.mark.parametrize(
    "flags",
    [[], ["--json"], ["--full"], ["--json", "--full"]],
    ids=["text", "json", "full-text", "full-json"],
)
@pytest.mark.parametrize("kind", ["valid", "invalid-utf8", "broken", "loop"])
def test_nearest_profiles_directory_link_fails_before_reading_or_ancestor_fallback(
    tmp_path, capsys, flags, kind
):
    parent = make_overlay(tmp_path / "parent", name="parent-overlay")
    root = parent / "nested"
    (root / "deep/inside").mkdir(parents=True)
    linked = root / "profiles"
    target = tmp_path / "outside"
    if kind in {"valid", "invalid-utf8"}:
        target.mkdir()
        (target / "repo_name").write_text("external-overlay\n")
        (target / "package.mask").write_text("# Outside secret\ndev-util/editor\n")
        if kind == "invalid-utf8":
            (target / "repo_name").write_bytes(b"\xff")
    elif kind == "loop":
        target = linked
    linked.symlink_to(target)

    code, output = invoke(root / "deep/inside", capsys, *flags)

    assert code == 2
    assert output.out == ""
    assert str(linked) in output.err
    assert "symlink" in output.err
    assert "utf-8" not in output.err
    assert "Outside secret" not in output.err


@pytest.mark.parametrize(
    "flags",
    [[], ["--json"], ["--full"], ["--json", "--full"]],
    ids=["text", "json", "full-text", "full-json"],
)
@pytest.mark.parametrize("content", ["valid", "invalid-utf8", "invalid-policy"])
def test_metadata_parent_link_fails_before_layout_or_policy_reads(tmp_path, capsys, flags, content):
    root = make_overlay(tmp_path / "overlay")
    target = tmp_path / "outside"
    (root / "metadata").rename(target)
    (target / "update-exclusions.json").write_text('{"dev-util/editor": "Outside secret"}')
    if content == "invalid-utf8":
        (target / "layout.conf").write_bytes(b"\xff")
    elif content == "invalid-policy":
        (target / "update-exclusions.json").write_text("{broken")
    linked = root / "metadata"
    linked.symlink_to(target)

    code, output = invoke(root, capsys, *flags)

    assert code == 2
    assert output.out == ""
    assert str(linked) in output.err
    assert "symlink" in output.err
    assert "utf-8" not in output.err
    assert "Invalid update policy" not in output.err
    assert "Outside secret" not in output.err


def test_symlink_loop_root_is_an_exit_two_error(tmp_path, capsys):
    root = tmp_path / "loop"
    root.symlink_to(root)

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert "loop" in output.err


def test_explicit_root_overrides_cwd_and_same_name_checkouts(tmp_path, monkeypatch, capsys):
    first = make_overlay(tmp_path / "first")
    second = make_overlay(tmp_path / "second")
    monkeypatch.chdir(first / "dev-util/editor")

    code, output = invoke(second / "net-im", capsys, "--json")

    assert code == 0
    assert json.loads(output.out)["checkout"]["root"] == str(second.resolve())
    from overlay_tools.cli.overlay_info import main

    assert main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["checkout"]["root"] == str(first.resolve())
    assert data["checkout"]["name"] == "fixture-overlay"


def test_summary_bounds_every_growing_list_and_full_restores_data(tmp_path, capsys):
    root = make_overlay(tmp_path)
    exclusions = {}
    (root / "eclass").mkdir()
    for index in range(35):
        atom = f"cat-{index:02}/tool"
        package = root / atom
        package.mkdir(parents=True)
        (package / "tool-1.ebuild").write_text("EAPI=8\n")
        (root / f"eclass/local-{index:02}.eclass").write_text("# local\n")
        exclusions[atom] = f"Paused {index}: " + "x" * 500
    exclusions["gone/old"] = "Retired, no longer present."
    (root / "metadata/update-exclusions.json").write_text(json.dumps(exclusions))
    layout = "masters = " + " ".join(f"master-{index}" for index in range(35)) + "\n"
    layout += "thin-manifests = true\nuse-manifests = strict\n"
    layout += "manifest-hashes = BLAKE2B SHA512\nmanifest-required-hashes = SHA512\n"
    layout += "cache-formats = md5-dict\n"
    (root / "metadata/layout.conf").write_text(layout)
    (root / "profiles/eapi").write_text("8\n")
    (root / "profiles/package.mask").write_text("# Only shown with --full\ncat-34/tool\n")

    code, output = invoke(root, capsys, "--json")
    data = json.loads(output.out)
    assert code == 0
    assert data["limits"] == {
        "items": 10,
        "reason_characters": 240,
        "string_characters": 240,
        "output_bytes": 131_072,
    }
    assert data["inventory"]["category_count"] == 37
    assert data["inventory"]["package_count"] == 37
    assert data["inventory"]["ebuild_count"] == 38
    for group, total in [
        (data["inventory"]["categories"], 37),
        (data["inventory"]["packages"], 37),
        (data["configuration"]["masters"], 35),
        (data["local_eclasses"], 35),
        (data["update_policy"]["exclusions"], 36),
        (data["update_policy"]["active_exclusions"], 35),
    ]:
        assert group["total"] == total
        assert len(group["items"]) == 10
        assert group["truncated"] == total - 10
    assert data["update_policy"]["path"] == str(root / "metadata/update-exclusions.json")
    assert data["update_policy"]["active_count"] == 35
    reason = data["update_policy"]["exclusions"]["items"][0]
    assert len(reason["reason"]) == 240
    assert reason["reason_characters"] == 510
    assert reason["reason_truncated"] == 270
    assert "Only shown" not in output.out
    assert "cache-formats" not in output.out
    assert "full_configuration" not in data
    assert "ebuilds" not in data["inventory"]
    assert data["configuration"]["manifest"]["hashes"]["items"] == ["BLAKE2B", "SHA512"]
    assert data["configuration"]["manifest"]["use_manifests"] == "strict"

    code, output = invoke(root, capsys)
    assert code == 0
    assert "Overlay context" in output.out
    assert "37 total, 27 truncated" in output.out
    assert "local-34" not in output.out
    assert "cat-34/tool" not in output.out

    code, output = invoke(root, capsys, "--json", "--full")
    full = json.loads(output.out)
    assert code == 0
    assert full["mode"] == "full"
    assert full["inventory"]["packages"]["total"] == 37
    assert len(full["inventory"]["packages"]["items"]) == 37
    assert full["inventory"]["packages"]["truncated"] == 0
    assert full["inventory"]["ebuilds"]["total"] == 38
    assert len(full["local_eclasses"]["items"]) == 35
    assert full["update_policy"]["exclusions"]["items"][-1]["active"] is False
    assert full["update_policy"]["exclusions"]["items"][0]["reason"] == exclusions["cat-00/tool"]
    assert full["full_configuration"]["metadata/layout.conf"] == layout
    assert "Only shown" in full["full_configuration"]["profiles/package.mask"]
    assert full["configuration"]["eapi"]["profile"] == "8"


@pytest.mark.parametrize("hash_token", ["X" * 1_001, "😀" * 1_000], ids=["ascii", "unicode"])
def test_summary_bounds_massive_identifiers_and_counts_omitted_codepoints(
    tmp_path, capsys, hash_token
):
    root = make_overlay(tmp_path)
    atom = "cat/" + "a" * 1_001
    reason = "😀" * 1_001
    (root / "metadata/update-exclusions.json").write_text(json.dumps({atom: reason}))
    (root / "metadata/layout.conf").write_text(
        "manifest-hashes = " + " ".join([hash_token] * 35) + "\n"
        "manifest-required-hashes = " + hash_token + "\n"
    )

    code, output = invoke(root, capsys, "--json")
    assert code == 0
    assert len(output.out.encode("utf-8")) <= 131_072
    data = json.loads(output.out)
    assert data["limits"]["string_characters"] == 240
    assert data["limits"]["output_bytes"] == 131_072
    item = data["update_policy"]["exclusions"]["items"][0]
    assert item["atom"] == atom[:240]
    assert item["reason"] == "😀" * 240
    assert item["reason_characters"] == 1_001
    assert item["reason_truncated"] == 761
    truncated = {entry["path"]: entry for entry in data["string_truncations"]}
    assert truncated["/update_policy/exclusions/items/0/atom"] == {
        "path": "/update_policy/exclusions/items/0/atom",
        "characters": 1_005,
        "truncated": 765,
    }
    assert truncated["/update_policy/exclusions/items/0/reason"]["truncated"] == 761
    assert truncated["/configuration/manifest/hashes/items/0"]["truncated"] == (
        761 if hash_token.startswith("X") else 760
    )
    hashes = data["configuration"]["manifest"]["hashes"]
    assert hashes["total"] == 35
    assert hashes["truncated"] == 25
    assert hashes["items"] == [hash_token[:240]] * 10

    code, output = invoke(root, capsys)
    assert code == 0
    assert len(output.out.encode("utf-8")) <= 131_072
    assert "string truncations" in output.out

    code, output = invoke(root, capsys, "--json", "--full")
    assert code == 0
    data = json.loads(output.out)
    assert data["string_truncations"] == []
    assert data["limits"]["output_bytes"] is None
    assert data["update_policy"]["exclusions"]["items"][0]["atom"] == atom
    assert data["update_policy"]["exclusions"]["items"][0]["reason"] == reason
    assert data["configuration"]["manifest"]["hashes"]["items"] == [hash_token] * 35


def test_million_character_input_has_bounded_summary_and_exact_full_output(tmp_path, capsys):
    root = make_overlay(tmp_path)
    token = "X" * 1_000_000
    (root / "metadata/layout.conf").write_text(f"manifest-hashes = {token}\n")

    code, output = invoke(root, capsys, "--json")
    assert code == 0
    assert len(output.out.encode("utf-8")) <= 131_072
    data = json.loads(output.out)
    assert data["configuration"]["manifest"]["hashes"]["items"] == ["X" * 240]
    assert {
        "path": "/configuration/manifest/hashes/items/0",
        "characters": 1_000_000,
        "truncated": 999_760,
    } in data["string_truncations"]

    code, output = invoke(root, capsys)
    assert code == 0
    assert len(output.out.encode("utf-8")) <= 131_072
    assert "X" * 241 not in output.out

    code, output = invoke(root, capsys, "--json", "--full")
    assert code == 0
    assert len(output.out.encode("utf-8")) > 131_072
    data = json.loads(output.out)
    assert data["string_truncations"] == []
    assert data["configuration"]["manifest"]["hashes"]["items"] == [token]
    assert data["full_configuration"]["metadata/layout.conf"] == f"manifest-hashes = {token}\n"


def test_summary_bounds_paths_and_names_without_claiming_complete_identifiers(tmp_path, capsys):
    root = make_overlay(tmp_path / ("r" * 120) / ("s" * 120))
    copy_tools_project(Path(__file__).resolve().parents[1], root / ".agents/skills/overlay-tools")
    category = "c" * 245
    package_name = "p" * 245
    package = root / category / package_name
    package.mkdir(parents=True)
    (package / "tool-1.ebuild").write_text("EAPI=8\n")
    (root / "eclass").mkdir()
    (root / "eclass" / ("e" * 240 + ".eclass")).write_text("# local\n")

    code, output = invoke(root, capsys, "--json")
    assert code == 0
    summary = json.loads(output.out)
    assert summary["checkout"]["root"] == str(root.resolve())[:240]
    assert summary["checkout"]["root"] != str(root.resolve())
    assert len(output.out.encode("utf-8")) <= 131_072
    code, output = invoke(root, capsys, "--json", "--full")
    assert code == 0
    full = json.loads(output.out)
    assert full["checkout"]["root"] == str(root.resolve())

    def strings(value, pointer=""):
        if isinstance(value, dict):
            for key, child in value.items():
                yield from strings(child, f"{pointer}/{key.replace('~', '~0').replace('/', '~1')}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                yield from strings(child, f"{pointer}/{index}")
        elif isinstance(value, str):
            yield pointer, value

    complete_strings = dict(strings(full))
    truncations = {entry["path"]: entry for entry in summary["string_truncations"]}
    assert "/checkout/root" in truncations
    assert "/inventory/categories/items/0/name" in truncations
    assert "/inventory/packages/items/0/atom" in truncations
    assert "/local_eclasses/items/0" in truncations
    assert "/verification/2/command" in truncations
    for pointer, value in strings(summary):
        if pointer.startswith("/string_truncations/"):
            continue
        assert len(value) <= 240
        original = complete_strings[pointer]
        if len(original) > 240:
            assert value == original[:240]
            assert truncations[pointer]["characters"] == len(original)
            assert truncations[pointer]["truncated"] == len(original) - 240


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
def test_summary_budget_overflow_fails_without_partial_output(tmp_path, capsys, flags):
    root = make_overlay(tmp_path.joinpath(*["😀" * 50] * 6))
    for index in range(10):
        package = root / f"cat/tool-p{index:02}"
        package.mkdir(parents=True)
        (package / f"{package.name}-1.ebuild").write_text("EAPI=8\n")
    reason = "😀" * 1_000
    (root / "metadata/update-exclusions.json").write_text(
        json.dumps({f"cat/tool-p{index:02}": reason for index in range(10)})
    )
    token = "😀" * 1_000
    hashes = " ".join([token] * 10)
    (root / "metadata/layout.conf").write_text(
        f"manifest-hashes = {hashes}\nmanifest-required-hashes = {hashes}\n"
    )
    code, output = invoke(root, capsys, *flags)
    assert code == 2
    assert output.out == ""
    assert "131072-byte output budget" in output.err
    code, output = invoke(root, capsys, *flags, "--full")
    assert code == 0
    assert len(output.out.encode("utf-8")) > 131_072


@pytest.mark.parametrize("relative", ["profiles/repo_name", "metadata/layout.conf"])
def test_non_regular_configuration_files_fail_without_blocking(tmp_path, relative):
    root = make_overlay(tmp_path)
    (root / relative).unlink()
    os.mkfifo(root / relative)
    tools = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            (
                "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "from overlay_tools.cli.overlay_info import main; "
                "sys.exit(main(['--json', '--overlay-path', sys.argv[1]]))"
            ),
            str(tools / "src"),
            str(root),
        ],
        cwd=tools,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert relative in result.stderr
    assert "regular file" in result.stderr


@pytest.mark.parametrize("flags", [[], ["--full"]], ids=["summary", "full"])
def test_mask_fifo_fails_in_full_mode_and_stays_ignored_in_summary(tmp_path, flags):
    root = make_overlay(tmp_path)
    os.mkfifo(root / "profiles/package.mask")
    tools = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            (
                "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "from overlay_tools.cli.overlay_info import main; "
                "sys.exit(main(['--overlay-path', sys.argv[1], *sys.argv[2:]]))"
            ),
            str(tools / "src"),
            str(root),
            *flags,
        ],
        cwd=tools,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if flags:
        assert result.returncode == 2
        assert result.stdout == ""
        assert "regular file" in result.stderr
    else:
        assert result.returncode == 0
        assert result.stderr == ""


@pytest.mark.parametrize(
    "flags",
    [[], ["--json"], ["--full"], ["--json", "--full"]],
    ids=["text", "json", "full-text", "full-json"],
)
@pytest.mark.parametrize("relative", ["README-link", "dev-util/README-link"])
@pytest.mark.parametrize("kind", ["invalid-utf8", "unreadable", "fifo"])
def test_inventory_ignores_confirmed_non_directory_links_without_reading_targets(
    tmp_path, flags, relative, kind
):
    root = make_overlay(tmp_path / "overlay")
    target = tmp_path / "outside-file"
    if kind == "fifo":
        os.mkfifo(target)
    else:
        target.write_bytes(b"\xff")
        if kind == "unreadable":
            target.chmod(0)
    (root / relative).symlink_to(target)
    tools = Path(__file__).resolve().parents[1]
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                (
                    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                    "from overlay_tools.cli.overlay_info import main; sys.exit(main())"
                ),
                str(tools / "src"),
                "--overlay-path",
                str(root),
                *flags,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )

        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        if "--json" in flags:
            inventory = json.loads(result.stdout)["inventory"]
            assert inventory["category_count"] == 2
            assert inventory["package_count"] == 2
            assert inventory["ebuild_count"] == 3
            assert inventory["packages"]["items"] == [
                {"atom": "dev-util/editor", "ebuild_count": 2},
                {"atom": "net-im/chat", "ebuild_count": 1},
            ]
        else:
            assert "category count: 2" in result.stdout
            assert "package count: 2" in result.stdout
            assert "ebuild count: 3" in result.stdout
        assert "README-link" not in result.stdout
    finally:
        if kind == "unreadable":
            target.chmod(0o600)


@pytest.mark.parametrize("relative", ["broken-link", "dev-util/broken-link"])
@pytest.mark.parametrize("kind", ["broken", "loop"])
def test_inventory_unclassifiable_links_fail_instead_of_guessing_file_targets(
    tmp_path, capsys, relative, kind
):
    root = make_overlay(tmp_path / "overlay")
    path = root / relative
    path.symlink_to(path if kind == "loop" else tmp_path / "absent")

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert str(path) in output.err


def test_inventory_rejects_package_links_escaping_the_checkout(tmp_path, capsys):
    root = make_overlay(tmp_path / "overlay")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "tool-1.ebuild").write_text("EAPI=8\n")
    (root / "dev-util/escaped").symlink_to(outside, target_is_directory=True)

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert "dev-util/escaped" in output.err
    assert "symlink" in output.err


def test_inventory_rejects_category_links_escaping_the_checkout(tmp_path, capsys):
    root = make_overlay(tmp_path / "overlay")
    outside = tmp_path / "outside"
    (outside / "tool").mkdir(parents=True)
    (outside / "tool/tool-1.ebuild").write_text("EAPI=8\n")
    (root / "extra-cat").symlink_to(outside, target_is_directory=True)

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert "extra-cat" in output.err
    assert "symlink" in output.err


@pytest.mark.parametrize("kind", ["category", "package", "ebuild"])
def test_inventory_rejects_links_resolving_inside_the_checkout(tmp_path, capsys, kind):
    root = make_overlay(tmp_path / "overlay")
    (root / "dev-util/editor/editor-3.ebuild").write_text("EAPI=8\n")
    if kind == "category":
        linked, target = root / "alias-cat", root / "dev-util"
    elif kind == "package":
        linked, target = root / "dev-util/alias-editor", root / "dev-util/editor"
    else:
        linked = root / "dev-util/editor/editor-4.ebuild"
        target = root / "dev-util/editor/editor-3.ebuild"
    linked.symlink_to(target)

    code, output = invoke(root, capsys, "--json")

    # Inventory rejects links before traversing them, even for checkout-local targets.
    assert code == 2
    assert output.out == ""
    assert str(linked) in output.err
    assert "symlink" in output.err


def test_text_full_keeps_underscore_path_keys_raw(tmp_path, capsys):
    root = make_overlay(tmp_path)
    mask = root / "profiles/package.mask"
    mask.mkdir()
    (mask / "foo_bar").write_text("# mask\ndev-util/editor\n")

    code, output = invoke(root, capsys, "--full")

    assert code == 0
    assert "full configuration" in output.out
    assert "profiles/package.mask/foo_bar" in output.out
    assert "profiles/package.mask/foo bar" not in output.out


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def initialize_git(root: Path) -> str:
    git(root, "init", "--quiet")
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "-m",
        "fixture",
    )
    return git(root, "rev-parse", "HEAD")


def test_git_revision_and_dirty_state_refresh_without_writes(tmp_path, capsys):
    root = make_overlay(tmp_path)
    revision = initialize_git(root)
    index_before = (root / ".git/index").read_bytes()

    code, output = invoke(root, capsys, "--json")
    checkout = json.loads(output.out)["checkout"]
    assert code == 0
    assert checkout["git"] == {
        "status": "checked",
        "revision": revision,
        "dirty": False,
        "reason": None,
    }
    assert (root / ".git/index").read_bytes() == index_before
    (root / "net-im/chat/chat-3.ebuild").write_text("EAPI=7\n")
    (root / "untracked").write_text("new\n")

    code, output = invoke(root, capsys, "--json")
    data = json.loads(output.out)
    assert code == 0
    assert data["checkout"]["git"]["revision"] == revision
    assert data["checkout"]["git"]["dirty"] is True
    assert data["configuration"]["eapi"]["ebuilds"]["items"] == [
        {"value": "7", "count": 1},
        {"value": "8", "count": 2},
    ]
    assert (root / ".git/index").read_bytes() == index_before
    assert not (root / ".cache").exists()


def test_dirty_state_includes_submodule_worktree_changes_without_fetching(tmp_path, capsys):
    root = make_overlay(tmp_path)
    child = make_overlay(root / ".vendor")
    initialize_git(child)
    (root / ".gitmodules").write_text(
        '[submodule "vendor"]\n\tpath = .vendor\n\turl = ../unused-local-path\n'
    )
    initialize_git(root)
    code, output = invoke(root, capsys, "--json")
    assert code == 0
    assert json.loads(output.out)["checkout"]["git"]["dirty"] is False
    (child / "net-im/chat/chat-3.ebuild").write_text("EAPI=7\n")

    code, output = invoke(root, capsys, "--json")

    assert code == 0
    assert json.loads(output.out)["checkout"]["git"]["dirty"] is True


@pytest.mark.parametrize("state", ["not-a-checkout", "git-missing", "unborn", "nested"])
def test_git_unchecked_never_fabricates_revision_or_clean_state(
    tmp_path, monkeypatch, capsys, state
):
    root = make_overlay(tmp_path / "overlay")
    if state == "git-missing":
        monkeypatch.setenv("PATH", "")
    elif state == "unborn":
        git(root, "init", "--quiet")
    elif state == "nested":
        initialize_git(tmp_path)

    code, output = invoke(root, capsys, "--json")
    report = json.loads(output.out)["checkout"]["git"]
    assert code == 0
    assert report["status"] == "unchecked"
    assert report["revision"] is None
    assert report["dirty"] is None
    assert report["reason"]


def test_git_does_not_run_checkout_fsmonitor_hook_or_follow_git_environment(
    tmp_path, monkeypatch, capsys
):
    root = make_overlay(tmp_path / "selected")
    expected = initialize_git(root)
    other = make_overlay(tmp_path / "other")
    initialize_git(other)
    marker = tmp_path / "executed"
    hook = root / ".git/fsmonitor-hook"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    hook.chmod(0o755)
    git(root, "config", "core.fsmonitor", str(hook))
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    code, output = invoke(root, capsys, "--json")

    assert code == 0
    assert json.loads(output.out)["checkout"]["git"]["revision"] == expected
    assert not marker.exists()


@pytest.mark.parametrize("filter_kind", ["clean", "process"])
@pytest.mark.parametrize("config_source", ["local", "include", "conditional-include", "worktree"])
@pytest.mark.parametrize("full", [False, True])
def test_git_executable_filters_are_unchecked_without_execution_or_repository_writes(
    tmp_path, capsys, filter_kind, config_source, full
):
    root = make_overlay(tmp_path / "overlay")
    marker = tmp_path / "filter-executed"
    script = root / "checkout-filter"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
    script.chmod(0o755)
    (root / ".gitattributes").write_text("*.ebuild filter=probe\n")
    initialize_git(root)
    key = f"filter.probe.{filter_kind}"
    if config_source == "local":
        git(root, "config", key, str(script))
    elif config_source == "worktree":
        git(root, "config", "extensions.worktreeConfig", "true")
        git(root, "config", "--worktree", key, str(script))
    else:
        config = root / ".git/filter-config"
        config.write_text(f'[filter "probe"]\n\t{filter_kind} = {script}\n')
        include_key = (
            "include.path"
            if config_source == "include"
            else f"includeIf.gitdir:{root / '.git'}.path"
        )
        git(root, "config", include_key, str(config))
    # Equal size changes still require Git to compare content and invoke filters.
    (root / "net-im/chat/chat-3.ebuild").write_text("EAPI=7\n")
    before = {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }

    flags = ["--json", "--full"] if full else ["--json"]
    code, output = invoke(root, capsys, *flags)

    assert not marker.exists()
    assert code == 0
    assert output.err == ""
    assert json.loads(output.out)["checkout"]["git"] == {
        "status": "unchecked",
        "revision": None,
        "dirty": None,
        "reason": "Git inspection skipped: executable clean/process filter configured",
    }
    assert before == {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def test_git_filter_commands_from_inherited_environment_and_host_configs_are_ignored(
    tmp_path, monkeypatch, capsys
):
    root = make_overlay(tmp_path / "overlay")
    (root / ".gitattributes").write_text("*.ebuild filter=probe\n")
    revision = initialize_git(root)
    marker = tmp_path / "inherited-filter-executed"
    script = tmp_path / "host-filter"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
    script.chmod(0o755)
    config = tmp_path / "host-config"
    config.write_text(f'[filter "probe"]\n\tclean = {script}\n\tprocess = {script}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(config))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "filter.probe.clean")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(script))
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "filter.probe.process")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", str(script))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'filter.probe.clean={script}'")
    (root / "net-im/chat/chat-3.ebuild").write_text("EAPI=7\n")
    index_before = (root / ".git/index").read_bytes()

    code, output = invoke(root, capsys, "--json")

    assert code == 0
    assert not marker.exists()
    assert json.loads(output.out)["checkout"]["git"] == {
        "status": "checked",
        "revision": revision,
        "dirty": True,
        "reason": None,
    }
    assert (root / ".git/index").read_bytes() == index_before


@pytest.mark.parametrize("filter_kind", ["clean", "process"])
def test_empty_git_filter_commands_do_not_prevent_safe_dirty_inspection(
    tmp_path, capsys, filter_kind
):
    root = make_overlay(tmp_path)
    (root / ".gitattributes").write_text("*.ebuild filter=probe\n")
    revision = initialize_git(root)
    git(root, "config", f"filter.probe.{filter_kind}", "")
    (root / "net-im/chat/chat-3.ebuild").write_text("EAPI=7\n")

    code, output = invoke(root, capsys, "--json")

    assert code == 0
    assert json.loads(output.out)["checkout"]["git"] == {
        "status": "checked",
        "revision": revision,
        "dirty": True,
        "reason": None,
    }


def test_overridden_git_filter_command_is_still_refused_in_full_text(tmp_path, capsys):
    root = make_overlay(tmp_path)
    initialize_git(root)
    # Neither unused attributes nor a later empty value permit unsafe inspection.
    git(root, "config", "filter.unused.clean", "exit 99")
    git(root, "config", "--add", "filter.unused.clean", "")

    code, output = invoke(root, capsys, "--full")

    assert code == 0
    assert 'status: "unchecked"' in output.out
    assert "revision: null" in output.out
    assert "dirty: null" in output.out
    assert (
        'reason: "Git inspection skipped: executable clean/process filter configured"' in output.out
    )


@pytest.mark.parametrize("filter_kind", ["clean", "process"])
@pytest.mark.parametrize("depth", [1, 2])
def test_submodule_filters_are_also_unchecked_before_content_comparison(
    tmp_path, capsys, filter_kind, depth
):
    root = make_overlay(tmp_path / "overlay")
    repositories = [root]
    for _ in range(depth):
        repositories.append(make_overlay(repositories[-1] / ".vendor"))
        (repositories[-2] / ".gitmodules").write_text(
            '[submodule "vendor"]\n\tpath = .vendor\n\turl = ../unused-local-path\n'
        )
    child = repositories[-1]
    marker = tmp_path / "submodule-filter-executed"
    script = child / "checkout-filter"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
    script.chmod(0o755)
    (child / ".gitattributes").write_text("*.ebuild filter=probe\n")
    for repository in reversed(repositories):
        initialize_git(repository)
    git(child, "config", f"filter.probe.{filter_kind}", str(script))
    (child / "net-im/chat/chat-3.ebuild").write_text("EAPI=7\n")
    before = {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }

    code, output = invoke(root, capsys, "--json")

    assert not marker.exists()
    assert code == 0
    assert json.loads(output.out)["checkout"]["git"] == {
        "status": "unchecked",
        "revision": None,
        "dirty": None,
        "reason": "Git inspection skipped: executable clean/process filter configured",
    }
    assert before == {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("kind", ["category", "package", "ebuild"])
def test_inventory_rejects_external_links_without_partial_output(tmp_path, capsys, kind, full):
    root = make_overlay(tmp_path / "overlay")
    outside = tmp_path / "outside"
    outside.mkdir()
    if kind == "category":
        (outside / "tool").mkdir()
        (outside / "tool/tool-1.ebuild").write_bytes(b"\xff")
        linked = root / "external-cat"
    elif kind == "package":
        (outside / "tool-1.ebuild").write_bytes(b"\xff")
        linked = root / "dev-util/external-tool"
    else:
        outside = outside / "tool-1.ebuild"
        outside.write_bytes(b"\xff")
        linked = root / "dev-util/editor/external-1.ebuild"
    linked.symlink_to(outside)

    code, output = invoke(root, capsys, "--json", *(["--full"] if full else []))

    assert code == 2
    assert output.out == ""
    assert str(linked) in output.err
    assert "symlink" in output.err
    assert "utf-8" not in output.err  # Reject the link before reading outside bytes.


@pytest.mark.parametrize("relative", ["dev-util", "dev-util/editor"])
@pytest.mark.parametrize("full", [False, True])
def test_unreadable_inventory_directories_are_errors_not_empty_totals(
    tmp_path, capsys, relative, full
):
    if os.geteuid() == 0:
        pytest.skip("Root bypasses directory permissions")
    root = make_overlay(tmp_path)
    path = root / relative
    original_mode = path.stat().st_mode
    try:
        path.chmod(0)
        code, output = invoke(root, capsys, "--json", *(["--full"] if full else []))
        assert code == 2
        assert output.out == ""
        assert str(path) in output.err
        assert "Permission denied" in output.err
    finally:
        path.chmod(original_mode)


@pytest.mark.parametrize("kind", ["directory-link", "file-link", "unreadable-directory"])
@pytest.mark.parametrize("flags", [[], ["--json"], ["--full"], ["--json", "--full"]])
def test_local_eclass_inventory_fails_closed(tmp_path, capsys, kind, flags):
    root = make_overlay(tmp_path / "overlay")
    path = root / "eclass"
    if kind == "directory-link":
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "external.eclass").write_text("# Outside\n")
        path.symlink_to(outside)
    else:
        path.mkdir()
        if kind == "file-link":
            path = path / "external.eclass"
            path.symlink_to(tmp_path / "missing")
        else:
            if os.geteuid() == 0:
                pytest.skip("Root bypasses directory permissions")
            (path / "hidden.eclass").write_text("# Hidden\n")
            path.chmod(0)
    try:
        code, output = invoke(root, capsys, *flags)
        assert code == 2
        assert output.out == ""
        assert str(path) in output.err
    finally:
        if kind == "unreadable-directory":
            path.chmod(0o755)


def test_eapi_is_literal_metadata_and_never_executes_ebuild_or_eclass(tmp_path, capsys):
    root = make_overlay(tmp_path)
    marker = tmp_path / "executed"
    (root / "dev-util/editor/editor-1.ebuild").write_text(f"EAPI=$(touch '{marker}')\n")
    (root / "dev-util/editor/editor-2.ebuild").write_text(
        '# Header\nEAPI="8" # literal\nsrc_prepare() { EAPI=7; }\n'
    )
    (root / "net-im/chat/chat-3.ebuild").write_text("# Missing declaration\nDESCRIPTION=chat\n")
    (root / "eclass").mkdir()
    (root / "eclass/local.eclass").write_text(f"touch '{marker}'\n")
    (root / "metadata/layout.conf").write_text(
        "masters = gentoo\neapis-banned = 0 1 2\neapis-deprecated = 3 4\n"
        "eapis-testing = 9\nprofile-eapis-banned = 0\nprofile-eapis-deprecated = 1\n"
        "sign-manifests = false\n"
    )

    code, output = invoke(root, capsys, "--json")
    data = json.loads(output.out)
    assert code == 0
    assert data["configuration"]["eapi"]["ebuilds"]["items"] == [{"value": "8", "count": 1}]
    assert data["configuration"]["eapi"]["unresolved_count"] == 2
    assert data["configuration"]["eapi"]["banned"]["items"] == ["0", "1", "2"]
    assert data["configuration"]["eapi"]["deprecated"]["items"] == ["3", "4"]
    assert data["configuration"]["eapi"]["testing"]["items"] == ["9"]
    assert data["configuration"]["manifest"]["sign_manifests"] == "false"
    assert data["local_eclasses"]["items"] == ["local.eclass"]
    assert not marker.exists()
    assert "touch" not in output.out


@pytest.mark.parametrize(
    "content",
    [
        "{broken",
        "[]",
        '{"cat/pkg": ""}',
        '{"cat/pkg": 1}',
        '{"cat/pkg": "one", "cat/pkg": "two"}',
        '{"cat/pkg-1": "bad atom"}',
    ],
)
def test_invalid_update_policy_fails_honestly(tmp_path, capsys, content):
    root = make_overlay(tmp_path)
    (root / "metadata/update-exclusions.json").write_text(content)

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert "Invalid update policy" in output.err


@pytest.mark.parametrize(
    "relative",
    [
        "profiles/repo_name",
        "profiles/eapi",
        "metadata/layout.conf",
        "metadata/update-exclusions.json",
    ],
)
@pytest.mark.parametrize("kind", ["directory", "invalid-utf8", "broken-symlink"])
def test_unreadable_configuration_or_policy_is_not_missing(tmp_path, capsys, relative, kind):
    root = make_overlay(tmp_path)
    path = root / relative
    path.unlink(missing_ok=True)
    if kind == "directory":
        path.mkdir()
    elif kind == "invalid-utf8":
        path.write_bytes(b"\xff")
    else:
        path.symlink_to(root / "absent")

    code, output = invoke(root, capsys, "--json")

    assert code == 2
    assert output.out == ""
    assert relative in output.err


@pytest.mark.parametrize("linked", [False, True], ids=["fifo", "fifo-symlink"])
@pytest.mark.parametrize(
    "relative",
    [
        "profiles/repo_name",
        "profiles/eapi",
        "metadata/layout.conf",
        "metadata/update-exclusions.json",
        "dev-util/editor/editor-1.ebuild",
        "profiles/package.mask",
        "profiles/package.mask/nested/blocked",
    ],
)
def test_public_cli_rejects_special_files_without_blocking(tmp_path, relative, linked):
    parent = make_overlay(tmp_path / "parent")
    root = make_overlay(parent / "nested", name="nested-overlay")
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    if linked:
        target = tmp_path / "fifo-target"
        os.mkfifo(target)
        path.symlink_to(target)
    else:
        os.mkfifo(path)
    tools = Path(__file__).resolve().parents[1]
    # A direct isolated interpreter has no launcher children to orphan on timeout.
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            (
                "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "from overlay_tools.cli.overlay_info import main; sys.exit(main())"
            ),
            str(tools / "src"),
            "--overlay-path",
            str(root / "dev-util/editor"),
            "--json",
            "--full",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=3,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert str(path) in result.stderr
    assert "Traceback" not in result.stderr
    assert "regular file" in result.stderr or "symlink" in result.stderr


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
def test_configuration_leaf_links_preserve_regular_file_reads(tmp_path, capsys, flags):
    root = make_overlay(tmp_path / "overlay")
    targets = root / ".targets"
    targets.mkdir()
    raw = {
        "profiles/repo_name": "linked-overlay\r\n",
        "profiles/eapi": "8\r",
        "metadata/layout.conf": "masters = gentoo\r\nthin-manifests = true\r",
        "metadata/update-exclusions.json": '{"dev-util/editor": "Linked policy"}\r\n',
    }
    for number, (relative, content) in enumerate(raw.items()):
        target = targets / str(number)
        target.write_bytes(content.encode())
        path = root / relative
        path.unlink(missing_ok=True)
        path.symlink_to(target)

    code, output = invoke(root, capsys, *flags, "--full")

    assert code == 0, output.err
    assert output.err == ""
    if "--json" in flags:
        data = json.loads(output.out)
        assert data["checkout"]["name"] == "linked-overlay"
        assert data["configuration"]["eapi"]["profile"] == "8"
        assert data["configuration"]["manifest"]["thin_manifests"] == "true"
        assert data["update_policy"]["active_count"] == 1
        assert data["update_policy"]["exclusions"]["items"][0]["reason"] == "Linked policy"
        for relative in ["profiles/repo_name", "profiles/eapi", "metadata/layout.conf"]:
            assert data["full_configuration"][relative] == raw[relative]
    else:
        assert 'name: "linked-overlay"' in output.out
        assert 'profile: "8"' in output.out
        assert 'thin manifests: "true"' in output.out
        assert '"reason": "Linked policy"' in output.out
        for relative in ["profiles/repo_name", "profiles/eapi", "metadata/layout.conf"]:
            assert f"{relative}: {json.dumps(raw[relative])}" in output.out


def test_missing_optional_configuration_and_policy_are_explicit(tmp_path, capsys):
    root = make_overlay(tmp_path)
    (root / "metadata/layout.conf").unlink()

    code, output = invoke(root, capsys, "--json")
    data = json.loads(output.out)

    assert code == 0
    assert data["configuration"]["layout_present"] is False
    assert data["configuration"]["masters"] == {"items": [], "total": 0, "truncated": 0}
    assert data["update_policy"]["present"] is False
    assert data["update_policy"]["active_count"] == 0
    assert data["update_policy"]["exclusions"] == {"items": [], "total": 0, "truncated": 0}


@pytest.mark.parametrize("flags", [[], ["--json"], ["--json", "--full"]])
def test_executable_wrapper_runs_public_cli_from_other_cwd(tmp_path, flags):
    root = make_overlay(tmp_path / "overlay")
    tools = Path(__file__).resolve().parents[1]
    wrapper = tools / "bin/overlay-info"

    result = subprocess.run(
        [str(wrapper), "--overlay-path", str(root), *flags],
        cwd=tmp_path,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_OFFLINE": "1"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if "--json" in flags:
        assert json.loads(result.stdout)["checkout"]["root"] == str(root)
    else:
        assert result.stdout.startswith("Overlay context\n")


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
@pytest.mark.parametrize("nested", [False, True], ids=["mask-root", "nested-directory"])
@pytest.mark.parametrize("mode", [0, stat.S_IRUSR, stat.S_IXUSR], ids=["none", "read", "search"])
def test_wrapper_full_rejects_unreadable_mask_directories_without_partial_output(
    tmp_path, flags, nested, mode
):
    if os.geteuid() == 0:
        pytest.skip("Root bypasses directory permissions")
    root = make_overlay(tmp_path / "overlay")
    mask = root / "profiles/package.mask"
    mask.mkdir()
    (mask / "visible").write_text("# Visible mask\nnet-im/chat\n")
    blocked = mask / "nested" if nested else mask
    blocked.mkdir(exist_ok=True)
    (blocked / "deprecated").write_text("# Hidden mask\ndev-util/editor\n")
    tools = Path(__file__).resolve().parents[1]
    command = [str(tools / "bin/overlay-info"), "--overlay-path", str(root), *flags]
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_OFFLINE": "1"}
    original_mode = blocked.stat().st_mode
    try:
        blocked.chmod(mode)
        summary = subprocess.run(
            command, cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=10
        )
        assert summary.returncode == 0, summary.stderr
        assert summary.stderr == ""
        assert "Hidden mask" not in summary.stdout
        assert "full_configuration" not in summary.stdout
        assert "full configuration" not in summary.stdout
        full = subprocess.run(
            [*command, "--full"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert full.returncode == 2, full.stdout
        assert full.stdout == ""
        assert full.stderr.startswith("overlay-info: error: ")
        assert str(blocked) in full.stderr
        assert "Permission denied" in full.stderr
        assert "Traceback" not in full.stderr
        assert "Hidden mask" not in full.stderr
        assert "Visible mask" not in full.stderr
    finally:
        blocked.chmod(original_mode)

    recovered = subprocess.run(
        [*command, "--full"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert recovered.returncode == 0, recovered.stderr
    assert recovered.stderr == ""
    assert "Hidden mask" in recovered.stdout
    assert "Visible mask" in recovered.stdout


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
@pytest.mark.parametrize("nested", [False, True], ids=["mask-root", "nested-link"])
@pytest.mark.parametrize("kind", ["directory", "broken", "loop", "file", "chain"])
def test_wrapper_full_rejects_mask_directory_links_and_invalid_links(tmp_path, flags, nested, kind):
    root = make_overlay(tmp_path / "overlay")
    path = root / "profiles/package.mask"
    if nested:
        path.mkdir()
        (path / "visible").write_text("# Visible mask\nnet-im/chat\n")
        path = path / "linked"
    target = tmp_path / "outside"
    if kind == "directory":
        target.mkdir()
        (target / "confidential").write_text("# Outside configuration\ndev-util/editor\n")
    elif kind == "loop":
        target = path
    elif kind in {"file", "chain"}:
        target.write_text("Outside configuration")
        if kind == "chain":
            (root / "alias").symlink_to(target)
            target = root / "alias"
    path.symlink_to(target)
    tools = Path(__file__).resolve().parents[1]
    command = [str(tools / "bin/overlay-info"), "--overlay-path", str(root), *flags]
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_OFFLINE": "1"}

    summary = subprocess.run(
        command, cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=10
    )
    assert summary.returncode == 0, summary.stderr
    assert summary.stderr == ""
    full = subprocess.run(
        [*command, "--full"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert full.returncode == 2
    assert full.stdout == ""
    assert full.stderr.startswith("overlay-info: error: ")
    assert str(path) in full.stderr
    assert "Traceback" not in full.stderr
    assert "Outside configuration" not in full.stderr
    assert "Visible mask" not in full.stderr


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
def test_wrapper_full_reports_sorted_nested_masks_and_preserves_file_symlink_reads(tmp_path, flags):
    root = make_overlay(tmp_path / "overlay")
    mask = root / "profiles/package.mask"
    (mask / "z/deep").mkdir(parents=True)
    (mask / "a/empty").mkdir(parents=True)
    # Creation order differs from report order, including a hidden mask file.
    raw = {
        "profiles/package.mask/z/deep/last": b"# Last\r\nnet-im/chat\n\r",
        "profiles/package.mask/a/first": b"# First\ndev-util/editor\r\n",
        "profiles/package.mask/.hidden": b"# Hidden\rnet-im/chat\n",
    }
    for relative, content in raw.items():
        (root / relative).write_bytes(content)
    target = root / "mask-file"
    target.write_bytes(b"# Linked\r\ndev-util/editor\r")
    (mask / "link").symlink_to(target)
    raw["profiles/package.mask/link"] = b"# Linked\r\ndev-util/editor\r"
    tools = Path(__file__).resolve().parents[1]
    command = [str(tools / "bin/overlay-info"), "--overlay-path", str(root), *flags, "--full"]
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_OFFLINE": "1"}
    result = subprocess.run(
        command, cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if "--json" in flags:
        actual = {
            relative: content.encode("utf-8")
            for relative, content in json.loads(result.stdout)["full_configuration"].items()
            if relative.startswith("profiles/package.mask/")
        }
    else:
        actual = {}
        for line in result.stdout.splitlines():
            relative, separator, content = line.strip().partition(": ")
            if separator and relative.startswith("profiles/package.mask/"):
                actual[relative] = json.loads(content).encode("utf-8")
    assert list(actual) == sorted(raw)
    assert actual == raw


@pytest.mark.parametrize("from_overlay", [False, True])
def test_wrapper_ignores_cwd_modules_and_python_startup_injection(tmp_path, from_overlay):
    root = make_overlay(tmp_path / "overlay")
    injected = tmp_path / "pythonpath"
    injected.mkdir()
    markers = []
    for location in [root, injected]:
        package = location / "overlay_tools/cli"
        package.mkdir(parents=True)
        marker = location / "module-executed"
        markers.append(marker)
        (package.parent / "__init__.py").write_text("")
        (package / "__init__.py").write_text("")
        (package / "overlay_info.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\nprint('checkout script')\n"
        )
        startup_marker = location / "startup-executed"
        markers.append(startup_marker)
        (location / "sitecustomize.py").write_text(
            f"from pathlib import Path\nPath({str(startup_marker)!r}).touch()\n"
        )
    tools = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [str(tools / "bin/overlay-info"), "--overlay-path", str(root), "--json"],
        cwd=root if from_overlay else tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(injected),
            "UV_OFFLINE": "1",
            "UV_PROJECT_ENVIRONMENT": sys.prefix,
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not any(marker.exists() for marker in markers)
    assert json.loads(result.stdout)["checkout"]["root"] == str(root)


@pytest.mark.parametrize("from_overlay", [False, True])
def test_wrapper_uses_its_own_source_without_bytecode_or_startup_writes(tmp_path, from_overlay):
    tools = Path(__file__).resolve().parents[1]
    selected = tmp_path / "selected-tools"
    shutil.copytree(
        tools / "src", selected / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    (selected / "bin").mkdir()
    shutil.copy2(tools / "bin/overlay-info", selected / "bin/overlay-info")
    shutil.copy2(tools / "pyproject.toml", selected / "pyproject.toml")
    cli = selected / "src/overlay_tools/cli/overlay_info.py"
    cli.write_text(cli.read_text().replace('"Overlay context"', '"Selected tools source"'))
    root = make_overlay(tmp_path / "overlay")
    marker = root / "startup-executed"
    (root / "sitecustomize.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
    )
    hostile = root / "overlay_tools/cli"
    hostile.mkdir(parents=True)
    (hostile.parent / "__init__.py").write_text("")
    (hostile / "__init__.py").write_text("")
    (hostile / "overlay_info.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\nprint('checkout script')\n"
    )
    source_before = {
        path.relative_to(selected): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in selected.rglob("*")
        if path.is_file()
    }

    result = subprocess.run(
        [str(selected / "bin/overlay-info"), "--overlay-path", str(root)],
        cwd=root if from_overlay else tmp_path,
        env={
            **os.environ,
            "UV_PROJECT_ENVIRONMENT": sys.prefix,
            "UV_OFFLINE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(root),
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Selected tools source\n")
    assert not marker.exists()
    assert list(selected.rglob("*.pyc")) == []
    assert list(selected.rglob("__pycache__")) == []
    assert not (selected / ".venv").exists()
    assert not (selected / "uv.lock").exists()
    assert source_before == {
        path.relative_to(selected): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in selected.rglob("*")
        if path.is_file()
    }


def test_documented_inspection_uses_isolated_startup_and_own_source(tmp_path):
    tools = Path(__file__).resolve().parents[1]
    selected = tmp_path / "selected-tools"
    shutil.copytree(
        tools / "src", selected / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    (selected / "bin").mkdir()
    shutil.copy2(tools / "bin/overlay-info", selected / "bin/overlay-info")
    shutil.copy2(tools / "pyproject.toml", selected / "pyproject.toml")
    context = selected / "src/overlay_tools/core/context.py"
    context.write_text(context.read_text().replace('"schema_version": 1', '"schema_version": 99'))
    root = make_overlay(tmp_path / "overlay")
    markers = []
    for location in [root, tmp_path / "pythonpath"]:
        package = location / "overlay_tools/cli"
        package.mkdir(parents=True)
        for name in ["sitecustomize.py", "overlay_tools/cli/overlay_info.py"]:
            marker = location / (Path(name).stem + "-executed")
            markers.append(marker)
            (location / name).write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
            )
        (package.parent / "__init__.py").write_text("")
        (package / "__init__.py").write_text("")
    guide = (tools / "docs/overlay-info.md").read_text()
    module_example = re.search(r"`(python[^`]*overlay_tools\.cli\.overlay_info)`", guide)
    if module_example:
        command = [sys.executable, *shlex.split(module_example[1])[1:], "--json"]
    else:
        example = next(
            line
            for line in guide.splitlines()
            if line.startswith("/path/to/tools/bin/overlay-info ") and line.endswith("--json")
        )
        command = shlex.split(example)
        command[0] = str(selected / "bin/overlay-info")
    command = [str(root) if token == "/path/to/checkout" else token for token in command]
    before = {
        path.relative_to(selected): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in selected.rglob("*")
        if path.is_file()
    }

    result = subprocess.run(
        command,
        cwd=root,
        env={
            **os.environ,
            "UV_PROJECT_ENVIRONMENT": sys.prefix,
            "UV_OFFLINE": "1",
            "PYTHONPATH": str(tmp_path / "pythonpath"),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert not any(marker.exists() for marker in markers)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["schema_version"] == 99
    assert data["checkout"]["root"] == str(root)
    assert before == {
        path.relative_to(selected): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in selected.rglob("*")
        if path.is_file()
    }
    assert list(selected.rglob("__pycache__")) == []


def test_module_invalid_root_returns_exit_two_and_no_json(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "overlay_tools.cli.overlay_info",
            "--json",
            "--overlay-path",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert "valid Gentoo overlay" in result.stderr


def test_policy_refresh_and_masks_are_not_update_exclusions(tmp_path, capsys):
    root = make_overlay(tmp_path)
    (root / "profiles/package.mask").write_text("dev-util/editor\n")
    policy = root / "metadata/update-exclusions.json"
    policy.write_text(json.dumps({"net-im/chat": "Paused.", "gone/old": "Removed."}))

    code, output = invoke(root, capsys, "--json")
    data = json.loads(output.out)

    assert code == 0
    assert data["inventory"]["package_count"] == 2
    assert data["update_policy"]["active_count"] == 1
    assert data["update_policy"]["active_exclusions"]["items"][0]["atom"] == "net-im/chat"
    assert {item["atom"] for item in data["update_policy"]["exclusions"]["items"]} == {
        "net-im/chat",
        "gone/old",
    }
    policy.write_text(json.dumps({"dev-util/editor": "New pause."}))
    code, output = invoke(root, capsys, "--json")
    assert code == 0
    assert json.loads(output.out)["update_policy"]["active_exclusions"]["items"][0]["atom"] == (
        "dev-util/editor"
    )


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
@pytest.mark.parametrize("newline_kind", ["crlf", "mixed"])
@pytest.mark.parametrize("mask_is_directory", [False, True])
def test_full_configuration_preserves_raw_newlines_in_both_public_formats(
    tmp_path, capsys, flags, newline_kind, mask_is_directory
):
    root = make_overlay(tmp_path)
    if newline_kind == "crlf":
        raw = {
            "profiles/repo_name": b"fixture-overlay\r\n",
            "profiles/eapi": b"8\r\n",
            "metadata/layout.conf": b"masters = gentoo\r\nthin-manifests = true\r\n",
            "profiles/package.mask": "# Deprecated café\r\ndev-util/editor\r\n".encode(),
        }
    else:
        raw = {
            "profiles/repo_name": b"fixture-overlay\r\n\n\r",
            "profiles/eapi": b"8\r\n\n\r",
            "metadata/layout.conf": b"masters = gentoo\r\n# Comment\n\rthin-manifests = true\r",
            "profiles/package.mask": (
                "# Deprecated café\r\ndev-util/editor\n\rnet-im/chat\r".encode()
            ),
        }
    if mask_is_directory:
        (root / "profiles/package.mask").mkdir()
        raw["profiles/package.mask/foo_bar"] = raw.pop("profiles/package.mask")
    for relative, content in raw.items():
        (root / relative).write_bytes(content)

    code, output = invoke(root, capsys, *flags, "--full")

    assert code == 0
    assert output.err == ""
    if "--json" in flags:
        actual = json.loads(output.out)["full_configuration"]
    else:
        actual = {}
        for relative in raw:
            prefix = relative + ": "
            line = next(line.strip() for line in output.out.splitlines() if prefix in line)
            actual[relative] = json.loads(line.removeprefix(prefix))
    assert {relative: actual[relative].encode("utf-8") for relative in raw} == raw


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
@pytest.mark.parametrize("nested", [False, True])
def test_full_masks_are_raw_text_without_atom_syntax_validation(tmp_path, capsys, flags, nested):
    root = make_overlay(tmp_path)
    path = root / "profiles/package.mask"
    if nested:
        path.mkdir()
        path = path / "foo_bar"
    content = "not a valid atom ???\r\n"
    path.write_bytes(content.encode())

    code, output = invoke(root, capsys, *flags, "--full")

    assert code == 0
    assert output.err == ""
    relative = str(path.relative_to(root))
    if "--json" in flags:
        assert json.loads(output.out)["full_configuration"][relative] == content
    else:
        assert f"{relative}: {json.dumps(content)}" in output.out


@pytest.mark.parametrize("mask_is_directory", [False, True])
def test_masks_are_read_only_with_full_and_unreadable_masks_fail_honestly(
    tmp_path, capsys, mask_is_directory
):
    root = make_overlay(tmp_path)
    path = root / "profiles/package.mask"
    if mask_is_directory:
        path.mkdir()
        path = path / "deprecated"
    path.write_bytes(b"\xff")

    code, output = invoke(root, capsys, "--json")
    assert code == 0
    assert "full_configuration" not in json.loads(output.out)
    code, output = invoke(root, capsys, "--json", "--full")
    assert code == 2
    assert output.out == ""
    assert "profiles/package.mask" in output.err
    path.write_text("# Deprecated desktop\ndev-util/editor\n")

    code, output = invoke(root, capsys, "--json", "--full")

    assert code == 0
    data = json.loads(output.out)
    assert data["full_configuration"][str(path.relative_to(root))] == (
        "# Deprecated desktop\ndev-util/editor\n"
    )


def test_git_partial_checkout_does_not_lazy_fetch_missing_objects(tmp_path, capsys):
    root = make_overlay(tmp_path)
    initialize_git(root)
    tree = git(root, "rev-parse", "HEAD^{tree}")
    (root / ".git/objects" / tree[:2] / tree[2:]).unlink()
    marker = tmp_path / "fetch-was-run"
    transport = tmp_path / "fetch-transport"
    transport.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    transport.chmod(0o755)
    git(root, "config", "core.repositoryformatversion", "1")
    git(root, "config", "extensions.partialClone", "origin")
    git(root, "config", "remote.origin.promisor", "true")
    git(root, "config", "remote.origin.url", f"ext::{transport}")
    git(root, "config", "protocol.ext.allow", "always")

    code, output = invoke(root, capsys, "--json")

    assert code == 0
    report = json.loads(output.out)["checkout"]["git"]
    assert report["status"] == "unchecked"
    assert report["revision"] is None
    assert report["dirty"] is None
    assert not marker.exists()


def test_terminal_summary_preserves_limits_and_json(tmp_path, capsys, monkeypatch):
    from overlay_tools.cli import overlay_info

    root = make_overlay(tmp_path)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("COLUMNS", "100")
    code, output = invoke(root, capsys)
    assert code == 0 and "\x1b[" in output.out
    assert "\x1b[36mdev-util\x1b[0m/\x1b[1;35meditor\x1b[0m" in output.out
    assert re.search(r"\x1b\[1;32m +2\x1b\[0m", output.out)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", output.out)
    assert re.search(r"Category +Packages +Ebuilds +Package +Ebuilds", plain)
    assert "2 categories   2 packages   3 ebuilds" in plain
    assert "unchecked" in plain and "8 × 3" in plain
    assert re.search(r"dev-util/editor +2\n", plain)
    code, full = invoke(root, capsys, "--full")
    assert code == 0 and "Versions" in full.out
    assert re.search(r"dev-util/editor +2 +1  2", re.sub(r"\x1b\[[0-9;]*m", "", full.out))
    code, data = invoke(root, capsys, "--json")
    assert code == 0 and json.loads(data.out)["inventory"]["package_count"] == 2
    monkeypatch.setattr(overlay_info, "SUMMARY_OUTPUT_BYTES", len(output.out.encode()) - 1)
    code, failed = invoke(root, capsys)
    assert code == 2 and not failed.out and "--full" in failed.err


@pytest.mark.parametrize(
    "name",
    [
        "profiles/repo_name",
        "profiles/eapi",
        "metadata/layout.conf",
        "metadata/update-exclusions.json",
    ],
)
def test_summary_rejects_external_file_links(tmp_path, capsys, name):
    root = make_overlay(tmp_path / "overlay")
    path = root / name
    path.unlink(missing_ok=True)
    target = tmp_path / "private"
    target.write_text("confidential")
    path.symlink_to(target)
    code, output = invoke(root, capsys, "--json")
    assert code == 2 and not output.out and "symlink escapes checkout" in output.err
    assert "confidential" not in output.err


def test_eapi_read_validates_utf8_after_first_line(tmp_path, capsys):
    root = make_overlay(tmp_path)
    ebuild = root / "dev-util/editor/editor-1.ebuild"
    ebuild.write_bytes(b"EAPI=8\n" + b"# comment\n" * 1000 + b"\xff")
    code, output = invoke(root, capsys)
    assert code == 2 and not output.out and str(ebuild) in output.err


@pytest.mark.skipif(os.geteuid() == 0, reason="Root can read mode-000 directories")
def test_git_warning_never_reports_clean(tmp_path, capsys):
    root = make_overlay(tmp_path)
    initialize_git(root)
    mask = root / "profiles/package.mask"
    mask.mkdir()
    (mask / "local").write_text("private")
    mask.chmod(0)
    try:
        code, result = invoke(root, capsys, "--json")
    finally:
        mask.chmod(0o755)
    assert code == 0
    state = json.loads(result.out)["checkout"]["git"]
    assert state["status"] == "unchecked" and state["dirty"] is None
    assert "warning" in state["reason"]


@pytest.mark.parametrize("custom", [False, True])
def test_missing_environment_never_creates_one(tmp_path, custom):
    tools = Path(__file__).resolve().parents[1]
    wrapper = tmp_path / "bin/overlay-info"
    wrapper.parent.mkdir()
    shutil.copy2(tools / "bin/overlay-info", wrapper)
    shutil.copy2(tools / "pyproject.toml", tmp_path)
    env = os.environ.copy()
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    if custom:
        env["UV_PROJECT_ENVIRONMENT"] = "custom-venv"
    result = subprocess.run([str(wrapper)], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 127 and "uv sync --locked" in result.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bin", "pyproject.toml"]


def test_terminal_versions_and_untrusted_names_are_literal(tmp_path, monkeypatch, capsys):
    root = make_overlay(tmp_path)
    package = root / "dev-util/[bold]:rocket:"
    package.mkdir()
    (package / "tool-2.3-r1.ebuild").write_text("EAPI=8\n")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLUMNS", "28")
    monkeypatch.delenv("NO_COLOR", raising=False)
    code, result = invoke(root, capsys, "--full")
    assert code == 0 and "[bold]:rocket:" in result.out
    plain_rows = re.sub(r"\x1b\[[0-9;]*m", "", result.out).splitlines()
    rows = [row for row in plain_rows if re.fullmatch(r"[^ ]+/[^ ]+ +[0-9]+", row)]
    assert all(len(row) <= 28 and "…" not in row for row in rows)
    assert not any("Category" in row and "Package" in row for row in plain_rows)
    assert "dev-util/[bold]:rocket:/tool-2.3-r1.ebuild" in plain_rows
    assert len(rows) == 3 and len(set(map(len, rows))) == 1
    assert "\x1b[1;33m2.3-r1\x1b[0m.ebuild" in result.out
    monkeypatch.setenv("NO_COLOR", "1")
    code, plain = invoke(root, capsys, "--full")
    assert code == 0 and "\x1b" not in plain.out
    assert '"dev-util/[bold]:rocket:/tool-2.3-r1.ebuild"' in plain.out


@pytest.mark.parametrize("width", [44, 100])
def test_terminal_exclusions_merge_samples_and_keep_warnings(tmp_path, monkeypatch, capsys, width):
    root = make_overlay(tmp_path)
    policy = {f"app-test/pkg{i}": f"Inactive reason {i}" for i in range(11)}
    policy["dev-util/editor"] = "[bold]manual[/bold] :rocket:\x1b[2J"
    policy["net-im/chat"] = "x" * 250
    (root / "metadata/update-exclusions.json").write_text(json.dumps(policy))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLUMNS", str(width))
    monkeypatch.delenv("NO_COLOR", raising=False)

    code, output = invoke(root, capsys)
    assert code == 0 and "\x1b[2J" not in output.out, output.err
    text = re.sub(r"\x1b\[[0-9;]*m", "", output.out)
    assert "2 active of 13" in text and "(inactive)" in text
    assert text.count("[bold]manual[/bold] :rocket:") == 1
    assert "Exclusions omitted 1" in text and "--full" in text
    assert "Shortened values" in text and "+10 characters" in text
    assert "…" not in text
    code, output = invoke(root, capsys, "--full")
    assert code == 0 and output.out.count("[bold]manual[/bold] :rocket:") == 1
    assert "Shortened values" not in output.out


def test_terminal_suggested_command_preserves_shell_quoting(tmp_path, capsys, monkeypatch):
    root = make_overlay(tmp_path / """café's "test" \\ [bold]:rocket:""")
    launcher = root / ".agents/skills/overlay-tools/bin/test-ebuild"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLUMNS", "40")
    monkeypatch.delenv("NO_COLOR", raising=False)

    code, output = invoke(root, capsys, "--full")
    assert code == 0 and "\x1b[" in output.out
    lines = re.sub(r"\x1b\[[0-9;]*m", "", output.out).splitlines()
    command = next(line for line in lines if "--overlay-path" in line)
    assert shlex.split(command) == [
        ".agents/skills/overlay-tools/bin/test-ebuild",
        "--overlay-path",
        str(root),
        "category/package/package-version.ebuild",
    ]
    assert str(root) in lines

    unsafe = root.rename(tmp_path / "café\n\x1b[2J")
    code, output = invoke(unsafe, capsys, "--full")
    assert code == 0 and "\x1b[2J" not in output.out
    assert "do not paste" in output.out
    assert r"café\n\x1b[2J" in output.out


@pytest.mark.parametrize("flags", [[], ["--full"]])
def test_ascii_terminal_uses_plain_report(tmp_path, monkeypatch, flags):
    import io

    from overlay_tools.cli.overlay_info import main

    root = make_overlay(tmp_path / "café")
    masks = root / "profiles/package.mask"
    masks.mkdir()
    (masks / "café").write_text("dev-util/editor\n")
    buffer = io.BytesIO()
    stdout = io.TextIOWrapper(buffer, encoding="ascii", write_through=True)
    monkeypatch.setattr(stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)

    assert main(["--overlay-path", str(root), *flags]) == 0
    report = buffer.getvalue().decode("ascii")
    assert report.startswith("Overlay context\n") and "\x1b" not in report
    assert "dev-util/editor" in report
    if flags:
        assert r"profiles/package.mask/caf\u00e9" in report
