"""Interactive overlay-info report, rendered from the same bounded data as JSON."""

import json
from collections import defaultdict
from itertools import groupby
from typing import Any

from rich.columns import Columns
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from overlay_tools.cli._tables import package_name, report_table
from overlay_tools.core.ebuilds import EbuildName, parse_ebuild_filename


def literal(value: str) -> str:
    # Suggested commands are already shell-quoted. Escape only terminal controls.
    if value.isprintable():
        return value
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in value)


def omitted(section: dict[str, Any]) -> Text:
    count = section["truncated"]
    return Text(f"{count} more · use --full" if count else "", "error")


def print_inventory(console: Console, inventory: dict[str, Any]) -> None:
    files: dict[str, list[EbuildName]] = defaultdict(list)
    if "ebuilds" in inventory:
        for path in inventory["ebuilds"]["items"]:
            parent, filename = path.rsplit("/", 1)
            files[parent].append(parse_ebuild_filename(filename))
    compact = console.width < 40
    tables = []
    for key in ("categories", "packages"):
        section = inventory[key]
        if not section["items"]:
            continue
        table = report_table()
        if compact:
            table.padding = (0, 0, 0, 0)
        if key == "categories":
            table.add_column("Category", style="info", overflow="fold")
            table.add_column(
                "Pkgs" if compact else "Packages", justify="right", style="success", overflow="fold"
            )
        else:
            table.add_column("Package", overflow="fold")
        table.add_column("Ebuilds", justify="right", style="success", overflow="fold")
        show_versions = key == "packages" and files and console.width >= 70
        if show_versions:
            table.add_column("Versions", style="version.new", overflow="fold")
        for item in section["items"]:
            count = str(item["ebuild_count"])
            if key == "categories":
                table.add_row(literal(item["name"]), str(item["package_count"]), count)
            else:
                name = package_name(literal(item["atom"]))
                if show_versions:
                    versions = "  ".join(literal(file.pv) for file in files[item["atom"]])
                    table.add_row(name, count, versions)
                else:
                    table.add_row(name, count)
        if section["truncated"]:
            table.caption = omitted(section)
            table.caption_justify = "left"
        tables.append(table)
    console.print(Columns(tables, padding=(0, 4)))
    if "ebuilds" in inventory:
        console.rule("Ebuild paths", align="left", style="info")
        for parent, filenames in files.items():
            for parsed in filenames:
                console.print(
                    Text.assemble(
                        package_name(literal(parent)),
                        "/",
                        (literal(parsed.pn), "package"),
                        "-",
                        (literal(parsed.pv), "version.new"),
                        ".ebuild",
                    ),
                    soft_wrap=True,
                )


def print_configuration(console: Console, context: dict[str, Any]) -> None:
    config = context["configuration"]
    eapi = config["eapi"]
    table = Table.grid(padding=(0, 2))
    table.add_column(style="info", overflow="fold")
    table.add_column(overflow="fold")
    table.add_row("Layout", "metadata/layout.conf" if config["layout_present"] else "Absent")
    for label, section in (
        ("Masters", config["masters"]),
        ("Local eclasses", context["local_eclasses"]),
    ):
        names = ", ".join(map(literal, section["items"]))
        table.add_row(label, Text.assemble(names or "None", " ", omitted(section)))
    versions = eapi["ebuilds"]
    counts = [
        Text.assemble((item["value"], "version.new"), " × ", (str(item["count"]), "success"))
        for item in versions["items"]
    ]
    if eapi["unresolved_count"]:
        counts.append(Text(f"{eapi['unresolved_count']} unresolved", "error"))
    if versions["truncated"]:
        counts.append(omitted(versions))
    table.add_row("Ebuild EAPI", Text("   ").join(counts) if counts else "None")
    for label, settings in (("EAPI", eapi), ("Manifest", config["manifest"])):
        for key, value in settings.items():
            if key in {"unresolved_count", "ebuilds"} or value is None:
                continue
            if isinstance(value, dict):
                if not value["items"]:
                    continue
                cell = Text.assemble(", ".join(map(literal, value["items"])), " ", omitted(value))
            else:
                cell = Text(literal(value), "version.new" if label == "EAPI" else "")
            setting = key.removesuffix("_manifests").replace("_", " ")
            table.add_row(f"{label} {setting}", cell)
    console.rule("Configuration", align="left", style="info")
    console.print(table)
    for path, value in context.get("full_configuration", {}).items():
        console.print(literal(path), style="accent", soft_wrap=True)
        console.print(json.dumps(value, ensure_ascii=True), soft_wrap=True)


def print_policy(console: Console, policy: dict[str, Any]) -> None:
    entries = policy["exclusions"]
    active = policy["active_exclusions"]
    console.rule("Update exclusions", align="left", style="info")
    if not policy["present"]:
        console.print("No policy file", style="dim")
        return
    console.print(
        Text.assemble(
            (str(active["total"]), "success"),
            " active of ",
            str(entries["total"]),
            ("  metadata/update-exclusions.json", "dim"),
        )
    )
    # Both samples are sorted. The active sample may extend past the policy sample.
    shown_active = sum(item["active"] for item in entries["items"])
    extra = active["items"][shown_active:]
    compact = console.width < 60
    table = report_table()
    table.add_column("Package", max_width=console.width * 2 // 5, overflow="fold")
    table.add_column("Reason", ratio=1, overflow="fold")
    for entry in [*entries["items"], *extra]:
        name = package_name(literal(entry["atom"]))
        if not entry["active"]:
            name.append(" (inactive)", "warning")
        reason = Text(literal(entry["reason"]))
        if entry["reason_truncated"]:
            reason.append(f" (+{entry['reason_truncated']} characters)", "error")
        if compact:
            console.print(name)
            console.print("  ", reason)
        else:
            table.add_row(name, reason)
    if table.row_count:
        console.print(table)
    missing = entries["truncated"] - len(extra)
    if missing:
        console.print(
            f"Exclusions omitted {missing} · active omitted {active['truncated']} · use --full",
            style="error",
        )


def print_context(console: Console, context: dict[str, Any]) -> None:
    checkout = context["checkout"]
    git = checkout["git"]
    inventory = context["inventory"]
    summary = Text.assemble((checkout["name"], "accent"), "   ")
    for key, label in (("category", "categories"), ("package", "packages"), ("ebuild", "ebuilds")):
        summary.append(str(inventory[f"{key}_count"]), "success").append(f" {label}   ")
    summary.append("\nGit  ")
    if git["status"] == "checked":
        summary.append("dirty" if git["dirty"] else "clean", "error" if git["dirty"] else "success")
        summary.append("  ").append(git["revision"], "version.new")
    else:
        summary.append("unchecked  ", "warning").append(literal(git["reason"]))
    summary.append("\n").append(literal(checkout["root"]), "dim")
    console.print(
        Panel(
            summary, title=f"Overlay · {context['mode']}", title_align="left", border_style="info"
        )
    )
    if context["string_truncations"]:
        console.print("Shortened values · use --full before using paths or commands", style="error")
        for item in context["string_truncations"]:
            console.print(
                f"{item['path']}  {item['truncated']} of {item['characters']} characters omitted"
            )
    print_inventory(console, inventory)
    print_configuration(console, context)
    print_policy(console, context["update_policy"])
    console.rule("Suggested checks", align="left", style="info")
    for cwd, commands in groupby(context["verification"], key=lambda command: command["cwd"]):
        console.print(literal(cwd), style="dim", soft_wrap=True)
        for item in commands:
            if item.get("requires_trusted_ebuild"):
                console.print("  Trusted ebuilds only", style="warning")
            if not item["command"].isprintable():
                console.print("  Escaped path · do not paste this command", style="warning")
            console.print("  " + literal(item["command"]), style="accent", soft_wrap=True)
