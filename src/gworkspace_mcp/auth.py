"""Paste-back OAuth sign-in, token refresh, and token revocation."""

import json
import os
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, urlparse

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from .config import CLI, SERVICES, Account, ConfigError, Store, all_scopes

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


def sign_in(store: Store, label: str, read_only: bool, read=input, out=print, *,
            services=SERVICES, no_send: bool = False) -> Account:
    """Interactive sign-in that needs no browser or listener on this machine.

    Requests the identity scopes plus one scope per service in `services`.
    """
    from google_auth_oauthlib.flow import Flow

    # Google may return extra or reordered scopes, which oauthlib would reject.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    if not store.client_secret.exists():
        raise ConfigError(
            f"OAuth client secret not found at {store.client_secret}. Download a Desktop app "
            "client JSON from Google Cloud Console and put it there, or set GWORKSPACE_MCP_CLIENT_SECRET."
        )
    flow = Flow.from_client_secrets_file(
        str(store.client_secret), scopes=all_scopes(read_only, services),
        redirect_uri=REDIRECT_URI, autogenerate_code_verifier=True,
    )
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    mode = "read-only" if read_only else "read-write"
    send = ", no-send" if no_send and not read_only else ""
    out(f"Adding account '{label}' ({mode}{send}) for {', '.join(services)}.\n")
    out("1. Open this URL on any device and approve access:\n")
    out(url + "\n")
    out("2. The browser then fails to load a localhost page. That is expected.")
    out("3. Copy the full URL from the address bar and paste it here.\n")
    code = parse_pasted_redirect(read("Pasted URL or code: "), state)
    flow.fetch_token(code=code)
    creds = flow.credentials
    token = json.loads(creds.to_json())
    # Record what Google granted, which can be less than asked under granular consent.
    if creds.granted_scopes:
        token["scopes"] = list(creds.granted_scopes)
    account = Account(label, fetch_email(creds), read_only, token,
                      services=list(services), no_send=no_send)
    store.save(account)
    return account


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
