"""
viewer の文字を、元の CAD の字送りで描く（モデル層。ezdxf と標準ライブラリだけ。streamlit・Qt・config に依存しない）

背景: ULVAC の図面（ICAD SX 出力）は SHX フォント（txt・extfont2）を前提にしている。viewer は別のフォントで描くので、
全角1文字の送りが CAD（1.2 × 高さ × 幅係数）より広い（IPAex ゴシックは 1.39）。さらに ICAD SX は文字の幅を
`\\W`（幅係数）と `\\T`（字間係数）に分けて書き、ezdxf の描画は `\\T` を読み飛ばすため、全角の文字列は本来の約1.4倍の幅になり、
枠や表のセルをはみ出し、MTEXT の幅を超えた行が折り返されて重なる。

ここでは、描画に使う文字エンジン（`CadTextEngine`）の幅と字形の位置を CAD の規則にする。

- 全角（East Asian Width が F・W。A はフォントが全角の幅で持つもの）: 送りは 1.2 × 高さ × `\\T`。1文字ずつ置く
- 全角の英数字・記号（U+FF01〜U+FF5D）: 半角の字形を、全角の送りのセルの中央に置く（「～」は上に寄るので変換しない）
- 半角: 横倍率 `min(1, k × \\T)`。k はそのフォントの半角の平均送りを、高さ × 1.0 に合わせる係数。今より広げない
- 幅係数（`\\W`、TEXT の width）は呼び出し側の変換行列で掛かる

変わるのは描画だけで、DXF の文字列・検索の索引の文字列は変えない。使い方は `Frontend` の代わりに `CadTextFrontend` を使うだけ。
"""

import unicodedata
from typing import List, Tuple

from ezdxf.addons.drawing import Frontend
from ezdxf.addons.drawing.mtext_complex import ComplexMTextRenderer, TextRenderer
from ezdxf.addons.drawing.unified_text_renderer import UnifiedTextRenderer
from ezdxf.math import Matrix44
from ezdxf.tools import text_layout

# 全角1文字の送り（文字の高さの倍数）。実データの取り消し線の長さから実測した CAD の値
FULL_ADVANCE = 1.2
# 半角の字形に置き換えた全角英数字が、セルに対して占める幅の上限
HALF_GLYPH_FILL = 0.96
# East Asian Width が A（あいまい）の文字を全角とみなす、フォントの字形の送りの下限（高さの倍数）
_AMBIGUOUS_FULL_MIN = 1.2


def half_form(char: str) -> str:
    """描画に使う字形を返す。全角の英数字・記号は半角にする（「～」U+FF5E は上に寄るので変えない）。"""
    code = ord(char)
    return chr(code - 0xFEE0) if 0xFF01 <= code < 0xFF5E else char


def _is_full(char: str, font, cap_height: float) -> bool:
    width = unicodedata.east_asian_width(char)
    if width in ("F", "W"):
        return True
    return width == "A" and font.text_width_ex(char, cap_height) >= _AMBIGUOUS_FULL_MIN * cap_height


def half_scale(font, tracking: float) -> float:
    """半角の文字（と空白）に掛ける横倍率。"""
    average = (font.text_width_ex("0", 1.0) + font.text_width_ex("A", 1.0)) / 2.0
    if average <= 0:
        return 1.0
    return min(1.0, tracking / average)


def layout_runs(text: str, font, cap_height: float, tracking: float = 1.0) -> Tuple[List[tuple], float]:
    """文字列を、まとめて描ける区間に分ける。幅係数を掛ける前の座標で返す。

    戻り値: ([(描く文字列, x, 横倍率), ...], 全体の幅)。半角の連なりは1区間、全角は1文字が1区間（空白は区間にしない）。
    """
    runs: List[tuple] = []
    x = 0.0
    pending = ""
    narrow = None

    def flush():
        nonlocal x, pending, narrow
        if not pending:
            return
        if narrow is None:
            narrow = half_scale(font, tracking)
        if pending.strip():
            runs.append((pending, x, narrow))
        x += font.text_width_ex(pending, cap_height) * narrow
        pending = ""

    for char in text:
        if not _is_full(char, font, cap_height):
            pending += char
            continue
        flush()
        cell = FULL_ADVANCE * cap_height * tracking
        glyph = half_form(char)
        natural = 0.0 if glyph.isspace() else font.text_width_ex(glyph, cap_height)
        if natural > 0:
            scale = cell / natural
            if glyph != char:  # 半角の字形は引き伸ばさない
                scale = min(1.0, HALF_GLYPH_FILL * scale)
            runs.append((glyph, x + (cell - natural * scale) / 2.0, scale))
        x += cell
    flush()
    return runs, x


class CadTextEngine(UnifiedTextRenderer):
    """文字の幅と字形の位置を CAD の字送りで返す文字エンジン。

    `tracking` は MTEXT の字間係数（`\\T`）で、その文字を描く間だけ設定する。状態を持つので Frontend ごとに1つ作る。
    """

    def __init__(self) -> None:
        super().__init__()
        self.tracking = 1.0

    def get_text_line_width(self, text, font_face, cap_height: float = 1.0) -> float:
        return layout_runs(text, self.get_font(font_face), cap_height, self.tracking)[1]

    def get_text_glyph_paths(self, text, font_face, cap_height: float = 1.0):
        font = self.get_font(font_face)
        paths = []
        for run, x, scale in layout_runs(text, font, cap_height, self.tracking)[0]:
            glyphs = font.text_glyph_paths(run, cap_height)
            if x or scale != 1.0:
                matrix = Matrix44.scale(scale, 1.0, 1.0) @ Matrix44.translate(x, 0.0, 0.0)
                for glyph in glyphs:
                    glyph.transform_inplace(matrix)
            paths.extend(glyphs)
        return paths


class _TrackedTextRenderer(TextRenderer):
    """MTEXT の1語を描く間だけ、文字エンジンに字間係数を設定する。"""

    def __init__(self, *args, engine: CadTextEngine, tracking: float):
        super().__init__(*args)
        self._engine = engine
        self._tracking = tracking

    def render(self, left, bottom, right, top, m=None):
        self._engine.tracking = self._tracking
        try:
            super().render(left, bottom, right, top, m)
        finally:
            self._engine.tracking = 1.0


class _CadMTextRenderer(ComplexMTextRenderer):
    """書式付き MTEXT の語と空白の幅を CAD の字送りにする（行の折り返しと位置合わせもこの幅で決まる）。"""

    def __init__(self, ctx, backend, properties, engine: CadTextEngine):
        super().__init__(ctx, backend, properties)
        self._engine = engine

    def word(self, text, ctx):
        properties = self.new_text_properties(self._properties, ctx)
        font = self._engine.get_font(ctx.font_face)
        width = layout_runs(text, font, ctx.cap_height, ctx.char_tracking_factor)[1] * ctx.width_factor
        renderer = _TrackedTextRenderer(
            text, ctx.cap_height, ctx.width_factor, ctx.oblique, properties, self._backend,
            engine=self._engine, tracking=ctx.char_tracking_factor,
        )
        return text_layout.Text(
            width=width, height=ctx.cap_height, valign=text_layout.CellAlignment(ctx.align),
            stroke=self.get_stroke(ctx), renderer=renderer,
        )

    def space_width(self, ctx):
        font = self._engine.get_font(ctx.font_face)
        return super().space_width(ctx) * half_scale(font, ctx.char_tracking_factor)


class CadTextFrontend(Frontend):
    """`ezdxf.addons.drawing.Frontend` と同じ使い方で、文字を CAD の字送りで描く。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pipeline.text_engine = CadTextEngine()

    def draw_complex_mtext(self, mtext, properties) -> None:
        renderer = _CadMTextRenderer(self.ctx, self.pipeline, properties, self.pipeline.text_engine)
        columns = renderer.layout_engine(mtext)
        columns.place(align=text_layout.LayoutAlignment(mtext.dxf.attachment_point))
        columns.render(mtext.ucs().matrix)
