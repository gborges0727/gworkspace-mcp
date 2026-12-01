"""Worker threads: per-thread API clients, one token refresh at a time, atomic account files."""

import os
import threading
import time
from unittest import mock

import httplib2

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.config import READ_WRITE_SCOPES, Account, ConfigError, Store
from gworkspace_mcp.context import Context


def _in_thread(fn):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("value", fn()))
    t.start()
    t.join()
    return out["value"]


def test_each_thread_gets_its_own_http(store):
    """httplib2.Http is not thread-safe, so two worker threads must never share one."""
    add(store, "llc", "me@llc.com")
    ctx = Context(store)
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds) as cf:
        main = ctx.service("llc", "drive")  # the real build(), using the bundled discovery document
        other = _in_thread(lambda: ctx.service("llc", "drive"))
        assert ctx.service("llc", "drive") is main
        assert other is not main
        assert isinstance(main._http.http, httplib2.Http) and isinstance(other._http.http, httplib2.Http)
        assert main._http.http is not other._http.http
        assert main._http.credentials is creds and other._http.credentials is creds
        assert main._http.http.timeout == context.HTTP_TIMEOUT
        assert cf.call_count == 1  # credentials are still shared across threads


def test_thread_clients_rebuild_when_account_file_or_credentials_change(store):
    add(store, "llc", "me@llc.com")
    ctx = Context(store)
    with mock.patch.object(context, "credentials_for", side_effect=lambda s, a: mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build", side_effect=lambda *a, **k: object()) as build:
        first = ctx.service("llc", "drive")
        assert ctx.service("llc", "drive") is first
        path = store.account_path("llc")
        st = path.stat()
        os.utime(path, (st.st_atime, st.st_mtime + 5))
        second = ctx.service("llc", "drive")
        assert second is not first and build.call_count == 2
        ctx._creds["llc"][1].valid = False  # an expired token gets new credentials
        assert ctx.service("llc", "drive") is not second and build.call_count == 3


def test_only_one_thread_refreshes_a_token(store):
    add(store, "llc", "me@llc.com")
    ctx = Context(store)
    calls = []

    def slow_refresh(s, account):
        calls.append(threading.current_thread().name)
        time.sleep(0.05)
        account.token = dict(account.token, token="refreshed")
        s.save(account)  # a real refresh saves the account file, which changes its mtime
        return mock.MagicMock(valid=True)

    errors = []

    def worker():
        try:
            ctx.service("llc", "drive")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    with mock.patch.object(context, "credentials_for", side_effect=slow_refresh), \
            mock.patch.object(context, "build", side_effect=lambda *a, **k: object()):
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert errors == []
    assert len(calls) == 1


def test_concurrent_saves_never_leave_a_torn_account_file(tmp_path):
    """Reviewer repro: two writers and a reader for about a second; every load must parse."""
    store = Store(home=tmp_path)
    tok = {"token": "a" * 200, "refresh_token": "r", "client_id": "x", "client_secret": "y",
           "token_uri": "https://oauth2.googleapis.com/token", "scopes": READ_WRITE_SCOPES}
    store.save(Account("me", "me@x.com", False, tok))
    errors, loads = [], [0]
    stop = threading.Event()

    def writer(n):
        account = Account("me", "me@x.com", False, dict(tok, token="b" * n))
        while not stop.is_set():
            store.save(account)

    def reader():
        while not stop.is_set():
            try:
                store.load("me")
                loads[0] += 1
            except ConfigError as e:
                errors.append(str(e))

    threads = [threading.Thread(target=writer, args=(n,)) for n in (50, 400)] + [threading.Thread(target=reader)]
    for t in threads:
        t.start()
    time.sleep(1)
    stop.set()
    for t in threads:
        t.join()
    assert errors == [] and loads[0] > 0
    assert store.load("me").token["token"] in ("b" * 50, "b" * 400)
    assert sorted(p.name for p in (tmp_path / "accounts").iterdir()) == ["me.json"]
    assert oct((tmp_path / "accounts" / "me.json").stat().st_mode & 0o777) == "0o600"
