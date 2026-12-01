"""Pure functions that turn a presentations.get result into a compact outline."""

EMU_PER_POINT = 12700
TEXT_LIMIT = 200

_KINDS = ("image", "table", "line", "video", "sheetsChart", "wordArt", "speakerSpotlight")


def to_points(dim: dict | None) -> float | None:
    """Convert a Slides Dimension ({magnitude, unit}) to points, rounded to 2 places."""
    if not dim:
        return None
    return round(float(dim.get("magnitude", 0.0)) * _unit_factor(dim.get("unit")), 2)


def emu_to_points(emu: float) -> float:
    return round(float(emu) / EMU_PER_POINT, 2)


def _unit_factor(unit: str | None) -> float:
    return 1.0 if unit == "PT" else 1.0 / EMU_PER_POINT


def text_of(text: dict | None) -> str:
    """Concatenate the textRun and autoText content of a Slides TextContent."""
    if not text:
        return ""
    parts = []
    for el in text.get("textElements", []):
        if "textRun" in el:
            parts.append(el["textRun"].get("content", ""))
        elif "autoText" in el:
            parts.append(el["autoText"].get("content", ""))
    return "".join(parts)


def _truncate(s: str, limit: int = TEXT_LIMIT) -> str:
    s = s.rstrip("\n")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def element_kind(el: dict) -> str:
    if "shape" in el:
        return el["shape"].get("shapeType", "shape")
    if "elementGroup" in el:
        return "group"
    for k in _KINDS:
        if k in el:
            return k
    return "unknown"


def element_text(el: dict) -> str:
    if "shape" in el:
        return text_of(el["shape"].get("text"))
    if "table" in el:
        rows = []
        for row in el["table"].get("tableRows", []):
            cells = [text_of(c.get("text")).strip() for c in row.get("tableCells", [])]
            rows.append(" | ".join(cells))
        return "\n".join(rows)
    if "wordArt" in el:
        return el["wordArt"].get("renderedText", "")
    return ""


def element_box(el: dict) -> dict:
    """Position and size in points, with the transform's scale applied to the size."""
    t = el.get("transform") or {}
    tf = _unit_factor(t.get("unit"))
    size = el.get("size") or {}
    sx, sy = t.get("scaleX", 1.0), t.get("scaleY", 1.0)
    box = {"x": round(t.get("translateX", 0.0) * tf, 2), "y": round(t.get("translateY", 0.0) * tf, 2)}
    w, h = size.get("width"), size.get("height")
    box["width"] = round(w.get("magnitude", 0.0) * _unit_factor(w.get("unit")) * sx, 2) if w else None
    box["height"] = round(h.get("magnitude", 0.0) * _unit_factor(h.get("unit")) * sy, 2) if h else None
    return box


def outline_element(el: dict) -> dict:
    out = {"objectId": el.get("objectId"), "kind": element_kind(el)}
    placeholder = (el.get("shape") or {}).get("placeholder")
    if placeholder:
        out["placeholder"] = placeholder.get("type")
    out.update(element_box(el))
    if "table" in el:
        out["rows"] = el["table"].get("rows")
        out["columns"] = el["table"].get("columns")
    text = element_text(el)
    if text.strip():
        out["text"] = _truncate(text)
    if "elementGroup" in el:
        out["children"] = [outline_element(c) for c in el["elementGroup"].get("children", [])]
    return out


def notes_of(slide: dict) -> tuple[str | None, str]:
    """Return (notes body placeholder objectId, speaker notes text) for a slide."""
    notes_page = (slide.get("slideProperties") or {}).get("notesPage") or {}
    notes_id = (notes_page.get("notesProperties") or {}).get("speakerNotesObjectId")
    text = ""
    for el in notes_page.get("pageElements", []):
        if el.get("objectId") == notes_id:
            text = text_of((el.get("shape") or {}).get("text"))
            break
    return notes_id, text.rstrip("\n")


def outline_slide(slide: dict, index: int) -> dict:
    notes_id, notes = notes_of(slide)
    return {
        "objectId": slide.get("objectId"),
        "index": index,
        "layout": (slide.get("slideProperties") or {}).get("layoutObjectId"),
        "elements": [outline_element(el) for el in slide.get("pageElements", [])],
        "notesObjectId": notes_id,
        "notes": notes,
    }


def outline(pres: dict) -> dict:
    """Build the compact outline of a whole presentations.get result."""
    size = pres.get("pageSize") or {}
    return {
        "presentationId": pres.get("presentationId"),
        "title": pres.get("title"),
        "revisionId": pres.get("revisionId"),
        "pageSize": {"width": to_points(size.get("width")), "height": to_points(size.get("height"))},
        "layouts": [
            {"objectId": lay.get("objectId"),
             "displayName": (lay.get("layoutProperties") or {}).get("displayName")}
            for lay in pres.get("layouts", [])
        ],
        "slides": [outline_slide(s, i) for i, s in enumerate(pres.get("slides", []))],
    }
