"""Tool modules. Each exposes register(mcp, ctx). See gworkspace_mcp/context.py."""

from . import accounts, comments, docs, drive, sheets, slides

MODULES = (accounts, drive, docs, sheets, slides, comments)


def register_all(mcp, ctx) -> None:
    for module in MODULES:
        module.register(mcp, ctx)
