"""Account tools."""


def register(mcp, ctx):
    @ctx.tool(mcp)
    def list_accounts() -> list[dict]:
        """List the Google accounts this server can use: label, email, read_only, services, no_send, and default.

        `services` lists the Google services the account is set up for (drive, docs, sheets,
        slides, gmail, calendar). Tools for other services fail on that account. `no_send`
        is true when the account may not send email (read-only accounts included), so save
        a draft there instead. Pass a label or email as `account` to the other tools to
        choose one.
        """
        default = ctx.store.default()
        return [a.public(default) for a in ctx.store.accounts()]
