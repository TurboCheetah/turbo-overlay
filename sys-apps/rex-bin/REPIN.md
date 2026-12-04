# Re-pinning sys-apps/rex-bin

Maintainer notes. This file is not installed.

`rex-bin` is a closed-source prebuilt pinned to one upstream release commit, so
it is excluded from update automation (`metadata/update-exclusions.json`) and
re-pinned by hand. Upstream publishes the `stable`, `preview`, and `snapshot`
channels; `rex-bin` tracks `stable` by default.

## Bump

1. Read the latest stable release:

   ```sh
   curl -fsS https://blob.superlogical.com/api/releases/rex/stable | python3 -m json.tool | head -8
   ```

   `version` is e.g. `1.0.2` and `commit` is a 40-hex SHA. (For a `preview`
   release such as `1.0.2-preview.1`, set `MY_CHANNEL="preview"` and use
   `PV` `1.0.2_pre1`; `MY_PV="${PV/_pre/-preview.}"` handles both.)

2. From the overlay root, copy `sys-apps/rex-bin/rex-bin-<old>.ebuild` to the
   new `PV` and set `MY_COMMIT` (and `MY_CHANNEL` if switching channels).
   `MY_PV` and `SRC_URI` follow from `PV`, `MY_CHANNEL`, and `MY_COMMIT`.

3. The four distfiles are the `artifacts[]` entries named
   `rex-linux-{amd64,arm64}{,-musl}.tar.gz`, fetched from
   `https://blob.superlogical.com/download/rex/<channel>/<commit>/<filename>`.
   Ignore the `.zip`, darwin, windows and freebsd entries.

4. Generate the Manifest, which fetches all four:

   ```sh
   ebuild sys-apps/rex-bin/rex-bin-<new>.ebuild manifest
   ```

   Then compare each distfile with upstream's own checksum before trusting it:
   `sha256sum "$(portageq envvar DISTDIR)/rex-bin-<new>-<arch>[-musl].tar.gz"`
   against `artifacts[].sha256` for the matching `filename`.

## Order matters

Manifest first, then `md5-cache`, then `pkgcheck`:

```sh
egencache --repo turbo-overlay --update sys-apps/rex-bin
pkgcheck scan -f latest sys-apps/rex-bin
```

`egencache` needs the checkout to be the configured `turbo-overlay` repository;
for a worktree, pass `--repositories-configuration` pointing that name at it.
Regenerating the cache before the Manifest fails on the stale ebuild hash.

## Safety net and retention

A native build runs `rex version` and dies unless it reports the pinned version
and commit. A cross-compile cannot run the binary, so it skips that check, the
terminfo entry, and shell completions.

Keep the previous versions per the retention policy in `AGENTS.md`. Commit as
`sys-apps/rex-bin: add 1.0.2`.

## Snapshot channel

The snapshot version string (`1.0.2-snapshot.<n>`) does not follow the preview
scheme. It needs `MY_CHANNEL="snapshot"`, `MY_PV` set to the version token after
`rex ` on the first line of `rex version` (matching the JSON `version` field,
e.g. `1.0.2-snapshot.2940`), and `MY_COMMIT` set.
