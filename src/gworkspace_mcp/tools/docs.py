"""Google Docs tools: read the document structure, outline it, and edit it."""

from ..context import resolve_file_id
from .docs_outline import find_text, outline

SUGGESTIONS_VIEW_MODES = ("SUGGESTIONS_INLINE", "PREVIEW_SUGGESTIONS_ACCEPTED", "PREVIEW_WITHOUT_SUGGESTIONS")


def _link(ctx, account, doc_id: str) -> str | None:
    return ctx.service(account, "drive").files().get(
        fileId=doc_id, fields="webViewLink", supportsAllDrives=True
    ).execute().get("webViewLink")


def write_control(required_revision_id: str | None, target_revision_id: str | None) -> dict | None:
    """Build the batchUpdate writeControl, or None when no revision id is given."""
    if required_revision_id and target_revision_id:
        raise ValueError("Pass required_revision_id or target_revision_id, not both.")
    if required_revision_id:
        return {"requiredRevisionId": required_revision_id}
    if target_revision_id:
        return {"targetRevisionId": target_revision_id}
    return None


def register(mcp, ctx):
    @ctx.tool(mcp)
    def docs_read(doc: str, fields: str | None = None, include_tabs_content: bool = True,
                 suggestions_view_mode: str | None = None, account: str | None = None) -> dict:
        """Return a Google Doc's full structure as Docs API JSON (documents.get).

        The result lists every structural element with its startIndex and endIndex,
        plus the doc's `revisionId`. It is large, so prefer docs_outline to find
        positions and the Drive tool drive_read_content to read the text.
        Pass the `revisionId` to docs_batch_update as `required_revision_id`.

        `doc` is a document ID or a docs.google.com URL. `fields` is an optional
        partial-response mask, e.g. "revisionId,tabs(tabProperties)".
        With `include_tabs_content` true (the default) the content sits under
        `tabs[].documentTab`; with false only the first tab fills the top-level `body`.
        `suggestions_view_mode` is one of SUGGESTIONS_INLINE,
        PREVIEW_SUGGESTIONS_ACCEPTED or PREVIEW_WITHOUT_SUGGESTIONS (default: what the
        account's access allows). `account` is a label or email from accounts_list.
        """
        kwargs = {"documentId": resolve_file_id(doc), "includeTabsContent": include_tabs_content}
        if suggestions_view_mode is not None:
            if suggestions_view_mode not in SUGGESTIONS_VIEW_MODES:
                raise ValueError(f"suggestions_view_mode must be one of {', '.join(SUGGESTIONS_VIEW_MODES)}.")
            kwargs["suggestionsViewMode"] = suggestions_view_mode
        if fields:
            kwargs["fields"] = fields
        return ctx.service(account, "docs").documents().get(**kwargs).execute()

    @ctx.tool(mcp)
    def docs_outline(doc: str, tab_id: str | None = None, find: str | None = None,
                        account: str | None = None) -> dict:
        """List a Google Doc's structure compactly, or find a string's exact indexes.

        Use this before docs_batch_update to get valid indexes. Returns documentId,
        revisionId, every tab (tabId, title), and for one tab (`tab_id`, default the
        first) each body element: kind (paragraph, table, section_break,
        table_of_contents), startIndex, endIndex, namedStyleType and headingLevel,
        bulletNestingLevel for list items, and text cut to 200 characters. Tables give
        rows, columns and each cell's startIndex, endIndex and text (80 characters).
        Text in a pending suggestion shows as [+inserted] or [-deleted].

        With `find`, returns instead every case-sensitive occurrence of that string
        in the tab's body with its absolute startIndex and endIndex, whether it sits
        in a suggestion, and the bold, italic and link state of its text.
        Indexes count UTF-16 code units, as the Docs API does.
        `doc` is a document ID or URL. `account` is a label or email from accounts_list.
        """
        data = ctx.service(account, "docs").documents().get(
            documentId=resolve_file_id(doc), includeTabsContent=True
        ).execute()
        return find_text(data, find, tab_id) if find is not None else outline(data, tab_id)

    @ctx.tool(mcp, writes=True)
    def docs_batch_update(doc: str, requests: list[dict], required_revision_id: str | None = None,
                   target_revision_id: str | None = None, account: str | None = None) -> dict:
        """Send raw Docs API requests to a Google Doc in one atomic documents.batchUpdate.

        `requests` is a list of Docs API Request objects, each with one key. Common ones:
        insertText, deleteContentRange, replaceAllText, updateTextStyle,
        updateParagraphStyle, createParagraphBullets, insertTable, insertInlineImage,
        createHeader, createFooter, createFootnote, insertPageBreak, addDocumentTab,
        updateDocumentStyle, replaceNamedRangeContent. Example:
        [{"insertText": {"location": {"index": 1}, "text": "Hello\\n"}}].

        Rules:
        - Each request shifts the indexes after it. An index from docs_outline is
          valid only for the first request that touches that region, so order the
          requests from the highest index to the lowest.
        - When the doc has several tabs, add "tabId" to every location and range.
        - Always pass `required_revision_id` (the revisionId from a fresh docs_read or
          docs_outline) unless every request is replaceAllText. The call then fails
          instead of editing the wrong text when someone changed the doc meanwhile.
          `target_revision_id` instead merges your edits onto that revision; pass at
          most one of the two.

        Returns the replies (one per request) and the new requiredRevisionId for the
        next call. `doc` is a document ID or URL. `account` is a label or email from
        accounts_list and must not be read-only.
        """
        if not isinstance(requests, list) or not requests:
            raise ValueError("requests must be a non-empty list of Docs API request objects.")
        control = write_control(required_revision_id, target_revision_id)
        doc_id = resolve_file_id(doc)
        body: dict = {"requests": requests}
        if control:
            body["writeControl"] = control
        resp = ctx.service(account, "docs").documents().batchUpdate(documentId=doc_id, body=body).execute()
        return {
            "documentId": resp.get("documentId", doc_id),
            "replies": resp.get("replies", []),
            "requiredRevisionId": resp.get("writeControl", {}).get("requiredRevisionId"),
            "webViewLink": f"https://docs.google.com/document/d/{doc_id}/edit",
        }

    @ctx.tool(mcp, writes=True)
    def docs_append_text(doc: str, text: str, tab_id: str | None = None, account: str | None = None) -> dict:
        """Append plain text to the end of a Google Doc's body.

        `doc` is a document ID or URL. Start `text` with a newline to begin a new
        paragraph. `tab_id` (from docs_outline) picks the tab; the default is the
        first tab. `account` is a label or email from accounts_list and must not be read-only.
        """
        doc_id = resolve_file_id(doc)
        location = {"tabId": tab_id} if tab_id else {}
        ctx.service(account, "docs").documents().batchUpdate(
            documentId=doc_id,
            body={"requests": [{"insertText": {"text": text, "endOfSegmentLocation": location}}]},
        ).execute()
        return {"appended_chars": len(text), "webViewLink": _link(ctx, account, doc_id)}

    @ctx.tool(mcp, writes=True)
    def docs_replace_text(doc: str, find: str, replace: str, match_case: bool = True,
                     tab_id: str | None = None, account: str | None = None) -> dict:
        """Replace every occurrence of `find` with `replace` in a Google Doc.

        `doc` is a document ID or URL. `tab_id` limits the change to one tab; the
        default changes every tab. `account` is a label or email from
        accounts_list and must not be read-only. Returns how many occurrences changed.
        """
        doc_id = resolve_file_id(doc)
        request = {"containsText": {"text": find, "matchCase": match_case}, "replaceText": replace}
        if tab_id:
            request["tabsCriteria"] = {"tabIds": [tab_id]}
        resp = ctx.service(account, "docs").documents().batchUpdate(
            documentId=doc_id, body={"requests": [{"replaceAllText": request}]},
        ).execute()
        changed = resp.get("replies", [{}])[0].get("replaceAllText", {}).get("occurrencesChanged", 0)
        return {"occurrences_changed": changed, "webViewLink": _link(ctx, account, doc_id)}
