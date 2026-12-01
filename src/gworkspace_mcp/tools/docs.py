"""Google Docs tools that read and edit document content."""

from googleapiclient.errors import HttpError

from ..context import resolve_file_id


def _link(ctx, account, doc_id: str) -> str | None:
    return ctx.service(account, "drive").files().get(
        fileId=doc_id, fields="webViewLink", supportsAllDrives=True
    ).execute().get("webViewLink")


def register(mcp, ctx):
    @ctx.tool(mcp)
    def read_doc(doc: str, account: str | None = None) -> dict:
        """Read a Google Doc as Markdown (plain text if Markdown export fails).

        `doc` is a document ID or a docs.google.com URL. `account` is a label or
        email from list_accounts. Returns title, webViewLink, format and text.
        """
        doc_id = resolve_file_id(doc)
        files = ctx.service(account, "drive").files()
        meta = files.get(fileId=doc_id, fields="name,webViewLink", supportsAllDrives=True).execute()
        try:
            data, fmt = files.export(fileId=doc_id, mimeType="text/markdown").execute(), "markdown"
        except HttpError:
            data, fmt = files.export(fileId=doc_id, mimeType="text/plain").execute(), "plain"
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        return {"title": meta["name"], "webViewLink": meta.get("webViewLink"), "format": fmt, "text": text}

    @ctx.tool(mcp, writes=True)
    def append_text(doc: str, text: str, account: str | None = None) -> dict:
        """Append plain text to the end of a Google Doc's body.

        `doc` is a document ID or URL. Start `text` with a newline to begin a new
        paragraph. `account` is a label or email from list_accounts and must not be read-only.
        """
        doc_id = resolve_file_id(doc)
        ctx.service(account, "docs").documents().batchUpdate(
            documentId=doc_id,
            body={"requests": [{"insertText": {"text": text, "endOfSegmentLocation": {}}}]},
        ).execute()
        return {"appended_chars": len(text), "webViewLink": _link(ctx, account, doc_id)}

    @ctx.tool(mcp, writes=True)
    def replace_text(doc: str, find: str, replace: str, match_case: bool = True,
                     account: str | None = None) -> dict:
        """Replace every occurrence of `find` with `replace` in a Google Doc.

        `doc` is a document ID or URL. `account` is a label or email from
        list_accounts and must not be read-only. Returns how many occurrences changed.
        """
        doc_id = resolve_file_id(doc)
        resp = ctx.service(account, "docs").documents().batchUpdate(
            documentId=doc_id,
            body={"requests": [{"replaceAllText": {
                "containsText": {"text": find, "matchCase": match_case},
                "replaceText": replace,
            }}]},
        ).execute()
        changed = resp.get("replies", [{}])[0].get("replaceAllText", {}).get("occurrencesChanged", 0)
        return {"occurrences_changed": changed, "webViewLink": _link(ctx, account, doc_id)}
