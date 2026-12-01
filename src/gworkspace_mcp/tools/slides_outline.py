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


IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)


def affine(t: dict | None) -> tuple[float, float, float, float, float, float]:
    """Return a Slides AffineTransform as (scaleX, shearX, translateX, shearY, scaleY, translateY).

    The translations are converted to points. A missing transform is the identity.
    """
    t = t or {}
    tf = _unit_factor(t.get("unit"))
    return (float(t.get("scaleX", 1.0)), float(t.get("shearX", 0.0)), float(t.get("translateX", 0.0)) * tf,
            float(t.get("shearY", 0.0)), float(t.get("scaleY", 1.0)), float(t.get("translateY", 0.0)) * tf)


def compose(parent: tuple, child: tuple) -> tuple:
    """Return the transform that applies child first and then parent (the matrix product parent x child).

    A page element inside a group has a transform relative to the group, so its
    transform on the page is compose(group's page transform, its own transform).
    """
    a, b, c, d, e, f = parent
    sx, shx, tx, shy, sy, ty = child
    return (a * sx + b * shy, a * shx + b * sy, a * tx + b * ty + c,
            d * sx + e * shy, d * shx + e * sy, d * tx + e * ty + f)


def page_transform(el: dict, parent: tuple = IDENTITY) -> tuple:
    """Return the element's transform on the page, given its parent group's page transform."""
    return compose(parent, affine(el.get("transform")))


def element_box(el: dict, parent: tuple = IDENTITY) -> dict:
    """Position and size in points on the page, with the composed transform's scale applied to the size.

    parent is the page transform of the group that holds el (from page_transform),
    or the identity for an element placed directly on the slide.
    """
    sx, _, tx, _, sy, ty = page_transform(el, parent)
    size = el.get("size") or {}
    box = {"x": round(tx, 2), "y": round(ty, 2)}
    w, h = size.get("width"), size.get("height")
    box["width"] = round(w.get("magnitude", 0.0) * _unit_factor(w.get("unit")) * sx, 2) if w else None
    box["height"] = round(h.get("magnitude", 0.0) * _unit_factor(h.get("unit")) * sy, 2) if h else None
    return box


def outline_element(el: dict, parent: tuple = IDENTITY) -> dict:
    out = {"objectId": el.get("objectId"), "kind": element_kind(el)}
    placeholder = (el.get("shape") or {}).get("placeholder")
    if placeholder:
        out["placeholder"] = placeholder.get("type")
    out.update(element_box(el, parent))
    if "table" in el:
        out["rows"] = el["table"].get("rows")
        out["columns"] = el["table"].get("columns")
    text = element_text(el)
    if text.strip():
        out["text"] = _truncate(text)
    if "elementGroup" in el:
        own = page_transform(el, parent)
        out["children"] = [outline_element(c, own) for c in el["elementGroup"].get("children", [])]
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
