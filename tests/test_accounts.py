import stat

import pytest

from conftest import add
from gworkspace_mcp.config import ConfigError


def test_files_are_private(store):
    add(store, "llc", "me@llc.com")
    path = store.account_path("llc")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.accounts_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.home.stat().st_mode) == 0o700


def test_resolve_by_label_and_email(store):
    add(store, "llc", "Me@LLC.com")
    add(store, "personal", "me@gmail.com")
    assert store.resolve("personal").label == "personal"
    assert store.resolve("me@llc.com").label == "llc"
    assert store.resolve("ME@GMAIL.COM").label == "personal"


def test_resolve_default(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com")
    store.set_default("personal")
    assert store.resolve(None).label == "personal"


def test_resolve_single_account_fallback(store):
    add(store, "llc", "me@llc.com")
    assert store.resolve(None).label == "llc"


def test_resolve_ambiguous(store):
    add(store, "llc", "me@llc.com")
    add(store, "personal", "me@gmail.com")
    with pytest.raises(ConfigError, match="llc, personal"):
        store.resolve(None)


def test_resolve_unknown(store):
    add(store, "llc", "me@llc.com")
    with pytest.raises(ConfigError, match="Unknown account 'work'.*llc"):
        store.resolve("work")


def test_resolve_none_configured(store):
    with pytest.raises(ConfigError, match="accounts add"):
        store.resolve(None)


def test_remove_clears_default(store):
    add(store, "llc", "me@llc.com")
    store.set_default("llc")
    store.remove("llc")
    assert store.default() is None and store.labels() == []
