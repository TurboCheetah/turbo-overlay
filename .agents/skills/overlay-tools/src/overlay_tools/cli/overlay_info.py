"""Public read-only checkout information command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from overlay_tools.core.context import SUMMARY_OUTPUT_BYTES, generate_context
from overlay_tools.core.errors import OverlayToolsError
from overlay_tools.core.logging import terminal_console


def render_text(context: dict[str, Any]) -> str:
    if (console := terminal_console()) and not console.options.ascii_only:
        from overlay_tools.cli._context_report import print_context

        with console.capture() as output:
            print_context(console, context)
        return output.get().removesuffix("\n")

    lines = ["Overlay context"]

    def append(label: str, value: Any, indent: int = 0) -> None:
        display = label if "/" in label else label.replace("_", " ")
        if not display.isprintable():
            display = json.dumps(display)
        elif not display.isascii():
            # Full reports can have non-ASCII mask filenames as field names.
            try:
                display.encode(sys.stdout.encoding or "utf-8")
            except UnicodeEncodeError:
                display = json.dumps(display)
        pad = "  " * indent
        prefix = pad + display
        if isinstance(value, dict) and {"items", "total", "truncated"} <= value.keys():
            lines.append(f"{prefix}: {value['total']} total, {value['truncated']} truncated")
            value = value["items"]
        elif isinstance(value, dict):
            lines.append(f"{prefix}:")
            for key, child in value.items():
                append(key, child, indent + 1)
            return
        elif isinstance(value, list):
            lines.append(f"{prefix}:")
        else:
            lines.append(f"{prefix}: {json.dumps(value, ensure_ascii=True)}")
            return
        for item in value:
            lines.append(pad + "  " + json.dumps(item, ensure_ascii=True))

    for key, value in context.items():
        append(key, value)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="overlay-info", description=__doc__)
    parser.add_argument(
        "--overlay-path", metavar="PATH", default=".", help="Checkout or subdirectory"
    )
    parser.add_argument("--json", action="store_true", help="Print structured JSON")
    parser.add_argument(
        "--full", action="store_true", help="Include complete lists and configuration"
    )
    args = parser.parse_args(argv)
    try:
        if not args.overlay_path:
            raise ValueError("Not a valid Gentoo overlay directory: empty --overlay-path")
        context = generate_context(Path(args.overlay_path), full=args.full)
        output = (
            json.dumps(context, indent=2, ensure_ascii=True) if args.json else render_text(context)
        ) + "\n"
        if not args.full and len(output.encode("utf-8")) > SUMMARY_OUTPUT_BYTES:
            raise ValueError(
                f"Summary exceeds the {SUMMARY_OUTPUT_BYTES}-byte output budget; use --full"
            )
    except (OSError, UnicodeError, ValueError, RuntimeError, OverlayToolsError) as exc:
        print(f"overlay-info: error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
