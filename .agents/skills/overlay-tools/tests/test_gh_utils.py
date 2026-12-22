import json
from subprocess import CalledProcessError
from unittest.mock import MagicMock, patch

import pytest

from overlay_tools.core.errors import ExternalToolMissingError
from overlay_tools.core.gh_utils import (
    gh_add_pr_label,
    gh_create_pr,
    gh_edit_pr,
    gh_find_open_update_pr_for_package,
    gh_find_pr_by_head,
    gh_is_available,
    gh_require_available,
)


class TestGhIsAvailable:
    def test_returns_true_when_gh_found(self):
        with patch("shutil.which", return_value="/usr/bin/gh"):
            assert gh_is_available() is True

    def test_returns_false_when_gh_not_found(self):
        with patch("shutil.which", return_value=None):
            assert gh_is_available() is False


class TestGhRequireAvailable:
    def test_raises_when_gh_not_found(self):
        with (
            patch("shutil.which", return_value=None),
            pytest.raises(ExternalToolMissingError) as exc_info,
        ):
            gh_require_available()
        assert "gh" in str(exc_info.value)

    def test_passes_when_gh_found(self):
        with patch("shutil.which", return_value="/usr/bin/gh"):
            gh_require_available()


class TestGhFindPrByHead:
    def test_returns_none_when_no_pr(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(stdout="[]")
            result = gh_find_pr_by_head(tmp_path, head="feature/test")
            assert result is None

    def test_returns_pr_ref_when_pr_exists(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "feature/test",
                        }
                    ]
                )
            )
            result = gh_find_pr_by_head(tmp_path, head="feature/test")
            assert result is not None
            assert result.number == 42
            assert result.state == "OPEN"
            assert result.head_ref == "feature/test"

    def test_handles_empty_response(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(stdout="")
            result = gh_find_pr_by_head(tmp_path, head="feature/test")
            assert result is None


class TestGhFindOpenUpdatePrForPackage:
    def test_returns_none_when_no_prs(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(stdout="[]")
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord"
            )
            assert result is None

    def test_finds_exact_match_branch(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/net-im-goofcord",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        }
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord"
            )
            assert result is not None
            assert result.number == 42
            assert result.head_ref == "update/net-im-goofcord"

    def test_finds_legacy_versioned_branch(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/net-im-goofcord-1-0-1",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        }
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord"
            )
            assert result is not None
            assert result.number == 42
            assert result.head_ref == "update/net-im-goofcord-1-0-1"

    def test_ignores_package_name_prefix_collision(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/dev-util-t3code-bin",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        }
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="dev-util", name="t3code"
            )
            assert result is None

    def test_ignores_digit_prefixed_sibling_package_name(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 44,
                            "url": "https://github.com/owner/repo/pull/44",
                            "state": "OPEN",
                            "headRefName": "update/dev-util-t3code-2fa",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        }
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="dev-util", name="t3code"
            )
            assert result is None

    def test_prefix_collision_does_not_hijack_more_recent_pr(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 43,
                            "url": "https://github.com/owner/repo/pull/43",
                            "state": "OPEN",
                            "headRefName": "update/dev-util-t3code-bin",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-14T12:00:00Z",
                        },
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/dev-util-t3code",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        },
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="dev-util", name="t3code"
            )
            assert result is not None
            assert result.number == 42

    def test_finds_legacy_dotted_version_branch(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/net-im-goofcord-1.2.3",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        }
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord"
            )
            assert result is not None
            assert result.number == 42

    def test_ignores_unrelated_branches(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/media-video-hayase",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        },
                        {
                            "number": 43,
                            "url": "https://github.com/owner/repo/pull/43",
                            "state": "OPEN",
                            "headRefName": "feature/something-else",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T11:00:00Z",
                        },
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord"
            )
            assert result is None

    def test_returns_most_recent_when_multiple(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 40,
                            "url": "https://github.com/owner/repo/pull/40",
                            "state": "OPEN",
                            "headRefName": "update/net-im-goofcord-1-0-0",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-10T12:00:00Z",
                        },
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/net-im-goofcord-1-0-1",
                            "baseRefName": "master",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        },
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord"
            )
            assert result is not None
            assert result.number == 42

    def test_respects_base_filter(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                            "headRefName": "update/net-im-goofcord",
                            "baseRefName": "develop",
                            "updatedAt": "2025-01-13T12:00:00Z",
                        }
                    ]
                )
            )
            result = gh_find_open_update_pr_for_package(
                tmp_path, category="net-im", name="goofcord", base="master"
            )
            assert result is None


class TestGhEditPr:
    def test_edits_title_and_body(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            gh_edit_pr(
                tmp_path,
                number=42,
                title="New Title",
                body="New Body",
            )
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            assert cmd == [
                "gh",
                "pr",
                "edit",
                "42",
                "--title",
                "New Title",
                "--body",
                "New Body",
            ]

    def test_edits_only_title(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            gh_edit_pr(tmp_path, number=42, title="New Title")
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            assert cmd == ["gh", "pr", "edit", "42", "--title", "New Title"]

    def test_edits_only_body(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            gh_edit_pr(tmp_path, number=42, body="New Body")
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            assert cmd == ["gh", "pr", "edit", "42", "--body", "New Body"]

    def test_noop_when_nothing_to_edit(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            gh_edit_pr(tmp_path, number=42)
            mock_run.assert_not_called()

    def test_falls_back_to_rest_api_when_pr_edit_fails(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.side_effect = [
                CalledProcessError(1, ["gh", "pr", "edit", "42"]),
                MagicMock(returncode=0),
            ]

            gh_edit_pr(
                tmp_path,
                number=42,
                title="New Title",
                body="New Body",
            )

            api_cmd = mock_run.call_args_list[1][0][0]
            assert api_cmd == [
                "gh",
                "api",
                "-X",
                "PATCH",
                "repos/:owner/:repo/pulls/42",
                "-f",
                "title=New Title",
                "-f",
                "body=New Body",
            ]


def test_add_pr_label_appends_via_rest(tmp_path):
    with (
        patch("shutil.which", return_value="/usr/bin/gh"),
        patch("overlay_tools.core.gh_utils.run") as mock_run,
    ):
        gh_add_pr_label(tmp_path, number=42, label="Meta: Package Update")

    assert mock_run.call_args[0][0] == [
        "gh",
        "api",
        "repos/:owner/:repo/issues/42/labels",
        "-f",
        "labels[]=Meta: Package Update",
    ]


class TestGhCreatePr:
    def test_creates_pr_successfully(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.side_effect = [
                MagicMock(stdout="https://github.com/owner/repo/pull/42\n"),
                MagicMock(
                    stdout=json.dumps(
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "OPEN",
                        }
                    )
                ),
            ]

            result = gh_create_pr(
                tmp_path,
                title="Test PR",
                body="Test body",
                head="feature/test",
                base="main",
            )

            assert result.number == 42
            assert result.url == "https://github.com/owner/repo/pull/42"

    def test_creates_draft_pr(self, tmp_path):
        with (
            patch("shutil.which", return_value="/usr/bin/gh"),
            patch("overlay_tools.core.gh_utils.run") as mock_run,
        ):
            mock_run.side_effect = [
                MagicMock(stdout="https://github.com/owner/repo/pull/42\n"),
                MagicMock(
                    stdout=json.dumps(
                        {
                            "number": 42,
                            "url": "https://github.com/owner/repo/pull/42",
                            "state": "DRAFT",
                        }
                    )
                ),
            ]

            result = gh_create_pr(
                tmp_path,
                title="Test PR",
                body="Test body",
                head="feature/test",
                base="main",
                draft=True,
            )

            assert result.number == 42
            assert result.url == "https://github.com/owner/repo/pull/42"
            assert result.state == "DRAFT"

            create_call = mock_run.call_args_list[0]
            cmd = create_call[0][0]
            assert "--draft" in cmd
