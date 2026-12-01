"""Google Drive tools that find and create files."""

from googleapiclient.http import MediaInMemoryUpload

DOC_MIME = "application/vnd.google-apps.document"


def escape_query(text: str) -> str:
    """Escape a string for use inside single quotes in a Drive query."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


def build_search_query(query: str, mime_type: str = DOC_MIME) -> str:
    q = f"mimeType='{mime_type}' and trashed=false"
    if query.strip():
        term = escape_query(query.strip())
        q += f" and (name contains '{term}' or fullText contains '{term}')"
    return q


def register(mcp, ctx):
    @ctx.tool(mcp)
    def search_docs(query: str = "", limit: int = 20, account: str | None = None) -> list[dict]:
        """Search Google Docs (including shared drives) by title or full text.

        An empty query lists the most recently modified docs. Returns id, name,
        modifiedTime and webViewLink for each match. `account` is a label or email
        from list_accounts.
        """
        params = dict(
            q=build_search_query(query),
            pageSize=max(1, min(limit, 100)),
            fields="files(id,name,modifiedTime,webViewLink)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        if not query.strip():  # Drive refuses orderBy on fullText queries.
            params["orderBy"] = "modifiedTime desc"
        return ctx.service(account, "drive").files().list(**params).execute().get("files", [])

    @ctx.tool(mcp, writes=True)
    def create_doc(title: str, markdown: str = "", folder_id: str | None = None,
                   account: str | None = None) -> dict:
        """Create a new Google Doc from Markdown, which Drive converts to formatting.

        Puts it in the Drive folder `folder_id` when given, else in My Drive.
        `account` is a label or email from list_accounts and must not be read-only.
        Returns the new doc's id, name and webViewLink.
        """
        body = {"name": title, "mimeType": DOC_MIME}
        if folder_id:
            body["parents"] = [folder_id]
        media = MediaInMemoryUpload(markdown.encode("utf-8"), mimetype="text/markdown", resumable=False)
        f = ctx.service(account, "drive").files().create(
            body=body, media_body=media, fields="id,name,webViewLink", supportsAllDrives=True
        ).execute()
        return {"id": f["id"], "name": f["name"], "webViewLink": f.get("webViewLink")}
