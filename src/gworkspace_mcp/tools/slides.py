"""Google Slides tools: read, outline, thumbnail, batch update, replace text, create."""

import os
import urllib.request
from pathlib import Path

from mcp.server.mcpserver import Image

from ..context import resolve_file_id
from .slides_outline import outline

THUMBNAIL_SIZES = ("LARGE", "MEDIUM", "SMALL")
DOWNLOAD_TIMEOUT = 30


def _download(url: str) -> bytes:
    """Fetch a thumbnail contentUrl with a plain HTTPS GET (no OAuth token)."""
    if not url.startswith("https://"):
        raise ValueError(f"Refusing to download a non-HTTPS thumbnail URL: {url!r}")
    with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT) as resp:  # noqa: S310
        return resp.read()


def _save_path(save_to: str, page_id: str) -> Path:
    path = Path(os.path.expanduser(save_to))
    if path.is_dir() or save_to.endswith(("/", os.sep)):
        path.mkdir(parents=True, exist_ok=True)
        path = path / f"{page_id}.png"
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _edit_url(presentation_id: str) -> str:
    return f"https://docs.google.com/presentation/d/{presentation_id}/edit"


def register(mcp, ctx):
    def presentations(account):
        return ctx.service(account, "slides").presentations()

    @ctx.tool(mcp)
    def read_presentation(presentation: str, fields: str | None = None, account: str | None = None) -> dict:
        """Read a Google Slides presentation with presentations.get (the full JSON).

        The full result is large (every slide, layout, master and text run). Call
        get_presentation_outline first and use this only when you need details the
        outline leaves out, ideally with `fields` (a partial-response mask such as
        "slides(objectId,pageElements(objectId,shape/text))") to cut the size.
        The result's `revisionId` is what you pass to update_presentation as
        `required_revision_id`. `presentation` is a presentation ID or a
        docs.google.com/presentation URL. `account` is a label or email from list_accounts.
        """
        kwargs = {"presentationId": resolve_file_id(presentation)}
        if fields:
            kwargs["fields"] = fields
        return presentations(account).get(**kwargs).execute()

    @ctx.tool(mcp)
    def get_presentation_outline(presentation: str, account: str | None = None) -> dict:
        """Return a compact outline of a Google Slides presentation. Start here.

        Returns presentationId, title, revisionId, pageSize in points, the layouts
        (objectId, displayName) and, per slide: objectId, index, layout objectId,
        every page element (objectId, kind such as TEXT_BOX/RECTANGLE/image/table/
        line/video/sheetsChart/group, placeholder type, x/y/width/height in points
        with scaling applied, text cut to 200 characters), the speaker notes text,
        and notesObjectId (the notes body placeholder; insertText into it to edit
        speaker notes). `presentation` is an ID or docs.google.com/presentation URL.
        `account` is a label or email from list_accounts.
        """
        pres = presentations(account).get(presentationId=resolve_file_id(presentation)).execute()
        return outline(pres)

    @ctx.tool(mcp)
    def read_slide_page(presentation: str, page_id: str, fields: str | None = None,
                        account: str | None = None) -> dict:
        """Read one page (slide, layout, master or notes page) with presentations.pages.get.

        `page_id` is the page objectId from get_presentation_outline. `fields` is an
        optional partial-response mask. `presentation` is an ID or URL. `account`
        is a label or email from list_accounts.
        """
        kwargs = {"presentationId": resolve_file_id(presentation), "pageObjectId": page_id}
        if fields:
            kwargs["fields"] = fields
        return presentations(account).pages().get(**kwargs).execute()

    @ctx.tool(mcp)
    def read_slide_page_thumbnail(presentation: str, page_id: str, size: str = "LARGE",
                                  save_to: str | None = None, account: str | None = None) -> Image:
        """Render one slide as a PNG image you can look at.

        `size` is LARGE (1600px wide), MEDIUM (800px) or SMALL (200px). With
        `save_to` (a local file path, or a directory to write <page_id>.png into;
        ~ is expanded) the PNG is also written to disk. `page_id` is the slide
        objectId from get_presentation_outline. `presentation` is an ID or URL.
        `account` is a label or email from list_accounts.
        """
        size = size.upper()
        if size not in THUMBNAIL_SIZES:
            raise ValueError(f"size must be one of {', '.join(THUMBNAIL_SIZES)}, not {size!r}")
        thumb = presentations(account).pages().getThumbnail(
            presentationId=resolve_file_id(presentation), pageObjectId=page_id,
            thumbnailProperties_thumbnailSize=size, thumbnailProperties_mimeType="PNG",
        ).execute()
        data = _download(thumb["contentUrl"])
        if save_to:
            _save_path(save_to, page_id).write_bytes(data)
        return Image(data=data, format="png")

    @ctx.tool(mcp, writes=True)
    def update_presentation(presentation: str, requests: list[dict], required_revision_id: str | None = None,
                            account: str | None = None) -> dict:
        """Apply Slides API batchUpdate requests to a presentation, all or nothing.

        Each item of `requests` is one Request object, for example
        {"insertText": {"objectId": "...", "text": "Hi", "insertionIndex": 0}}.
        Common requests: createSlide (with slideLayoutReference {layoutId} or
        {predefinedLayout} and placeholderIdMappings to name the new placeholders),
        insertText, deleteText, replaceAllText, createShape, createImage,
        createTable, insertTableRows, updateTextStyle, updateParagraphStyle,
        updateShapeProperties, updatePageElementTransform, duplicateObject,
        deleteObject, updateSlidesPosition, replaceAllShapesWithImage,
        createSheetsChart, refreshSheetsChart.

        Rules:
        - Sizes and positions are in EMU: 12700 EMU per point, 914400 per inch.
        - objectIds you choose must be 5 to 50 characters from [a-zA-Z0-9_-:]
          and unique in the presentation.
        - Pass `required_revision_id` (the revisionId from a fresh
          get_presentation_outline or read_presentation) unless every request is
          replaceAllText. The update then fails if someone else edited the deck since.
        - To edit speaker notes, insertText into the slide's notesObjectId from
          get_presentation_outline.

        Returns the replies (one per request) and the new requiredRevisionId.
        `presentation` is an ID or URL. `account` is a label or email from
        list_accounts and must not be read-only.
        """
        body = {"requests": requests}
        if required_revision_id:
            body["writeControl"] = {"requiredRevisionId": required_revision_id}
        res = presentations(account).batchUpdate(
            presentationId=resolve_file_id(presentation), body=body).execute()
        return {"replies": res.get("replies", []),
                "requiredRevisionId": (res.get("writeControl") or {}).get("requiredRevisionId")}

    @ctx.tool(mcp, writes=True)
    def replace_text_in_presentation(presentation: str, find: str, replace: str, match_case: bool = True,
                                     page_ids: list[str] | None = None, account: str | None = None) -> dict:
        """Replace every occurrence of `find` with `replace` across a presentation.

        `page_ids` limits the change to those slide objectIds. Returns
        occurrencesChanged. `presentation` is an ID or URL. `account` is a label
        or email from list_accounts and must not be read-only.
        """
        req = {"containsText": {"text": find, "matchCase": match_case}, "replaceText": replace}
        if page_ids:
            req["pageObjectIds"] = page_ids
        res = presentations(account).batchUpdate(
            presentationId=resolve_file_id(presentation), body={"requests": [{"replaceAllText": req}]},
        ).execute()
        reply = (res.get("replies") or [{}])[0].get("replaceAllText") or {}
        return {"occurrencesChanged": reply.get("occurrencesChanged", 0)}

    @ctx.tool(mcp, writes=True)
    def create_presentation(title: str, parent_id: str | None = None, account: str | None = None) -> dict:
        """Create a new Google Slides presentation with one title slide.

        `parent_id` is an optional Drive folder ID or URL to move it into. Returns
        presentationId, url, and the first slide's objectId and placeholder objectIds
        (fill them with update_presentation insertText). `account` is a label or
        email from list_accounts and must not be read-only.
        """
        pres = presentations(account).create(body={"title": title}).execute()
        pres_id = pres["presentationId"]
        if parent_id:
            files = ctx.service(account, "drive").files()
            current = files.get(fileId=pres_id, fields="parents", supportsAllDrives=True).execute()
            files.update(fileId=pres_id, addParents=resolve_file_id(parent_id),
                         removeParents=",".join(current.get("parents", [])),
                         fields="id,parents", supportsAllDrives=True).execute()
        slides = pres.get("slides") or []
        first = slides[0] if slides else {}
        placeholders = [
            {"objectId": el.get("objectId"), "type": el["shape"]["placeholder"].get("type")}
            for el in first.get("pageElements", [])
            if (el.get("shape") or {}).get("placeholder")
        ]
        return {"presentationId": pres_id, "title": pres.get("title", title), "url": _edit_url(pres_id),
                "revisionId": pres.get("revisionId"),
                "firstSlide": {"objectId": first.get("objectId"), "placeholders": placeholders}}
