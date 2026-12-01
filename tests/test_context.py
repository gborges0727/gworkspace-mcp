import os
from unittest import mock

import pytest
from googleapiclient.errors import HttpError
from httplib2 import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.auth import AuthError
from gworkspace_mcp.config import ConfigError
from gworkspace_mcp.context import Context, http_error_message

DRIVE_RW = "https://www.googleapis.com/auth/drive"
DRIVE_RO = "https://www.googleapis.com/auth/drive.readonly"


def http_error(status, body=b""):
    return HttpError(Response({"status": status}), body)


def test_http_error_message_uses_google_message():
    body = b'{"error": {"code": 404, "message": "File not found: abc."}}'
    msg = http_error_message(http_error(404, body))
    assert msg.startswith("Google API error 404: File not found: abc.")
    assert "which account" in msg


def test_http_error_message_without_json_body():
    msg = http_error_message(http_error(500, b"<html>oops</html>"))
    assert msg.startswith("Google API error 500:")


def test_require_write(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    ctx = Context(store)
    assert ctx.require_write("llc").label == "llc"
    with pytest.raises(ConfigError, match="read-only"):
        ctx.require_write("me@gmail.com")


def test_service_caches_and_invalidates_on_mtime(store):
    account = add(store, "llc", "me@llc.com")
    account.token["scopes"] = [DRIVE_RW]
    store.save(account)
    ctx = Context(store)
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds) as cf, \
            mock.patch.object(context, "build") as build:
        assert ctx.service("llc", "drive") is ctx.service("llc", "drive")
        assert build.call_count == 1 and cf.call_count == 1
        path = store.account_path("llc")
        st = path.stat()
        os.utime(path, (st.st_atime, st.st_mtime + 5))
        ctx.service("llc", "drive")
        assert build.call_count == 2 and cf.call_count == 2


def test_service_checks_scope_per_api(store):
    account = add(store, "personal", "me@gmail.com", read_only=True)
    account.token["scopes"] = [DRIVE_RO]
    store.save(account)
    ctx = Context(store)
    with mock.patch.object(context, "credentials_for"), mock.patch.object(context, "build"):
        ctx.service("personal", "drive")
        with pytest.raises(AuthError, match="sheets API.*accounts add personal --force"):
            ctx.service("personal", "sheets")


def test_tool_decorator_converts_errors(store):
    add(store, "llc", "me@llc.com")
    mcp, ctx = MCPServer("t"), Context(store)

    @ctx.tool(mcp)
    def boom(account: str | None = None) -> str:
        raise http_error(403, b'{"error": {"message": "Insufficient permissions"}}')

    import anyio
    with pytest.raises(ToolError, match="403: Insufficient permissions"):
        anyio.run(mcp.call_tool, "boom", {})
