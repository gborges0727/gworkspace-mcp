"""Google Drive tools: search, read, download, create, copy, update, trash and share files."""

import base64
import os
import re

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload
from mcp.server.mcpserver import Image

from ..config import ConfigError
from ..context import http_error_message, resolve_file_id
from . import drive_content as dc
from .comments import fetch_comments, render_comments

DOC_MIME = dc.DOC_MIME

FILE_FIELDS = "id,name,mimeType,modifiedTime,webViewLink,parents"
RICH_FIELDS = ("owners(displayName,emailAddress),lastModifyingUser(displayName,emailAddress),"
               "shared,sharingUser(displayName,emailAddress),permissionIds,writersCanShare")
META_FIELDS = (FILE_FIELDS + ",createdTime,size,description,starred,trashed,driveId,"
               "shortcutDetails(targetId,targetMimeType),contentRestrictions(readOnly,reason),"
               "folderColorRgb,capabilities(canEdit,canComment,canShare,canTrash,canDownload,"
               "canMoveItemWithinDrive)")
PERMISSION_FIELDS = "id,type,role,emailAddress,domain,displayName,expirationTime"
DRIVE_FIELDS = "id,name,createdTime,hidden,colorRgb"

RECENT_ORDER = {"recency": "recency desc", "lastModified": "modifiedTime desc",
                "lastModifiedByMe": "modifiedByMeTime desc"}
GOOGLE_TYPES = {"document": dc.DOC_MIME, "spreadsheet": dc.SHEET_MIME,
                "presentation": dc.SLIDES_MIME, "folder": dc.FOLDER_MIME}
CONVERSIONS = {"text/markdown": dc.DOC_MIME, "text/plain": dc.DOC_MIME, "text/html": dc.DOC_MIME,
               dc.DOCX_MIME: dc.DOC_MIME, "text/csv": dc.SHEET_MIME, dc.XLSX_MIME: dc.SHEET_MIME,
               dc.PPTX_MIME: dc.SLIDES_MIME}
DEFAULT_EXPORTS = {dc.DOC_MIME: "text/plain", dc.SHEET_MIME: "text/csv",
                   dc.SLIDES_MIME: "text/plain", dc.DRAWING_MIME: "image/png"}
EXPORT_EXTENSIONS = {"text/plain": ".txt", "text/csv": ".csv", "text/markdown": ".md",
                     "text/html": ".html", "image/png": ".png", "image/jpeg": ".jpg",
                     "image/svg+xml": ".svg", dc.PDF_MIME: ".pdf", dc.DOCX_MIME: ".docx",
                     dc.XLSX_MIME: ".xlsx", dc.PPTX_MIME: ".pptx", "application/zip": ".zip",
                     "application/rtf": ".rtf", "application/epub+zip": ".epub",
                     "text/tab-separated-values": ".tsv",
                     "application/vnd.oasis.opendocument.text": ".odt",
                     "application/vnd.oasis.opendocument.spreadsheet": ".ods",
                     "application/vnd.oasis.opendocument.presentation": ".odp"}
# Export types Drive supports for each Google file type, keyed by save_to extension.
EXPORT_BY_EXTENSION = {
    dc.DOC_MIME: {".docx": dc.DOCX_MIME, ".pdf": dc.PDF_MIME,
                  ".odt": "application/vnd.oasis.opendocument.text", ".rtf": "application/rtf",
                  ".txt": "text/plain", ".html": "text/html", ".md": "text/markdown",
                  ".epub": "application/epub+zip"},
    dc.SHEET_MIME: {".xlsx": dc.XLSX_MIME, ".ods": "application/vnd.oasis.opendocument.spreadsheet",
                    ".csv": "text/csv", ".tsv": "text/tab-separated-values", ".pdf": dc.PDF_MIME},
    dc.SLIDES_MIME: {".pptx": dc.PPTX_MIME, ".odp": "application/vnd.oasis.opendocument.presentation",
                     ".pdf": dc.PDF_MIME, ".txt": "text/plain"},
    dc.DRAWING_MIME: {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                      ".svg": "image/svg+xml", ".pdf": dc.PDF_MIME},
}
SHARE_ROLES = ("reader", "commenter", "writer")
SHARE_TYPES = ("user", "group", "domain", "anyone")

INLINE_DOWNLOAD_LIMIT = 1024 * 1024
READ_DOWNLOAD_LIMIT = 50 * 1024 * 1024
IMAGE_LIMIT = 5 * 1024 * 1024


def escape_query(text: str) -> str:
    """Escape a string for use inside single quotes in a Drive query."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


# Drive query syntax: quotes, comparison operators, and the keywords contains, in, has,
# and, or, not as whole words. A query with none of these is plain search text.
_QUERY_SYNTAX = re.compile(r"['\"=<>]|\b(?:contains|in|has|and|or|not)\b")
# Boolean fields that are a valid Drive query on their own.
_BARE_FIELDS = {"starred", "sharedWithMe", "trashed", "hidden"}


def is_query_syntax(query: str) -> bool:
    """Whether a search string uses Drive query syntax rather than being plain search text."""
    q = query.strip()
    return q in _BARE_FIELDS or bool(_QUERY_SYNTAX.search(q))


def build_files_query(query: str) -> str:
    """Return a Drive query with `trashed = false` added unless it already mentions trashed.

    Plain text (no Drive query syntax) becomes a search of file names and contents.
    """
    q = query.strip()
    if not q:
        return "trashed = false"
    if not is_query_syntax(q):
        text = escape_query(q)
        return f"(name contains '{text}' or fullText contains '{text}') and trashed = false"
    if re.search(r"\btrashed\b", q):
        return q
    return f"({q}) and trashed = false"


def recent_order(order_by: str) -> str:
    if order_by not in RECENT_ORDER:
        raise ValueError(f"order_by must be one of {', '.join(RECENT_ORDER)}, not {order_by!r}.")
    return RECENT_ORDER[order_by]


def file_fields(rich: bool) -> str:
    return f"{FILE_FIELDS},{RICH_FIELDS}" if rich else FILE_FIELDS


def google_type(value: str | None) -> str | None:
    """Map 'document', 'spreadsheet', 'presentation' or 'folder' to the full Google mime type."""
    if value is None:
        return None
    return GOOGLE_TYPES.get(value.strip().lower(), value.strip())


def plan_create(title: str, mime_type: str | None, text_content: str | None,
                local_path: str | None, content_mime_type: str | None,
                convert: bool) -> tuple[str | None, str | None]:
    """Decide (Drive mimeType for the new file, mime type of the uploaded bytes).

    The first value is None when Drive should keep the upload's own type. The
    second is None when nothing is uploaded. Raises ValueError on a bad combination.
    """
    if text_content is not None and local_path:
        raise ValueError("Pass text_content or local_path, not both.")
    target = google_type(mime_type)
    if text_content is None and not local_path:
        if target not in GOOGLE_TYPES.values():
            raise ValueError("To create an empty file, set mime_type to document, spreadsheet, "
                             "presentation or folder. To upload content, pass text_content or local_path.")
        return target, None
    if target == dc.FOLDER_MIME:
        raise ValueError("A folder cannot have content. Drop text_content and local_path.")
    if content_mime_type:
        content = content_mime_type
    elif target and not target.startswith(dc.GOOGLE):
        content = target
    elif local_path:
        content = dc.guess_mime(local_path) or "application/octet-stream"
    else:
        content = dc.guess_mime(title) or ("text/markdown" if convert or target else "text/plain")
    if target is None and convert:
        target = CONVERSIONS.get(content)
    return target, content


def update_request(title, description, starred, folder_color_rgb, locked, lock_reason,
                   writers_can_share) -> dict:
    """Build the files.update body from the drive_update arguments."""
    body: dict = {}
    if title is not None:
        body["name"] = title
    if description is not None:
        body["description"] = description
    if starred is not None:
        body["starred"] = starred
    if folder_color_rgb is not None:
        body["folderColorRgb"] = folder_color_rgb
    if writers_can_share is not None:
        body["writersCanShare"] = writers_can_share
    if lock_reason is not None and locked is not True:
        raise ValueError("lock_reason only applies with locked=True.")
    if locked is True:
        restriction = {"readOnly": True}
        if lock_reason:
            restriction["reason"] = lock_reason
        body["contentRestrictions"] = [restriction]
    elif locked is False:
        body["contentRestrictions"] = [{"readOnly": False}]
    return body


def share_request(role: str, email_address: str | None, share_type: str, domain: str | None,
                  send_notification: bool, email_message: str | None,
                  expiration_time: str | None) -> tuple[dict, dict]:
    """Validate drive_share arguments and return (permission body, extra create params)."""
    if role == "owner":
        raise ValueError("drive_share cannot transfer ownership. Use reader, commenter or writer.")
    if role not in SHARE_ROLES:
        raise ValueError(f"role must be one of {', '.join(SHARE_ROLES)}, not {role!r}.")
    if share_type not in SHARE_TYPES:
        raise ValueError(f"share_type must be one of {', '.join(SHARE_TYPES)}, not {share_type!r}.")
    body = {"type": share_type, "role": role}
    params: dict = {}
    if share_type in ("user", "group"):
        if not email_address:
            raise ValueError(f"share_type '{share_type}' needs email_address.")
        if domain:
            raise ValueError(f"share_type '{share_type}' takes email_address, not domain.")
        body["emailAddress"] = email_address
        params["sendNotificationEmail"] = send_notification
        if email_message:
            if not send_notification:
                raise ValueError("email_message needs send_notification=True.")
            params["emailMessage"] = email_message
    else:
        if email_address:
            raise ValueError(f"share_type '{share_type}' does not take email_address.")
        if email_message:
            raise ValueError("email_message only applies to user and group shares.")
        if share_type == "domain":
            if not domain:
                raise ValueError("share_type 'domain' needs domain, for example 'example.com'.")
            body["domain"] = domain
        elif domain:
            raise ValueError("share_type 'anyone' does not take domain.")
    if expiration_time:
        body["expirationTime"] = expiration_time
    return body, params


PUBLIC_SHARE_ENV = "GWORKSPACE_MCP_ALLOW_PUBLIC_SHARE"


def check_public_share(share_type: str, env=None) -> None:
    """Refuse 'anyone' and 'domain' shares unless the user turned them on in the environment."""
    env = os.environ if env is None else env
    if share_type in ("anyone", "domain") and env.get(PUBLIC_SHARE_ENV) != "1":
        what = "anyone with the link" if share_type == "anyone" else "everyone in a domain"
        raise ValueError(
            f"Refusing to share with {what} (share_type '{share_type}'): this server blocks link "
            f"and domain sharing by default. Share with specific people (share_type 'user' or "
            f"'group') instead, or ask the user. To allow it, the user sets {PUBLIC_SHARE_ENV}=1 "
            "in the environment of this MCP server (for example in the client's MCP config) and "
            "restarts the server."
        )


def truncate(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    note = (f"\n\n[Truncated: showed {max_chars} of {len(text)} characters. "
            "Call again with a larger max_chars to read more.]")
    return text[:max_chars] + note, True


def quote_tab(title: str) -> str:
    return "'" + title.replace("'", "''") + "'"


def sheet_text(sheets, spreadsheet_id: str) -> str:
    """Render every grid tab of a spreadsheet as `## tab` plus CSV of formatted values."""
    info = sheets.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets(properties(title,sheetType))").execute()
    titles = [s["properties"]["title"] for s in info.get("sheets", [])
              if s.get("properties", {}).get("sheetType", "GRID") == "GRID"]
    if not titles:
        return "(this spreadsheet has no grid tabs)"
    result = sheets.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id, ranges=[quote_tab(t) for t in titles],
        valueRenderOption="FORMATTED_VALUE", majorDimension="ROWS").execute()
    ranges = result.get("valueRanges", [])
    return dc.render_tabs([(t, ranges[i].get("values", []) if i < len(ranges) else [])
                           for i, t in enumerate(titles)])


def get_file(drive, file_id: str, fields: str) -> dict:
    """Fetch file metadata, following a shortcut to its target once."""
    f = drive.files().get(fileId=file_id, fields=f"{fields},shortcutDetails(targetId)",
                          supportsAllDrives=True).execute()
    if f.get("mimeType") == dc.SHORTCUT_MIME and f.get("shortcutDetails", {}).get("targetId"):
        f = drive.files().get(fileId=f["shortcutDetails"]["targetId"], fields=fields,
                              supportsAllDrives=True).execute()
    f.pop("shortcutDetails", None)
    return f


def export_text(drive, file_id: str, mime: str) -> str:
    return dc.download(drive.files().export_media(fileId=file_id, mimeType=mime)).decode(
        "utf-8", errors="replace")


def export_type(mime: str, export_mime_type: str | None, save_to: str | None) -> str | None:
    """The export mime type for a Google file, from export_mime_type or the save_to extension.

    A save_to file name whose extension Drive can export this file type to picks that
    type. An extension Drive cannot export to, or one that disagrees with
    export_mime_type, raises ValueError. With no usable extension, the result is
    export_mime_type or the default export for the file type.
    """
    ext = ""
    if save_to and not os.path.isdir(os.path.expanduser(save_to)):
        ext = os.path.splitext(save_to.rstrip("/" + os.sep))[1].lower()
    by_ext = EXPORT_BY_EXTENSION.get(mime)
    if ext and by_ext is not None:
        kind = mime.removeprefix(dc.GOOGLE)
        supported = ", ".join(by_ext)
        if ext not in by_ext:
            raise ValueError(f"Drive cannot export a Google {kind} file as {ext}. "
                             f"Give save_to one of these extensions: {supported}.")
        if export_mime_type and export_mime_type != by_ext[ext]:
            raise ValueError(f"export_mime_type {export_mime_type} does not match the save_to "
                             f"extension {ext}, which means {by_ext[ext]}. Drop export_mime_type "
                             "or change the extension to match it.")
        return by_ext[ext]
    return export_mime_type or DEFAULT_EXPORTS.get(mime)


def safe_name(name: str, fallback: str) -> str:
    cleaned = re.sub(r"[/\\\x00]", "_", name).strip().lstrip(".")
    return cleaned or fallback


def register(mcp, ctx):
    @ctx.tool(mcp)
    def drive_search(query: str = "", page_size: int = 20, page_token: str | None = None,
                     order_by: str | None = None, rich_metadata: bool = False,
                     account: str | None = None) -> dict:
        """Search Google Drive (My Drive, shared with me, and shared drives) by text or Drive query.

        `query` is either plain search text or raw Drive v3 query syntax. Plain text
        with no quotes, operators (=, !=, <, >) or keywords (contains, in, has, and, or,
        not), such as `meeting notes`, finds files whose name or content contains it.
        Raw syntax is passed to Drive as it is. Combine terms with `and`, `or`, `not` and
        parentheses, and put strings in single quotes (escape a quote as \\'). Examples:
          name contains 'budget'
          fullText contains 'quarterly review' and modifiedTime > '2026-01-01T00:00:00'
          mimeType = 'application/vnd.google-apps.document' and 'me' in owners
          '<folderId>' in parents
          sharedWithMe and starred
        Filter by type with mimeType: Docs 'application/vnd.google-apps.document', Sheets
        'application/vnd.google-apps.spreadsheet', Slides
        'application/vnd.google-apps.presentation', folders
        'application/vnd.google-apps.folder', PDFs 'application/pdf'.
        Trashed files are left out unless the query itself mentions `trashed`. An empty
        query lists every file that is not trashed.

        `order_by` is a Drive sort such as 'modifiedTime desc', 'name' or 'recency desc'.
        Drive rejects order_by on fullText queries. Pass the returned nextPageToken as
        `page_token` to get the next page. `rich_metadata` adds owners, lastModifyingUser,
        shared, sharingUser, permissionIds and writersCanShare. `account` is a label or
        email from accounts_list.
        """
        params = dict(q=build_files_query(query), pageSize=max(1, min(page_size, 100)),
                      fields=f"nextPageToken,files({file_fields(rich_metadata)})",
                      supportsAllDrives=True, includeItemsFromAllDrives=True)
        if page_token:
            params["pageToken"] = page_token
        if order_by:
            params["orderBy"] = order_by
        try:
            result = ctx.service(account, "drive").files().list(**params).execute()
        except HttpError as e:
            message = http_error_message(e)
            if is_query_syntax(query) and str(getattr(e.resp, "status", "")) == "400" \
                    and "Invalid Value" in message:
                raise ValueError(f"{message} Drive could not parse the query. Check the syntax, "
                                 "for example: name contains 'budget', or "
                                 "fullText contains 'quarterly review' and modifiedTime > "
                                 "'2026-01-01T00:00:00'. Plain text with no quotes or operators "
                                 "also works.") from None
            raise
        out = {"files": result.get("files", [])}
        if result.get("nextPageToken"):
            out["nextPageToken"] = result["nextPageToken"]
        return out

    @ctx.tool(mcp)
    def drive_list_recent(order_by: str = "recency", page_size: int = 10,
                          page_token: str | None = None, account: str | None = None) -> dict:
        """List the account's most recent Drive files, newest first. Trashed files are left out.

        `order_by` is 'recency' (latest of modified or viewed by the user), 'lastModified'
        (modified by anyone), or 'lastModifiedByMe'. Pass the returned nextPageToken as
        `page_token` for more. `account` is a label or email from accounts_list.
        """
        params = dict(q="trashed = false", orderBy=recent_order(order_by),
                      pageSize=max(1, min(page_size, 100)),
                      fields=f"nextPageToken,files({FILE_FIELDS})",
                      supportsAllDrives=True, includeItemsFromAllDrives=True)
        if page_token:
            params["pageToken"] = page_token
        try:
            result = ctx.service(account, "drive").files().list(**params).execute()
        except HttpError as e:
            message = http_error_message(e)
            if is_query_syntax(query) and str(getattr(e.resp, "status", "")) == "400" \
                    and "Invalid Value" in message:
                raise ValueError(f"{message} Drive could not parse the query. Check the syntax, "
                                 "for example: name contains 'budget', or "
                                 "fullText contains 'quarterly review' and modifiedTime > "
                                 "'2026-01-01T00:00:00'. Plain text with no quotes or operators "
                                 "also works.") from None
            raise
        out = {"files": result.get("files", [])}
        if result.get("nextPageToken"):
            out["nextPageToken"] = result["nextPageToken"]
        return out

    @ctx.tool(mcp)
    def drive_get_metadata(file: str, rich_metadata: bool = False, account: str | None = None) -> dict:
        """Get a Drive file's metadata: name, type, parents, size, dates, link and capabilities.

        `file` is a file ID or URL. The capabilities say whether this account can edit,
        comment, share, trash, download or move the file. `rich_metadata` adds owners,
        lastModifyingUser, shared, sharingUser, permissionIds and writersCanShare.
        `account` is a label or email from accounts_list.
        """
        fields = f"{META_FIELDS},{RICH_FIELDS}" if rich_metadata else META_FIELDS
        return ctx.service(account, "drive").files().get(
            fileId=resolve_file_id(file), fields=fields, supportsAllDrives=True).execute()

    @ctx.tool(mcp)
    def drive_read_content(file: str, include_comments: bool = False, max_chars: int = 200_000,
                          account: str | None = None):
        """Read a Drive file as text, or see it when it is an image.

        Google Docs come back as Markdown, Google Sheets as one `## <tab>` heading plus
        CSV per tab, and Google Slides as plain text. PDF, Word (.docx), Excel (.xlsx),
        PowerPoint (.pptx), plain text, CSV and JSON files are converted to text too.
        PNG, JPEG, GIF and WebP images (and Google Drawings) come back as an image.
        Other types are refused, so use drive_download for them.
        Text longer than `max_chars` is cut and `truncated` is true.
        `include_comments` appends a `## Comments` section with open comments and replies.
        Returns name, mimeType, webViewLink, text and truncated. `file` is a file ID or URL.
        `account` is a label or email from accounts_list.
        """
        drive = ctx.service(account, "drive")
        meta = get_file(drive, resolve_file_id(file), "id,name,mimeType,webViewLink,size")
        fid, mime, name = meta["id"], meta.get("mimeType", ""), meta.get("name", "")
        if mime == dc.DOC_MIME:
            try:
                text = export_text(drive, fid, "text/markdown")
            except HttpError:
                text = export_text(drive, fid, "text/plain")
        elif mime == dc.SHEET_MIME:
            text = sheet_text(ctx.service(account, "sheets"), fid)
        elif mime == dc.SLIDES_MIME:
            text = export_text(drive, fid, "text/plain")
        elif mime == dc.FOLDER_MIME:
            raise ValueError(f"'{name}' is a folder. List its contents with drive_search "
                             f"and the query \"'{fid}' in parents\".")
        elif mime == dc.DRAWING_MIME:
            return Image(data=dc.download(drive.files().export_media(fileId=fid, mimeType="image/png")),
                         format="png")
        elif mime.startswith(dc.GOOGLE):
            try:
                text = export_text(drive, fid, "text/plain")
            except HttpError:
                raise dc.unsupported(mime) from None
        else:
            kind = dc.effective_mime(mime, name)
            size = int(meta.get("size") or 0)
            if kind in dc.IMAGE_FORMATS:
                if size > IMAGE_LIMIT:
                    raise ValueError(f"The image is {size} bytes, over the {IMAGE_LIMIT} byte limit for "
                                     "viewing. Use drive_download with save_to instead.")
                data = dc.download(drive.files().get_media(fileId=fid, supportsAllDrives=True))
                return Image(data=data, format=dc.IMAGE_FORMATS[kind])
            if kind not in (dc.PDF_MIME, dc.DOCX_MIME, dc.XLSX_MIME, dc.PPTX_MIME) and not dc.is_text_mime(kind):
                raise dc.unsupported(mime)
            if size > READ_DOWNLOAD_LIMIT:
                raise ValueError(f"The file is {size} bytes, too large to read here. "
                                 "Use drive_download with save_to instead.")
            text = dc.extract_text(kind, dc.download(drive.files().get_media(fileId=fid, supportsAllDrives=True)))
        if include_comments:
            text = text.rstrip() + "\n\n" + render_comments(fetch_comments(drive, fid, limit=500))
        text, truncated = truncate(text, max(1, max_chars))
        return {"name": name, "mimeType": mime, "webViewLink": meta.get("webViewLink"),
                "text": text, "truncated": truncated}

    @ctx.tool(mcp)
    def drive_download(file: str, export_mime_type: str | None = None,
                              revision_id: str | None = None, save_to: str | None = None,
                              overwrite: bool = False, account: str | None = None) -> dict:
        """Download a Drive file's bytes, either to a local path or inline as base64.

        Google Docs, Sheets, Slides and Drawings have no bytes of their own, so they are
        exported: Docs as text/plain, Sheets as text/csv (first tab only), Slides as
        text/plain and Drawings as image/png, unless `export_mime_type` names another
        format (for example application/pdf, text/markdown, or the .docx, .xlsx or .pptx
        mime type). When `save_to` is a file name, its extension picks the export
        format: Docs .docx .pdf .odt .rtf .txt .html .md .epub, Sheets .xlsx .ods .csv
        .tsv .pdf, Slides .pptx .odp .pdf .txt, Drawings .png .jpg .svg .pdf. Another
        extension, or an `export_mime_type` that disagrees with it, is refused. `revision_id` (from drive_list_revisions) downloads an older version,
        which works only for files that are not Google Docs, Sheets or Slides.

        `save_to` is a path on this machine (~ is expanded). When it is an existing
        folder, the file is written inside it under its Drive name. The folder must
        exist. An existing file is kept and the call fails unless `overwrite` is true.
        Hidden files and folders in the home folder (~/.ssh, ~/.config and the like)
        and this server's config folder are refused, and when the user set
        GWORKSPACE_MCP_FILE_ROOTS only those folders are allowed. Returns path and bytes.
        Without `save_to`, returns base64 content for files up to 1 MB and refuses larger
        ones. Use drive_read_content instead to read a file as text. `file` is a file ID
        or URL. `account` is a label or email from accounts_list.
        """
        if save_to:
            ctx.local_write_path(save_to, "download")  # refuse a bad path before any Google call
        drive = ctx.service(account, "drive")
        meta = get_file(drive, resolve_file_id(file), "id,name,mimeType,size")
        fid, mime, name = meta["id"], meta.get("mimeType", ""), meta.get("name", "")
        size = 0
        if mime.startswith(dc.GOOGLE):
            if mime == dc.FOLDER_MIME:
                raise ValueError(f"'{name}' is a folder, which has no content to download.")
            if revision_id:
                raise ValueError("Drive cannot download an older revision of a Google Docs, Sheets, "
                                 "Slides or Drawings file. Drop revision_id to export the current version.")
            out_mime = export_type(mime, export_mime_type, save_to)
            if not out_mime:
                raise ValueError(f"Files of type {mime} need an export_mime_type, such as application/pdf.")
            request = drive.files().export_media(fileId=fid, mimeType=out_mime)
        else:
            if export_mime_type:
                raise ValueError(f"export_mime_type only applies to Google Docs, Sheets, Slides and "
                                 f"Drawings. This file is {mime} and downloads as it is stored.")
            out_mime = mime
            size = int(meta.get("size") or 0)
            if revision_id:
                request = drive.revisions().get_media(fileId=fid, revisionId=revision_id)
            else:
                request = drive.files().get_media(fileId=fid, supportsAllDrives=True)
        if save_to:
            filename = safe_name(name, fid)
            ext = EXPORT_EXTENSIONS.get(out_mime, "") if mime.startswith(dc.GOOGLE) else ""
            if ext and not filename.lower().endswith(ext):
                filename += ext
            path = ctx.local_write_path(save_to, filename)
            size = ctx.write_local_file(path, lambda fh: dc.download(request, fh), overwrite)
            return {"path": str(path), "bytes": size, "mimeType": out_mime}
        too_big = (f"'{name}' is over {INLINE_DOWNLOAD_LIMIT} bytes (1 MB), too large to return inline. "
                   "Pass save_to with a local path or folder to write it to disk.")
        if size > INLINE_DOWNLOAD_LIMIT:
            raise ValueError(too_big)
        data = dc.download(request)
        if len(data) > INLINE_DOWNLOAD_LIMIT:
            raise ValueError(too_big)
        return {"name": name, "mimeType": out_mime, "bytes": len(data),
                "base64": base64.b64encode(data).decode("ascii")}

    @ctx.tool(mcp)
    def drive_get_permissions(file: str, account: str | None = None) -> dict:
        """List who can access a Drive file: each permission's id, type, role, email, domain,
        displayName and expirationTime. `file` is a file ID or URL. `account` is a label or
        email from accounts_list.
        """
        drive, fid = ctx.service(account, "drive"), resolve_file_id(file)
        perms, token = [], None
        while True:
            params = dict(fileId=fid, pageSize=100, supportsAllDrives=True,
                          fields=f"nextPageToken,permissions({PERMISSION_FIELDS})")
            if token:
                params["pageToken"] = token
            page = drive.permissions().list(**params).execute()
            perms += page.get("permissions", [])
            token = page.get("nextPageToken")
            if not token:
                return {"permissions": perms}

    @ctx.tool(mcp)
    def drive_list_revisions(file: str, account: str | None = None) -> dict:
        """List a Drive file's revisions, oldest first: id, modifiedTime, lastModifyingUser,
        size and keepForever. Pass a revision id to drive_download to fetch an older
        version of a non-Google file. `file` is a file ID or URL. `account` is a label or
        email from accounts_list.
        """
        drive, fid = ctx.service(account, "drive"), resolve_file_id(file)
        revisions, token = [], None
        while True:
            params = dict(fileId=fid, pageSize=200,
                          fields="nextPageToken,revisions(id,modifiedTime,"
                                 "lastModifyingUser(displayName,emailAddress),size,keepForever)")
            if token:
                params["pageToken"] = token
            page = drive.revisions().list(**params).execute()
            revisions += page.get("revisions", [])
            token = page.get("nextPageToken")
            if not token:
                return {"revisions": revisions}

    @ctx.tool(mcp)
    def drive_list_shared_drives(query: str = "", page_size: int = 20, page_token: str | None = None,
                           account: str | None = None) -> dict:
        """List the Google Drive shared drives this account belongs to.

        `query` is optional Drive shared-drive query syntax, for example
        "name contains 'Finance'" or "createdTime > '2026-01-01T00:00:00'". Search inside a
        shared drive with drive_search and "'<driveId>' in parents". Pass the returned
        nextPageToken as `page_token` for more. `account` is a label or email from accounts_list.
        """
        params = dict(pageSize=max(1, min(page_size, 100)),
                      fields=f"nextPageToken,drives({DRIVE_FIELDS})")
        if query.strip():
            params["q"] = query.strip()
        if page_token:
            params["pageToken"] = page_token
        result = ctx.service(account, "drive").drives().list(**params).execute()
        out = {"drives": result.get("drives", [])}
        if result.get("nextPageToken"):
            out["nextPageToken"] = result["nextPageToken"]
        return out

    @ctx.tool(mcp)
    def drive_get_shared_drive(shared_drive_id: str, account: str | None = None) -> dict:
        """Get a Google Drive shared drive's name, creation time, restrictions and this account's capabilities.
        `account` is a label or email from accounts_list.
        """
        return ctx.service(account, "drive").drives().get(
            driveId=shared_drive_id,
            fields=f"{DRIVE_FIELDS},restrictions,capabilities(canAddChildren,canEdit,canComment,"
                   "canManageMembers,canShare,canRenameDrive,canTrashChildren)",
        ).execute()

    @ctx.tool(mcp, writes=True)
    def drive_create(title: str, parent_id: str | None = None, mime_type: str | None = None,
                    text_content: str | None = None, local_path: str | None = None,
                    content_mime_type: str | None = None, convert: bool = True,
                    account: str | None = None) -> dict:
        """Create a Drive file: an empty Google file or folder, or an upload of text or a local file.

        With no content, set `mime_type` to 'document', 'spreadsheet', 'presentation' or
        'folder' to create an empty Google Doc, Sheet, Slides deck or folder.
        `text_content` uploads text. `local_path` uploads a file from this machine. Pass
        one of them, not both. `local_path` may not be a hidden file or inside a hidden
        folder in the home folder (~/.ssh, ~/.config and the like) or this server's
        config folder, and when the user set GWORKSPACE_MCP_FILE_ROOTS it must be
        inside one of those folders. `content_mime_type` is the type of the uploaded bytes. It
        is guessed from local_path or the title's extension, and text_content with no hint
        is treated as Markdown.

        With `convert` true (the default), uploads become Google files: Markdown, plain
        text, HTML and .docx become a Google Doc, CSV and .xlsx a Google Sheet, and .pptx
        a Google Slides deck. A Markdown upload becomes a formatted Google Doc, with
        headings, lists, links, bold and tables. Set `convert` false to keep the file as
        it is. A `mime_type` of document, spreadsheet or presentation forces that
        conversion, and any other mime_type stores the upload under that type.
        `parent_id` is the folder to create it in (default My Drive). Returns id, name,
        mimeType and webViewLink. `account` is a label or email from accounts_list and
        must not be read-only.
        """
        target, content = plan_create(title, mime_type, text_content, local_path,
                                      content_mime_type, convert)
        body: dict = {"name": title}
        if target:
            body["mimeType"] = target
        if parent_id:
            body["parents"] = [resolve_file_id(parent_id)]
        params = dict(body=body, fields=FILE_FIELDS, supportsAllDrives=True)
        if text_content is not None:
            params["media_body"] = MediaInMemoryUpload(text_content.encode("utf-8"),
                                                       mimetype=content, resumable=False)
        elif local_path:
            path = ctx.local_read_path(local_path)
            params["media_body"] = MediaFileUpload(str(path), mimetype=content, resumable=True)
        return ctx.service(account, "drive").files().create(**params).execute()

    @ctx.tool(mcp, writes=True)
    def drive_copy(file: str, title: str | None = None, parent_id: str | None = None,
                  account: str | None = None) -> dict:
        """Copy a Drive file. `title` names the copy (Drive's default is 'Copy of ...').
        `parent_id` is the destination folder (default: the original's folder). `file` is a
        file ID or URL. `account` is a label or email from accounts_list and must not be
        read-only.
        """
        body: dict = {}
        if title:
            body["name"] = title
        if parent_id:
            body["parents"] = [resolve_file_id(parent_id)]
        return ctx.service(account, "drive").files().copy(
            fileId=resolve_file_id(file), body=body, fields=FILE_FIELDS, supportsAllDrives=True,
        ).execute()

    @ctx.tool(mcp, writes=True)
    def drive_update(file: str, title: str | None = None, description: str | None = None,
                    parent_id: str | None = None, starred: bool | None = None,
                    folder_color_rgb: str | None = None, locked: bool | None = None,
                    lock_reason: str | None = None, writers_can_share: bool | None = None,
                    account: str | None = None) -> dict:
        """Change a Drive file's metadata: rename, describe, move, star, color, lock or limit sharing.

        `title` renames it. `parent_id` moves it into that folder and out of its current
        ones. `folder_color_rgb` (folders only) is a hex color such as '#4986e7'.
        `locked=True` makes the file read-only for everyone, with an optional
        `lock_reason`, and `locked=False` unlocks it. `writers_can_share=False` stops
        editors from sharing. Pass at least one change. `file` is a file ID or URL.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        body = update_request(title, description, starred, folder_color_rgb, locked,
                              lock_reason, writers_can_share)
        if not body and not parent_id:
            raise ValueError("Nothing to change. Pass at least one field to update.")
        drive, fid = ctx.service(account, "drive"), resolve_file_id(file)
        params = dict(fileId=fid, body=body, supportsAllDrives=True,
                      fields=FILE_FIELDS + ",description,starred,folderColorRgb,writersCanShare,"
                                           "contentRestrictions(readOnly,reason)")
        if parent_id:
            new_parent = resolve_file_id(parent_id)
            current = drive.files().get(fileId=fid, fields="parents",
                                        supportsAllDrives=True).execute().get("parents", [])
            params["addParents"] = new_parent
            old = [p for p in current if p != new_parent]
            if old:
                params["removeParents"] = ",".join(old)
        return drive.files().update(**params).execute()

    @ctx.tool(mcp, writes=True)
    def drive_trash(file: str, account: str | None = None) -> dict:
        """Move a Drive file or folder to the trash, where it can be restored for 30 days.
        This never deletes permanently. `file` is a file ID or URL. `account` is a label or
        email from accounts_list and must not be read-only.
        """
        return ctx.service(account, "drive").files().update(
            fileId=resolve_file_id(file), body={"trashed": True},
            fields="id,name,trashed,webViewLink", supportsAllDrives=True,
        ).execute()

    @ctx.tool(mcp, writes=True)
    def drive_share(file: str, role: str, email_address: str | None = None, share_type: str = "user",
                   domain: str | None = None, send_notification: bool = True,
                   email_message: str | None = None, expiration_time: str | None = None,
                   account: str | None = None) -> dict:
        """Share a Drive file with a person, a group, a whole domain, or anyone with the link.

        `role` is 'reader', 'commenter' or 'writer' (ownership cannot be transferred).
        `share_type` is 'user' or 'group' (needs `email_address`), 'domain' (needs
        `domain`, such as 'example.com'), or 'anyone' (link sharing, no address).
        'domain' and 'anyone' shares are refused unless the user set
        GWORKSPACE_MCP_ALLOW_PUBLIC_SHARE=1 for this server.
        `send_notification` and `email_message` apply to user and group shares. With
        `send_notification` true (the default) Google emails the recipient from this
        account, so a no-send account refuses it; pass send_notification=false there.
        `expiration_time` is an RFC 3339 time such as '2026-12-31T23:59:59Z'.
        Returns the new permission and the file's webViewLink. `file` is a file ID or URL.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        body, extra = share_request(role, email_address, share_type, domain, send_notification,
                                    email_message, expiration_time)
        check_public_share(share_type)
        if extra.get("sendNotificationEmail"):
            try:
                ctx.require_send(account)
            except ConfigError:
                label = ctx.account(account).label
                raise ConfigError(
                    f"Account '{label}' is set to no-send, and sharing with send_notification=true "
                    "makes Google email the recipient from this account. Retry with "
                    "send_notification=false to share without the email, or ask the user."
                ) from None
        drive, fid = ctx.service(account, "drive"), resolve_file_id(file)
        perm = drive.permissions().create(fileId=fid, body=body, fields=PERMISSION_FIELDS,
                                          supportsAllDrives=True, **extra).execute()
        link = drive.files().get(fileId=fid, fields="webViewLink",
                                 supportsAllDrives=True).execute().get("webViewLink")
        return {"permission": perm, "webViewLink": link}
