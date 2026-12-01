from unittest import mock

import pytest

from conftest import add
from gworkspace_mcp import auth
from gworkspace_mcp.__main__ import main
from gworkspace_mcp.config import Account


def test_list(store, capsys):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    store.set_default("llc")
    main(["accounts", "list"])
    out = capsys.readouterr().out
    assert "llc\tme@llc.com\tread-write (default)" in out
    assert "personal\tme@gmail.com\tread-only" in out
    assert "fake-refresh" not in out and "fake-access" not in out


def test_list_empty(store, capsys):
    main(["accounts", "list"])
    assert "No accounts" in capsys.readouterr().out


def test_default(store, capsys):
    add(store, "llc", "me@llc.com")
    main(["accounts", "default", "llc"])
    assert store.default() == "llc"
    with pytest.raises(SystemExit, match="No account named 'nope'"):
        main(["accounts", "default", "nope"])


@pytest.mark.parametrize("revoked,phrase", [(True, "revoked its token"), (False, "failed")])
def test_remove(store, capsys, revoked, phrase):
    add(store, "llc", "me@llc.com")
    with mock.patch.object(auth, "revoke", return_value=revoked) as rv:
        main(["accounts", "remove", "llc"])
    rv.assert_called_once()
    assert store.labels() == []
    assert phrase in capsys.readouterr().out


def test_revoke_ignores_network_failure():
    with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
        assert auth.revoke({"refresh_token": "r"}) is False
    assert auth.revoke({}) is False


def test_add_rejects_bad_label(store):
    with pytest.raises(SystemExit, match="Invalid label"):
        main(["accounts", "add", "Bad Label"])


def test_add_refuses_overwrite_without_force(store):
    add(store, "llc", "me@llc.com")
    with mock.patch.object(auth, "sign_in") as sign_in:
        with pytest.raises(SystemExit, match="--force"):
            main(["accounts", "add", "llc"])
        sign_in.assert_not_called()


def test_add_with_force_and_read_only(store, capsys):
    add(store, "llc", "old@llc.com")
    fake = Account("llc", "new@llc.com", True, {})
    with mock.patch.object(auth, "sign_in", return_value=fake) as sign_in:
        main(["accounts", "add", "llc", "--read-only", "--force"])
    sign_in.assert_called_once_with(mock.ANY, "llc", True)
    assert "Signed in as new@llc.com" in capsys.readouterr().out


def test_add_without_client_secret(store):
    with pytest.raises(SystemExit, match="client secret not found"):
        main(["accounts", "add", "llc"])


def test_sign_in_flow_writes_account(store, tmp_path):
    store.client_secret.write_text("{}")
    flow = mock.MagicMock()
    flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/auth?x", "st8")
    flow.credentials.to_json.return_value = '{"refresh_token": "r", "scopes": []}'
    with mock.patch("google_auth_oauthlib.flow.Flow.from_client_secrets_file", return_value=flow), \
            mock.patch.object(auth, "fetch_email", return_value="me@llc.com"):
        account = auth.sign_in(store, "llc", False,
                               read=lambda _: "http://localhost:8765/?state=st8&code=C0DE",
                               out=lambda *_: None)
    flow.fetch_token.assert_called_once_with(code="C0DE")
    loaded = store.load("llc")
    assert (loaded.email, loaded.read_only, loaded.token) == ("me@llc.com", False, {"refresh_token": "r", "scopes": []})
    assert account.label == "llc"
