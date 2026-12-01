"""Config home, OAuth client secret location, and the per-account files."""

import contextlib
import json
import os
import re
import tempfile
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
    "gmail": ("https://www.googleapis.com/auth/gmail.modify",
              "https://www.googleapis.com/auth/gmail.readonly"),
    "calendar": ("https://www.googleapis.com/auth/calendar",
                 "https://www.googleapis.com/auth/calendar.readonly"),
}
# The command users run to manage accounts. uvx works for every install.
CLI = "uvx gworkspace-accounts-mcp"
# Services an account can be signed in for, in display order.
SERVICES = tuple(API_SCOPES)
# Docs, Sheets and Slides tools call Drive for links and folder moves.
NEEDS_DRIVE = ("docs", "sheets", "slides")
READ_WRITE_SCOPES = [rw for rw, _ in API_SCOPES.values()]
READ_ONLY_SCOPES = [ro for _, ro in API_SCOPES.values()]
IDENTITY_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class ConfigError(Exception):
    pass


def api_scopes(read_only: bool) -> list[str]:
    return READ_ONLY_SCOPES if read_only else READ_WRITE_SCOPES


def all_scopes(read_only: bool, services=SERVICES) -> list[str]:
    """Return the identity scopes plus one scope per service, read-only or read-write."""
    return IDENTITY_SCOPES + [API_SCOPES[s][1 if read_only else 0] for s in services]


def parse_services(value: str) -> tuple[list[str], bool]:
    """Parse a comma-separated service list into (services in SERVICES order, drive_added).

    Adds drive when docs, sheets or slides is chosen without it.
    """
    names = {n.strip().lower() for n in value.split(",") if n.strip()}
    unknown = sorted(names - set(SERVICES))
    if unknown:
        raise ConfigError(f"Unknown service {', '.join(map(repr, unknown))}. "
                          f"Choose from: {','.join(SERVICES)}.")
    if not names:
        raise ConfigError(f"No services given. Choose from: {','.join(SERVICES)}.")
    drive_added = "drive" not in names and bool(names & set(NEEDS_DRIVE))
    if drive_added:
        names.add("drive")
    return [s for s in SERVICES if s in names], drive_added


def services_from_scopes(scopes) -> list[str]:
    """Derive services from granted scopes, for account files that predate `services`."""
    granted = set(scopes or [])
    return [s for s in SERVICES if granted & set(API_SCOPES[s])]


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
    """Write data as JSON readable only by the owner, replacing path in one step.

    The JSON goes to a temp file in the same folder first, so a reader never sees a
    half-written file and a failed write leaves the old file in place.
    """
    private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@dataclass
class Account:
    label: str
    email: str | None
    read_only: bool
    token: dict = field(repr=False)
    mtime: float = 0.0
    # None means derive from the token's granted scopes (account files from before services).
    services: list[str] | None = None
    no_send: bool = False

    def __post_init__(self):
        if self.services is None:
            self.services = services_from_scopes(self.token.get("scopes"))
        else:
            self.services = [s for s in SERVICES if s in self.services]

    @property
    def can_send(self) -> bool:
        """False for no-send accounts. A read-only account cannot send either."""
        return not (self.no_send or self.read_only)

    def granted(self, api: str) -> bool:
        """True when the token holds a scope that covers api for this account's mode."""
        rw, ro = API_SCOPES[api]
        scopes = set(self.token.get("scopes") or [])
        return rw in scopes or (self.read_only and ro in scopes)

    def add_command(self, services=None, read_only: bool | None = None, no_send: bool | None = None) -> str:
        """The `accounts add --force` command that re-creates this account, with any changes given."""
        read_only = self.read_only if read_only is None else read_only
        no_send = self.no_send if no_send is None else no_send
        names = ",".join(services or self.services or SERVICES)
        cmd = f"{CLI} accounts add {self.label} --force --services {names}"
        return cmd + (" --read-only" if read_only else "") + (" --no-send" if no_send else "")

    def public(self, default: str | None) -> dict:
        return {"label": self.label, "email": self.email, "read_only": self.read_only,
                "services": list(self.services), "no_send": not self.can_send,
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
                       data.get("token") or {}, mtime, data.get("services"),
                       bool(data.get("no_send")))

    def save(self, account: Account) -> None:
        path = self.account_path(account.label)
        private_dir(self.home)
        write_private_json(path, {"label": account.label, "email": account.email,
                                  "read_only": account.read_only, "services": account.services,
                                  "no_send": account.no_send, "token": account.token})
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
        available = ", ".join(labels) or f"none (run '{CLI} accounts add <label>')"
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
            raise ConfigError(f"No Google accounts are set up. Run '{CLI} accounts add <label>'.")
        raise ConfigError(f"Several accounts exist and none is the default. Pass account as one of: {available}.")
