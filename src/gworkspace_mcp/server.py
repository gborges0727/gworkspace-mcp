"""Builds the FastMCP server and registers every tool module."""

from mcp.server.fastmcp import FastMCP

from .config import Store
from .context import Context
from .tools import register_all

INSTRUCTIONS = (
    "Google Workspace tools for one or more of the user's Google accounts (for example a "
    "work account and a personal one). Each tool that touches Google takes an optional "
    "`account`, which is a label or email from list_accounts. Call list_accounts when unsure "
    "which account holds a file or which one the user means. When more than one account "
    "exists, pass `account` explicitly. Read-only accounts cannot use tools that make changes."
)


def create_server(store: Store) -> FastMCP:
    mcp = FastMCP("gworkspace", instructions=INSTRUCTIONS)
    register_all(mcp, Context(store))
    return mcp
