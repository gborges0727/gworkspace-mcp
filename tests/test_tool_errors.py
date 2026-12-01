"""ctx.tool turns token, network and file errors into a message the model can read."""

import socket

import anyio
import httplib2
import pytest
from google.auth.exceptions import RefreshError, TransportError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from conftest import add
from gworkspace_mcp.context import Context


@pytest.fixture
def raising(store):
    """A server with one tool, `boom`, that raises whatever the test sets."""
    add(store, "llc", "me@llc.com")
    mcp, ctx = MCPServer("t"), Context(store)
    box = {}

    @ctx.tool(mcp)
    def boom(account: str | None = None) -> str:
        raise box["error"]

    def run(error, **args):
        box["error"] = error
        with pytest.raises(ToolError) as err:
            anyio.run(mcp.call_tool, "boom", args)
        return str(err.value)

    return run


def test_refresh_error_names_the_account_and_the_fix(raising):
    msg = raising(RefreshError("invalid_grant: Token has been expired or revoked."), account="me@llc.com")
    assert msg.endswith("Google refused to refresh the token for 'llc'. Run "
                        "'uvx gworkspace-accounts-mcp accounts add llc --force' in a terminal, then retry.")
    assert "invalid_grant" not in msg


def test_refresh_error_with_default_account(raising):
    assert "token for 'llc'" in raising(RefreshError("x"))


@pytest.mark.parametrize("error,expected", [
    (TransportError("Unable to find the server"), "Could not reach Google: Unable to find the server"),
    (TimeoutError("timed out"), "Google did not answer in time (timed out). Retry."),
    (socket.timeout(), "Google did not answer in time (timed out). Retry."),
    (ConnectionResetError(54, "Connection reset by peer"), "Could not reach Google: [Errno 54] Connection reset by peer"),
    (httplib2.ServerNotFoundError("Unable to find the server at www.googleapis.com"),
     "Could not reach Google: Unable to find the server at www.googleapis.com"),
    (PermissionError(13, "Permission denied", "/etc/x"), "[Errno 13] Permission denied: '/etc/x'"),
    (FileNotFoundError(2, "No such file or directory", "/x"), "[Errno 2] No such file or directory: '/x'"),
])
def test_network_and_file_errors_reach_the_model(raising, error, expected):
    msg = raising(error)
    assert msg == f"Error executing tool boom: {expected}"


def test_other_exceptions_stay_opaque(raising):
    assert raising(KeyError("secret")) == "Error executing tool boom"
