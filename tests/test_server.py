import asyncio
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
from gworkspace_mcp.tools import register_all

EXPECTED = sorted([
    # accounts, Drive, comments, Docs, Sheets, Slides
    "a1_to_grid_range", "append_text", "append_values", "batch_update_values", "clear_values",
    "copy_file", "create_comment", "create_file", "create_presentation", "create_spreadsheet",
    "download_file_content", "get_doc_outline", "get_file_metadata", "get_file_permissions",
    "get_presentation_outline", "get_shared_drive_metadata", "get_spreadsheet", "get_values",
    "insert_dimension", "list_accounts", "list_comments", "list_file_revisions",
    "list_recent_files", "list_shared_drives", "read_doc", "read_file_content",
    "read_presentation", "read_slide_page", "read_slide_page_thumbnail", "replace_text",
    "replace_text_in_presentation", "reply_to_comment", "search_files", "share_file",
    "trash_file", "update_doc", "update_file", "update_formulas", "update_presentation",
    "update_spreadsheet", "update_values",
    # Gmail
    "create_draft", "create_label", "delete_draft", "delete_label", "forward", "get_draft",
    "get_message", "get_thread", "list_drafts", "list_labels", "mark_spam", "read_attachment",
    "reply", "search_threads", "send_message", "trash", "update_draft", "update_label",
    "update_labels",
    # Calendar
    "create_event", "delete_event", "find_meeting_times", "get_event", "list_calendars",
    "list_events", "move_event", "query_free_busy", "quick_add_event", "respond_to_event",
    "update_event",
])
WRITE_PREFIXES = ("create_", "update_", "append_", "replace_", "trash_", "share_", "copy_",
                  "clear_", "insert_", "batch_update_", "reply_", "delete_", "move_",
                  "respond_", "quick_add_")
WRITE_EXTRAS = ("reply", "forward", "trash", "mark_spam", "send_message")
SEND_TOOLS = {"send_message"}
READ_PREFIXES = ("get_", "read_", "list_", "search_")
READ_ONLY_EXTRAS = ("a1_to_grid_range", "download_file_content", "query_free_busy",
                    "find_meeting_times")
DUMMY_ID = "1AbCdEfGhIjKlMnOp"
WRITE_CALLS = [
    ("create_file", {"title": "t"}),
    ("append_text", {"doc": DUMMY_ID, "text": "x"}),
    ("replace_text", {"doc": DUMMY_ID, "find": "a", "replace": "b"}),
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


def test_every_google_tool_takes_account(store):
    for t in anyio.run(create_server(store).list_tools):
        if t.name != "list_accounts":
            assert "account" in t.input_schema["properties"], t.name


def test_write_registry_matches_tool_names(store):
    _, ctx = server_and_context(store)
    assert ctx.write_tools <= set(EXPECTED)
    for name in EXPECTED:
        if name.startswith(WRITE_PREFIXES) or name in WRITE_EXTRAS:
            assert name in ctx.write_tools, name
        if name.startswith(READ_PREFIXES) or name in READ_ONLY_EXTRAS:
            assert name not in ctx.write_tools, name
    assert ctx.send_tools == SEND_TOOLS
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
        result = call(create_server(store), "list_accounts", {})
        build.assert_not_called()
    text = str(result)
    assert "me@llc.com" in text and "me@gmail.com" in text
    assert "fake-refresh" not in text


def test_list_accounts_reports_services_and_no_send(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    store.save(Account("quiet", "me@quiet.com", False, {"scopes": []}, services=["gmail", "calendar"],
                       no_send=True))
    result = call(create_server(store), "list_accounts", {})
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
            call(create_server(store), "create_file", {"title": "t"})
        build.assert_not_called()


def test_ambiguous_account_error_lists_labels(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com")
    with mock.patch.object(context, "build") as build:
        with pytest.raises(ToolError, match="llc, personal"):
            call(create_server(store), "search_files", {})
        build.assert_not_called()


def test_missing_token_tells_user_to_reauth(store):
    store.save(Account("llc", "me@llc.com", False, {"scopes": ["https://www.googleapis.com/auth/drive"]}))
    with pytest.raises(ToolError, match="accounts add llc --force"):
        call(create_server(store), "search_files", {})


def test_search_files_calls_drive(store):
    add(store, "llc", "me@llc.com")
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds), \
            mock.patch.object(context, "build") as build:
        files = build.return_value.files.return_value
        files.list.return_value.execute.return_value = {"files": [{"id": "abc", "name": "Plan"}]}
        result = call(create_server(store), "search_files",
                      {"query": "name contains 'it\\'s'", "account": "me@llc.com"})
    build.assert_called_once_with("drive", "v3", credentials=creds, cache_discovery=False)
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
        call(create_server(store), "create_file",
             {"title": "t", "mime_type": "document", "account": "llc"})
    build.assert_called_once_with("drive", "v3", credentials=creds, cache_discovery=False)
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
        await asyncio.gather(*(mcp.call_tool("search_files", {"account": "llc"}) for _ in range(2)))
        return time.monotonic() - start

    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build") as build:
        build.return_value.files.return_value.list.return_value.execute.side_effect = slow_execute
        elapsed = asyncio.run(two_calls())
    assert build.return_value.files.return_value.list.return_value.execute.call_count == 2
    assert elapsed < 0.5
