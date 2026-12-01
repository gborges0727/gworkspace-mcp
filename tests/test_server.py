from unittest import mock

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.config import Account
from gworkspace_mcp.server import create_server

EXPECTED = ["append_text", "create_doc", "list_accounts", "read_doc", "replace_text", "search_docs"]
WRITE_CALLS = [
    ("create_doc", {"title": "t"}),
    ("append_text", {"doc": "1AbCdEfGhIjKlMnOp", "text": "x"}),
    ("replace_text", {"doc": "1AbCdEfGhIjKlMnOp", "find": "a", "replace": "b"}),
]


def call(mcp, name, args):
    return anyio.run(mcp.call_tool, name, args)


def test_tool_names_with_no_accounts(store):
    assert sorted(t.name for t in anyio.run(create_server(store).list_tools)) == EXPECTED


def test_every_google_tool_takes_account(store):
    for t in anyio.run(create_server(store).list_tools):
        if t.name != "list_accounts":
            assert "account" in t.inputSchema["properties"], t.name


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
            call(create_server(store), "create_doc", {"title": "t"})
        build.assert_not_called()


def test_ambiguous_account_error_lists_labels(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com")
    with mock.patch.object(context, "build") as build:
        with pytest.raises(ToolError, match="llc, personal"):
            call(create_server(store), "search_docs", {})
        build.assert_not_called()


def test_missing_token_tells_user_to_reauth(store):
    store.save(Account("llc", "me@llc.com", False, {"scopes": ["https://www.googleapis.com/auth/drive"]}))
    with pytest.raises(ToolError, match="accounts add llc --force"):
        call(create_server(store), "search_docs", {})


def test_search_docs_calls_drive(store):
    add(store, "llc", "me@llc.com")
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds), \
            mock.patch.object(context, "build") as build:
        files = build.return_value.files.return_value
        files.list.return_value.execute.return_value = {"files": [{"id": "abc", "name": "Plan"}]}
        call(create_server(store), "search_docs", {"query": "it's", "account": "me@llc.com"})
    build.assert_called_once_with("drive", "v3", credentials=creds, cache_discovery=False)
    kwargs = files.list.call_args.kwargs
    assert "name contains 'it\\'s'" in kwargs["q"]
    assert kwargs["supportsAllDrives"] and kwargs["includeItemsFromAllDrives"]
    assert "orderBy" not in kwargs
