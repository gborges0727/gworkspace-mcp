from gworkspace_mcp.tools.slides_outline import element_box, emu_to_points, outline, to_points


def run(text):
    return {"textRun": {"content": text}}


FIXTURE = {
    "presentationId": "PRES1", "title": "Quarterly", "revisionId": "rev-abc",
    "pageSize": {"width": {"magnitude": 9144000, "unit": "EMU"},
                 "height": {"magnitude": 5143500, "unit": "EMU"}},
    "layouts": [
        {"objectId": "L_TITLE", "layoutProperties": {"name": "TITLE", "displayName": "Title slide"}},
        {"objectId": "L_BLANK", "layoutProperties": {"name": "BLANK", "displayName": "Blank"}},
    ],
    "slides": [
        {
            "objectId": "s1",
            "slideProperties": {
                "layoutObjectId": "L_TITLE",
                "notesPage": {
                    "notesProperties": {"speakerNotesObjectId": "s1_notes"},
                    "pageElements": [
                        {"objectId": "s1_thumb", "image": {}},
                        {"objectId": "s1_notes", "shape": {
                            "shapeType": "TEXT_BOX", "placeholder": {"type": "BODY"},
                            "text": {"textElements": [{"paragraphMarker": {}}, run("Say hello\n")]}}},
                    ],
                },
            },
            "pageElements": [
                {"objectId": "s1_title",
                 "size": {"width": {"magnitude": 3000000, "unit": "EMU"},
                          "height": {"magnitude": 1000000, "unit": "EMU"}},
                 "transform": {"scaleX": 1, "scaleY": 1, "translateX": 311700, "translateY": 744575,
                               "unit": "EMU"},
                 "shape": {"shapeType": "TEXT_BOX", "placeholder": {"type": "CENTERED_TITLE"},
                           "text": {"textElements": [{"paragraphMarker": {}}, run("Q3 Review\n")]}}},
                {"objectId": "s1_sub",
                 "size": {"width": {"magnitude": 3000000, "unit": "EMU"},
                          "height": {"magnitude": 500000, "unit": "EMU"}},
                 "transform": {"scaleX": 1, "scaleY": 1, "translateY": 2834125, "unit": "EMU"},
                 "shape": {"shapeType": "TEXT_BOX", "placeholder": {"type": "SUBTITLE", "index": 0},
                           "text": {"textElements": [run("x" * 300)]}}},
            ],
        },
        {
            "objectId": "s2",
            "slideProperties": {"layoutObjectId": "L_BLANK",
                                "notesPage": {"notesProperties": {"speakerNotesObjectId": "s2_notes"},
                                              "pageElements": [{"objectId": "s2_notes", "shape": {}}]}},
            "pageElements": [
                {"objectId": "img1",
                 "size": {"width": {"magnitude": 1270000, "unit": "EMU"},
                          "height": {"magnitude": 635000, "unit": "EMU"}},
                 "transform": {"scaleX": 2.5, "scaleY": 0.5, "translateX": 127000, "translateY": 254000,
                               "unit": "EMU"},
                 "image": {"contentUrl": "https://x"}},
                {"objectId": "tbl1",
                 "size": {"width": {"magnitude": 100, "unit": "PT"}, "height": {"magnitude": 40, "unit": "PT"}},
                 "transform": {"scaleX": 1, "scaleY": 1, "translateX": 10, "translateY": 20, "unit": "PT"},
                 "table": {"rows": 2, "columns": 2, "tableRows": [
                     {"tableCells": [{"text": {"textElements": [run("A\n")]}},
                                     {"text": {"textElements": [run("B\n")]}}]},
                     {"tableCells": [{"text": {"textElements": [run("1\n")]}}, {}]},
                 ]}},
            ],
        },
    ],
}


def test_emu_to_points():
    assert emu_to_points(12700) == 1.0
    assert emu_to_points(914400) == 72.0
    assert to_points({"magnitude": 9144000, "unit": "EMU"}) == 720.0
    assert to_points({"magnitude": 36, "unit": "PT"}) == 36.0
    assert to_points({"unit": "EMU"}) == 0.0
    assert to_points(None) is None


def test_outline_top_level():
    out = outline(FIXTURE)
    assert out["presentationId"] == "PRES1"
    assert out["title"] == "Quarterly"
    assert out["revisionId"] == "rev-abc"
    assert out["pageSize"] == {"width": 720.0, "height": 405.0}
    assert out["layouts"] == [{"objectId": "L_TITLE", "displayName": "Title slide"},
                              {"objectId": "L_BLANK", "displayName": "Blank"}]
    assert [s["index"] for s in out["slides"]] == [0, 1]


def test_title_slide_placeholders_and_notes():
    s1 = outline(FIXTURE)["slides"][0]
    assert s1["objectId"] == "s1" and s1["layout"] == "L_TITLE"
    title, sub = s1["elements"]
    assert title == {"objectId": "s1_title", "kind": "TEXT_BOX", "placeholder": "CENTERED_TITLE",
                     "x": 24.54, "y": 58.63, "width": 236.22, "height": 78.74, "text": "Q3 Review"}
    assert sub["placeholder"] == "SUBTITLE"
    assert sub["x"] == 0.0
    assert len(sub["text"]) == 200
    assert s1["notesObjectId"] == "s1_notes"
    assert s1["notes"] == "Say hello"


def test_image_table_and_scaling():
    s2 = outline(FIXTURE)["slides"][1]
    img, tbl = s2["elements"]
    assert img == {"objectId": "img1", "kind": "image", "x": 10.0, "y": 20.0, "width": 250.0, "height": 25.0}
    assert tbl["kind"] == "table"
    assert (tbl["rows"], tbl["columns"]) == (2, 2)
    assert (tbl["x"], tbl["y"], tbl["width"], tbl["height"]) == (10.0, 20.0, 100.0, 40.0)
    assert tbl["text"] == "A | B\n1 | "
    assert s2["notesObjectId"] == "s2_notes"
    assert s2["notes"] == ""


def test_group_and_missing_transform():
    group = {"objectId": "g1", "elementGroup": {"children": [
        {"objectId": "ln1", "line": {}, "size": {"width": {"magnitude": 12700, "unit": "EMU"}}}]}}
    out = outline({"slides": [{"objectId": "s", "pageElements": [group]}]})
    el = out["slides"][0]["elements"][0]
    assert el["kind"] == "group"
    assert el["children"][0]["kind"] == "line"
    assert el["children"][0]["width"] == 1.0
    assert el["children"][0]["height"] is None
    assert element_box({}) == {"x": 0.0, "y": 0.0, "width": None, "height": None}
    assert out["slides"][0]["notesObjectId"] is None


def _pt(x, y, **extra):
    return {"translateX": x, "translateY": y, "unit": "PT", **extra}


def _box(x, y, w=100, h=50, **extra):
    return {"transform": _pt(x, y, **extra),
            "size": {"width": {"magnitude": w, "unit": "PT"}, "height": {"magnitude": h, "unit": "PT"}}}


def test_group_child_position_is_on_the_page():
    group = {"objectId": "g", "elementGroup": {"children": [{"objectId": "c", "shape": {}, **_box(0, 0)}]},
             "transform": _pt(400, 300)}
    child = outline({"slides": [{"pageElements": [group]}]})["slides"][0]["elements"][0]["children"][0]
    assert (child["x"], child["y"], child["width"], child["height"]) == (400.0, 300.0, 100.0, 50.0)


def test_nested_group_composes_both_offsets():
    inner = {"objectId": "g2", "transform": {"translateX": 10 * 12700, "translateY": 20 * 12700, "unit": "EMU"},
             "elementGroup": {"children": [{"objectId": "c", "shape": {}, **_box(5, 5)}]}}
    outer = {"objectId": "g1", "transform": _pt(400, 300), "elementGroup": {"children": [inner]}}
    el = outline({"slides": [{"pageElements": [outer]}]})["slides"][0]["elements"][0]
    assert (el["children"][0]["x"], el["children"][0]["y"]) == (410.0, 320.0)
    leaf = el["children"][0]["children"][0]
    assert (leaf["x"], leaf["y"]) == (415.0, 325.0)


def test_scaled_group_scales_child_offset_and_size():
    group = {"objectId": "g", "transform": _pt(100, 100, scaleX=2.0, scaleY=0.5),
             "elementGroup": {"children": [{"objectId": "c", "shape": {}, **_box(10, 40, w=30, h=20)}]}}
    child = outline({"slides": [{"pageElements": [group]}]})["slides"][0]["elements"][0]["children"][0]
    assert (child["x"], child["y"], child["width"], child["height"]) == (120.0, 120.0, 60.0, 10.0)


def test_sheared_group_uses_full_affine():
    group = {"objectId": "g", "transform": _pt(0, 0, shearX=0.5, shearY=0.25),
             "elementGroup": {"children": [{"objectId": "c", "shape": {}, **_box(10, 20, scaleX=2.0)}]}}
    child = outline({"slides": [{"pageElements": [group]}]})["slides"][0]["elements"][0]["children"][0]
    # x = 10 + 0.5 * 20, y = 0.25 * 10 + 20; composed scaleX = 1 * 2 + 0.5 * 0 = 2.
    assert (child["x"], child["y"], child["width"]) == (20.0, 22.5, 200.0)
