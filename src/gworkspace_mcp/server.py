"""Builds the MCPServer and registers every tool module."""

from importlib.metadata import version

from mcp.server.mcpserver import MCPServer

from .config import Store
from .context import Context
from .tools import register_all

INSTRUCTIONS = (
    "Google Workspace tools (Drive, Docs, Sheets, Slides, Gmail and Calendar) for one or more "
    "of the user's Google accounts (for example a work account and a personal one). Each tool "
    "that touches Google takes an optional `account`, which is a label or email from "
    "accounts_list. Call accounts_list when unsure which account holds a file, mailbox or "
    "calendar, or which one the user means. When more than one account exists, pass `account` "
    "explicitly. An account may be set up for only some services, and accounts_list shows "
    "which. Read-only accounts cannot use tools that make changes. Accounts marked no_send "
    "cannot send email, so save a draft there instead and tell the user it is waiting in Drafts. "
    "To add or replace an account, use accounts_add_start and then accounts_add_finish."
)


def create_server(store: Store) -> MCPServer:
    mcp = MCPServer("gworkspace", version=version("gworkspace-accounts-mcp"), instructions=INSTRUCTIONS)
    register_all(mcp, Context(store))
    return mcp
