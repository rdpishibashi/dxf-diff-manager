"""図面 viewer に書き込みの層を重ねる部品（streamlit 依存のビュー層）。

viewer の HTML（`build_viewer_html()`）に `review_html_parts()` の2つの文字列を差し込み（左パネルの先頭には ON/OFF
ボタン。道具と一覧は図面の右のパネル）、`mount_review_viewer()` で
iframe として表示する。画面の操作のたびに、書き込みの一覧（SVG 座標）が `on_message` に渡る。
JS・CSS は `view/assets/review_*`。正本は DXF-diff-manager で、DXF-browser-viewer はバイト一致のコピー。
"""
import json
from functools import lru_cache
from pathlib import Path

import streamlit as st

from model.review_markup import COLORS

ASSET_DIR = Path(__file__).resolve().parent / "assets"
_TOOLS = [("move", "移動・選択"), ("cloud", "雲"), ("rect", "四角"), ("ellipse", "丸"),
          ("arrow", "矢印"), ("pen", "ペン"), ("text", "文字")]
_COLOR_LABELS = {"red": "赤", "orange": "橙", "yellow": "黄", "green": "緑"}


@lru_cache(maxsize=None)
def _read_asset(name):
    return (ASSET_DIR / name).read_text(encoding="utf-8")


def review_panel_html(status_controls: bool) -> str:
    """左パネルに置く「書き込み」の ON/OFF ボタンと、書き込みの右パネル（道具と一覧）。右パネルは JS が図面の右へ移す。
    status_controls=True で、対応済みの切り替えと作成者の表示を出す。"""
    tools = "".join(f'<button data-rv-tool="{key}">{label}</button>' for key, label in _TOOLS)
    colors = "".join(
        f'<button class="rv-swatch" data-rv-color="{key}" title="{_COLOR_LABELS[key]}" aria-label="{_COLOR_LABELS[key]}" '
        f'style="background:{screen}"></button>' for key, (_aci, screen) in COLORS.items())
    status = ('<div><button data-rv-status disabled>対応済みにする</button></div>'
              '<label><input type="checkbox" data-rv-hide-done><span>対応済みを隠す</span></label>'
              '<div id="rv-info"></div>') if status_controls else ""
    palette = json.dumps({key: screen for key, (_aci, screen) in COLORS.items()})
    return ('<button data-rv-toggle>書き込み</button>'
            f"<div id=\"rv-panel\" data-colors='{palette}' data-status=\"{int(status_controls)}\">"
            '<div class="rv-tools"><button data-rv-close>書き込みを終える</button>'
            f"<div>{tools}</div><div>{colors}</div>"
            '<div><button data-rv-undo disabled>元に戻す</button><button data-rv-delete disabled>削除</button></div>'
            '<div>文字の大きさ <select data-rv-textsize><option value="view">今の表示に合わせる</option>'
            '<option value="full">全体表示でも読める</option></select></div>'
            '<div>選んだ文字 <button data-rv-smaller disabled>A−</button><button data-rv-larger disabled>A＋</button></div>'
            f"{status}"
            '<div class="rv-name">記入者の名前</div><input type="text" data-rv-name maxlength="100"></div>'
            '<div class="rv-listhead"><button data-rv-prev>◀ 前</button><button data-rv-next>次 ▶</button>'
            '<span data-rv-count style="color:#aaa;font-size:11px"></span></div>'
            '<div data-rv-list></div></div>')


def review_html_parts(status_controls: bool):
    """`build_viewer_html(extra_html=…, side_top_html=…)` に渡す (extra_html, side_top_html)。
    side_top_html は ON/OFF ボタンと右パネル（JS が起動時に図面の右へ移す）。

    書き込みの JS は、DOM が組み上がってから動かす（viewer の JS が別ウィンドウ用に HTML を控えるのは、
    その前なので、別ウィンドウにも同じ JS が入り、そこでは閲覧専用になる）。"""
    extra = (f"<style>{_read_asset('review_markup.css')}</style>"
             "<script>document.addEventListener('DOMContentLoaded',function(){\n"
             f"{_read_asset('review_markup.js')}\n}});</script>")
    return extra, review_panel_html(status_controls)


@st.cache_resource(show_spinner=False)
def _get_component(definition_sig):
    return st.components.v2.component(
        "dxf_review_viewer", html='<div id="rv-host"></div>', js=_read_asset("review_host.js"))


def mount_review_viewer(html, key, init, height, default_name, on_message):
    """viewer を表示する。画面の操作があると、`on_message({"items": [...], "name": ...})` を呼ぶ。

    key は図面・空間・実行の識別子を含める（同じ key の間は iframe を作り直さない）。
    init は最初に出す書き込み（SVG 座標）。html と init は再実行で変えない（大きなデータを送り直すため）。
    テストは、この関数を差し替えて画面の操作を模擬する。
    """
    def on_change():
        state = st.session_state.get(key) or {}
        message = state.get("review")
        if message:
            on_message(message)

    _get_component(hash(_read_asset("review_host.js")))(
        data={"key": key, "html": html, "init": init, "height": height, "defaultName": default_name},
        key=key, on_review_change=on_change)
