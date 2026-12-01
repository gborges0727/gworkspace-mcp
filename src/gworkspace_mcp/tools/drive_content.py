"""Download Drive file bytes and turn them into readable text.

The parsing libraries (pypdf, python-docx, openpyxl, python-pptx) are imported
inside the functions that use them so the server starts fast.
"""

import csv
import io
import mimetypes

from googleapiclient.http import MediaIoBaseDownload

GOOGLE = "application/vnd.google-apps."
DOC_MIME = GOOGLE + "document"
SHEET_MIME = GOOGLE + "spreadsheet"
SLIDES_MIME = GOOGLE + "presentation"
FOLDER_MIME = GOOGLE + "folder"
DRAWING_MIME = GOOGLE + "drawing"
SHORTCUT_MIME = GOOGLE + "shortcut"
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

IMAGE_FORMATS = {"image/png": "png", "image/jpeg": "jpeg", "image/jpg": "jpeg",
                 "image/gif": "gif", "image/webp": "webp"}
TEXT_APPLICATION_TYPES = {"application/json", "application/xml", "application/javascript",
                          "application/x-yaml", "application/yaml", "application/x-sh",
                          "application/sql", "application/x-ndjson"}
EXTENSION_TYPES = {".md": "text/markdown", ".markdown": "text/markdown", ".csv": "text/csv",
                   ".txt": "text/plain", ".json": "application/json", ".pdf": PDF_MIME,
                   ".docx": DOCX_MIME, ".xlsx": XLSX_MIME, ".pptx": PPTX_MIME,
                   ".html": "text/html", ".htm": "text/html", ".yaml": "application/yaml",
                   ".yml": "application/yaml", ".png": "image/png", ".jpg": "image/jpeg",
                   ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def guess_mime(name: str) -> str | None:
    """Guess a mime type from a file name, knowing Markdown and Office types on every OS."""
    lower = name.lower()
    for ext, mime in EXTENSION_TYPES.items():
        if lower.endswith(ext):
            return mime
    return mimetypes.guess_type(name)[0]


def effective_mime(mime: str, name: str) -> str:
    """Return the stored mime type, or a guess from the name when Drive says octet-stream."""
    if mime in ("", "application/octet-stream", "binary/octet-stream"):
        return guess_mime(name) or mime
    return mime


def is_text_mime(mime: str) -> bool:
    return (mime.startswith("text/") or mime in TEXT_APPLICATION_TYPES
            or mime.endswith("+json") or mime.endswith("+xml"))


def download(request, fh=None) -> bytes | None:
    """Run a media download request with MediaIoBaseDownload.

    Writes into `fh` when given and returns None. Otherwise returns the bytes.
    """
    target = fh if fh is not None else io.BytesIO()
    downloader = MediaIoBaseDownload(target, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return None if fh is not None else target.getvalue()


def rows_to_csv(rows) -> str:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue()


def _trim_rows(rows) -> list[list]:
    """Drop trailing empty cells in each row and trailing empty rows."""
    trimmed = []
    for row in rows:
        cells = ["" if v is None else v for v in row]
        while cells and cells[-1] == "":
            cells.pop()
        trimmed.append(cells)
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    return trimmed


def render_tabs(tabs: list[tuple[str, list[list]]]) -> str:
    """Render (tab name, rows) pairs as a `## name` heading followed by CSV."""
    parts = []
    for title, rows in tabs:
        body = rows_to_csv(_trim_rows(rows)).rstrip("\n")
        parts.append(f"## {title}\n\n{body or '(empty)'}")
    return "\n\n".join(parts)


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for number, page in enumerate(reader.pages, 1):
        pages.append(f"--- Page {number} ---\n{(page.extract_text() or '').strip()}")
    return "\n\n".join(pages)


def _table_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [[c.replace("\n", " ").replace("|", "\\|") for c in r] + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def docx_text(data: bytes) -> str:
    from docx import Document
    from docx.table import Table

    doc = Document(io.BytesIO(data))
    blocks = []
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            blocks.append(_table_markdown([[cell.text for cell in row.cells] for row in item.rows]))
            continue
        text = item.text.strip()
        if not text:
            continue
        style = (item.style.name if item.style is not None else "") or ""
        if style.startswith("Heading ") and style[8:].isdigit():
            text = "#" * min(int(style[8:]), 6) + " " + text
        elif style == "Title":
            text = "# " + text
        blocks.append(text)
    return "\n\n".join(blocks)


def xlsx_text(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return render_tabs([(ws.title, list(ws.iter_rows(values_only=True))) for ws in wb.worksheets])
    finally:
        wb.close()


def pptx_text(data: bytes) -> str:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    slides = []
    for number, slide in enumerate(prs.slides, 1):
        lines = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                lines.append(shape.text_frame.text.strip())
            elif getattr(shape, "has_table", False):
                lines.append(_table_markdown([[c.text for c in row.cells] for row in shape.table.rows]))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append(f"Speaker notes: {notes}")
        slides.append(f"## Slide {number}\n\n" + ("\n\n".join(lines) or "(no text)"))
    return "\n\n".join(slides)


def unsupported(mime: str) -> ValueError:
    return ValueError(f"read_file_content cannot render files of type {mime} as text. "
                      "Use download_file_content to get the raw bytes instead.")


def extract_text(mime: str, data: bytes) -> str:
    """Turn the bytes of a non-Google file into text, or raise ValueError when unsupported."""
    if mime == PDF_MIME:
        return pdf_text(data)
    if mime == DOCX_MIME:
        return docx_text(data)
    if mime == XLSX_MIME:
        return xlsx_text(data)
    if mime == PPTX_MIME:
        return pptx_text(data)
    if is_text_mime(mime):
        return data.decode("utf-8", errors="replace")
    raise unsupported(mime)
