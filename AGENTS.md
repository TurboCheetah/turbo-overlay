# AGENTS.md - turbo-overlay Development Guide

This file contains essential information for agentic coding agents working in this Gentoo overlay.

---

## Project Overview

**turbo-overlay** - Gentoo overlay (package definitions for Portage)
- Architecture: amd64
- EAPI: 8 (all ebuilds)
- Master repository: gentoo

Read the tracked package directories for the current inventory rather than relying on a static package count. T3 desktop packages are retained for migration; `dev-util/t3code-openrc` is the maintained service adapter.

---

## Build/Test/Lint Commands

```bash
# Read-only local QA with a trusted, provisioned launcher. Inspect skipped checks.
.agents/skills/overlay-tools/bin/qa-ebuild --overlay-path . --changed-since origin/master --json

# QA validation (entire overlay)
pkgcheck scan .

# QA validation (specific package; checks latest version per slot to avoid
# intentional retention warnings for older rollback versions)
pkgcheck scan -f latest category/package

# Update Manifest checksums
ebuild category/package-name-version.ebuild manifest

# Build and install (Gentoo system)
emerge --ask --verbose --oneshot category/package

# Run tests (if src_test defined)
FEATURES="test" ebuild path/to/ebuild test

# Step-by-phase build
ebuild path/to/ebuild clean setup unpack prepare configure compile install
```

---

## Overlay Maintenance Tools

Located at `.agents/skills/overlay-tools/`. Requires [uv](https://github.com/astral-sh/uv).

Inspect checkout identity, inventory and exclusions with
`.agents/skills/overlay-tools/bin/overlay-info --overlay-path . --json`.
Check truncation counts before relying on a list or value. Add `--full` for
complete lists and configuration. See the [context guide](.agents/skills/overlay-tools/docs/overlay-info.md).

### Check for Updates

```bash
# Check all packages for upstream updates
.agents/skills/overlay-tools/bin/check-updates

# Check specific package
.agents/skills/overlay-tools/bin/check-updates -p net-im/goofcord

# JSON output (for scripting)
.agents/skills/overlay-tools/bin/check-updates --json
```

### Create a Binary Package

Use [create-ebuild](.agents/skills/overlay-tools/docs/create-ebuild.md) to
preview a new binary ebuild and metadata.xml. Only `--write` creates files.
Review the starter before generating its Manifest and cache.

### Bump Package Version

```bash
# Version bump
.agents/skills/overlay-tools/bin/update-ebuild -y -v 1.2.3 category/package

# With MY_PV mapping (when the upstream version string differs from PV)
.agents/skills/overlay-tools/bin/update-ebuild -y -v 1.2.3_p00 -m "1.2.3.stable_00" category/package

# Dry run to preview
.agents/skills/overlay-tools/bin/update-ebuild -n -v 2.0.0 net-im/goofcord

# Create PR automatically (--pr implies -y)
.agents/skills/overlay-tools/bin/update-ebuild --pr -v 3.68.0_pre -m "3.68.0" media-video/lossless-cut
```

Add a [launch recipe, or `install_only` with a reason,](.agents/skills/overlay-tools/docs/runtime.md) for every new package.

### Phase-Test an Ebuild (Docker)

```bash
# --build (re)builds the stage3 image from scratch; omit it to reuse the image
.agents/skills/overlay-tools/bin/test-ebuild --build \
  --package-checks \
  dev-util/t3code-openrc/t3code-openrc-1-r6.ebuild

# Test a PR checkout instead of this repo
.agents/skills/overlay-tools/bin/test-ebuild --overlay-path /path/to/pr-checkout \
  category/package/package-version.ebuild
```

Use `--package-checks` for exact revisions in `metadata/test-assertions.json`.
See [staged assertions](.agents/skills/overlay-tools/docs/staged-assertions.md)
for explicit file type, mode, executable and symlink checks.

The runner installs build dependencies, then runs fetch/Manifest validation and
unpack→install; it does not install runtime dependencies or run the app. Only use it on trusted ebuilds.

### T3 Code update ownership

T3 desktop packages are deprecated. Respect `metadata/update-exclusions.json`
before checking or bumping versions. Portage owns the OpenRC adapter only;
upstream manages the per-user runtime.

### Manually pinned packages

`sys-apps/rex-bin` is re-pinned by hand; see `sys-apps/rex-bin/REPIN.md`.

### Automated Updates (GitHub Actions)

The workflow at `.github/workflows/check-updates.yml` runs on two schedules: daily (06:37 UTC) for nightly-channel packages (`check-updates --channel nightly`) and weekly on Sunday (07:07 UTC) for every other channel (`--exclude-channel nightly`). A manual dispatch checks all packages unless the `channel` / `exclude_channel` inputs are supplied.

### Linting & Type Checking

`overlay-tools` uses [ruff](https://docs.astral.sh/ruff/) (lint + format) and [ty](https://docs.astral.sh/ty/) (type checker) — `mypy` is not used. Both are pinned in `.agents/skills/overlay-tools/pyproject.toml` under `[dependency-groups].dev` (install with `uv sync --group dev` in that directory). Pre-commit hooks in `.pre-commit-config.yaml` run ruff and ty automatically on commit.

```bash
# Lint and format overlay-tools
cd .agents/skills/overlay-tools
uv run ruff check .
uv run ruff format .
uv run ty check src
uv run pytest -q

# Run pre-commit on the whole repo (from repo root).
# pre-commit is installed under .agents/skills/overlay-tools/.venv when you
# run `uv sync --group dev`; invoke it via `uv run` so PATH resolves
# correctly without a global pre-commit install.
cd .agents/skills/overlay-tools && uv run pre-commit run --all-files
# or, from the repo root, with PATH adjusted:
#   PATH="$PWD/.agents/skills/overlay-tools/.venv/bin:$PATH" pre-commit run --all-files
```

`pre-commit install` (to enable the git hook) is also run from inside that
venv:

```bash
cd .agents/skills/overlay-tools && uv run pre-commit install
```

Ruff rules enabled: `E`, `F`, `I`, `UP`, `B`, `SIM` (via `extend-select` in
`pyproject.toml`). Line length: 100. Target: Python 3.11+. The same checks
run in CI via `.github/workflows/ci.yml`.

---

## Code Style Guidelines

### Variable Declaration Order (Strict)
```bash
# Copyright header (required)
# Copyright 1999-202X Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

inherit eclass1 eclass2 eclass3

MY_PV="custom-version"
DESCRIPTION="Short description (max 80 chars)"
HOMEPAGE="https://example.com"
SRC_URI="https://example.com/${P}.tar.gz"
S="${WORKDIR}"

LICENSE="license-name"
SLOT="0"
KEYWORDS="~amd64"
IUSE="+flag -otherflag"
RESTRICT="mirror bindist strip"
QA_PREBUILT="opt/${PN}/*"

RDEPEND="category/pkg-name"
BDEPEND="build-tool"
DEPEND="${RDEPEND}"
```

### Formatting Rules
- Indent with **ONE TAB** per level
- Use `${variable}` not `$variable`
- Conditions: `[[ ... ]]` not `[ ... ]`
- Line length: Keep under 80-100 chars

### Documentation Placement
- Package-specific procedures and notes (re-pin recipes, upgrade steps, quirks)
  live beside the package in `<category>/<package>/`. `AGENTS.md` carries
  conventions and at most a one-line pointer.
- User-facing post-install information comes from `readme.gentoo` / elog, not
  from a hand-written guide installed with `dodoc`.

### Generated Files
- `Manifest` and `metadata/md5-cache/` are generated output. Regenerate them
  with the tools (`ebuild ... manifest`, then `egencache --update`), in that
  order.
- Never hand-edit a cache line to match what other packages look like. If a
  regeneration produces an ordering-only diff, commit the generated output;
  matching style by hand desynchronises the file from its generator.
- For a worktree, point the repo name at it with `--repositories-configuration`
  rather than editing repo config.

### Import/Inherit Patterns
```bash
# Binary packages (.deb, .pkg.tar.zst, AppImage)
inherit unpacker desktop xdg

# Source packages with meson
inherit meson multilib-minimal

# Live VCS packages
inherit git-r3

# Multilib support (32-bit + 64-bit)
MULTILIB_COMPAT=(abi_x86_{32,64})
```

---

## Binary Package Guidelines

### Common Eclasses
```bash
inherit unpacker desktop xdg
```

### Installation Pattern
```bash
src_install() {
    # Install to /opt
    insinto /opt/${PN}
    doins -r opt/${PN}/*
    fperms 0755 /opt/${PN}/${PN}

    # Symlink to PATH
    dosym ../opt/${PN}/${PN} /usr/bin/${PN}

    # Desktop integration
    domenu "${WORKDIR}/usr/share/applications/${PN}.desktop" || die "message"
    doicon -s 512 icon.png || die "message"
}

pkg_postinst() {
    xdg_desktop_database_update
    xdg_mimeinfo_database_update
    xdg_icon_cache_update
}

pkg_postrm() {
    xdg_desktop_database_update
    xdg_mimeinfo_database_update
    xdg_icon_cache_update
}
```

### QA Requirements (Mandatory)
```bash
RESTRICT="strip"
QA_PREBUILT="opt/${PN}/*"  # For /opt packages
QA_PREBUILT="usr/bin/${PN}-bin"  # For single binaries
```

### Archive Handling
- `.deb`: `inherit unpacker` + `unpacker_src_unpack`
- `.pkg.tar.zst`: `inherit unpacker` (needs `app-arch/zstd` in BDEPEND)
- AppImage: Direct install via `newbin`, depend on `sys-fs/fuse:0`

---

## AppImage Package Pattern

```bash
SRC_URI="https://github.com/mifi/lossless-cut/releases/download/v${PV}/LosslessCut-linux-x86_64.AppImage -> ${P}.AppImage"
S="${WORKDIR}"
RESTRICT="strip"
QA_PREBUILT="usr/bin/losslesscut-bin"

RDEPEND="
    sys-fs/fuse:0
    dev-libs/expat
    dev-libs/glib:2
    # ... standard Electron dependencies
"

src_install() {
    newbin "${DISTDIR}"/${P}.AppImage losslesscut-bin
    domenu "${FILESDIR}"/no.mifi.losslesscut.desktop
    doicon "${FILESDIR}"/no.mifi.losslesscut.svg
    insinto /usr/share/metainfo
    newins "${DISTDIR}"/${P}-metainfo.xml no.mifi.losslesscut.appdata.xml
}
```

**Key requirements**: `sys-fs/fuse:0`, `RESTRICT="strip"`, `QA_PREBUILT`

---

## Live Package (9999) Pattern

```bash
if [[ ${PV} == "9999" ]]; then
    EGIT_REPO_URI="https://github.com/user/repo.git"
    EGIT_SUBMODULES=()
    inherit git-r3
    SRC_URI=""
    KEYWORDS="-* ~amd64"
else
    SRC_URI="https://github.com/user/repo/archive/v${PV}.tar.gz -> ${P}.tar.gz"
    KEYWORDS="~amd64"
    S="${WORKDIR}/repo-${PV}"
fi

# For multilib live packages
MULTILIB_COMPAT=(abi_x86_{32,64})
inherit meson multilib-minimal git-r3
```

---

## Multilib Pattern

```bash
MULTILIB_COMPAT=(abi_x86_{32,64})

inherit meson multilib-minimal

RDEPEND="
    >media-libs/vulkan-loader-1.1:=[${MULTILIB_USEDEP},layers]
    x11-libs/libX11[${MULTILIB_USEDEP}]
"

multilib_src_configure() {
    meson_src_configure
}

multilib_src_compile() {
    meson_src_compile
}

multilib_src_install() {
    meson_src_install
}

multilib_src_install_all() {
    dodoc "${S}/config/example.conf"
}
```

---

## Dependencies and USE Flags

### Conditional Dependencies
```bash
RDEPEND="
    >=category/pkg-1.0
    useflag? ( category/optional-pkg )
    !conflictflag? ( !category/conflicting-pkg )
    reshade-shaders? ( dev-util/reshade-shaders )
"
```

### USE Flag Documentation
USE flags documented in `metadata.xml`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE pkgmetadata SYSTEM "https://www.gentoo.org/dtd/metadata.dtd">
<pkgmetadata>
    <maintainer type="person">
        <email>dev@turbo.ooo</email>
        <name>turbo</name>
    </maintainer>
    <use>
        <flag name="reshade-shaders">Install <pkg>dev-util/reshade-shaders</pkg>.</flag>
    </use>
    <upstream>
        <remote-id type="github">DadSchoorse/vkBasalt</remote-id>
    </upstream>
</pkgmetadata>
```

---

## Helper Functions

### Installation Functions
```bash
dobin binary-name              # Install to /usr/bin, set executable
doins -r directory/          # Copy directory recursively
newbin source-filename target-name  # Install with rename
newins source-filename target-name  # Install file with rename
insinto /target/path          # Set destination for doins
dodoc file1 file2            # Install documentation
domenu desktop-file          # Install .desktop file
doicon -s 512 icon-file     # Install icon with size
```

### Links and Permissions
```bash
dosym /path/to/target /path/to/link    # Create symlink
dosym -r /opt/app/bin/app /usr/bin/app  # Relative symlink (EAPI 8)
fperms 0755 /path/to/file              # Set permissions
```

### Messaging
```bash
einfo "Information message"
ewarn "Warning message"
eerror "Error message"
die "Fatal error description"  # Exit with error
```

---

## Version Patterns

### Suffixes
- `_pre`: Pre-release (e.g., `1.2_pre`)
- `_p`: Patch/snapshot (e.g., `1.2_p03`)
- `_rc`: Release candidate (e.g., `1.0_rc1`)
- `9999`: Live/VCS version (git HEAD)
- `-rN`: Gentoo revision (ebuild-only changes, e.g., `1.0-r1`)
- `-bin`: Pre-compiled binaries

### Version Bumps vs Revisions
- Bump: `foo-1.1.ebuild` → `foo-1.2.ebuild` (upstream source changed)
- Revision: `foo-1.1.ebuild` → `foo-1.1-r1.ebuild` (ebuild-only changes)

### Version Retention Policy
**Keep two previous non-live versions plus the new version, three total by default.** Live ebuilds are retained separately. `OVERLAY_TOOLS_KEEP_VERSIONS` overrides the total non-live retention count and must be a positive integer.

When adding a new version:
1. Add the new version ebuild
2. Update the Manifest
3. If adding the new ebuild exceeds the configured total, remove the oldest non-live versions and their matching metadata-cache entries until the total is met
4. Commit message format when dropping: `category/package: add X.Y.Z, drop A.B.C`

The default leaves two previous non-live ebuilds available for rollback.

---

## EAPI 8 Features

### New Features
- **IDEPEND**: Install-time dependencies (for `pkg_postinst` tools)
- **dosym -r**: Create relative symlinks automatically
- **Selective fetch/mirror**: `fetch+` and `mirror+` prefixes in `SRC_URI`
- **Bash 5.0**: Use Bash 5.0 features
- **Accumulated RESTRICT/PROPERTIES**: Now accumulated across eclasses

### Deprecated Features
- Use `use` not `useq`/`hasq`
- `PATCHES` cannot pass options (e.g., `-p0`)
- 7z/RAR not in native `unpack` (use `unpacker.eclass`)

---

## Git Workflow and Commit Messages

### Commit Message Format
```
category/package: add 1.2.3

Body (optional, 72-char wrap).

Signed-off-by: Name <email@example.com>
```

### Common Prefixes
- `add`: New version
- `drop`: Remove old version
- `version bump`: Update version
- `fix`: Bug fix
- `update metadata`: metadata.xml changes

### Example from this overlay
```
media-video/lossless-cut: add 3.70.1, drop 3.67.2
```

---

## Overlay Metadata

### Required Files
- `metadata/layout.conf`: Defines `masters = gentoo`
- `profiles/repo_name`: Repository name (`turbo-overlay`)
- `Manifest`: File hashes (BLAKE2B and SHA512)
- `metadata.xml`: Per-package metadata (maintainer, USE flags, upstream)

### Repository Structure
```
turbo-overlay/
├── metadata/
│   ├── layout.conf
│   └── md5-cache/
├── profiles/
│   ├── repo_name
│   └── updates/
├── licenses/
│   └── OSL-3.0
└── categories/
    └── package-name/
        ├── package-name-version.ebuild
        ├── Manifest
        ├── files/
        └── metadata.xml
```

---

## Known Issues / Deferred Work

### Electron `.deb` packaging
- **net-im/goofcord** and **media-video/hayase-bin** follow the GURU/gentoo
  `chromium-2` template (as used by `net-im/discord` and GURU
  `net-im/vesktop-bin`): locale pruning, `CONFIG_CHECK`, setuid sandbox via
  `4711`, and `QA_PREBUILT="*"`. No shared Electron eclass.

### Migrations
- **deprecated/vesktop-bin** was removed. Users should install `net-im/vesktop` from the GURU overlay (see `README.md`).
- **x11-terms/warp** was removed (see `README.md`).

---

## Quick Reference

### Adding New Binary Package
1. Create category directory if needed
2. Create package directory: `category/package-name/`
3. Write ebuild with EAPI 8 header
4. Add `metadata.xml` with maintainer info
5. Add `files/` subdirectory for assets
6. Run `ebuild path/to/ebuild manifest`
7. Test with `pkgcheck scan -f latest category/package-name`

### Common Commands
```bash
# Manifest update
ebuild path/to/ebuild manifest

# QA scan current package
pkgcheck scan -f latest category/package

# Install test
emerge -1v package-name

# View package info
emerge --info package-name
```

---

## External Documentation

- **Devmanual**: https://devmanual.gentoo.org/
- **Policy Guide**: https://projects.gentoo.org/qa/policy-guide/
- **EAPI 8 Spec**: https://projects.gentoo.org/pms/8/pms.html
- **Eclass Reference**: https://devmanual.gentoo.org/eclass-reference/
- **GLEP 66**: Commit message format
- **pkgcheck**: https://pkgcore.github.io/pkgcheck/
