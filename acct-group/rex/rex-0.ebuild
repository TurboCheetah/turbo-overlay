# Copyright 2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

inherit acct-group

DESCRIPTION="Group for the Rex terminal multiplexer shared server"

KEYWORDS="amd64 arm64"

# Dynamic GID: nothing is reserved for this overlay in baselayout's
# uid-gid.txt, so -1 lets acct-group.eclass allocate a dynamic GID.
ACCT_GROUP_ID=-1
