"""Start the real server over stdio with an empty config home and list its tools."""

import os
import shutil
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def list_tools(home: Path) -> list[str]:
    params = StdioServerParameters(
        command=shutil.which("uv"),
        args=["run", "--project", str(ROOT), "gworkspace-mcp", "serve"],
        env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "GWORKSPACE_MCP_HOME": str(home)},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "gworkspace"
            assert "list_accounts" in (init.instructions or "")
            return sorted(t.name for t in (await session.list_tools()).tools)


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not on PATH")
def test_stdio_lists_six_tools(tmp_path):
    names = anyio.run(list_tools, tmp_path / "empty-home")
    assert names == sorted(["list_accounts", "search_docs", "read_doc",
                            "create_doc", "append_text", "replace_text"])
