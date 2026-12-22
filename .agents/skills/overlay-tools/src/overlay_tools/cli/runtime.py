"""Select changed ebuilds on the runner before entering the disposable Gentoo environment."""

import subprocess
import sys
from pathlib import Path

from overlay_tools.core.ebuilds import parse_ebuild_filename, select_latest_ebuild
from overlay_tools.core.qa import Report, git_output, package_ebuilds, select_changed


def targets(root: Path, base: str) -> list[Path]:
    report = Report()
    packages = select_changed(root, base, report)
    if report.findings or report.inconclusive:
        raise ValueError(report.findings)
    paths = set(
        git_output(root, ["diff", "--name-only", "-z", "--no-renames", base, "--"])
        .decode()
        .split("\0")
    )
    result = []
    for atom in packages:
        entries = [parse_ebuild_filename(p.relative_to(root)) for p in package_ebuilds(root / atom)]
        entries = [e for e in entries if "9999" not in e.pv]
        changed = [e.path for e in entries if str(e.path) in paths]
        if not changed and (latest := select_latest_ebuild(entries)):
            changed = [latest.path]
        result.extend(changed)
    return result


if __name__ == "__main__":
    failed = []
    for path in targets(Path.cwd(), sys.argv[1]):
        if subprocess.run(
            ["sudo", "bash", ".agents/skills/overlay-tools/docker/run-runtime", path], check=False
        ).returncode:
            failed.append(path)
    if failed:
        sys.exit(f"Runtime failed: {failed}")
