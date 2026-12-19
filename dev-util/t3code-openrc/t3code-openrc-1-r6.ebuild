# Copyright 2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

inherit readme.gentoo-r1

DESCRIPTION="OpenRC adapter for user-owned T3 Code server runtimes"
HOMEPAGE="https://t3.codes/"
S="${WORKDIR}"

LICENSE="GPL-2"
SLOT="0"
KEYWORDS="~amd64"
IUSE="tailscale"

RDEPEND="
	app-misc/jq[oniguruma]
	net-misc/curl
	sys-apps/coreutils
	sys-apps/openrc
	sys-apps/util-linux[su]
	|| ( sys-libs/glibc sys-libs/musl[-headers-only] )
	tailscale? ( net-vpn/tailscale )
"

src_install() {
	newinitd "${FILESDIR}/t3code.initd-r6" t3code
	newconfd "${FILESDIR}/t3code.confd-r5" t3code

	exeinto /usr/libexec
	newexe "${FILESDIR}/t3code-openrc-r6" t3code-openrc

	local README_GENTOO_SUFFIX="-r5"
	readme.gentoo_create_doc
	# Keep it readable with plain less, as the elog footer invites.
	docompress -x "/usr/share/doc/${PF}/README.gentoo"
}

pkg_postinst() {
	# readme.gentoo_print_elog is silent on upgrades, and -1 and -1-r1 installed
	# the documentation without ever printing it. -1-r2 printed it on a fresh
	# install only, so a host that reached -1-r2 by upgrading from -1 or -1-r1
	# never saw it either. Print it once when replacing any of those.
	#
	# Accepted trade: a host that installed -1-r2 fresh already saw the doc and
	# sees it again on a direct upgrade to -1-r6. The ebuild cannot tell the two
	# -1-r2 cohorts apart, so it prefers a repeat to a silent gap. Upgrades
	# from -1-r3 or later stay quiet.
	local v
	for v in ${REPLACING_VERSIONS}; do
		ver_test "${v}" -le 1-r2 && FORCE_PRINT_ELOG=1
	done
	readme.gentoo_print_elog

	ewarn "Review config-protect updates (dispatch-conf/etc-update) and any custom local wrapper."
	ewarn "No existing service is automatically replaced, enabled, or restarted."
}

pkg_prerm() {
	[[ -z ${REPLACED_BY_VERSION} ]] || return 0

	local pidfile svc
	for pidfile in "${EROOT}/run/t3code.pid" "${EROOT}"/run/t3code[.-]*.pid; do
		[[ -f ${pidfile} ]] || continue
		svc=${pidfile##*/}
		svc=${svc%.pid}
		ewarn "A t3code OpenRC service appears to be running (${pidfile})."
		ewarn "Stop it before removing the service script so any Tailscale Serve"
		ewarn "mapping is cleaned up: rc-service ${svc} stop"
	done
}
