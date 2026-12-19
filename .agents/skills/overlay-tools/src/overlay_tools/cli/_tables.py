"""Shared terminal styles. Import only after terminal_console() succeeds."""

from rich import box
from rich.table import Table
from rich.text import Text


def report_table() -> Table:
    return Table(
        box=box.SIMPLE_HEAD,
        show_edge=False,
        header_style="bold",
        border_style="muted",
        pad_edge=False,
    )


def package_name(atom: str) -> Text:
    category, slash, name = atom.partition("/")
    return Text.assemble((category, "info"), slash, (name, "package"), overflow="fold")
