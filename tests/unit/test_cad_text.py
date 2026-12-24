"""
このテストが守るもの: model/cad_text.py が、viewer の文字を元の CAD の字送り（全角 1.2 × 高さ × 幅係数 × 字間係数）で描き、
半角だけの文字列の描き方は変えないこと。合成DXF（ezdxf.new()）だけで検証する（実データ不要）。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ezdxf
import pytest
from ezdxf.addons.drawing import Frontend, RenderContext, recorder
from ezdxf.enums import TextEntityAlignment

from model.cad_text import CadTextEngine, CadTextFrontend, FULL_ADVANCE, half_form, half_scale, layout_runs
from model.dxf_preview import find_cjk_font

HEIGHT = 3.0


@pytest.fixture(scope="module")
def font_name():
    name = find_cjk_font()
    assert name, "同梱フォントが見つからない"
    return name


@pytest.fixture(scope="module")
def font(font_name):
    return CadTextEngine().get_font(ezdxf.fonts.fonts.get_font_face(font_name))


def _new_doc(font_name):
    doc = ezdxf.new("R2010")
    doc.styles.get("Standard").dxf.font = font_name
    return doc


def _extents(doc, frontend=CadTextFrontend):
    """モデル空間を描いて、描かれた図形の範囲（minx, miny, maxx, maxy）を返す。"""
    backend = recorder.Recorder()
    frontend(RenderContext(doc), backend).draw_layout(doc.modelspace())
    box = backend.player().bbox()
    return box.extmin.x, box.extmin.y, box.extmax.x, box.extmax.y


def _width(doc, frontend=CadTextFrontend):
    x0, _, x1, _ = _extents(doc, frontend)
    return x1 - x0


def _mtext(font_name, content, width=0.0, attachment=1):
    doc = _new_doc(font_name)
    doc.modelspace().add_mtext(content, dxfattribs={
        "insert": (0, 0), "char_height": HEIGHT, "width": width, "attachment_point": attachment,
        "line_spacing_factor": 0.6})
    return doc


def test_full_width_advance_is_1_2_times_height_and_tracking(font):
    for tracking in (1.0, 0.8):
        _, width = layout_runs("漢字ＡＢ", font, HEIGHT, tracking)
        assert width == pytest.approx(4 * FULL_ADVANCE * HEIGHT * tracking)


def test_half_width_only_text_is_one_run_without_scaling(font):
    """半角だけで字間係数が1の文字列は、1区間・倍率1（描き方が変わらない）。"""
    text = "  CN-IF2 (BK) "
    runs, width = layout_runs(text, font, HEIGHT)
    assert runs == [(text, 0.0, 1.0)]
    assert width == pytest.approx(font.text_width_ex(text, HEIGHT))


def test_half_width_is_never_wider_than_the_font(font):
    assert half_scale(font, 2.0) == 1.0
    assert half_scale(font, 0.5) < 1.0


def test_full_width_alnum_uses_half_glyph_centered_in_the_cell(font):
    runs, _ = layout_runs("Ａ", font, HEIGHT)
    (glyph, x, scale), = runs
    cell = FULL_ADVANCE * HEIGHT
    drawn = font.text_width_ex("A", HEIGHT) * scale
    assert glyph == "A" and scale <= 1.0
    assert x == pytest.approx((cell - drawn) / 2)


def test_full_width_tilde_is_not_converted():
    assert half_form("～") == "～"
    assert half_form("Ａ") == "A" and half_form("（") == "("
    assert half_form("漢") == "漢"


def test_ideographic_space_advances_without_drawing(font):
    runs, width = layout_runs("　", font, HEIGHT)
    assert runs == [] and width == pytest.approx(FULL_ADVANCE * HEIGHT)


def test_mtext_width_and_tracking_codes_are_applied(font_name):
    """ICAD SX の書き方（`\\W` と `\\T`）の全角文字列は、幅が 1.2 × 高さ × 文字数 × W × T になる。"""
    w = t = 0.816497
    doc = _mtext(font_name, "\\A1;\\W%f;\\T%f;漢漢漢漢漢漢" % (w, t))
    expected = 6 * FULL_ADVANCE * HEIGHT * w * t
    assert _width(doc) == pytest.approx(expected, rel=0.03)
    # ezdxf の既定の描画は \T を読み飛ばすので、約1.4倍になる（このテストが空振りしていないことの確認）
    assert _width(doc, Frontend) > expected * 1.3


def test_tracking_can_change_inside_one_mtext(font_name):
    narrow = _width(_mtext(font_name, "\\T0.5;漢漢漢漢"))
    mixed = _width(_mtext(font_name, "\\T0.5;漢漢\\T1.0;漢漢"))
    wide = _width(_mtext(font_name, "\\T1.0;漢漢漢漢"))
    assert narrow < mixed < wide


def test_tracking_does_not_leak_to_the_next_entity(font_name):
    """MTEXT の字間係数は、その文字を描く間だけ効く。"""
    doc = _mtext(font_name, "\\T0.5;漢漢")
    doc.modelspace().add_text("漢漢漢漢", dxfattribs={"insert": (0, -20), "height": HEIGHT})
    assert _width(doc) == pytest.approx(4 * FULL_ADVANCE * HEIGHT, rel=0.05)


@pytest.mark.parametrize("align,edge", [
    (TextEntityAlignment.LEFT, 0.0),
    (TextEntityAlignment.CENTER, 0.5),
    (TextEntityAlignment.RIGHT, 1.0),
])
def test_text_alignment_uses_the_cad_width(font_name, align, edge):
    """左寄せ・中央寄せ・右寄せの TEXT は、挿入点が CAD の幅の左端・中央・右端になる。"""
    doc = _new_doc(font_name)
    doc.modelspace().add_text("漢漢漢漢", dxfattribs={"height": HEIGHT}).set_placement((100, 0), align=align)
    x0, _, x1, _ = _extents(doc)
    assert x0 + (x1 - x0) * edge == pytest.approx(100, abs=0.4)


def test_text_width_factor_is_applied(font_name):
    doc = _new_doc(font_name)
    doc.modelspace().add_text("漢漢漢漢", dxfattribs={"height": HEIGHT, "insert": (0, 0), "width": 0.5})
    assert _width(doc) == pytest.approx(4 * FULL_ADVANCE * HEIGHT * 0.5, rel=0.05)


def test_fitted_text_keeps_its_two_end_points(font_name):
    doc = _new_doc(font_name)
    doc.modelspace().add_text("漢漢漢漢", dxfattribs={"height": HEIGHT}).set_placement(
        (0, 0), (50, 0), align=TextEntityAlignment.FIT)
    x0, _, x1, _ = _extents(doc)
    assert 0 <= x0 < 1.0 and 49.0 < x1 <= 50  # 字形の左右の余白の分だけ内側


def test_oblique_code_is_kept(font_name):
    upright = _width(_mtext(font_name, "\\W1.0;IIII"))
    slanted = _width(_mtext(font_name, "\\Q20;IIII"))
    assert slanted > upright
