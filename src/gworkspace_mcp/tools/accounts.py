"""Account tools."""

from .. import auth
from ..config import NEEDS_DRIVE, SERVICES, ConfigError, parse_services, validate_label

ADD_INSTRUCTIONS = (
    "Give the user this URL and tell them: open it in a browser and pick the Google account "
    "to add. If Google warns that the app is unverified, click Advanced, then click "
    "'Go to <app name> (unsafe)'. Check every permission box and click Continue. The browser "
    "then fails to load a localhost page, which is expected. Copy that page's full address "
    "from the address bar and paste it into the chat. Then call accounts_add_finish with the "
    "same label and the pasted address as redirect_url. The link works for 15 minutes. "
    "A Google Workspace account may need its admin to trust the app before sign-in works. "
    "An app left in Testing status only accepts Google accounts added as test users."
)


def register(mcp, ctx):
    @ctx.tool(mcp)
    def accounts_list() -> list[dict]:
        """List the Google accounts this server can use: label, email, read_only, services, no_send, and default.

        `services` lists the Google services the account is set up for (drive, docs, sheets,
        slides, gmail, calendar). Tools for other services fail on that account. `no_send`
        is true when the account may not send email (read-only accounts included), so save
        a draft there instead. Pass a label or email as `account` to the other tools to
        choose one. To add a new account, call accounts_add_start and then
        accounts_add_finish.
        """
        default = ctx.store.default()
        return [a.public(default) for a in ctx.store.accounts()]

    @ctx.tool(mcp)
    def accounts_add_start(label: str, services: list[str] | None = None, read_only: bool = False,
                           no_send: bool = False, replace: bool = False) -> dict:
        """Start signing in a Google account so this server can use it. Returns a Google sign-in URL for the user.

        `label` is a short name the user picks, such as work or personal (1 to 32 characters
        of a-z, 0-9, '_' or '-'). `services` picks which of drive, docs, sheets, slides, gmail
        and calendar the account grants. Leave it out for all six. Choosing docs, sheets or
        slides adds drive too. `read_only` asks Google only for read access. `no_send` blocks
        sending email while drafts still work. `replace` must be true to replace an account
        that already has this label. Follow the returned `instructions`, then call
        accounts_add_finish with the address the user pastes back.
        """
        label = validate_label(label.strip().lower())
        chosen, drive_added = parse_services(",".join(SERVICES if services is None else services))
        if ctx.store.account_path(label).exists() and not replace:
            try:
                email = ctx.store.load(label).email or "an unknown email"
            except ConfigError:
                email = "an unreadable account file"
            raise ConfigError(f"Account '{label}' already exists ({email}). Ask the user whether to "
                              "replace it, and if so call accounts_add_start again with replace=true.")
        url = auth.start_sign_in(ctx.store, label, chosen, read_only, no_send)
        instructions = ADD_INSTRUCTIONS
        if drive_added:
            instructions += (f" Drive was added to the services, because the {', '.join(NEEDS_DRIVE)} "
                             "tools use Drive for links and folder moves.")
        return {"url": url, "label": label, "services": chosen, "read_only": read_only,
                "no_send": no_send, "instructions": instructions}

    @ctx.tool(mcp)
    def accounts_add_finish(label: str, redirect_url: str) -> dict:
        """Finish signing in a Google account and save it, using the address the user pasted back.

        `label` is the label given to accounts_add_start. `redirect_url` is the full localhost
        address the user copied from the browser after approving access. Returns the
        signed-in email. When `granted_scopes_missing` is not empty, the user left some
        permission boxes unchecked, so ask them to start again with accounts_add_start
        (replace=true) and check every box.
        """
        label = validate_label(label.strip().lower())
        old = None
        if ctx.store.account_path(label).exists():
            try:
                old = ctx.store.load(label)
            except ConfigError:
                old = None  # an unreadable file holds no token we could revoke
        account = auth.finish_sign_in(ctx.store, label, redirect_url)
        if auth.should_revoke_replaced(old, account):
            auth.revoke(old.token)  # best effort; Google drops unused tokens after six months
        return {"label": account.label, "email": account.email, "services": list(account.services),
                "read_only": account.read_only, "no_send": account.no_send,
                "granted_scopes_missing": auth.missing_scopes(account)}
