"""Paste-back OAuth sign-in, token refresh, and token revocation."""

import contextlib
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from oauthlib.oauth2.rfc6749.errors import OAuth2Error
from googleapiclient.discovery import build

from .config import (API_SCOPES, CLI, SERVICES, Account, ConfigError, Store, all_scopes,
                     private_dir, validate_label, write_private_json)

REDIRECT_URI = "http://localhost:8765/"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"


class AuthError(Exception):
    pass


def reauth_hint(label: str) -> str:
    return f"Run '{CLI} accounts add {label} --force' in a terminal, then retry."


def refresh_refused(label: str) -> str:
    """The error text for a token Google will no longer refresh."""
    return f"Google refused to refresh the token for '{label}'. {reauth_hint(label)}"


def parse_pasted_redirect(pasted: str, expected_state: str) -> str:
    """Return the authorization code from a pasted redirect URL or a bare code."""
    pasted = pasted.strip()
    if not pasted:
        raise ValueError("Nothing was pasted.")
    if "://" not in pasted and "?" in pasted:
        # A paste without the scheme, such as localhost:8765/?state=...&code=...
        pasted = "http://" + pasted
    if "://" not in pasted and "code=" not in pasted:
        return pasted
    query = parse_qs(urlparse(pasted).query if "://" in pasted else pasted.lstrip("?"))
    if "error" in query:
        raise ValueError(f"Google returned an error: {query['error'][0]}")
    if query.get("state", [None])[0] != expected_state:
        raise ValueError("The state in the pasted URL does not match this sign-in. Start again.")
    code = query.get("code", [None])[0]
    if not code:
        raise ValueError("The pasted URL has no code parameter.")
    return code


def fetch_email(creds: Credentials) -> str | None:
    svc = build("oauth2", "v2", credentials=creds, cache_discovery=False)
    return svc.userinfo().get().execute().get("email")


PENDING_MAX_AGE = 15 * 60  # seconds a started sign-in stays valid


def _pending_path(store: Store, label: str) -> Path:
    return store.home / "pending" / f"{validate_label(label)}.json"


def _flow(store: Store, read_only: bool, services, **kwargs):
    from google_auth_oauthlib.flow import Flow

    # Google may return extra or reordered scopes, which oauthlib would reject.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    if not store.client_secret.exists():
        raise ConfigError(
            f"OAuth client secret not found at {store.client_secret}. Download a Desktop app "
            "client JSON from Google Cloud Console and put it there, or set GWORKSPACE_MCP_CLIENT_SECRET."
        )
    return Flow.from_client_secrets_file(
        str(store.client_secret), scopes=all_scopes(read_only, services),
        redirect_uri=REDIRECT_URI, **kwargs,
    )


def start_sign_in(store: Store, label: str, services=SERVICES, read_only: bool = False,
                  no_send: bool = False) -> str:
    """Begin a paste-back sign-in for label and return the Google authorization URL.

    Saves the state and PKCE code verifier to <home>/pending/<label>.json (mode 600),
    so finish_sign_in can complete the sign-in later, even from another process.
    """
    path = _pending_path(store, label)
    services = [s for s in SERVICES if s in services]
    flow = _flow(store, read_only, services, autogenerate_code_verifier=True)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    private_dir(store.home)
    write_private_json(path, {"label": label, "services": services, "read_only": read_only,
                              "no_send": no_send, "state": state,
                              "code_verifier": flow.code_verifier, "created": time.time()})
    return url


def discard_sign_in(store: Store, label: str) -> None:
    """Delete the saved state of a started sign-in, if any."""
    with contextlib.suppress(OSError):
        _pending_path(store, label).unlink()


def finish_sign_in(store: Store, label: str, pasted: str) -> Account:
    """Complete a sign-in begun by start_sign_in and save the account.

    pasted is the redirect URL (or bare code) the user copied from the browser.
    Raises ValueError, with a message that says to start again, when no sign-in is
    waiting, it is older than 15 minutes, or the URL belongs to another sign-in.
    """
    path = _pending_path(store, label)
    again = f"Start signing in '{label}' again."
    try:
        pending = json.loads(path.read_text())
    except FileNotFoundError:
        raise ValueError(f"No sign-in is waiting for '{label}'. {again}") from None
    except (OSError, ValueError):
        discard_sign_in(store, label)
        raise ValueError(f"The saved sign-in for '{label}' is unreadable. {again}") from None
    if time.time() - float(pending.get("created", 0)) > PENDING_MAX_AGE:
        discard_sign_in(store, label)
        raise ValueError(f"The sign-in for '{label}' expired after 15 minutes. {again}")
    code = parse_pasted_redirect(pasted, pending["state"])
    services, read_only, no_send = pending["services"], bool(pending["read_only"]), bool(pending["no_send"])
    flow = _flow(store, read_only, services, state=pending["state"],
                 code_verifier=pending["code_verifier"], autogenerate_code_verifier=False)
    try:
        flow.fetch_token(code=code)
    except OAuth2Error as e:
        # A code works once, so a refused one means a new sign-in.
        discard_sign_in(store, label)
        raise ValueError(f"Google refused the sign-in code ({e.error}). {again}") from None
    creds = flow.credentials
    token = json.loads(creds.to_json())
    # Record what Google granted, which can be less than asked under granular consent.
    if creds.granted_scopes:
        token["scopes"] = list(creds.granted_scopes)
    account = Account(label, fetch_email(creds), read_only, token,
                      services=list(services), no_send=no_send)
    store.save(account)
    discard_sign_in(store, label)
    return account


def missing_scopes(account: Account) -> list[str]:
    """Scopes the account asked for but Google did not grant. Empty when the grant is unknown."""
    if not account.token.get("scopes"):
        return []
    i = 1 if account.read_only else 0
    return [API_SCOPES[s][i] for s in account.services if not account.granted(s)]


def should_revoke_replaced(old: Account | None, new: Account) -> bool:
    """True when the token of an account that a new sign-in replaced should be revoked.

    Google revokes the whole grant for a user and OAuth client, so revoking the old
    token of the same Google user would also cut off the token just saved. When the
    emails match, or either is unknown, the old token is left alone. Google drops a
    refresh token that goes unused for six months.
    """
    old_value = old and (old.token.get("refresh_token") or old.token.get("token"))
    if not old_value or old_value == (new.token.get("refresh_token") or new.token.get("token")):
        return False
    return bool(old.email and new.email) and old.email.lower() != new.email.lower()


def sign_in(store: Store, label: str, read_only: bool, read=input, out=print, *,
            services=SERVICES, no_send: bool = False) -> Account:
    """Interactive sign-in that needs no browser or listener on this machine.

    Requests the identity scopes plus one scope per service in `services`.
    """
    url = start_sign_in(store, label, services, read_only, no_send)
    try:
        mode = "read-only" if read_only else "read-write"
        send = ", no-send" if no_send and not read_only else ""
        out(f"Adding account '{label}' ({mode}{send}) for {', '.join(services)}.\n")
        out("1. Open this URL on any device and approve access:\n")
        out(url + "\n")
        out("2. The browser then fails to load a localhost page. That is expected.")
        out("3. Copy the full URL from the address bar and paste it here.\n")
        return finish_sign_in(store, label, read("Pasted URL or code: "))
    finally:
        discard_sign_in(store, label)


def credentials_for(store: Store, account: Account) -> Credentials:
    """Build credentials for an account, refreshing and saving them when expired."""
    if not account.token.get("refresh_token") and not account.token.get("token"):
        raise AuthError(f"Account '{account.label}' has no token. {reauth_hint(account.label)}")
    try:
        creds = Credentials.from_authorized_user_info(account.token)
    except ValueError as e:
        raise AuthError(f"Account '{account.label}' has a bad token ({e}). {reauth_hint(account.label)}")
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError:
            raise AuthError(refresh_refused(account.label)) from None
        account.token = json.loads(creds.to_json())
        store.save(account)
    return creds


def revoke(token: dict, timeout: float = 10) -> bool:
    """Ask Google to revoke a token. Returns False when the request fails."""
    value = token.get("refresh_token") or token.get("token")
    if not value:
        return False
    req = urllib.request.Request(
        REVOKE_URL, data=urllib.parse.urlencode({"token": value}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except OSError:
        return False
