"""Build outgoing Gmail messages and turn HTML into readable text. Pure functions, no Google calls."""

import base64
import html
import mimetypes
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, parseaddr
from html.parser import HTMLParser
from pathlib import Path

MAX_MESSAGE_BYTES = 25 * 1024 * 1024
TOO_BIG = ("Attachments total {size} bytes, over Gmail's 25 MB limit. Upload the files to "
           "Google Drive and put a Drive link in the message instead.")


# ---- HTML to text ----------------------------------------------------------------

_BLOCK_TAGS = {"p", "div", "tr", "li", "ul", "ol", "table", "h1", "h2", "h3", "h4", "h5", "h6",
               "blockquote", "pre", "hr", "section", "article", "header", "footer"}
_DROP_TAGS = {"script", "style", "head", "title"}


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.drop = 0
        self.pre = 0
        self.links: list[str | None] = []

    def handle_starttag(self, tag, attrs):
        if tag in _DROP_TAGS:
            self.drop += 1
            return
        if tag == "br":
            self.out.append("\n")
        elif tag in _BLOCK_TAGS:
            self.out.append("\n")
            if tag == "li":
                self.out.append("- ")
            if tag == "pre":
                self.pre += 1
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "a":
            self.links.append(dict(attrs).get("href"))
            self.out.append("\x00")  # marks where the link text starts

    def handle_startendtag(self, tag, attrs):
        if tag == "br" or tag == "hr":
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _DROP_TAGS:
            self.drop = max(0, self.drop - 1)
            return
        if tag in _BLOCK_TAGS:
            if tag != "li":
                self.out.append("\n")
            if tag == "pre":
                self.pre = max(0, self.pre - 1)
        elif tag == "a" and self.links:
            href = self.links.pop()
            # find the text since the start marker
            joined = "".join(self.out)
            start = joined.rfind("\x00")
            text = joined[start + 1:] if start >= 0 else ""
            if start >= 0:
                self.out = [joined[:start], text]
            if href and href.startswith(("http://", "https://")) and href.strip() != text.strip():
                self.out.append(f" ({href})")

    def handle_data(self, data):
        if self.drop:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
        self.out.append(data)


def html_to_text(markup: str) -> str:
    """Render HTML as readable plain text, keeping line breaks for block tags and <br>."""
    parser = _TextParser()
    parser.feed(markup or "")
    parser.close()
    text = "".join(parser.out).replace("\x00", "").replace("\xa0", " ")
    lines = [line.strip() for line in text.split("\n")]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def text_to_html(text: str) -> str:
    """Escape plain text for inclusion in an HTML body, keeping line breaks."""
    return html.escape(text or "").replace("\n", "<br>\n")


# ---- addresses -------------------------------------------------------------------

def addresses(values) -> list[str]:
    """Split, validate and normalize a list of recipient strings.

    Each entry may be `a@b.com`, `Name <a@b.com>`, or several of those separated by commas.
    Raises ValueError for an address without '@' or with non-ASCII characters.
    """
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    out = []
    for name, addr in getaddresses([str(v) for v in values]):
        if not addr and not name:
            continue
        if "@" not in addr or addr.startswith("@") or addr.endswith("@") or " " in addr:
            raise ValueError(f"Not a valid email address: {formataddr((name, addr)) or addr!r}.")
        if not addr.isascii():
            raise ValueError(f"Not a valid email address: {addr!r} has non-ASCII characters. "
                             "Gmail cannot send to it here. Write the domain in its ASCII "
                             "(xn--) form, or ask the user for another address.")
        out.append(formataddr((name, addr)) if name else addr)
    return out


def address_email(value: str) -> str:
    """Return the bare lowercased address from `Name <a@b>` or `a@b`."""
    return parseaddr(value)[1].strip().lower()


# ---- attachments -----------------------------------------------------------------

@dataclass
class Attachment:
    filename: str
    mime_type: str
    data: bytes
    inline: bool = False
    content_id: str | None = None  # without angle brackets


def _guess_type(filename: str) -> str:
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def load_attachments(specs: list[dict] | None, read_path=None) -> list[Attachment]:
    """Turn attachment dicts into Attachment objects.

    Each dict is {"path": local path} or {"content_base64": ..., "filename": ...}, plus
    optional "filename", "mime_type" and "inline". Inline attachments get the
    Content-ID att<N>, where N is the dict's 0-based position in the list.
    `read_path` checks a "path" and returns the Path to read, raising ValueError for a
    path tools may not read (the tools pass ctx.local_read_path). Without it, any
    "path" is refused.
    """
    out = []
    for n, spec in enumerate(specs or []):
        if not isinstance(spec, dict):
            raise ValueError(f"Attachment {n} must be an object with 'path' or 'content_base64'.")
        if spec.get("path"):
            if read_path is None:
                raise ValueError(f"Attachment {n}: local paths are not allowed here.")
            try:
                path = Path(read_path(str(spec["path"])))
            except ValueError as e:
                raise ValueError(f"Attachment {n}: {e}") from None
            data = path.read_bytes()
            filename = spec.get("filename") or Path(str(spec["path"])).name
        elif spec.get("content_base64") is not None:
            filename = spec.get("filename")
            if not filename:
                raise ValueError(f"Attachment {n}: content_base64 needs a filename.")
            raw = re.sub(r"\s+", "", str(spec["content_base64"]))
            raw = raw.replace("-", "+").replace("_", "/")
            try:
                data = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
            except ValueError:
                raise ValueError(f"Attachment {n}: content_base64 is not valid base64.") from None
        else:
            raise ValueError(f"Attachment {n} needs 'path' or 'content_base64'.")
        inline = bool(spec.get("inline"))
        out.append(Attachment(filename=filename, mime_type=spec.get("mime_type") or _guess_type(filename),
                              data=data, inline=inline, content_id=f"att{n}" if inline else None))
    return out


def check_size(attachments: list[Attachment]) -> int:
    total = sum(len(a.data) for a in attachments)
    if total > MAX_MESSAGE_BYTES:
        raise ValueError(TOO_BIG.format(size=total))
    return total


# ---- building --------------------------------------------------------------------

def build_message(*, to=None, cc=None, bcc=None, subject: str = "", body: str | None = None,
                  html_body: str | None = None, attachments: list[Attachment] | None = None,
                  sender: str | None = None, signature_html: str | None = None,
                  in_reply_to: str | None = None, references: str | None = None,
                  text_suffix: str = "", html_suffix: str = "") -> EmailMessage:
    """Build an EmailMessage.

    Plain body only gives text/plain. `html_body` gives multipart/alternative with `body`
    (or a text rendering of the HTML) as the plain part. Attachments wrap it in
    multipart/mixed; inline attachments sit with the HTML in multipart/related.
    `signature_html` is appended to the HTML, or as text to the plain body. The
    suffixes (a quoted original, say) go after the signature.
    """
    attachments = attachments or []
    check_size(attachments)
    msg = EmailMessage()
    if sender:
        msg["From"] = sender
    for name, value in (("To", to), ("Cc", cc), ("Bcc", bcc)):
        if value:
            msg[name] = ", ".join(addresses(value))
    msg["Subject"] = subject or ""
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references

    plain = body if body is not None else (html_to_text(html_body) if html_body else "")
    if signature_html:
        sig_text = html_to_text(signature_html)
        if sig_text:
            plain = (plain.rstrip("\n") + "\n\n-- \n" + sig_text) if plain else sig_text
    plain += text_suffix
    if not plain.endswith("\n"):
        plain += "\n"
    msg.set_content(plain)

    inline = [a for a in attachments if a.inline]
    files = [a for a in attachments if not a.inline]
    if html_body is not None:
        markup = html_body
        if signature_html:
            markup += '<br><br><div class="gmail_signature">' + signature_html + "</div>"
        markup += html_suffix
        msg.add_alternative(markup, subtype="html")
        html_part = msg.get_payload()[1]
        for a in inline:
            maintype, _, subtype = a.mime_type.partition("/")
            html_part.add_related(a.data, maintype=maintype, subtype=subtype or "octet-stream",
                                  cid=f"<{a.content_id}>", filename=a.filename, disposition="inline")
    else:
        files = attachments  # no HTML to show inline images in, so attach them all
    for a in files:
        maintype, _, subtype = a.mime_type.partition("/")
        kwargs = {"cid": f"<{a.content_id}>", "disposition": "inline"} if a.inline and a.content_id else {}
        msg.add_attachment(a.data, maintype=maintype, subtype=subtype or "octet-stream",
                           filename=a.filename, **kwargs)
    return msg


def encode(msg: EmailMessage) -> str:
    """Return the base64url `raw` value the Gmail API expects."""
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


# ---- replies and forwards ----------------------------------------------------------

def reply_subject(subject: str) -> str:
    subject = subject or ""
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def forward_subject(subject: str) -> str:
    subject = subject or ""
    return subject if subject.lower().startswith(("fwd:", "fw:")) else f"Fwd: {subject}"


def references_chain(original_references: str | None, original_message_id: str | None) -> str:
    parts = (original_references or "").split()
    if original_message_id and original_message_id not in parts:
        parts.append(original_message_id)
    return " ".join(parts)


def reply_recipients(headers: dict, own: set[str], reply_all: bool) -> tuple[list[str], list[str]]:
    """Work out (to, cc) for a reply from the original's headers.

    `headers` maps lowercased header names to values. `own` holds the account's
    addresses, lowercased. A reply goes to Reply-To or else From. When the original
    came from one of the account's own addresses, the reply goes to its To instead,
    as Gmail does. reply_all adds the original To and Cc, minus own addresses.
    """
    sender = headers.get("reply-to") or headers.get("from") or ""
    orig_to = addresses_lenient(headers.get("to"))
    orig_cc = addresses_lenient(headers.get("cc"))
    if address_email(headers.get("from") or "") in own:
        to = orig_to
    else:
        to = addresses_lenient(sender)
    cc = []
    if reply_all:
        to = to + orig_to
        cc = orig_cc
    seen: set[str] = set()

    def keep(values):
        out = []
        for v in values:
            e = address_email(v)
            if e and e not in seen and e not in own:
                seen.add(e)
                out.append(v)
        return out

    to = keep(to)
    cc = keep(cc)
    if not to and not cc:
        # Replying to a message only you were on: send it back to yourself.
        to = addresses_lenient(sender) or orig_to
    return to, cc


def addresses_lenient(value: str | None) -> list[str]:
    """Split a header value into addresses, skipping entries without '@'."""
    if not value:
        return []
    out = []
    for name, addr in getaddresses([value]):
        if "@" in addr:
            out.append(formataddr((name, addr)) if name else addr)
    return out


def quote_text(text: str, date: str, sender: str) -> str:
    lines = (text or "").rstrip("\n").split("\n")
    quoted = "\n".join("> " + line if line else ">" for line in lines)
    return f"\n\nOn {date}, {sender} wrote:\n{quoted}\n"


def quote_html(original_html: str | None, original_text: str, date: str, sender: str) -> str:
    inner = original_html if original_html else text_to_html(original_text)
    return ('<br><div class="gmail_quote"><div>On ' + html.escape(date) + ", " + html.escape(sender)
            + ' wrote:<br></div><blockquote class="gmail_quote" style="margin:0 0 0 .8ex;'
            'border-left:1px #ccc solid;padding-left:1ex">' + inner + "</blockquote></div>")


def forward_header(headers: dict) -> list[tuple[str, str]]:
    rows = [("From", headers.get("from", "")), ("Date", headers.get("date", "")),
            ("Subject", headers.get("subject", "")), ("To", headers.get("to", ""))]
    if headers.get("cc"):
        rows.append(("Cc", headers["cc"]))
    return rows


def forward_text(headers: dict, original_text: str) -> str:
    block = "\n".join(f"{k}: {v}" for k, v in forward_header(headers))
    return f"\n\n---------- Forwarded message ---------\n{block}\n\n{original_text or ''}"


def forward_html(headers: dict, original_html: str | None, original_text: str) -> str:
    block = "<br>".join(f"{k}: {html.escape(v)}" for k, v in forward_header(headers))
    inner = original_html if original_html else text_to_html(original_text)
    return ('<br><br><div class="gmail_quote">---------- Forwarded message ---------<br>'
            + block + "<br><br>" + inner + "</div>")
