# Runtime check

The runtime workflow tests the PR head against its merge base, or the pushed
commit against the previous master tip. It uses QA's package selection. Each
changed non-live ebuild runs. A package selected only by shared files, cache,
metadata or a deletion runs its newest surviving non-live version. An empty
selection succeeds. For a fork, a maintainer must review the changes and test
them on a branch in this repository.

## Reproduce locally

Use a trusted checkout with Docker and a new results directory outside it.
The checkout supplies the scripts and ebuilds that run as container root.

```bash
.agents/skills/overlay-tools/bin/test-ebuild --build --runtime /tmp/hex-results \
  app-accessibility/hex-bin/hex-bin-3.9.1.ebuild
```

Omit `--build` to reuse a current tester image. The stage3 may need to
compile Xvfb and Mesa with lavapipe. The disposable Portage runner already
includes these. Both run `docker/run-runtime`, which registers a readable
copy, refreshes the Gentoo tree, selects the desktop profile and builds the
exact overlay target. Dependencies use signed Gentoo binaries when version
and USE flags match, and compile otherwise. `>>> Emerging (` lines without
`binary` show what compiled. They are in `runtime.log`, except local Xvfb and
Mesa setup, which prints only to the terminal. If a large package compiled,
compare its USE flags with the `USE:` lines for the same version in the binhost
index under `/var/cache/edb/binhost`, then set matching flags in the
`package.use/binhost` line of `run-runtime`. Never run that script on the host.

Read `runtime.log`, `launch.log` and the Xvfb framebuffer `screen.xwd` under
the ebuild's relative path in the results directory. For example, use
`ffmpeg -i screen.xwd screen.png`. `install_only` and `exempt` packages only
write `runtime.log`. CI keeps artifacts for five days, except for forks.
The audit resolves ELF NEEDED entries against embedded search paths and the
loader cache. It checks installed owners against the target and system
packages and their installed runtime dependencies. New library strings
compared with the previous staged image are advisory. An unavailable older
image produces a warning. AppImage contents are exercised at launch.

## Add a package

Add an exact category/package key in `metadata/runtime.json`. A missing key
fails the job. Use an argv array, environment object, timeout in seconds
(1–300), and one readiness condition.

```json
"category/package": {
  "command": ["program", "--version"],
  "env": {},
  "timeout": 15,
  "output": "program [0-9]"
}
```

* `output` requires matching combined output and exit zero.
* `window` matches a visible X title or class for five seconds. Inspect the
  capture to confirm the application rendered.
* `survive` requires a running process for that many seconds, below the timeout.

Use `APPIMAGE_EXTRACT_AND_RUN=1` for AppImages. Document any container-only
sandbox exception in `reason`. For services and accounts use
`{"install_only": "why launch is inappropriate"}`. Reserve
`{"exempt": "why installation is inappropriate"}` for retired packages.

## Runner routing

The `portage` image is itself the disposable environment: rootless Podman
starts a container for one job, then deletes it, so root in a job is not host
root. The image supplies uv, gh, jq, Xvfb, xdotool, dbus and lavapipe. The
`runs-on` conditions are routing, not access control, because a fork can edit
them. The host enforces access before any step runs: it looks up the assigned
run through the GitHub API and refuses forks and unverifiable jobs. The
`-main` runners accept only master.

Set the repository variable `RUNNER_LABEL` to `gentoo` to use the Ubuntu
images with the `gentoo` and `gentoo-main` labels. Delete it to restore
GitHub-hosted Ubuntu. Native Portage jobs still require `portage` and
`portage-main`. Keep Pullfrog hosted. Require the stable `Runtime check`
job in the master ruleset after the workflow lands.
