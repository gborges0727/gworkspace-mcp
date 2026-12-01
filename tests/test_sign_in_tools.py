"""accounts_add_start and accounts_add_finish, and the start/finish split the CLI shares."""

import io
import json
import stat
import time
from unittest import mock
from urllib.parse import parse_qs, urlparse

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from oauthlib.oauth2.rfc6749.errors import InvalidGrantError

from conftest import add
from gworkspace_mcp import auth
from gworkspace_mcp.__main__ import main
from gworkspace_mcp.config import API_SCOPES, IDENTITY_SCOPES, SERVICES
from gworkspace_mcp.server import create_server

SECRETS = ("C0DE", "verifier-secret", "new-refresh", "new-access", "client-secret-value", "fake-refresh")


class FakeFlow:
    """Stands in for google_auth_oauthlib's Flow. Each from_client_secrets_file call makes one."""

    made: list["FakeFlow"] = []
    granted = None
    email = "me@work.com"

    def __init__(self, kwargs):
        self.kwargs = kwargs
        self.code_verifier = kwargs.get("code_verifier")
        self.fetched = None
        self.credentials = mock.MagicMock()
        self.credentials.to_json.return_value = json.dumps(
            {"token": "new-access", "refresh_token": "new-refresh", "client_secret": "client-secret-value",
             "scopes": kwargs["scopes"]})
        self.credentials.granted_scopes = FakeFlow.granted

    def authorization_url(self, **kwargs):
        assert kwargs == {"access_type": "offline", "prompt": "consent"}
        if self.code_verifier is None and self.kwargs.get("autogenerate_code_verifier"):
            self.code_verifier = "verifier-secret"
        return "https://accounts.google.com/o/oauth2/auth?state=st8&client_id=x", "st8"

    def fetch_token(self, code):
        assert self.code_verifier == "verifier-secret"
        self.fetched = code


@pytest.fixture
def google(store):
    store.client_secret.write_text("{}")
    FakeFlow.made, FakeFlow.granted, FakeFlow.email = [], None, "me@work.com"

    def from_file(path, **kwargs):
        flow = FakeFlow(kwargs)
        FakeFlow.made.append(flow)
        return flow

    with mock.patch("google_auth_oauthlib.flow.Flow.from_client_secrets_file", side_effect=from_file), \
            mock.patch.object(auth, "fetch_email", side_effect=lambda creds: FakeFlow.email), \
            mock.patch.object(auth, "revoke", return_value=True) as revoke:
        yield revoke


def call(store, name, args):
    return anyio.run(create_server(store).call_tool, name, args).structured_content


def pending(store, label="work"):
    return store.home / "pending" / f"{label}.json"


REDIRECT = "http://localhost:8765/?state=st8&code=C0DE&scope=x"


def test_start_then_finish(store, google):
    start = call(store, "accounts_add_start", {"label": "work", "services": ["gmail", "calendar"],
                                               "no_send": True})
    assert start["url"].startswith("https://accounts.google.com/")
    assert (start["label"], start["services"], start["read_only"], start["no_send"]) == \
        ("work", ["gmail", "calendar"], False, True)
    for phrase in ("Advanced", "(unsafe)", "every permission box", "localhost", "paste it into the chat",
                   "admin", "test users", "accounts_add_finish"):
        assert phrase in start["instructions"], phrase
    flow = FakeFlow.made[0]
    assert flow.kwargs["redirect_uri"] == auth.REDIRECT_URI
    assert flow.kwargs["scopes"] == IDENTITY_SCOPES + [API_SCOPES["gmail"][0], API_SCOPES["calendar"][0]]

    path = pending(store)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    saved = json.loads(path.read_text())
    assert (saved["state"], saved["code_verifier"], saved["services"]) == ("st8", "verifier-secret",
                                                                           ["gmail", "calendar"])

    done = call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})
    assert done == {"label": "work", "email": "me@work.com", "services": ["gmail", "calendar"],
                    "read_only": False, "no_send": True, "granted_scopes_missing": []}
    second = FakeFlow.made[1]
    assert second.fetched == "C0DE"
    assert (second.kwargs["state"], second.kwargs["code_verifier"]) == ("st8", "verifier-secret")
    assert not path.exists()
    account = store.load("work")
    assert (account.email, account.no_send, account.token["refresh_token"]) == ("me@work.com", True, "new-refresh")
    text = json.dumps(start) + json.dumps(done)
    for secret in SECRETS:
        assert secret not in text, secret


def test_start_adds_drive_for_docs(store, google):
    start = call(store, "accounts_add_start", {"label": "work", "services": ["docs"], "read_only": True})
    assert start["services"] == ["drive", "docs"]
    assert "Drive was added" in start["instructions"]
    assert FakeFlow.made[0].kwargs["scopes"] == IDENTITY_SCOPES + [API_SCOPES["drive"][1], API_SCOPES["docs"][1]]


def test_start_defaults_to_every_service(store, google):
    assert call(store, "accounts_add_start", {"label": "work"})["services"] == list(SERVICES)


@pytest.mark.parametrize("args,phrase", [({"label": "Bad Label"}, "Invalid label"),
                                         ({"label": "work", "services": ["mail"]}, "Unknown service"),
                                         ({"label": "work", "services": []}, "No services")])
def test_start_rejects_bad_input(store, google, args, phrase):
    with pytest.raises(ToolError, match=phrase):
        call(store, "accounts_add_start", args)
    assert FakeFlow.made == []


def test_start_refuses_existing_label_without_replace(store, google):
    add(store, "work", "old@work.com")
    with pytest.raises(ToolError, match=r"already exists \(old@work.com\).*replace=true"):
        call(store, "accounts_add_start", {"label": "work"})
    assert FakeFlow.made == [] and not pending(store).exists()
    assert call(store, "accounts_add_start", {"label": "work", "replace": True})["url"]


def test_finish_refuses_state_mismatch(store, google):
    call(store, "accounts_add_start", {"label": "work"})
    with pytest.raises(ToolError, match="does not match.*Start again"):
        call(store, "accounts_add_finish", {"label": "work",
                                            "redirect_url": "http://localhost:8765/?state=other&code=C0DE"})
    assert store.labels() == []


def test_finish_refuses_expired_sign_in(store, google):
    call(store, "accounts_add_start", {"label": "work"})
    data = json.loads(pending(store).read_text())
    data["created"] = time.time() - 16 * 60
    pending(store).write_text(json.dumps(data))
    with pytest.raises(ToolError, match="expired after 15 minutes.*again"):
        call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})
    assert not pending(store).exists() and store.labels() == []


def test_finish_refuses_missing_sign_in(store, google):
    with pytest.raises(ToolError, match="No sign-in is waiting for 'work'.*again"):
        call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})


def test_finish_reports_refused_code_without_secrets(store, google):
    call(store, "accounts_add_start", {"label": "work"})
    with mock.patch.object(FakeFlow, "fetch_token", side_effect=InvalidGrantError()):
        with pytest.raises(ToolError, match="Google refused the sign-in code") as err:
            call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})
    assert "C0DE" not in str(err.value) and not pending(store).exists()


def test_replace_with_different_email_revokes_old_token(store, google):
    add(store, "work", "old@work.com")
    call(store, "accounts_add_start", {"label": "work", "replace": True})
    done = call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})
    assert done["email"] == "me@work.com"
    google.assert_called_once()
    assert google.call_args.args[0]["refresh_token"] == "fake-refresh"


def test_replace_with_same_email_keeps_grant(store, google):
    add(store, "work", "Me@Work.com")
    call(store, "accounts_add_start", {"label": "work", "replace": True})
    call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})
    google.assert_not_called()


def test_finish_reports_scopes_google_did_not_grant(store, google):
    FakeFlow.granted = IDENTITY_SCOPES + [API_SCOPES["gmail"][0]]
    call(store, "accounts_add_start", {"label": "work", "services": ["gmail", "calendar"]})
    done = call(store, "accounts_add_finish", {"label": "work", "redirect_url": REDIRECT})
    assert done["granted_scopes_missing"] == [API_SCOPES["calendar"][0]]


def test_cli_add_end_to_end(store, google, capsys, monkeypatch):
    add(store, "work", "old@work.com")
    FakeFlow.granted = IDENTITY_SCOPES + [API_SCOPES["gmail"][0]]
    monkeypatch.setattr("sys.stdin", io.StringIO(REDIRECT + "\n"))
    main(["accounts", "add", "work", "--force", "--services", "gmail,calendar"])
    out = capsys.readouterr().out
    assert "Adding account 'work' (read-write) for gmail, calendar." in out
    assert "https://accounts.google.com/o/oauth2/auth?state=st8" in out
    assert "Signed in as me@work.com. Saved account 'work'." in out
    assert "Revoked the old token for old@work.com" in out
    assert "did not grant access to calendar" in out
    assert "verifier-secret" not in out and "new-refresh" not in out
    assert FakeFlow.made[1].fetched == "C0DE"
    assert store.load("work").email == "me@work.com"
    assert not pending(store).exists()


def test_cli_cleans_up_pending_on_bad_paste(store, google, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("http://localhost:8765/?state=bad&code=C0DE\n"))
    with pytest.raises(SystemExit, match="does not match"):
        main(["accounts", "add", "work"])
    assert not pending(store).exists() and store.labels() == []


def test_start_url_state_matches_saved_state(store, google):
    url = auth.start_sign_in(store, "work", ["drive"], False, False)
    assert parse_qs(urlparse(url).query)["state"] == [json.loads(pending(store).read_text())["state"]]
