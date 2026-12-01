"""Config home, OAuth client secret location, and the per-account files."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

# Google API name -> (read-write scope, read-only scope).
API_SCOPES = {
    "drive": ("https://www.googleapis.com/auth/drive",
              "https://www.googleapis.com/auth/drive.readonly"),
    "docs": ("https://www.googleapis.com/auth/documents",
             "https://www.googleapis.com/auth/documents.readonly"),
    "sheets": ("https://www.googleapis.com/auth/spreadsheets",
               "https://www.googleapis.com/auth/spreadsheets.readonly"),
    "slides": ("https://www.googleapis.com/auth/presentations",
               "https://www.googleapis.com/auth/presentations.readonly"),
}
READ_WRITE_SCOPES = [rw for rw, _ in API_SCOPES.values()]
READ_ONLY_SCOPES = [ro for _, ro in API_SCOPES.values()]
IDENTITY_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class ConfigError(Exception):
    pass


def api_scopes(read_only: bool) -> list[str]:
    return READ_ONLY_SCOPES if read_only else READ_WRITE_SCOPES


def all_scopes(read_only: bool) -> list[str]:
    return IDENTITY_SCOPES + api_scopes(read_only)


def validate_label(label: str) -> str:
    if not LABEL_RE.match(label):
        raise ConfigError(
            f"Invalid label {label!r}. Use 1 to 32 characters of a-z, 0-9, '_' or '-', "
            "starting with a letter or digit."
        )
    return label


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def write_private_json(path: Path, data: dict) -> None:
    private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(path, 0o600)


@dataclass
class Account:
    label: str
    email: str | None
    read_only: bool
    token: dict = field(repr=False)
    mtime: float = 0.0

    def public(self, default: str | None) -> dict:
        return {"label": self.label, "email": self.email, "read_only": self.read_only,
                "default": self.label == default}


class Store:
    """Reads and writes everything under the config home."""

    def __init__(self, home: Path | None = None, env=None):
        env = os.environ if env is None else env
        if home is None:
            if env.get("GWORKSPACE_MCP_HOME"):
                home = Path(env["GWORKSPACE_MCP_HOME"])
            else:
                base = Path(env.get("XDG_CONFIG_HOME") or "~/.config").expanduser()
                home = base / "gworkspace-mcp"
        self.home = Path(home).expanduser()
        secret = env.get("GWORKSPACE_MCP_CLIENT_SECRET")
        self.client_secret = Path(secret).expanduser() if secret else self.home / "client_secret.json"

    @property
    def accounts_dir(self) -> Path:
        return self.home / "accounts"

    def account_path(self, label: str) -> Path:
        return self.accounts_dir / f"{validate_label(label)}.json"

    def load(self, label: str) -> Account:
        path = self.account_path(label)
        try:
            data = json.loads(path.read_text())
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            raise ConfigError(f"No account named {label!r}.") from None
        except (OSError, ValueError) as e:
            raise ConfigError(f"Cannot read account file {path}: {e}") from None
        return Account(label, data.get("email"), bool(data.get("read_only")),
                       data.get("token") or {}, mtime)

    def save(self, account: Account) -> None:
        path = self.account_path(account.label)
        private_dir(self.home)
        write_private_json(path, {"label": account.label, "email": account.email,
                                  "read_only": account.read_only, "token": account.token})
        account.mtime = path.stat().st_mtime

    def labels(self) -> list[str]:
        if not self.accounts_dir.is_dir():
            return []
        return sorted(p.stem for p in self.accounts_dir.glob("*.json") if LABEL_RE.match(p.stem))

    def accounts(self) -> list[Account]:
        return [self.load(label) for label in self.labels()]

    def remove(self, label: str) -> Account:
        account = self.load(label)
        self.account_path(label).unlink()
        if self.default() == label:
            self._write_config({k: v for k, v in self._read_config().items() if k != "default_account"})
        return account

    def _read_config(self) -> dict:
        try:
            return json.loads((self.home / "config.json").read_text())
        except (OSError, ValueError):
            return {}

    def _write_config(self, data: dict) -> None:
        private_dir(self.home)
        write_private_json(self.home / "config.json", data)

    def default(self) -> str | None:
        return self._read_config().get("default_account")

    def set_default(self, label: str) -> None:
        self.load(label)
        self._write_config({**self._read_config(), "default_account": label})

    def resolve(self, name: str | None) -> Account:
        """Pick an account by label or email, else the default, else the only one."""
        labels = self.labels()
        available = ", ".join(labels) or "none (run 'gworkspace-mcp accounts add <label>')"
        if name:
            key = name.strip().lower()
            if key in labels:
                return self.load(key)
            for account in self.accounts():
                if account.email and account.email.lower() == key:
                    return account
            raise ConfigError(f"Unknown account {name!r}. Available accounts: {available}.")
        default = self.default()
        if default and default in labels:
            return self.load(default)
        if len(labels) == 1:
            return self.load(labels[0])
        if not labels:
            raise ConfigError("No Google accounts are set up. Run 'gworkspace-mcp accounts add <label>'.")
        raise ConfigError(f"Several accounts exist and none is the default. Pass account as one of: {available}.")
