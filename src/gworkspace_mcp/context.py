"""Shared helpers that every tool module uses. Read this before adding a tool.

How to add tools
----------------
Each file in ``gworkspace_mcp/tools/`` defines ``register(mcp, ctx)`` and declares its
tools inside it. ``tools/__init__.py`` calls every module's ``register``. Touch
only your own module.

1. Decorate each tool with ``@ctx.tool(mcp)``, or ``@ctx.tool(mcp, writes=True)``
   for any tool that creates, changes, moves, shares or deletes anything.
   ``writes=True`` makes the tool refuse a read-only account before any Google
   call happens. Inside a tool body, ``ctx.require_write(account)`` does the
   same check by hand. Saving a Gmail draft is a write.
   A tool that always sends email (``gmail_send``, say) uses
   ``@ctx.tool(mcp, sends=True)``. ``sends=True`` implies ``writes=True`` and
   also refuses a no-send account before any Google call. A read-only account
   counts as no-send. A tool that sends only sometimes (a reply or forward
   with an ``as_draft`` flag) registers with ``writes=True`` and calls
   ``ctx.require_send(account)`` in its body on the sending branch, before any
   Google call.
2. Give every tool that touches Google a last parameter
   ``account: str | None = None`` and pass it straight to ``ctx.service``.
   Say in the docstring that it is a label or email from ``accounts_list``.
3. Get an authed API client with ``ctx.service(account, "drive")``. The API
   name is one of ``drive``, ``docs``, ``sheets``, ``slides``, ``gmail``,
   ``calendar`` (or ``oauth2``). The version defaults to the current one
   (drive v3, docs v1, sheets v4, slides v1, gmail v1, calendar v3).
   ``ctx.service`` resolves the account, checks that the account was set up
   for that service and its token has the scope, refreshes the token, and
   caches the client. Each account is set up for only some services
   (``accounts add --services``), so when the check fails the error names the
   ``accounts add`` command that adds the service.
4. Accept files as bare IDs or URLs and turn them into IDs with
   ``resolve_file_id(value)``.
5. Let errors propagate. ``ctx.tool`` turns ``HttpError`` (through
   ``http_error_message``), account and token problems, and ``ValueError``
   into a short error the model can read. Do not catch them yourself unless
   you have a fallback, and use ``http_error_message(err)`` when you build
   your own message from an ``HttpError``.
6. Write a docstring for every tool. Claude reads it to choose the tool.
   Return plain strings, dicts or lists, and include ``webViewLink`` where a
   file is involved. Pass ``supportsAllDrives=True`` (and
   ``includeItemsFromAllDrives=True`` on lists) on Drive calls.
7. Write tool bodies as plain ``def`` functions and make blocking Google calls
   in them. MCPServer (mcp 2.x) runs each sync tool call on a worker thread, so
   a slow request does not hold up other calls. Do not make a tool ``async def``
   unless it awaits something, because an async body runs on the event loop.
8. Never print or return token values. Never call Google at import or
   registration time, since the server must start with no accounts.
9. Add tests under ``tests/`` that patch ``gworkspace_mcp.context.build`` so
   nothing reaches the network.
10. Name each tool ``<service>_<action>``, where the service is one of
    ``accounts``, ``drive``, ``docs``, ``sheets``, ``slides``, ``gmail`` or
    ``calendar`` and matches the module (``comments.py`` tools are ``drive_``).
    The function name is the tool name. Start the docstring with a sentence
    that names the service and the action, because clients that search for
    tools match names and descriptions. ``tests/test_server.py`` checks the
    prefix and treats the action after it as a write or a read.

Example::

    def register(mcp, ctx):
        @ctx.tool(mcp, writes=True)
        def drive_rename(file: str, name: str, account: str | None = None) -> dict:
            \"\"\"Rename a Drive file. `account` is a label or email from accounts_list.\"\"\"
            f = ctx.service(account, "drive").files().update(
                fileId=resolve_file_id(file), body={"name": name},
                fields="id,name,webViewLink", supportsAllDrives=True,
            ).execute()
            return f
"""

import inspect
import json
import re
from functools import wraps
from urllib.parse import parse_qs, urlparse

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from mcp.server.mcpserver.exceptions import ToolError

from .auth import AuthError, credentials_for
from .config import API_SCOPES, Account, ConfigError, Store

DEFAULT_VERSIONS = {"drive": "v3", "docs": "v1", "sheets": "v4", "slides": "v1",
                    "gmail": "v1", "calendar": "v3", "oauth2": "v2"}

_URL_ID = re.compile(
    r"/(?:document|spreadsheets|presentation|file|forms)/(?:u/\d+/)?d/([A-Za-z0-9_-]+)"
    r"|/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]+)"
)
_BARE_ID = re.compile(r"^[A-Za-z0-9_-]{10,}$")


def resolve_file_id(value: str) -> str:
    """Return a Drive file ID from a bare ID or a Docs, Sheets, Slides or Drive URL."""
    value = value.strip()
    match = _URL_ID.search(value)
    if match:
        return match.group(1) or match.group(2)
    if "?" in value or "id=" in value:
        ids = parse_qs(urlparse(value).query).get("id")
        if ids and _BARE_ID.match(ids[0]):
            return ids[0]
    if _BARE_ID.match(value):
        return value
    raise ValueError(f"Not a Google file ID or URL: {value!r}")


def http_error_message(err: HttpError) -> str:
    """Turn a googleapiclient HttpError into one short readable line."""
    status = getattr(err, "status_code", None) or getattr(err.resp, "status", "?")
    detail = ""
    try:
        body = json.loads(err.content.decode("utf-8") if isinstance(err.content, bytes) else err.content)
        detail = body.get("error", {}).get("message", "") if isinstance(body, dict) else ""
    except (ValueError, AttributeError, TypeError):
        pass
    detail = (detail or getattr(err, "reason", "") or "request failed").strip().rstrip(".")
    hint = {401: " The token may be revoked.", 403: " The account may lack access to this file.",
            404: " Check the ID and which account owns the file."}.get(int(status) if str(status).isdigit() else 0, "")
    return f"Google API error {status}: {detail}.{hint}"


class Context:
    """Account resolution, write guard, and cached Google API clients."""

    def __init__(self, store: Store):
        self.store = store
        # label -> (account file mtime, credentials, {"api/version": client})
        self._cache: dict[str, tuple[float, object, dict]] = {}
        # names of tools registered with writes=True (sends=True tools too)
        self.write_tools: set[str] = set()
        # names of tools registered with sends=True
        self.send_tools: set[str] = set()

    def account(self, account: str | Account | None) -> Account:
        """Resolve a label, email, or None (default or only account) to an Account."""
        return account if isinstance(account, Account) else self.store.resolve(account)

    def require_write(self, account: str | Account | None) -> Account:
        """Resolve the account and raise ConfigError if it is read-only."""
        acct = self.account(account)
        if acct.read_only:
            raise ConfigError(
                f"Account '{acct.label}' is read-only, so this tool cannot make changes. "
                f"Run 'gworkspace-mcp accounts add {acct.label} --force' without --read-only to allow writes."
            )
        return acct

    def require_send(self, account: str | Account | None) -> Account:
        """Resolve the account and raise ConfigError if it may not send email.

        No-send accounts and read-only accounts both refuse.
        """
        acct = self.account(account)
        if acct.read_only:
            raise ConfigError(
                f"Account '{acct.label}' is read-only, so this tool cannot send email or save drafts. "
                f"To allow it, run '{acct.add_command(read_only=False, no_send=False)}' (that is, --force without --read-only or --no-send)."
            )
        if acct.no_send:
            raise ConfigError(
                f"Account '{acct.label}' is set to no-send, so this tool cannot send email. "
                "Save a draft instead and let the user send it. To allow sending, run "
                f"'{acct.add_command(no_send=False)}' (that is, --force without --no-send)."
            )
        return acct

    def service(self, account: str | Account | None, api: str, version: str | None = None):
        """Return a cached, authed googleapiclient Resource for the resolved account."""
        acct = self.account(account)
        if api in API_SCOPES:
            if api not in acct.services:
                fix = acct.add_command(services=[*acct.services, api])
                current = ", ".join(acct.services) or "none"
                raise AuthError(f"Account '{acct.label}' is not set up for {api} (its services: {current}). "
                                f"Run '{fix}' in a terminal, then retry.")
            if not acct.granted(api):
                raise AuthError(f"Account '{acct.label}' was not granted access to the {api} API. "
                                f"Run '{acct.add_command()}' in a terminal, approve access to "
                                f"{api}, then retry.")
        cached = self._cache.get(acct.label)
        if cached is None or cached[0] != acct.mtime or not cached[1].valid:
            creds = credentials_for(self.store, acct)
            cached = (acct.mtime, creds, {})
            self._cache[acct.label] = cached
        key = f"{api}/{version or DEFAULT_VERSIONS[api]}"
        if key not in cached[2]:
            cached[2][key] = build(api, version or DEFAULT_VERSIONS[api],
                                   credentials=cached[1], cache_discovery=False)
        return cached[2][key]

    def tool(self, mcp, writes: bool = False, sends: bool = False, **tool_kwargs):
        """Decorator that registers fn on mcp with error conversion and the write and send guards.

        writes=True refuses read-only accounts. sends=True implies writes=True and
        also refuses no-send accounts. Both checks run before the body.
        """
        writes = writes or sends

        def decorator(fn):
            sig = inspect.signature(fn)

            @wraps(fn)
            def wrapper(*args, **kwargs):
                try:
                    if writes:
                        bound = sig.bind(*args, **kwargs)
                        bound.apply_defaults()
                        acct = self.require_write(bound.arguments.get("account"))
                        if sends:
                            self.require_send(acct)
                    return fn(*args, **kwargs)
                except HttpError as e:
                    raise ToolError(http_error_message(e)) from None
                except (AuthError, ConfigError, ValueError) as e:
                    raise ToolError(str(e)) from None

            name = tool_kwargs.get("name") or fn.__name__
            if writes:
                self.write_tools.add(name)
            if sends:
                self.send_tools.add(name)
            return mcp.tool(**tool_kwargs)(wrapper)

        return decorator
