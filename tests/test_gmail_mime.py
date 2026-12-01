import base64
import email
from email import policy

import pytest

from gworkspace_mcp.context import Context
from gworkspace_mcp.tools import gmail_mime as gm
from gworkspace_mcp.tools import gmail_parse as gp


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def parse_raw(raw: str):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                                    policy=policy.default)


# ---- building ----------------------------------------------------------------------

def test_plain_body_is_text_plain():
    msg = parse_raw(gm.encode(gm.build_message(to=["Bob <bob@x.com>", "c@x.com"], subject="Hi",
                                               body="Hello there")))
    assert msg.get_content_type() == "text/plain"
    assert msg["To"] == "Bob <bob@x.com>, c@x.com"
    assert msg["Subject"] == "Hi"
    assert msg.get_content().strip() == "Hello there"


def test_html_body_makes_alternative_with_text_rendering():
    msg = gm.build_message(to=["a@x.com"], subject="s", html_body="<p>One</p><p>Two <b>bold</b></p>")
    assert msg.get_content_type() == "multipart/alternative"
    plain, html = msg.get_payload()
    assert plain.get_content_type() == "text/plain"
    assert plain.get_content().strip() == "One\n\nTwo bold"
    assert html.get_content_type() == "text/html"


def test_html_body_with_explicit_plain_part():
    msg = gm.build_message(to=["a@x.com"], body="plain version", html_body="<p>html</p>")
    plain, _ = msg.get_payload()
    assert plain.get_content().strip() == "plain version"


def test_attachments_from_path_and_base64(tmp_path, store):
    f = tmp_path / "report.pdf"
    f.write_bytes(b"%PDF-1.4 data")
    atts = gm.load_attachments([{"path": str(f)},
                                {"content_base64": base64.b64encode(b"a,b\n").decode(), "filename": "d.csv"}],
                               Context(store).local_read_path)
    msg = parse_raw(gm.encode(gm.build_message(to=["a@x.com"], body="see attached", attachments=atts)))
    assert msg.get_content_type() == "multipart/mixed"
    parts = list(msg.iter_attachments())
    assert [p.get_filename() for p in parts] == ["report.pdf", "d.csv"]
    assert parts[0].get_content_type() == "application/pdf"
    assert parts[0].get_content() == b"%PDF-1.4 data"
    assert parts[1].get_content_type() == "text/csv"


def test_attachment_path_expands_home(tmp_path, monkeypatch, store):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "n.txt").write_text("hi")
    [att] = gm.load_attachments([{"path": "~/n.txt", "mime_type": "text/plain"}], Context(store).local_read_path)
    assert att.filename == "n.txt" and att.data == b"hi"


def test_inline_image_gets_cid_by_position():
    png = b"\x89PNG\r\n\x1a\nfake"
    atts = gm.load_attachments([
        {"content_base64": base64.b64encode(b"x").decode(), "filename": "a.txt"},
        {"content_base64": base64.b64encode(png).decode(), "filename": "logo.png", "inline": True},
    ])
    msg = parse_raw(gm.encode(gm.build_message(to=["a@x.com"], html_body='<img src="cid:att1">',
                                               attachments=atts)))
    assert msg.get_content_type() == "multipart/mixed"
    alt = msg.get_payload()[0]
    assert alt.get_content_type() == "multipart/alternative"
    related = alt.get_payload()[1]
    assert related.get_content_type() == "multipart/related"
    img = related.get_payload()[1]
    assert img["Content-ID"] == "<att1>"
    assert img.get_content() == png
    assert [p.get_filename() for p in msg.iter_attachments()] == ["a.txt"]


def test_size_cap_rejects_over_25mb():
    big = gm.Attachment("big.bin", "application/octet-stream", b"0" * (gm.MAX_MESSAGE_BYTES + 1))
    with pytest.raises(ValueError, match="Drive link"):
        gm.build_message(to=["a@x.com"], body="x", attachments=[big])


@pytest.mark.parametrize("bad", ["not-an-address", "Bob <bob>", "@x.com"])
def test_bad_address_rejected(bad):
    with pytest.raises(ValueError, match="Not a valid email address"):
        gm.build_message(to=[bad], body="x")


@pytest.mark.parametrize("bad", ["ä@b.com", "Jörg <jörg@x.de>", "a@bücher.de"])
def test_non_ascii_address_rejected(bad):
    with pytest.raises(ValueError, match="non-ASCII"):
        gm.addresses([bad])


def test_non_ascii_display_name_allowed():
    [addr] = gm.addresses(["Jörg Müller <j@x.de>"])
    assert addr.endswith(" <j@x.de>")


def test_bad_attachment_specs(store):
    with pytest.raises(ValueError, match="needs a filename"):
        gm.load_attachments([{"content_base64": "aGk="}])
    with pytest.raises(ValueError, match="No file"):
        gm.load_attachments([{"path": "/no/such/file"}], Context(store).local_read_path)
    with pytest.raises(ValueError, match="local paths are not allowed"):
        gm.load_attachments([{"path": "/no/such/file"}])
    with pytest.raises(ValueError, match="not valid base64"):
        gm.load_attachments([{"content_base64": "!!!", "filename": "x"}])


def test_signature_goes_to_html_and_text():
    msg = gm.build_message(to=["a@x.com"], body="hi", html_body="<p>hi</p>", signature_html="<b>Gabe</b>")
    plain, html = msg.get_payload()
    assert plain.get_content().rstrip().endswith("-- \nGabe")
    assert "<b>Gabe</b>" in html.get_content()
    msg = gm.build_message(to=["a@x.com"], body="hi", signature_html="<b>Gabe</b>")
    assert msg.get_content().rstrip().endswith("Gabe")


def test_threading_headers_and_unicode_subject():
    msg = parse_raw(gm.encode(gm.build_message(to=["a@x.com"], subject="Olá", body="ç",
                                               in_reply_to="<m1@x>", references="<m0@x> <m1@x>")))
    assert msg["Subject"] == "Olá"
    assert msg["In-Reply-To"] == "<m1@x>"
    assert msg["References"] == "<m0@x> <m1@x>"
    assert msg.get_content().strip() == "ç"


# ---- reply and forward helpers -----------------------------------------------------

@pytest.mark.parametrize("subject,expected", [("Hello", "Re: Hello"), ("Re: Hello", "Re: Hello"),
                                              ("RE: Hello", "RE: Hello"), ("", "Re: ")])
def test_reply_subject(subject, expected):
    assert gm.reply_subject(subject) == expected


def test_forward_subject():
    assert gm.forward_subject("Hello") == "Fwd: Hello"
    assert gm.forward_subject("fwd: Hello") == "fwd: Hello"


def test_references_chain():
    assert gm.references_chain("<a@x> <b@x>", "<c@x>") == "<a@x> <b@x> <c@x>"
    assert gm.references_chain(None, "<c@x>") == "<c@x>"
    assert gm.references_chain("<c@x>", "<c@x>") == "<c@x>"


def test_reply_recipients_reply_to_wins():
    h = {"from": "Alice <alice@x.com>", "reply-to": "list@x.com", "to": "me@llc.com"}
    assert gm.reply_recipients(h, {"me@llc.com"}, False) == (["list@x.com"], [])


def test_reply_all_adds_to_and_cc_minus_own():
    h = {"from": "Alice <alice@x.com>", "to": "me@llc.com, Bob <bob@x.com>",
         "cc": "alias@llc.com, carol@x.com, ALICE@x.com"}
    to, cc = gm.reply_recipients(h, {"me@llc.com", "alias@llc.com"}, True)
    assert to == ["Alice <alice@x.com>", "Bob <bob@x.com>"]
    assert cc == ["carol@x.com"]


def test_reply_to_own_sent_message_goes_to_original_to():
    h = {"from": "me@llc.com", "to": "bob@x.com"}
    assert gm.reply_recipients(h, {"me@llc.com"}, False) == (["bob@x.com"], [])


def test_quote_text_and_html():
    q = gm.quote_text("line one\n\nline two", "Mon, 1 Dec 2026", "Alice <a@x.com>")
    assert "On Mon, 1 Dec 2026, Alice <a@x.com> wrote:\n> line one\n>\n> line two" in q
    h = gm.quote_html(None, "a<b", "d", "Alice <a@x.com>")
    assert "<blockquote" in h and "a&lt;b" in h and "Alice &lt;a@x.com&gt;" in h


def test_forward_text_block():
    h = {"from": "Alice <a@x.com>", "date": "Mon, 1 Dec 2026", "subject": "Plans", "to": "me@llc.com"}
    text = gm.forward_text(h, "original body")
    assert ("---------- Forwarded message ---------\nFrom: Alice <a@x.com>\nDate: Mon, 1 Dec 2026\n"
            "Subject: Plans\nTo: me@llc.com\n\noriginal body") in text


# ---- parsing -----------------------------------------------------------------------

def part(mime, data=None, filename="", headers=None, parts=None, attachment_id=None, size=None, part_id="0"):
    body = {}
    if data is not None:
        body["data"] = b64url(data)
        body["size"] = len(data)
    if attachment_id:
        body["attachmentId"] = attachment_id
        body["size"] = size or 0
    hs = [{"name": k, "value": v} for k, v in (headers or {}).items()]
    out = {"partId": part_id, "mimeType": mime, "filename": filename, "headers": hs, "body": body}
    if parts:
        out["parts"] = parts
    return out


def test_walk_nested_multipart_prefers_plain_and_lists_attachments():
    payload = part("multipart/mixed", parts=[
        part("multipart/alternative", parts=[
            part("text/plain", b"plain text", headers={"Content-Type": "text/plain; charset=UTF-8"}),
            part("text/html", b"<p>html text</p>", headers={"Content-Type": "text/html; charset=UTF-8"}),
        ]),
        part("application/pdf", filename="a.pdf", attachment_id="ATT1", size=1234, part_id="1",
             headers={"Content-Disposition": 'attachment; filename="a.pdf"'}),
        part("image/png", filename="logo.png", attachment_id="ATT2", size=10, part_id="2",
             headers={"Content-Disposition": "inline", "Content-ID": "<logo1>"}),
    ])
    parsed = gp.walk(payload)
    assert parsed["text"] == "plain text"
    assert parsed["html"] == "<p>html text</p>"
    assert gp.public_attachments(parsed["attachments"]) == [
        {"attachmentId": "ATT1", "partId": "1", "filename": "a.pdf", "mimeType": "application/pdf", "size": 1234},
        {"attachmentId": "ATT2", "partId": "2", "filename": "logo.png", "mimeType": "image/png", "size": 10},
    ]
    assert parsed["attachments"][1]["_contentId"] == "logo1"


def test_walk_decodes_charset():
    payload = part("text/plain", "café".encode("latin-1"),
                   headers={"Content-Type": 'text/plain; charset="ISO-8859-1"'})
    assert gp.walk(payload)["text"] == "café"


def test_walk_unknown_charset_falls_back_to_utf8():
    payload = part("text/plain", "ok é".encode(), headers={"Content-Type": "text/plain; charset=x-nope"})
    assert gp.walk(payload)["text"] == "ok é"


def test_walk_html_only_becomes_text():
    html = (b"<html><head><style>p{color:red}</style></head><body><p>Hello</p><div>Line<br>break</div>"
            b"<table><tr><td>a</td><td>b</td></tr></table><script>x()</script></body></html>")
    parsed = gp.walk(part("text/html", html))
    assert parsed["text"] == "Hello\n\nLine\nbreak\n\na b"
    assert "color" not in parsed["text"] and "x()" not in parsed["text"]


def test_walk_fetches_large_body_by_attachment_id():
    payload = part("text/plain", attachment_id="BIG", size=5)
    assert gp.walk(payload, fetch=lambda aid: b"large" if aid == "BIG" else b"")["text"] == "large"
    assert gp.walk(payload)["attachments"] == []


def test_render_message_formats():
    msg = {"id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "snippet": "snip",
           "payload": part("text/plain", b"body", headers={"From": "a@x.com", "To": "me@llc.com",
                                                           "Subject": "S", "Date": "D"})}
    meta = gp.render_message(msg, "me@llc.com", "metadata")
    assert meta == {"id": "m1", "threadId": "t1", "viewUrl": "https://mail.google.com/mail/u/me@llc.com/#all/t1",
                    "from": "a@x.com", "to": "me@llc.com", "date": "D", "labelIds": ["INBOX"]}
    minimal = gp.render_message(msg, "me@llc.com", "minimal")
    assert minimal["subject"] == "S" and minimal["snippet"] == "snip" and "body" not in minimal
    plain = gp.render_message(msg, "me@llc.com", "plain_text")
    assert plain["body"] == "body" and plain["attachments"] == [] and "htmlBody" not in plain
    full = gp.render_message(msg, "me@llc.com", "full")
    assert full["htmlBody"] is None
    with pytest.raises(ValueError, match="message_format"):
        gp.render_message(msg, "me@llc.com", "raw")
