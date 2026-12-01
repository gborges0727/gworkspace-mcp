import io

from googleapiclient.http import HttpMockSequence, HttpRequest

from gworkspace_mcp.tools import drive_content as dc


def media_request(body: bytes) -> HttpRequest:
    http = HttpMockSequence([({"status": "200", "content-range": f"0-{len(body) - 1}/{len(body)}"}, body)])
    return HttpRequest(http, lambda resp, content: content, "https://example.com/file?alt=media")


def test_download_to_memory():
    assert dc.download(media_request(b"hello")) == b"hello"


def test_download_to_file_handle():
    fh = io.BytesIO()
    assert dc.download(media_request(b"bytes"), fh) is None
    assert fh.getvalue() == b"bytes"
