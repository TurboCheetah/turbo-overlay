---
name: overlay-tools
description: Inspect Gentoo overlays, maintain binary ebuilds, check upstream updates, and validate packages with local QA and Docker phase tests.
license: MIT
metadata:
  audience: maintainers
  workflow: gentoo-overlay
aliases:
  - overlay-info
  - check-updates
  - create-ebuild
  - update-ebuild
  - test-ebuild
  - qa-ebuild
---

# Overlay Tools

Maintenance tools for turbo-overlay Gentoo packages.

## Commands

### overlay-info

Start here to identify the checkout and inspect inventory, update exclusions,
and suggested verification commands. Use the launcher from a trusted checkout.
It reads current files and never runs the suggested commands.

```bash
.agents/skills/overlay-tools/bin/overlay-info --overlay-path /path/to/checkout --json
```

Read `checkout.git.status`, list `truncated` counts and `string_truncations`
before acting on the summary. Request `--json --full` for exact values, masks
and complete configuration when needed. Omit `--json` for interactive
inventory tables. The terminal groups overlapping policy entries and hides
unset configuration fields. Use JSON when comparing exact values.
See [the context guide](docs/overlay-info.md) for limits and one-time setup.

### check-updates

Scan packages for available upstream updates.

Read `metadata/update-exclusions.json` as the repository's explicit maintenance
policy. Both retired T3 desktop atoms and `dev-util/t3code-openrc` are excluded.
The OpenRC adapter is locally versioned, not bumped from upstream runtime
releases. `check-updates` omits excluded packages before channel selection or
upstream lookups and prints each atom and reason on stderr, even with `--json`.
This applies to full scans and explicit `--package` targets. A scan with no
eligible updates exits `2`. Daily and weekly workflow schedules remain unchanged.

Policy keys must be exact unversioned `category/package` atoms and values must
be non-empty reason strings. Missing policy means no exclusions. Malformed
JSON, types, atoms, duplicate keys, or reasons fail closed with exit `1` before
network access or writes. Do not infer exclusions from `profiles/package.mask`;
Portage selection and maintenance automation are separate policies.

```bash
# Check all packages
.agents/skills/overlay-tools/bin/check-updates

# Check specific package
.agents/skills/overlay-tools/bin/check-updates -p net-im/goofcord

# JSON output for scripting
.agents/skills/overlay-tools/bin/check-updates --json

# Only nightly-channel packages (the daily CI run)
.agents/skills/overlay-tools/bin/check-updates --channel nightly

# Everything except nightly-channel packages (the weekly CI run)
.agents/skills/overlay-tools/bin/check-updates --exclude-channel nightly
```

If a package is reported as `manual-check`, see
`.agents/skills/overlay-tools/docs/manual-update-checks.md`.

**Options:**

| Flag | Description |
|------|-------------|
| `-p, --package CATEGORY/NAME` | Check specific package only |
| `--channel CHANNEL` | Only check packages whose selected channel matches (repeatable) |
| `--exclude-channel CHANNEL` | Skip packages whose selected channel matches (repeatable) |
| `--json` | Output JSON format |
| `-v, --verbose` | Show detailed progress |
| `--overlay-path PATH` | Path to overlay (default: current directory) |

`--channel` and `--exclude-channel` are mutually exclusive. Both filter on the
channel a package *would be checked on* — derived from the `MY_PV` of its
highest-versioned ebuild: `stable`, `preview`, `dev`, `nightly`, or none.
Packages with no channel marker (no `MY_PV` channel suffix) have channel none,
so `--channel X` drops them and `--exclude-channel X` keeps them. A filter that
matches no package warns on stderr and exits `2`.

**Exit Codes:** `0` = updates available, `1` = errors, `2` = all up-to-date

### create-ebuild

For first-time binary packaging, read [the creator guide](docs/create-ebuild.md).
Run `.agents/skills/overlay-tools/bin/create-ebuild` from the repository root
with an explicit `--overlay-path` and one of `binary-direct`, `binary-deb` or
`binary-appimage-intact`. Preview first. Stdout is a combined report with both
files and follow-up steps. Never redirect it into an ebuild or XML file.
Repeat with `--write` only when package creation is requested. Before automation,
verify a bump changes the download URL or pin the atom in
`metadata/update-exclusions.json`.
Supply maintainer identity and release/license data instead of inferring them.
Treat generated files as incomplete starters. Review layout, dependencies
and redistribution rights before manually generating a Manifest or running
trusted phases. Existing packages are never overwritten; writes require Linux
`renameat2(RENAME_NOREPLACE)` support.

### update-ebuild

Bump ebuild versions with optional PR automation.

`update-ebuild` refuses policy-excluded packages with exit `1` and their reason
before any writes, fetches, branching, commits, or pushes. `--dry-run`, `--pr`,
`--yes`, and `--skip-git` do not override the policy. See
[`README.md`](README.md#repository-update-policy) for the schema and
[the overlay migration guide](../../../README.md#t3-code-desktop-and-openrc)
for desktop migration and adapter ownership. Retain the deprecated desktop
ebuilds and Manifests; do not automatically uninstall existing packages.

```bash
# Version bump
.agents/skills/overlay-tools/bin/update-ebuild -y -v 1.2.3 media-video/hayase-bin

# With MY_PV mapping
.agents/skills/overlay-tools/bin/update-ebuild -y -v 1.2.3_p00 -m "1.2.3.stable_00" category/package

# Dry run
.agents/skills/overlay-tools/bin/update-ebuild -n -v 2.0.0 net-im/goofcord

# Create PR automatically (--pr implies -y)
.agents/skills/overlay-tools/bin/update-ebuild --pr -v 3.68.0_pre -m "3.68.0" media-video/lossless-cut
```

**Options:**

| Flag | Description |
|------|-------------|
| `-v, --version VERSION` | New version (required) |
| `-m, --my-pv MY_PV` | Set MY_PV for upstream version mapping |
| `-n, --dry-run` | Preview changes without applying |
| `-s, --skip-git` | Skip git operations |
| `-l, --lenient` | Allow non-standard version formats |
| `-k, --keep-old` | Keep old ebuild |
| `--skip-manifest` | Skip the Manifest update. In a Git checkout, pair with `--skip-git`. |
| `-y, --yes` | Auto-commit without prompting |
| `--pr` | Create PR after committing (implies -y) |
| `--base BRANCH` | Base branch for PR |
| `--branch BRANCH` | Override feature branch name |
| `--draft` | Create PR as draft |
| `--upstream-url URL` | Upstream release URL for PR body |

Normal bumps retain two previous non-live ebuilds plus the new version, three
total. Live ebuilds are retained separately. `OVERLAY_TOOLS_KEEP_VERSIONS`
overrides the total non-live retention count with a positive integer.

When `--pr` finds an open update PR, it fetches the PR branch and uses its
latest ebuild as the template for a newer release. The branch's versions
count toward retention. Requests for the same or an older version are skipped.
`--pr --dry-run` previews the same source as an actual update without checking
it out. It uses the base branch when there is no open PR.
Created and updated PRs get the `Meta: Package Update` label.
If the local copy has unpublished commits, the command reports an error and
preserves those commits for manual recovery.

### qa-ebuild

Run local read-only QA before a phase test. Use a trusted launcher and pass the
checkout under review explicitly. For automation, request `--json` and inspect
`status`, `findings`, `package_coverage` and `skipped` even on a pass. Terminal
tables show common coverage, per-package exceptions and reasons for skipped
checks. Read the skipped checks even when the status panel says PASS.

```bash
.agents/skills/overlay-tools/bin/qa-ebuild --overlay-path /path/to/pr-checkout category/package
.agents/skills/overlay-tools/bin/qa-ebuild --overlay-path /path/to/pr-checkout --all --json
.agents/skills/overlay-tools/bin/qa-ebuild --overlay-path /path/to/pr-checkout --changed-since origin/master --json
```

Read [the QA contract](docs/qa-ebuild.md) before interpreting a result. Exit `0`
allows advisory findings. Error findings exit `1`. Inconclusive work takes
precedence and exits `2`, including empty scans without findings.
Remote DIST bytes and expanded metadata are unchecked.
The default command reuses the existing tools `.venv`; it never resolves
dependencies, sources package code or regenerates caches or Manifests. Missing
environment is inconclusive. Provision it once as a separate setup step, not
during a scan, using the command in [the README](README.md#read-only-local-qa).
Thin Manifests do not require local records; in thin mode an unrecorded AUX file
receives path validation only, not content or checksum checks. Do not repair
baseline caches merely to make this check green.

Keep the integrations distinct. The verbose `qa-ebuild-info` pre-commit hook is
informational and displays the authoritative QA status while its wrapper exits
`0`. The separate `qa-ebuild.yml` workflow runs `qa-ebuild-check --changed-since REF`.
Findings and environment failures give a nonzero exit. A clean selection with
no current targets prints `not applicable: no package targets changed`.
Shared layout, profile and eclass changes select all current packages, as does
an initial push. Each QA push uses a separate concurrency group to preserve
its own diff check. Runs for the same PR can still supersede each other.
Keep GitHub inputs in step environment variables and replay the actual workflow
body when changing this integration. Neither hook nor CI enables pkgcheck.
`--pkgcheck` is a separate trusted-code opt-in. External pkgcheck/pkgcore may source
ebuilds and write metadata caches, so the default no-execution/read-only guarantee
does not extend to that opt-in.

### test-ebuild

Run a specific version through real Portage phases in a disposable Gentoo
container. Build dependencies are emerged inside the container first. This is
not a host `emerge` and does not test runtime dependencies.

```bash
.agents/skills/overlay-tools/bin/test-ebuild --build \
  --overlay-path /path/to/pr-checkout \
  --package-checks \
  dev-util/t3code-openrc/t3code-openrc-1-r6.ebuild
```

**Options:**

| Flag | Description |
|------|-------------|
| `EBUILD` | Exact `category/package/package-version.ebuild` path (required) |
| `--overlay-path PATH` | Overlay checkout to mount read-only (default: this repo) |
| `--build` | Rebuild the image with a fresh stage3 and Portage snapshot |
| `--expect STAGED_PATH` | Require a relative path in the install image (repeatable) |
| `--package-checks` | Apply the mounted checkout's checks for this exact revision |
| `--expect-executable PATH` | Check the resolved regular file for execute bits |
| `--expect-type TYPE:PATH` | Check the entry itself for file, directory or symlink |
| `--expect-mode MODE:PATH` | Require exact octal permissions on the resolved target |
| `--expect-link-target PATH=TARGET` | Compare the stored symlink text literally |
| `--expect-resolved-link PATH` | Resolve the symlink inside the staged image |

Use the exit code for automation. Interactive runs show the target, requested
check count and Docker result. Update `metadata/test-assertions.json` when
adding or dropping a covered revision.

Build once (`--build`); subsequent calls reuse the local Docker image and exit 2
if it is missing. `docker/run-ebuild` is mounted from the checkout on each run,
so script changes do not need a rebuild. Use an
explicit PR checkout path rather than whichever branch happens to be current.
The overlay is bind-mounted read-only and copied inside the container into a
world-readable tree (without `.git` or `.venv`), so host permissions such as a
umask 077 checkout do not matter; Portage's distfiles, workdir and image
are ephemeral. An exit code of zero means fetch/Manifest validation and
unpack→install phases succeeded and the requested staged paths exist. It does
**not** prove that RDEPEND is complete, the package is installed, or its GUI
runs. A bare stage3 may report unresolved sonames for dependencies that would
be supplied by a real `emerge`. Build phases run without Portage's network
sandbox, so network access during `src_compile` is not caught. Only run trusted
ebuilds: Docker does not make untrusted build scripts safe.

**Exit Codes:** `0` = phases and assertions passed, `1` = build dependencies
failed to install, or a phase or assertion failed, `2` = invalid arguments or
overlay, missing Docker, image not built or failed to build, or container setup
failure (repos.conf, overlay registration), `127` = `uv` is not installed. Other
non-zero codes come from `docker run` itself (e.g. `137` if the container is
killed).

For executable permissions, entry types, exact modes, stored link text or
image-rooted resolved links, read
[the staged assertion guide](docs/staged-assertions.md). Add `--package-checks`
only when the exact versioned atom has reviewed builtin assertions in
`metadata/test-assertions.json`. It does not discover or execute repository
scripts. These checks never launch staged payloads and do not change legacy
`--expect` final dangling-link presence semantics.

### Review new PRs

The [PR autopilot](autopilot/README.md) holds the webhook filter, stable-state
monitor, fail-closed merge gate, and tests. Its review policy is in
[`turbo-overlay-pr-autopilot`](../turbo-overlay-pr-autopilot/SKILL.md).
It does not process PRs created before its local activation baseline.
Secrets, webhook registration, cron schedule, and state stay outside Git.

## Requirements

- **uv** - Install: `curl -LsSf https://astral.sh/uv/install.sh | sh`
- **Docker** (`test-ebuild` only) - https://docs.docker.com/engine/install/

## Environment Variables

| Variable | Description |
|----------|-------------|
| `GITHUB_TOKEN` | GitHub API token for higher rate limits |

## Update workflow

1. Run `.agents/skills/overlay-tools/bin/check-updates --json` and review the package's update policy.
2. Preview the bump with `.agents/skills/overlay-tools/bin/update-ebuild -n -v X.Y.Z category/package`.
3. Apply the requested bump locally or use `--pr` when publishing a PR is requested.
4. Run `.agents/skills/overlay-tools/bin/qa-ebuild --overlay-path /path/to/pr-checkout --json category/package`.
5. For trusted changes, run `pkgcheck scan -f latest category/package` in the
   target checkout and phase-test the exact ebuild with
   `.agents/skills/overlay-tools/bin/test-ebuild`.

Host installation is a separate operation. Only run `emerge` when requested.

## Version Format Reference

| Gentoo Format | Meaning |
|---------------|---------|
| `1.2.3` | Standard release |
| `1.2.3_p1` | Patch release |
| `1.2.3_pre` | Pre-release |
| `1.2.3_alpha1` | Alpha |
| `1.2.3_beta2` | Beta |
| `1.2.3_rc1` | Release candidate |
