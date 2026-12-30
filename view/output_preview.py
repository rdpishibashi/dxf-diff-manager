"""Step 4 の「出力内容プレビュー」（図面管理台帳・回路差分・diff_labels.xlsx）と、その部品。

回路差分の viewer は `st.cache_data` で描画結果を覚える（DXF のバイト列と表示する空間がキー）。
「他図面の表示」で入れた参照図面は、ここの `get_reference_store` が持ち、ダウンロードの ZIP に入る
（`view/download.py`）。`circuit_preview_` で始まるキーは「新しい差分抽出を開始」で消える。
"""
import zipfile
from io import BytesIO
import unicodedata

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from model.master_ledger import make_dataframe_arrow_compatible
from model import review_markup
from model.diff_export import DIFF_LABELS_FILENAME
from model.dxf_preview import (AUTO_LAYOUT, SPACE_LABELS, SPACE_PAPER_LABEL, SPACE_PAPER_NOTE, SPACE_WIDGET_LABEL,
                               PAPER_LAYOUT_NAME, build_viewer_html, layout_for_space, render_drawing_svg,
                               render_layers_svg)
from model.pdf_preview import render_pdf_svg, build_pdf_viewer_html, DEFAULT_MAX_PAGES
from model.reference_drawings import detect_drawing_format
from model.candidate_filter import (
    CANDIDATE_COLUMN, candidate_filter_options, filter_by_candidate,
)
from view import review_viewer
from view.common import md_plain

CIRCUIT_PREVIEW_HEIGHT_PX = 720
CIRCUIT_PREVIEW_WARN_BYTES = 8 * 1024 * 1024
# 大きな図面（36MB の差分DXFで約8秒）の描画中、Streamlit 標準の「画面が薄くなる」だけでは処理中と分からない。
# cache_data の show_spinner に文字列を渡すと、キャッシュに無い初回の描画中だけ円が回る spinner が出る
PREVIEW_RENDER_SPINNER_TEXT = "図面を描画しています…（大きな図面は数十秒かかることがあります）"


@st.cache_data(show_spinner=PREVIEW_RENDER_SPINNER_TEXT, max_entries=20)
def render_circuit_preview_html(dxf_data: bytes, space: str = SPACE_PAPER_LABEL):
    """差分DXFのバイト列からブラウザ内プレビュー用HTMLを生成する（DXFバイト列と表示する空間をキーにキャッシュ）。

    space は「用紙（ICADSX Layout）」か「モデル」（`dxf_preview.SPACE_LABELS`）。用紙は、差分DXFがペーパースペース
    「ICADSX Layout」を持つときだけ描かれる（持たなければモデル空間）。
    戻り値: (html, 日本語フォントがあるか, 描画対象が空か, 差分DXFがペーパースペースを持つか, 描いたレイアウト名〈モデル空間は None〉,
    DXF → SVG の行列〈描くものが無いときは None〉)。html には書き込みの層と、左パネルの ON/OFF ボタン・右パネル（道具と一覧）が入る。
    """
    result = render_layers_svg(dxf_data, layout_name=layout_for_space(space))
    extra, side = review_viewer.review_html_parts(status_controls=False)
    return (build_viewer_html(result, height_px=CIRCUIT_PREVIEW_HEIGHT_PX, extra_html=extra, side_top_html=side),
            result.cjk_font is not None, result.empty, result.has_paper_layout, result.layout_name, result.transform)


# 件数を絞る理由: PDF は1ページ約1MBで、20ページなら1件約20MB。切り替えて見ている図面だけを残す（メモリ節約）
@st.cache_data(show_spinner=PREVIEW_RENDER_SPINNER_TEXT, max_entries=3)
def render_reference_html(data: bytes, fmt: str):
    """「他図面の表示」の図面（DXF または PDF のバイト列）から viewer HTML を生成する（バイト列をキーにキャッシュ）。

    左パネルは操作のみ（レイヤー一覧なし）。戻り値は ((html, 日本語フォントがあるか, 描画対象が空か), 注意書き or None)。
    PDF は画像で描くので日本語フォントの警告は出さない。
    """
    if fmt == "pdf":
        result, total_pages = render_pdf_svg(data)
        notice = (f"PDF は {total_pages} ページあります。先頭 {DEFAULT_MAX_PAGES} ページだけを表示しています。"
                  if total_pages > DEFAULT_MAX_PAGES else None)
        # PDF は画像で描くのでフォントは不要。viewer が result.cjk_font=None のときに左パネルへ出す注意書きを消す
        return (build_pdf_viewer_html(result, height_px=CIRCUIT_PREVIEW_HEIGHT_PX), True, result.empty), notice
    result = render_drawing_svg(data, layout_name=AUTO_LAYOUT)  # ICADSX の図面は図面枠・図面情報のあるペーパースペースを描く
    return (build_viewer_html(result, height_px=CIRCUIT_PREVIEW_HEIGHT_PX, layer_panel=False),
            result.cjk_font is not None, result.empty), None


def _show_preview_notes(preview):
    """viewer の上の注意書き（日本語フォント・大きい図面）。"""
    preview_html, has_cjk_font, is_empty = preview
    if not has_cjk_font and not is_empty:
        st.caption("⚠️ 日本語フォントが見つからないため、日本語の文字はプレビューに表示されません（ダウンロードしたDXFには影響しません）。")
    if len(preview_html) > CIRCUIT_PREVIEW_WARN_BYTES:
        st.caption(f"⚠️ 図面が大きいため表示に時間がかかる場合があります（約 {len(preview_html) / 1024 / 1024:.0f}MB）。")


def show_preview_html(preview):
    """viewer HTML（`render_*_html` の戻り値）を表示する。注意書き（日本語フォント・大きい図面）付き。"""
    preview_html = preview[0]
    _show_preview_notes(preview)
    if hasattr(st, "iframe"):  # components.v1.html は廃止予定（st.iframe は新しい Streamlit のみ）
        st.iframe(preview_html, height=CIRCUIT_PREVIEW_HEIGHT_PX)
    else:
        components.html(preview_html, height=CIRCUIT_PREVIEW_HEIGHT_PX)


def review_store_key(out_name):
    return f"circuit_preview_review_{out_name}"


def collect_review_stores(successful_results):
    """出力ファイル名 → 書き込みのある `ReviewStore`。書き込みは「表示」トグルの ON/OFF に関わらず ZIP に入る。"""
    stores = {}
    for r in successful_results:
        store = st.session_state.get(review_store_key(r['output_filename']))
        if store is not None and store.signature():
            stores[r['output_filename']] = store
    return stores


def _show_circuit_viewer(out_name, circuit_full):
    """回路差分の viewer（書き込みつき）。circuit_full は `render_circuit_preview_html()` の戻り値。

    書き込みは出力ごとに `ReviewStore`（DXF 座標）に持つ。部品の key は図面・空間・差分抽出の実行を含める
    （画面内の下書きが、別の実行の図面に戻らないように）。
    """
    preview_html, has_cjk_font, is_empty, has_paper, layout_name, transform = circuit_full
    if is_empty or transform is None:
        show_preview_html(circuit_full[:3])
        return
    _show_preview_notes(circuit_full[:3])
    store = st.session_state.setdefault(review_store_key(out_name), review_markup.ReviewStore())
    if has_paper:
        st.caption(f"書き込み: 用紙 {store.count(PAPER_LAYOUT_NAME)} 件 ／ モデル {store.count(None)} 件")

    def on_message(message):
        store.apply(layout_name, message.get("items"), transform, message.get("name", ""),
                    review_markup.timestamp(), track_edits=False)

    review_viewer.mount_review_viewer(
        preview_html, key=f"circuit_preview_rv_{out_name}_{layout_name}_{st.session_state.get('zip_generated_at')}",
        init=[], height=CIRCUIT_PREVIEW_HEIGHT_PX, default_name=review_markup.default_author_name(),
        on_message=on_message)


def reference_store_key(out_name):
    return f"circuit_preview_refs_{out_name}"


def get_reference_store(out_name):
    """出力ファイルの参照図面（「他図面の表示」で入れた図面）。[(ファイル名, bytes, 形式, file_id)]。

    「表示」「他図面の表示」を OFF にしても残り、「リセット」か「新しい差分抽出を開始」でだけ消える
    （uploader はトグル OFF で中身が消えるため、バイト列をここに保持する）。ZIP にはこの全件が入る。
    """
    return st.session_state.get(reference_store_key(out_name), [])


def render_other_drawing_controls(out_name):
    """回路差分 viewer の「他図面の表示」。戻り値は (配置, 参照図面 [(ファイル名, bytes, 形式, file_id)], 切替で選ばれた図面名)。

    トグルが OFF のときは (None, 保持済みの図面, None)。DXF と PDF を混ぜて何枚でもアップロードでき、
    形式は内容と拡張子から自動で判定する（`type=` は指定しない: フォルダ D&D の再帰読み込みが壊れるため）。
    アップロードした図面は取り込み後、uploader を作り直して空にし、バイト列は session_state にだけ保持する（上記。二重保持しない）。
    非対応の形式・同名の2つ目は除外し、名前を画面に出す。配置が右・左のときは、表示する1枚を
    segmented_control で切り替える（下のときは全部を縦に並べるので切替は出さない）。
    リセットは保持した図面を消し、uploader のキーの世代を進めて作り直す。
    キーはすべて `circuit_preview_` で始め、「新しい差分抽出を開始」で消える。
    """
    store_key = reference_store_key(out_name)
    if not st.toggle("他図面の表示", key=f"circuit_preview_other_{out_name}"):
        return None, get_reference_store(out_name), None
    position = st.radio("配置", ["右", "下", "左"], horizontal=True,
                        key=f"circuit_preview_other_pos_{out_name}")
    gen_key = f"circuit_preview_other_gen_{out_name}"
    notice_key = f"circuit_preview_other_notice_{out_name}"
    stored = list(st.session_state.get(store_key, []))
    col_upload, col_reset = st.columns([5, 1], vertical_alignment="bottom")
    uploaded = col_upload.file_uploader(
        "追加する図面（DXF・PDF。複数可。ドラッグ＆ドロップ または Browse）", accept_multiple_files=True,
        key=f"circuit_preview_other_file_{out_name}_{st.session_state.get(gen_key, 0)}")
    if col_reset.button("リセット", key=f"circuit_preview_other_reset_{out_name}",
                        disabled=not (uploaded or stored)):
        st.session_state.pop(store_key, None)
        st.session_state.pop(notice_key, None)
        st.session_state[gen_key] = st.session_state.get(gen_key, 0) + 1
        st.rerun()

    if uploaded:
        # 取り込んだら図面は保持側（store）だけに置き、uploader は作り直して空にする
        # （uploader が原本を持ち続けると同じ図面がメモリに二重に載るため）
        names = {r[0] for r in stored}
        unsupported, duplicated = [], []
        for f in uploaded:
            data = f.getvalue()
            fmt = detect_drawing_format(f.name, data)
            if fmt is None:
                unsupported.append(f.name)
            elif f.name in names:
                duplicated.append(f.name)
            else:
                names.add(f.name)
                stored.append((f.name, data, fmt, f.file_id))
        st.session_state[store_key] = stored
        st.session_state[notice_key] = (unsupported, duplicated)  # 作り直し後の画面に出す
        st.session_state[gen_key] = st.session_state.get(gen_key, 0) + 1
        st.rerun()

    unsupported, duplicated = st.session_state.get(notice_key, ([], []))
    if unsupported:
        st.caption("⚠️ 表示できない形式のため除外: " + ", ".join(unsupported))
    if duplicated:
        st.caption("⚠️ 同じファイル名のため除外（先のものだけ使います）: " + ", ".join(duplicated))
    if stored:
        st.caption(f"保持している他図面: {len(stored)} 件（表示を OFF にしても残り、ZIP に入ります。"
                   "消すのは「リセット」のときだけです）")

    selected = None
    if stored and position != "下":
        sel_names = [r[0] for r in stored]
        sel_key = f"circuit_preview_other_sel_{out_name}"
        if st.session_state.get(sel_key) not in sel_names:  # ウィジェット生成前に直す（未選択・図面の増減）
            st.session_state[sel_key] = sel_names[0]
        if len(sel_names) > 1:
            st.segmented_control("表示する他図面", sel_names, key=sel_key)
        selected = st.session_state.get(sel_key) or sel_names[0]
    return position, stored, selected


def read_zip_member(zip_data, member_name):
    """zip_data（bytes）からメンバーを読み出す。存在しない場合は None。

    diff_labels.xlsx を session_state に二重保持しないため、プレビュー表示時に
    zip_data から都度読み出す用途で使う。
    """
    if not zip_data:
        return None
    try:
        with zipfile.ZipFile(BytesIO(zip_data)) as zf:
            if member_name in zf.namelist():
                return zf.read(member_name)
    except Exception:
        pass
    return None


def _sheet_select_width(names):
    """シート選択 selectbox の幅 px（最長のシート名に合わせる。既定の全幅だと
    長すぎてメニューと認識されない、2026-10-17 ユーザー指摘）。"""
    longest = max((sum(2 if unicodedata.east_asian_width(c) in 'WFA' else 1 for c in str(n))
                   for n in names), default=0)
    return max(160, longest * 8 + 28 + 36)


def render_candidate_pills(df, key, on_change=None):
    """表の上に「機器符号候補」の絞り込み選択欄（`st.pills`、複数選択）を出し、選択された値の
    リストを返す。列が無い（Summary など）・行が無いときは出さずに None を返す。初期状態は全選択。
    DXF-extract-labels の同名関数と同じ。"""
    if CANDIDATE_COLUMN not in df.columns or df.empty:
        return None
    options = candidate_filter_options(df[CANDIDATE_COLUMN])
    # 選択肢の構成が変わったとき（別の抽出結果など）に古い選択が残らないよう、key に含める
    selected = st.pills(CANDIDATE_COLUMN, options, selection_mode='multi',
                        default=options, key=f"{key}:{'|'.join(options)}", on_change=on_change)
    return list(selected or [])


def render_preview_dataframe(df, key_prefix):
    """プレビュー用データフレームの列幅を調整して表示"""
    display_df = make_dataframe_arrow_compatible(df)
    column_config = {
        col: st.column_config.Column(col, width="small")
        if col in ("X", "Y", "Count")
        else st.column_config.Column(col)
        for col in display_df.columns
    }
    st.dataframe(
        display_df,
        width='stretch',
        hide_index=True,
        column_config=column_config,
        key=key_prefix
    )


def collect_reference_files(successful_results):
    """出力ファイル名 → 保持している参照図面。参照図面（保持している他図面）は、
    表示・他図面の表示トグルの ON/OFF に関わらず ZIP に入る。"""
    return {r['output_filename']: get_reference_store(r['output_filename'])
            for r in successful_results if get_reference_store(r['output_filename'])}


def _show_panel(name, preview, notice=None):
    """viewer を1枚、図面名（と注意書き）つきで出す。"""
    st.markdown(md_plain(name))
    if notice:
        st.caption("⚠️ " + notice)
    show_preview_html(preview)


def _render_circuit_preview(out_name):
    """出力ファイル1つ分の回路差分 viewer。「他図面の表示」の配置（右・左・下）に従って並べる。"""
    dxf_data = read_zip_member(st.session_state.zip_data, out_name)
    if not dxf_data:
        st.warning(f"ZIP 内に {out_name} が見つかりません。")
        return
    position, refs, selected = render_other_drawing_controls(out_name)
    circuit = None  # render_circuit_preview_html() の戻り値
    # 表示する空間（用紙／モデル）。ペーパースペース「ICADSX Layout」を持つ差分DXFだけに切替を出す。既定は用紙。
    # 選択は session_state から先に読む（ウィジェットはこの下で作る）。キーは `circuit_preview_` で始め、
    # 「新しい差分抽出を開始」で消える
    space_key = f"circuit_preview_space_{out_name}"
    try:
        circuit = render_circuit_preview_html(dxf_data, st.session_state.get(space_key, SPACE_PAPER_LABEL))
    except Exception as e:
        st.warning(f"プレビューを表示できませんでした: {e}")
    if circuit is not None and circuit[3]:
        st.radio(SPACE_WIDGET_LABEL, SPACE_LABELS, horizontal=True, key=space_key)
        if circuit[4]:
            st.caption(SPACE_PAPER_NOTE)
    # 右・左: 選ばれた1枚だけ。下: 全部を縦に並べる
    # トグル OFF（position が None）のときは他図面を描かない
    shown = [] if position is None else (
        refs if position == "下" else [r for r in refs if r[0] == selected])
    others = []  # (ファイル名, preview, 注意書き)
    for name, data, fmt, _ in shown:
        try:
            preview, notice = render_reference_html(data, fmt)
            others.append((name, preview, notice))
        except Exception as e:
            st.warning(f"他図面 {name} を表示できませんでした: {e}")

    def show_circuit(titled):
        if titled:
            st.markdown(md_plain(out_name))
        _show_circuit_viewer(out_name, circuit)

    if not others:
        if circuit is not None:
            show_circuit(titled=False)
    elif position in ("右", "左") and circuit is not None:
        panels = [lambda: show_circuit(titled=True), lambda: _show_panel(*others[0])]
        if position == "左":
            panels.reverse()
        for col, panel in zip(st.columns(2), panels):
            with col:
                panel()
    else:
        if circuit is not None:
            show_circuit(titled=True)
        for panel in others:
            _show_panel(*panel)


def _render_circuit_previews(successful_results):
    """「回路差分プレビュー」の開閉枠。出力ファイルごとに「表示」トグルがあり、ON のときだけ描画する。"""
    with st.expander("回路差分プレビュー", expanded=False):
        st.caption("「差分抽出結果」の出力ファイルごとに、表示を ON にすると図面をブラウザ内に描画します。「他図面の表示」で別の図面（DXF・PDF、何枚でも）を並べて表示することもできます。入れた図面は、表示を OFF にしても保持され、ダウンロードする ZIP に参照図面として入ります（消すのは各出力の「リセット」のときだけです）。")
        st.caption("左の「書き込み」を ON にすると右に道具と一覧が出て、図面に雲形・四角・丸・矢印・ペン・文字を書き込めます。書き込みは、ダウンロードする ZIP の差分DXF（レイヤー REVIEW）に入ります。")
        for r in successful_results:
            out_name = r['output_filename']
            col_name, col_toggle = st.columns([5, 1], vertical_alignment="center")
            col_name.markdown(md_plain(out_name))
            # key は出力ファイル名（ZIP 内で一意）
            if col_toggle.toggle("表示", key=f"circuit_preview_{out_name}"):
                _render_circuit_preview(out_name)


def _mark_diff_preview_expanded():
    """シート選択・絞り込みの操作があったら、diff_labels.xlsx プレビューを開いたままにする。"""
    st.session_state['diff_preview_expanded'] = True


def _render_diff_labels_preview():
    """「diff_labels.xlsx プレビュー」の開閉枠（シート選択・機器符号候補の絞り込み・表）。

    「一度開いたら開いたままにする」は、シート選択(selectbox)の変更という明示的なユーザー操作が
    あった場合のみ反映する（on_change）。st.expander の中身は collapsed 表示中でも毎回実行される
    ため、ここで無条件に True を立てると初回表示から常に展開済みになってしまう。
    """
    diff_expanded = st.session_state.get('diff_preview_expanded', False)
    with st.expander("diff_labels.xlsx プレビュー", expanded=diff_expanded):
        diff_bytes = read_zip_member(st.session_state.zip_data, DIFF_LABELS_FILENAME)
        if diff_bytes:
            diff_xl = pd.ExcelFile(BytesIO(diff_bytes))
            sheet_name = st.selectbox(
                "シートを選択（diff_labels）",
                diff_xl.sheet_names,
                key="diff_labels_preview_sheet",
                on_change=_mark_diff_preview_expanded,
                width=_sheet_select_width(diff_xl.sheet_names),
            )
            master_status = st.session_state.get('designator_master_status')
            if master_status:
                st.caption(master_status)
            sheet_df = pd.read_excel(diff_xl, sheet_name=sheet_name)
            selected_marks = render_candidate_pills(
                sheet_df, key=f"diff_cand_filter_{sheet_name}",
                on_change=_mark_diff_preview_expanded)
            if selected_marks is not None:
                sheet_df = filter_by_candidate(sheet_df, selected_marks)
            render_preview_dataframe(sheet_df, "diff_preview")


def render_output_previews(successful_results, has_diff_labels):
    """「出力内容プレビュー」（図面管理台帳・回路差分・diff_labels.xlsx）を出す。見せるものが無ければ何も出さない。

    diff_labels.xlsx は zip_data 内から都度読み出す（二重保持しない）。
    """
    preview_available = (has_diff_labels or st.session_state.master_df is not None
                         or bool(successful_results))
    if not preview_available:
        return

    st.subheader("出力内容プレビュー")

    preview_items = []
    if st.session_state.master_df is not None:
        preview_items.append("図面管理台帳")
    if successful_results:
        preview_items.append("回路差分")
    if has_diff_labels:
        preview_items.append("diff_labels.xlsx")
    if preview_items:
        st.caption("表示可能: " + ", ".join(preview_items))

    if st.session_state.master_df is not None:
        with st.expander("図面管理台帳プレビュー", expanded=False):
            render_preview_dataframe(st.session_state.master_df, "master_preview")

    if successful_results:
        _render_circuit_previews(successful_results)

    if has_diff_labels:
        _render_diff_labels_preview()
