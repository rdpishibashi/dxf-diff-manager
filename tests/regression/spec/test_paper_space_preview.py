"""
このテストが守るもの: 差分DXFが持つペーパースペース「ICADSX Layout」（旧・新の図面枠・注記と、新図面の VIEWPORT）を、
ブラウザの viewer（model/dxf_preview.py の `render_layers_svg(layout_name=…)`）が同じ5レイヤーで描けること。
`layout_name` を渡さない既存の呼び出し（モデル空間）は変わらないこと。

2026-12-16 のユーザー決定（docs/handoff_paper_space_preview.md）:
    差分DXFにペーパースペースを出した（handoff_paper_space_diff.md）あと、「後で」としていた
    「回路差分プレビュー（ブラウザの viewer）でペーパースペースの差分を見せる」を行う。
    viewer の上に「表示する空間: 用紙／モデル」を出し、既定は用紙。DXF-diff-manager・DXF-visual-diff・
    DXF-browser-viewer の3つの画面で使う。

以前どう壊れていたか: ブラウザの viewer は差分DXFのモデル空間だけを描いたので、ペーパースペースにある図面枠・注記の
差分（図番が旧は DELETED・新は ADDED など）が見えなかった。

受入条件:
    1. `layout_name` を渡さない（既定）と、モデル空間だけを描く（用紙の文字は索引に入らない）。`has_paper_layout` は True。
    2. `AUTO_LAYOUT` で用紙を描く: `layout_name` がレイアウト名、用紙の文字が該当レイヤーに入る、件数 = 用紙＋モデル空間。
    3. 用紙を持たない差分DXFで `AUTO_LAYOUT` は既定と同じ出力（`has_paper_layout` は False、`layout_name` は None）。
    4. レイヤーが混ざらない（用紙の DELETED の文字は ADDED に出ない。逆も）。
    5. VIEWPORT 越しのモデル空間の図形もレイヤー別に描かれる。
    6. 既知の限界: VIEWPORT の外にあるモデル空間の図形は、用紙では描かれず、モデル空間では描かれる。
    7. `collect_texts=True` の索引は、用紙でも矩形が `view_box` の内側に入る。
    8. 0件のレイヤーは描かない。
    9. 無いレイアウト名は例外。
   10. 用紙に描くものが無ければ、`AUTO_LAYOUT` はモデル空間で描き直す。
   11. `render_drawing_svg` も `has_paper_layout` を返す。
   12. `layout_for_space`: 用紙 → `AUTO_LAYOUT`、モデル → None、未選択・未知 → `AUTO_LAYOUT`。
   13. 実データ EE5322-455-07A → 14A の差分DXFで、図面枠の図番が ADDED（14A）・DELETED（07A）に入る。
   14. VIEWPORT の画層の ON/OFF は、ezdxf の描画に効かない（前提の固定。ezdxf が変わって、画層 OFF の VIEWPORT の中身が
       描かれなくなったら、差分DXFの `VIEWPORTS` 画層の扱いを見直す）。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_paper_space_preview.py -v
"""
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf
import pytest

from model.compare_dxf import compare_dxf_files_and_generate_dxf
from model.dxf_preview import (AUTO_LAYOUT, PAPER_LAYOUT_NAME, PREVIEW_LAYERS, SPACE_MODEL_LABEL, SPACE_PAPER_LABEL,
                               layout_for_space, render_drawing_svg, render_layers_svg)

LAYER_NAMES = [name for name, _, _ in PREVIEW_LAYERS]
_SAMPLE_POOL = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))), 'sample-dxf')


def _make_diff_dxf(paper=True, paper_content=True, viewports_layer_off=False):
    """差分DXF風の DXF（バイト列）を作る。

    モデル空間: ADDED の文字 IN-ADDED・DELETED の文字 IN-DELETED（VIEWPORT の範囲内）、DELETED の文字 OUT-DELETED
    （VIEWPORT の範囲外）、UNCHANGED の線。
    ペーパースペース（paper=True）: ADDED の文字 PAPER-ADDED・DELETED の文字 PAPER-DELETED・UNCHANGED の線と、
    モデル空間の原点付近を映す VIEWPORT（status 2）。paper_content=False ならレイアウトだけを作り何も置かない。
    """
    doc = ezdxf.new("R2018")
    for name in LAYER_NAMES:
        doc.layers.add(name)
    doc.layers.add("VIEWPORTS")
    msp = doc.modelspace()
    msp.add_text("IN-ADDED", height=5, dxfattribs={"insert": (10, 10), "layer": "ADDED"})
    msp.add_text("IN-DELETED", height=5, dxfattribs={"insert": (30, 30), "layer": "DELETED"})
    msp.add_text("OUT-DELETED", height=5, dxfattribs={"insert": (5000, 5000), "layer": "DELETED"})
    msp.add_line((0, 0), (40, 0), dxfattribs={"layer": "UNCHANGED"})
    if paper:
        psp = doc.layouts.new(PAPER_LAYOUT_NAME)
        if paper_content:
            psp.add_text("PAPER-ADDED", height=5, dxfattribs={"insert": (20, 200), "layer": "ADDED"})
            psp.add_text("PAPER-DELETED", height=5, dxfattribs={"insert": (20, 220), "layer": "DELETED"})
            psp.add_line((0, 0), (400, 0), dxfattribs={"layer": "UNCHANGED"})
            vp = psp.add_viewport(center=(150, 100), size=(200, 100), view_center_point=(50, 25), view_height=100,
                                  dxfattribs={"layer": "VIEWPORTS"})
            vp.dxf.status = 2
    if viewports_layer_off:
        doc.layers.get("VIEWPORTS").off()
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _texts_by_layer(result):
    out = {}
    for t in result.texts:
        out.setdefault(t["l"], set()).add(t["t"])
    return out


def _counts(result):
    return {layer.name: layer.count for layer in result.layers}


# ── 1. 既定（モデル空間）は変わらない ───────────────────────────────────────────

def test_default_draws_model_space_only_even_when_the_dxf_has_a_paper_layout():
    result = render_layers_svg(_make_diff_dxf(), collect_texts=True)
    assert result.layout_name is None
    assert result.has_paper_layout is True
    assert _texts_by_layer(result) == {"ADDED": {"IN-ADDED"}, "DELETED": {"IN-DELETED", "OUT-DELETED"}}
    assert _counts(result) == {"ADDED": 1, "DELETED": 2, "UNCHANGED": 1, "UNCHANGED_OFFSET_NEW": 0,
                               "UNCHANGED_OFFSET_OLD": 0}


# ── 2・4・5. 用紙を描く ──────────────────────────────────────────────────────

def test_auto_layout_draws_the_paper_layout_layer_by_layer_with_viewport_content():
    result = render_layers_svg(_make_diff_dxf(), collect_texts=True, layout_name=AUTO_LAYOUT)
    assert result.layout_name == PAPER_LAYOUT_NAME
    assert result.has_paper_layout is True
    by_layer = _texts_by_layer(result)
    # 用紙の文字は該当レイヤーだけに入る（受入 4）。VIEWPORT 越しのモデル空間の文字もレイヤー別（受入 5）
    assert by_layer == {"ADDED": {"PAPER-ADDED", "IN-ADDED"}, "DELETED": {"PAPER-DELETED", "IN-DELETED"}}
    # 件数 = 用紙の図形 ＋ モデル空間の図形（そのレイヤーのもの。VIEWPORT の外の図形も数える）
    assert _counts(result) == {"ADDED": 2, "DELETED": 3, "UNCHANGED": 2, "UNCHANGED_OFFSET_NEW": 0,
                               "UNCHANGED_OFFSET_OLD": 0}


def test_explicit_paper_layout_name_is_the_same_as_auto_layout():
    data = _make_diff_dxf()
    explicit = render_layers_svg(data, collect_texts=True, layout_name=PAPER_LAYOUT_NAME)
    auto = render_layers_svg(data, collect_texts=True, layout_name=AUTO_LAYOUT)
    assert explicit.layout_name == auto.layout_name == PAPER_LAYOUT_NAME
    assert [(l.name, l.count, l.inner_svg) for l in explicit.layers] == [(l.name, l.count, l.inner_svg) for l in auto.layers]
    assert explicit.texts == auto.texts and explicit.view_box == auto.view_box


# ── 6. 既知の限界 ──────────────────────────────────────────────────────────────

def test_model_space_figure_outside_the_viewport_is_invisible_on_paper_but_drawn_in_model():
    data = _make_diff_dxf()
    paper = _texts_by_layer(render_layers_svg(data, collect_texts=True, layout_name=AUTO_LAYOUT))
    model = _texts_by_layer(render_layers_svg(data, collect_texts=True))
    assert "OUT-DELETED" not in paper["DELETED"]
    assert "OUT-DELETED" in model["DELETED"]


# ── 3. 用紙を持たない差分DXF ─────────────────────────────────────────────────

def test_auto_layout_without_paper_layout_is_the_same_as_default():
    data = _make_diff_dxf(paper=False)
    default = render_layers_svg(data, collect_texts=True)
    auto = render_layers_svg(data, collect_texts=True, layout_name=AUTO_LAYOUT)
    assert auto.has_paper_layout is False and default.has_paper_layout is False
    assert auto.layout_name is None and default.layout_name is None
    assert [(l.name, l.count, l.inner_svg) for l in auto.layers] == [(l.name, l.count, l.inner_svg) for l in default.layers]
    assert auto.texts == default.texts and auto.view_box == default.view_box and auto.empty == default.empty


# ── 7. 索引の矩形 ──────────────────────────────────────────────────────────────

def test_text_index_rectangles_are_inside_the_view_box_on_paper():
    result = render_layers_svg(_make_diff_dxf(), collect_texts=True, layout_name=AUTO_LAYOUT)
    width, height = result.view_box
    assert result.texts
    for t in result.texts:
        x, y, w, h = t["b"]
        assert 0 <= x and 0 <= y and x + w <= width and y + h <= height


# ── 8. 0件のレイヤーは描かない ─────────────────────────────────────────────────

def test_layers_without_figures_are_not_drawn_on_paper():
    result = render_layers_svg(_make_diff_dxf(), layout_name=AUTO_LAYOUT)
    by_name = {l.name: l for l in result.layers}
    for name in ("UNCHANGED_OFFSET_NEW", "UNCHANGED_OFFSET_OLD"):
        assert by_name[name].count == 0 and by_name[name].inner_svg == ""
    for name in ("ADDED", "DELETED", "UNCHANGED"):
        assert by_name[name].inner_svg != ""


# ── 9. 無いレイアウト名 ──────────────────────────────────────────────────────────

def test_unknown_layout_name_raises():
    with pytest.raises(Exception):
        render_layers_svg(_make_diff_dxf(), layout_name="NO-SUCH-LAYOUT")


# ── 10. 用紙に描くものが無い ────────────────────────────────────────────────────

def test_auto_layout_falls_back_to_model_space_when_the_paper_layout_is_empty():
    data = _make_diff_dxf(paper_content=False)
    result = render_layers_svg(data, collect_texts=True, layout_name=AUTO_LAYOUT)
    default = render_layers_svg(data, collect_texts=True)
    assert result.has_paper_layout is True
    assert result.layout_name is None and not result.empty
    assert result.texts == default.texts and result.view_box == default.view_box


# ── 11. render_drawing_svg も has_paper_layout を返す ────────────────────────────

@pytest.mark.parametrize("paper, expected", [(True, True), (False, False)])
def test_render_drawing_svg_reports_has_paper_layout(paper, expected):
    data = _make_diff_dxf(paper=paper)
    assert render_drawing_svg(data).has_paper_layout is expected
    assert render_drawing_svg(data, layout_name=AUTO_LAYOUT).has_paper_layout is expected


# ── 12. 切替の選択肢 → layout_name ────────────────────────────────────────────────

@pytest.mark.parametrize("label, expected", [
    (SPACE_PAPER_LABEL, AUTO_LAYOUT),
    (SPACE_MODEL_LABEL, None),
    (None, AUTO_LAYOUT),
    ("未知の値", AUTO_LAYOUT),
])
def test_layout_for_space(label, expected):
    assert layout_for_space(label) is expected


# ── 14. VIEWPORT の画層の ON/OFF は描画に効かない（前提の固定） ─────────────────────

def test_viewports_layer_visibility_does_not_change_what_ezdxf_draws():
    on = render_layers_svg(_make_diff_dxf(), collect_texts=True, layout_name=AUTO_LAYOUT)
    off = render_layers_svg(_make_diff_dxf(viewports_layer_off=True), collect_texts=True, layout_name=AUTO_LAYOUT)
    assert _texts_by_layer(on) == _texts_by_layer(off)
    assert "IN-ADDED" in _texts_by_layer(off)["ADDED"]


# ── 13. 実データ ────────────────────────────────────────────────────────────────

def _find_sample(name):
    """sample-dxf 配下をファイル名で再帰探索する（見つからなければ失敗。skip しない）。"""
    for dirpath, dirnames, filenames in os.walk(_SAMPLE_POOL):
        dirnames.sort()
        if name in filenames:
            return os.path.join(dirpath, name)
    raise AssertionError(f'{name} が {_SAMPLE_POOL} 配下（再帰）に無い（データ欠落）')


def test_real_icadsx_diff_shows_the_drawing_numbers_of_both_frames_on_paper():
    path_old = _find_sample('EE5322-455-07A.dxf')
    path_new = _find_sample('EE5322-455-14A.dxf')
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'EE5322-455-14A_vs_EE5322-455-07A.dxf')
        ok, _counts_ = compare_dxf_files_and_generate_dxf(path_old, path_new, out)
        assert ok
        with open(out, 'rb') as f:
            data = f.read()
    paper = render_layers_svg(data, collect_texts=True, layout_name=AUTO_LAYOUT)
    assert paper.layout_name == PAPER_LAYOUT_NAME and paper.has_paper_layout
    by_layer = _texts_by_layer(paper)
    assert 'EE5322-455-14A' in by_layer['ADDED']
    assert 'EE5322-455-07A' in by_layer['DELETED']
    model = _texts_by_layer(render_layers_svg(data, collect_texts=True))
    assert not any('EE5322-455-14A' in t for t in model.get('ADDED', set()))  # 図面枠はモデル空間に無い
