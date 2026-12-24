"""
不具合（2026-12-24）: 半角空白を含む全角の MTEXT が viewer で2行に折り返され、行間（0.6）が狭いので上下の文字が重なった
（例: EE5283-300-30D の「ＤＣ回路のニュートラル側 電線」「ＵＬ１２７７ ＴＣ」、EE5610-307D の「He Comp.Neighborhood」）。
原因は、ezdxf の描画が字間係数 `\\T` を読み飛ばし、全角の送りもフォントの幅（1.39）だったため、文字列が MTEXT の幅を超えたこと。
保証すること: ICAD SX が書く幅（1.0625 × 1.2 × 文字数 × 高さ × `\\W`）の中に1行で描かれる。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf
from ezdxf.addons.drawing import Frontend, RenderContext, recorder

from model.cad_text import CadTextFrontend
from model.dxf_preview import find_cjk_font

HEIGHT = 3.2
FACTOR = 0.816497
TEXT = "ＵＬ１２７７ ＴＣ"


def _height_and_width(frontend):
    font_name = find_cjk_font()
    doc = ezdxf.new("R2010")
    doc.styles.get("Standard").dxf.font = font_name
    box_width = 1.0625 * 1.2 * len(TEXT) * HEIGHT * FACTOR  # ICAD SX が書く MTEXT の幅
    doc.modelspace().add_mtext("\\A1;\\W%f;\\T%f;%s" % (FACTOR, FACTOR, TEXT), dxfattribs={
        "insert": (0, 0), "char_height": HEIGHT, "width": box_width, "attachment_point": 5,
        "line_spacing_factor": 0.6})
    backend = recorder.Recorder()
    frontend(RenderContext(doc), backend).draw_layout(doc.modelspace())
    box = backend.player().bbox()
    return box.extmax.y - box.extmin.y, box.extmax.x - box.extmin.x, box_width


def test_text_is_drawn_on_one_line_inside_its_box():
    height, width, box_width = _height_and_width(CadTextFrontend)
    assert height < 1.5 * HEIGHT, "2行に折り返されています"
    assert width < box_width


def test_the_case_really_wraps_with_the_default_frontend():
    """上のテストが空振りしていないことの確認（ezdxf の既定の描画では2行になる条件である）。"""
    height, _, _ = _height_and_width(Frontend)
    assert height > 1.5 * HEIGHT
