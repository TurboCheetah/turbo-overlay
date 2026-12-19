"""Public CLI for local read-only QA."""

import argparse
import json
import sys
from typing import NoReturn

from overlay_tools.core.logging import terminal_console
from overlay_tools.core.qa import (
    QAInputError,
    Report,
    run_local,
    run_pkgcheck,
    select_all,
    select_changed,
    select_explicit,
    validate_root,
)


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise QAInputError(message)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    report = Report()
    parser = Parser(
        description="Read-only local QA; does not verify remote DIST bytes", allow_abbrev=False
    )
    parser.add_argument("targets", nargs="*")
    parser.add_argument("--overlay-path", required=True)
    parser.add_argument("--json", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--all", action="store_true")
    selection.add_argument("--changed-since", metavar="REF")
    parser.add_argument("--pkgcheck", action="store_true")
    try:
        args = parser.parse_args(arguments)
        if args.pkgcheck:
            for item in report.skipped:
                if item["check"] == "pkgcheck":
                    item["reason"] = "Requested but selection or local QA did not complete"
        if args.targets and (args.all or args.changed_since is not None):
            raise QAInputError("Targets cannot be combined with --all or --changed-since")
        root = validate_root(args.overlay_path)
        if args.changed_since is not None:
            packages = select_changed(root, args.changed_since, report)
        else:
            packages = select_all(root) if args.all else select_explicit(root, args.targets)
        if packages:
            run_local(root, packages, report)
            if args.pkgcheck:
                run_pkgcheck(root, packages, report)
        elif not report.findings:
            raise QAInputError("Empty selection; provide targets, --all or --changed-since REF")
    except (QAInputError, OSError, UnicodeError) as exc:
        report.inconclusive = True
        report.add("input_environment", getattr(exc, "path", ""), str(exc))
    print_report(report, json_output="--json" in arguments)
    return report.exit_code


def print_report(report: Report, *, json_output: bool = False) -> None:
    """Render the same authoritative report for direct and controller callers."""
    if json_output:
        print(json.dumps(report.to_dict(), sort_keys=True))
    elif console := terminal_console():
        from rich.table import Table
        from rich.text import Text

        def literal(value: str) -> str:
            return value if value.isprintable() else repr(value)

        status = report.status
        style = {"PASS": "success", "FAIL": "error", "INCONCLUSIVE": "warning"}[status]
        console.print(
            Text(status, style),
            f"Examined {len(report.packages)} of {len(report.selected_packages)} selected packages",
        )
        for finding in report.findings:
            severity = "error" if finding.severity == "error" else "warning"
            console.print(
                Text(finding.severity.upper(), severity), finding.check, literal(finding.path)
            )
            console.print("  " + literal(finding.message))
        if report.selected_packages:
            console.print(", ".join(map(literal, report.selected_packages)), style="package")
            table = Table.grid(padding=(0, 2))
            table.add_column(style="info")
            table.add_column()
            for check, result in report.coverage.items():
                table.add_row(check.replace("_", " ").capitalize(), result.replace("-", " "))
                for atom, coverage in report.package_coverage.items():
                    if check in coverage and coverage[check] != result:
                        table.add_row("", Text(f"{literal(atom)}  {coverage[check]}", "warning"))
            console.print(table)
        if report.skipped:
            console.print("Skipped", style="warning")
            for item in report.skipped:
                console.print(
                    " ",
                    item["check"].replace("_", " "),
                    literal(item.get("path", "")),
                    literal(item["reason"]),
                )
    else:
        print(f"{report.status}: examined {len(report.packages)} package(s)")
        if report.selected_packages:
            print(
                f"Selected {len(report.selected_packages)} package(s); coverage: {report.coverage}"
            )
            for atom, coverage in report.package_coverage.items():
                print(f"package coverage: {atom}: {coverage}")
        for finding in report.findings:
            print(f"{finding.severity}: {finding.check}: {finding.path}: {finding.message}")
        for item in report.skipped:
            print(f"skipped: {item['check']}: {item.get('path', '')}: {item['reason']}")
        print("Remote DIST bytes and Bash-expanded metadata are unchecked.")


if __name__ == "__main__":
    sys.exit(main())
