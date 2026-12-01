"""
このテストが守るもの: viewer（model/dxf_preview.py）の文字の Search の Python 側が、
(1) 描かれる文字（TEXT・MTEXT・ブロック内・ATTRIB）だけを、SVG 座標の矩形つきで索引に集めること
    （非表示の文字は入らない。書式コードは除く。全角は半角に正規化して照合できる）、
(2) `search_panel=True` の HTML に Search 欄・索引・赤い文字のグループが入り、`</script>` を含む文字でも壊れないこと、
(3) 既定（`collect_texts`・`search_panel` が False）の HTML には Search の痕跡が一切無いこと。

背景: 文字は SVG の線（path）として描かれ、文字列として残らない。そこで描画と同じ経路（ezdxf の `Frontend`）で
文字を集め、ブラウザの JS が照合と赤い表示をする。照合の JS は tests/unit/test_text_search_js.py。
合成 DXF（ezdxf.new()）だけで検証する。
"""

import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ezdxf
import pytest

from model.dxf_preview import (
    PREVIEW_LAYERS,
    build_viewer_html,
    normalize_search_text,
    render_drawing_svg,
    render_layers_svg,
)

ALL_LAYERS = [name for name, _, _ in PREVIEW_LAYERS]


def _to_bytes(doc):
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _plain_doc():
    """通常の DXF: TEXT・MTEXT（書式コード）・ブロック内 TEXT・ATTRIB・非表示の文字・</script> を含む文字。"""
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    doc.layers.add("WIRE", color=3)
    doc.layers.add("HID").off()
    msp.add_line((0, 0), (200, 100), dxfattribs={"layer": "WIRE"})
    msp.add_text("Hello World", height=5, dxfattribs={"insert": (50, 40), "layer": "WIRE"})
    msp.add_mtext(r"\A1;\H3;MPD RACK1", dxfattribs={"insert": (120, 80), "char_height": 3})
    blk = doc.blocks.new("B1")
    blk.add_text("INBLK", height=4, dxfattribs={"insert": (0, 0)})
    blk.add_attdef("TAG", insert=(0, -6), height=3)
    ins = msp.add_blockref("B1", (150, 20))
    ins.add_attrib("TAG", "ATTVAL", insert=(150, 14)).dxf.height = 3
    msp.add_text("HIDDEN", height=5, dxfattribs={"insert": (10, 90), "layer": "HID"})
    msp.add_text("a</script><b>", height=3, dxfattribs={"insert": (10, 60)})
    return doc


def _diff_doc():
    """差分DXF風: 5レイヤーに1つずつ文字（UNCHANGED_OFFSET_OLD は DXF 上で OFF）。"""
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    for i, name in enumerate(ALL_LAYERS):
        doc.layers.add(name, color=4)
        msp.add_text(f"T{i}-{name}", height=4, dxfattribs={"insert": (i * 60, 10), "layer": name})
    doc.layers.get("UNCHANGED_OFFSET_OLD").off()
    msp.add_line((0, 0), (300, 40), dxfattribs={"layer": "UNCHANGED"})
    return doc


def _by_text(result):
    return {t["t"]: t for t in result.texts}


def test_collects_drawn_texts_with_format_codes_removed():
    """TEXT・MTEXT・ブロック内 TEXT・ATTRIB が集まり、MTEXT の書式コードは除かれる。非表示の文字は入らない。"""
    result = render_drawing_svg(_to_bytes(_plain_doc()), collect_texts=True)
    texts = _by_text(result)
    assert set(texts) == {"Hello World", "MPD RACK1", "INBLK", "ATTVAL", "a</script><b>"}
    assert "HIDDEN" not in texts
    assert {t["l"] for t in result.texts} == {"DRAWING"}
    assert len(result.texts) == 5  # 二重に集めない


def test_attrib_with_embedded_mtext_is_collected_once_with_its_visible_text():
    """埋め込み MTEXT を持つ ATTRIB は、描画時に MTEXT としても描かれるが、1件だけ集める（見える文字で）。"""
    from ezdxf.entities import MText

    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    blk = doc.blocks.new("B2")
    blk.add_attdef("TAG", insert=(0, 0), height=3)
    attrib = msp.add_blockref("B2", (20, 20)).add_attrib("TAG", "plain", insert=(20, 20), dxfattribs={"height": 3})
    mtext = MText.new(dxfattribs={"insert": (20, 20), "char_height": 3})
    mtext.text = r"\A1;EMBEDDED"
    attrib.embed_mtext(mtext)
    assert attrib.has_embedded_mtext_entity  # 前提
    result = render_drawing_svg(_to_bytes(doc), collect_texts=True)
    assert [t["t"] for t in result.texts] == ["EMBEDDED"]


def test_rect_is_inside_view_box_and_follows_position():
    """矩形は viewBox の内側にあり、位置関係が図面と一致する（右上の MTEXT は右・上、左下寄りの TEXT は左・下）。"""
    result = render_drawing_svg(_to_bytes(_plain_doc()), collect_texts=True)
    w, h = result.view_box
    for t in result.texts:
        x, y, bw, bh = t["b"]
        assert 0 <= x and 0 <= y and bw > 0 and bh > 0
        assert x + bw <= w and y + bh <= h
    texts = _by_text(result)
    mtext, hello = texts["MPD RACK1"], texts["Hello World"]
    assert mtext["b"][0] > hello["b"][0]  # MTEXT (x=120) は TEXT (x=50) より右
    assert mtext["b"][1] < hello["b"][1]  # MTEXT (y=80) は TEXT (y=40) より上（SVG は Y が下向き）


def _glyph_extents(inner_svg):
    """描かれた文字（塗りの path。M/m/l/q/Z で、l・q・m は相対座標）の端点の範囲を (x0, y0, x1, y1) で返す。"""
    pts = []
    for d in re.findall(r'<path d="([^"]+)" class="[A-Z0-9]*C2"', inner_svg):
        toks = re.findall(r"[MmLlQqZz]|-?\d+(?:\.\d+)?", d)
        i, cx, cy, cmd = 0, 0.0, 0.0, None
        while i < len(toks):
            if re.match(r"[A-Za-z]", toks[i]):
                cmd = toks[i]
                i += 1
                if cmd in "Zz":
                    continue
            n = 4 if cmd in "Qq" else 2
            v = [float(t) for t in toks[i:i + n]]
            i += n
            if cmd == "M":
                cx, cy = v
            elif cmd in "ml":
                cx, cy = cx + v[0], cy + v[1]
            elif cmd == "q":
                cx, cy = cx + v[2], cy + v[3]
            pts.append((cx, cy))
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


@pytest.mark.parametrize("label, make", [
    ("TEXT", lambda m: m.add_text("HELLO", height=5, dxfattribs={"insert": (50, 40)})),
    ("日本語", lambda m: m.add_text("図面ラベル", height=5, dxfattribs={"insert": (50, 40)})),
    ("MTEXT", lambda m: m.add_mtext(r"\A1;\H3;MPD RACK1", dxfattribs={"insert": (120, 80), "char_height": 3})),
    ("回転", lambda m: m.add_text("ROTATED", height=5, dxfattribs={"insert": (60, 30), "rotation": 30})),
    ("幅の縮小", lambda m: m.add_text("NARROW", height=5, dxfattribs={"insert": (60, 30), "width": 0.6})),
])
def test_rect_matches_drawn_glyph_outlines(label, make):
    """索引の矩形は、実際に描かれた文字の輪郭に合う（輪郭が矩形に収まり、矩形が輪郭より極端に大きくない）。

    以前は図形の外接矩形（ezdxf.bbox）を使い、MTEXT で幅が実際の0.6倍・高さが3倍になった
    （文字幅の見積りが描画と別のため）。描画中に渡された輪郭の範囲から求める。"""
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    msp.add_line((0, 0), (200, 100))  # 図面の範囲を固定する
    make(msp)
    result = render_drawing_svg(_to_bytes(doc), collect_texts=True)
    assert len(result.texts) == 1
    x, y, w, h = result.texts[0]["b"]
    gx0, gy0, gx1, gy1 = _glyph_extents(result.layers[0].inner_svg)
    tol = 0.02 * max(w, h)
    assert gx0 >= x - tol and gx1 <= x + w + tol and gy0 >= y - tol and gy1 <= y + h + tol, label
    assert (gx1 - gx0) / w > 0.9 and (gy1 - gy0) / h > 0.9, label  # 枠が輪郭の外へ大きくはみ出さない


def test_normalized_text_is_width_insensitive_and_collapses_spaces():
    doc = ezdxf.new("R2018")
    doc.modelspace().add_text("ＳＹＳＴＥＭ　Ｉ／Ｆ   ＢＯＸ", height=4, dxfattribs={"insert": (0, 0)})
    result = render_drawing_svg(_to_bytes(doc), collect_texts=True)
    assert result.texts[0]["t"].startswith("ＳＹＳＴＥＭ")  # 表示用はそのまま
    assert result.texts[0]["n"] == "SYSTEM I/F BOX"
    assert normalize_search_text("Ａ１　ｂ") == "A1 b"


def test_diff_dxf_texts_carry_layer_names_including_dxf_off_layer():
    """差分DXFでは文字にレイヤー名が付く。DXF 上で OFF のレイヤーの文字も描かれる（プレビューは上書きで描く）。"""
    result = render_layers_svg(_to_bytes(_diff_doc()), collect_texts=True)
    layers = {t["t"]: t["l"] for t in result.texts}
    assert layers == {f"T{i}-{name}": name for i, name in enumerate(ALL_LAYERS)}


def test_default_collects_nothing():
    data = _to_bytes(_plain_doc())
    assert render_drawing_svg(data).texts == []
    assert render_layers_svg(_to_bytes(_diff_doc())).texts == []


def test_search_panel_html_has_search_ui_index_and_hit_group():
    data = _to_bytes(_plain_doc())
    html_text = build_viewer_html(render_drawing_svg(data, collect_texts=True), layer_panel=False, search_panel=True)
    for marker in ("<h4>Search</h4>", "data-search-q", "data-search-case", "data-search-exact",
                   "data-search-run", "data-search-clear", "data-search-count", 'id="search-glyphs"'):
        assert marker in html_text, marker
    assert "全体表示" in html_text and "ズーム感度" in html_text  # 操作・ズーム感度は残る
    assert '<input type="checkbox" data-layer' not in html_text  # 通常 DXF にレイヤー一覧は出さない
    assert html_text.count("<svg") == 1 and "<script src" not in html_text and "<link " not in html_text
    assert 'style="width:160px"' not in html_text  # Search 欄が入るので既定の幅


def test_diff_search_panel_keeps_layer_panel_and_presets():
    result = render_layers_svg(_to_bytes(_diff_doc()), collect_texts=True)
    html_text = build_viewer_html(result, search_panel=True)
    assert "<h4>Search</h4>" in html_text and "<button data-preset" in html_text
    assert len(re.findall(r'<input type="checkbox" data-layer="[A-Z_]+"', html_text)) == 5
    # Search 欄が先頭（プリセットより前）
    assert html_text.index("<h4>Search</h4>") < html_text.index("<h4>表示プリセット</h4>")
    assert html_text.count("<svg") == 1


def test_index_json_is_valid_and_survives_script_end_tag_in_text():
    """索引は有効な JSON で、`</script>` を含む文字でも HTML が壊れない（`<` は \\u003c にする）。"""
    result = render_drawing_svg(_to_bytes(_plain_doc()), collect_texts=True)
    html_text = build_viewer_html(result, layer_panel=False, search_panel=True)
    m = re.search(r'<script type="application/json" id="text-index">(.*?)</script>', html_text, re.S)
    assert m, "索引の script が無い／途中で切れている"
    index = json.loads(m.group(1))
    assert {t["t"] for t in index} == {t["t"] for t in result.texts}
    assert "a</script><b>" in {t["t"] for t in index}
    assert "</script><b>" not in m.group(1)
    assert html_text.count("</script>") == 3  # 本体 JS・索引・Search JS の3つだけ


@pytest.mark.parametrize("diff", [False, True], ids=["plain", "diff"])
def test_popup_snapshot_contains_search_index_script_and_style(diff):
    """別ウィンドウに Search が効く: 別ウィンドウは viewer の JS が実行された時点の文書（`outerHTML`）から作られるので、
    索引・Search の JS・CSS はそれより前（viewer の JS の手前）に置かれている。

    以前は viewer の JS の後ろに置いていたため、別ウィンドウには Search 欄だけがあり、押しても何も起きなかった。
    ここでは「viewer の JS を含む、その直前までの HTML」を別ウィンドウの文書とみなして調べる。
    """
    from model import dxf_preview

    if diff:
        result = render_layers_svg(_to_bytes(_diff_doc()), collect_texts=True)
        html_text = build_viewer_html(result, search_panel=True)
    else:
        result = render_drawing_svg(_to_bytes(_plain_doc()), collect_texts=True)
        html_text = build_viewer_html(result, layer_panel=False, search_panel=True)
    viewer_script = f"<script>{dxf_preview._VIEWER_JS}</script>"
    assert html_text.count(viewer_script) == 1
    snapshot = html_text[: html_text.index(viewer_script) + len(viewer_script)]
    for needed in ('id="text-index"', "// text-search:begin", "#search-glyphs path", 'id="search-glyphs"',
                   "data-search-run", "data-search-clear"):
        assert needed in snapshot, needed
    assert snapshot.count("<script") == snapshot.count("</script>")  # 取り込んだ範囲で script が閉じている


def _tagged_paths(html_text):
    """{文字の番号: [path の d, ...]}（SVG の中で data-t が付いた path）。"""
    found = {}
    for m in re.finditer(r'<path d="([^"]*)" class="[^"]*" data-t="(\d+)"', html_text):
        found.setdefault(int(m.group(2)), []).append(m.group(1))
    return found


@pytest.mark.parametrize("diff", [False, True], ids=["plain", "diff"])
def test_every_indexed_text_has_its_glyph_paths_tagged_in_place(diff):
    """検索で文字を赤くできる: 索引の文字ごとに、その文字を描いた SVG の path に data-t（索引の番号）が付き、
    その path は索引の矩形の内側から始まる（別の文字の path に付いていない）。"""
    if diff:
        result = render_layers_svg(_to_bytes(_diff_doc()), collect_texts=True)
        html_text = build_viewer_html(result, search_panel=True)
    else:
        result = render_drawing_svg(_to_bytes(_plain_doc()), collect_texts=True)
        html_text = build_viewer_html(result, layer_panel=False, search_panel=True)
    tagged = _tagged_paths(html_text)
    assert set(tagged) == set(range(len(result.texts)))  # すべての文字に1つ以上
    for k, ds in tagged.items():
        x, y, w, h = result.texts[k]["b"]
        for d in ds:
            first = re.match(r"M\s*(-?\d+)[ ,]+(-?\d+)", d)
            assert first, d[:40]
            px, py = int(first.group(1)), int(first.group(2))
            assert x - 1 <= px <= x + w + 1 and y - 1 <= py <= y + h + 1, (result.texts[k]["t"], d[:40])


@pytest.mark.parametrize("raw, expected", [
    ("MPD RACK1", None),                    # 空白以外が順に輪郭に対応: 対応表は省略
    ("  A   B ", None),                     # 前後・連続する空白は除かれる
    ("ＳＹＳＴＥＭ　Ｉ／Ｆ", None),         # 全角は1文字ずつ半角になるだけ
    ("㈱ABC", [0, 0, 0, 1, 2, 3]),          # ㈱ → (株): 3文字が1つの輪郭に対応
])
def test_glyph_map_follows_normalization(raw, expected):
    from model.dxf_preview import _glyph_map
    glyphs = len([c for c in raw if not c.isspace()])
    assert _glyph_map(raw, normalize_search_text(raw), glyphs) == expected


def test_glyph_map_gives_up_when_outline_count_does_not_match_or_surrogate():
    """輪郭の数が空白以外の文字数と合わない（欠けた文字など）・サロゲートペアは、ラベル全体で示す（False）。"""
    from model.dxf_preview import _glyph_map
    assert _glyph_map("AB C", "AB C", 2) is False
    assert _glyph_map("A\U00020BB7", normalize_search_text("A\U00020BB7"), 2) is False


def test_real_texts_have_per_character_glyph_map_or_declare_whole_label():
    """合成 DXF の文字（TEXT・MTEXT・ブロック・ATTRIB・日本語）は、すべて文字ごとの対応が取れる（w が付かない）。"""
    doc = _plain_doc()
    doc.modelspace().add_text("日本語ＡB", height=5, dxfattribs={"insert": (10, 30)})
    doc.modelspace().add_mtext("AB CD\\PEF 12", dxfattribs={"insert": (100, 30), "char_height": 3})
    result = render_drawing_svg(_to_bytes(doc), collect_texts=True)
    assert result.texts and not [t for t in result.texts if t.get("w")]
    # 輪郭の数は、空白以外の文字数と一致する（輪郭の数を直接数えて確かめる）
    html_text = build_viewer_html(result, layer_panel=False, search_panel=True)
    tagged = _tagged_paths(html_text)
    for k, t in enumerate(result.texts):
        glyphs = sum(len(re.findall(r"M(?=\s*-?\d)", d)) for d in tagged[k])
        assert glyphs == len([c for c in t["t"] if not c.isspace()]), t["t"]


def test_default_html_has_no_search_traces():
    """既定（search_panel=False）の HTML に Search の要素・索引・スタイルは無い（collect_texts だけでも同じ）。"""
    data = _to_bytes(_plain_doc())
    plain = build_viewer_html(render_drawing_svg(data), layer_panel=False)
    with_texts = build_viewer_html(render_drawing_svg(data, collect_texts=True), layer_panel=False)
    # 索引を作ると、文字の path に data-t（文字の番号）が付く。それ以外は同じ
    assert plain == re.sub(r' data-t="\d+"', "", with_texts)
    for trace in ("data-search", "search-glyphs", "text-index", "text-search:begin", "<h4>Search</h4>"):
        assert trace not in plain, trace
    diff_html = build_viewer_html(render_layers_svg(_to_bytes(_diff_doc())))
    assert "data-search" not in diff_html and "text-index" not in diff_html


def test_empty_drawing_with_search_panel_is_still_empty_message():
    doc = ezdxf.new("R2018")
    result = render_drawing_svg(_to_bytes(doc), collect_texts=True)
    assert result.empty and result.texts == []
    assert "描画対象のエンティティがありません" in build_viewer_html(result, search_panel=True)
