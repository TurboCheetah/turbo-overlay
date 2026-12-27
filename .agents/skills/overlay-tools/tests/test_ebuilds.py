from pathlib import Path

import pytest

from overlay_tools.core.ebuilds import (
    EbuildName,
    parse_ebuild_filename,
    read_ebuild_vars,
    select_latest_ebuild,
    update_ebuild_var,
)
from overlay_tools.core.errors import EbuildParseError


class TestParseEbuildFilename:
    @pytest.mark.parametrize(
        "filename, name, version",
        [
            ("foo-1.2.3.ebuild", "foo", "1.2.3"),
            ("foo-bar-1.2.3.ebuild", "foo-bar", "1.2.3"),
            ("pkg-1.2.3_p1.ebuild", "pkg", "1.2.3_p1"),
            ("pkg-1.2.3-r1.ebuild", "pkg", "1.2.3-r1"),
            ("hayase-bin-6.4.48.ebuild", "hayase-bin", "6.4.48"),
        ],
    )
    def test_parse_name_and_version(self, filename, name, version):
        result = parse_ebuild_filename(Path(filename))
        assert result.pn == name
        assert result.pv == version

    def test_invalid_filename(self):
        with pytest.raises(EbuildParseError):
            parse_ebuild_filename(Path("not-an-ebuild.txt"))

    def test_no_version(self):
        with pytest.raises(EbuildParseError):
            parse_ebuild_filename(Path("pkg.ebuild"))


class TestReadEbuildVars:
    def test_read_simple_vars(self, tmp_path: Path):
        path = tmp_path / "pkg.ebuild"
        path.write_text(
            "EAPI=8\n"
            'DESCRIPTION="A test package"\n'
            "HOMEPAGE='https://example.com'\n"
            'MY_PV="1.2.3"\n'
        )

        result = read_ebuild_vars(path)
        assert result["EAPI"] == "8"
        assert result["DESCRIPTION"] == "A test package"
        assert result["HOMEPAGE"] == "https://example.com"
        assert result["MY_PV"] == "1.2.3"

    def test_read_specific_keys(self, tmp_path: Path):
        path = tmp_path / "pkg.ebuild"
        path.write_text('EAPI=8\nDESCRIPTION="A test package"\nHOMEPAGE="https://example.com"\n')

        result = read_ebuild_vars(path, {"HOMEPAGE"})
        assert "HOMEPAGE" in result
        assert "DESCRIPTION" not in result


class TestUpdateEbuildVar:
    def test_update_existing_var(self, tmp_path: Path):
        path = tmp_path / "pkg.ebuild"
        path.write_text('EAPI=8\nMY_PV="1.2.3"\nDESCRIPTION="Test"\n')

        result = update_ebuild_var(path, "MY_PV", "2.0.0")
        assert result is True

        content = path.read_text()
        assert 'MY_PV="2.0.0"' in content
        assert "EAPI=8" in content

    def test_update_value_with_backreferences_is_not_interpreted(self, tmp_path: Path):
        path = tmp_path / "pkg.ebuild"
        path.write_text('MY_PV="0.1"\nDESCRIPTION="Test"\n')

        # Intentionally omit quotes, spaces, and '$' so this specifically guards
        # the callable-replacement fix (not just the old needs_quote branch).
        result = update_ebuild_var(path, "MY_PV", r"1.0\1\g<1>\n")

        assert result is True
        content = path.read_text()
        assert content == 'MY_PV="1.0\\\\1\\\\g<1>\\\\n"\nDESCRIPTION="Test"\n'
        assert read_ebuild_vars(path, {"MY_PV"})["MY_PV"] == r"1.0\1\g<1>\n"

    def test_update_value_escapes_shell_metacharacters(self, tmp_path: Path):
        path = tmp_path / "pkg.ebuild"
        path.write_text('MY_PV="0.1"\nDESCRIPTION="Test"\n')

        value = '1.0 "$(id)" `whoami`'
        result = update_ebuild_var(path, "MY_PV", value)

        assert result is True
        content = path.read_text()
        assert content == 'MY_PV="1.0 \\"\\$(id)\\" \\`whoami\\`"\nDESCRIPTION="Test"\n'
        assert read_ebuild_vars(path, {"MY_PV"})["MY_PV"] == value

    def test_update_nonexistent_var(self, tmp_path: Path):
        path = tmp_path / "pkg.ebuild"
        path.write_text('EAPI=8\nDESCRIPTION="Test"\n')

        result = update_ebuild_var(path, "MY_PV", "2.0.0")
        assert result is False


class TestSelectLatestEbuild:
    def test_select_latest(self):
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "2.0.0", Path("pkg-2.0.0.ebuild")),
            EbuildName("pkg", "1.5.0", Path("pkg-1.5.0.ebuild")),
        ]
        result = select_latest_ebuild(ebuilds)
        assert result is not None
        assert result.pv == "2.0.0"

    def test_excludes_live_by_default(self):
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "9999", Path("pkg-9999.ebuild")),
        ]
        result = select_latest_ebuild(ebuilds)
        assert result is not None
        assert result.pv == "1.0.0"

    def test_includes_live_when_requested(self):
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "9999", Path("pkg-9999.ebuild")),
        ]
        result = select_latest_ebuild(ebuilds, exclude_live=False)
        assert result is not None
        assert result.pv == "9999"

    def test_empty_list(self):
        result = select_latest_ebuild([])
        assert result is None

    def test_only_live_excluded(self):
        ebuilds = [
            EbuildName("pkg", "9999", Path("pkg-9999.ebuild")),
        ]
        result = select_latest_ebuild(ebuilds)
        assert result is None
