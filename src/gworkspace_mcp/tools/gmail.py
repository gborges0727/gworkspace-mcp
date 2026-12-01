"""Gmail tools. See gworkspace_mcp/context.py before adding one."""

import base64
from email.utils import formataddr

from googleapiclient.errors import HttpError
from mcp.server.mcpserver import Image

from . import drive_content as dc
from . import gmail_mime as gm
from .drive import IMAGE_LIMIT, safe_name
from .gmail_parse import (
    FORMATS,
    METADATA_HEADERS,
    b64url_decode,
    headers_of,
    public_attachments,
    render_message,
    summary_message,
    view_url,
    walk,
)

SEARCH_HEADERS = ["From", "To", "Cc", "Subject", "Date"]
VIEWS = ("ids", "minimal", "summary")
MAX_PAGE = 50
BATCH_SIZE = 50
THREAD_MESSAGES = 5
INLINE_LIMIT = 1024 * 1024
TEXT_LIMIT = 200_000
SYSTEM_LABELS = {"INBOX", "UNREAD", "STARRED", "IMPORTANT", "SPAM", "TRASH", "SENT", "DRAFT", "CHAT"}
EXTRACTABLE = (dc.PDF_MIME, dc.DOCX_MIME, dc.XLSX_MIME, dc.PPTX_MIME)


COMPOSE_DOC = """
        `to`, `cc` and `bcc` are lists of addresses (`a@b.com` or `Name <a@b.com>`).
        `body` is plain text and must not use Markdown, since it shows up literally. For
        formatting (bold, links, lists) pass `html_body`; `body` then becomes the plain-text
        alternative, or a text rendering of the HTML is used when `body` is omitted.
        `attachments` is a list of {"path": local file} (preferred) or
        {"content_base64": ..., "filename": ...}, each with optional "filename",
        "mime_type" and "inline": true. A "path" may not be a hidden file or inside a
        hidden folder in the home folder (~/.ssh, ~/.config and the like) or this
        server's config folder, and when the user set GWORKSPACE_MCP_FILE_ROOTS it must
        be inside one of those folders. An inline image shows in html_body as
        <img src="cid:att0">, where the number is its 0-based position in the list.
        Attachments may total 25 MB; for larger files share a Drive link instead.
        `reply_to_message_id` threads the message as a reply to that message.
        `from_address` is one of the account's send-as addresses (default: the account's
        default address). `include_signature` appends that address's Gmail signature.
        `account` is a label or email from accounts_list."""

COLOR_DOC = """
        Gmail accepts only colors from its label palette, given as lowercase hex such as
        #000000, #434343, #666666, #999999, #cccccc, #efefef, #f3f3f3, #ffffff, #fb4c2f,
        #ffad47, #fad165, #16a766, #43d692, #4a86e8, #a479e2, #f691b3, #f6c5be, #ffe6c7,
        #fef1d1, #b9e4d0, #c6f3de, #c9daf8, #e4d7f5, #fcdee8, #cc3a21, #eaa041, #f2c960,
        #149e60, #3dc789, #3c78d8, #8e63ce, #e07798, #ac2b16, #cf8933, #d5ae49, #0b804b,
        #2a9c68, #285bac, #653e9b, #b65775, #822111, #a46a21, #aa8831, #076239, #1a764d,
        #1c4587, #41236d, #83334c. A color needs both background_color and text_color.
        `account` is a label or email from accounts_list."""


def with_doc(extra: str):
    """Append shared argument docs to a tool's docstring before it is registered."""
    def deco(fn):
        fn.__doc__ = (fn.__doc__ or "").rstrip() + "\n" + extra
        return fn
    return deco


def page_size_of(n: int) -> int:
    return max(1, min(int(n or 20), MAX_PAGE))


def batch_execute(service, requests: list[tuple[str, object]]) -> dict:
    """Run requests in Gmail batch calls of up to 50 and return {key: response or HttpError}.

    A request that fails inside the batch (Gmail rate-limits concurrent batch members)
    is retried once on its own.
    """
    results: dict = {}
    for start in range(0, len(requests), BATCH_SIZE):
        chunk = requests[start:start + BATCH_SIZE]

        def callback(request_id, response, exception):
            results[request_id] = exception if exception is not None else response

        batch = service.new_batch_http_request(callback=callback)
        for key, request in chunk:
            batch.add(request, request_id=key)
        batch.execute()
        for key, request in chunk:
            if key not in results or isinstance(results[key], HttpError):
                try:
                    results[key] = request.execute()
                except HttpError as e:
                    results[key] = e
    return results


def is_system_label(label_id: str) -> bool:
    up = label_id.strip().upper()
    return up in SYSTEM_LABELS or up.startswith("CATEGORY_")


def one_target(message_id: str | None, thread_id: str | None) -> tuple[str, str]:
    if bool(message_id) == bool(thread_id):
        raise ValueError("Pass exactly one of message_id or thread_id.")
    return ("messages", message_id) if message_id else ("threads", thread_id)


def register(mcp, ctx):
    def gmail(account):
        return ctx.service(account, "gmail")

    def email_of(account) -> str | None:
        return ctx.account(account).email

    def users(svc):
        return svc.users()

    def fetcher(svc, message_id):
        def fetch(attachment_id: str) -> bytes:
            resp = users(svc).messages().attachments().get(
                userId="me", messageId=message_id, id=attachment_id).execute()
            return b64url_decode(resp.get("data", ""))
        return fetch

    def send_as(svc) -> list[dict]:
        return users(svc).settings().sendAs().list(userId="me").execute().get("sendAs", []) or []

    def pick_send_as(entries: list[dict], from_address: str | None,
                     prefer: list[str] = ()) -> tuple[dict | None, bool]:
        """Return (send-as entry, whether to write an explicit From header)."""
        if from_address:
            wanted = gm.address_email(from_address)
            for e in entries:
                if (e.get("sendAsEmail") or "").lower() == wanted:
                    return e, True
            names = ", ".join(e.get("sendAsEmail", "") for e in entries) or "none"
            raise ValueError(f"{from_address!r} is not a send-as address of this account. "
                             f"Use one of: {names}.")
        for addr in prefer:
            for e in entries:
                if (e.get("sendAsEmail") or "").lower() == addr:
                    return e, not e.get("isDefault")
        for flag in ("isDefault", "isPrimary"):
            for e in entries:
                if e.get(flag):
                    return e, False
        return (entries[0] if entries else None), False

    def sender_parts(entry: dict | None, explicit: bool, include_signature: bool):
        """Return (From header or None, signature HTML or None) for a chosen send-as entry."""
        if entry is None:
            return None, None
        sender = None
        if explicit:
            sender = formataddr((entry.get("displayName") or "", entry["sendAsEmail"]))
        signature = (entry.get("signature") or None) if include_signature else None
        return sender, signature

    def compose(svc, *, to=None, cc=None, bcc=None, subject="", body=None, html_body=None,
                attachments=None, from_address=None, include_signature=False, entries=None,
                prefer=(), in_reply_to=None, references=None, text_suffix="", html_suffix="",
                extra_attachments=None) -> str:
        loaded = gm.load_attachments(attachments, ctx.local_read_path) + list(extra_attachments or [])
        gm.check_size(loaded)
        sender = signature = None
        if from_address or include_signature or prefer:
            entries = entries if entries is not None else send_as(svc)
            entry, explicit = pick_send_as(entries, from_address, list(prefer))
            sender, signature = sender_parts(entry, explicit, include_signature)
        msg = gm.build_message(to=to, cc=cc, bcc=bcc, subject=subject, body=body, html_body=html_body,
                               attachments=loaded, sender=sender, signature_html=signature,
                               in_reply_to=in_reply_to, references=references,
                               text_suffix=text_suffix, html_suffix=html_suffix)
        return gm.encode(msg)

    def thread_headers(svc, message_id: str) -> tuple[dict, dict]:
        msg = users(svc).messages().get(
            userId="me", id=message_id, format="metadata",
            metadataHeaders=["Message-ID", "References", "Subject"]).execute()
        return msg, headers_of(msg.get("payload") or {})

    def sent_result(resp: dict, account, **extra) -> dict:
        tid = resp.get("threadId") or resp.get("id")
        out = {"id": resp.get("id"), "threadId": resp.get("threadId"),
               "labelIds": resp.get("labelIds") or [], "viewUrl": view_url(email_of(account), tid)}
        out.update(extra)
        return out

    def draft_result(draft: dict, account, **extra) -> dict:
        message = draft.get("message") or {}
        tid = message.get("threadId") or message.get("id") or ""
        out = {"draftId": draft.get("id"), "messageId": message.get("id"),
               "threadId": message.get("threadId"), "viewUrl": view_url(email_of(account), tid)}
        out.update(extra)
        return out

    def require_recipients(to, cc, bcc):
        if not (gm.addresses(to) or gm.addresses(cc) or gm.addresses(bcc)):
            raise ValueError("Give at least one recipient in to, cc or bcc.")

    def label_listing(svc) -> list[dict]:
        return users(svc).labels().list(userId="me").execute().get("labels", []) or []

    def find_label(value: str, listing: list[dict]) -> dict | None:
        for lab in listing:
            if lab.get("id") == value:
                return lab
        key = value.strip().casefold()
        for lab in listing:
            if (lab.get("name") or "").casefold() == key:
                return lab
        return None

    def resolve_label_ids(svc, values) -> list[str]:
        out, listing = [], None
        for value in values or []:
            if is_system_label(value):
                out.append(value.strip().upper())
                continue
            if listing is None:
                listing = label_listing(svc)
            lab = find_label(value, listing)
            if lab is None:
                raise ValueError(f"No label named or with id {value!r}. Call gmail_list_labels to see the "
                                 "labels, or gmail_create_label to make it.")
            out.append(lab["id"])
        return out

    def resolve_label(svc, value: str) -> dict:
        lab = find_label(value, label_listing(svc))
        if lab is None:
            raise ValueError(f"No label named or with id {value!r}. Call gmail_list_labels to see the labels.")
        return lab

    def label_color(background_color, text_color, current: dict | None = None) -> dict | None:
        if background_color is None and text_color is None:
            return None
        current = current or {}
        bg = background_color or current.get("backgroundColor")
        fg = text_color or current.get("textColor")
        if not bg or not fg:
            raise ValueError("Gmail needs both background_color and text_color to color a label.")
        return {"backgroundColor": bg, "textColor": fg}

    def compact_label(lab: dict) -> dict:
        out = {k: lab[k] for k in ("id", "name", "type", "messagesTotal", "messagesUnread",
                                   "threadsUnread") if k in lab}
        if lab.get("color"):
            out["color"] = lab["color"]
        return out

    # ---- read tools ------------------------------------------------------------------

    @ctx.tool(mcp)
    def gmail_search(query: str = "", page_size: int = 20, page_token: str | None = None,
                       include_trash: bool = False, view: str = "minimal",
                       account: str | None = None) -> dict:
        """Search Gmail threads with Gmail search syntax, newest first.

        `query` takes the same syntax as the Gmail search box. Combine terms with spaces
        (AND), `OR` (uppercase) and `-` (NOT), and group with parentheses. Examples:
          from:alice@example.com            to:me              cc:bob
          subject:invoice                   subject:"quarterly report"
          has:attachment filename:pdf       filename:report.xlsx
          label:"Client Work"   (a label's display name; quote names with spaces)
          in:inbox  in:sent  in:trash  in:spam  in:anywhere  (anywhere includes spam and trash)
          is:unread  is:read  is:starred  is:important
          after:2026/01/01 before:2026/02/01  (YYYY/MM/DD; before: is exclusive, so this is January)
          newer_than:7d  older_than:1y  (d, m or y)
          from:amazon OR from:ebay          invoice -from:billing@example.com
          "INV-12345"   (quote exact identifiers such as invoice or order numbers)
        An empty query lists recent threads in all mail except spam and trash.
        `include_trash` also returns threads from spam and trash.

        `view` is `ids` (thread ids only, cheapest), `minimal` (each thread's id,
        messageCount, viewUrl and its latest messages, up to 5, each with id, from, to, cc,
        date, subject, snippet and labelIds) or `summary` (the same fields for the latest
        message only). `page_size` is at most 50. Pass `nextPageToken` back as
        `page_token` for more. Read a whole thread with gmail_get_thread.
        `account` is a label or email from accounts_list.
        """
        if view not in VIEWS:
            raise ValueError(f"Unknown view {view!r}. Use one of: {', '.join(VIEWS)}.")
        svc = gmail(account)
        resp = users(svc).threads().list(
            userId="me", q=query or None, maxResults=page_size_of(page_size),
            pageToken=page_token or None, includeSpamTrash=include_trash).execute()
        ids = [t["id"] for t in resp.get("threads", []) or []]
        out: dict = {"resultSizeEstimate": resp.get("resultSizeEstimate", len(ids))}
        if resp.get("nextPageToken"):
            out["nextPageToken"] = resp["nextPageToken"]
        if view == "ids":
            out["threadIds"] = ids
            return out
        email = email_of(account)
        threads = users(svc).threads()
        results = batch_execute(svc, [(tid, threads.get(userId="me", id=tid, format="metadata",
                                                        metadataHeaders=SEARCH_HEADERS))
                                      for tid in ids])
        rendered = []
        for tid in ids:
            res = results.get(tid)
            if isinstance(res, HttpError) or res is None:
                rendered.append({"id": tid, "viewUrl": view_url(email, tid),
                                 "error": f"Could not load thread: {res}"})
                continue
            messages = res.get("messages", []) or []
            keep = messages[-1:] if view == "summary" else messages[-THREAD_MESSAGES:]
            rendered.append({"id": tid, "messageCount": len(messages), "viewUrl": view_url(email, tid),
                             "messages": [summary_message(m) for m in keep]})
        out["threads"] = rendered
        return out

    @ctx.tool(mcp)
    def gmail_get_thread(thread_id: str, message_format: str = "plain_text", account: str | None = None) -> dict:
        """Read every message in a Gmail thread, oldest first. Drafts in the thread are left out.

        `message_format` is `metadata` (from, to, cc, date and labelIds), `minimal` (plus
        subject and snippet), `plain_text` (plus the text body and an attachments list of
        attachmentId, partId, filename, mimeType and size) or `full` (plus the HTML body).
        HTML-only messages get a text rendering as their body. Read an attachment with
        gmail_read_attachment. `account` is a label or email from accounts_list.
        """
        if message_format not in FORMATS:
            raise ValueError(f"Unknown message_format {message_format!r}. Use one of: {', '.join(FORMATS)}.")
        svc = gmail(account)
        light = message_format in ("metadata", "minimal")
        kwargs = {"format": "metadata", "metadataHeaders": METADATA_HEADERS} if light else {"format": "full"}
        thread = users(svc).threads().get(userId="me", id=thread_id, **kwargs).execute()
        email = email_of(account)
        messages = [render_message(m, email, message_format, None if light else fetcher(svc, m.get("id")))
                    for m in thread.get("messages", []) or [] if "DRAFT" not in (m.get("labelIds") or [])]
        return {"id": thread.get("id", thread_id), "viewUrl": view_url(email, thread.get("id", thread_id)),
                "messageCount": len(messages), "messages": messages}

    @ctx.tool(mcp)
    def gmail_get_message(message_id: str, message_format: str = "plain_text", account: str | None = None) -> dict:
        """Read one Gmail message.

        `message_format` is `metadata` (from, to, cc, date and labelIds), `minimal` (plus
        subject and snippet), `plain_text` (plus the text body and an attachments list of
        attachmentId, partId, filename, mimeType and size) or `full` (plus the HTML body).
        `account` is a label or email from accounts_list.
        """
        if message_format not in FORMATS:
            raise ValueError(f"Unknown message_format {message_format!r}. Use one of: {', '.join(FORMATS)}.")
        svc = gmail(account)
        light = message_format in ("metadata", "minimal")
        kwargs = {"format": "metadata", "metadataHeaders": METADATA_HEADERS} if light else {"format": "full"}
        msg = users(svc).messages().get(userId="me", id=message_id, **kwargs).execute()
        return render_message(msg, email_of(account), message_format, None if light else fetcher(svc, message_id))

    @ctx.tool(mcp)
    def gmail_list_drafts(query: str = "", page_size: int = 20, page_token: str | None = None,
                    account: str | None = None) -> dict:
        """List Gmail drafts, newest first, with recipients, subject and snippet.

        `query` uses Gmail search syntax (see gmail_search), for example `to:alice` or
        `subject:proposal`. `page_size` is at most 50. Pass `nextPageToken` back as
        `page_token` for more. Read one with gmail_get_draft. `account` is a label or email from
        accounts_list.
        """
        svc = gmail(account)
        resp = users(svc).drafts().list(userId="me", q=query or None, maxResults=page_size_of(page_size),
                                        pageToken=page_token or None).execute()
        ids = [d["id"] for d in resp.get("drafts", []) or []]
        drafts = users(svc).drafts()
        results = batch_execute(svc, [(did, drafts.get(userId="me", id=did, format="metadata")) for did in ids])
        email = email_of(account)
        out = []
        for did in ids:
            res = results.get(did)
            if isinstance(res, HttpError) or res is None:
                out.append({"draftId": did, "error": f"Could not load draft: {res}"})
                continue
            out.append({"draftId": did, **render_message(res.get("message") or {}, email, "minimal")})
        result: dict = {"drafts": out}
        if resp.get("nextPageToken"):
            result["nextPageToken"] = resp["nextPageToken"]
        return result

    @ctx.tool(mcp)
    def gmail_get_draft(draft_id: str, account: str | None = None) -> dict:
        """Read one Gmail draft: recipients (including bcc), subject, text body, HTML body and attachments.

        `draft_id` comes from gmail_list_drafts or gmail_create_draft. `account` is a label or email
        from accounts_list.
        """
        svc = gmail(account)
        draft = users(svc).drafts().get(userId="me", id=draft_id, format="full").execute()
        message = draft.get("message") or {}
        return {"draftId": draft.get("id", draft_id),
                **render_message(message, email_of(account), "full", fetcher(svc, message.get("id")))}

    @ctx.tool(mcp)
    def gmail_list_labels(account: str | None = None) -> dict:
        """List Gmail labels (system and user) with id, name, type, message counts and color.

        Use a label's display name in search queries (`label:"Client Work"`) and either
        its id or name with gmail_update_labels. `account` is a label or email from accounts_list.
        """
        svc = gmail(account)
        listing = label_listing(svc)
        labels = users(svc).labels()
        results = batch_execute(svc, [(lab["id"], labels.get(userId="me", id=lab["id"])) for lab in listing])
        out = []
        for lab in listing:
            res = results.get(lab["id"])
            out.append(compact_label(res if isinstance(res, dict) else lab))
        return {"labels": out}

    @ctx.tool(mcp)
    def gmail_read_attachment(message_id: str, attachment_id: str | None = None, filename: str | None = None,
                        save_to: str | None = None, as_text: bool = True, overwrite: bool = False,
                        account: str | None = None):
        """Read or save one attachment of a Gmail message.

        Pick the attachment by `attachment_id` (or its `partId`) or by `filename`, both
        from gmail_get_message or gmail_get_thread. When neither matches, the result lists the
        message's attachments instead.
        With `save_to` (a path on this machine, ~ expanded; an existing folder means the
        attachment's filename inside it) the bytes are written there and path and bytes
        come back. The folder must exist. An existing file is kept and the call fails
        unless `overwrite` is true. Hidden files and folders in the home folder (~/.ssh,
        ~/.config and the like) and this server's config folder are refused, and when
        the user set GWORKSPACE_MCP_FILE_ROOTS only those folders are allowed. Otherwise, with `as_text` true, PDF, Word, Excel, PowerPoint and text
        files come back as text, and PNG, JPEG, GIF and WebP images come back as an image.
        Other types need `save_to`. With `as_text` false and no `save_to`, files up to
        1 MB come back as base64. Attachments over 25 MB are refused.
        `account` is a label or email from accounts_list.
        """
        if save_to:
            ctx.local_write_path(save_to, "attachment")  # refuse a bad path before any Google call
        svc = gmail(account)
        msg = users(svc).messages().get(userId="me", id=message_id, format="full").execute()
        atts = walk(msg.get("payload") or {})["attachments"]
        fetch = fetcher(svc, message_id)
        match = None
        if attachment_id:
            match = next((a for a in atts if attachment_id in (a["attachmentId"], a["partId"])), None)
        if match is None and filename:
            match = (next((a for a in atts if a["filename"] == filename), None)
                     or next((a for a in atts if a["filename"].casefold() == filename.casefold()), None))
        data = None
        if match is None and attachment_id and not filename and atts:
            # Gmail can hand out a different attachmentId on each read of a message, so an
            # id from an earlier gmail_get_message may not appear in this listing but still work.
            try:
                data = fetch(attachment_id)
            except HttpError:
                data = None
            if data is not None:
                same_size = [a for a in atts if a["size"] == len(data)]
                match = same_size[0] if len(same_size) == 1 else {
                    "attachmentId": attachment_id, "filename": "attachment", "partId": None,
                    "mimeType": "application/octet-stream", "size": len(data)}
        if match is None:
            return {"error": "No attachment on this message matches. Pick one of these.",
                    "messageId": message_id, "attachments": public_attachments(atts)}
        if match["size"] > gm.MAX_MESSAGE_BYTES:
            raise ValueError(f"The attachment is {match['size']} bytes, over the 25 MB limit.")
        if data is None:
            data = fetch(match["attachmentId"]) if match["attachmentId"] else b""
        name = match["filename"] or "attachment"
        info = {"filename": name, "mimeType": match["mimeType"]}
        if save_to:
            path = ctx.local_write_path(save_to, safe_name(name, "attachment"))
            ctx.write_local_file(path, data, overwrite)
            return {"path": str(path), "bytes": len(data), **info}
        kind = dc.effective_mime((match["mimeType"] or "").lower(), name)
        if not as_text:
            if len(data) > INLINE_LIMIT:
                raise ValueError(f"'{name}' is {len(data)} bytes, over 1 MB, too large to return inline. "
                                 "Pass save_to with a local path or folder.")
            return {**info, "bytes": len(data), "content_base64": base64.b64encode(data).decode("ascii")}
        if kind in dc.IMAGE_FORMATS:
            if len(data) > IMAGE_LIMIT:
                raise ValueError(f"The image is {len(data)} bytes, over the {IMAGE_LIMIT} byte limit for "
                                 "viewing. Pass save_to to write it to disk.")
            return Image(data=data, format=dc.IMAGE_FORMATS[kind])
        if kind not in EXTRACTABLE and not dc.is_text_mime(kind):
            raise ValueError(f"'{name}' is {match['mimeType']}, which cannot be read as text. "
                             "Pass save_to with a local path or folder to write it to disk.")
        text = dc.extract_text(kind, data)
        truncated = len(text) > TEXT_LIMIT
        if truncated:
            text = text[:TEXT_LIMIT] + f"\n\n[Truncated: showed {TEXT_LIMIT} of {len(text)} characters.]"
        return {**info, "bytes": len(data), "text": text, "truncated": truncated}

    # ---- drafts and sending ----------------------------------------------------------



    def threading(svc, reply_to_message_id, subject):
        if not reply_to_message_id:
            return {}, subject, None
        orig, h = thread_headers(svc, reply_to_message_id)
        extra = {"in_reply_to": h.get("message-id"),
                 "references": gm.references_chain(h.get("references"), h.get("message-id"))}
        return extra, subject or gm.reply_subject(h.get("subject", "")), orig.get("threadId")

    @ctx.tool(mcp, writes=True)
    @with_doc(COMPOSE_DOC)
    def gmail_create_draft(to: list[str] | None = None, subject: str = "", body: str | None = None,
                     html_body: str | None = None, cc: list[str] | None = None, bcc: list[str] | None = None,
                     attachments: list[dict] | None = None, reply_to_message_id: str | None = None,
                     from_address: str | None = None, include_signature: bool = False,
                     account: str | None = None) -> dict:
        """Save a new Gmail draft without sending it. The user can review and send it from Drafts.
        """
        svc = gmail(account)
        extra, subject, thread_id = threading(svc, reply_to_message_id, subject)
        raw = compose(svc, to=to, cc=cc, bcc=bcc, subject=subject, body=body, html_body=html_body,
                      attachments=attachments, from_address=from_address,
                      include_signature=include_signature, **extra)
        message = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
        draft = users(svc).drafts().create(userId="me", body={"message": message}).execute()
        return draft_result(draft, account, sent=False)

    @ctx.tool(mcp, writes=True)
    @with_doc(COMPOSE_DOC)
    def gmail_update_draft(draft_id: str, to: list[str] | None = None, subject: str = "", body: str | None = None,
                     html_body: str | None = None, cc: list[str] | None = None, bcc: list[str] | None = None,
                     attachments: list[dict] | None = None, reply_to_message_id: str | None = None,
                     from_address: str | None = None, include_signature: bool = False,
                     account: str | None = None) -> dict:
        """Replace a Gmail draft with new content.

        The new content fully replaces the old draft: every field, including recipients,
        subject, body and attachments, is rebuilt from these arguments, so pass everything
        the draft should keep (read it first with gmail_get_draft). A draft that was a reply
        stays in its thread.
        """
        svc = gmail(account)
        extra, subject, thread_id = threading(svc, reply_to_message_id, subject)
        if not reply_to_message_id:
            existing = users(svc).drafts().get(userId="me", id=draft_id, format="metadata").execute()
            old = existing.get("message") or {}
            h = headers_of(old.get("payload") or {})
            if h.get("in-reply-to"):
                extra = {"in_reply_to": h["in-reply-to"], "references": h.get("references") or h["in-reply-to"]}
                thread_id = old.get("threadId")
        raw = compose(svc, to=to, cc=cc, bcc=bcc, subject=subject, body=body, html_body=html_body,
                      attachments=attachments, from_address=from_address,
                      include_signature=include_signature, **extra)
        message = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
        draft = users(svc).drafts().update(userId="me", id=draft_id,
                                           body={"id": draft_id, "message": message}).execute()
        return draft_result(draft, account, sent=False)

    @ctx.tool(mcp, writes=True)
    def gmail_delete_draft(draft_id: str, account: str | None = None) -> dict:
        """Delete a Gmail draft permanently. Sent mail is not affected.

        `account` is a label or email from accounts_list.
        """
        users(gmail(account)).drafts().delete(userId="me", id=draft_id).execute()
        return {"draftId": draft_id, "deleted": True}

    @ctx.tool(mcp, sends=True)
    @with_doc(COMPOSE_DOC)
    def gmail_send(to: list[str] | None = None, subject: str = "", body: str | None = None,
                     html_body: str | None = None, cc: list[str] | None = None, bcc: list[str] | None = None,
                     attachments: list[dict] | None = None, reply_to_message_id: str | None = None,
                     from_address: str | None = None, include_signature: bool = False,
                     draft_id: str | None = None, account: str | None = None) -> dict:
        """Send a Gmail email now, or send an existing Gmail draft.

        With `draft_id`, sends that draft exactly as saved; pass no other content then.
        The account may be set up as no-send (accounts_list shows no_send). Then this tool
        refuses, so save the message with gmail_create_draft instead and tell the user it is
        waiting in their Drafts.
        """
        content = (to, cc, bcc, subject, body, html_body, attachments, reply_to_message_id,
                   from_address, include_signature)
        svc = None
        if draft_id:
            if any(content):
                raise ValueError("Pass either draft_id (to send a saved draft as is) or message content, not both. "
                                 "To change the draft first, call gmail_update_draft.")
            svc = gmail(account)
            resp = users(svc).drafts().send(userId="me", body={"id": draft_id}).execute()
            return sent_result(resp, account, sent=True)
        require_recipients(to, cc, bcc)
        svc = gmail(account)
        extra, subject, thread_id = threading(svc, reply_to_message_id, subject)
        raw = compose(svc, to=to, cc=cc, bcc=bcc, subject=subject, body=body, html_body=html_body,
                      attachments=attachments, from_address=from_address,
                      include_signature=include_signature, **extra)
        message = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
        resp = users(svc).messages().send(userId="me", body=message).execute()
        return sent_result(resp, account, sent=True)

    def own_addresses(account, entries) -> set[str]:
        own = {(e.get("sendAsEmail") or "").lower() for e in entries}
        if email_of(account):
            own.add(email_of(account).lower())
        own.discard("")
        return own

    def deliver(svc, raw, thread_id, as_draft, account) -> dict:
        message = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
        if as_draft:
            draft = users(svc).drafts().create(userId="me", body={"message": message}).execute()
            return draft_result(draft, account, sent=False,
                                note="Saved as a draft in the thread. It was not sent.")
        resp = users(svc).messages().send(userId="me", body=message).execute()
        return sent_result(resp, account, sent=True)

    @ctx.tool(mcp, writes=True)
    def gmail_reply(message_id: str, body: str | None = None, html_body: str | None = None, reply_all: bool = False,
              to: list[str] | None = None, cc: list[str] | None = None, bcc: list[str] | None = None,
              attachments: list[dict] | None = None, include_signature: bool = False,
              as_draft: bool = False, account: str | None = None) -> dict:
        """Reply to a Gmail message in its thread, quoting the original below the reply.

        The reply goes to the original's Reply-To, or else its sender. `reply_all` also
        adds the original To and Cc, minus this account's own addresses. `to`, `cc` and
        `bcc` add more recipients. The subject gets "Re: ". The reply is sent from the
        address the original was sent to when that is one of the account's send-as
        addresses.
        `body` is plain text and must not use Markdown. Use `html_body` for formatting.
        `attachments` takes the same dicts as gmail_send.
        `as_draft` saves the reply as a draft in the thread instead of sending it. The
        account may be set up as no-send (accounts_list shows no_send). Then sending is
        refused, so call again with as_draft=true and tell the user the reply is waiting
        in Drafts. `account` is a label or email from accounts_list.
        """
        if not as_draft:
            ctx.require_send(account)
        if body is None and html_body is None:
            raise ValueError("Give the reply text in body (plain text) or html_body.")
        svc = gmail(account)
        orig = users(svc).messages().get(userId="me", id=message_id, format="full").execute()
        h = headers_of(orig.get("payload") or {})
        parsed = walk(orig.get("payload") or {}, fetcher(svc, message_id))
        entries = send_as(svc)
        own = own_addresses(account, entries)
        auto_to, auto_cc = gm.reply_recipients(h, own, reply_all)
        to_all = gm.addresses(auto_to) + gm.addresses(to)
        cc_all = gm.addresses(auto_cc) + gm.addresses(cc)
        sent_to = [gm.address_email(a) for a in gm.addresses_lenient(h.get("to")) +
                   gm.addresses_lenient(h.get("cc")) + gm.addresses_lenient(h.get("delivered-to"))]
        prefer = [a for a in sent_to if a in own]
        date, sender = h.get("date", ""), h.get("from", "")
        raw = compose(svc, to=to_all, cc=cc_all, bcc=bcc, subject=gm.reply_subject(h.get("subject", "")),
                      body=body, html_body=html_body, attachments=attachments,
                      include_signature=include_signature, entries=entries, prefer=prefer,
                      in_reply_to=h.get("message-id"),
                      references=gm.references_chain(h.get("references"), h.get("message-id")),
                      text_suffix=gm.quote_text(parsed["text"], date, sender),
                      html_suffix=gm.quote_html(parsed["html"], parsed["text"], date, sender) if html_body is not None else "")
        return deliver(svc, raw, orig.get("threadId"), as_draft, account)

    @ctx.tool(mcp, writes=True)
    def gmail_forward(message_id: str, to: list[str], forward_text: str | None = None, html_body: str | None = None,
                cc: list[str] | None = None, bcc: list[str] | None = None, attachments: list[dict] | None = None,
                include_signature: bool = False, as_draft: bool = False, account: str | None = None) -> dict:
        """Forward a Gmail message with its attachments to new recipients.

        `forward_text` is an optional plain-text note above the forwarded message and must
        not use Markdown. Use `html_body` for a formatted note. The subject gets "Fwd: ",
        and the original's From, Date, Subject and To appear in a forwarded-message
        header above its body. The original's attachments are attached again, and
        `attachments` (same dicts as gmail_send) adds more. All attachments together
        may total 25 MB.
        `as_draft` saves the forward as a draft instead of sending it. The account may be
        set up as no-send (accounts_list shows no_send). Then sending is refused, so call
        again with as_draft=true and tell the user the forward is waiting in Drafts.
        `account` is a label or email from accounts_list.
        """
        if not as_draft:
            ctx.require_send(account)
        require_recipients(to, cc, bcc)
        new_attachments = gm.load_attachments(attachments, ctx.local_read_path)
        svc = gmail(account)
        orig = users(svc).messages().get(userId="me", id=message_id, format="full").execute()
        h = headers_of(orig.get("payload") or {})
        fetch = fetcher(svc, message_id)
        parsed = walk(orig.get("payload") or {}, fetch)
        total = sum(a["size"] for a in parsed["attachments"]) + sum(len(a.data) for a in new_attachments)
        if total > gm.MAX_MESSAGE_BYTES:
            raise ValueError(gm.TOO_BIG.format(size=total))
        use_html = html_body is not None or parsed["html"] is not None
        carried = []
        for a in parsed["attachments"]:
            if not a["attachmentId"]:
                continue
            inline = bool(use_html and a["_inline"] and a["_contentId"])
            carried.append(gm.Attachment(filename=a["filename"] or "attachment",
                                         mime_type=a["mimeType"] or "application/octet-stream",
                                         data=fetch(a["attachmentId"]), inline=inline,
                                         content_id=a["_contentId"] if inline else None))
        html_note = None
        if use_html:
            html_note = html_body if html_body is not None else gm.text_to_html(forward_text or "")
        body = forward_text if forward_text is not None else (None if html_body is not None else "")
        raw = compose(svc, to=to, cc=cc, bcc=bcc, subject=gm.forward_subject(h.get("subject", "")),
                      body=body, html_body=html_note, include_signature=include_signature,
                      text_suffix=gm.forward_text(h, parsed["text"]),
                      html_suffix=gm.forward_html(h, parsed["html"], parsed["text"]) if use_html else "",
                      extra_attachments=new_attachments + carried)
        return deliver(svc, raw, None, as_draft, account)

    # ---- labels and organizing -------------------------------------------------------

    @ctx.tool(mcp, writes=True)
    def gmail_update_labels(add_label_ids: list[str] | None = None, remove_label_ids: list[str] | None = None,
                      message_id: str | None = None, thread_id: str | None = None,
                      account: str | None = None) -> dict:
        """Add or remove Gmail labels on one message or a whole thread. Pass exactly one of message_id or thread_id.

        Labels are ids or display names (matched without regard to case). System labels
        pass through as is: INBOX, UNREAD, STARRED, IMPORTANT, SPAM, TRASH and CATEGORY_*
        (CATEGORY_PERSONAL, CATEGORY_SOCIAL, CATEGORY_PROMOTIONS, CATEGORY_UPDATES,
        CATEGORY_FORUMS). Common actions: archive = remove INBOX, mark read = remove
        UNREAD, mark unread = add UNREAD, star = add STARRED. Use gmail_trash and gmail_mark_spam for
        those moves. `account` is a label or email from accounts_list.
        """
        kind, target_id = one_target(message_id, thread_id)
        if not add_label_ids and not remove_label_ids:
            raise ValueError("Give add_label_ids or remove_label_ids.")
        svc = gmail(account)
        add, remove = resolve_label_ids(svc, add_label_ids), resolve_label_ids(svc, remove_label_ids)
        resource = getattr(users(svc), kind)()
        resp = resource.modify(userId="me", id=target_id,
                               body={"addLabelIds": add, "removeLabelIds": remove}).execute()
        return labels_result(resp, kind, target_id, account)

    def labels_result(resp: dict, kind: str, target_id: str, account) -> dict:
        email = email_of(account)
        if kind == "messages":
            return {"id": resp.get("id", target_id), "threadId": resp.get("threadId"),
                    "labelIds": resp.get("labelIds") or [],
                    "viewUrl": view_url(email, resp.get("threadId") or target_id)}
        labels = sorted({lab for m in resp.get("messages", []) or [] for lab in m.get("labelIds") or []})
        return {"threadId": resp.get("id", target_id), "labelIds": labels,
                "viewUrl": view_url(email, resp.get("id", target_id))}

    @ctx.tool(mcp, writes=True)
    def gmail_trash(message_id: str | None = None, thread_id: str | None = None, restore: bool = False,
              account: str | None = None) -> dict:
        """Move a Gmail message or a whole thread to Trash, or take it back out with restore=true.

        Pass exactly one of message_id or thread_id. Gmail empties Trash after 30 days;
        this tool never deletes permanently. `account` is a label or email from accounts_list.
        """
        kind, target_id = one_target(message_id, thread_id)
        resource = getattr(users(gmail(account)), kind)()
        call = resource.untrash if restore else resource.trash
        resp = call(userId="me", id=target_id).execute()
        return {**labels_result(resp, kind, target_id, account), "trashed": not restore}

    @ctx.tool(mcp, writes=True)
    def gmail_mark_spam(message_id: str | None = None, thread_id: str | None = None, not_spam: bool = False,
                  account: str | None = None) -> dict:
        """Mark a Gmail message or a whole thread as spam, or with not_spam=true move it back to the inbox.

        Spam adds SPAM and removes INBOX. not_spam removes SPAM and adds INBOX. Pass
        exactly one of message_id or thread_id. `account` is a label or email from accounts_list.
        """
        kind, target_id = one_target(message_id, thread_id)
        body = ({"addLabelIds": ["INBOX"], "removeLabelIds": ["SPAM"]} if not_spam
                else {"addLabelIds": ["SPAM"], "removeLabelIds": ["INBOX"]})
        resource = getattr(users(gmail(account)), kind)()
        resp = resource.modify(userId="me", id=target_id, body=body).execute()
        return {**labels_result(resp, kind, target_id, account), "spam": not not_spam}



    @ctx.tool(mcp, writes=True)
    @with_doc(COLOR_DOC)
    def gmail_create_label(name: str, background_color: str | None = None, text_color: str | None = None,
                     show_in_label_list: bool = True, show_in_message_list: bool = True,
                     account: str | None = None) -> dict:
        """Create a Gmail label. Nest it under another label with a slash, as in "Clients/Acme".
        """
        body = {"name": name, "labelListVisibility": "labelShow" if show_in_label_list else "labelHide",
                "messageListVisibility": "show" if show_in_message_list else "hide"}
        color = label_color(background_color, text_color)
        if color:
            body["color"] = color
        return compact_label(users(gmail(account)).labels().create(userId="me", body=body).execute())

    @ctx.tool(mcp, writes=True)
    @with_doc(COLOR_DOC)
    def gmail_update_label(label: str, new_name: str | None = None, background_color: str | None = None,
                     text_color: str | None = None, show_in_label_list: bool | None = None,
                     show_in_message_list: bool | None = None, account: str | None = None) -> dict:
        """Rename, recolor or change the visibility of a Gmail label. `label` is its id or name.

        Only the fields given change. System labels cannot be renamed.
        """
        svc = gmail(account)
        lab = resolve_label(svc, label)
        body: dict = {}
        if new_name is not None:
            body["name"] = new_name
        if show_in_label_list is not None:
            body["labelListVisibility"] = "labelShow" if show_in_label_list else "labelHide"
        if show_in_message_list is not None:
            body["messageListVisibility"] = "show" if show_in_message_list else "hide"
        color = label_color(background_color, text_color, lab.get("color"))
        if color:
            body["color"] = color
        if not body:
            raise ValueError("Nothing to change. Give new_name, a color, or a visibility setting.")
        return compact_label(users(svc).labels().patch(userId="me", id=lab["id"], body=body).execute())

    @ctx.tool(mcp, writes=True)
    def gmail_delete_label(label: str, account: str | None = None) -> dict:
        """Delete a Gmail user label. `label` is its id or name.

        The messages keep everything else and only lose this label. System labels
        (INBOX, SENT and so on) cannot be deleted. `account` is a label or email from
        accounts_list.
        """
        if is_system_label(label):
            raise ValueError(f"{label!r} is a system label, which cannot be deleted.")
        svc = gmail(account)
        lab = resolve_label(svc, label)
        if lab.get("type") == "system" or is_system_label(lab["id"]):
            raise ValueError(f"{lab.get('name', label)!r} is a system label, which cannot be deleted.")
        users(svc).labels().delete(userId="me", id=lab["id"]).execute()
        return {"id": lab["id"], "name": lab.get("name"), "deleted": True}
