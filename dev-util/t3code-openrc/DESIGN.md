# t3code-openrc design notes

Maintainer notes, not installed. User-facing steps are in `files/README.gentoo-r5`.
Carried over from the guide this package used to install; not re-audited against the scripts.

- Adapter version `1` is independent of upstream T3 versions. No runtime files
  are part of the package image.
- Root never executes a user-owned T3 executable. The root preflight uses `su`
  to run only the fixed packaged helper as the service user.
- On each `run`, the wrapper re-resolves `activeVersion` and execs that
  version's `t3 __service-launcher` (`check` and `initialize` only read or
  write state). OpenRC supervises the launcher with
  bounded respawn; upstream handles self-update and rollback.
- Logs: only after privilege drop does `run` create `userdata/logs` and append
  to `userdata/logs/openrc.log`. Root hooks never create logs, touch files or
  chown user-controlled paths.
- `initialize` requires a non-root uid, validates the executable and matching
  sentinel, and atomically publishes a private protocol-3 state file only if
  none exists (any existing state, including malformed JSON, directories and
  dangling symlinks, is refused). The pinned protocol-4 launcher accepts
  protocol-3 bootstrap state, so fresh setup also works with protocol-3 runtimes.
  Both `check` and `run` accept numeric protocol 3 or 4 and validate the exact
  active version, executable and sentinel. Upstream validates update records
  and owns state writes. `check` makes no files and never executes T3.
- Fixed settings: bind `127.0.0.1`, mode `web`, browser opening off,
  working-directory project bootstrap off, T3's internal Tailscale Serve off.
  The same options are exported to preflight and launch.
- Tailscale: when `t3code_tailscale="true"`, OpenRC is the sole owner of the
  Serve mapping. It supports either a dedicated Tailscale Service
  (`t3code_tailscale_service="svc:<name>"`, defaulting to HTTPS port 443 to
  avoid collisions with node-level ports) or an explicit node-level HTTPS port
  (`t3code_tailscale_https_port`). In dedicated Service mode, `start_pre` also
  verifies that the host is a tagged Tailscale node (`Self.Tags` non-empty)
  before launching the supervisor. `start_post` waits for the loopback
  environment descriptor before creating the HTTPS mapping and reading it back
  (under `.Services[$service]` or top-level `.TCP`/`.Web`); `stop_post` removes
  only the configured handler (`--set-path=/` in Service mode, or the dedicated
  node port). Leaving `t3code_tailscale="false"` allows managing a persistent
  Tailscale Service externally. Readiness retries (`t3code_proxy_retries`, 1 to
  60) use one-second gaps and bounded command timeouts, and failures return a
  nonzero hook result.
- Package tests do not start a live service or exercise an upstream update.
