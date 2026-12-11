from __future__ import annotations

import re
from functools import cmp_to_key
from pathlib import Path
from typing import NamedTuple

from overlay_tools.core.errors import EbuildParseError

EBUILD_FILENAME_RE = re.compile(r"^(?P<pn>.+)-(?P<pv>\d+.*)\.ebuild$")

VAR_PATTERN = re.compile(
    r'^(?P<name>[A-Z_][A-Z0-9_]*)=(?P<quote>["\']?)(?P<value>.*?)(?P=quote)\s*$',
    re.MULTILINE,
)


class EbuildName(NamedTuple):
    pn: str
    pv: str
    path: Path


def parse_ebuild_filename(path: Path | str) -> EbuildName:
    path = Path(path)
    match = EBUILD_FILENAME_RE.match(path.name)
    if not match:
        raise EbuildParseError(f"Invalid ebuild filename: {path.name}")

    return EbuildName(pn=match.group("pn"), pv=match.group("pv"), path=path)


def read_ebuild_vars(path: Path, keys: set[str] | None = None) -> dict[str, str]:
    content = path.read_text()
    result: dict[str, str] = {}

    for match in VAR_PATTERN.finditer(content):
        name = match.group("name")
        if keys is None or name in keys:
            value = match.group("value")
            if match.group("quote") == '"':
                value = re.sub(r'\\([\\"$`])', r"\1", value)
            result[name] = value

    return result


def update_ebuild_var(path: Path, key: str, value: str) -> bool:
    content = path.read_text()

    pattern = re.compile(rf'^({re.escape(key)}=)(["\']?).*?\2\s*$', re.MULTILINE)

    if not pattern.search(content):
        return False

    # Escape bash double-quote metacharacters (\, ", $, `) so arbitrary
    # values remain inert when the generated ebuild is sourced.
    escaped_value = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    )

    # Callable replacement: re.sub must not interpret backreferences
    # (e.g. \1, \n) in the value.
    new_content = pattern.sub(lambda m: f'{m.group(1)}"{escaped_value}"', content)
    path.write_text(new_content)
    return True


def find_ebuilds(pkg_dir: Path) -> list[EbuildName]:
    ebuilds = []
    for ebuild_path in pkg_dir.glob("*.ebuild"):
        try:
            ebuilds.append(parse_ebuild_filename(ebuild_path))
        except EbuildParseError:
            continue
    return ebuilds


def select_latest_ebuild(ebuilds: list[EbuildName], exclude_live: bool = True) -> EbuildName | None:
    from overlay_tools.core.versions import compare_versions

    candidates = ebuilds
    if exclude_live:
        candidates = [e for e in ebuilds if "9999" not in e.pv]

    if not candidates:
        return None

    return max(candidates, key=cmp_to_key(lambda a, b: compare_versions(a.pv, b.pv)))
