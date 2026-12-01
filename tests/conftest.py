import pytest

from gworkspace_mcp.config import READ_ONLY_SCOPES, READ_WRITE_SCOPES, Account, Store

FAKE_TOKEN = {"token": "fake-access", "refresh_token": "fake-refresh", "client_id": "x",
              "client_secret": "y", "token_uri": "https://oauth2.googleapis.com/token",
              "scopes": []}


@pytest.fixture
def store(tmp_path, monkeypatch):
    # The config home is a subfolder, so tests can use tmp_path for files that tools
    # may read and write (tools refuse paths inside the config home).
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("GWORKSPACE_MCP_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("GWORKSPACE_MCP_CLIENT_SECRET", raising=False)
    return Store()


def add(store: Store, label: str, email: str, read_only: bool = False) -> Account:
    token = {**FAKE_TOKEN, "scopes": READ_ONLY_SCOPES if read_only else READ_WRITE_SCOPES}
    account = Account(label, email, read_only, token)
    store.save(account)
    return account
