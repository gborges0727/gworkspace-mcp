"""Command line: `serve` (the default) and `accounts add|list|remove|default`."""

import argparse
import sys

from .config import NEEDS_DRIVE, SERVICES, ConfigError, Store, parse_services, validate_label


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Google Workspace MCP server for several Google accounts.")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the stdio MCP server (default)")
    acc = sub.add_parser("accounts", help="manage signed-in Google accounts").add_subparsers(
        dest="action", required=True)
    add = acc.add_parser("add", help="sign in to a Google account")
    add.add_argument("label")
    add.add_argument("--read-only", action="store_true", help="request read-only scopes")
    add.add_argument("--force", action="store_true", help="replace an existing account with this label")
    add.add_argument("--services", default=",".join(SERVICES),
                     help=f"comma-separated services to sign in for (default: {','.join(SERVICES)})")
    add.add_argument("--no-send", action="store_true",
                     help="block tools that send email; drafts still work")
    acc.add_parser("list", help="list accounts")
    rm = acc.add_parser("remove", help="delete an account and revoke its token")
    rm.add_argument("label")
    de = acc.add_parser("default", help="set the default account")
    de.add_argument("label")
    return p


def _accounts(args, store: Store) -> None:
    from . import auth

    if args.action == "add":
        label = validate_label(args.label)
        services, drive_added = parse_services(args.services)
        if store.account_path(label).exists() and not args.force:
            raise ConfigError(f"Account '{label}' already exists. Pass --force to replace it.")
        if drive_added:
            print(f"Added drive to the services, because the {', '.join(NEEDS_DRIVE)} tools "
                  "use Drive for links and folder moves.")
        try:
            account = auth.sign_in(store, label, args.read_only, services=services, no_send=args.no_send)
        except ValueError as e:
            raise ConfigError(str(e)) from None
        print(f"\nSigned in as {account.email}. Saved account '{label}'.")
        missing = [s for s in account.services if account.token.get("scopes") and not account.granted(s)]
        if missing:
            print(f"Google did not grant access to {', '.join(missing)}, so those tools will fail "
                  f"for '{label}'. Run '{account.add_command()}' and approve every box to fix it.")
    elif args.action == "list":
        default = store.default()
        accounts = store.accounts()
        if not accounts:
            print("No accounts. Run 'gworkspace-mcp accounts add <label>'.")
        for a in accounts:
            mode = "read-only" if a.read_only else "read-write"
            send = "can send" if a.can_send else "no-send"
            mark = " (default)" if a.label == default else ""
            print(f"{a.label}\t{a.email or '?'}\t{mode}, {send}\t{','.join(a.services) or 'no services'}{mark}")
    elif args.action == "remove":
        account = store.remove(args.label)
        if auth.revoke(account.token):
            print(f"Removed '{account.label}' and revoked its token.")
        else:
            print(f"Removed '{account.label}'. Revoking the token at Google failed, "
                  "so revoke access at https://myaccount.google.com/permissions if needed.")
    elif args.action == "default":
        store.set_default(validate_label(args.label))
        print(f"Default account is now '{args.label}'.")


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    store = Store()
    try:
        if args.command == "accounts":
            _accounts(args, store)
        else:
            from .server import create_server

            create_server(store).run()
    except ConfigError as e:
        raise SystemExit(f"gworkspace-mcp: {e}")


if __name__ == "__main__":
    main()
