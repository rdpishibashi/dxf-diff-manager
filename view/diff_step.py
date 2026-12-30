"""Step 4「差分比較」: 比較のオプション・実行ボタン・結果の表。続けて出力内容プレビュー（`view/output_preview.py`）と
Step 5（`view/download.py`）を出す。

`create_diff_zip` は `diff_export.create_diff_zip(...)` とモジュール経由で呼ぶ（テストが差し替えるため。
`from model.diff_export import create_diff_zip` にすると差し替えが効かない）。
"""
import gc
import os
import traceback

import pandas as pd
import streamlit as st

from model import diff_export
from model import designator_master
from model.clock import now_jst
from model.master_ledger import make_dataframe_arrow_compatible
from model.offset_detector import OffsetDetectionConfig
from model.progress_eta import measure_speed_factor
from view.common import status_placeholder_after_spinner
from view.download import render_download_step, render_restart_button
from view.output_preview import collect_reference_files, collect_review_stores, render_output_previews

# 設定をインポート
from config import diff_config, label_filter_config

_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_master_index():
    """機器符号一覧の索引（`designator_master.DesignatorMasterIndex`）を解決する。

    DXF-extract-labels・DXF-cross-checker・HostPL-comparer の同名関数と同じ。鍵は
    `st.secrets['DESIGNATOR_MASTER_KEY']`（ローカルは git 管理外の `.streamlit/secrets.toml`、
    Streamlit Cloud は Secrets）→ 環境変数の順。鍵・ダイジェストファイルが無い、または鍵が
    一覧生成時と異なる場合は索引なし（diff_labels.xlsx の「機器符号候補」は CAN／空欄のみ）。

    戻り値: (master_index または None, 画面に出す状態メッセージ)。
    """
    try:
        secret = st.secrets.get('DESIGNATOR_MASTER_KEY')
    except Exception:
        secret = None
    if not secret:
        secret = os.environ.get('DESIGNATOR_MASTER_KEY')

    digest_path = os.path.join(_APP_DIR, 'assets', 'designator_digests.txt')

    if not secret:
        return None, "機器符号一覧が未設定のため DEF(defined) 判定は行われていません"
    if not os.path.isfile(digest_path):
        return None, ("機器符号一覧のダイジェストファイルが見つからないため "
                      "DEF(defined) 判定は行われていません")

    index = designator_master.load_index(digest_path, secret)
    if index is None:
        return None, "鍵が機器符号一覧の生成時と異なるため DEF(defined) 判定は行われていません"
    return index, f"機器符号一覧: {len(index)}件を読み込み済み（DEF判定あり）"


def _render_diff_options():
    """比較のオプション（ラベルのみ比較・オフセット補正）の2つのチェックボックスを出す。

    戻り値: (label_only, offset_compensation_enabled, offset_detection)。offset_detection は
    補正が ON のときの `OffsetDetectionConfig`（しきい値 `AUTO_OFFSET_*` は config.py で管理）、OFF なら None。
    他のオプション（許容誤差・レイヤーの色など）は config.py にあり、画面には出さない
    （実行するのは config.py の値で、Step 4 の画面での確認は不要というユーザー判断）。
    """
    # ラベルのみ比較オプション（ユーザー要求により、この1項目のみ config.py ではなく Step4 の UI に置く）。
    # diff_labels.xlsx のラベル比較のみに影響し、差分DXF（図形のADDED/DELETED判定）には影響しない。
    label_only = st.checkbox(
        "ラベルのみで比較する（座標を無視）",
        value=False,
        key="label_only_diff",
        help=(
            "ONにすると、diff_labels.xlsx のラベル比較で座標を使わず、"
            "ラベル文字列の個数だけで新旧を比較します。"
            "同一座標での「名称変更」は検出できなくなります。"
            "（X/Y列は常に空欄になります）。"
        ),
    )

    # オフセット補正オプション。「ラベルのみで比較する」と同じ理由で config.py ではなく Step4 の UI に置く
    # ——ユーザーがペアごとに有効/無効を切り替えられるようにするため。既定ON。
    offset_compensation_enabled = st.checkbox(
        "オフセット補正を行う",
        value=True,
        key="offset_compensation_diff",
        help=(
            "ONにすると、変更がなく平行移動した一定の回路ブロックを「変化なし」と"
            "判断します。回路ブロックがまるごと別の位置に移動した場合、座標単位の"
            "比較では「削除＋追加」として検出されますが、この機能を有効にすると"
            "自動検出したオフセット（移動量）で一致する図形を UNCHANGED_OFFSET_OLD/"
            "UNCHANGED_OFFSET_NEW レイヤーに分類し、図面管理台帳の Unchanged Offset "
            "Entities 列にも記録します（diff_labels.xlsx のラベル比較には影響しません）。"
            "差分検出処理時間が長くなります。"
        ),
    )
    offset_detection = None
    if offset_compensation_enabled:
        offset_detection = OffsetDetectionConfig.from_settings(diff_config)
    return label_only, offset_compensation_enabled, offset_detection


def _run_diff_extraction(label_only, offset_compensation_enabled, offset_detection):
    """「差分抽出開始」が押されたときの処理。`create_diff_zip` を呼び、結果を session_state に保存する
    （成功したら再実行して画面を更新する）。

    設定値（許容誤差・レイヤーの色・ラベル比較の指定）は config.py から読む。
    """
    ignore_moved_labels = diff_config.IGNORE_MOVED_LABELS
    ignore_color_only_changes = diff_config.IGNORE_COLOR_ONLY_CHANGES
    tolerance = diff_config.DEFAULT_TOLERANCE
    deleted_color = diff_config.DEFAULT_DELETED_COLOR
    added_color = diff_config.DEFAULT_ADDED_COLOR
    unchanged_color = diff_config.DEFAULT_UNCHANGED_COLOR
    unchanged_offset_old_color = diff_config.DEFAULT_UNCHANGED_OFFSET_OLD_COLOR
    unchanged_offset_new_color = diff_config.DEFAULT_UNCHANGED_OFFSET_NEW_COLOR
    diff_label_patterns = label_filter_config.DIFF_LABEL_PREFIX_PATTERNS

    # 例外時は rerun しない（rerun するとエラー表示が一瞬で消え、原因が分からない）
    succeeded = False
    with st.spinner("差分抽出中..."):
        # 進捗メッセージは spinner の下に出すため、st.empty() は spinner の内側で
        # spinner の表示後に作る（他プロジェクトと同じ。view/common.py の status_placeholder_after_spinner 参照）
        status_placeholder = status_placeholder_after_spinner()

        try:
            # 処理時間の目安（段階と残り時間。model/progress_eta.py）。速さの物差しは約 0.03 秒で測る
            eta_speed = measure_speed_factor()
            step1_mode = st.session_state.step1_mode
            master_index, master_index_status = _resolve_master_index()
            zip_data, results, diff_labels_excel, updated_master, updated_drawing_list = diff_export.create_diff_zip(
                st.session_state.pairs,
                master_df=st.session_state.master_df,
                master_filename=st.session_state.master_file_name,
                tolerance=tolerance,
                deleted_color=deleted_color,
                added_color=added_color,
                unchanged_color=unchanged_color,
                unchanged_offset_old_color=unchanged_offset_old_color,
                unchanged_offset_new_color=unchanged_offset_new_color,
                diff_label_patterns=diff_label_patterns,
                eta_callback=status_placeholder.text,
                speed=eta_speed,
                on_error=st.error,
                ignore_moved_labels=ignore_moved_labels,
                ignore_color_only_changes=ignore_color_only_changes,
                step1_mode=step1_mode,
                source_drawing_numbers=set(st.session_state.source_files_dict.keys()),
                dest_drawing_numbers=set(st.session_state.dest_files_dict.keys()),
                drawing_list_df=st.session_state.drawing_list_df,
                label_only=label_only,
                offset_detection=offset_detection,
                master_index=master_index,
            )

            # セッション状態に保存
            # diff_labels.xlsx は zip_data の中にも同内容が含まれるため、
            # 二重に保持しない。プレビュー表示時に zip から読み出す
            # （has_diff_labels フラグのみ保持し、実体のbytesはここでは持たない）。
            st.session_state.zip_data = zip_data
            # ZIPファイル名の既定値に付ける時刻。処理完了時に1回だけ決めて固定する
            # （画面の再実行のたびに現在時刻を取ると、名前が変わり続けてしまう）
            st.session_state.zip_generated_at = now_jst()
            st.session_state.results = results
            st.session_state.has_diff_labels = bool(diff_labels_excel)
            st.session_state.designator_master_status = master_index_status
            st.session_state.processing_settings = {
                'tolerance': tolerance,
                'deleted_color': deleted_color,
                'added_color': added_color,
                'unchanged_color': unchanged_color,
                'unchanged_offset_old_color': unchanged_offset_old_color,
                'unchanged_offset_new_color': unchanged_offset_new_color,
                'offset_compensation_enabled': offset_compensation_enabled,
            }
            if updated_master is not None:
                st.session_state.master_df = updated_master
            if updated_drawing_list is not None:
                st.session_state.drawing_list_df = updated_drawing_list

            # メモリ解放
            gc.collect()
            succeeded = True

        except Exception as e:
            st.error(f"エラーが発生しました: {str(e)}")
            st.error(traceback.format_exc())
            gc.collect()
        finally:
            status_placeholder.empty()

    if succeeded:
        st.rerun()


def _sorted_results(results):
    """流用先（新）の ABC 順に並べた結果（表示用。results 自体〈zip 内のファイル生成順等〉は変えない）。"""
    return sorted(results, key=lambda r: r['main_drawing'] or '')


def _render_result_summary(results):
    """成功・一部失敗・全失敗の文言と、ペアごとの結果の表を出す。"""
    successful_count = sum(1 for r in results if r['success'])
    total_count = len(results)

    if successful_count == total_count:
        st.success(f"全{total_count}組のペアの差分抽出が完了しました")
    elif successful_count > 0:
        st.warning(f"{successful_count}/{total_count}組のペアの差分抽出が完了しましたが、一部のペアで処理に失敗しました。")
    else:
        st.error("全てのペアで処理に失敗しました ❌")

    # 結果詳細
    result_data = []
    for result in _sorted_results(results):
        status = "✅ 成功" if result['success'] else "❌ 失敗"
        entity_counts = result.get('entity_counts')

        row = {
            '流用先（新）': result['main_drawing'],
            '流用元（旧）': result['source_drawing'],
            '出力ファイル名': result['output_filename'],
            '関係': result.get('relation', 'なし')
        }

        # エンティティ数を追加（成功した場合のみ）
        if entity_counts:
            row['削除図形数'] = entity_counts.get('deleted_entities', '-')
            row['追加図形数'] = entity_counts.get('added_entities', '-')
            # オフセット一致図形数（2026-09-18新設。オフセット補正が無効、または
            # 検出0件のペアでは0または未使用のキーになるため .get() で読む。
            # 完全新規図面はentity_countsにこのキー自体が無いため'-'のまま）
            offset_entities = entity_counts.get('unchanged_offset_entities')
            row['変更なし図形数'] = offset_entities if offset_entities else '-'
            row['総図形数'] = entity_counts.get('total_entities', '-')
        else:
            row['削除図形数'] = '-'
            row['追加図形数'] = '-'
            row['変更なし図形数'] = '-'
            row['総図形数'] = '-'
        row['変更ラベル数'] = result.get('change_label_count', '-')

        row['ステータス'] = status
        result_data.append(row)

    # 削除図形数・追加図形数・総図形数・変更ラベル数は、完全新規図面の行では
    # 比較対象が無いため '-' 文字列、通常ペアの行では整数という混在object列に
    # なる（完全新規図面はentity_counts自体にdeleted_entitiesキーが無いため）。
    # 図面管理台帳のDeleted Entities等と同じ混在パターンのため、同じ
    # make_dataframe_arrow_compatible() でArrow変換エラーを予防する
    # （2026-09-16、実データ確認で発覚: pyarrowが先頭値からint型と推測し、
    # 後続の'-'で変換失敗するログが出ていた。表示のみの問題でStreamlitが
    # 自動フォールバックするため機能自体は壊れていなかったが、ログを汚していた）。
    st.dataframe(
        make_dataframe_arrow_compatible(pd.DataFrame(result_data)),
        width='stretch', hide_index=True,
    )


def _render_detected_offsets(results):
    """検出されたオフセットの一覧。オフセット補正が有効で、かつ1件以上検出されたペアがある場合のみ出す。"""
    pairs_with_offsets = [
        r for r in sorted(results, key=lambda r: r['main_drawing'] or '')
        if r.get('entity_counts') and r['entity_counts'].get('detected_offsets')
    ]
    if pairs_with_offsets:
        with st.expander(
            f"検出されたオフセット（{len(pairs_with_offsets)}ペア）", expanded=False
        ):
            for result in pairs_with_offsets:
                entity_counts = result['entity_counts']
                detected_offsets = entity_counts['detected_offsets']
                rejected_count = entity_counts.get('rejected_offset_candidates', 0)
                st.caption(f"**{result['main_drawing']} vs {result['source_drawing']}**（{len(detected_offsets)}個）")
                for d in detected_offsets:
                    dx, dy = d['offset']
                    compact_note = "（コンパクト救済）" if d.get('compact') else ""
                    st.caption(
                        f"　({dx:.2f}, {dy:.2f}) ｜ 一致: {d['matches']}件 ｜ "
                        f"形状の種類: {d['shapes']}種類 ｜ "
                        f"広がり: {d.get('span', 0.0):.1f}{compact_note}"
                    )
                if rejected_count > 0:
                    st.caption(f"　※ しきい値未満で不採用の候補: {rejected_count}個")


def render_diff_step(complete_pairs):
    """Step 4: 差分比較（ペアが準備完了時）。結果があれば、結果の表・出力内容プレビュー・Step 5・やり直しボタンを続けて出す。

    Args:
        complete_pairs: 差分抽出可能なペアのリスト
    """
    label_only, offset_compensation_enabled, offset_detection = _render_diff_options()

    # 比較開始ボタン
    # 「差分抽出可能なペア：N組」は表示しない（Step3の図面ペア・リストと同内容で既に確認済みのため）。
    if complete_pairs:
        has_results = bool(st.session_state.get('results'))
        if st.button("差分抽出開始", key="start_comparison", type="primary", disabled=has_results):
            _run_diff_extraction(label_only, offset_compensation_enabled, offset_detection)
    else:
        st.warning("比較対象となる旧図面がありません。旧図面をアップロードしてください。")

    # 結果の表示
    if 'results' in st.session_state and st.session_state.results:
        st.subheader("差分抽出結果")

        results = st.session_state.results
        settings = st.session_state.get('processing_settings', {})

        _render_result_summary(results)
        _render_detected_offsets(results)

        successful_results = [r for r in _sorted_results(results) if r['success']]
        has_diff_labels = st.session_state.get('has_diff_labels', False)
        render_output_previews(successful_results, has_diff_labels)

        if successful_results:
            render_download_step(collect_reference_files(successful_results), settings,
                                 collect_review_stores(successful_results))

        render_restart_button()
