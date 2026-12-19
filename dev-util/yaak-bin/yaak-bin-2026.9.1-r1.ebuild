# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

inherit unpacker desktop xdg

DESCRIPTION="Desktop API client for REST, GraphQL, and gRPC"
HOMEPAGE="https://yaak.app https://github.com/mountain-loop/yaak"
SRC_URI="https://github.com/mountain-loop/yaak/releases/download/v${PV}/yaak_${PV}_amd64.deb"
S="${WORKDIR}"

LICENSE="MIT"
SLOT="0"
KEYWORDS="~amd64"
REQUIRED_USE="elibc_glibc"

# Upstream .deb is a prebuilt binary; mirror/bindist match other *-bin packages.
RESTRICT="mirror bindist strip"
QA_PREBUILT="
	usr/bin/yaak-app-client
	usr/lib/yaak/*
"

# Libraries the client links directly (scanelf NEEDED).
RDEPEND="
	dev-libs/glib:2
	media-libs/fontconfig
	net-libs/libsoup:3.0
	net-libs/webkit-gtk:4.1
	sys-apps/dbus
	>=sys-libs/glibc-2.34
	virtual/zlib
	x11-libs/cairo
	x11-libs/gdk-pixbuf:2
	x11-libs/gtk+:3
"

src_install() {
	dobin usr/bin/yaak-app-client
	dosym -r /usr/bin/yaak-app-client /usr/bin/yaak

	insinto /usr/lib/yaak
	doins -r usr/lib/yaak/*
	fperms 0755 \
		/usr/lib/yaak/vendored/node/yaaknode \
		/usr/lib/yaak/vendored/protoc/yaakprotoc

	domenu usr/share/applications/yaak.desktop
	insinto /usr/share/icons/hicolor
	doins -r usr/share/icons/hicolor/*

	insinto /usr/share/metainfo
	doins usr/share/metainfo/app.yaak.Yaak.metainfo.xml
}
