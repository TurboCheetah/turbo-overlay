import argparse
import json
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess, run
from typing import Any

import pytest

from overlay_tools.cli.update_ebuild import (
    AppliedChanges,
    RefreshedArtifacts,
    UpdateContext,
    build_update_plan,
    collect_paths_to_stage,
    commit_changes,
    commit_message_for_applied_changes,
    create_or_update_pr,
    discard_partial_pr_changes,
    main,
    prepare_pr_branch,
    render_dry_run,
    should_commit,
    update_manifest_and_cache,
)
from overlay_tools.core.ebuilds import EbuildName
from overlay_tools.core.errors import ExternalToolMissingError
from overlay_tools.core.gh_utils import PullRequestRef
from overlay_tools.core.git_utils import git_staged_paths
from overlay_tools.core.logging import Logger
from overlay_tools.core.overlay import (
    metadata_cache_path,
    read_repo_name,
    select_ebuild_to_drop,
    select_ebuilds_to_drop,
)


class TestReadRepoName:
    def test_reads_profiles_repo_name(self, tmp_path: Path):
        profiles = tmp_path / "profiles"
        profiles.mkdir()
        (profiles / "repo_name").write_text("turbo-overlay\n", encoding="utf-8")

        assert read_repo_name(tmp_path) == "turbo-overlay"

    def test_returns_none_when_repo_name_missing(self, tmp_path: Path):
        assert read_repo_name(tmp_path) is None


class TestMetadataCachePath:
    def test_builds_expected_path(self, tmp_path: Path):
        path = metadata_cache_path(tmp_path, "media-video", "hayase-bin", "6.4.56")

        assert path == tmp_path / "metadata" / "md5-cache" / "media-video" / "hayase-bin-6.4.56"


class TestRetentionPolicy:
    def test_keeps_all_versions_when_fewer_than_three_non_live(self, monkeypatch):
        monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "1.1.0", Path("pkg-1.1.0.ebuild")),
        ]

        assert select_ebuild_to_drop(ebuilds) is None

    def test_drops_oldest_when_three_non_live_versions_exist(self, monkeypatch):
        monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "1.1.0", Path("pkg-1.1.0.ebuild")),
            EbuildName("pkg", "1.2.0", Path("pkg-1.2.0.ebuild")),
        ]

        dropped = select_ebuild_to_drop(ebuilds)

        assert dropped is not None
        assert dropped.pv == "1.0.0"

    def test_drops_enough_old_versions_to_keep_three_after_add(self, monkeypatch):
        monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "1.1.0", Path("pkg-1.1.0.ebuild")),
            EbuildName("pkg", "1.2.0", Path("pkg-1.2.0.ebuild")),
            EbuildName("pkg", "1.3.0", Path("pkg-1.3.0.ebuild")),
        ]

        dropped = select_ebuilds_to_drop(ebuilds)

        assert [ebuild.pv for ebuild in dropped] == ["1.0.0", "1.1.0"]

    def test_env_var_overrides_retention_count(self, monkeypatch):
        monkeypatch.setenv("OVERLAY_TOOLS_KEEP_VERSIONS", "4")
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "1.1.0", Path("pkg-1.1.0.ebuild")),
            EbuildName("pkg", "1.2.0", Path("pkg-1.2.0.ebuild")),
        ]

        assert select_ebuild_to_drop(ebuilds) is None

    def test_rejects_invalid_retention_env_var(self, monkeypatch):
        monkeypatch.setenv("OVERLAY_TOOLS_KEEP_VERSIONS", "0")
        ebuilds = [EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild"))]

        with pytest.raises(ValueError, match="OVERLAY_TOOLS_KEEP_VERSIONS"):
            select_ebuild_to_drop(ebuilds)

    def test_ignores_live_ebuild_for_drop_threshold(self, monkeypatch):
        monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
        ebuilds = [
            EbuildName("pkg", "1.0.0", Path("pkg-1.0.0.ebuild")),
            EbuildName("pkg", "1.1.0", Path("pkg-1.1.0.ebuild")),
            EbuildName("pkg", "9999", Path("pkg-9999.ebuild")),
        ]

        assert select_ebuild_to_drop(ebuilds) is None


class TestBuildUpdatePlan:
    def test_commit_message_and_drop_selection_follow_policy(self, tmp_path: Path):
        context = UpdateContext(
            category="media-video",
            name="hayase-bin",
            pkg_path=tmp_path,
            repo_root=tmp_path,
            is_git=False,
            latest=EbuildName("hayase-bin", "6.4.56", tmp_path / "hayase-bin-6.4.56.ebuild"),
            ebuilds=[
                EbuildName("hayase-bin", "6.4.53", tmp_path / "hayase-bin-6.4.53.ebuild"),
                EbuildName("hayase-bin", "6.4.54", tmp_path / "hayase-bin-6.4.54.ebuild"),
                EbuildName("hayase-bin", "6.4.55", tmp_path / "hayase-bin-6.4.55.ebuild"),
                EbuildName("hayase-bin", "6.4.56", tmp_path / "hayase-bin-6.4.56.ebuild"),
            ],
            base_branch="master",
            feature_branch="update/media-video-hayase-bin",
            original_branch=None,
        )

        plan = build_update_plan(context, "6.4.57", keep_old=False)

        assert plan.drop_ebuild is not None
        assert [ebuild.pv for ebuild in plan.drop_ebuilds] == ["6.4.53", "6.4.54"]
        assert plan.commit_message == "media-video/hayase-bin: add 6.4.57, drop 6.4.53, 6.4.54"

    def test_keep_old_disables_drop(self, tmp_path: Path):
        context = UpdateContext(
            category="media-video",
            name="hayase-bin",
            pkg_path=tmp_path,
            repo_root=tmp_path,
            is_git=False,
            latest=EbuildName("hayase-bin", "6.4.56", tmp_path / "hayase-bin-6.4.56.ebuild"),
            ebuilds=[
                EbuildName("hayase-bin", "6.4.53", tmp_path / "hayase-bin-6.4.53.ebuild"),
                EbuildName("hayase-bin", "6.4.54", tmp_path / "hayase-bin-6.4.54.ebuild"),
                EbuildName("hayase-bin", "6.4.55", tmp_path / "hayase-bin-6.4.55.ebuild"),
                EbuildName("hayase-bin", "6.4.56", tmp_path / "hayase-bin-6.4.56.ebuild"),
            ],
            base_branch="master",
            feature_branch="update/media-video-hayase-bin",
            original_branch=None,
        )

        plan = build_update_plan(context, "6.4.57", keep_old=True)

        assert plan.drop_ebuild is None
        assert plan.commit_message == "media-video/hayase-bin: add 6.4.57"

    def test_commit_message_uses_actual_deleted_paths(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        applied_changes = AppliedChanges(
            deleted_ebuild_paths=(plan.drop_ebuilds[0].path,),
            deleted_cache_paths=(),
        )

        assert (
            commit_message_for_applied_changes(plan, applied_changes)
            == "dev-util/t3code-bin: add 0.0.11, drop 0.0.4"
        )

    def test_commit_message_skips_drop_when_no_deleted_paths(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)

        assert (
            commit_message_for_applied_changes(
                plan, AppliedChanges(deleted_ebuild_paths=(), deleted_cache_paths=())
            )
            == "dev-util/t3code-bin: add 0.0.11"
        )


def make_context(tmp_path: Path) -> UpdateContext:
    pkg_path = tmp_path / "dev-util" / "t3code-bin"
    pkg_path.mkdir(parents=True)

    return UpdateContext(
        category="dev-util",
        name="t3code-bin",
        pkg_path=pkg_path,
        repo_root=tmp_path,
        is_git=True,
        latest=EbuildName("t3code-bin", "0.0.9", pkg_path / "t3code-bin-0.0.9.ebuild"),
        ebuilds=[
            EbuildName("t3code-bin", "0.0.4", pkg_path / "t3code-bin-0.0.4.ebuild"),
            EbuildName("t3code-bin", "0.0.7", pkg_path / "t3code-bin-0.0.7.ebuild"),
            EbuildName("t3code-bin", "0.0.8", pkg_path / "t3code-bin-0.0.8.ebuild"),
            EbuildName("t3code-bin", "0.0.9", pkg_path / "t3code-bin-0.0.9.ebuild"),
        ],
        base_branch="master",
        feature_branch="update/dev-util-t3code-bin",
        original_branch="master",
    )


@pytest.mark.parametrize("label_fails", [False, True])
def test_new_pr_is_labeled_and_label_failure_is_not_fatal(
    monkeypatch, tmp_path: Path, capsys, label_fails
):
    labeled: list[tuple[int, str]] = []

    def add_label(repo_root: Path, *, number: int, label: str) -> None:
        labeled.append((number, label))
        if label_fails:
            raise CalledProcessError(1, ["gh", "api"])

    gh = "overlay_tools.core.gh_utils"
    monkeypatch.setattr(f"{gh}.gh_require_available", lambda: None)
    monkeypatch.setattr(
        f"{gh}.gh_create_pr", lambda *args, **kwargs: PullRequestRef(42, "https://pr", "OPEN")
    )
    monkeypatch.setattr(f"{gh}.gh_add_pr_label", add_label)
    monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_push", lambda *args, **kwargs: None)

    result = create_or_update_pr(
        Logger(verbose=True, quiet=False),
        argparse.Namespace(my_pv=None, upstream_url=None, draft=False),
        build_update_plan(make_context(tmp_path), "1.2.4", keep_old=False),
        feature_branch="update/test",
        existing_pr_ref=None,
    )

    assert result == 0
    assert labeled == [(42, "Meta: Package Update")]
    assert ("Could not add label" in capsys.readouterr().err) is label_fails


def make_pr_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Create a real git repo on master with cat/pkg 1.0.0-1.2.0 committed."""
    checkout = tmp_path / "overlay"
    checkout.mkdir()
    pkg = checkout / "cat" / "pkg"
    cache = checkout / "metadata" / "md5-cache" / "cat"
    pkg.mkdir(parents=True)
    cache.mkdir(parents=True)
    (checkout / "profiles").mkdir()
    (checkout / "profiles" / "repo_name").write_text("test-overlay\n", encoding="utf-8")

    def git(*args: str) -> str:
        return run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-b", "master")
    git("config", "user.name", "Overlay Test")
    git("config", "user.email", "test@example.com")
    for version in ("1.0.0", "1.1.0", "1.2.0"):
        (pkg / f"pkg-{version}.ebuild").write_text("EAPI=8\n", encoding="utf-8")
        (cache / f"pkg-{version}").write_text("metadata\n", encoding="utf-8")
    (pkg / "Manifest").write_text("original\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Base versions")
    return checkout, pkg


class TestCommitFlowHelpers:
    def test_commit_changes_commits_when_staged_changes_exist(self, monkeypatch, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        calls: list[tuple[str, object]] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def info(self, message: str, **_kwargs: Any) -> None:
                calls.append(("info", message))

            def success(self, message: str, **_kwargs: Any) -> None:
                calls.append(("success", message))

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_add",
            lambda paths, repo_root: calls.append(("add", paths)),
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_staged_paths",
            lambda repo_root, paths: paths,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_commit",
            lambda message, repo_root, paths: calls.append(("commit", message)),
        )

        commit_changes(Log(), plan, [plan.new_path])

        assert ("commit", plan.commit_message) in calls
        assert ("success", f"Committed: {plan.commit_message}") in calls

    def test_commit_changes_treats_noop_as_success(self, monkeypatch, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        messages: list[str] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def info(self, message: str, **_kwargs: Any) -> None:
                messages.append(message)

            def success(self, message: str, **_kwargs: Any) -> None:
                pass

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_add", lambda paths, repo_root: None
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_staged_paths",
            lambda repo_root, paths: [],
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_commit",
            lambda message, repo_root, paths: (_ for _ in ()).throw(
                AssertionError("should not commit")
            ),
        )

        commit_changes(Log(), plan, [plan.new_path])

        assert messages == ["No changes to commit; branch already contains this update"]

    def test_prepare_pr_branch_rejects_dirty_worktree(self, monkeypatch, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_has_changes", lambda repo_root: True
        )

        with pytest.raises(RuntimeError, match="Working tree has uncommitted changes"):
            prepare_pr_branch(Log(), plan)

    def test_prepare_pr_branch_uses_fetched_base_for_stale_remote_branch(
        self, monkeypatch, tmp_path: Path
    ):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        calls: list[tuple[str, str, str | None]] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                calls.append((label, message, None))

            def warning(self, message: str, **_kwargs: Any) -> None:
                pass

            def info(self, message: str, **_kwargs: Any) -> None:
                pass

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_has_changes", lambda repo_root: False
        )
        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda repo_root, category, name, base: None,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_branch_exists",
            lambda branch, repo_root, remote=False: remote,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_fetch_branch",
            lambda repo_root, branch: calls.append(("fetch", branch, None)) or True,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_checkout_branch",
            lambda branch, repo_root, create=False, start_point=None, track_remote=False: (
                calls.append(("checkout", branch, start_point))
            ),
        )

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run",
            lambda cmd, cwd, **kwargs: CompletedProcess(cmd, 0, stdout="fetched-base\n"),
        )
        feature_branch, existing_pr, pr_head = prepare_pr_branch(Log(), plan)

        assert feature_branch == context.feature_branch
        assert existing_pr is None
        assert pr_head == "fetched-base"
        assert ("fetch", context.base_branch, None) in calls
        assert not any(call[0] == "checkout" for call in calls)

    def test_prepare_pr_branch_aborts_when_base_fetch_fails(self, monkeypatch, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        calls: list[tuple[str, str, str | None]] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                calls.append((label, message, None))

            def warning(self, message: str, **_kwargs: Any) -> None:
                pass

            def info(self, message: str, **_kwargs: Any) -> None:
                pass

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_has_changes", lambda repo_root: False
        )
        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda repo_root, category, name, base: None,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_branch_exists",
            lambda branch, repo_root, remote=False: remote,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_fetch_branch",
            lambda repo_root, branch: calls.append(("fetch", branch, None)) and False,
        )

        with pytest.raises(
            RuntimeError,
            match=f"Failed to fetch origin/{context.base_branch}.*{context.feature_branch}",
        ):
            prepare_pr_branch(Log(), plan)

        assert ("fetch", context.base_branch, None) in calls

    def test_prepare_pr_branch_reuses_remote_branch_with_open_pr(self, monkeypatch, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        calls: list[tuple[str, str]] = []
        pr_ref = PullRequestRef(
            number=42,
            url="https://github.com/example/repo/pull/42",
            state="OPEN",
            head_ref=context.feature_branch,
        )

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                calls.append((label, message))

            def warning(self, message: str, **_kwargs: Any) -> None:
                pass

            def info(self, message: str, **_kwargs: Any) -> None:
                pass

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_has_changes", lambda repo_root: False
        )
        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda repo_root, category, name, base: pr_ref,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_branch_exists",
            lambda branch, repo_root, remote=False: remote,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_fetch_branch",
            lambda repo_root, branch: calls.append(("fetch", branch)) or True,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_checkout_branch",
            lambda branch, repo_root, create=False, start_point=None, track_remote=False: (
                calls.append(("checkout", branch))
            ),
        )

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run",
            lambda cmd, cwd: CompletedProcess(cmd, 0, stdout="fetched-head\n"),
        )
        feature_branch, existing_pr, pr_head = prepare_pr_branch(Log(), plan)

        assert feature_branch == context.feature_branch
        assert existing_pr == pr_ref
        assert pr_head == "fetched-head"
        assert ("fetch", context.feature_branch) in calls
        assert not any(call[0] == "checkout" for call in calls)

    def test_collect_paths_to_stage_skips_missing_deleted_cache(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        manifest_path = context.pkg_path / "Manifest"
        manifest_path.write_text("", encoding="utf-8")
        plan.new_path.write_text("", encoding="utf-8")

        paths = collect_paths_to_stage(
            plan,
            AppliedChanges(
                deleted_ebuild_paths=tuple(ebuild.path for ebuild in plan.drop_ebuilds),
                deleted_cache_paths=(),
            ),
            RefreshedArtifacts(paths=(manifest_path,)),
        )

        assert paths == [
            plan.new_path,
            manifest_path,
            *(ebuild.path for ebuild in plan.drop_ebuilds),
        ]
        assert plan.drop_cache_path not in paths

    def test_collect_paths_to_stage_includes_deleted_cache_when_removed(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        manifest_path = context.pkg_path / "Manifest"
        manifest_path.write_text("", encoding="utf-8")
        plan.new_path.write_text("", encoding="utf-8")
        plan.new_cache_path.parent.mkdir(parents=True, exist_ok=True)
        plan.new_cache_path.write_text("", encoding="utf-8")

        paths = collect_paths_to_stage(
            plan,
            AppliedChanges(
                deleted_ebuild_paths=tuple(ebuild.path for ebuild in plan.drop_ebuilds),
                deleted_cache_paths=plan.drop_cache_paths,
            ),
            RefreshedArtifacts(paths=(manifest_path, plan.new_cache_path)),
        )

        assert paths == [
            plan.new_path,
            manifest_path,
            plan.new_cache_path,
            *(ebuild.path for ebuild in plan.drop_ebuilds),
            *plan.drop_cache_paths,
        ]

    def test_collect_paths_to_stage_includes_package_cache_siblings(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        manifest_path = context.pkg_path / "Manifest"
        plan.new_path.write_text("", encoding="utf-8")
        plan.new_cache_path.parent.mkdir(parents=True, exist_ok=True)
        plan.new_cache_path.write_text("", encoding="utf-8")
        old_cache_path = plan.new_cache_path.parent / "t3code-bin-0.0.9"
        old_cache_path.write_text("", encoding="utf-8")

        paths = collect_paths_to_stage(
            plan,
            AppliedChanges(deleted_ebuild_paths=(), deleted_cache_paths=()),
            RefreshedArtifacts(paths=(manifest_path, plan.new_cache_path)),
        )

        assert paths == [
            plan.new_path,
            manifest_path,
            plan.new_cache_path,
            old_cache_path,
        ]

    def test_collect_paths_to_stage_skips_prefix_collision_cache(self, tmp_path: Path):
        pkg_path = tmp_path / "dev-util" / "t3code"
        pkg_path.mkdir(parents=True)
        context = UpdateContext(
            category="dev-util",
            name="t3code",
            pkg_path=pkg_path,
            repo_root=tmp_path,
            is_git=True,
            latest=EbuildName("t3code", "1.0.0", pkg_path / "t3code-1.0.0.ebuild"),
            ebuilds=[EbuildName("t3code", "1.0.0", pkg_path / "t3code-1.0.0.ebuild")],
            base_branch="master",
            feature_branch="update/dev-util-t3code",
            original_branch="master",
        )
        plan = build_update_plan(context, "1.1.0", keep_old=False)
        manifest_path = pkg_path / "Manifest"
        plan.new_cache_path.parent.mkdir(parents=True, exist_ok=True)
        plan.new_cache_path.write_text("", encoding="utf-8")
        own_cache = plan.new_cache_path.parent / "t3code-0.9.0"
        own_cache.write_text("", encoding="utf-8")
        sibling_cache = plan.new_cache_path.parent / "t3code-bin-1.0.0"
        sibling_cache.write_text("", encoding="utf-8")
        (plan.new_cache_path.parent / "t3code-notes").write_text("", encoding="utf-8")

        paths = collect_paths_to_stage(
            plan,
            AppliedChanges(deleted_ebuild_paths=(), deleted_cache_paths=()),
            RefreshedArtifacts(paths=(manifest_path, plan.new_cache_path)),
        )

        assert paths == [plan.new_path, manifest_path, plan.new_cache_path, own_cache]
        assert sibling_cache not in paths

    def test_collect_paths_to_stage_skips_stale_manifest_and_cache(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        manifest_path = context.pkg_path / "Manifest"
        manifest_path.write_text("stale", encoding="utf-8")
        plan.new_path.write_text("", encoding="utf-8")
        plan.new_cache_path.parent.mkdir(parents=True, exist_ok=True)
        plan.new_cache_path.write_text("stale", encoding="utf-8")

        paths = collect_paths_to_stage(
            plan,
            AppliedChanges(
                deleted_ebuild_paths=tuple(ebuild.path for ebuild in plan.drop_ebuilds),
                deleted_cache_paths=(),
            ),
            RefreshedArtifacts(paths=()),
        )

        assert paths == [
            plan.new_path,
            *(ebuild.path for ebuild in plan.drop_ebuilds),
        ]
        assert manifest_path not in paths
        assert plan.new_cache_path not in paths

    def test_should_commit_returns_true_for_yes_flag(self, monkeypatch):
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        class StubLog(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def info(self, message: str, **_kwargs: Any) -> None:
                pass

        assert should_commit(
            log=StubLog(),
            args=argparse.Namespace(yes=True, pr=False),
        )

    def test_should_commit_skips_noninteractive_without_yes(self, monkeypatch):
        messages: list[str] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def info(self, message: str, **_kwargs: Any) -> None:
                messages.append(message)

        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        assert not should_commit(
            log=Log(),
            args=argparse.Namespace(yes=False, pr=False),
        )
        assert messages == ["Non-interactive mode detected, skipping commit (use -y to commit)"]

    def test_update_manifest_and_cache_requires_manifest_output(self, monkeypatch, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        plan.new_path.write_text("", encoding="utf-8")

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                pass

            def success(self, message: str, **_kwargs: Any) -> None:
                pass

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_ebuild_manifest",
            lambda path: None,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update",
            lambda repo_root, repo_name, atom: plan.new_cache_path.parent.mkdir(
                parents=True, exist_ok=True
            ),
        )
        plan.new_cache_path.parent.mkdir(parents=True, exist_ok=True)
        plan.new_cache_path.write_text("", encoding="utf-8")

        with pytest.raises(RuntimeError, match=r"Manifest update failed .*did not create Manifest"):
            update_manifest_and_cache(
                Log(),
                argparse.Namespace(skip_manifest=False, skip_git=False),
                plan,
            )

    def test_update_manifest_and_cache_skips_unwritable_cache(self, monkeypatch, tmp_path: Path):
        (tmp_path / "profiles").mkdir()
        (tmp_path / "profiles" / "repo_name").write_text("turbo-overlay\n", encoding="utf-8")

        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        plan.new_path.write_text("", encoding="utf-8")

        warnings: list[str] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                pass

            def success(self, message: str, **_kwargs: Any) -> None:
                pass

            def warning(self, message: str, **_kwargs: Any) -> None:
                warnings.append(message)

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_ebuild_manifest",
            lambda path: (path.parent / "Manifest").write_text("", encoding="utf-8"),
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update",
            lambda repo_root, repo_name, atom: (_ for _ in ()).throw(
                CalledProcessError(
                    returncode=1,
                    cmd=["egencache", "--repo", repo_name, "--update", atom],
                    output="Permission denied",
                    stderr="Permission denied",
                )
            ),
        )

        refreshed = update_manifest_and_cache(
            Log(),
            argparse.Namespace(skip_manifest=False, skip_git=False),
            plan,
        )

        assert refreshed.paths == (context.pkg_path / "Manifest",)
        assert warnings == [
            (
                "metadata/md5-cache update skipped for "
                f"{context.category}/{context.name}: "
                "Command '['egencache', '--repo', 'turbo-overlay', "
                f"'--update', '{context.category}/{context.name}']' returned non-zero "
                "exit status 1. | Permission denied"
            )
        ]

    def test_update_manifest_and_cache_surfaces_non_permission_cache_failure(
        self, monkeypatch, tmp_path: Path
    ):
        (tmp_path / "profiles").mkdir()
        (tmp_path / "profiles" / "repo_name").write_text("turbo-overlay\n", encoding="utf-8")

        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        plan.new_path.write_text("", encoding="utf-8")

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                pass

            def success(self, message: str, **_kwargs: Any) -> None:
                pass

            def warning(self, message: str, **_kwargs: Any) -> None:
                pass

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_ebuild_manifest",
            lambda path: (path.parent / "Manifest").write_text("", encoding="utf-8"),
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update",
            lambda repo_root, repo_name, atom: (_ for _ in ()).throw(
                CalledProcessError(
                    returncode=1,
                    cmd=["egencache", "--repo", repo_name, "--update", atom],
                    output="unexpected parse failure",
                    stderr="unexpected parse failure",
                )
            ),
        )

        with pytest.raises(
            RuntimeError,
            match=r"metadata/md5-cache update failed for .*unexpected parse failure",
        ):
            update_manifest_and_cache(
                Log(),
                argparse.Namespace(skip_manifest=False, skip_git=False),
                plan,
            )

    def test_render_dry_run_skips_missing_cache_removal_preview(self, tmp_path: Path):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        messages: list[tuple[str, str]] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

            def step(self, label: str, message: str, **_kwargs: Any) -> None:
                messages.append((label, message))

            def success(self, message: str, **_kwargs: Any) -> None:
                pass

            def warning(self, message: str, **_kwargs: Any) -> None:
                pass

        result = render_dry_run(
            Log(),
            argparse.Namespace(my_pv=None, skip_manifest=False, pr=False, skip_git=False),
            plan,
        )

        assert result == 0
        assert (
            "cache-rm",
            str(plan.drop_cache_path.relative_to(plan.context.repo_root)),
        ) not in messages


@pytest.mark.parametrize("gh_available", [True, False])
def test_no_pr_preserves_unpublished_branch(monkeypatch, tmp_path: Path, capsys, gh_available):
    checkout, pkg = make_pr_repo(tmp_path)
    branch = "update/cat-pkg"

    def git(*args: str) -> str:
        return run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    def require_gh() -> None:
        if not gh_available:
            raise ExternalToolMissingError("gh")

    monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", require_gh)
    monkeypatch.setattr(
        "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "overlay_tools.core.gh_utils.run", lambda *a, **kw: CompletedProcess([], 0, stdout="")
    )
    remote = tmp_path / "origin.git"
    git("clone", "--bare", ".", str(remote))
    git("remote", "add", "origin", str(remote))
    git("checkout", "-b", branch)
    git("commit", "--allow-empty", "-m", "Unpublished work")
    tip = git("rev-parse", "HEAD")
    git("checkout", "master")

    # Even a version that would be skipped must not reset the local branch.
    result = main(["--pr", "-v", "1.2.0", str(pkg)])
    assert git("rev-parse", branch) == tip
    assert result == 1
    assert "unpublished local commits" in capsys.readouterr().err
    assert git("branch", "--show-current") == "master"
    assert git("status", "--porcelain") == ""


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("tag", [False, True])
def test_remote_divergence_stops_before_writing(monkeypatch, tmp_path: Path, capsys, local, tag):
    checkout, pkg = make_pr_repo(tmp_path)
    branch = "update/cat-pkg"

    def git(*args: str) -> str:
        return run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    remote = tmp_path / "origin.git"
    git("clone", "--bare", ".", str(remote))
    git("remote", "add", "origin", str(remote))
    if local:
        git("branch", branch)
    if tag:
        git("tag", branch)
        git("push", "origin", f"refs/tags/{branch}")
    git("checkout", "-b", "other")
    git("commit", "--allow-empty", "-m", "Remote-only work")
    git("push", "origin", f"HEAD:refs/heads/{branch}")
    git("checkout", "master")
    monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
    monkeypatch.setattr(
        "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "overlay_tools.cli.update_ebuild.run_ebuild_manifest",
        lambda path: pytest.fail("wrote files"),
    )
    monkeypatch.setattr("overlay_tools.core.gh_utils.gh_last_merged_head", lambda *a, **kw: None)
    for flags in (["--dry-run"], []):
        assert main(["--pr", "-v", "1.3.0", str(pkg), *flags]) == 1
        assert f"origin/{branch}" in capsys.readouterr().err
    assert git("branch", "--show-current") == "master"
    assert git("status", "--porcelain") == ""
    assert git("branch", "--list", branch) == (branch if local else "")
    assert git("rev-parse", f"origin/{branch}") == git("rev-parse", "other")


@pytest.mark.parametrize(
    "obstacle", [None, "unpublished", "occupied", "remote", "retry", "advanced", "retained"]
)
def test_next_update_after_squash_merge(monkeypatch, tmp_path: Path, capsys, obstacle):
    checkout, pkg = make_pr_repo(tmp_path)
    branch = "update/cat-pkg"

    def git(*args: str) -> str:
        return run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    remote = tmp_path / "origin.git"
    git("clone", "--bare", ".", str(remote))
    git("remote", "add", "origin", str(remote))
    git("checkout", "-b", branch)
    (pkg / "pkg-1.3.0.ebuild").write_text("EAPI=8\n")
    git("add", ".")
    git("commit", "-m", "Update to 1.3.0")
    git("push", "origin", branch)
    published = git("rev-parse", "HEAD")
    git("checkout", "master")
    git("merge", "--squash", branch)
    git("commit", "-m", "Squash update (#1)")
    git("push", "origin", "master", f":{branch}")
    fresh = f"{branch}-1.4.0"
    if obstacle == "advanced":
        git("checkout", "-b", "other", published)
        git("commit", "--allow-empty", "-m", "New remote work after merge")
        git("push", "origin", f"HEAD:refs/heads/{branch}")
        git("checkout", "master")
    if obstacle == "retained":
        git("push", "origin", branch)
    if obstacle == "occupied":
        git("branch", fresh, published)
    if obstacle == "remote":
        git("push", "origin", f"master:refs/heads/{fresh}")
    if obstacle == "unpublished":
        git("checkout", branch)
        git("commit", "--allow-empty", "-m", "Local work after publication")
        git("checkout", "master")
    original = git("rev-parse", branch)

    def github(cmd, **kwargs):
        if "api" not in cmd:
            return CompletedProcess(cmd, 0, stdout="[]")
        assert f"head={{owner}}:{branch}" in cmd and "base=master" in cmd
        closed = {"merged_at": None}
        merged = {"merged_at": "2026-12-01", "head": {"sha": published}}
        fork = {"merged_at": "2026-12-02", "head": {"sha": "f" * 40}}
        for pr, repo in [(merged, 1), (fork, 2)]:
            pr["head"]["repo"] = {"id": repo}
            pr["base"] = {"repo": {"id": 1}}
        if "page=1" in cmd:
            return CompletedProcess(cmd, 0, stdout=json.dumps([closed] * 99 + [fork]))
        assert "page=2" in cmd
        return CompletedProcess(cmd, 0, stdout=json.dumps([merged]))

    monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
    monkeypatch.setattr("overlay_tools.core.gh_utils.run", github)
    monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", lambda path: None)
    cache = checkout / "metadata" / "md5-cache" / "cat"
    monkeypatch.setattr(
        "overlay_tools.cli.update_ebuild.run_egencache_update",
        lambda *a, **kw: (cache / "pkg-1.4.0").write_text("new metadata\n"),
    )
    monkeypatch.setattr(
        "overlay_tools.core.gh_utils.gh_create_pr",
        lambda *a, **kw: PullRequestRef(2, "https://example.test/pull/2", "OPEN"),
    )
    monkeypatch.setattr("overlay_tools.core.gh_utils.gh_add_pr_label", lambda *a, **kw: None)

    args = ["--pr", "-v", "1.4.0", str(pkg)]
    if obstacle == "advanced":
        assert main([*args, "--dry-run"]) == 1
        assert main(args) == 1
        assert git("rev-parse", branch) == original
        assert git("rev-parse", f"origin/{branch}") == git("rev-parse", "other")
        assert not git("branch", "--list", fresh)
        return
    if obstacle is None:
        assert main([*args, "--dry-run"]) == 0
        assert fresh in capsys.readouterr().err
        assert not git("branch", "--list", fresh)
    if obstacle == "retry":

        def fail_manifest(path):
            raise OSError("interrupted")

        with monkeypatch.context() as failure:
            failure.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", fail_manifest)
            assert main(args) == 1
        assert git("rev-parse", fresh) == git("rev-parse", "master")
        assert git("status", "--porcelain") == ""

    result = main(args)
    assert git("rev-parse", branch) == original
    assert git("branch", "--show-current") == "master"
    assert git("status", "--porcelain") == ""
    if obstacle in ("occupied", "unpublished", "remote"):
        assert result == 1
        if obstacle == "occupied":
            assert git("rev-parse", fresh) == published
        if obstacle == "remote":
            assert git("rev-parse", f"origin/{fresh}") == git("rev-parse", "master")
        else:
            assert git("ls-remote", "--heads", "origin", "update/*") == ""
    else:
        assert result == 0
        new = f"origin/{fresh}"
        assert git("rev-parse", f"{new}^") == git("rev-parse", "master")
        assert git("show", f"{new}:cat/pkg/pkg-1.4.0.ebuild") == "EAPI=8"


@pytest.mark.parametrize(
    "relative", ["cat/pkg/pkg-0.9.0.ebuild", "metadata/md5-cache/cat/pkg-1.0.0"]
)
def test_non_pr_refuses_to_drop_local_work(monkeypatch, tmp_path: Path, relative):
    checkout, pkg = make_pr_repo(tmp_path)
    monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)

    def git(*args: str) -> str:
        return run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    old = checkout / relative
    old.write_text("staged\n")
    git("add", relative)
    if old.suffix != ".ebuild":
        old.write_text("unstaged\n")
    original = old.read_text()
    head = git("rev-parse", "HEAD")
    for flags in (["--dry-run"], []):
        assert main([*flags, "-y", "-v", "1.3.0", str(pkg)]) == 1
        assert old.read_text() == original
        assert git("show", f":{relative}") == "staged"
        assert git("rev-parse", "HEAD") == head
        assert not (pkg / "pkg-1.3.0.ebuild").exists()


@pytest.mark.parametrize("mode", ["--dry-run", "-y", "--pr"])
def test_retention_protects_hidden_untracked_ebuild(monkeypatch, tmp_path: Path, capsys, mode):
    checkout, pkg = make_pr_repo(tmp_path)
    run(["git", "config", "status.showUntrackedFiles", "no"], cwd=checkout, check=True)
    monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
    monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
    monkeypatch.setattr(
        "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package", lambda *a, **kw: None
    )
    monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", lambda path: None)
    monkeypatch.setattr(
        "overlay_tools.cli.update_ebuild.run_egencache_update", lambda *a, **kw: None
    )
    old = pkg / "pkg-0.9.0.ebuild"
    old.write_text("local work\n")

    assert main([mode, "-v", "1.3.0", str(pkg)]) == 1
    assert old.read_text() == "local work\n"
    assert old.name in capsys.readouterr().err
    assert not (pkg / "pkg-1.3.0.ebuild").exists()


def test_non_pr_commit_preserves_unrelated_staged_changes(monkeypatch, tmp_path: Path):
    checkout, pkg = make_pr_repo(tmp_path)
    cache = checkout / "metadata" / "md5-cache" / "cat"

    def git(*args: str) -> str:
        return run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
    monkeypatch.setattr(
        "overlay_tools.cli.update_ebuild.run_ebuild_manifest",
        lambda path: (path.parent / "Manifest").write_text("updated\n"),
    )
    monkeypatch.setattr(
        "overlay_tools.cli.update_ebuild.run_egencache_update",
        lambda *args, **kwargs: (cache / "pkg-1.3.0").write_text("new metadata\n"),
    )
    notes = checkout / "notes.txt"
    notes.write_text("staged\n")
    git("add", "notes.txt")
    notes.write_text("unstaged\n")

    assert main(["-y", "-v", "1.3.0", str(pkg)]) == 0
    assert git("diff", "--name-only", "--no-renames", "HEAD^", "HEAD").splitlines() == [
        "cat/pkg/Manifest",
        "cat/pkg/pkg-1.0.0.ebuild",
        "cat/pkg/pkg-1.3.0.ebuild",
        "metadata/md5-cache/cat/pkg-1.0.0",
        "metadata/md5-cache/cat/pkg-1.3.0",
    ]
    assert git("diff", "--cached", "--name-only") == "notes.txt"
    assert not git_staged_paths(checkout, [pkg / "Manifest"])
    assert git("show", ":notes.txt") == "staged"
    assert notes.read_text() == "unstaged\n"


class TestPrGuardrails:
    def test_refreshes_open_hex_pr_from_its_latest_ebuild(
        self, monkeypatch, tmp_path: Path, capsys
    ):
        checkout = tmp_path / "overlay"
        checkout.mkdir()
        remote = tmp_path / "origin.git"
        pkg = checkout / "app-accessibility" / "hex-bin"
        cache = checkout / "metadata" / "md5-cache" / "app-accessibility"
        branch = "update/app-accessibility-hex-bin"

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        git("init", "-b", "master")
        git("config", "user.name", "Overlay Test")
        git("config", "user.email", "test@example.com")
        git("init", "--bare", str(remote))
        git("remote", "add", "origin", str(remote))
        (checkout / "profiles").mkdir()
        (checkout / "profiles" / "repo_name").write_text("test-overlay\n")
        pkg.mkdir(parents=True)
        cache.mkdir(parents=True)
        for version in ("3.2.0", "3.3.0", "3.4.0"):
            (pkg / f"hex-bin-{version}.ebuild").write_text("EAPI=8\n")
            (cache / f"hex-bin-{version}").write_text("base metadata\n")
        git("add", ".")
        git("commit", "-m", "Base versions")
        git("push", "origin", "master")
        git("branch", branch)
        git("checkout", "-b", "publish-pr")
        git("rm", str(pkg / "hex-bin-3.2.0.ebuild"), str(cache / "hex-bin-3.2.0"))
        reviewed_ebuild = 'EAPI=8\nRDEPEND=">=sys-libs/glibc-2.36"\n'
        (pkg / "hex-bin-3.5.2.ebuild").write_text(reviewed_ebuild)
        (cache / "hex-bin-3.5.2").write_text("reviewed metadata\n")
        git("add", ".")
        git("commit", "-m", "Open PR with reviewed Hex packaging")
        git("push", "origin", f"HEAD:refs/heads/{branch}")
        git("checkout", "master")

        pr = PullRequestRef(155, "https://github.com/example/overlay/pull/155", "OPEN", branch)
        edits: list[dict[str, Any]] = []
        artifact_calls: list[str] = []

        def manifest(path: Path) -> None:
            artifact_calls.append("manifest")
            (path.parent / "Manifest").write_text(
                "\n".join(sorted(ebuild.name for ebuild in path.parent.glob("*.ebuild")))
            )

        def egencache(repo_root: Path, *, repo_name: str, atom: str) -> None:
            artifact_calls.append("cache")
            (cache / "hex-bin-3.6.0").write_text("new metadata\n")

        monkeypatch.delenv("OVERLAY_TOOLS_KEEP_VERSIONS", raising=False)
        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: pr,
        )
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_edit_pr",
            lambda repo_root, **kwargs: edits.append(kwargs),
        )
        labels: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_add_pr_label",
            lambda repo_root, **kwargs: labels.append(kwargs),
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", manifest)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_egencache_update", egencache)

        def update(version: str, *flags: str) -> int:
            return main(["--pr", "--version", version, str(pkg), *flags])

        assert update("3.5.2", "--dry-run") == 0
        assert "skipping 3.5.2" in capsys.readouterr().err
        assert update("3.6.0", "--dry-run") == 0
        preview = capsys.readouterr().err
        assert "hex-bin-3.5.2.ebuild → hex-bin-3.6.0.ebuild" in preview
        assert "hex-bin-3.3.0.ebuild" in preview
        assert "hex-bin-3.2.0" not in preview
        assert git("branch", "--show-current") == "master"
        assert git("rev-parse", branch) == git("rev-parse", "master")
        assert git("status", "--porcelain") == ""
        assert artifact_calls == edits == []

        assert update("3.6.0") == 0
        assert git("branch", "--show-current") == "master"
        head = f"origin/{branch}"
        atom = "app-accessibility/hex-bin"
        assert git("show", f"{head}:{atom}/hex-bin-3.6.0.ebuild") == reviewed_ebuild.strip()
        assert git("show", f"{head}:{atom}/Manifest").splitlines() == [
            "hex-bin-3.4.0.ebuild",
            "hex-bin-3.5.2.ebuild",
            "hex-bin-3.6.0.ebuild",
        ]
        assert git(
            "ls-tree", "--name-only", f"{head}:metadata/md5-cache/app-accessibility"
        ).splitlines() == [
            "hex-bin-3.4.0",
            "hex-bin-3.5.2",
            "hex-bin-3.6.0",
        ]
        assert len(edits) == 1
        assert edits[0]["number"] == 155
        assert labels == [{"number": 155, "label": "Meta: Package Update"}]
        assert edits[0]["title"] == f"{atom}: add 3.6.0, drop 3.3.0"
        assert "**Previous**: `3.5.2`" in edits[0]["body"]
        updated_sha = git("rev-parse", head)

        assert update("3.6.0") == update("3.5.2") == 0
        assert git("rev-parse", head) == updated_sha
        assert git("branch", "--show-current") == "master"
        assert artifact_calls == ["manifest", "cache"]
        assert len(edits) == 1

        # Simulate an update commit left on the local branch by a rejected push.
        git("checkout", branch)
        (pkg / "hex-bin-3.7.0.ebuild").write_text(reviewed_ebuild)
        git("add", ".")
        git("commit", "-m", "Unpublished Hex update")
        unpublished = git("rev-parse", "HEAD")
        git("checkout", "master")
        assert update("3.7.0") == 1
        assert "unpublished local commits" in capsys.readouterr().err
        assert update("3.7.0", "--dry-run") == 1
        assert "unpublished local commits" in capsys.readouterr().err
        assert git("rev-parse", branch) == unpublished
        assert git("rev-parse", head) == updated_sha
        assert git("branch", "--show-current") == "master"

        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_last_merged_head", lambda *a, **kw: None
        )
        git("checkout", branch)
        assert update("3.4.1", "--dry-run") == 1
        assert "unpublished local commits" in capsys.readouterr().err
        assert update("3.4.1", "--dry-run", "--branch", "preview") == 0
        preview = capsys.readouterr().err
        assert "hex-bin-3.4.0.ebuild → hex-bin-3.4.1.ebuild" in preview
        assert "hex-bin-3.2.0.ebuild" in preview
        assert git("branch", "--show-current") == branch
        assert git("rev-parse", "HEAD") == unpublished
        assert git("status", "--porcelain") == ""

    def test_pr_rejects_skip_git(self):
        with pytest.raises(SystemExit) as excinfo:
            main(["--pr", "--skip-git", "--version", "1.0.0", "media-video/hayase-bin"])

        assert excinfo.value.code == 2

    def test_pr_requires_git_repository(self, monkeypatch, tmp_path: Path):
        pkg_path = tmp_path / "media-video" / "hayase-bin"
        pkg_path.mkdir(parents=True)
        (pkg_path / "hayase-bin-1.0.0.ebuild").write_text("", encoding="utf-8")

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.is_git_repo",
            lambda path: False,
        )

        result = main(["--pr", "--version", "1.0.1", str(pkg_path)])

        assert result == 1

    def test_pr_rejects_branch_matching_base(self, monkeypatch, tmp_path: Path):
        pkg_path = tmp_path / "cat" / "pkg"
        pkg_path.mkdir(parents=True)
        (pkg_path / "pkg-1.0.0.ebuild").write_text("", encoding="utf-8")

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.is_git_repo",
            lambda path: True,
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_root", lambda path: tmp_path)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_default_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_current_branch", lambda path: "work"
        )

        result = main(
            [
                "--pr",
                "--base",
                "main",
                "--branch",
                "main",
                "--version",
                "1.0.1",
                str(pkg_path),
            ]
        )

        assert result == 1

    def test_git_backed_run_requires_repo_name_before_dry_run(self, monkeypatch, tmp_path: Path):
        pkg_path = tmp_path / "cat" / "pkg"
        pkg_path.mkdir(parents=True)
        (pkg_path / "pkg-1.0.0.ebuild").write_text("", encoding="utf-8")

        monkeypatch.setattr("overlay_tools.cli.update_ebuild.is_git_repo", lambda path: True)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_root", lambda path: tmp_path)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_default_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_current_branch", lambda path: "main"
        )

        result = main(["--dry-run", "--version", "1.0.1", str(pkg_path)])

        assert result == 1

    def test_git_backed_run_rejects_skip_manifest(self, monkeypatch, tmp_path: Path):
        pkg_path = tmp_path / "cat" / "pkg"
        pkg_path.mkdir(parents=True)
        (pkg_path / "pkg-1.0.0.ebuild").write_text("", encoding="utf-8")
        (tmp_path / "profiles").mkdir()
        (tmp_path / "profiles" / "repo_name").write_text("test-overlay\n", encoding="utf-8")

        monkeypatch.setattr("overlay_tools.cli.update_ebuild.is_git_repo", lambda path: True)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_root", lambda path: tmp_path)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_default_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_current_branch", lambda path: "main"
        )

        result = main(["--skip-manifest", "--version", "1.0.1", str(pkg_path)])

        assert result == 1

    def test_runtime_errors_return_one(self, monkeypatch, tmp_path: Path):
        pkg_path = tmp_path / "cat" / "pkg"
        pkg_path.mkdir(parents=True)
        (pkg_path / "pkg-1.0.0.ebuild").write_text("", encoding="utf-8")

        monkeypatch.setattr("overlay_tools.cli.update_ebuild.is_git_repo", lambda path: True)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_root", lambda path: tmp_path)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_default_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_current_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.apply_ebuild_update",
            lambda log, args, plan: (_ for _ in ()).throw(RuntimeError("boom")),
        )

        result = main(["--version", "1.0.1", str(pkg_path)])

        assert result == 1

    def test_non_pr_flow_does_not_restore_branch(self, monkeypatch, tmp_path: Path):
        pkg_path = tmp_path / "cat" / "pkg"
        pkg_path.mkdir(parents=True)
        (pkg_path / "pkg-1.0.0.ebuild").write_text("", encoding="utf-8")
        (tmp_path / "profiles").mkdir()
        (tmp_path / "profiles" / "repo_name").write_text("test-overlay\n", encoding="utf-8")

        checkout_calls: list[str] = []

        monkeypatch.setattr("overlay_tools.cli.update_ebuild.is_git_repo", lambda path: True)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_root", lambda path: tmp_path)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_default_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_current_branch", lambda path: "main"
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_ebuild_manifest",
            lambda path: (path.parent / "Manifest").write_text("", encoding="utf-8"),
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update",
            lambda repo_root, repo_name, atom: (
                (repo_root / "metadata" / "md5-cache" / "cat").mkdir(parents=True, exist_ok=True),
                (repo_root / "metadata" / "md5-cache" / "cat" / "pkg-1.0.1").write_text(
                    "", encoding="utf-8"
                ),
            ),
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_checkout_branch",
            lambda branch, repo_root, create=False, start_point=None, track_remote=False: (
                checkout_calls.append(branch)
            ),
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_add", lambda paths, repo_root: None
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_staged_paths", lambda repo_root, paths: paths
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.git_commit", lambda message, repo_root, paths: None
        )

        result = main(["-y", "--version", "1.0.1", str(pkg_path)])

        assert result == 0
        assert checkout_calls == []

    def test_discard_partial_pr_changes_removes_only_new_update_files(
        self, monkeypatch, tmp_path: Path
    ):
        context = make_context(tmp_path)
        plan = build_update_plan(context, "0.0.11", keep_old=False)
        plan.new_cache_path.parent.mkdir(parents=True, exist_ok=True)
        preexisting_note = plan.context.pkg_path / "work-notes.txt"
        preexisting_note.write_text("keep me\n", encoding="utf-8")
        preexisting_paths = {preexisting_note, plan.context.latest.path}
        plan.new_path.write_text("EAPI=8\n", encoding="utf-8")
        plan.new_cache_path.write_text("new cache\n", encoding="utf-8")
        calls: list[tuple[list[str], Path | None]] = []

        class Log(Logger):
            def __init__(self) -> None:
                super().__init__(quiet=True)

        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run",
            lambda cmd, cwd=None, **_kwargs: (
                calls.append((cmd, cwd)) or CompletedProcess(cmd, 0, stdout="")
            ),
        )

        assert discard_partial_pr_changes(Log(), plan, preexisting_paths=preexisting_paths) is True

        assert calls == [(["git", "reset", "--hard", "HEAD"], tmp_path)]
        assert not plan.new_path.exists()
        assert not plan.new_cache_path.exists()
        assert preexisting_note.read_text(encoding="utf-8") == "keep me\n"

    def test_failed_pr_run_leaves_original_branch_clean(self, monkeypatch, tmp_path: Path):
        checkout, pkg = make_pr_repo(tmp_path)
        cache = checkout / "metadata" / "md5-cache" / "cat"

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        def failing_manifest(path: Path) -> None:
            (path.parent / "Manifest").write_text("partial\n", encoding="utf-8")
            (checkout / "notes.txt").write_text("keep me\n", encoding="utf-8")
            raise RuntimeError("manifest boom")

        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", failing_manifest)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update", lambda *args, **kwargs: None
        )

        assert main(["--pr", "--version", "1.3.0", str(pkg)]) == 1

        assert git("branch", "--show-current") == "master"
        assert not (pkg / "pkg-1.3.0.ebuild").exists()
        assert (pkg / "pkg-1.0.0.ebuild").exists()
        assert (pkg / "Manifest").read_text(encoding="utf-8") == "original\n"
        assert (cache / "pkg-1.0.0").exists()
        assert not (cache / "pkg-1.3.0").exists()
        # Scoped cleanup must not wipe unrelated untracked files.
        assert (checkout / "notes.txt").read_text(encoding="utf-8") == "keep me\n"
        (checkout / "notes.txt").unlink()
        assert git("status", "--porcelain") == ""
        assert git("rev-parse", "update/cat-pkg") == git("rev-parse", "master")

    @pytest.mark.parametrize("behind_base", [False, True])
    def test_pr_failure_after_commit_preserves_commit(
        self, monkeypatch, tmp_path: Path, behind_base
    ):
        checkout, pkg = make_pr_repo(tmp_path)
        cache = checkout / "metadata" / "md5-cache" / "cat"

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        if behind_base:
            git("branch", "update/cat-pkg")
            git("commit", "--allow-empty", "-m", "New base commit")
            remote = tmp_path / "origin.git"
            git("clone", "--bare", ".", str(remote))
            git("remote", "add", "origin", str(remote))

        def write_manifest(path: Path) -> None:
            (path.parent / "Manifest").write_text("updated\n", encoding="utf-8")

        def write_cache(repo_root: Path, *, repo_name: str, atom: str) -> None:
            (cache / "pkg-1.3.0").write_text("new metadata\n", encoding="utf-8")

        def failing_push(*args: Any, **kwargs: Any) -> None:
            raise CalledProcessError(1, ["git", "push"])

        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", write_manifest)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_egencache_update", write_cache)
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.git_push", failing_push)

        assert main(["--pr", "--version", "1.3.0", str(pkg)]) == 1

        assert git("branch", "--show-current") == "master"
        assert git("status", "--porcelain") == ""
        assert git("rev-parse", "update/cat-pkg^") == git("rev-parse", "master")
        assert git("show", "update/cat-pkg:cat/pkg/pkg-1.3.0.ebuild") == "EAPI=8"
        assert not (pkg / "pkg-1.3.0.ebuild").exists()

    def test_failed_pr_run_from_feature_branch_still_cleans_up(self, monkeypatch, tmp_path: Path):
        checkout, pkg = make_pr_repo(tmp_path)

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        git("checkout", "-b", "update/cat-pkg")

        def failing_manifest(path: Path) -> None:
            (path.parent / "Manifest").write_text("partial\n", encoding="utf-8")
            raise RuntimeError("manifest boom")

        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", failing_manifest)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update", lambda *args, **kwargs: None
        )

        assert main(["--pr", "--version", "1.3.0", str(pkg)]) == 1

        assert git("branch", "--show-current") == "update/cat-pkg"
        assert not (pkg / "pkg-1.3.0.ebuild").exists()
        assert (pkg / "pkg-1.0.0.ebuild").exists()
        assert (pkg / "Manifest").read_text(encoding="utf-8") == "original\n"
        assert git("status", "--porcelain") == ""

    def test_interrupted_pr_run_cleans_up_before_returning_to_original_branch(
        self, monkeypatch, tmp_path: Path
    ):
        checkout, pkg = make_pr_repo(tmp_path)

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        def interrupted_manifest(path: Path) -> None:
            (path.parent / "Manifest").write_text("partial\n", encoding="utf-8")
            raise KeyboardInterrupt()

        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_ebuild_manifest", interrupted_manifest
        )

        with pytest.raises(KeyboardInterrupt):
            main(["--pr", "--version", "1.3.0", str(pkg)])

        assert git("branch", "--show-current") == "master"
        assert not (pkg / "pkg-1.3.0.ebuild").exists()
        assert (pkg / "pkg-1.0.0.ebuild").exists()
        assert (pkg / "Manifest").read_text(encoding="utf-8") == "original\n"
        assert git("status", "--porcelain") == ""

    def test_failed_pr_run_preserves_preexisting_untracked_files_in_pkg_dir(
        self, monkeypatch, tmp_path: Path
    ):
        checkout, pkg = make_pr_repo(tmp_path)

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        git("config", "status.showUntrackedFiles", "no")
        work_notes = pkg / "work-notes.txt"
        work_notes.write_text("local notes\n", encoding="utf-8")

        def failing_manifest(path: Path) -> None:
            (path.parent / "Manifest").write_text("partial\n", encoding="utf-8")
            raise RuntimeError("manifest boom")

        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", failing_manifest)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.run_egencache_update", lambda *args, **kwargs: None
        )

        assert main(["--pr", "--version", "1.3.0", str(pkg)]) == 1

        assert git("branch", "--show-current") == "master"
        assert work_notes.read_text(encoding="utf-8") == "local notes\n"
        assert not (pkg / "pkg-1.3.0.ebuild").exists()
        assert (pkg / "Manifest").read_text(encoding="utf-8") == "original\n"

    def test_failed_pr_rollback_does_not_checkout_original_branch(
        self, monkeypatch, tmp_path: Path
    ):
        checkout, pkg = make_pr_repo(tmp_path)

        def git(*args: str) -> str:
            return run(
                ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
            ).stdout.strip()

        def failing_manifest(path: Path) -> None:
            (path.parent / "Manifest").write_text("partial\n", encoding="utf-8")
            raise RuntimeError("manifest boom")

        monkeypatch.setattr("overlay_tools.core.gh_utils.gh_require_available", lambda: None)
        monkeypatch.setattr(
            "overlay_tools.core.gh_utils.gh_find_open_update_pr_for_package",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr("overlay_tools.cli.update_ebuild.run_ebuild_manifest", failing_manifest)
        monkeypatch.setattr(
            "overlay_tools.cli.update_ebuild.discard_partial_pr_changes",
            lambda *args, **kwargs: False,
        )

        assert main(["--pr", "--version", "1.3.0", str(pkg)]) == 1

        # Staying on the feature branch keeps partial changes off master.
        assert git("branch", "--show-current") == "update/cat-pkg"
