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
   with an ``as_draft`` flag, or ``drive_share`` with a notification email)
   registers with ``writes=True`` and calls ``ctx.require_send(account)`` in its
   body on the sending branch, before any Google call.
2. Give every tool that touches Google a last parameter
   ``account: str | None = None`` and pass it straight to ``ctx.service``.
   Say in the docstring that it is a label or email from ``accounts_list``.
3. Get an authed API client with ``ctx.service(account, "drive")``. The API
   name is one of ``drive``, ``docs``, ``sheets``, ``slides``, ``gmail``,
   ``calendar`` (or ``oauth2``). The version defaults to the current one
   (drive v3, docs v1, sheets v4, slides v1, gmail v1, calendar v3).
   ``ctx.service`` resolves the account, checks that the account was set up
   for that service and its token has the scope, refreshes the token, and
   caches the client. Credentials are cached per account and refreshed by one
   thread at a time. Clients are cached per worker thread, because each owns an
   ``httplib2.Http`` that is not safe to share, so never keep a client in a
   variable that outlives the tool call. Each account is set up for only some services
   (``accounts add --services``), so when the check fails the error names the
   ``accounts add`` command that adds the service.
4. Accept files as bare IDs or URLs and turn them into IDs with
   ``resolve_file_id(value)``.
5. Let errors propagate. ``ctx.tool`` turns ``HttpError`` (through
   ``http_error_message``), account and token problems (including a
   ``RefreshError`` raised mid-request), network errors and timeouts,
   ``OSError`` and ``ValueError`` into a short error the model can read. Do not catch them yourself unless
   you have a fallback, and use ``http_error_message(err)`` when you build
   your own message from an ``HttpError``.
6. Write a docstring for every tool. Claude reads it to choose the tool.
   Return plain strings, dicts or lists, and include ``webViewLink`` where a
   file is involved. Annotate the return type (``-> dict`` or ``-> list[dict]``)
   so the client gets the result as structured content as well as JSON text. Pass ``supportsAllDrives=True`` (and
   ``includeItemsFromAllDrives=True`` on lists) on Drive calls.
7. Write tool bodies as plain ``def`` functions and make blocking Google calls
   in them. MCPServer (mcp 2.x) runs each sync tool call on a worker thread, so
   a slow request does not hold up other calls. Do not make a tool ``async def``
   unless it awaits something, because an async body runs on the event loop.
8. Never open a local path that came from a tool argument directly. Tool
   arguments can come from an untrusted email or document, so one call must not
   read a secret or overwrite a file. Use these instead:

   - ``ctx.local_read_path(p)`` returns the real path of a file the tool may
     read (to upload or attach it), or raises ValueError.
   - ``ctx.local_write_path(p, default_name)`` returns the path a tool may write.
     When ``p`` is an existing folder, the file is ``default_name`` inside it. A
     missing folder is refused, never created.
   - ``ctx.write_local_file(path, data, overwrite)`` writes bytes, or calls
     ``data(file)`` to stream them, into a temp file in the same folder and puts
     it at ``path`` only when the write succeeds. It refuses symbolic links, and
     refuses an existing file unless ``overwrite`` is true. Give every tool that
     saves a file an ``overwrite: bool = False`` argument and pass it through.

   Both path helpers expand ``~``, follow symbolic links, and then refuse the
   config home, the folder that holds the OAuth client secret, and any hidden
   file or folder under the home folder (``~/.ssh``, ``~/.aws``, ``~/.config``,
   ``~/.zshrc``). When ``GWORKSPACE_MCP_FILE_ROOTS`` is set (folders separated by
   ``os.pathsep``), they also refuse anything outside those folders.
   ``default_file_roots`` holds the default for when it is unset. Say in the
   docstring which folders are allowed and that existing files are kept unless
   ``overwrite`` is true.
9. Never print or return token values. Never call Google at import or
   registration time, since the server must start with no accounts.
10. Add tests under ``tests/`` that patch ``gworkspace_mcp.context.build`` so
    nothing reaches the network. The fake build receives ``http=`` (an
    ``AuthorizedHttp``), not ``credentials=``, so give it ``**kwargs``.
11. Name each tool ``<service>_<action>``, where the service is one of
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

import contextlib
import inspect
import json
import os
import re
import socket
import tempfile
import threading
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import google_auth_httplib2
import httplib2
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from mcp.server.mcpserver.exceptions import ToolError

from .auth import AuthError, credentials_for, refresh_refused
from .config import API_SCOPES, CLI, Account, ConfigError, Store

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


# ---- local files ------------------------------------------------------------------

FILE_ROOTS_ENV = "GWORKSPACE_MCP_FILE_ROOTS"
HTTP_TIMEOUT = 60
# Read once at import, because os.umask can only be read by setting it.
_UMASK = os.umask(0o022)
os.umask(_UMASK)


def default_file_roots() -> list[str] | None:
    """The folders local file tools may use when GWORKSPACE_MCP_FILE_ROOTS is unset.

    None allows any folder that the other rules in check_local_path allow. Change the
    default here and nowhere else.
    """
    return None


def file_roots(env=None) -> list[Path] | None:
    """The allowed folders as real paths, or None when any folder is allowed."""
    env = os.environ if env is None else env
    value = env.get(FILE_ROOTS_ENV, "").strip()
    raw = [p for p in value.split(os.pathsep) if p.strip()] if value else default_file_roots()
    if raw is None:
        return None
    return [Path(os.path.realpath(os.path.expanduser(p.strip()))) for p in raw]


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def check_local_path(real: Path, shown: str, store: Store, env=None) -> None:
    """Raise ValueError when tools may not read or write the real path `real`.

    `shown` is the path as the caller gave it, for the message. Refused: anything in
    the config home or the folder holding the client secret, anything under the
    user's home folder whose path below home has a part starting with '.', and,
    when GWORKSPACE_MCP_FILE_ROOTS is set, anything outside those folders.
    """
    protected = [(Path(os.path.realpath(store.home)), "the gworkspace-mcp config folder, which holds account tokens"),
                 (Path(os.path.realpath(store.client_secret.parent)), "the folder that holds the OAuth client secret")]
    for folder, what in protected:
        if _inside(real, folder):
            raise ValueError(f"Refusing to use {shown}: it is inside {what} ({folder}). "
                             "Tools may not read or write files there.")
    home = Path(os.path.realpath(Path.home()))
    if _inside(real, home):
        hidden = next((part for part in real.relative_to(home).parts if part.startswith(".")), None)
        if hidden:
            raise ValueError(f"Refusing to use {shown}: it is a hidden file or inside a hidden folder "
                             f"({hidden}) in the home folder. Tools may not read or write hidden files "
                             "such as ~/.ssh, ~/.aws or ~/.config. Ask the user to move the file to a "
                             "regular folder if they want it used.")
    roots = file_roots(env)
    if roots is not None and not any(_inside(real, root) for root in roots):
        allowed = ", ".join(str(r) for r in roots) or "none"
        raise ValueError(f"Refusing to use {shown}: it is outside the folders this server may use "
                         f"({allowed}). The user can change them with the {FILE_ROOTS_ENV} "
                         "environment variable.")


def safe_file_name(name: str | None, fallback: str = "download") -> str:
    """A file name with no folder part and no leading dot, for writing inside a folder."""
    cleaned = re.sub(r"[/\\\x00]", "_", name or "").strip().lstrip(".").strip()
    return cleaned if cleaned and cleaned != ".." else fallback


def write_local_file(path: Path, data: bytes | Callable, overwrite: bool = False) -> int:
    """Write bytes, or call data(file) to write them, to path in one step. Returns the size.

    The bytes go to a temp file in the same folder, which replaces path only after the
    write succeeds, so a failed write leaves any existing file untouched. A symbolic
    link at path is refused. An existing file is refused unless overwrite is true.
    """
    path = Path(path)
    if os.path.islink(path):
        raise ValueError(f"Refusing to write {path}: it is a symbolic link. Pick another file name.")
    if os.path.lexists(path):
        if not overwrite:
            raise ValueError(f"Refusing to write {path}: the file already exists and is kept. "
                             "Pick another file name, or pass overwrite=true if the user wants it replaced.")
        if not path.is_file():
            raise ValueError(f"Refusing to write {path}: it exists and is not a regular file.")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name[:40]}.", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            if callable(data):
                data(fh)
            else:
                fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644 & ~_UMASK)
        size = os.path.getsize(tmp)
        if overwrite:
            os.replace(tmp, path)
        else:
            _place_new(tmp, path)
        return size
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _place_new(tmp: str, path: Path) -> None:
    """Move tmp to path without replacing a file that appeared there meanwhile."""
    try:
        os.link(tmp, path)  # fails if path exists, so nothing is clobbered
    except FileExistsError:
        raise ValueError(f"Refusing to write {path}: the file already exists and is kept. "
                         "Pick another file name, or pass overwrite=true if the user wants it replaced.") from None
    except OSError:
        # Filesystems without hard links: check once more, then rename.
        if os.path.lexists(path):
            raise ValueError(f"Refusing to write {path}: the file already exists and is kept.") from None
        os.replace(tmp, path)
        return
    os.unlink(tmp)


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
    hint = {401: " The token may be revoked.",
            403: " The account may lack access to this file, or the file may be locked "
                 "(unlock it with drive_update(locked=false)).",
            404: " Check the ID and which account owns the file."}.get(int(status) if str(status).isdigit() else 0, "")
    return f"Google API error {status}: {detail}.{hint}"


class Context:
    """Account resolution, write guard, and cached Google API clients."""

    def __init__(self, store: Store):
        self.store = store
        # label -> (account file mtime, credentials), shared by all threads
        self._creds: dict[str, tuple[float, object]] = {}
        # label -> lock, so only one thread loads or refreshes an account's token
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # per thread: label -> (mtime, credentials, {"api/version": client}). Each client
        # has its own httplib2.Http, which is not safe to share between threads.
        self._local = threading.local()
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
                f"Run '{CLI} accounts add {acct.label} --force' without --read-only to allow writes."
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
        mtime, creds = self._credentials(acct)
        clients = self._local.__dict__.setdefault("clients", {})
        mine = clients.get(acct.label)
        if mine is None or mine[0] != mtime or mine[1] is not creds:
            mine = (mtime, creds, {})
            clients[acct.label] = mine
        version = version or DEFAULT_VERSIONS[api]
        key = f"{api}/{version}"
        if key not in mine[2]:
            http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=HTTP_TIMEOUT))
            mine[2][key] = build(api, version, http=http, cache_discovery=False)
        return mine[2][key]

    def _credentials(self, acct: Account) -> tuple[float, object]:
        """Return (account file mtime, valid credentials), loading or refreshing them once."""
        with self._locks_guard:
            lock = self._locks.setdefault(acct.label, threading.Lock())
        with lock:
            cached = self._creds.get(acct.label)
            if cached is not None and cached[1].valid and cached[0] in (acct.mtime, self._file_mtime(acct)):
                # The second check covers a thread that loaded the account just before
                # another thread refreshed and saved its token.
                return cached
            creds = credentials_for(self.store, acct)
            cached = (acct.mtime, creds)
            self._creds[acct.label] = cached
            return cached

    def _file_mtime(self, acct: Account) -> float | None:
        try:
            return self.store.account_path(acct.label).stat().st_mtime
        except OSError:
            return None

    # ---- local files -------------------------------------------------------------

    def local_read_path(self, p: str) -> Path:
        """Return the real path of a local file a tool may read, or raise ValueError.

        Expands ~ and follows symbolic links, then applies check_local_path.
        """
        if not p or not str(p).strip():
            raise ValueError("The local path is empty.")
        real = Path(os.path.realpath(os.path.expanduser(str(p))))
        check_local_path(real, str(p), self.store)
        if not real.is_file():
            raise ValueError(f"No file at {p}.")
        return real

    def local_write_path(self, p: str, default_name: str | None = None) -> Path:
        """Return the path a tool may write a new file to, or raise ValueError.

        When p is an existing folder, the file is default_name (made safe) inside it.
        The folder must already exist. Pass the result to write_local_file, which also
        refuses an existing file unless the tool's overwrite argument is true.
        """
        if not p or not str(p).strip():
            raise ValueError("The local path is empty.")
        expanded = Path(os.path.expanduser(str(p)))
        if expanded.is_dir():
            if not default_name:
                raise ValueError(f"{p} is a folder. Give a file path.")
            expanded = expanded / safe_file_name(default_name)
        elif str(p).endswith(("/", os.sep)):
            raise ValueError(f"The folder {p} does not exist. Pick an existing folder.")
        if expanded.name in ("", ".", ".."):
            raise ValueError(f"{p} does not name a file.")
        parent = Path(os.path.realpath(expanded.parent))
        if not parent.is_dir():
            raise ValueError(f"The folder {expanded.parent} does not exist. Pick an existing folder; "
                             "this server does not create folders.")
        target = parent / expanded.name
        check_local_path(target, str(p), self.store)
        if os.path.islink(target):
            check_local_path(Path(os.path.realpath(target)), str(p), self.store)
        return target

    def write_local_file(self, path: Path, data: bytes | Callable, overwrite: bool = False) -> int:
        """Write a file at a path from local_write_path. See the module function write_local_file."""
        return write_local_file(path, data, overwrite)

    def _label_for(self, sig, args, kwargs) -> str:
        """The label of the account a tool call used, or the account argument as given."""
        try:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            name = bound.arguments.get("account")
        except TypeError:
            name = None
        try:
            return self.account(name).label
        except (ConfigError, ValueError):
            return name or "the account"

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
                except RefreshError:
                    raise ToolError(refresh_refused(self._label_for(sig, args, kwargs))) from None
                except TransportError as e:
                    raise ToolError(f"Could not reach Google: {e}") from None
                except (TimeoutError, socket.timeout) as e:
                    raise ToolError(f"Google did not answer in time ({str(e) or 'timed out'}). Retry.") from None
                except (ConnectionError, httplib2.HttpLib2Error) as e:
                    raise ToolError(f"Could not reach Google: {e}") from None
                except OSError as e:
                    raise ToolError(str(e)) from None

            if sig.return_annotation is dict:
                # MCPServer publishes no output schema for a bare `dict` return, so the
                # result would arrive only as JSON text. dict[str, Any] makes it also
                # return the dict as structured content.
                wrapper.__signature__ = sig.replace(return_annotation=dict[str, Any])
            name = tool_kwargs.get("name") or fn.__name__
            if writes:
                self.write_tools.add(name)
            if sends:
                self.send_tools.add(name)
            return mcp.tool(**tool_kwargs)(wrapper)

        return decorator
