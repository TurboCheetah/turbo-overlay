"""Public read-only checkout information command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from overlay_tools.core.context import SUMMARY_OUTPUT_BYTES, generate_context
from overlay_tools.core.ebuilds import parse_ebuild_filename
from overlay_tools.core.errors import OverlayToolsError
from overlay_tools.core.logging import terminal_console


def render_text(context: dict[str, Any]) -> str:
    console = terminal_console()

    def paint(text: str, style: str) -> str:
        # Only named ANSI colors. Checkout data is always literal, never Rich markup.
        return console.get_style(style).render(text) if console else text

    def literal(text: str) -> str:
        return json.dumps(text, ensure_ascii=True)[1:-1]

    def atom(name: str) -> str:
        category, slash, package = name.partition("/")
        return paint(category, "info") + slash + paint(package, "package")

    def field(key: str, value: Any) -> str:
        text = json.dumps(value, ensure_ascii=True)
        if not console:
            return text
        if key == "atom":
            return atom(literal(value))
        if value is None:
            return paint(text, "dim")
        if key in {"dirty", "reason_truncated", "truncated", "unresolved_count"}:
            return paint(text, "bold bright_red" if value else "dim")
        if isinstance(value, bool):
            return paint(text, "success" if value else "dim")
        if key in {"profile", "schema_version", "revision", "value"}:
            return paint(text, "version.new")
        if isinstance(value, int):
            return paint(text, "success")
        if key == "status":
            return paint(text, "success" if value == "checked" else "warning")
        if key in {"name", "command"}:
            return paint(text, "accent")
        return text

    lines = [paint("Overlay context", "accent")]

    def inventory(label: str, items: list[dict[str, Any]], pad: str) -> None:
        categories = label == "categories"
        key, heading = ("name", "Category") if categories else ("atom", "Package")
        names = [literal(item[key]) for item in items]
        columns = ("package_count", "ebuild_count") if categories else ("ebuild_count",)
        headers = ("   Packages" if categories else "") + "    Ebuilds"
        available = console.width - len(pad) - len(headers) if console else 0
        width = max(len(heading), min(available, max(map(len, names))))
        lines.append(pad + paint(heading.ljust(width) + headers, "bold"))
        for name, item in zip(names, items, strict=True):
            title = paint(name, "info") if categories else atom(name)
            counts = paint("".join(f"{item[col]:>11}" for col in columns), "success")
            lines.append(pad + title + " " * (width - len(name)) + counts)

    def append(label: str, value: Any, indent: int = 0) -> None:
        display = label if "/" in label else label.replace("_", " ")
        if not display.isprintable():
            display = json.dumps(display)
        pad = "  " * indent
        prefix = pad + display
        style = "info" if indent else "accent"
        if isinstance(value, dict) and {"items", "total", "truncated"} <= value.keys():
            total = field("total", value["total"])
            omitted = paint(
                f"{value['truncated']} truncated",
                "bold bright_red" if value["truncated"] else "dim",
            )
            if not value["total"]:
                lines.append(paint(f"{prefix}: 0 total, 0 truncated", "dim"))
            else:
                lines.append(f"{paint(prefix, style)}: {total} total, {omitted}")
            value = value["items"]
        elif isinstance(value, dict):
            lines.append(paint(f"{prefix}:", style))
            for key, child in value.items():
                append(key, child, indent + 1)
            return
        elif isinstance(value, list):
            lines.append(paint(f"{prefix}:", style))
        else:
            lines.append(f"{prefix}: {field(label, value)}")
            return
        pad += "  "
        if console and label in {"categories", "packages"} and value:
            inventory(label, value, pad)
            return
        for item in value:
            if console and isinstance(item, dict):
                row = "  ".join(
                    f"{key.replace('_', ' ')}: {field(key, val)}" for key, val in item.items()
                )
            elif console and label == "ebuilds":
                parent, filename = item.rsplit("/", 1)
                parsed = parse_ebuild_filename(filename)
                row = (
                    atom(literal(parent))
                    + "/"
                    + paint(literal(parsed.pn), "package")
                    + "-"
                    + paint(literal(parsed.pv), "version.new")
                    + ".ebuild"
                )
            else:
                row = json.dumps(item, ensure_ascii=True)
            lines.append(pad + row)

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
