"""Tool modules. Each exposes register(mcp, ctx). See gworkspace_mcp/context.py."""

from . import accounts, docs, drive, sheets, slides

MODULES = (accounts, drive, docs, sheets, slides)


def register_all(mcp, ctx) -> None:
    for module in MODULES:
        module.register(mcp, ctx)
