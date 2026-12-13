import pytest

from overlay_tools.core.errors import VersionError
from overlay_tools.core.versions import (
    compare_versions,
    normalize_gentoo_version,
    normalize_upstream_version,
    parse_gentoo_version,
    upstream_to_gentoo,
)


class TestParseGentooVersion:
    def test_simple_version(self):
        v = parse_gentoo_version("1.2.3")
        assert v.base == "1.2.3"
        assert v.letter is None
        assert v.suffix_type is None
        assert v.revision is None

    def test_version_with_letter(self):
        v = parse_gentoo_version("1.2.3a")
        assert v.base == "1.2.3"
        assert v.letter == "a"

    def test_version_with_patch_suffix(self):
        v = parse_gentoo_version("1.2.3_p1")
        assert v.base == "1.2.3"
        assert v.suffix_type == "p"
        assert v.suffix_num == 1

    def test_version_with_pre_suffix(self):
        v = parse_gentoo_version("1.2.3_pre")
        assert v.base == "1.2.3"
        assert v.suffix_type == "pre"
        assert v.suffix_num is None

    def test_version_with_revision(self):
        v = parse_gentoo_version("1.2.3-r2")
        assert v.base == "1.2.3"
        assert v.revision == 2

    def test_complex_version(self):
        v = parse_gentoo_version("0.2025.01.07.08.13_p01")
        assert v.base == "0.2025.01.07.08.13"
        assert v.suffix_type == "p"
        assert v.suffix_num == 1

    def test_invalid_version(self):
        with pytest.raises(VersionError):
            parse_gentoo_version("invalid")

    def test_version_str(self):
        v = parse_gentoo_version("1.2.3_p1-r2")
        assert str(v) == "1.2.3_p1-r2"


class TestNormalizeGentooVersion:
    def test_valid_version_passthrough(self):
        assert normalize_gentoo_version("1.2.3") == "1.2.3"
        assert normalize_gentoo_version("1.2.3_p1") == "1.2.3_p1"

    def test_strips_v_prefix(self):
        assert normalize_gentoo_version("v1.2.3") == "1.2.3"
        assert normalize_gentoo_version("V1.2.3") == "1.2.3"

    def test_stable_suffix_conversion_lenient(self):
        result = normalize_gentoo_version("1.2.3.stable_04", lenient=True)
        assert result == "1.2.3_p04"

    def test_invalid_without_lenient(self):
        with pytest.raises(VersionError):
            normalize_gentoo_version("1.2.3.stable_04")

    def test_lenient_allows_nonstandard(self):
        result = normalize_gentoo_version("1.2.3.stable_04", lenient=True)
        assert "_p" in result


class TestCompareVersions:
    def test_equal_versions(self):
        assert compare_versions("1.2.3", "1.2.3") == 0

    def test_greater_version(self):
        assert compare_versions("1.2.4", "1.2.3") == 1

    def test_lesser_version(self):
        assert compare_versions("1.2.3", "1.2.4") == -1

    def test_patch_suffix_comparison(self):
        assert compare_versions("1.2.3_p2", "1.2.3_p1") == 1
        assert compare_versions("1.2.3_p1", "1.2.3") == 1

    def test_pre_suffix_less_than_release(self):
        assert compare_versions("1.2.3_pre", "1.2.3") == -1

    def test_different_segment_counts(self):
        assert compare_versions("1.2.3.4", "1.2.3") == 1

    def test_equal_after_prefixed_tag_normalization(self):
        assert compare_versions("3.3.1", normalize_upstream_version("ipinfo-3.3.1")) == 0

    def test_invalid_versions_fall_back_to_lexical_order(self):
        assert compare_versions("foo", "bar") == 1
        assert compare_versions("bar", "foo") == -1
        assert compare_versions("foo", "foo") == 0

    def test_revision_compared_as_integer(self):
        # PMS 3.3 Alg. 3.7: -r10 > -r2 (PEP 440 local segments sorted
        # "r10" < "r2" lexicographically).
        assert compare_versions("1.0-r10", "1.0-r2") == 1
        assert compare_versions("1.0-r2", "1.0-r10") == -1
        assert compare_versions("1.0", "1.0-r0") == 0
        assert compare_versions("1.0-r1", "1.0") == 1

    def test_suffix_ordering(self):
        # PMS 3.3: _alpha < _beta < _pre < _rc < (none) < _p.
        assert compare_versions("1.0_pre1", "1.0_alpha1") == 1
        assert compare_versions("1.0_alpha1", "1.0_beta1") == -1
        assert compare_versions("1.0_beta1", "1.0_pre1") == -1
        assert compare_versions("1.0_pre1", "1.0_rc1") == -1
        assert compare_versions("1.0_rc1", "1.0") == -1
        assert compare_versions("1.0", "1.0_p1") == -1
        assert compare_versions("1.0_alpha2", "1.0_alpha1") == 1
        assert compare_versions("1.0_rc", "1.0_rc0") == 0

    def test_letter_compared_before_suffix_and_revision(self):
        assert compare_versions("1.0-r1", "1.0_p1") == -1
        assert compare_versions("1.0_p1", "1.0a") == -1
        assert compare_versions("1.0a", "1.0a-r1") == -1
        assert compare_versions("1.0a-r1", "1.0b") == -1
        assert compare_versions("1.0", "1.0a") == -1

    def test_numeric_components_leading_zero_and_length(self):
        # PMS Alg. 3.2: shorter numeric list sorts first.
        assert compare_versions("1.0", "1.0.0") == -1
        assert compare_versions("1.0.0", "1.0") == 1
        # PMS Alg. 3.3: leading zero -> strip trailing zeros, string compare.
        assert compare_versions("1.010", "1.09") == -1
        assert compare_versions("1.0.2", "1.000.2") == 0
        assert compare_versions("1.9", "1.10") == -1

    def test_multi_suffix_pms_ordering(self):
        # PMS 3.3 Algorithms 3.5/3.6: 1.0_alpha < 1.0_alpha_p2 < 1.0_alpha1_pre1 < 1.0_alpha1 < 1.0
        ordered = [
            "1.0_alpha",
            "1.0_alpha_p2",
            "1.0_alpha1_pre1",
            "1.0_alpha1",
            "1.0_alpha1_p1",
            "1.0",
        ]
        for i, left in enumerate(ordered):
            for right in ordered[i + 1 :]:
                assert compare_versions(left, right) == -1
                assert compare_versions(right, left) == 1
        assert str(parse_gentoo_version("1.0_alpha_p2")) == "1.0_alpha_p2"

    def test_oversized_digit_components_do_not_raise(self):
        big1 = "1" + "0" * 5000
        big2 = "1" + "0" * 4999 + "1"
        assert compare_versions(f"{big1}.1", f"{big2}.1") == -1
        assert compare_versions(f"1.{big1}", f"1.{big2}") == -1
        assert compare_versions(f"1.0-r{big1}", f"1.0-r{big2}") == -1


class TestNormalizeUpstreamVersion:
    def test_strips_v_prefix(self):
        assert normalize_upstream_version("v1.2.3") == "1.2.3"

    def test_strips_release_prefix(self):
        assert normalize_upstream_version("release-1.2.3") == "1.2.3"

    def test_strips_package_prefix_with_dash(self):
        assert normalize_upstream_version("ipinfo-3.3.1") == "3.3.1"

    def test_strips_package_prefix_with_underscore(self):
        assert normalize_upstream_version("cli_1.2.3") == "1.2.3"

    def test_keeps_non_numeric_suffix_tags(self):
        assert normalize_upstream_version("release-candidate") == "candidate"


class TestUpstreamToGentoo:
    def test_strips_v_prefix(self):
        assert upstream_to_gentoo("v1.2.3") == "1.2.3"

    def test_strips_release_prefix(self):
        assert upstream_to_gentoo("release-1.2.3") == "1.2.3"

    def test_converts_stable_suffix(self):
        result = upstream_to_gentoo("1.2.3.stable_04")
        assert result == "1.2.3_p04"

    def test_converts_preview_suffix(self):
        result = upstream_to_gentoo("0.2026.05.06.09.13.preview_00")
        assert result == "0.2026.05.06.09.13_pre00"

    def test_converts_preview_with_v_prefix(self):
        result = upstream_to_gentoo("v0.2026.05.06.09.13.preview_00")
        assert result == "0.2026.05.06.09.13_pre00"

    def test_converts_nightly_suffix(self):
        result = upstream_to_gentoo("0.0.37-nightly.20260830.1227")
        assert result == "0.0.37_pre202608301227"

    def test_converts_nightly_with_v_prefix(self):
        result = upstream_to_gentoo("v0.0.37-nightly.20260830.1227")
        assert result == "0.0.37_pre202608301227"

    def test_nightly_sorts_above_stable_base(self):
        assert compare_versions("0.0.37_pre202608301227", "0.0.36") == 1

    def test_nightly_sorts_below_future_stable(self):
        assert compare_versions("0.0.37_pre202608301227", "0.0.37") == -1

    def test_nightly_sorts_by_date_time(self):
        older = "0.0.37_pre202608301227"
        newer = "0.0.37_pre202608310101"
        assert compare_versions(newer, older) == 1


class TestGentooVersionToPep440:
    def test_alpha(self):
        v = parse_gentoo_version("1.2.3_alpha1")
        assert v.to_pep440() == "1.2.3a1"

    def test_beta(self):
        v = parse_gentoo_version("1.2.3_beta2")
        assert v.to_pep440() == "1.2.3b2"

    def test_rc(self):
        v = parse_gentoo_version("1.2.3_rc1")
        assert v.to_pep440() == "1.2.3rc1"

    def test_pre(self):
        v = parse_gentoo_version("1.2.3_pre")
        assert v.to_pep440() == "1.2.3.dev0"

    def test_patch(self):
        v = parse_gentoo_version("1.2.3_p1")
        assert v.to_pep440() == "1.2.3.post1"

    def test_multi_suffix_rejected(self):
        v = parse_gentoo_version("1.0_alpha_p2")
        with pytest.raises(VersionError):
            v.to_pep440()
