"""Turn Gmail API message resources into compact dicts. Pure functions, no Google calls."""

import base64
import codecs
from email.message import Message

from .gmail_mime import html_to_text

FORMATS = ("metadata", "minimal", "plain_text", "full")
METADATA_HEADERS = ["From", "To", "Cc", "Bcc", "Reply-To", "Subject", "Date"]
BODY_LIMIT = 100_000


def view_url(email: str | None, thread_id: str) -> str:
    return f"https://mail.google.com/mail/u/{email or 0}/#all/{thread_id}"


def b64url_decode(data: str) -> bytes:
    data = data or ""
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def headers_of(part: dict) -> dict[str, str]:
    """Map lowercased header names to values (first occurrence wins)."""
    out: dict[str, str] = {}
    for h in part.get("headers") or []:
        out.setdefault(h.get("name", "").lower(), h.get("value", ""))
    return out


def _charset(headers: dict) -> str:
    m = Message()
    m["Content-Type"] = headers.get("content-type") or "text/plain"
    charset = m.get_content_charset() or "utf-8"
    try:
        codecs.lookup(charset)
    except LookupError:
        return "utf-8"
    return charset


def decode_text(data: bytes, headers: dict) -> str:
    return data.decode(_charset(headers), errors="replace")


def _is_attachment(part: dict, headers: dict) -> bool:
    mime = (part.get("mimeType") or "").lower()
    if mime.startswith("multipart/"):
        return False
    if part.get("filename"):
        return True
    disposition = headers.get("content-disposition", "").lower()
    if disposition.startswith("attachment"):
        return True
    return bool((part.get("body") or {}).get("attachmentId")) and mime not in ("text/plain", "text/html")


def walk(payload: dict, fetch=None) -> dict:
    """Collect the text body, HTML body and attachments of a format="full" payload.

    `fetch(attachment_id) -> bytes` loads a text part whose body Gmail returned only as
    an attachment id (very large bodies). Without it such parts are skipped.
    """
    texts: list[str] = []
    htmls: list[str] = []
    attachments: list[dict] = []

    def visit(part: dict):
        headers = headers_of(part)
        mime = (part.get("mimeType") or "").lower()
        body = part.get("body") or {}
        if _is_attachment(part, headers):
            cid = headers.get("content-id", "").strip().strip("<>") or None
            attachments.append({
                "attachmentId": body.get("attachmentId"), "partId": part.get("partId"),
                "filename": part.get("filename") or "", "mimeType": part.get("mimeType") or "",
                "size": int(body.get("size") or 0),
                "_contentId": cid,
                "_inline": headers.get("content-disposition", "").lower().startswith("inline") or bool(cid),
            })
            return
        if mime in ("text/plain", "text/html"):
            if body.get("data") is not None:
                raw = b64url_decode(body["data"])
            elif body.get("attachmentId") and fetch is not None:
                raw = fetch(body["attachmentId"])
            else:
                raw = b""
            (texts if mime == "text/plain" else htmls).append(decode_text(raw, headers))
        for child in part.get("parts") or []:
            visit(child)

    visit(payload or {})
    text = "\n\n".join(t.strip("\n") for t in texts if t.strip())
    html = "\n".join(h for h in htmls if h.strip())
    if not text and html:
        text = html_to_text(html)
    return {"text": text, "html": html or None, "attachments": attachments}


def public_attachments(attachments: list[dict]) -> list[dict]:
    return [{k: v for k, v in a.items() if not k.startswith("_")} for a in attachments]


def _clip(text: str) -> tuple[str, bool]:
    if len(text) <= BODY_LIMIT:
        return text, False
    return text[:BODY_LIMIT] + f"\n\n[Truncated: showed {BODY_LIMIT} of {len(text)} characters.]", True


def render_message(msg: dict, email: str | None, message_format: str = "plain_text", fetch=None) -> dict:
    """Render a Gmail message resource at the given format.

    metadata: ids, headers and labels. minimal: plus subject and snippet.
    plain_text: plus the text body and attachments. full: plus the HTML body.
    """
    if message_format not in FORMATS:
        raise ValueError(f"Unknown message_format {message_format!r}. Use one of: {', '.join(FORMATS)}.")
    payload = msg.get("payload") or {}
    h = headers_of(payload)
    out = {"id": msg.get("id"), "threadId": msg.get("threadId"),
           "viewUrl": view_url(email, msg.get("threadId") or msg.get("id") or "")}
    for key, name in (("from", "from"), ("replyTo", "reply-to"), ("to", "to"), ("cc", "cc"),
                      ("bcc", "bcc"), ("date", "date")):
        if h.get(name):
            out[key] = h[name]
    out["labelIds"] = msg.get("labelIds") or []
    if message_format == "metadata":
        return out
    out["subject"] = h.get("subject", "")
    out["snippet"] = msg.get("snippet", "")
    if message_format == "minimal":
        return out
    parsed = walk(payload, fetch)
    out["body"], truncated = _clip(parsed["text"])
    if truncated:
        out["bodyTruncated"] = True
    out["attachments"] = public_attachments(parsed["attachments"])
    if message_format == "full":
        out["htmlBody"] = _clip(parsed["html"])[0] if parsed["html"] else None
    return out


def summary_message(msg: dict) -> dict:
    """The per-message fields search_threads shows."""
    h = headers_of(msg.get("payload") or {})
    out = {"id": msg.get("id")}
    for key in ("from", "to", "cc", "date", "subject"):
        if h.get(key):
            out[key] = h[key]
    out["snippet"] = msg.get("snippet", "")
    out["labelIds"] = msg.get("labelIds") or []
    return out
