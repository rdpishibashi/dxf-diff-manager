"""保存先を選べるダウンロードボタン（streamlit 依存のビュー層）。

`st.download_button` の保存先はブラウザが決める（ダウンロードフォルダ）ので、ボタンごと部品にする。押すと保存ウィンドウ
（`showSaveFilePicker`）を開き、フォルダとファイル名を選べる。使えないブラウザ（Safari・Firefox）や、拒否される場所では、
今までどおりダウンロードフォルダに保存する。キャンセルしたときは完了にしない。
JS・CSS は `view/assets/save_button.*`。正本は DXF-diff-manager で、DXF-browser-viewer はバイト一致のコピー。
"""
import json
from pathlib import Path

import streamlit as st

ASSET_DIR = Path(__file__).resolve().parent / "assets"


def pack_payload(data: bytes, file_name: str, mime: str, label: str, picker_id: str) -> bytes:
    """部品へ渡すバイト列: 4バイト（ビッグエンディアン）のヘッダー長＋ヘッダー（JSON）＋本体。

    本体は辞書に入れて渡せない（bytes が文字列に化ける）ので、単体の bytes にまとめる。"""
    head = json.dumps({"name": file_name, "mime": mime, "label": label, "id": picker_id},
                      ensure_ascii=False).encode("utf-8")
    return len(head).to_bytes(4, "big") + head + data


def _read_asset(name: str) -> str:
    return (ASSET_DIR / name).read_text(encoding="utf-8")


@st.cache_resource(show_spinner=False)
def _get_component(definition_sig):
    return st.components.v2.component(
        "rdpi_save_button", html='<div id="save-root"></div>',
        css=_read_asset("save_button.css"), js=_read_asset("save_button.js"))


def save_button(label: str, data: bytes, file_name: str, mime: str, key: str, picker_id: str):
    """ボタンを表示し、保存できた実行でだけ `{"name": 保存した名前, "method": "picker"|"download"}` を返す。

    data は再実行のたびに変えないこと（大きなデータを送り直すため）。picker_id は保存ウィンドウが
    前回のフォルダを覚える単位（英数字と - _ で32文字まで）。大きすぎて部品に渡せないときは
    `st.download_button` にする。テストは、この関数を差し替える。
    """
    limit = st.get_option("server.maxMessageSize") * 1_000_000 * 0.9
    if len(data) > limit:
        clicked = st.download_button(label, data=data, file_name=file_name, mime=mime, type="primary", key=key)
        return {"name": file_name, "method": "download"} if clicked else None
    component = _get_component(hash(_read_asset("save_button.js") + _read_asset("save_button.css")))
    result = component(data=pack_payload(data, file_name, mime, label, picker_id),
                       key=key, on_saved_change=lambda: None)
    return result.saved
