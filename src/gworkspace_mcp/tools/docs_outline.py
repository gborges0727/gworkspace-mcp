"""Pure functions that walk Docs API JSON (``documents.get``) into compact outlines.

Indexes in the Docs API count UTF-16 code units, so a character outside the
Basic Multilingual Plane (most emoji) takes two index positions. The walkers
here count the same way so the indexes they report match ``batchUpdate``.
"""

PARAGRAPH_TEXT_LIMIT = 200
CELL_TEXT_LIMIT = 80
OBJECT_CHAR = "￼"


def _units(ch: str) -> int:
    return 2 if ord(ch) > 0xFFFF else 1


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def iter_tabs(tabs: list[dict] | None):
    """Yield every tab (child tabs after their parent) in document order."""
    for tab in tabs or []:
        yield tab
        yield from iter_tabs(tab.get("childTabs"))


def list_tabs(doc: dict) -> list[dict]:
    """Return id, title, index and nesting level for every tab in the doc."""
    out = []
    for tab in iter_tabs(doc.get("tabs")):
        props = tab.get("tabProperties", {})
        item = {"tabId": props.get("tabId"), "title": props.get("title"), "index": props.get("index", 0)}
        if props.get("parentTabId"):
            item["parentTabId"] = props["parentTabId"]
            item["nestingLevel"] = props.get("nestingLevel", 0)
        out.append(item)
    return out


def select_body(doc: dict, tab_id: str | None = None) -> tuple[str | None, dict]:
    """Return (tabId, body) for the chosen tab, defaulting to the first tab.

    A doc read without tabs content has a top-level ``body`` and no ``tabs``.
    That body is returned with tabId None when no tab_id is asked for.
    """
    tabs = list(iter_tabs(doc.get("tabs")))
    if not tabs:
        if tab_id:
            raise ValueError("This document response has no tabs; read it with tabs content.")
        return None, doc.get("body", {})
    if tab_id is None:
        tab = tabs[0]
    else:
        tab = next((t for t in tabs if t.get("tabProperties", {}).get("tabId") == tab_id), None)
        if tab is None:
            ids = ", ".join(str(t.get("tabProperties", {}).get("tabId")) for t in tabs)
            raise ValueError(f"No tab with id {tab_id!r}. Tabs in this doc: {ids}.")
    return tab.get("tabProperties", {}).get("tabId"), tab.get("documentTab", {}).get("body", {})


def _element_text(el: dict) -> str:
    """Render one paragraph element, wrapping pending suggestions in [+...] or [-...]."""
    if "textRun" in el:
        run = el["textRun"]
        text = run.get("content", "")
        if run.get("suggestedInsertionIds"):
            return f"[+{text}]"
        if run.get("suggestedDeletionIds"):
            return f"[-{text}]"
        return text
    if "inlineObjectElement" in el:
        return "[image]"
    if "footnoteReference" in el:
        return f"[^{el['footnoteReference'].get('footnoteNumber', '')}]"
    if "pageBreak" in el:
        return "[page break]"
    if "horizontalRule" in el:
        return "[rule]"
    if "person" in el:
        return el["person"].get("personProperties", {}).get("name") or "[person]"
    if "richLink" in el:
        return el["richLink"].get("richLinkProperties", {}).get("title") or "[link]"
    if "equation" in el:
        return "[equation]"
    return ""


def paragraph_text(paragraph: dict) -> str:
    """Return a paragraph's text with suggestion markers, without the final newline."""
    text = "".join(_element_text(e) for e in paragraph.get("elements", []))
    if text.endswith("\n]"):
        return text[:-2] + "]"
    return text[:-1] if text.endswith("\n") else text


def _content_text(content: list[dict]) -> str:
    parts = []
    for el in content:
        if "paragraph" in el:
            parts.append(paragraph_text(el["paragraph"]))
        elif "table" in el:
            parts.append("[table]")
    return "\n".join(parts)


def heading_level(style_type: str | None) -> int | None:
    if style_type and style_type.startswith("HEADING_"):
        return int(style_type.rsplit("_", 1)[1])
    return None


def describe_element(el: dict) -> dict:
    """Return the compact outline entry for one structural element."""
    item = {"startIndex": el.get("startIndex", 0), "endIndex": el.get("endIndex")}
    if "paragraph" in el:
        para = el["paragraph"]
        style = para.get("paragraphStyle", {}).get("namedStyleType")
        item = {"kind": "paragraph", **item}
        if style and style != "NORMAL_TEXT":
            item["namedStyleType"] = style
            level = heading_level(style)
            if level:
                item["headingLevel"] = level
        if "bullet" in para:
            item["bulletNestingLevel"] = para["bullet"].get("nestingLevel", 0)
            item["listId"] = para["bullet"].get("listId")
        item["text"] = _truncate(paragraph_text(para), PARAGRAPH_TEXT_LIMIT)
    elif "table" in el:
        table = el["table"]
        cells = []
        for r, row in enumerate(table.get("tableRows", [])):
            for c, cell in enumerate(row.get("tableCells", [])):
                cells.append({"row": r, "column": c, "startIndex": cell.get("startIndex"),
                              "endIndex": cell.get("endIndex"),
                              "text": _truncate(_content_text(cell.get("content", [])), CELL_TEXT_LIMIT)})
        item = {"kind": "table", **item, "rows": table.get("rows"), "columns": table.get("columns"),
                "cells": cells}
    elif "sectionBreak" in el:
        item = {"kind": "section_break", **item}
    elif "tableOfContents" in el:
        text = _content_text(el["tableOfContents"].get("content", []))
        item = {"kind": "table_of_contents", **item, "text": _truncate(text, PARAGRAPH_TEXT_LIMIT)}
    else:
        item = {"kind": "other", **item}
    return item


def outline(doc: dict, tab_id: str | None = None) -> dict:
    """Return documentId, revisionId, the tab list and an outline of one tab's body."""
    chosen, body = select_body(doc, tab_id)
    return {
        "documentId": doc.get("documentId"),
        "revisionId": doc.get("revisionId"),
        "title": doc.get("title"),
        "tabs": list_tabs(doc),
        "tabId": chosen,
        "elements": [describe_element(el) for el in body.get("content", [])],
    }


def _walk_runs(content: list[dict]):
    """Yield (startIndex, content, textRun or None) for every paragraph element, tables included."""
    for el in content:
        if "paragraph" in el:
            for pe in el["paragraph"].get("elements", []):
                start = pe.get("startIndex", 0)
                if "textRun" in pe:
                    yield start, pe["textRun"].get("content", ""), pe["textRun"]
                else:
                    width = (pe.get("endIndex", start + 1) - start) or 1
                    yield start, OBJECT_CHAR * width, None
        elif "table" in el:
            for row in el["table"].get("tableRows", []):
                for cell in row.get("tableCells", []):
                    yield from _walk_runs(cell.get("content", []))
        elif "tableOfContents" in el:
            yield from _walk_runs(el["tableOfContents"].get("content", []))


def _run_state(run: dict | None) -> dict:
    run = run or {}
    style = run.get("textStyle", {})
    link = style.get("link") or {}
    return {
        "bold": bool(style.get("bold")),
        "italic": bool(style.get("italic")),
        "link": link.get("url") or link or None,
        "suggestion": "insertion" if run.get("suggestedInsertionIds")
        else "deletion" if run.get("suggestedDeletionIds") else None,
    }


def find_text(doc: dict, needle: str, tab_id: str | None = None) -> dict:
    """Return every occurrence of `needle` in one tab's body with absolute indexes.

    The search is case-sensitive and can span text runs. Each match reports the
    bold, italic and link state of the runs it covers ("mixed" when they differ)
    and whether any of it sits in a suggested insertion or deletion.
    """
    if not needle:
        raise ValueError("find must not be empty.")
    chosen, body = select_body(doc, tab_id)
    chars: list[str] = []
    index: list[int] = []
    runs: list[int] = []
    run_states: list[dict] = []
    prev_end = None
    for start, text, run in _walk_runs(body.get("content", [])):
        if prev_end is not None and start != prev_end:
            # A table or cell boundary sits between these runs; break matches there.
            chars.append("\x00")
            index.append(prev_end)
            runs.append(-1)
        run_states.append(_run_state(run))
        pos = start
        for ch in text:
            chars.append(ch)
            index.append(pos)
            runs.append(len(run_states) - 1)
            pos += _units(ch)
        prev_end = pos
    haystack = "".join(chars)
    matches = []
    i = haystack.find(needle)
    while i != -1:
        last = i + len(needle) - 1
        covered = [run_states[r] for r in dict.fromkeys(runs[i : last + 1]) if r >= 0]
        match = {"startIndex": index[i], "endIndex": index[last] + _units(haystack[last])}
        for key in ("bold", "italic", "link"):
            values = {repr(s[key]) for s in covered}
            match[key] = covered[0][key] if len(values) == 1 else "mixed"
        kinds = {s["suggestion"] for s in covered if s["suggestion"]}
        match["inSuggestion"] = bool(kinds)
        if kinds:
            match["suggestion"] = kinds.pop() if len(kinds) == 1 else "mixed"
        matches.append(match)
        i = haystack.find(needle, i + 1)
    return {"documentId": doc.get("documentId"), "revisionId": doc.get("revisionId"),
            "tabs": list_tabs(doc), "tabId": chosen, "find": needle, "count": len(matches),
            "matches": matches}
