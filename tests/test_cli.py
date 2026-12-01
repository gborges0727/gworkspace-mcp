import json
from unittest import mock

import pytest

from conftest import add
from gworkspace_mcp import auth
from gworkspace_mcp.__main__ import main
from gworkspace_mcp.config import API_SCOPES, IDENTITY_SCOPES, SERVICES, Account


def test_list(store, capsys):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com", read_only=True)
    store.set_default("llc")
    main(["accounts", "list"])
    out = capsys.readouterr().out
    assert "llc\tme@llc.com\tread-write, can send\tdrive,docs,sheets,slides,gmail,calendar (default)" in out
    assert "personal\tme@gmail.com\tread-only, no-send\tdrive,docs,sheets,slides,gmail,calendar\n" in out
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
    with mock.patch.object(auth, "sign_in", return_value=fake) as sign_in, \
            mock.patch.object(auth, "revoke", return_value=True):
        main(["accounts", "add", "llc", "--read-only", "--force"])
    sign_in.assert_called_once_with(mock.ANY, "llc", True, services=list(SERVICES), no_send=False)
    assert "Signed in as new@llc.com" in capsys.readouterr().out


@pytest.mark.parametrize("revoked,phrase", [(True, "Revoked the old token for old@llc.com"),
                                            (False, "Revoking the old token for old@llc.com at Google failed")])
def test_add_force_revokes_replaced_token(store, capsys, revoked, phrase):
    add(store, "llc", "old@llc.com")
    new = Account("llc", "new@llc.com", False, {"refresh_token": "new-refresh"})

    def sign_in(st, *a, **k):
        st.save(new)  # the real sign_in saves over the old account file
        return new

    with mock.patch.object(auth, "sign_in", side_effect=sign_in), \
            mock.patch.object(auth, "revoke", return_value=revoked) as revoke:
        main(["accounts", "add", "llc", "--force"])
    revoke.assert_called_once()
    assert revoke.call_args.args[0]["refresh_token"] == "fake-refresh"
    out = capsys.readouterr().out
    assert "Signed in as new@llc.com" in out and phrase in out
    assert store.load("llc").token == {"refresh_token": "new-refresh"}


def test_add_force_keeps_token_of_same_google_user(store, capsys):
    """Google revokes the whole grant, so revoking the same user's old token would kill the new one."""
    add(store, "llc", "me@llc.com")
    new = Account("llc", "Me@llc.com", False, {"refresh_token": "new-refresh"})
    with mock.patch.object(auth, "sign_in", return_value=new), mock.patch.object(auth, "revoke") as revoke:
        main(["accounts", "add", "llc", "--force"])
    revoke.assert_not_called()


def test_add_force_never_revokes_when_sign_in_fails(store):
    add(store, "llc", "old@llc.com")
    with mock.patch.object(auth, "sign_in", side_effect=ValueError("state mismatch")), \
            mock.patch.object(auth, "revoke") as revoke:
        with pytest.raises(SystemExit, match="state mismatch"):
            main(["accounts", "add", "llc", "--force"])
    revoke.assert_not_called()
    assert store.load("llc").email == "old@llc.com"


def test_hints_use_uvx_command(store, capsys):
    assert auth.reauth_hint("llc") == "Run 'uvx gworkspace-accounts-mcp accounts add llc --force' in a terminal, then retry."
    main(["accounts", "list"])
    assert "Run 'uvx gworkspace-accounts-mcp accounts add <label>'" in capsys.readouterr().out
    assert Account("x", None, False, {}, services=["drive"]).add_command() == \
        "uvx gworkspace-accounts-mcp accounts add x --force --services drive"


def test_add_without_client_secret(store):
    with pytest.raises(SystemExit, match="client secret not found"):
        main(["accounts", "add", "llc"])


def test_sign_in_flow_writes_account(store, tmp_path):
    store.client_secret.write_text("{}")
    flow = mock.MagicMock()
    flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/auth?x", "st8")
    flow.code_verifier = "verifier"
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


def test_list_shows_services_and_no_send(store, capsys):
    store.save(Account("mail", "me@mail.com", False, {"scopes": []}, services=["gmail"], no_send=True))
    main(["accounts", "list"])
    assert "mail\tme@mail.com\tread-write, no-send\tgmail\n" in capsys.readouterr().out


@pytest.mark.parametrize("value,services,added", [
    ("gmail,calendar", ["gmail", "calendar"], False),
    (" Calendar , gmail,gmail", ["gmail", "calendar"], False),
    ("sheets", ["drive", "sheets"], True),
    ("slides,gmail,docs", ["drive", "docs", "slides", "gmail"], True),
    ("drive,docs", ["drive", "docs"], False),
])
def test_add_services_parsing(store, capsys, value, services, added):
    with mock.patch.object(auth, "sign_in", return_value=Account("llc", "me@llc.com", False, {})) as sign_in:
        main(["accounts", "add", "llc", "--services", value])
    sign_in.assert_called_once_with(mock.ANY, "llc", False, services=services, no_send=False)
    assert ("Added drive" in capsys.readouterr().out) is added


@pytest.mark.parametrize("value,phrase", [("gmail,mail", "Unknown service 'mail'"), (" , ", "No services")])
def test_add_rejects_bad_services(store, value, phrase):
    with mock.patch.object(auth, "sign_in") as sign_in:
        with pytest.raises(SystemExit, match=phrase):
            main(["accounts", "add", "llc", "--services", value])
        sign_in.assert_not_called()


def test_add_no_send_passed_through(store):
    with mock.patch.object(auth, "sign_in", return_value=Account("llc", "me@llc.com", False, {})) as sign_in:
        main(["accounts", "add", "llc", "--no-send", "--services", "gmail"])
    sign_in.assert_called_once_with(mock.ANY, "llc", False, services=["gmail"], no_send=True)


def test_add_warns_when_google_grants_less(store, capsys):
    granted = Account("llc", "me@llc.com", False, {"scopes": [API_SCOPES["gmail"][0]]},
                      services=["gmail", "calendar"])
    with mock.patch.object(auth, "sign_in", return_value=granted):
        main(["accounts", "add", "llc", "--services", "gmail,calendar"])
    out = capsys.readouterr().out
    assert "did not grant access to calendar" in out
    assert "accounts add llc --force --services gmail,calendar" in out


def fake_flow(scopes):
    flow = mock.MagicMock()
    flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/auth?x", "st8")
    flow.credentials.to_json.return_value = '{"refresh_token": "r", "scopes": []}'
    flow.credentials.granted_scopes = scopes
    flow.code_verifier = "verifier"
    return flow


@pytest.mark.parametrize("read_only,no_send", [(False, True), (True, False)])
def test_sign_in_requests_only_chosen_scopes(store, read_only, no_send):
    store.client_secret.write_text("{}")
    flow = fake_flow(None)
    with mock.patch("google_auth_oauthlib.flow.Flow.from_client_secrets_file", return_value=flow) as fcs, \
            mock.patch.object(auth, "fetch_email", return_value="me@llc.com"):
        auth.sign_in(store, "llc", read_only, read=lambda _: "C0DE", out=lambda *_: None,
                     services=["drive", "gmail"], no_send=no_send)
    i = 1 if read_only else 0
    assert fcs.call_args.kwargs["scopes"] == IDENTITY_SCOPES + [API_SCOPES["drive"][i], API_SCOPES["gmail"][i]]
    data = json.loads(store.account_path("llc").read_text())
    assert (data["services"], data["no_send"], data["read_only"]) == (["drive", "gmail"], no_send, read_only)
    loaded = store.load("llc")
    assert (loaded.services, loaded.no_send) == (["drive", "gmail"], no_send)


def test_sign_in_defaults_to_all_services(store):
    store.client_secret.write_text("{}")
    flow = fake_flow(None)
    with mock.patch("google_auth_oauthlib.flow.Flow.from_client_secrets_file", return_value=flow) as fcs, \
            mock.patch.object(auth, "fetch_email", return_value="me@llc.com"):
        auth.sign_in(store, "llc", False, read=lambda _: "C0DE", out=lambda *_: None)
    assert fcs.call_args.kwargs["scopes"] == IDENTITY_SCOPES + [API_SCOPES[s][0] for s in SERVICES]
    assert store.load("llc").services == list(SERVICES)


def test_old_account_file_derives_services_from_scopes(store):
    drive_rw, docs_ro = API_SCOPES["drive"][0], API_SCOPES["docs"][1]
    path = store.account_path("old")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"label": "old", "email": "me@old.com", "read_only": False,
                                "token": {"scopes": ["openid", drive_rw, docs_ro]}}))
    loaded = store.load("old")
    assert loaded.services == ["drive", "docs"]
    assert loaded.no_send is False and loaded.can_send
