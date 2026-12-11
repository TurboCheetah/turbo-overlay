from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, cast

from packaging import version as pkg_version

from overlay_tools.core.errors import VersionError

SuffixType = Literal["alpha", "beta", "pre", "rc", "p"] | None

GENTOO_VERSION_RE = re.compile(
    r"^"
    r"(?P<base>\d+(?:\.\d+)*)"
    r"(?P<letter>[a-z])?"
    r"(?:_(?P<suffix>alpha|beta|pre|rc|p)(?P<suffix_num>\d+)?)?"
    r"(?:-r(?P<revision>\d+))?"
    r"$"
)

STABLE_SUFFIX_RE = re.compile(r"^(?P<base>.+)\.stable_(?P<num>\d+)$")
PREVIEW_SUFFIX_RE = re.compile(r"^(?P<base>.+)\.preview_(?P<num>\d+)$")
NIGHTLY_SUFFIX_RE = re.compile(r"^(?P<base>.+)-nightly\.(?P<date>\d{8})\.(?P<time>\d{4})$")
V_PREFIX_RE = re.compile(r"^[vV]")
PREFIXED_VERSION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*[-_](?P<version>\d.*)$")


@dataclass(frozen=True)
class GentooVersion:
    base: str
    letter: str | None = None
    suffix_type: SuffixType = None
    suffix_num: int | None = None
    revision: int | None = None

    def __str__(self) -> str:
        s = self.base
        if self.letter:
            s += self.letter
        if self.suffix_type:
            s += f"_{self.suffix_type}"
            if self.suffix_num is not None:
                s += str(self.suffix_num)
        if self.revision is not None:
            s += f"-r{self.revision}"
        return s

    def to_pep440(self) -> str:
        s = self.base
        if self.suffix_type == "alpha":
            s += f"a{self.suffix_num or 0}"
        elif self.suffix_type == "beta":
            s += f"b{self.suffix_num or 0}"
        elif self.suffix_type == "rc":
            s += f"rc{self.suffix_num or 0}"
        elif self.suffix_type == "pre":
            s += f".dev{self.suffix_num or 0}"
        elif self.suffix_type == "p":
            s += f".post{self.suffix_num or 0}"
        if self.letter:
            s += f"+{self.letter}"
            if self.revision is not None:
                s += f".r{self.revision}"
        elif self.revision is not None:
            s += f"+r{self.revision}"
        return s


def parse_gentoo_version(v: str) -> GentooVersion:
    match = GENTOO_VERSION_RE.match(v)
    if not match:
        raise VersionError(f"Invalid Gentoo version format: {v}")

    suffix = match.group("suffix")
    return GentooVersion(
        base=match.group("base"),
        letter=match.group("letter"),
        suffix_type=cast(SuffixType, suffix) if suffix else None,
        suffix_num=int(match.group("suffix_num")) if match.group("suffix_num") else None,
        revision=int(match.group("revision")) if match.group("revision") else None,
    )


def normalize_gentoo_version(v: str, lenient: bool = False) -> str:
    v = V_PREFIX_RE.sub("", v)

    if lenient:
        stable_match = STABLE_SUFFIX_RE.match(v)
        if stable_match:
            v = f"{stable_match.group('base')}_p{stable_match.group('num')}"

        preview_match = PREVIEW_SUFFIX_RE.match(v)
        if preview_match:
            v = f"{preview_match.group('base')}_pre{preview_match.group('num')}"

    if GENTOO_VERSION_RE.match(v):
        return v

    if lenient:
        return v

    raise VersionError(f"Invalid Gentoo version format: {v}")


def normalize_upstream_version(tag: str) -> str:
    tag = V_PREFIX_RE.sub("", tag)
    tag = re.sub(r"^release-", "", tag)
    prefixed_match = PREFIXED_VERSION_RE.match(tag)
    if prefixed_match:
        tag = prefixed_match.group("version")
    return tag.strip()


_SUFFIX_ORDER: dict[SuffixType, int] = {
    "alpha": 0,
    "beta": 1,
    "pre": 2,
    "rc": 3,
    None: 4,
    "p": 5,
}


def _compare_parsed_versions(a: GentooVersion, b: GentooVersion) -> int:
    # PMS 3.3 Algorithm 3.2: numeric components.
    a_nums = a.base.split(".")
    b_nums = b.base.split(".")
    a_first, b_first = int(a_nums[0]), int(b_nums[0])
    if a_first != b_first:
        return 1 if a_first > b_first else -1
    for a_comp, b_comp in zip(a_nums[1:], b_nums[1:], strict=False):
        # Algorithm 3.3: a leading zero on either side switches to
        # trailing-zero-stripped string comparison.
        if a_comp.startswith("0") or b_comp.startswith("0"):
            a_stripped, b_stripped = a_comp.rstrip("0"), b_comp.rstrip("0")
            if a_stripped != b_stripped:
                return 1 if a_stripped > b_stripped else -1
        else:
            a_int, b_int = int(a_comp), int(b_comp)
            if a_int != b_int:
                return 1 if a_int > b_int else -1
    if len(a_nums) != len(b_nums):
        return 1 if len(a_nums) > len(b_nums) else -1

    # Algorithm 3.4: letter ("" sorts before "a").
    a_letter, b_letter = a.letter or "", b.letter or ""
    if a_letter != b_letter:
        return 1 if a_letter > b_letter else -1

    # Algorithms 3.5/3.6: _alpha < _beta < _pre < _rc < (none) < _p.
    a_suffix = _SUFFIX_ORDER[a.suffix_type]
    b_suffix = _SUFFIX_ORDER[b.suffix_type]
    if a_suffix != b_suffix:
        return 1 if a_suffix > b_suffix else -1
    a_suffix_num, b_suffix_num = a.suffix_num or 0, b.suffix_num or 0
    if a_suffix_num != b_suffix_num:
        return 1 if a_suffix_num > b_suffix_num else -1

    # Algorithm 3.7: revision as integer.
    a_rev, b_rev = a.revision or 0, b.revision or 0
    if a_rev != b_rev:
        return 1 if a_rev > b_rev else -1
    return 0


def compare_versions(a: str, b: str) -> int:
    try:
        gv_a = parse_gentoo_version(a)
        gv_b = parse_gentoo_version(b)
    except VersionError:
        pep_a = a
        pep_b = b
    else:
        return _compare_parsed_versions(gv_a, gv_b)

    try:
        va = pkg_version.parse(pep_a)
        vb = pkg_version.parse(pep_b)
        if va > vb:
            return 1
        elif va < vb:
            return -1
        return 0
    except pkg_version.InvalidVersion:
        if a > b:
            return 1
        elif a < b:
            return -1
        return 0


def upstream_to_gentoo(upstream: str, suffix_map: dict[str, str] | None = None) -> str:
    v = normalize_upstream_version(upstream)

    if suffix_map:
        for pattern, replacement in suffix_map.items():
            v = re.sub(pattern, replacement, v)

    stable_match = STABLE_SUFFIX_RE.match(v)
    if stable_match:
        v = f"{stable_match.group('base')}_p{stable_match.group('num')}"
        return v

    preview_match = PREVIEW_SUFFIX_RE.match(v)
    if preview_match:
        v = f"{preview_match.group('base')}_pre{preview_match.group('num')}"
        return v

    nightly_match = NIGHTLY_SUFFIX_RE.match(v)
    if nightly_match:
        v = (
            f"{nightly_match.group('base')}_pre"
            f"{nightly_match.group('date')}{nightly_match.group('time')}"
        )
        return v

    return v
