"""Public CLI for opt-in binary ebuild scaffolding."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from overlay_tools.core.create import CreatePlan, build_plan, review_steps, write_plan
from overlay_tools.core.logging import terminal_console


def print_report(plan: CreatePlan, *, written: bool) -> None:
    title = "Written starter only." if written else "Preview only. Use --write to create files."
    console = terminal_console()
    if console:
        from rich.syntax import Syntax

        console.print(title, style="success" if written else "warning")
    else:
        print(title)
    for filename, content in plan.artifacts.items():
        path = f"{plan.atom}/{filename}"
        if console:
            console.print(path, style="accent", soft_wrap=True)
            lexer = "bash" if filename.endswith(".ebuild") else "xml"
            source = Syntax(content, lexer, background_color="default", theme="ansi_dark")
            console.print(source.highlight(content.rstrip()), soft_wrap=True)
        else:
            print(f"--- {path} ---", content.rstrip(), sep="\n")
    if console:
        console.print("Review before installing", style="warning")
    print(review_steps(plan))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("atom", help="Exact unversioned category/package")
    parser.add_argument("--overlay-path", required=True, help="Existing overlay root")
    parser.add_argument("--version", required=True)
    parser.add_argument(
        "--template",
        choices=[
            "binary-direct",
            "binary-deb",
            "binary-appimage-intact",
        ],
        required=True,
    )
    parser.add_argument("--upstream-url", required=True)
    parser.add_argument("--license", required=True)
    parser.add_argument("--description", required=True)
    parser.add_argument("--homepage", required=True)
    parser.add_argument("--maintainer-email", required=True)
    parser.add_argument("--maintainer-name")
    parser.add_argument("--binary-name", help="Defaults to package without a trailing -bin")
    parser.add_argument(
        "--keywords", default="~amd64", help="Space-separated keywords; default ~amd64"
    )
    parser.add_argument("--eapi", choices=["8"], default="8")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview only, also the default")
    mode.add_argument("--write", action="store_true", help="Create new package; never overwrite")
    args = parser.parse_args(argv)
    try:
        if not args.overlay_path:
            raise ValueError("--overlay-path cannot be empty")
        plan = build_plan(
            root=Path(args.overlay_path),
            atom=args.atom,
            version=args.version,
            template=args.template,
            upstream_url=args.upstream_url,
            license_name=args.license,
            description=args.description,
            homepage=args.homepage,
            maintainer_email=args.maintainer_email,
            maintainer_name=args.maintainer_name,
            binary_name=args.binary_name,
            keywords=args.keywords,
        )
        if args.write:
            write_plan(plan)
        print_report(plan, written=args.write)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
