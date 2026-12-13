from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, cast

from packaging import version as pkg_version

from overlay_tools.core.errors import VersionError

SuffixType = Literal["alpha", "beta", "pre", "rc", "p"] | None

GENTOO_SUFFIX_RE = re.compile(r"_(?P<type>alpha|beta|pre|rc|p)(?P<num>\d+)?")

GENTOO_VERSION_RE = re.compile(
    r"^"
    r"(?P<base>\d+(?:\.\d+)*)"
    r"(?P<letter>[a-z])?"
    r"(?P<suffixes>(?:_(?:alpha|beta|pre|rc|p)\d*)*)"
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
    suffixes: tuple[tuple[str, str | None], ...] = ()

    def __str__(self) -> str:
        s = self.base
        if self.letter:
            s += self.letter
        if self.suffixes:
            for stype, snum in self.suffixes:
                s += f"_{stype}"
                if snum is not None:
                    s += snum
        elif self.suffix_type:
            s += f"_{self.suffix_type}"
            if self.suffix_num is not None:
                s += str(self.suffix_num)
        if self.revision is not None:
            s += f"-r{self.revision}"
        return s

    def to_pep440(self) -> str:
        if len(self.suffixes) > 1:
            raise VersionError(f"Cannot represent multi-suffix Gentoo version in PEP 440: {self}")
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


def _parse_suffixes(raw_suffixes: str) -> tuple[tuple[str, str | None], ...]:
    if not raw_suffixes:
        return ()
    return tuple((m.group("type"), m.group("num")) for m in GENTOO_SUFFIX_RE.finditer(raw_suffixes))


def parse_gentoo_version(v: str) -> GentooVersion:
    match = GENTOO_VERSION_RE.match(v)
    if not match:
        raise VersionError(f"Invalid Gentoo version format: {v}")

    suffixes = _parse_suffixes(match.group("suffixes") or "")
    first_type = cast(SuffixType, suffixes[0][0]) if suffixes else None
    first_num = int(suffixes[0][1]) if suffixes and suffixes[0][1] is not None else None
    return GentooVersion(
        base=match.group("base"),
        letter=match.group("letter"),
        suffix_type=first_type,
        suffix_num=first_num,
        revision=int(match.group("revision")) if match.group("revision") else None,
        suffixes=suffixes,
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


_SUFFIX_ORDER: dict[str, int] = {
    "alpha": 0,
    "beta": 1,
    "pre": 2,
    "rc": 3,
    "p": 4,
}


def _compare_numeric_str(a: str, b: str) -> int:
    """Compare non-negative ASCII digit strings using unbounded integer semantics."""
    a_norm = a.lstrip("0") or "0"
    b_norm = b.lstrip("0") or "0"
    if len(a_norm) != len(b_norm):
        return 1 if len(a_norm) > len(b_norm) else -1
    if a_norm != b_norm:
        return 1 if a_norm > b_norm else -1
    return 0


def _compare_pms_matches(ma: re.Match[str], mb: re.Match[str]) -> int:
    # PMS 3.3 Algorithm 3.2: numeric components (unbounded integers).
    a_nums = ma.group("base").split(".")
    b_nums = mb.group("base").split(".")
    first_cmp = _compare_numeric_str(a_nums[0], b_nums[0])
    if first_cmp != 0:
        return first_cmp
    for a_comp, b_comp in zip(a_nums[1:], b_nums[1:], strict=False):
        # Algorithm 3.3: a leading zero on either side switches to
        # trailing-zero-stripped string comparison.
        if a_comp.startswith("0") or b_comp.startswith("0"):
            a_stripped, b_stripped = a_comp.rstrip("0"), b_comp.rstrip("0")
            if a_stripped != b_stripped:
                return 1 if a_stripped > b_stripped else -1
        else:
            comp_cmp = _compare_numeric_str(a_comp, b_comp)
            if comp_cmp != 0:
                return comp_cmp
    if len(a_nums) != len(b_nums):
        return 1 if len(a_nums) > len(b_nums) else -1

    # Algorithm 3.4: letter ("" sorts before "a").
    a_letter, b_letter = ma.group("letter") or "", mb.group("letter") or ""
    if a_letter != b_letter:
        return 1 if a_letter > b_letter else -1

    # Algorithms 3.5/3.6: compare full suffix sequence.
    a_suffixes = _parse_suffixes(ma.group("suffixes") or "")
    b_suffixes = _parse_suffixes(mb.group("suffixes") or "")
    for (a_type, a_num), (b_type, b_num) in zip(a_suffixes, b_suffixes, strict=False):
        if a_type != b_type:
            return 1 if _SUFFIX_ORDER[a_type] > _SUFFIX_ORDER[b_type] else -1
        num_cmp = _compare_numeric_str(a_num or "0", b_num or "0")
        if num_cmp != 0:
            return num_cmp
    if len(a_suffixes) != len(b_suffixes):
        if len(a_suffixes) > len(b_suffixes):
            next_type = a_suffixes[len(b_suffixes)][0]
            return 1 if next_type == "p" else -1
        next_type = b_suffixes[len(a_suffixes)][0]
        return -1 if next_type == "p" else 1

    # Algorithm 3.7: revision as unbounded integer.
    return _compare_numeric_str(ma.group("revision") or "0", mb.group("revision") or "0")


def compare_versions(a: str, b: str) -> int:
    ma = GENTOO_VERSION_RE.match(a)
    mb = GENTOO_VERSION_RE.match(b)
    if ma and mb:
        return _compare_pms_matches(ma, mb)

    try:
        va = pkg_version.parse(a)
        vb = pkg_version.parse(b)
        if va > vb:
            return 1
        elif va < vb:
            return -1
        return 0
    except (pkg_version.InvalidVersion, ValueError):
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
