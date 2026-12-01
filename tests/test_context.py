import os
from unittest import mock

import pytest
from googleapiclient.errors import HttpError
from httplib2 import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from conftest import FAKE_TOKEN, add
from gworkspace_mcp import context
from gworkspace_mcp.auth import AuthError
from gworkspace_mcp.config import Account, ConfigError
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


def test_http_error_message_403_names_access_and_lock():
    msg = http_error_message(http_error(403, b'{"error": {"message": "Forbidden"}}'))
    assert msg.startswith("Google API error 403: Forbidden.")
    assert "may lack access" in msg and "locked" in msg and "drive_update(locked=false)" in msg


def test_tool_with_dict_return_gives_structured_content(store):
    import anyio

    mcp = MCPServer("t")
    ctx = Context(store)

    @ctx.tool(mcp)
    def thing_get(account: str | None = None) -> dict:
        return {"a": 1}

    @ctx.tool(mcp)
    def thing_text(account: str | None = None):
        return "plain"

    tools = {t.name: t for t in anyio.run(mcp.list_tools)}
    assert tools["thing_get"].output_schema["type"] == "object"
    assert tools["thing_text"].output_schema is None
    result = anyio.run(mcp.call_tool, "thing_get", {})
    assert result.structured_content == {"a": 1}
    assert '"a": 1' in result.content[0].text
    plain = anyio.run(mcp.call_tool, "thing_text", {})
    assert plain.structured_content is None and plain.content[0].text == "plain"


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


def test_service_refuses_api_the_account_lacks(store):
    store.save(Account("llc", "me@llc.com", False, {**FAKE_TOKEN, "scopes": [DRIVE_RW]},
                       services=["drive"], no_send=True))
    ctx = Context(store)
    with mock.patch.object(context, "credentials_for") as creds, mock.patch.object(context, "build") as build:
        with pytest.raises(AuthError) as err:
            ctx.service("llc", "gmail")
        build.assert_not_called()
        creds.assert_not_called()
    msg = str(err.value)
    assert "not set up for gmail" in msg and "its services: drive" in msg
    assert "'uvx gworkspace-accounts-mcp accounts add llc --force --services drive,gmail --no-send'" in msg


def test_service_names_fix_when_scope_not_granted(store):
    store.save(Account("llc", "me@llc.com", True, {**FAKE_TOKEN, "scopes": [DRIVE_RO]},
                       services=["drive", "calendar"]))
    with mock.patch.object(context, "credentials_for"), mock.patch.object(context, "build"):
        with pytest.raises(AuthError, match="not granted access to the calendar API") as err:
            Context(store).service("llc", "calendar")
    assert "accounts add llc --force --services drive,calendar --read-only'" in str(err.value)


def test_new_apis_have_versions():
    assert context.DEFAULT_VERSIONS["gmail"] == "v1"
    assert context.DEFAULT_VERSIONS["calendar"] == "v3"


def test_require_send(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    store.save(Account("quiet", "me@quiet.com", False, dict(FAKE_TOKEN), services=["gmail"], no_send=True))
    ctx = Context(store)
    assert ctx.require_send("llc").label == "llc"
    with pytest.raises(ConfigError) as err:
        ctx.require_send("quiet")
    msg = str(err.value)
    assert msg.startswith("Account 'quiet' is set to no-send, so this tool cannot send email. Save a draft instead")
    assert "'uvx gworkspace-accounts-mcp accounts add quiet --force --services gmail'" in msg
    with pytest.raises(ConfigError, match="read-only") as err:
        ctx.require_send("personal")
    assert "--services drive,docs,sheets,slides,gmail,calendar'" in str(err.value)


def test_sends_tool_refuses_no_send_before_google(store):
    import anyio
    store.save(Account("quiet", "me@quiet.com", False, dict(FAKE_TOKEN), services=["gmail"], no_send=True))
    add(store, "llc", "me@llc.com")
    mcp, ctx = MCPServer("t"), Context(store)
    ran = []

    @ctx.tool(mcp, sends=True)
    def send_it(to: str, account: str | None = None) -> str:
        ran.append(account)
        ctx.service(account, "gmail")
        return "sent"

    assert ctx.send_tools == {"send_it"} and ctx.write_tools == {"send_it"}
    with mock.patch.object(context, "build") as build, mock.patch.object(context, "credentials_for") as creds:
        with pytest.raises(ToolError, match="no-send"):
            anyio.run(mcp.call_tool, "send_it", {"to": "x@y.com", "account": "quiet"})
        build.assert_not_called()
        creds.assert_not_called()
        assert ran == []
        anyio.run(mcp.call_tool, "send_it", {"to": "x@y.com", "account": "llc"})
    assert ran == ["llc"]


def test_writes_tool_is_not_a_send_tool(store):
    mcp, ctx = MCPServer("t"), Context(store)

    @ctx.tool(mcp, writes=True)
    def save_draft(account: str | None = None) -> str:
        return "ok"

    assert ctx.write_tools == {"save_draft"} and ctx.send_tools == set()
