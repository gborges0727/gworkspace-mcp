import asyncio
import re
import time
from unittest import mock

import anyio
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.config import Account
from gworkspace_mcp.context import Context
from gworkspace_mcp.server import create_server
from gworkspace_mcp.tools import MODULES, register_all

# Account management tools take no `account` and never touch Google data.
ACCOUNT_TOOLS = ("accounts_add_finish", "accounts_add_start", "accounts_list")
EXPECTED = sorted([
    *ACCOUNT_TOOLS,
    # Drive (drive.py and comments.py)
    "drive_copy", "drive_create", "drive_create_comment", "drive_download", "drive_get_metadata",
    "drive_get_permissions", "drive_get_shared_drive", "drive_list_comments", "drive_list_recent",
    "drive_list_revisions", "drive_list_shared_drives", "drive_read_content",
    "drive_reply_to_comment", "drive_search", "drive_share", "drive_trash", "drive_update",
    # Docs
    "docs_append_text", "docs_batch_update", "docs_outline", "docs_read", "docs_replace_text",
    # Sheets
    "sheets_a1_to_grid_range", "sheets_append_values", "sheets_batch_update",
    "sheets_batch_update_values", "sheets_clear_values", "sheets_create", "sheets_get",
    "sheets_get_values", "sheets_insert_dimension", "sheets_update_formulas",
    "sheets_update_values",
    # Slides
    "slides_batch_update", "slides_create", "slides_outline", "slides_page_thumbnail",
    "slides_read", "slides_read_page", "slides_replace_text",
    # Gmail
    "gmail_create_draft", "gmail_create_label", "gmail_delete_draft", "gmail_delete_label",
    "gmail_forward", "gmail_get_draft", "gmail_get_message", "gmail_get_thread",
    "gmail_list_drafts", "gmail_list_labels", "gmail_mark_spam", "gmail_read_attachment",
    "gmail_reply", "gmail_search", "gmail_send", "gmail_trash", "gmail_update_draft",
    "gmail_update_label", "gmail_update_labels",
    # Calendar
    "calendar_create_event", "calendar_delete_event", "calendar_find_meeting_times",
    "calendar_free_busy", "calendar_get_event", "calendar_list_calendars", "calendar_list_events",
    "calendar_move_event", "calendar_quick_add", "calendar_respond", "calendar_update_event",
])
SERVICES = ("accounts", "drive", "docs", "sheets", "slides", "gmail", "calendar")
NAME_PATTERN = re.compile(rf"^({'|'.join(SERVICES)})_[a-z0-9_]+$")
# The service prefix each tool module's tools must carry.
MODULE_SERVICE = {"accounts": "accounts", "drive": "drive", "comments": "drive", "docs": "docs",
                  "sheets": "sheets", "slides": "slides", "gmail": "gmail", "calendar": "calendar"}
# Verbs are what is left of a tool name after its service prefix. A verb matches
# when the rest equals it or starts with it and an underscore.
WRITE_VERBS = ("create", "update", "append", "replace", "trash", "share", "copy", "clear",
               "insert", "batch_update", "reply", "delete", "move", "respond", "quick_add",
               "forward", "mark_spam", "send")
SEND_VERBS = ("send",)
READ_VERBS = ("read", "get", "list", "search", "outline", "download", "a1_to_grid_range",
              "free_busy", "find_meeting_times", "page_thumbnail")
DUMMY_ID = "1AbCdEfGhIjKlMnOp"
WRITE_CALLS = [
    ("drive_create", {"title": "t"}),
    ("docs_append_text", {"doc": DUMMY_ID, "text": "x"}),
    ("docs_replace_text", {"doc": DUMMY_ID, "find": "a", "replace": "b"}),
]


def server_and_context(store):
    """Build the server the way create_server does, but keep the Context."""
    mcp, ctx = MCPServer("gworkspace"), Context(store)
    register_all(mcp, ctx)
    return mcp, ctx


def dummy_value(schema: dict):
    """Return a value that passes argument validation for one JSON schema property."""
    for option in schema.get("anyOf", []):
        if option.get("type") != "null":
            return dummy_value(option)
    return {"string": DUMMY_ID, "integer": 0, "number": 0, "boolean": False,
            "array": [], "object": {}}[schema["type"]]


def required_args(tool) -> dict:
    props = tool.input_schema["properties"]
    return {name: dummy_value(props[name]) for name in tool.input_schema.get("required", [])}


def call(mcp, name, args):
    return anyio.run(mcp.call_tool, name, args)


def test_tool_names_with_no_accounts(store):
    assert sorted(t.name for t in anyio.run(create_server(store).list_tools)) == EXPECTED
    assert len(EXPECTED) == 73


def test_every_google_tool_takes_account(store):
    for t in anyio.run(create_server(store).list_tools):
        if t.name in ACCOUNT_TOOLS:
            assert "account" not in t.input_schema["properties"], t.name
        else:
            assert "account" in t.input_schema["properties"], t.name


def verb(name: str) -> str:
    return name.split("_", 1)[1]


def has_verb(name: str, verbs: tuple[str, ...]) -> bool:
    rest = verb(name)
    return any(rest == v or rest.startswith(v + "_") for v in verbs)


def test_every_tool_name_carries_its_service_prefix(store):
    seen = []
    for module in MODULES:
        mcp = MCPServer("one-module")
        module.register(mcp, Context(store))
        service = MODULE_SERVICE[module.__name__.rsplit(".", 1)[1]]
        for t in anyio.run(mcp.list_tools):
            assert NAME_PATTERN.match(t.name), t.name
            assert t.name.startswith(service + "_"), (module.__name__, t.name)
            seen.append(t.name)
    assert sorted(seen) == EXPECTED


def test_write_registry_matches_tool_names(store):
    _, ctx = server_and_context(store)
    for name in EXPECTED:
        if name in ACCOUNT_TOOLS:
            continue
        is_write, is_read = has_verb(name, WRITE_VERBS), has_verb(name, READ_VERBS)
        assert is_write != is_read, f"{name} needs exactly one of a write or a read verb"
        assert (name in ctx.write_tools) == is_write, name
        assert (name in ctx.send_tools) == has_verb(name, SEND_VERBS), name
    assert not set(ACCOUNT_TOOLS) & ctx.write_tools
    assert ctx.send_tools == {"gmail_send"}
    assert ctx.send_tools <= ctx.write_tools


def test_every_write_tool_refuses_read_only_account(store):
    add(store, "personal", "me@gmail.com", read_only=True)
    mcp, ctx = server_and_context(store)
    tools = {t.name: t for t in anyio.run(mcp.list_tools)}
    assert len(ctx.write_tools) == 39
    for name in sorted(ctx.write_tools):
        with mock.patch.object(context, "build") as build, \
                mock.patch.object(context, "credentials_for") as creds:
            with pytest.raises(ToolError, match="read-only"):
                call(mcp, name, {**required_args(tools[name]), "account": "personal"})
            build.assert_not_called()
            creds.assert_not_called()


def test_list_accounts_tool(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    store.set_default("llc")
    with mock.patch.object(context, "build") as build:
        result = call(create_server(store), "accounts_list", {})
        build.assert_not_called()
    text = str(result)
    assert "me@llc.com" in text and "me@gmail.com" in text
    assert "fake-refresh" not in text


def test_list_accounts_reports_services_and_no_send(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    store.save(Account("quiet", "me@quiet.com", False, {"scopes": []}, services=["gmail", "calendar"],
                       no_send=True))
    result = call(create_server(store), "accounts_list", {})
    rows = {r["label"]: r for r in result.structured_content["result"]}
    assert set(rows) == {"llc", "personal", "quiet"}
    assert rows["llc"]["services"] == ["drive", "docs", "sheets", "slides", "gmail", "calendar"]
    assert (rows["llc"]["no_send"], rows["personal"]["no_send"], rows["quiet"]["no_send"]) == (False, True, True)
    assert rows["quiet"]["services"] == ["gmail", "calendar"]


@pytest.mark.parametrize("name,args", WRITE_CALLS)
def test_read_only_blocks_writes_without_api_calls(store, name, args):
    add(store, "personal", "me@gmail.com", read_only=True)
    with mock.patch.object(context, "build") as build, \
            mock.patch.object(context, "credentials_for") as creds:
        with pytest.raises(ToolError, match="read-only"):
            call(create_server(store), name, {**args, "account": "personal"})
        build.assert_not_called()
        creds.assert_not_called()


def test_read_only_default_account_also_blocked(store):
    add(store, "personal", "me@gmail.com", read_only=True)
    with mock.patch.object(context, "build") as build:
        with pytest.raises(ToolError, match="read-only"):
            call(create_server(store), "drive_create", {"title": "t"})
        build.assert_not_called()


def test_ambiguous_account_error_lists_labels(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com")
    with mock.patch.object(context, "build") as build:
        with pytest.raises(ToolError, match="llc, personal"):
            call(create_server(store), "drive_search", {})
        build.assert_not_called()


def test_missing_token_tells_user_to_reauth(store):
    store.save(Account("llc", "me@llc.com", False, {"scopes": ["https://www.googleapis.com/auth/drive"]}))
    with pytest.raises(ToolError, match="accounts add llc --force"):
        call(create_server(store), "drive_search", {})


def test_search_files_calls_drive(store):
    add(store, "llc", "me@llc.com")
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds), \
            mock.patch.object(context, "build") as build:
        files = build.return_value.files.return_value
        files.list.return_value.execute.return_value = {"files": [{"id": "abc", "name": "Plan"}]}
        result = call(create_server(store), "drive_search",
                      {"query": "name contains 'it\\'s'", "account": "me@llc.com"})
    build.assert_called_once_with("drive", "v3", http=mock.ANY, cache_discovery=False)
    kwargs = files.list.call_args.kwargs
    assert kwargs["q"] == "(name contains 'it\\'s') and trashed = false"
    assert kwargs["supportsAllDrives"] and kwargs["includeItemsFromAllDrives"]
    assert "orderBy" not in kwargs
    assert "Plan" in str(result)


def test_create_file_calls_drive(store):
    add(store, "llc", "me@llc.com")
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds), \
            mock.patch.object(context, "build") as build:
        files = build.return_value.files.return_value
        files.create.return_value.execute.return_value = {"id": "new", "name": "t"}
        call(create_server(store), "drive_create",
             {"title": "t", "mime_type": "document", "account": "llc"})
    build.assert_called_once_with("drive", "v3", http=mock.ANY, cache_discovery=False)
    kwargs = files.create.call_args.kwargs
    assert kwargs["body"] == {"name": "t", "mimeType": "application/vnd.google-apps.document"}
    assert kwargs["supportsAllDrives"]
    assert "media_body" not in kwargs


def test_sync_tools_run_off_the_event_loop(store):
    """Two slow calls overlap, so one blocking Google request does not stall the server."""
    add(store, "llc", "me@llc.com")
    mcp = create_server(store)

    def slow_execute():
        time.sleep(0.3)
        return {"files": []}

    async def two_calls():
        start = time.monotonic()
        await asyncio.gather(*(mcp.call_tool("drive_search", {"account": "llc"}) for _ in range(2)))
        return time.monotonic() - start

    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build") as build:
        build.return_value.files.return_value.list.return_value.execute.side_effect = slow_execute
        elapsed = asyncio.run(two_calls())
    assert build.return_value.files.return_value.list.return_value.execute.call_count == 2
    assert elapsed < 0.5
