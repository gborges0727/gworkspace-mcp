"""Account tools."""


def register(mcp, ctx):
    @ctx.tool(mcp)
    def list_accounts() -> list[dict]:
        """List the Google accounts this server can use: label, email, read_only, and default.

        Pass a label or email as `account` to the other tools to choose one.
        """
        default = ctx.store.default()
        return [a.public(default) for a in ctx.store.accounts()]
