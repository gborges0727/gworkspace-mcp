"""Tool modules. Each exposes register(mcp, ctx). See gworkspace_mcp/context.py."""

from . import accounts, calendar, comments, docs, drive, gmail, sheets, slides

MODULES = (accounts, drive, docs, sheets, slides, comments, gmail, calendar)


def register_all(mcp, ctx) -> None:
    for module in MODULES:
        module.register(mcp, ctx)
