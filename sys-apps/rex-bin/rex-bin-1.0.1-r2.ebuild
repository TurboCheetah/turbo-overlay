# Copyright 2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

inherit pam readme.gentoo-r1 shell-completion systemd toolchain-funcs

# Upstream pin, from https://blob.superlogical.com/api/releases/rex/stable
# (the re-pin procedure is in REPIN.md next to this ebuild).
MY_CHANNEL="stable"
MY_PV="${PV/_pre/-preview.}"
MY_COMMIT="fd6318a2a8b1aeb29f554dc25d55aaaa8febbdb0"
MY_URI="https://blob.superlogical.com/download/rex/${MY_CHANNEL}/${MY_COMMIT}"

DESCRIPTION="Rex terminal multiplexer by Superlogical (prebuilt server and CLI)"
HOMEPAGE="https://www.superlogical.com/rex"
SRC_URI="
	amd64? (
		elibc_musl? ( ${MY_URI}/rex-linux-amd64-musl.tar.gz -> ${P}-amd64-musl.tar.gz )
		!elibc_musl? ( ${MY_URI}/rex-linux-amd64.tar.gz -> ${P}-amd64.tar.gz )
	)
	arm64? (
		elibc_musl? ( ${MY_URI}/rex-linux-arm64-musl.tar.gz -> ${P}-arm64-musl.tar.gz )
		!elibc_musl? ( ${MY_URI}/rex-linux-arm64.tar.gz -> ${P}-arm64.tar.gz )
	)
"
S="${WORKDIR}"

LICENSE="all-rights-reserved"
SLOT="0"
KEYWORDS="~amd64 ~arm64"
IUSE="+pam"
RESTRICT="bindist mirror strip"
QA_PREBUILT="usr/bin/rex"

# libpam is dlopen()ed by the login server, so it is not a NEEDED entry.
# app-admin/rex ((R)?ex) installs /usr/bin/rex and bash/zsh completions at
# the same paths.
RDEPEND="
	!app-admin/rex
	acct-group/rex
	acct-user/rex
	pam? ( sys-libs/pam )
"
# fowners in src_install resolves the account on the build host.
BDEPEND="
	acct-group/rex
	acct-user/rex
	sys-libs/ncurses
"
DEPEND="
	acct-group/rex
	acct-user/rex
"

DISABLE_AUTOFORMATTING=1
DOC_CONTENTS="Rex is installed, but no service is enabled yet.

Shared server (one server running as the rex account):

OpenRC:  rc-update add rex default && rc-service rex start
systemd: systemctl enable --now rex.service    (or rex.socket)

Members of the rex group may use /run/rex/server.sock. Add yourself with
\"gpasswd -a <user> rex\" (log in again afterwards), then run:

rex -S /run/rex/server.sock ls
export REX_SERVER=/run/rex/server.sock    # make it the default

The rex account has /sbin/nologin as its shell and Rex starts every terminal
with its account's shell, so terminals on the shared server exit at once
until you give the account a real one. Put this in make.conf and re-emerge
acct-user/rex (a bare \"usermod --shell /bin/bash rex\" is undone the next time
that package is reinstalled):

ACCT_USER_REX_SHELL=\"/bin/bash\"

Command line, extra listeners (Tailscale Serve, built-in Tailscale, ...) and
log settings are configured in /etc/conf.d/rex (OpenRC; default log
/var/log/rex/server.log) or via \"systemctl edit rex.service\" (systemd).

Login server (one server per account; with USE=pam it opens a PAM session per
login, with USE=-pam it only does shadow-based checks and no login session):
edit /etc/rex/accounts.jsonc, which admits nobody as shipped, and enable
rex-login-server instead of rex (OpenRC default log
/var/log/rex-login-server.log). The two services cannot run together. Stopping
rex-login-server leaves the per-account servers it started running under
/run/rex/accounts, and rex refuses to start while that directory exists, so
stop those servers and clear /run/rex (or reboot) before switching back.

On systemd, personal per-user units are also installed (enable with
\"systemctl --user enable --now rex.service\" or \"rex.socket\").

/usr/bin/rex-open (used as BROWSER inside Rex terminals), the system-wide SSH
terminfo fallback (/etc/ssh/ssh_config.d/50-rex.conf), and on native builds
terminfo (xterm-rex / rex) and shell completions (bash/zsh/fish) are installed
automatically (cross-compiled builds skip terminfo and completions). Run
\"rex terminfo setup\" per account to enable TERM=xterm-rex and manage per-host
SSH overrides.

A running server keeps the old binary after an upgrade. Restarting the shared
server ends every session on it; restarting rex-login-server keeps existing
per-account servers running until their sessions end.

Do not also run upstream's \"install.sh --tarball\": it installs
/usr/local/bin/rex, which normally comes before /usr/bin in PATH and would
shadow this package."

src_compile() {
	# Terminfo source and shell completions come from running the binary,
	# which cannot execute when cross-compiling.
	if tc-is-cross-compiler; then
		ewarn "Cross-compiling: xterm-rex terminfo and shell completions will not be installed"
		return
	fi

	local reported
	reported=$(./rex version) || die "./rex version failed"
	[[ ${reported%%$'\n'*} == "rex ${MY_PV}" ]] ||
		die "unexpected version \"${reported%%$'\n'*}\", expected \"rex ${MY_PV}\""
	[[ ${reported} == *"commit: ${MY_COMMIT}"* ]] ||
		die "binary was not built from ${MY_COMMIT}"

	./rex terminfo show > xterm-rex.terminfo || die "./rex terminfo show failed"
	./rex completion bash > rex.bash || die "./rex completion bash failed"
	./rex completion zsh > _rex || die "./rex completion zsh failed"
	./rex completion fish > rex.fish || die "./rex completion fish failed"
}

src_install() {
	dobin rex
	dosym rex /usr/bin/rex-open

	if [[ -s xterm-rex.terminfo ]]; then
		dodir /usr/share/terminfo
		tic -x -o "${ED}/usr/share/terminfo" xterm-rex.terminfo || die "tic failed"
	fi

	if [[ -s rex.bash ]]; then
		newbashcomp rex.bash rex
		dozshcomp _rex
		dofishcomp rex.fish
	fi

	newinitd "${FILESDIR}/rex.initd-2" rex
	newconfd "${FILESDIR}/rex.confd-2" rex
	newinitd "${FILESDIR}/rex-login-server.initd-3" rex-login-server
	newconfd "${FILESDIR}/rex-login-server.confd-2" rex-login-server

	systemd_newunit "${FILESDIR}/rex.service-1" rex.service
	systemd_dounit \
		"${FILESDIR}/rex.socket" \
		"${FILESDIR}/rex-login-server.socket"
	systemd_newunit "${FILESDIR}/rex-login-server.service-1" rex-login-server.service
	systemd_newuserunit "${FILESDIR}/rex-user.service" rex.service
	systemd_newuserunit "${FILESDIR}/rex-user.socket" rex.socket

	insinto /etc/logrotate.d
	newins "${FILESDIR}/rex.logrotate" rex

	insinto /etc/ssh/ssh_config.d
	doins "${FILESDIR}/50-rex.conf"

	insinto /etc/rex
	newins "${FILESDIR}/accounts.jsonc-1" accounts.jsonc

	if use pam; then
		newpamd "${FILESDIR}/rex-login-server.pam-1" rex-login-server
	else
		# No libpam to load: the login server does its own shadow checks.
		# Patch the OpenRC init script's build-time flag (so retained conf.d
		# files also receive --pam=false), the shipped conf.d default, and
		# the systemd unit.
		sed -i -e 's/^rex_pam="yes"$/rex_pam="no"/' \
			"${ED}/etc/init.d/rex-login-server" || die
		sed -i -e '/^[[:space:]]*#/!s/--pam-service rex-login-server/& --pam=false/' \
			"${ED}/etc/conf.d/rex-login-server" \
			"${ED}/etc/init.d/rex-login-server" \
			"${D}$(systemd_get_systemunitdir)/rex-login-server.service" || die
	fi

	# State directory (also the rex account's home) and log directory.
	keepdir /var/lib/rex /var/log/rex
	fowners rex:rex /var/lib/rex /var/log/rex
	fperms 0700 /var/lib/rex
	fperms 0750 /var/log/rex

	readme.gentoo_create_doc
}

pkg_postinst() {
	readme.gentoo_print_elog

	local v
	for v in ${REPLACING_VERSIONS}; do
		if ver_test "${v}" -lt 1.0; then
			ewarn "Upgrading from ${PN}-${v}:"
			ewarn "The OpenRC init scripts switched from start-stop-daemon to"
			ewarn "supervise-daemon. Merge any pending /etc/init.d/rex* updates"
			ewarn "with dispatch-conf/etc-update, then restart the running service"
			ewarn "when ready (\"rc-service rex-login-server restart\" keeps existing"
			ewarn "per-account servers running; \"rc-service rex restart\" ends"
			ewarn "sessions on the shared server). Legacy pre-1.0 daemons remain"
			ewarn "reloadable and stoppable until restarted."
			if use pam; then
				ewarn "Also merge /etc/pam.d/rex-login-server to switch auth/password"
				ewarn "from pam_permit.so to pam_deny.so (matching upstream)."
			fi
			break
		fi
	done

	# /etc/conf.d is config-protected, so an existing file keeps the
	# command line it was installed with and the sed in src_install only
	# reaches new installs. Ignore comments when checking for --pam=false.
	if ! use pam && [[ -f ${EROOT}/etc/conf.d/rex-login-server ]] &&
		! grep -Eq '^[^#]*--pam=false([[:space:]"'"'"']|$)' "${EROOT}/etc/conf.d/rex-login-server"
	then
		ewarn "USE=-pam, and ${EROOT}/etc/conf.d/rex-login-server does not set"
		ewarn "--pam=false in command_args. The stock /etc/init.d/rex-login-server"
		ewarn "appends --pam=false when no --pam option is present, but if"
		ewarn "command_args explicitly sets --pam or --pam=true (or if you keep"
		ewarn "a customized init script), update command_args to --pam=false (or"
		ewarn "merge with dispatch-conf/etc-update) before starting rex-login-server."
	fi

	# Systemd drop-ins are likewise administrator-edited: warn if any
	# overrides ExecStart or explicitly passes --pam/--pam=true without
	# --pam=false (Rex defaults to PAM when the flag is omitted).
	if ! use pam; then
		local dropin
		for dropin in "${EROOT}/etc/systemd/system/rex-login-server.service.d"/*.conf; do
			[[ -f ${dropin} ]] || continue
			if grep -Eq \
					-e '^[[:space:]]*ExecStart[[:space:]]*=[[:space:]]*[^[:space:]]' \
					-e '^[^#;]*--pam(=true)?([[:space:]"'"'"']|$)' "${dropin}" &&
				! grep -Eq '^[^#;]*--pam=false([[:space:]"'"'"']|$)' "${dropin}"
			then
				ewarn "USE=-pam, and systemd drop-in ${dropin} overrides ExecStart"
				ewarn "or enables PAM without --pam=false. Ensure the effective"
				ewarn "ExecStart passes --pam=false before starting rex-login-server."
			fi
		done
	fi
}

pkg_prerm() {
	if [[ -z ${REPLACED_BY_VERSION} ]] &&
		[[ -S ${EROOT}/run/rex/server.sock || -S ${EROOT}/run/rex/login-server.sock ]]
	then
		ewarn "A Rex server is still running. Stop it before the service"
		ewarn "definitions disappear: run \"rc-service rex stop\" or"
		ewarn "\"rc-service rex-login-server stop\" (or on systemd,"
		ewarn "\"systemctl stop rex.socket rex.service\" or"
		ewarn "\"systemctl stop rex-login-server.socket rex-login-server.service\")."
	fi
}
