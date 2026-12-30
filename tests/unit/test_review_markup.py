"""
このテストが守るもの: 差分DXFへのレビュー書き込み（model/review_markup.py）の読み書き・作成者の記録・座標の行き来。
合成DXF（ezdxf.new()）だけで検証する（実データ不要）。
"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ezdxf
import pytest
from ezdxf import recover

from model import review_markup as rm
from model.dxf_preview import PAPER_LAYOUT_NAME, render_layers_svg

SPACES = [None, PAPER_LAYOUT_NAME]


def _diff_dxf():
    """差分DXF風（5レイヤーのうち2つ＋ペーパースペース）のバイト列。"""
    doc = ezdxf.new("R2018")
    for name in ("ADDED", "UNCHANGED"):
        doc.layers.add(name)
    doc.modelspace().add_line((0, 0), (200, 100), dxfattribs={"layer": "ADDED"})
    doc.modelspace().add_line((0, 100), (200, 0), dxfattribs={"layer": "UNCHANGED"})
    paper = doc.layouts.new(PAPER_LAYOUT_NAME)
    paper.add_line((0, 0), (420, 297), dxfattribs={"layer": "UNCHANGED"})
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _item(kind, item_id, **extra):
    """DXF 座標の項目（作成者などは merge_items と同じ形で持たせる）。"""
    points = {"rect": [[10, 10], [50, 30]], "cloud": [[60, 10], [100, 40]], "ellipse": [[10, 50], [20, 90]],
              "arrow": [[100, 80], [130, 60]], "pen": [[0, 0], [5, 5], [10, 0]], "text": [[150, 90]]}[kind]
    item = {"id": item_id, "type": kind, "color": "orange", "size": 5.0, "pts": points,
            "text": "端子番号を確認 {A} \\ 90^ ①㎜\n2行目" if kind == "text" else "", "status": "open",
            "author": "検図者", "created": "2026-12-30 10:00"}
    item.update(extra)
    return item


ALL_ITEMS = [_item(kind, f"id{i}") for i, kind in enumerate(rm.TYPES)]


def _flat(points):
    return [v for p in points for v in p]


def _doc(data):
    return recover.read(io.BytesIO(data))[0]


def _layout(doc, space):
    return doc.modelspace() if space is None else doc.layouts.get(space)


def _others(doc):
    """REVIEW 以外の図形の中身（ハンドル・型・属性）。"""
    return sorted((layout.name, e.dxf.handle, e.dxftype(), repr(sorted((k, str(v)) for k, v in e.dxfattribs().items())))
                  for layout in doc.layouts for e in layout if e.dxf.layer != rm.REVIEW_LAYER)


@pytest.mark.parametrize("space", SPACES)
def test_all_six_kinds_survive_a_round_trip_and_leave_the_drawing_untouched(space):
    """6種類を書いて読み戻すと項目が一致し、元の図形は変わらず、監査エラーが無く、2回書いても増えない。"""
    source = _diff_dxf()
    saved = rm.write_reviews(source, {space: ALL_ITEMS})
    doc = _doc(saved)
    assert _others(doc) == _others(_doc(source))
    assert not doc.audit().errors
    data = rm.read_reviews(saved)
    assert data.foreign == 0
    assert set(data.spaces) == {space}
    back = {item["id"]: item for item in data.spaces[space]}
    for item in ALL_ITEMS:
        got = back[item["id"]]
        assert (got["type"], got["color"], got["text"], got["status"], got["author"], got["created"]) == (
            item["type"], item["color"], item["text"], "open", "検図者", "2026-12-30 10:00")
        assert _flat(got["pts"]) == pytest.approx(_flat(item["pts"]))
    twice = rm.write_reviews(saved, {space: data.spaces[space]})
    assert len([e for e in _layout(_doc(twice), space) if e.dxf.layer == rm.REVIEW_LAYER]) == len(ALL_ITEMS)


def test_entities_have_color_weight_layer_and_readable_text():
    """色は ACI、太さは 0.5mm、文字は改行・波括弧・バックスラッシュを含めて書いた通りに表示され、背景塗りが付く。"""
    doc = _doc(rm.write_reviews(_diff_dxf(), {None: ALL_ITEMS}))
    entities = [e for e in doc.modelspace() if e.dxf.layer == rm.REVIEW_LAYER]
    assert {e.dxf.color for e in entities} == {30}
    assert {e.dxf.lineweight for e in entities} == {rm.LINEWEIGHT}
    text = next(e for e in entities if e.dxftype() == "MTEXT")
    assert text.plain_text() == ALL_ITEMS[-1]["text"]
    assert text.dxf.bg_fill


@pytest.mark.parametrize("color, aci", [("red", 1), ("orange", 30), ("yellow", 2), ("green", 3)])
def test_four_colors_and_done_status_is_faded(color, aci):
    """4色の ACI と、対応済み（色は変えず薄くする）。未対応は薄くしない。"""
    items = [_item("rect", "a", color=color), _item("rect", "b", color=color, status="done")]
    saved = rm.write_reviews(_diff_dxf(), {None: items})
    entities = [e for e in _doc(saved).modelspace() if e.dxf.layer == rm.REVIEW_LAYER]
    assert [e.dxf.color for e in entities] == [aci, aci]
    assert [round(e.transparency, 2) for e in entities] == [0.0, rm.DONE_TRANSPARENCY]
    assert [i["status"] for i in rm.read_reviews(saved).spaces[None]] == ["open", "done"]


def test_nothing_to_write_returns_the_very_same_bytes():
    """書き込みが無く、元にも無いときは、元のバイト列そのもの（REVIEW レイヤーも作らない）。"""
    source = _diff_dxf()
    assert rm.write_reviews(source, {}) is source
    assert rm.write_reviews(source, {None: []}) is source
    assert rm.read_reviews(source).spaces == {}


def test_deleting_all_removes_entities_and_spaces_not_given_are_kept():
    """空の一覧はその空間を消す。指定しない空間の書き込みは残る。"""
    saved = rm.write_reviews(_diff_dxf(), {None: [_item("rect", "m")], PAPER_LAYOUT_NAME: [_item("rect", "p")]})
    after = rm.read_reviews(rm.write_reviews(saved, {None: []}))
    assert set(after.spaces) == {PAPER_LAYOUT_NAME}
    assert [i["id"] for i in after.spaces[PAPER_LAYOUT_NAME]] == ["p"]


def test_shapes_added_in_cad_are_reported_and_never_deleted():
    """REVIEW に CAD で足された図形（XDATA なし）は数え、書き直しても消さない。"""
    doc = _doc(rm.write_reviews(_diff_dxf(), {None: [_item("rect", "a")]}))
    doc.modelspace().add_circle((1, 1), 1, dxfattribs={"layer": rm.REVIEW_LAYER})
    buf = io.StringIO()
    doc.write(buf)
    edited = buf.getvalue().encode("utf-8")
    data = rm.read_reviews(edited)
    assert data.foreign == 1 and [i["id"] for i in data.spaces[None]] == ["a"]
    saved = rm.write_reviews(edited, {None: []})
    assert [e.dxftype() for e in _doc(saved).modelspace() if e.dxf.layer == rm.REVIEW_LAYER] == ["CIRCLE"]


def test_shapes_moved_and_copied_in_cad():
    """CAD で動かした分は座標に反映し、CAD で複製した書き込みは別の ID にする。"""
    doc = _doc(rm.write_reviews(_diff_dxf(), {None: ALL_ITEMS}))
    msp = doc.modelspace()
    for entity in list(msp):
        if entity.dxf.layer == rm.REVIEW_LAYER:
            entity.translate(7, -3, 0)
    rect = next(e for e in msp if e.dxf.layer == rm.REVIEW_LAYER and e.dxftype() == "LWPOLYLINE")
    msp.add_entity(rect.copy())
    buf = io.StringIO()
    doc.write(buf)
    items = rm.read_reviews(buf.getvalue().encode("utf-8")).spaces[None]
    assert len({i["id"] for i in items}) == len(items) == len(ALL_ITEMS) + 1
    by_kind = {i["type"]: i for i in items}
    for item in ALL_ITEMS:
        expected = [[x + 7, y - 3] for x, y in item["pts"]]
        assert _flat(by_kind[item["type"]]["pts"]) == pytest.approx(_flat(expected))


def test_tall_ellipse_and_long_pen_stroke():
    """縦長の丸は長軸が縦になり、1500点のペンは XDATA の容量に関係なく点列を保つ。"""
    pen = _item("pen", "p", pts=[[i * 0.1, (i % 7) * 0.5] for i in range(1500)])
    saved = rm.write_reviews(_diff_dxf(), {None: [_item("ellipse", "e"), pen]})
    entities = [e for e in _doc(saved).modelspace() if e.dxf.layer == rm.REVIEW_LAYER]
    ellipse = next(e for e in entities if e.dxftype() == "ELLIPSE")
    assert ellipse.dxf.major_axis.y == pytest.approx(20) and ellipse.dxf.ratio == pytest.approx(0.25)
    got = rm.read_reviews(saved).spaces[None][1]
    assert len(got["pts"]) == 1500 and _flat(got["pts"]) == pytest.approx(_flat(pen["pts"]))


def test_long_japanese_text_is_cut_to_fit_xdata():
    """日本語の長文は XDATA の上限（16KB）に収まるように切り詰める。"""
    saved = rm.write_reviews(_diff_dxf(), {None: [_item("text", "t", text="あ" * 5000)]})
    entity = next(e for e in _doc(saved).modelspace() if e.dxftype() == "MTEXT")
    assert sum(len(v) for c, v in entity.get_xdata(rm.APPID) if c == 1000) <= rm.MAX_PAYLOAD_CHARS
    assert rm.read_reviews(saved).spaces[None][0]["text"].startswith("あああ")


def test_positions_drawn_on_screen_come_back_to_the_same_place():
    """画面（SVG 座標）で描いた位置 → DXF → 読み戻して SVG、が一致する（viewer の行列を使う）。"""
    transform = render_layers_svg(_diff_dxf()).transform
    drawn = [_item("rect", "r", pts=[[1000, 2000], [50000, 40000]], size=900.0),
             _item("text", "t", pts=[[30000, 8000]], size=900.0)]
    saved = rm.write_reviews(_diff_dxf(), {None: rm.svg_to_dxf(drawn, transform)})
    back = rm.dxf_to_svg(rm.read_reviews(saved).spaces[None], transform)
    for before, after in zip(drawn, back):
        assert after["size"] == pytest.approx(before["size"])
        # 四角は対角の2点の順序が DXF（y 上向き）で入れ替わりうるので、外接する範囲で比べる
        for axis in (0, 1):
            assert [f(p[axis] for p in after["pts"]) for f in (min, max)] == pytest.approx(
                [f(p[axis] for p in before["pts"]) for f in (min, max)])


@pytest.mark.parametrize("raw", [
    None, {"type": "circle"}, {"type": "rect", "pts": [[1, 1]]}, {"type": "text", "pts": [[1, 1]], "text": "  "},
    {"type": "rect", "pts": [[1, float("nan")], [2, 2]]}, {"type": "pen", "pts": [["a", 1], [2, 2]]},
])
def test_broken_items_from_the_browser_are_dropped(raw):
    assert rm.sanitize_item(raw) is None


def _merge(prev, incoming, name="A", now="t1", track=False):
    return rm.merge_items(prev, incoming, name, now, track)


def test_new_items_get_author_and_date_and_blank_name_is_filled_later():
    """作成者と日時が付く。空欄のまま書いた項目は、後で名前が入ると埋まる。"""
    raw = {"id": "x", "type": "rect", "pts": [[0, 0], [1, 1]]}
    first = _merge([], [raw], name="", now="t1")
    assert (first[0]["author"], first[0]["created"], first[0]["mine"]) == ("", "t1", True)
    second = _merge(first, [raw], name=" 山田 ", now="t2")
    assert (second[0]["author"], second[0]["created"]) == ("山田", "t1")


def test_original_author_is_kept_and_editor_is_recorded():
    """読み込んだ項目は元の作成者を残す。直せば修正者と日時、状態を変えれば変えた人と日時が付く。"""
    loaded = [rm.sanitize_item(_item("rect", "a", author="元の人", created="t0"))]
    same = _merge(loaded, loaded, name="直した人", now="t1", track=True)
    assert (same[0]["editor"], same[0]["edited"], same[0]["status_by"]) == ("", "", "")
    moved = dict(loaded[0], pts=[[11, 11], [51, 31]], status="done")
    changed = _merge(loaded, [moved], name="直した人", now="t2", track=True)[0]
    assert (changed["author"], changed["editor"], changed["edited"], changed["status_by"], changed["status_at"]) == (
        "元の人", "直した人", "t2", "直した人", "t2")
    assert not changed["mine"]


def test_blank_author_of_a_loaded_item_is_not_claimed_by_the_reader():
    """読み込んだ項目の作成者が空欄でも、開いた人の名前にはしない。"""
    loaded = [rm.sanitize_item(_item("rect", "a", author=""))]
    assert _merge(loaded, loaded, name="別の人")[0]["author"] == ""


def test_tiny_coordinate_error_is_not_counted_as_an_edit():
    """座標の行き来で出る誤差は修正とみなさない。"""
    loaded = [rm.sanitize_item(_item("rect", "a"))]
    noisy = dict(loaded[0], pts=[[x + 1e-10, y - 1e-10] for x, y in loaded[0]["pts"]])
    assert _merge(loaded, [noisy], name="B", track=True)[0]["editor"] == ""


def test_deleted_then_restored_item_keeps_its_author():
    """消して元に戻しても、作成者は残る（呼び出し側が、消したものも prev に持つ）。"""
    first = _merge([], [{"id": "x", "type": "rect", "pts": [[0, 0], [1, 1]]}], name="A", now="t1")
    history = {i["id"]: i for i in first}
    assert _merge(list(history.values()), [], name="B") == []
    restored = _merge(list(history.values()), first, name="B", now="t9")
    assert (restored[0]["author"], restored[0]["created"]) == ("A", "t1")


def test_duplicate_ids_and_broken_items_are_ignored_by_merge():
    raw = {"id": "x", "type": "rect", "pts": [[0, 0], [1, 1]]}
    assert len(_merge([], [raw, raw, {"type": "bad"}])) == 1


def test_timestamp_is_japan_time():
    from datetime import datetime, timedelta, timezone
    now = datetime.strptime(rm.timestamp(), "%Y-%m-%d %H:%M")
    jst = datetime.now(timezone(timedelta(hours=9))).replace(tzinfo=None)
    assert abs((jst - now).total_seconds()) < 120


def _screen(kind="rect", item_id="s", pts=((1000, 1000), (20000, 9000))):
    return {"id": item_id, "type": kind, "color": "red", "size": 500, "pts": [list(p) for p in pts]}


def test_store_keeps_dxf_coordinates_and_both_spaces():
    """画面（SVG 座標）の一覧を空間ごとに持ち、DXF 座標で保存できる。元の画面へ戻すと同じ位置になる。"""
    transform = render_layers_svg(_diff_dxf()).transform
    store = rm.ReviewStore()
    assert store.signature() == "" and store.count() == 0
    store.apply(None, [_screen()], transform, "A", "t1", track_edits=False)
    store.apply(PAPER_LAYOUT_NAME, [_screen(item_id="p")], transform, "A", "t1", track_edits=False)
    assert (store.count(), store.count(None), store.count(PAPER_LAYOUT_NAME)) == (2, 1, 1)
    back = store.screen_items(None, transform)[0]
    assert sorted(p[0] for p in back["pts"]) == pytest.approx([1000, 20000])
    data = rm.write_reviews(_diff_dxf(), store.spaces)
    assert set(rm.read_reviews(data).spaces) == {None, PAPER_LAYOUT_NAME}


def test_store_signature_changes_only_when_content_changes():
    """同じ一覧が届き直しても署名は変わらない（出力のやり直しを起こさない）。直すと変わり、全部消すと空になる。"""
    transform = render_layers_svg(_diff_dxf()).transform
    store = rm.ReviewStore()
    store.apply(None, [_screen()], transform, "A", "t1", track_edits=False)
    first = store.signature()
    store.apply(None, store.screen_items(None, transform), transform, "A", "t2", track_edits=False)
    assert store.signature() == first
    store.apply(None, [_screen(pts=((1500, 1000), (20000, 9000)))], transform, "A", "t3", track_edits=False)
    assert store.signature() not in ("", first)
    store.apply(None, [], transform, "A", "t4", track_edits=False)
    assert store.signature() == "" and store.count() == 0


def test_store_starts_from_the_reviews_in_a_file():
    """ファイルの書き込みから始めると、消して戻しても元の作成者が残る。"""
    saved = rm.write_reviews(_diff_dxf(), {None: [_item("rect", "a", author="元の人")]})
    transform = render_layers_svg(_diff_dxf()).transform
    store = rm.ReviewStore(rm.read_reviews(saved))
    shown = store.screen_items(None, transform)
    assert not store.changed()
    store.apply(None, shown, transform, "別の人", "t", track_edits=True)  # 同じ一覧が届いただけ
    assert not store.changed()
    store.apply(None, [], transform, "別の人", "t", track_edits=True)
    assert store.changed()
    store.apply(None, shown, transform, "別の人", "t", track_edits=True)
    assert (store.spaces[None][0]["author"], store.spaces[None][0]["editor"]) == ("元の人", "")


@pytest.mark.parametrize("name, user, expected", [("nt", "ryozo", "ryozo"), ("posix", "ryozo", "")])
def test_default_author_name_is_the_login_name_only_on_windows(monkeypatch, name, user, expected):
    """Cloud（posix）ではサーバーのユーザー名を出さない。"""
    monkeypatch.setattr(rm.os, "name", name)
    monkeypatch.setenv("USERNAME", user)
    assert rm.default_author_name() == expected
