from __future__ import annotations

import argparse
import errno
import shutil
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from subprocess import CalledProcessError

from overlay_tools.core.ebuilds import (
    EbuildName,
    find_ebuilds,
    parse_ebuild_filename,
    select_latest_ebuild,
    update_ebuild_var,
)
from overlay_tools.core.errors import (
    EbuildParseError,
    ExternalToolMissingError,
    OverlayToolsError,
    VersionError,
)
from overlay_tools.core.gh_utils import PullRequestRef
from overlay_tools.core.git_utils import (
    format_git_error,
    git_add,
    git_branch_exists,
    git_checkout_branch,
    git_commit,
    git_current_branch,
    git_default_branch,
    git_fetch_branch,
    git_has_changes,
    git_push,
    git_root,
    git_staged_paths,
    is_git_repo,
)
from overlay_tools.core.logging import Logger, set_logger
from overlay_tools.core.overlay import (
    find_overlay_root,
    metadata_cache_path,
    read_repo_name,
    select_ebuilds_to_drop,
)
from overlay_tools.core.subprocess_utils import run, run_ebuild_manifest, run_egencache_update
from overlay_tools.core.update_policy import load_update_exclusions
from overlay_tools.core.versions import compare_versions, normalize_gentoo_version

PACKAGE_UPDATE_LABEL = "Meta: Package Update"


@dataclass(frozen=True)
class UpdateContext:
    category: str
    name: str
    pkg_path: Path
    repo_root: Path
    is_git: bool
    latest: EbuildName
    ebuilds: list[EbuildName]
    base_branch: str
    feature_branch: str
    original_branch: str | None


@dataclass(frozen=True)
class UpdatePlan:
    context: UpdateContext
    normalized_version: str
    new_filename: str
    new_path: Path
    repo_name: str | None
    new_cache_path: Path
    drop_ebuilds: tuple[EbuildName, ...]
    drop_cache_paths: tuple[Path, ...]
    commit_message: str

    @property
    def drop_ebuild(self) -> EbuildName | None:
        return self.drop_ebuilds[0] if self.drop_ebuilds else None

    @property
    def drop_cache_path(self) -> Path | None:
        return self.drop_cache_paths[0] if self.drop_cache_paths else None


@dataclass(frozen=True)
class AppliedChanges:
    deleted_ebuild_paths: tuple[Path, ...]
    deleted_cache_paths: tuple[Path, ...]

    @property
    def deleted_ebuild_path(self) -> Path | None:
        return self.deleted_ebuild_paths[0] if self.deleted_ebuild_paths else None

    @property
    def deleted_cache_path(self) -> Path | None:
        return self.deleted_cache_paths[0] if self.deleted_cache_paths else None


@dataclass(frozen=True)
class RefreshedArtifacts:
    paths: tuple[Path, ...]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="update-ebuild",
        description="Update a Gentoo ebuild to a new version",
    )
    parser.add_argument(
        "-v",
        "--version",
        required=True,
        metavar="VERSION",
        help="New version (Gentoo format: 1.2.3, 1.2.3_p1, 1.2.3_pre)",
    )
    parser.add_argument(
        "-m",
        "--my-pv",
        metavar="MY_PV",
        help="Set MY_PV when the upstream version string differs from PV",
    )
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="Preview changes without applying"
    )
    parser.add_argument("-s", "--skip-git", action="store_true", help="Skip git operations")
    parser.add_argument(
        "-l",
        "--lenient",
        action="store_true",
        help="Allow non-standard version formats",
    )
    parser.add_argument(
        "-k",
        "--keep-old",
        action="store_true",
        help="Keep old ebuild (don't remove old versions)",
    )
    parser.add_argument(
        "--skip-manifest",
        action="store_true",
        help="Skip Manifest update (for CI without ebuild command)",
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="Non-interactive mode, assume yes to prompts"
    )
    parser.add_argument(
        "--pr", action="store_true", help="Create a PR after committing (implies --yes)"
    )
    parser.add_argument(
        "--base", metavar="BRANCH", help="Base branch for PR (default: auto-detect or master)"
    )
    parser.add_argument("--branch", metavar="BRANCH", help="Override the feature branch name")
    parser.add_argument("--draft", action="store_true", help="Create PR as draft")
    parser.add_argument("--upstream-url", metavar="URL", help="Upstream release URL for PR body")
    parser.add_argument(
        "package_path",
        metavar="PACKAGE_PATH",
        help="Path to package directory (e.g., media-video/hayase-bin)",
    )
    return parser


def generate_branch_name(category: str, name: str) -> str:
    return f"update/{category}-{name}"


def generate_pr_body(
    category: str,
    name: str,
    old_version: str,
    new_version: str,
    my_pv: str | None = None,
    upstream_url: str | None = None,
    dropped_version: str | None = None,
) -> str:
    lines = [
        "## Summary",
        "",
        f"- Bump `{category}/{name}` to `{new_version}`",
    ]

    if dropped_version and dropped_version != old_version:
        lines.append(f"- Drop old version `{dropped_version}`")

    if my_pv:
        lines.append(f'- Set `MY_PV="{my_pv}"`')

    lines.extend(
        [
            "",
            "## Details",
            "",
            f"- **Package**: `{category}/{name}`",
            f"- **Previous**: `{old_version}`",
            f"- **New**: `{new_version}`",
        ]
    )

    if upstream_url:
        lines.append(f"- **Upstream**: {upstream_url}")

    lines.extend(["", "---", "*This PR was generated automatically by overlay-tools.*"])
    return "\n".join(lines)


def build_context(args: argparse.Namespace, normalized_version: str) -> UpdateContext:
    pkg_path = Path(args.package_path).resolve()
    if not pkg_path.is_dir():
        raise ValueError(f"Not a directory: {pkg_path}")

    policy_root = find_overlay_root(pkg_path) or pkg_path.parent.parent
    exclusions = load_update_exclusions(policy_root)
    atom = f"{pkg_path.parent.name}/{pkg_path.name}"
    if atom in exclusions:
        raise ValueError(f"Update excluded for {atom}: {exclusions[atom]}")

    ebuilds = find_ebuilds(pkg_path)
    if not ebuilds:
        raise ValueError(f"No ebuilds found in {pkg_path}")

    latest = select_latest_ebuild(ebuilds, exclude_live=True)
    if not latest:
        raise ValueError("No non-live ebuilds found")

    new_filename = f"{latest.pn}-{normalized_version}.ebuild"
    if not args.pr and (pkg_path / new_filename).exists():
        raise ValueError(f"Ebuild already exists: {new_filename}")

    category = pkg_path.parent.name
    name = pkg_path.name
    is_git = is_git_repo(pkg_path)
    repo_root = git_root(pkg_path) if is_git else pkg_path
    base_branch = args.base or (git_default_branch(repo_root) if is_git else "master")
    feature_branch = args.branch or generate_branch_name(category, name)
    original_branch = git_current_branch(repo_root) if is_git else None

    return UpdateContext(
        category=category,
        name=name,
        pkg_path=pkg_path,
        repo_root=repo_root,
        is_git=is_git,
        latest=latest,
        ebuilds=ebuilds,
        base_branch=base_branch,
        feature_branch=feature_branch,
        original_branch=original_branch,
    )


def build_update_plan(
    context: UpdateContext,
    normalized_version: str,
    *,
    keep_old: bool,
) -> UpdatePlan:
    new_filename = f"{context.latest.pn}-{normalized_version}.ebuild"
    new_path = context.pkg_path / new_filename
    repo_name = read_repo_name(context.repo_root)
    drop_ebuilds = () if keep_old else select_ebuilds_to_drop(context.ebuilds)
    drop_cache_paths = tuple(
        metadata_cache_path(
            context.repo_root,
            context.category,
            context.name,
            drop_ebuild.pv,
        )
        for drop_ebuild in drop_ebuilds
    )

    commit_message = f"{context.category}/{context.name}: add {normalized_version}"
    if drop_ebuilds:
        dropped_versions = ", ".join(drop_ebuild.pv for drop_ebuild in drop_ebuilds)
        commit_message += f", drop {dropped_versions}"

    return UpdatePlan(
        context=context,
        normalized_version=normalized_version,
        new_filename=new_filename,
        new_path=new_path,
        repo_name=repo_name,
        new_cache_path=metadata_cache_path(
            context.repo_root,
            context.category,
            context.name,
            normalized_version,
        ),
        drop_ebuilds=drop_ebuilds,
        drop_cache_paths=drop_cache_paths,
        commit_message=commit_message,
    )


def is_permission_related_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True

    if isinstance(exc, OSError):
        if exc.errno in {errno.EACCES, errno.EPERM}:
            return True
        return "permission denied" in str(exc).lower()

    if isinstance(exc, CalledProcessError):
        details = " ".join(
            part
            for part in (
                str(exc),
                exc.output if isinstance(exc.output, str) else None,
                exc.stderr if isinstance(exc.stderr, str) else None,
            )
            if part
        ).lower()
        return any(token in details for token in ("permission denied", "eacces", "eperm"))

    return False


def format_egencache_error_details(exc: BaseException) -> str:
    parts = [str(exc)]
    if isinstance(exc, CalledProcessError):
        if exc.output:
            parts.append(str(exc.output))
        if exc.stderr and exc.stderr != exc.output:
            parts.append(str(exc.stderr))
    return " | ".join(part for part in parts if part)


def render_header(log: Logger, args: argparse.Namespace, plan: UpdatePlan) -> None:
    log.banner("overlay-tools", "Update ebuild and optional PR workflow")
    log.rule("Update Ebuild")
    log.package_summary(
        plan.context.category,
        plan.context.name,
        plan.context.latest.pv,
        plan.normalized_version,
    )
    if args.pr:
        if plan.context.is_git:
            log.step("repo", f"git root {plan.context.repo_root}")
        else:
            log.warning(f"Not in a git repository: {plan.context.repo_root}")
        log.step("branch", plan.context.feature_branch)
        log.step("base", plan.context.base_branch)


def render_dry_run(
    log: Logger,
    args: argparse.Namespace,
    plan: UpdatePlan,
    *,
    tree_paths: set[Path] | None = None,
) -> int:
    log.step("copy", f"{plan.context.latest.path.name} → {plan.new_filename}")
    if args.my_pv:
        log.step("MY_PV", f'update to "{args.my_pv}"')

    for drop_ebuild in plan.drop_ebuilds:
        log.step("drop", drop_ebuild.path.name)
    if not plan.drop_ebuilds:
        log.step("drop", "none; retain existing versions")

    log.step("manifest", "skip" if args.skip_manifest else "update")
    if plan.repo_name:
        log.step("cache", "update metadata/md5-cache")
        for drop_cache_path in plan.drop_cache_paths:
            exists = (
                drop_cache_path.exists() if tree_paths is None else drop_cache_path in tree_paths
            )
            if exists:
                log.step("cache-rm", str(drop_cache_path.relative_to(plan.context.repo_root)))
    else:
        log.step("cache", "skip metadata/md5-cache update (repo name unavailable)")

    if not args.pr and not args.skip_git and plan.context.is_git:
        log.step("commit", plan.commit_message)

    log.success("Dry run complete - no working tree changes")
    return 0


def _can_fast_forward(repo_root: Path, local_ref: str, head: str) -> bool:
    result = run(
        ["git", "merge-base", "--is-ancestor", local_ref, head], cwd=repo_root, check=False
    )
    if result.returncode == 1:
        return False
    result.check_returncode()
    return True


def prepare_pr_branch(
    log: Logger, plan: UpdatePlan, *, dry_run: bool = False
) -> tuple[str, PullRequestRef | None, str | None]:
    from overlay_tools.core.gh_utils import (
        gh_find_open_update_pr_for_package,
        gh_last_merged_head,
        gh_require_available,
    )

    repo_root = plan.context.repo_root
    if not dry_run and git_has_changes(repo_root):
        raise RuntimeError(
            "Working tree has uncommitted changes; commit or stash them before using --pr"
        )

    feature_branch = plan.context.feature_branch
    existing_pr_ref = None

    try:
        gh_require_available()
        existing_pr_ref = gh_find_open_update_pr_for_package(
            plan.context.repo_root,
            category=plan.context.category,
            name=plan.context.name,
            base=plan.context.base_branch,
        )
        if existing_pr_ref:
            feature_branch = existing_pr_ref.head_ref
            log.step("pr", f"reuse #{existing_pr_ref.number} on {feature_branch}")
    except ExternalToolMissingError:
        pass
    except (CalledProcessError, OSError) as exc:
        raise RuntimeError(f"Could not check for existing PRs: {exc}") from exc

    local_ref = f"refs/heads/{feature_branch}"
    local_exists = git_branch_exists(local_ref, repo_root)
    base_branch = plan.context.base_branch
    remote_exists = existing_pr_ref is not None or git_branch_exists(
        feature_branch, repo_root, remote=True
    )
    if remote_exists or local_exists:
        source = feature_branch if existing_pr_ref else base_branch
        if not git_fetch_branch(repo_root, source):
            raise RuntimeError(f"Failed to fetch origin/{source} for {feature_branch}")
        head = run(["git", "rev-parse", "FETCH_HEAD"], cwd=repo_root).stdout.strip()
        local_tip = remote_tip = None
        if local_exists and not _can_fast_forward(repo_root, local_ref, head):
            local_tip = run(["git", "rev-parse", local_ref], cwd=repo_root).stdout.strip()
        if not existing_pr_ref and remote_exists:
            if not git_fetch_branch(repo_root, feature_branch):
                raise RuntimeError(f"Failed to fetch origin/{feature_branch}")
            if not _can_fast_forward(repo_root, "FETCH_HEAD", head):
                remote_tip = run(["git", "rev-parse", "FETCH_HEAD"], cwd=repo_root).stdout.strip()
        if not local_tip and not remote_tip:
            return feature_branch, existing_pr_ref, head

        # After a squash merge, every divergent tip must match the published commit.
        published = None
        if not existing_pr_ref and feature_branch == generate_branch_name(
            plan.context.category, plan.context.name
        ):
            published = gh_last_merged_head(repo_root, head=feature_branch, base=base_branch)
        if local_tip and local_tip != published:
            raise RuntimeError(
                f"{feature_branch} has unpublished local commits or diverges from "
                f"origin/{source}. Reconcile them before retrying the PR update."
            )
        if remote_tip and remote_tip != published:
            raise RuntimeError(
                f"origin/{feature_branch} has commits outside origin/{base_branch}. "
                "Reconcile them or choose another --branch."
            )
        fresh = f"{feature_branch}-{plan.normalized_version}"
        fresh_ref = f"refs/heads/{fresh}"
        if git_branch_exists(fresh, repo_root, remote=True) or (
            git_branch_exists(fresh_ref, repo_root)
            and not _can_fast_forward(repo_root, fresh_ref, head)
        ):
            raise RuntimeError(f"{fresh} already exists. Choose another --branch.")
        log.step("pr", f"preserve merged {feature_branch} and use {fresh}")
        return fresh, None, head

    if dry_run:
        log.step("pr", f"create via {feature_branch} from {base_branch}")
        return feature_branch, None, base_branch

    log.step("branch", f"create {feature_branch} from {base_branch}")
    git_checkout_branch(feature_branch, repo_root, create=True, start_point=base_branch)
    return feature_branch, None, None


def read_package_tree(context: UpdateContext, ref: str) -> tuple[list[EbuildName], set[Path]]:
    cache_dir = Path("metadata/md5-cache") / context.category
    pkg_dir = context.pkg_path.relative_to(context.repo_root)
    result = run(
        ["git", "ls-tree", "-r", "-z", "--name-only", ref, "--", str(pkg_dir), str(cache_dir)],
        cwd=context.repo_root,
    )
    paths = {context.repo_root / path for path in result.stdout.split("\0") if path}
    ebuilds = []
    for path in sorted(paths):
        if path.parent == context.pkg_path and path.suffix == ".ebuild":
            try:
                ebuilds.append(parse_ebuild_filename(path))
            except EbuildParseError:
                continue
    return ebuilds, paths


def commit_message_for_applied_changes(plan: UpdatePlan, applied_changes: AppliedChanges) -> str:
    commit_message = f"{plan.context.category}/{plan.context.name}: add {plan.normalized_version}"
    dropped_versions = [
        parse_ebuild_filename(path).pv for path in applied_changes.deleted_ebuild_paths
    ]
    if dropped_versions:
        commit_message += f", drop {', '.join(dropped_versions)}"
    return commit_message


def apply_ebuild_update(log: Logger, args: argparse.Namespace, plan: UpdatePlan) -> AppliedChanges:
    log.step("copy", f"{plan.context.latest.path.name} → {plan.new_filename}")
    shutil.copy2(plan.context.latest.path, plan.new_path)

    if args.my_pv:
        if update_ebuild_var(plan.new_path, "MY_PV", args.my_pv):
            log.success(f'Updated MY_PV="{args.my_pv}"')
        else:
            log.warning("MY_PV not found in ebuild - variable not updated")

    deleted_ebuild_paths: list[Path] = []
    deleted_cache_paths: list[Path] = []
    for drop_ebuild, drop_cache_path in zip(plan.drop_ebuilds, plan.drop_cache_paths, strict=True):
        if drop_ebuild.path.exists():
            log.step("drop", drop_ebuild.path.name)
            drop_ebuild.path.unlink()
            deleted_ebuild_paths.append(drop_ebuild.path)
            if drop_cache_path.exists():
                log.step("cache-rm", str(drop_cache_path.relative_to(plan.context.repo_root)))
                drop_cache_path.unlink()
                deleted_cache_paths.append(drop_cache_path)
        else:
            log.info(f"Skipping drop of {drop_ebuild.path.name} (already removed)")

    return AppliedChanges(
        deleted_ebuild_paths=tuple(deleted_ebuild_paths),
        deleted_cache_paths=tuple(deleted_cache_paths),
    )


def update_manifest_and_cache(
    log: Logger, args: argparse.Namespace, plan: UpdatePlan
) -> RefreshedArtifacts:
    refreshed_paths: list[Path] = []

    if args.skip_manifest:
        log.step("manifest", "skip (--skip-manifest)")
    else:
        log.step("manifest", "update")
        try:
            run_ebuild_manifest(plan.new_path)
            manifest_path = plan.context.pkg_path / "Manifest"
            if not manifest_path.exists():
                raise RuntimeError(f"ebuild manifest did not create {manifest_path.name}")
            log.success("Manifest updated")
            refreshed_paths.append(manifest_path)
        except Exception as exc:
            raise RuntimeError(f"Manifest update failed for {plan.new_path.name}: {exc}") from exc

    if plan.repo_name:
        log.step("cache", f"update {plan.context.category}/{plan.context.name}")
        try:
            run_egencache_update(
                plan.context.repo_root,
                repo_name=plan.repo_name,
                atom=f"{plan.context.category}/{plan.context.name}",
            )
        except (CalledProcessError, OSError) as exc:
            if not is_permission_related_error(exc):
                raise RuntimeError(
                    "metadata/md5-cache update failed for "
                    f"{plan.context.category}/{plan.context.name}: "
                    f"{format_egencache_error_details(exc)}"
                ) from exc

            log.warning(
                "metadata/md5-cache update skipped for "
                f"{plan.context.category}/{plan.context.name}: "
                f"{format_egencache_error_details(exc)}"
            )
        else:
            if plan.new_cache_path.exists():
                log.success("metadata/md5-cache updated")
                refreshed_paths.append(plan.new_cache_path)
            else:
                rel_path = plan.new_cache_path.relative_to(plan.context.repo_root)
                raise RuntimeError(f"egencache did not create {rel_path}")
    else:
        if args.skip_git or not plan.context.is_git:
            log.warning("Could not determine repo name from profiles/repo_name")
            log.info("Skipping metadata/md5-cache update")
            return RefreshedArtifacts(paths=tuple(refreshed_paths))
        raise RuntimeError("Could not determine repo name from profiles/repo_name")

    return RefreshedArtifacts(paths=tuple(refreshed_paths))


def collect_paths_to_stage(
    plan: UpdatePlan,
    applied_changes: AppliedChanges,
    refreshed_artifacts: RefreshedArtifacts,
) -> list[Path]:
    paths_to_add = [plan.new_path, *refreshed_artifacts.paths]
    cache_dir = plan.context.repo_root / "metadata" / "md5-cache" / plan.context.category
    if plan.new_cache_path in refreshed_artifacts.paths and cache_dir.exists():
        for cache_path in sorted(cache_dir.glob(f"{plan.context.name}-*")):
            if cache_path in paths_to_add:
                continue
            # Glob prefix also matches sibling packages (t3code-bin for t3code);
            # only stage cache files that actually belong to this package.
            if _is_package_cache_file(cache_path, plan.context.name):
                paths_to_add.append(cache_path)
    paths_to_add.extend(applied_changes.deleted_ebuild_paths)
    paths_to_add.extend(applied_changes.deleted_cache_paths)
    return paths_to_add


def should_commit(log: Logger, args: argparse.Namespace) -> bool:
    if args.yes or args.pr:
        return True

    if not sys.stdin.isatty():
        log.info("Non-interactive mode detected, skipping commit (use -y to commit)")
        return False

    try:
        from rich.prompt import Confirm

        return Confirm.ask("Commit these changes?", default=False)
    except (ImportError, EOFError):
        try:
            response = input("Commit these changes? [y/N] ").strip().lower()
            return response == "y"
        except EOFError:
            return False


def commit_changes(
    log: Logger, plan: UpdatePlan, paths_to_add: list[Path], message: str | None = None
) -> None:
    git_add(paths_to_add, plan.context.repo_root)
    staged = git_staged_paths(plan.context.repo_root, paths_to_add)
    if not staged:
        log.info("No changes to commit; branch already contains this update")
        return

    commit_msg = message or plan.commit_message
    git_commit(commit_msg, plan.context.repo_root, staged)
    log.success(f"Committed: {commit_msg}")


def label_pr(log: Logger, repo_root: Path, number: int) -> None:
    """Label the PR; the PR already exists, so a failure only warns."""
    from overlay_tools.core.gh_utils import gh_add_pr_label

    try:
        gh_add_pr_label(repo_root, number=number, label=PACKAGE_UPDATE_LABEL)
    except (CalledProcessError, ExternalToolMissingError, OSError) as exc:
        log.warning(f"Could not add label '{PACKAGE_UPDATE_LABEL}': {exc}")


def create_or_update_pr(
    log: Logger,
    args: argparse.Namespace,
    plan: UpdatePlan,
    *,
    feature_branch: str,
    existing_pr_ref: PullRequestRef | None,
) -> int:
    from overlay_tools.core.gh_utils import gh_create_pr, gh_edit_pr, gh_require_available

    try:
        gh_require_available()
    except ExternalToolMissingError as exc:
        log.error(str(exc))
        log.info("Commit was created but PR was not. Push manually and create PR.")
        return 1

    log.step("push", feature_branch)
    try:
        git_push(plan.context.repo_root, branch=feature_branch, set_upstream=True)
        log.success("Pushed to origin")
    except (CalledProcessError, OSError) as exc:
        log.error(f"Push failed: {exc}")
        return 1

    pr_title = plan.commit_message
    pr_body = generate_pr_body(
        category=plan.context.category,
        name=plan.context.name,
        old_version=plan.context.latest.pv,
        new_version=plan.normalized_version,
        my_pv=args.my_pv,
        upstream_url=args.upstream_url,
        dropped_version=", ".join(drop_ebuild.pv for drop_ebuild in plan.drop_ebuilds) or None,
    )

    if existing_pr_ref:
        log.step("pr", f"update #{existing_pr_ref.number}")
        label_pr(log, plan.context.repo_root, existing_pr_ref.number)
        try:
            gh_edit_pr(
                plan.context.repo_root,
                number=existing_pr_ref.number,
                title=pr_title,
                body=pr_body,
            )
            log.success(f"PR updated: {existing_pr_ref.url}")
            return 0
        except (CalledProcessError, ExternalToolMissingError, OSError) as exc:
            log.warning(f"PR update failed: {exc}")
            log.info(f"Changes were pushed. Update PR manually: {existing_pr_ref.url}")
            return 0

    log.step("pr", "create")
    try:
        pr = gh_create_pr(
            plan.context.repo_root,
            title=pr_title,
            body=pr_body,
            head=feature_branch,
            base=plan.context.base_branch,
            draft=args.draft,
        )
        log.success(f"PR created: {pr.url}")
        label_pr(log, plan.context.repo_root, pr.number)
        return 0
    except (CalledProcessError, ExternalToolMissingError, OSError) as exc:
        log.error(f"PR creation failed: {exc}")
        log.info(f"Branch {feature_branch} was pushed. Create PR manually.")
        return 1


def _is_package_cache_file(cache_path: Path, package_name: str) -> bool:
    try:
        return parse_ebuild_filename(f"{cache_path.name}.ebuild").pn == package_name
    except EbuildParseError:
        return False


def _snapshot_update_dirs(plan: UpdatePlan) -> set[Path]:
    """Record existing paths in package and cache dirs before applying updates."""
    existing: set[Path] = set()
    if plan.context.pkg_path.exists():
        existing.update(plan.context.pkg_path.iterdir())
    cache_dir = plan.context.repo_root / "metadata" / "md5-cache" / plan.context.category
    if cache_dir.exists():
        existing.update(cache_dir.iterdir())
    return existing


def discard_partial_pr_changes(
    log: Logger,
    plan: UpdatePlan,
    *,
    preexisting_paths: set[Path] | None = None,
) -> bool:
    """Discard uncommitted changes made on the feature branch after a --pr failure.

    Restores tracked files via `git reset --hard HEAD` and removes only
    update-owned untracked files created by this run, preserving any
    pre-existing local files (even if ignored or hidden by git config).
    Returns True if cleanup succeeded, False otherwise.
    """
    repo_root = plan.context.repo_root
    cache_dir = repo_root / "metadata" / "md5-cache" / plan.context.category

    candidates: list[Path] = [plan.new_path, plan.new_cache_path]
    if preexisting_paths is not None:
        candidates.append(plan.context.pkg_path / "Manifest")
        if cache_dir.exists():
            for cache_path in sorted(cache_dir.glob(f"{plan.context.name}-*")):
                if _is_package_cache_file(cache_path, plan.context.name):
                    candidates.append(cache_path)

    try:
        run(["git", "reset", "--hard", "HEAD"], cwd=repo_root)
        seen: set[Path] = set()
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            if preexisting_paths is not None and path in preexisting_paths:
                continue
            if path.is_file() or path.is_symlink():
                path.unlink()
    except (CalledProcessError, OSError, ValueError) as exc:
        log.warning(f"Failed to discard partial PR changes: {exc}")
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.pr and args.skip_git:
        parser.error("--pr cannot be used with --skip-git")
    if args.pr:
        args.yes = True

    log = Logger(verbose=True, quiet=False)
    set_logger(log)

    try:
        normalized_version = normalize_gentoo_version(args.version, lenient=args.lenient)
    except VersionError as exc:
        log.error(str(exc))
        if not args.lenient:
            log.info("Hint: Use -l/--lenient for non-standard version formats")
        return 1

    try:
        context = build_context(args, normalized_version)
    except (ValueError, OverlayToolsError) as exc:
        log.error(str(exc))
        return 1
    if args.pr and not context.is_git:
        log.error("--pr requires running inside a git repository")
        return 1
    if args.pr and context.feature_branch == context.base_branch:
        log.error("--branch must differ from the PR base branch")
        return 1

    plan = build_update_plan(context, normalized_version, keep_old=args.keep_old)
    if plan.context.is_git and not args.skip_git and not plan.repo_name:
        log.error("Could not determine repo name from profiles/repo_name")
        return 1
    if args.skip_manifest and plan.context.is_git and not args.skip_git:
        log.error("--skip-manifest cannot be used for git-backed commit/PR runs")
        return 1

    feature_branch = plan.context.feature_branch
    existing_pr_ref = None
    plan_ref = None
    switched_branch = False
    changes_applied = False
    preexisting_paths: set[Path] | None = None
    commit_completed = False

    try:
        tree_paths = None
        if args.pr:
            feature_branch, existing_pr_ref, plan_ref = prepare_pr_branch(
                log, plan, dry_run=args.dry_run
            )
            if not args.dry_run and not plan_ref:
                switched_branch = feature_branch != context.original_branch
            if plan_ref:
                ebuilds, tree_paths = read_package_tree(context, plan_ref)
            else:
                ebuilds = find_ebuilds(context.pkg_path)
            latest = select_latest_ebuild(ebuilds, exclude_live=True)
            if not latest:
                raise ValueError("No non-live ebuilds found on the update branch")
            if compare_versions(normalized_version, latest.pv) <= 0:
                log.info(
                    f"{feature_branch} already contains {latest.pv}; skipping {normalized_version}"
                )
                return 0

            plan = build_update_plan(
                replace(context, ebuilds=ebuilds, latest=latest, feature_branch=feature_branch),
                normalized_version,
                keep_old=args.keep_old,
            )

        if context.is_git and plan.drop_ebuilds:
            drops = [
                *(str(ebuild.path) for ebuild in plan.drop_ebuilds),
                *map(str, plan.drop_cache_paths),
            ]
            status = run(
                [
                    "git",
                    "--literal-pathspecs",
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                    "--ignored",
                    "--",
                    *drops,
                ],
                cwd=context.repo_root,
            )
            if status.stdout:
                raise RuntimeError(f"Refusing to drop files with local changes:\n{status.stdout}")

        render_header(log, args, plan)
        if args.dry_run:
            return render_dry_run(log, args, plan, tree_paths=tree_paths)
        if plan_ref:
            local_exists = git_branch_exists(f"refs/heads/{feature_branch}", context.repo_root)
            git_checkout_branch(
                feature_branch,
                context.repo_root,
                create=not local_exists,
                start_point=plan_ref if not local_exists else None,
            )
            switched_branch = feature_branch != context.original_branch
            if local_exists:
                run(["git", "merge", "--ff-only", plan_ref], cwd=context.repo_root)
                head = run(["git", "rev-parse", "HEAD"], cwd=context.repo_root).stdout.strip()
                if head != plan_ref:
                    raise RuntimeError(f"{feature_branch} changed while preparing the PR update")
        if args.pr:
            preexisting_paths = _snapshot_update_dirs(plan)
        changes_applied = True
        applied_changes = apply_ebuild_update(log, args, plan)
        refreshed_artifacts = update_manifest_and_cache(log, args, plan)

        if args.skip_git or not plan.context.is_git:
            log.rule()
            if args.skip_git:
                log.info("Git operations skipped (--skip-git)")
            else:
                log.warning(f"Not a git repository: {plan.context.pkg_path}")
                log.info("Changes were made but not committed. Run manually from a git repo.")
            log.success("Done!")
            return 0

        log.rule("Git")
        if not should_commit(log, args):
            log.info("Changes not committed")
            return 0
        paths_to_add = collect_paths_to_stage(plan, applied_changes, refreshed_artifacts)

        commit_msg = commit_message_for_applied_changes(plan, applied_changes)

        commit_changes(log, plan, paths_to_add, message=commit_msg)
        commit_completed = True

        if not args.pr:
            log.rule()
            log.success("Done!")
            return 0

        log.rule("Pull Request")
        result = create_or_update_pr(
            log,
            args,
            plan,
            feature_branch=feature_branch,
            existing_pr_ref=existing_pr_ref,
        )
        if result == 0:
            log.rule()
            log.success("Done!")
        return result
    except (CalledProcessError, OSError, OverlayToolsError, RuntimeError, ValueError) as exc:
        log.error(str(exc))
        return 1
    finally:
        cleanup_ok = True
        if args.pr and changes_applied and not commit_completed:
            cleanup_ok = discard_partial_pr_changes(log, plan, preexisting_paths=preexisting_paths)
        if switched_branch and plan.context.original_branch:
            if not cleanup_ok:
                log.warning(
                    "Skipping return to "
                    f"{plan.context.original_branch} because partial PR cleanup failed"
                )
            else:
                try:
                    log.step("branch", f"return to {plan.context.original_branch}")
                    git_checkout_branch(plan.context.original_branch, plan.context.repo_root)
                except (CalledProcessError, OSError) as exc:
                    log.error(
                        "Failed to return to branch "
                        f"{plan.context.original_branch}: {format_git_error(exc)}"
                    )


if __name__ == "__main__":
    sys.exit(main())
