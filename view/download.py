"""Step 5「差分抽出ファイルのダウンロード」（ZIP 名の確定・ダウンロード）と「新しい差分抽出を開始」。"""
import gc
import os

import streamlit as st

from model.master_ledger import parse_master_filename
from model.diff_export import DIFF_LABELS_FILENAME
from model.reference_drawings import build_download_zip
from model.review_markup import write_reviews
from view.common import md_plain
from view.output_preview import read_zip_member


# ペアリング方式（step1_mode）と、ZIPファイル名に使う "Type A/B/C" 表記の対応。
PAIRING_TYPE_LETTERS = {'all_in_one': 'A', 'auto': 'B', 'pair_list': 'C'}

ZIP_TIMESTAMP_FORMAT = "%Y%m%d_%H%M"  # 例: 20261201_1530


def compute_default_zip_basename(master_file_name, step1_mode, generated_at=None):
    """ZIPダウンロードファイル名（拡張子なし）のデフォルト値を組み立てる。

    generated_at（差分処理の完了時刻の datetime）を渡すと、末尾に "_YYYYMMDD_HHMM" を付ける
    （例: "dxf_diff_results_TypeC_ME24-1001-0_ZC00_405_20261201_1530"。台帳から逆算できない
    場合も "dxf_diff_results_20261201_1530"）。画面は操作のたびに再実行されるので、
    現在時刻をここで取らず、呼び出し側が差分処理の完了時に1回だけ決めた時刻を渡す
    （毎回変わる名前だと、確定したファイル名とずれる）。None なら付けない。

    指番/モジュール/サイドが master_file_name から逆算できる場合は
    "dxf_diff_results_Type{A/B/C}_{指番}_{モジュール}_{サイド}"
    （"Type{A/B/C}" は画面表示の「Type A/B/C」と一致させる）、できない場合
    （台帳を作成していない、または命名規則に一致しない台帳をアップロードした場合）は
    従来通り "dxf_diff_results" のみを返す。

    末尾のリビジョン識別子（旧: 常時付与していた "_01"）は 2026-09 に廃止した。
    同じ指番-モジュール-サイドで繰り返し実行する際に個別に出力を保存したい場合は、
    ユーザーが「ファイル名を確定」前に手動で "_01" 等を追記する運用に変更している
    （Step5 のキャプション参照）。

    指番/モジュール/サイドの逆算（"{指番}_{モジュール}_{サイド}.xlsx" の命名規則）は
    model.master_ledger.parse_master_filename() に委譲する（Package List の
    Sashiban/Module/Side 記録と同じロジックを共有するため、2026-08 に一本化）。
    """
    letter = PAIRING_TYPE_LETTERS.get(step1_mode, 'A')
    shiban, module, side = parse_master_filename(master_file_name)
    if shiban is None:
        basename = "dxf_diff_results"
    else:
        basename = f"dxf_diff_results_Type{letter}_{shiban}_{module}_{side}"
    if generated_at is not None:
        basename += f"_{generated_at.strftime(ZIP_TIMESTAMP_FORMAT)}"
    return basename


def cleanup_temp_files():
    """
    セッション状態に保存された一時ファイルをクリーンアップする
    """
    for dict_key in ('source_files_dict', 'dest_files_dict',
                     'all_files_dict', 'all_in_one_files_dict'):
        if dict_key in st.session_state:
            for drawing_number, file_info in st.session_state[dict_key].items():
                temp_path = file_info.get('temp_path')
                if temp_path and os.path.exists(temp_path):
                    try:
                        os.unlink(temp_path)
                    except Exception:
                        pass  # エラーは無視


def _ensure_zip_basename_state():
    """ZIP 名の入力欄の既定値を求め、必要ならセッション状態を初期化し直す。既定値を返す。

    ZIPファイル名（拡張子なしの基本名）は編集できる。台帳モード・ペアリング方式が変わったら
    初期値を再計算するが、ユーザーが一度でも自動生成値から編集した（＝入力欄の値が前回表示した
    自動生成値と異なる）場合は、以後シグネチャが変わっても上書きしない（レビジョン等の手入力が
    rerun のたびに消えるのを防ぐ）。

    仕様:
      - Step 5 に新しく入った時点（初回、またはデフォルト値が変わった時点）では、ファイル名が
        デフォルトのままであっても常に未確定の状態から始まる。「ファイル名を確定」ボタンを押すまで
        「ZIPでダウンロード」は表示しない。
      - 確定はボタンクリックでのみ行う。テキスト入力欄での Enter/blur は確定として扱わない
        （確定手段をボタン1つに一本化する）。
      - 確定後にファイル名を再度編集すると、再び未確定の状態に戻り、ダウンロードするには
        改めてボタンを押す必要がある。
    zip_basename_confirmed は「未確定」を表す番人として None を使う（確定後は文字列になる）。
    """
    default_zip_basename = compute_default_zip_basename(
        st.session_state.master_file_name, st.session_state.step1_mode,
        st.session_state.get('zip_generated_at'),
    )
    not_yet_initialized = 'zip_basename_input' not in st.session_state
    not_user_edited = st.session_state.get('zip_basename_input') == st.session_state.get('zip_basename_last_default')
    if not_yet_initialized or (not_user_edited and st.session_state.get('zip_basename_input') != default_zip_basename):
        st.session_state.zip_basename_input = default_zip_basename
        st.session_state.zip_basename_confirmed = None  # 未確定から開始
    st.session_state.zip_basename_last_default = default_zip_basename
    if 'zip_basename_confirmed' not in st.session_state:
        st.session_state.zip_basename_confirmed = None
    return default_zip_basename


def _reference_signature(ref_files_by_output):
    """参照図面の組（出力名・file_id・ファイル名）を並べたタプル。確定時の組と違えば確定をやり直す
    （ZIP は確定時に作るため、確定後に参照図面を変えたまま古い ZIP を渡さない）。"""
    return tuple(sorted(
        (out, ref[3], ref[0]) for out, refs in ref_files_by_output.items() for ref in refs))


def _review_signature(review_stores):
    """書き込みの中身の組（出力名・署名）。確定時の組と違えば確定をやり直す。"""
    return tuple(sorted((out, store.signature()) for out, store in review_stores.items()))


def _reviewed_dxfs(review_stores):
    """書き込みのある出力の差分DXFに、書き込みを入れたもの（出力名 → バイト列）。"""
    replacements = {}
    if review_stores:
        with st.spinner("書き込みを差分DXFに保存しています…"):
            for out, store in review_stores.items():
                replacements[out] = write_reviews(read_zip_member(st.session_state.zip_data, out), store.spaces)
    return replacements


def _confirm_zip_basename(default_zip_basename, ref_signature, ref_files_by_output,
                          review_signature, review_stores):
    """「ファイル名を確定」を押したときの処理。参照図面か書き込みがあるときだけ、確定時に ZIP を作り直す
    （無ければ Step 4 の zip_data をそのまま使う）。zip_data 自体は書き換えない（プレビューの元のため）。"""
    refs_map = {out: [(ref[0], ref[1]) for ref in refs]
                for out, refs in ref_files_by_output.items()}
    try:
        replacements = _reviewed_dxfs(review_stores)
    except Exception as e:  # 書き込みを保存できないまま、古い内容を渡さない
        st.error(f"書き込みを差分DXFに保存できませんでした: {e}")
        return
    st.session_state.zip_basename_confirmed = (
        (st.session_state.zip_basename_input or '').strip() or default_zip_basename
    )
    if refs_map or replacements:
        st.session_state.final_zip_data = build_download_zip(
            st.session_state.zip_data, refs_map, DIFF_LABELS_FILENAME, replacements)
    else:
        st.session_state.pop('final_zip_data', None)
    st.session_state.zip_confirmed_ref_signature = ref_signature
    st.session_state.zip_confirmed_review_signature = review_signature
    st.session_state.downloaded = False
    st.rerun()  # ボタン表示をこの場で「ZIPでダウンロード」側に切り替えるため


def _render_generated_files_note(settings):
    """「生成されたファイルについて」の説明（レイヤーの見方・オフセット補正の有無）。"""
    offset_note = (
        "有効（変更がなく平行移動した図形グループを「変化なし」と判定）"
        if settings.get('offset_compensation_enabled') else "無効"
    )
    st.info(f"""
                **生成されたファイルについて：**
                開いた直後は UNCHANGED_OFFSET_OLD 以外のレイヤーが表示されています。
                レイヤーのON/OFFを組み合わせて見たい内容に切り替えてください
                （流用元の全体: DELETED+UNCHANGED+UNCHANGED_OFFSET_OLD、
                流用先の全体: ADDED+UNCHANGED+UNCHANGED_OFFSET_NEW、変更箇所だけ: ADDED+DELETED）。
                図形の色はレイヤーの色に従います。
                - ADDED: 流用先図面にのみ存在する要素（追加された図形, 完全新規図面は全要素）
                - DELETED: 流用元図面にのみ存在する要素（削除された図形）
                - UNCHANGED: 両方の図面に存在し変更がない図形
                - UNCHANGED_OFFSET_OLD / UNCHANGED_OFFSET_NEW: オフセット補正で変更がないと判断した図形
                （それぞれ流用元・流用先の座標で描画。UNCHANGED_OFFSET_OLD は既定で非表示）
                - REVIEW: プレビューで書き込んだ内容（書き込みがあるときだけ）
                - diff_labels.xlsx: 各図面の変更ラベル一覧（シート名は新図面の図番）
                - オフセット補正: {offset_note}
                """)


def render_download_step(ref_files_by_output, settings, review_stores=None):
    """Step 5: ZIP 名の入力・確定・ダウンロードボタンと、生成ファイルの説明を出す。

    st.download_button はクリック時にサーバーへ再接続してファイル名を再計算しない——直前の rerun で
    レンダリングされた内容をブラウザがそのままダウンロードするだけなので、入力欄を編集した直後
    （Enter/blur で確定する前）に押すと、編集前のファイル名でダウンロードされてしまう。そこで
    「ファイル名を確定」ボタンを唯一の確定手段にする。通常の st.button はクリックのたびにその時点の
    全ウィジェットの値（未確定の編集中テキストも含む）を携えて rerun するので、このボタンを経由
    させれば最新の入力値を zip_basename_confirmed に確実に反映できる。st.download_button には
    常にこの確定済みの値だけを渡す。

    ボタン表示（streamlit スキル §11 の動的ボタン色分けパターン）: 未確定の間（zip_basename_confirmed が
    None、または入力欄の現在値と一致しない間）は「ファイル名を確定」のみ青色（primary）で表示し、
    「ZIPでダウンロード」は非表示にする（誤って古い名前・未確定のままダウンロードできる余地を
    無くすため、グレーアウトではなく非表示）。確定済みになったら逆に「ファイル名を確定」を非表示にし、
    「ZIPでダウンロード」を青色で表示する。
    """
    st.subheader("Step 5: 差分抽出ファイルのダウンロード")

    default_zip_basename = _ensure_zip_basename_state()

    st.text_input(
        "ダウンロードするZIPファイル名（拡張子なし）",
        key='zip_basename_input',
    )

    st.caption(
        "ファイル名を変更してもしなくても、ファイル名を確定 ボタンを押してください。"
        "同じ 指番-モジュール-サイド で繰り返し実行する際に、"
        "個別に出力を保存しておきたい場合は、"
        '"_01" などの識別子をファイル名の最後に追加してください。'
    )

    # 参照図面（「他図面の表示」で表示した図面）。確定時の組と違えば確定をやり直す
    ref_signature = _reference_signature(ref_files_by_output)
    if ref_signature:
        st.caption(
            f"ZIP に含める参照図面: {len(ref_signature)} 件（回路差分ファイル名のフォルダに保存し、"
            "diff_labels.xlsx の Summary「参照図面」列に記載します）")
        for out, refs in ref_files_by_output.items():
            st.caption(f"　{md_plain(out)} → " + ", ".join(md_plain(ref[0]) for ref in refs))

    review_stores = review_stores or {}
    review_signature = _review_signature(review_stores)
    for out, store in review_stores.items():
        st.caption(f"ZIP の差分DXFに入る書き込み: {md_plain(out)} … {store.count()} 件")

    needs_confirmation = (
        st.session_state.zip_basename_confirmed is None
        or (st.session_state.zip_basename_input or '') != st.session_state.zip_basename_confirmed
        or st.session_state.get('zip_confirmed_ref_signature', ()) != ref_signature
        or st.session_state.get('zip_confirmed_review_signature', ()) != review_signature
    )

    if needs_confirmation:
        if st.button("ファイル名を確定", key="confirm_zip_basename", type="primary"):
            _confirm_zip_basename(default_zip_basename, ref_signature, ref_files_by_output,
                                  review_signature, review_stores)
        st.caption("「ファイル名を確定」を押すと、上記の内容でダウンロードできるようになります。")
    else:
        downloaded = st.session_state.get('downloaded', False)
        st.download_button(
            label="ZIPでダウンロード",
            data=st.session_state.get('final_zip_data') or st.session_state.zip_data,
            file_name=f"{st.session_state.zip_basename_confirmed}.zip",
            mime="application/zip",
            key="download_zip",
            type="primary",
            disabled=downloaded,
            on_click=lambda: st.session_state.update({'downloaded': True})
        )
        st.caption(f"ダウンロードされるファイル名: **{st.session_state.zip_basename_confirmed}.zip**")

    # オプション設定の情報を表示
    _render_generated_files_note(settings)


# 「新しい差分抽出を開始」で消す session_state のキー（`circuit_preview_` で始まるキーは別に前方一致で消す）
RESET_KEYS_ON_RESTART = [
    'source_files_dict',
    'dest_files_dict',
    'pairs',
    'pairs_dirty',
    'source_upload_key',
    'dest_upload_key',
    'drawing_info_cache',
    'source_upload_failures',
    'dest_upload_failures',
    'source_upload_summary',
    'dest_upload_summary',
    'pair_list_df',
    'pair_list_file_name',
    'all_files_dict',
    'all_upload_key',
    'all_upload_failures',
    'all_upload_summary',
    'all_in_one_files_dict',
    'all_in_one_upload_key',
    'all_in_one_upload_failures',
    'all_in_one_upload_summary',
    'results',
    'zip_data',
    'zip_generated_at',
    'final_zip_data',
    'zip_confirmed_ref_signature',
    'zip_confirmed_review_signature',
    'processing_settings',
    'master_df',
    'drawing_list_df',
    'master_file_name',
    'added_relationships_count',
    'has_diff_labels',
    'diff_preview_expanded',
    'designator_master_status',
    'downloaded',
]


def render_restart_button():
    """「🔄 新しい差分抽出を開始」ボタン。押すと一時ファイルとセッション状態を消して最初の画面に戻る。

    ZIP ダウンロード完了（st.session_state.downloaded）後は青色（primary）にし、「次に取るべき操作」で
    あることを示す（streamlit スキル §11 の動的ボタン色分けパターン）。
    """
    restart_button_type = "primary" if st.session_state.get('downloaded', False) else "secondary"
    if st.button("🔄 新しい差分抽出を開始", key="restart_button", type=restart_button_type):
        # 一時ファイルのクリーンアップ
        cleanup_temp_files()

        # セッション状態をクリア
        for key in RESET_KEYS_ON_RESTART:
            if key in st.session_state:
                del st.session_state[key]

        # ファイルアップロード入力をクリアするためにキーをインクリメント
        st.session_state.uploader_key += 1

        for key in [k for k in st.session_state.keys() if str(k).startswith('circuit_preview_')]:
            del st.session_state[key]

        # ガベージコレクションを実行してメモリを解放
        gc.collect()

        st.rerun()
