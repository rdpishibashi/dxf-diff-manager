"""
このテストが守るもの: 差分DXFのブラウザ内プレビュー（model/dxf_preview.py）が、
5つのレイヤーを共通の座標系で重ね、自己完結HTMLとして返すこと。
合成DXF（ezdxf.new()）だけで検証する（実データ不要）。
"""

import io
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ezdxf
import pytest

from model import dxf_preview
from model.dxf_preview import (AUTO_LAYOUT, PAPER_LAYOUT_NAME, PREVIEW_LAYERS, build_viewer_html, render_drawing_svg,
                               render_layers_svg)

ALL_LAYERS = [name for name, _, _ in PREVIEW_LAYERS]


def _make_dxf(layers_with_entities, off_layers=(), mtext=None):
    """指定レイヤーに線を1本ずつ置いた差分DXF風のバイト列を作る。"""
    doc = ezdxf.new("R2010")
    for i, name in enumerate(layers_with_entities):
        doc.layers.add(name)
        doc.modelspace().add_line((i * 10, 0), (i * 10 + 5, 5), dxfattribs={"layer": name, "color": 4})
    for name in off_layers:
        doc.layers.get(name).off()  # OFF のレイヤー（差分DXFの UNCHANGED_OFFSET_OLD など）も描けること
    if mtext:
        doc.layers.add("UNCHANGED") if "UNCHANGED" not in doc.layers else None
        doc.modelspace().add_mtext(mtext, dxfattribs={"layer": "UNCHANGED", "insert": (0, 20), "char_height": 2.5})
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def test_all_five_layers_rendered_with_common_view_box_even_when_layer_off():
    """DXF上でOFFのレイヤーも描画され、全レイヤーが同一のviewBox（共通render_box）で重なる。"""
    data = _make_dxf(ALL_LAYERS, off_layers=ALL_LAYERS)
    result = render_layers_svg(data)
    assert not result.empty
    assert [layer.name for layer in result.layers] == ALL_LAYERS
    assert all(layer.count == 1 and layer.inner_svg for layer in result.layers)
    html_text = build_viewer_html(result)
    # 外側SVGのviewBoxは1つだけ（レイヤーごとの<svg>が混ざらない）
    assert html_text.count("<svg") == 1
    assert result.view_box[0] > 0 and result.view_box[1] > 0


def test_css_class_names_do_not_collide_between_layers():
    """各レイヤーのクラス名にレイヤー固有の接頭辞が付き、レイヤー間で衝突しない。"""
    result = render_layers_svg(_make_dxf(ALL_LAYERS))
    prefixes = []
    for index, layer in enumerate(result.layers):
        classes = set(re.findall(r'class="(\w+)"', layer.inner_svg)) - {"layer"}
        assert classes, layer.name
        assert all(c.startswith(f"L{index}C") for c in classes), (layer.name, classes)
        prefixes.append(f"L{index}C")
    assert len(set(prefixes)) == len(ALL_LAYERS)


def test_missing_offset_layers_are_disabled_not_error():
    """オフセット検出なし（OFFSET層がDXFに無い）でも例外にならず、該当2層は件数0で無効表示になる。"""
    result = render_layers_svg(_make_dxf(["ADDED", "DELETED", "UNCHANGED"]))
    counts = {layer.name: layer.count for layer in result.layers}
    assert counts["UNCHANGED_OFFSET_NEW"] == 0 and counts["UNCHANGED_OFFSET_OLD"] == 0
    html_text = build_viewer_html(result)
    assert len(re.findall(r'<input type="checkbox" data-layer="[A-Z_]+" disabled>', html_text)) == 2


def test_empty_layer_among_filled_layers_does_not_break():
    """削除0件のような空レイヤーが混ざっても、他レイヤーは描画される。"""
    result = render_layers_svg(_make_dxf(["ADDED", "UNCHANGED"]))
    deleted = next(layer for layer in result.layers if layer.name == "DELETED")
    assert deleted.count == 0 and deleted.inner_svg == ""
    assert not result.empty


def test_identical_files_only_unchanged_layer():
    """同一ファイル比較（差分0、UNCHANGEDのみ）でも描画できる。"""
    result = render_layers_svg(_make_dxf(["UNCHANGED"]))
    assert not result.empty
    assert [layer.count for layer in result.layers if layer.name == "UNCHANGED"] == [1]


def test_zero_entities_returns_empty_result_and_message():
    """エンティティ0件のDXFは例外にせず empty=True で「描画対象なし」を返す。"""
    result = render_layers_svg(_make_dxf([]))
    assert result.empty
    assert "描画対象のエンティティがありません" in build_viewer_html(result)


def test_entities_on_non_preview_layers_only_is_empty():
    """プレビュー対象外のレイヤーにしか図形が無い場合も empty 扱い。"""
    result = render_layers_svg(_make_dxf(["OTHER_A", "OTHER_B"]))
    assert result.empty


def test_html_has_no_external_references():
    """HTMLは自己完結で、外部URL（SVG名前空間を除く）を含まない。CDNに依存しない設計の保証。"""
    html_text = build_viewer_html(render_layers_svg(_make_dxf(ALL_LAYERS)))
    urls = [u for u in re.findall(r"https?://[^\"' )<]+", html_text) if u != "http://www.w3.org/2000/svg"]
    assert urls == []
    assert "<script src" not in html_text and "<link " not in html_text


def test_input_bytes_not_modified_by_font_replacement():
    """日本語フォント差し替えは読み込んだdocのコピーに対してのみ行い、元のDXFバイト列は変えない。"""
    data = _make_dxf(ALL_LAYERS)
    before = bytes(data)
    render_layers_svg(data)
    assert data == before


def test_without_cjk_font_returns_none_and_still_renders(monkeypatch):
    """日本語フォントが見つからない環境では cjk_font=None で描画は継続し、HTMLに注意書きが出る。"""
    monkeypatch.setattr(dxf_preview, "find_cjk_font", lambda: None)
    result = render_layers_svg(_make_dxf(ALL_LAYERS, mtext="日本語テキスト"))
    assert result.cjk_font is None and not result.empty
    assert "日本語フォントが見つからない" in build_viewer_html(result)


def test_japanese_mtext_is_drawn_when_cjk_font_available():
    """日本語フォントがある環境では日本語MTEXTが描画される（UNCHANGEDレイヤーの図形が線1本より増える）。"""
    if dxf_preview.find_cjk_font() is None:
        pytest.skip("この環境には日本語フォントが無い（Cloudでは packages.txt で導入）")
    with_text = render_layers_svg(_make_dxf(["UNCHANGED"], mtext="日本語テキスト"))
    without = render_layers_svg(_make_dxf(["UNCHANGED"]))
    unchanged = lambda r: next(l for l in r.layers if l.name == "UNCHANGED")
    assert len(unchanged(with_text).inner_svg) > len(unchanged(without).inner_svg)


# ---------------------------------------------------------------------------
# 他図面の表示（render_drawing_svg / build_viewer_html(layer_panel=False)）と全画面ボタン
# ---------------------------------------------------------------------------

def _make_plain_dxf(hidden_layer=None, frozen_layer=None):
    """可視の線1本（画層 VISIBLE）と、非表示（off/frozen）の画層の線を持つ普通の DXF。"""
    doc = ezdxf.new("R2010")
    doc.layers.add("VISIBLE", color=1)
    doc.modelspace().add_line((0, 0), (10, 10), dxfattribs={"layer": "VISIBLE"})
    for name, mode in ((hidden_layer, "off"), (frozen_layer, "freeze")):
        if name:
            layer = doc.layers.add(name)
            doc.modelspace().add_line((1000, 1000), (2000, 2000), dxfattribs={"layer": name})
            getattr(layer, mode)()
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def test_render_drawing_svg_single_layer_with_own_class_prefix():
    """他図面は1枚の SVG（data-layer="DRAWING"）になり、クラス名は D0C 接頭辞を持つ。"""
    result = render_drawing_svg(_make_plain_dxf())
    assert not result.empty
    assert [layer.name for layer in result.layers] == ["DRAWING"]
    assert result.layers[0].count == 1
    assert 'data-layer="DRAWING"' in result.layers[0].inner_svg
    classes = set(re.findall(r'class="(\w+)"', result.layers[0].inner_svg)) - {"layer"}
    assert classes and all(c.startswith("D0C") for c in classes)
    assert result.view_box[0] > 0 and result.view_box[1] > 0


def test_render_drawing_svg_skips_off_and_frozen_layers():
    """DXF 上で非表示（off/frozen）の画層は描かれない（描かれると描画範囲が遠方まで広がる）。"""
    plain = render_drawing_svg(_make_plain_dxf())
    hidden = render_drawing_svg(_make_plain_dxf(hidden_layer="HID", frozen_layer="FRZ"))
    assert hidden.view_box == plain.view_box


def test_render_drawing_svg_empty_dxf_is_empty():
    """エンティティが無い DXF は empty で、viewer は『描画対象のエンティティがありません』になる。"""
    result = render_drawing_svg(_make_dxf([]))
    assert result.empty
    assert "描画対象のエンティティがありません" in build_viewer_html(result, layer_panel=False)


def test_render_drawing_svg_does_not_modify_input_bytes():
    """他図面の描画でも、元の DXF バイト列は変更しない。"""
    data = _make_plain_dxf()
    before = bytes(data)
    render_drawing_svg(data)
    assert data == before


def test_layer_panel_false_has_only_operations():
    """layer_panel=False の左パネルは操作（全体表示・全画面・別ウィンドウ）だけで、プリセットとレイヤー一覧を出さない。
    ズーム感度のスライダー（`<input type="range">`）は操作の一部として出る（2026-11-22）。"""
    html_text = build_viewer_html(render_drawing_svg(_make_plain_dxf()), layer_panel=False)
    assert "<button data-preset" not in html_text and "data-layer=\"DRAWING\"" in html_text
    assert '<input type="checkbox" data-layer' not in html_text
    assert 'id="fit"' in html_text and 'id="fs"' in html_text and 'id="pop"' in html_text
    assert "ホイール" in html_text


def test_layer_panel_true_keeps_layers_and_has_fullscreen():
    """既定（layer_panel=True）は従来どおりプリセット・レイヤー一覧を持ち、全画面・別ウィンドウボタンも持つ。
    ズーム感度のスライダー（`<input type="range">`）は操作の一部として出る（2026-11-22）。"""
    html_text = build_viewer_html(render_layers_svg(_make_dxf(ALL_LAYERS)))
    assert "<button data-preset" in html_text and '<input type="checkbox" data-layer' in html_text
    assert 'id="fit"' in html_text and 'id="fs"' in html_text and 'id="pop"' in html_text
    assert "#wrap:fullscreen{height:100vh !important}" in html_text


def test_offset_layers_are_labeled_hosei_in_the_layer_list():
    """レイヤー一覧のオフセット2行の表示名は「オフセットNEW補正」「オフセットOLD補正」（2026-12-03 ユーザー指示。
    4プロジェクトの viewer で共通。旧「オフセット一致（…座標）」に戻さない）。"""
    labels = {name: label for name, label, _ in PREVIEW_LAYERS}
    assert labels["UNCHANGED_OFFSET_NEW"] == "オフセットNEW補正"
    assert labels["UNCHANGED_OFFSET_OLD"] == "オフセットOLD補正"
    html_text = build_viewer_html(render_layers_svg(_make_dxf(ALL_LAYERS)))
    assert "オフセットNEW補正" in html_text and "オフセットOLD補正" in html_text
    assert "座標）" not in html_text


# ---------------------------------------------------------------------------
# ペーパースペースのレイアウトを描く（render_drawing_svg(layout_name=...)）
# ---------------------------------------------------------------------------

PAPER_LAYOUT = PAPER_LAYOUT_NAME


def _make_paper_layout_dxf(paper_content=True):
    """モデル空間に線と文字 MODEL-TEXT、ペーパースペース「ICADSX Layout」に枠の線と文字 FRAME-TEXT と、
    モデル空間を映す VIEWPORT を持つ DXF。paper_content=False なら、レイアウトは作るが何も置かない。"""
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 50))
    msp.add_text("MODEL-TEXT", height=5, dxfattribs={"insert": (10, 10)})
    paper = doc.layouts.new(PAPER_LAYOUT)
    if paper_content:
        paper.add_line((0, 0), (400, 0))
        paper.add_text("FRAME-TEXT", height=5, dxfattribs={"insert": (20, 200)})
        paper.add_viewport(center=(150, 100), size=(200, 100), view_center_point=(50, 25), view_height=100)
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def test_render_drawing_svg_default_draws_model_space_only_even_with_paper_layout():
    """layout_name を渡さなければ、ペーパースペースがあってもモデル空間だけを描く（DXF-diff-manager の他図面の表示・
    HostPL-comparer の図面 viewer の既存の動き。ICADSX の図面で図面枠が出ない件は layout_name で対応する）。"""
    result = render_drawing_svg(_make_paper_layout_dxf(), collect_texts=True)
    assert [t["t"] for t in result.texts] == ["MODEL-TEXT"]
    assert result.layers[0].count == 2  # モデル空間の図形数（線と文字）


def test_render_drawing_svg_paper_layout_draws_frame_and_viewport_content_with_search_index():
    """layout_name にペーパースペース名を渡すと、そのレイアウトの文字（図面枠・図面情報）と、VIEWPORT 越しに映る
    モデル空間の文字の両方が描かれ、索引に入り、輪郭に data-t が付く（検索で赤くできる）。"""
    result = render_drawing_svg(_make_paper_layout_dxf(), collect_texts=True, layout_name=PAPER_LAYOUT)
    assert not result.empty
    assert sorted(t["t"] for t in result.texts) == ["FRAME-TEXT", "MODEL-TEXT"]
    tagged = set(re.findall(r'data-t="(\d+)"', result.layers[0].inner_svg))
    assert tagged == {str(i) for i in range(len(result.texts))}


def test_render_drawing_svg_unknown_layout_name_raises():
    """存在しないレイアウト名は例外にする（呼び出し側が存在を確かめてから渡す）。"""
    with pytest.raises(Exception):
        render_drawing_svg(_make_paper_layout_dxf(), layout_name="NO SUCH LAYOUT")


def test_render_drawing_svg_auto_layout_draws_icadsx_layout_and_reports_its_name():
    """AUTO_LAYOUT は「ICADSX Layout」があればそれを描き（図面枠・図面情報＋VIEWPORT 内のモデル空間）、描いた名前を返す。
    DXF-diff-manager の他図面の表示・HostPL-comparer・DXF-browser-viewer が使う（DXF-viewer と同じ規則）。"""
    result = render_drawing_svg(_make_paper_layout_dxf(), collect_texts=True, layout_name=AUTO_LAYOUT)
    assert result.layout_name == PAPER_LAYOUT and not result.empty
    assert sorted(t["t"] for t in result.texts) == ["FRAME-TEXT", "MODEL-TEXT"]


def test_render_drawing_svg_auto_layout_without_icadsx_layout_is_model_space_same_as_default():
    """「ICADSX Layout」が無い図面は、AUTO_LAYOUT でも従来（既定）と同じモデル空間の出力（layout_name は None）。"""
    data = _make_plain_dxf()
    auto = render_drawing_svg(data, layout_name=AUTO_LAYOUT)
    default = render_drawing_svg(data)
    assert auto.layout_name is None and default.layout_name is None
    assert auto.layers[0].inner_svg == default.layers[0].inner_svg and auto.view_box == default.view_box


def test_render_drawing_svg_auto_layout_falls_back_to_model_space_when_paper_layout_is_empty():
    """「ICADSX Layout」に描くものが無ければ、モデル空間で描き直す（図面が真っ白にならない）。"""
    result = render_drawing_svg(_make_paper_layout_dxf(paper_content=False), collect_texts=True, layout_name=AUTO_LAYOUT)
    assert result.layout_name is None and not result.empty
    assert [t["t"] for t in result.texts] == ["MODEL-TEXT"]


def test_render_drawing_svg_explicit_layout_name_is_reported_and_default_is_none():
    data = _make_paper_layout_dxf()
    assert render_drawing_svg(data, layout_name=PAPER_LAYOUT).layout_name == PAPER_LAYOUT
    assert render_drawing_svg(data).layout_name is None


def test_extra_html_and_side_top_html_only_insert_text():
    """レビュー書き込みの差し込み口: 既定の HTML は変わらず、指定した文字列は左パネルの先頭と viewer の JS の直前にだけ入る。"""
    result = render_layers_svg(_make_dxf(["ADDED", "DELETED"]))
    plain = build_viewer_html(result)
    added = build_viewer_html(result, extra_html="<!--extra-->", side_top_html="<!--side-->")
    assert added.replace("<!--extra-->", "").replace("<!--side-->", "") == plain
    assert added.index('<div id="side"') < added.index("<!--side-->") < added.index("<h4>表示プリセット</h4>")
    assert added.index("<!--extra-->") < added.rindex("<script>")


def test_transform_maps_dxf_coordinates_to_svg_view_box():
    """`PreviewResult.transform`（DXF → SVG の行列）で、DXF の点が描いた SVG の中に写る。描くものが無ければ None。"""
    from ezdxf.math import Matrix44, Vec3

    result = render_layers_svg(_make_dxf(["ADDED"]))  # (0,0)-(5,5) の線1本
    m = Matrix44(result.transform)
    w, h = result.view_box
    start, end = m.transform(Vec3(0, 0, 0)), m.transform(Vec3(5, 5, 0))
    assert -1 <= start.x <= w + 1 and -1 <= start.y <= h + 1
    assert -1 <= end.x <= w + 1 and -1 <= end.y <= h + 1
    assert end.x > start.x and end.y < start.y  # DXF の右上は SVG では右・上（y は下向き）
    assert render_layers_svg(_make_dxf([])).transform is None


def test_viewer_accepts_a_view_range_from_outside():
    """書き込みの一覧はその場所へ拡大する。viewer は表示範囲を内部に持つので、受け口（`dxfview`）が要る。"""
    from model.dxf_preview import _VIEWER_JS
    assert "svg.addEventListener('dxfview',function(e){vb=e.detail.slice();apply();});" in _VIEWER_JS
