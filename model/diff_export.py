"""
ペアリストに基づく差分DXF・ラベル差分Excel・図面管理台帳のZIP出力（UI 非依存のモデル層）。

streamlit には依存しないため、`tests/` から直接ユニットテストできる
（`model/pairing.py` と同じ方針）。エラー通知・進捗表示は呼び出し元から渡される
コールバック（`on_error`/`progress_callback`）経由で行う。
"""
import re
import os
import gc
import tempfile
import zipfile
from io import BytesIO
from typing import NamedTuple

import ezdxf

from .compare_dxf import (
    compare_dxf_files_and_generate_dxf, generate_all_added_dxf, PairFileCache,
)
from .extra_labels import extract_extra_labels
from .extract_labels import extract_labels, get_title_and_subtitle
from .label_diff import (
    compute_label_differences,
    filter_change_rows_by_patterns,
    round_labels_with_coordinates,
    build_diff_labels_workbook,
)
from .label_classifier import is_ref_designator_label
from .pairing import get_brand_new_drawing_pairs
from .progress_eta import (
    EtaItem, EtaTracker, KIND_NEW_ONLY, DETECT_REF_CANDIDATES, STAGE_LABELS_KEY, STAGE_NEW_ONLY,
)
from .master_ledger import (
    update_parent_child_master, save_master_to_bytes,
    update_drawing_list, parse_master_filename,
)
from config import diff_config, label_filter_config, extraction_config

DIFF_LABELS_FILENAME = "diff_labels.xlsx"


class _PairDocs:
    """1組（または完全新規図面1件）の処理で、同じ DXF を1回だけ読むための入れ物。

    ラベル比較（`label_diff`）・寸法値の抽出（`extra_labels`）・差分比較（`compare_dxf`）は、
    どれも同じ DXF を `ezdxf.readfile` で読んでいた。大きな図面では読み込みに約1.4秒・メモリ約100 MB
    かかるので、各処理の `doc_loader` に `get`／`take` を渡して共有する。共有する文書は読み取りのみ。
    読めないファイルは例外のまま（覚えない）で、呼び出し側が従来どおりのエラー処理をする。
    """

    def __init__(self):
        self._docs = {}

    def get(self, path):
        """読んで覚えておく（2回目からは覚えた文書を返す）。"""
        doc = self._docs.get(path)
        if doc is None:
            doc = ezdxf.readfile(path)
            self._docs[path] = doc
        return doc

    def take(self, path):
        """覚えていれば取り出して忘れる（最後の使用者用。比較は展開したら文書を手放す作りのため）。
        覚えていなければ読む（覚えない）。"""
        doc = self._docs.pop(path, None)
        return doc if doc is not None else ezdxf.readfile(path)

    def clear(self):
        self._docs.clear()


def _file_size(path):
    """ファイルの大きさ（バイト）。読めなければ 0（処理時間の目安の入力にだけ使う）。"""
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0


MARK_DEFINED = 'DEF'
MARK_CANDIDATE = 'CAN'
_MARK_RANK = {MARK_DEFINED: 2, MARK_CANDIDATE: 1, None: 0}


def _is_drawing_number(text):
    """ラベル全体が図番（`extraction_config.DRAWING_NUMBER_PATTERN`。例 EE5319-300-01B）か。"""
    return re.fullmatch(extraction_config.DRAWING_NUMBER_PATTERN, text.strip(), re.IGNORECASE) is not None


def _designator_mark(text, master_index=None):
    """ラベル1つの「機器符号候補」の値（'DEF'／'CAN'／None）を返す。

    DXF-extract-labels の `ref_designator.designator_mark()` と同じ規則
    （同ファイルは領域検出などに依存して重いので持ち込まず、規則だけをここに持つ）:
    (1) `master_index`（`designator_master.DesignatorMasterIndex`）に含まれれば 'DEF'
    (2) 機器符号候補パターン（`label_classifier.is_ref_designator_label()`）に一致すれば 'CAN'
    (3) どちらでもなければ None（空欄）。`master_index=None`（鍵なし等）なら DEF は出ない。

    **図番のラベルは常に None**（DXF-extract-labels との意図的な差）。分類器は図番の形
    （`EE5319-300-01B`）を候補パターンに一致と判定するが、DXF-extract-labels は図面情報枠の中の
    ラベルを最初から集めないので図番が候補に出ない。DXF-diff-manager は枠の中も含めて比べるため、
    ここで図番の形を外して同じ結果にする（2026-11-06、ユーザー指摘。共有の `label_classifier.py` は変えない）。
    """
    if text is None:
        return None
    if _is_drawing_number(text):
        return None
    if master_index is not None and master_index.contains(text):
        return MARK_DEFINED
    if is_ref_designator_label(text):
        return MARK_CANDIDATE
    return None


def _annotate_ref_designator_candidates(change_rows, master_index=None):
    """change_rows の各行に「機器符号候補」キー（'DEF'／'CAN'／None）を付与し、
    DEF または CAN の行数を返す（Summary の「機器符号候補数」）。

    行の値は Old Label・New Label それぞれの判定（`_designator_mark()`）の強い方
    （DEF > CAN > 空欄）。完全新規図面のシートは Old Label が常に None のため、
    実質 New Label だけで決まる。

    change_rows を破壊的に変更する。
    """
    count = 0
    for row in change_rows:
        marks = (_designator_mark(row.get('Old Label'), master_index),
                 _designator_mark(row.get('New Label'), master_index))
        mark = max(marks, key=lambda m: _MARK_RANK[m])
        row['機器符号候補'] = mark
        if mark is not None:
            count += 1
    return count



class _DiffSettings(NamedTuple):
    """`create_diff_zip` の設定値（既定値を config から埋めた後のもの）。"""
    tolerance: float
    deleted_color: int
    added_color: int
    unchanged_color: int
    unchanged_offset_old_color: int
    unchanged_offset_new_color: int
    diff_label_patterns: list
    ignore_moved_labels: bool
    ignore_color_only_changes: bool
    label_only: bool
    offset_detection: object
    master_index: object


def _resolve_settings(tolerance, deleted_color, added_color, unchanged_color,
                      unchanged_offset_old_color, unchanged_offset_new_color,
                      diff_label_patterns, ignore_moved_labels, ignore_color_only_changes,
                      label_only, offset_detection, master_index):
    """None の設定値を config の既定値で埋めて `_DiffSettings` にする。"""
    return _DiffSettings(
        tolerance=diff_config.DEFAULT_TOLERANCE if tolerance is None else tolerance,
        deleted_color=diff_config.DEFAULT_DELETED_COLOR if deleted_color is None else deleted_color,
        added_color=diff_config.DEFAULT_ADDED_COLOR if added_color is None else added_color,
        unchanged_color=diff_config.DEFAULT_UNCHANGED_COLOR if unchanged_color is None else unchanged_color,
        unchanged_offset_old_color=(diff_config.DEFAULT_UNCHANGED_OFFSET_OLD_COLOR
                                    if unchanged_offset_old_color is None else unchanged_offset_old_color),
        unchanged_offset_new_color=(diff_config.DEFAULT_UNCHANGED_OFFSET_NEW_COLOR
                                    if unchanged_offset_new_color is None else unchanged_offset_new_color),
        diff_label_patterns=(label_filter_config.DIFF_LABEL_PREFIX_PATTERNS
                             if diff_label_patterns is None else diff_label_patterns),
        ignore_moved_labels=ignore_moved_labels,
        ignore_color_only_changes=ignore_color_only_changes,
        label_only=label_only,
        offset_detection=offset_detection,
        master_index=master_index,
    )


class _DiffOutputs:
    """処理しながら貯める出力（結果・diff_labels.xlsx のシートと Summary 行・DXF から取ったタイトル）。"""

    def __init__(self):
        self.results = []
        self.diff_label_sheets = []
        self.summary_data = []
        self.pair_extracted_info = {}  # main_drawing → {title, subtitle} (DXF から抽出)
        self.label_cache = {}


class _Run:
    """`create_diff_zip` 1回の処理で、各段階の関数が共有するもの。"""

    def __init__(self, settings, outputs, zip_file, pair_cache, pair_docs, eta_tracker,
                 brand_new_eta_index, report_error, progress_callback, total_pairs):
        self.settings = settings
        self.outputs = outputs
        self.zip_file = zip_file
        self.pair_cache = pair_cache
        self.pair_docs = pair_docs
        self.eta_tracker = eta_tracker
        self.brand_new_eta_index = brand_new_eta_index  # 完全新規図面の `id(pair)` → 目安の項目の番号
        self.report_error = report_error
        self.progress_callback = progress_callback
        self.total_pairs = total_pairs


def _build_eta_tracker(complete_pairs, brand_new_pairs, offset_detection, eta_callback, speed):
    """処理時間の目安の `EtaTracker` と、完全新規図面の項目の位置（`id(pair)` → 番号）を返す。

    eta_callback が None なら (None, {})。items は complete_pairs の順に続けて、DXF のある完全新規図面。
    """
    if eta_callback is None:
        return None, {}
    brand_new_eta_index = {}
    eta_items = []
    for pair in complete_pairs:
        eta_items.append(EtaItem(
            label=f"{pair['main_drawing']} vs {pair['source_drawing']}",
            old_bytes=_file_size(pair['source_file_info'].get('temp_path')),
            new_bytes=_file_size(pair['main_file_info'].get('temp_path')),
            offset_detection=offset_detection is not None,
            max_candidates=(offset_detection.max_candidates if offset_detection is not None
                            else DETECT_REF_CANDIDATES),
        ))
    for pair in brand_new_pairs:
        temp_path = (pair.get('main_file_info') or {}).get('temp_path')
        if not temp_path:
            continue
        brand_new_eta_index[id(pair)] = len(eta_items)
        eta_items.append(EtaItem(label=str(pair.get('main_drawing')), old_bytes=0,
                                 new_bytes=_file_size(temp_path), kind=KIND_NEW_ONLY))
    return EtaTracker(eta_items, eta_callback, speed=speed), brand_new_eta_index


def _pair_result(pair, output_filename, success, entity_counts, change_label_count, error=None):
    """1組の結果の辞書（`create_diff_zip` の戻り値 `results` の要素）。error があるときだけ 'error' キーを持つ。"""
    main_drawing = pair['main_drawing']
    source_drawing = pair['source_drawing']
    if error is not None:
        return {
            'pair_name': f"{main_drawing} vs {source_drawing}",
            'main_drawing': main_drawing,
            'source_drawing': source_drawing,
            'output_filename': output_filename,
            'success': False,
            'error': error,
            'relation': pair.get('relation', 'なし'),
            'entity_counts': None,
            'change_label_count': change_label_count
        }
    return {
        'pair_name': f"{main_drawing} vs {source_drawing}",
        'main_drawing': main_drawing,
        'source_drawing': source_drawing,
        'output_filename': output_filename,
        'success': success,
        'entity_counts': entity_counts,
        'relation': pair.get('relation', 'なし'),
        'change_label_count': change_label_count
    }


def _compare_labels(pair, run):
    """1組のラベル比較。戻り値は (変更行のリスト, 変更ラベル数, extra_info)。

    ラベル比較が失敗しても例外は出さない（エラーを通知して、行は空のまま DXF の比較に進む）。
    """
    settings = run.settings
    main_drawing = pair['main_drawing']
    change_rows = []
    change_label_count = 0
    extra_info = {'labels_new': [], 'invalid_ref_designators': []}
    try:
        change_rows, unchanged_entries, extra_info = compute_label_differences(
            pair['main_file_info']['temp_path'],
            pair['source_file_info']['temp_path'],
            tolerance=settings.tolerance,
            label_cache=run.outputs.label_cache,
            ignore_moved_labels=settings.ignore_moved_labels,
            new_file_original_name=pair.get('main_file_info', {}).get('filename'),
            label_only=settings.label_only,
            doc_loader=run.pair_docs.get,
        )
        change_rows = filter_change_rows_by_patterns(change_rows, settings.diff_label_patterns)
        change_label_count = len(change_rows)
    except Exception as e:
        run.report_error(f"ラベル比較中にエラーが発生しました ({main_drawing}): {str(e)}")
        change_rows = []
    return change_rows, change_label_count, extra_info


def _record_pair_labels(pair, change_rows, extra_info, run):
    """1組のラベル比較の結果を、diff_labels.xlsx のシートと Summary 行・タイトルの記録に足す。"""
    outputs = run.outputs
    main_drawing = pair['main_drawing']
    source_drawing = pair['source_drawing']
    ref_designator_count = _annotate_ref_designator_candidates(change_rows, run.settings.master_index)

    added_count = sum(1 for r in change_rows if r['Old Label'] is None)
    deleted_count = sum(1 for r in change_rows if r['New Label'] is None)
    changed_count = sum(1 for r in change_rows if r['Old Label'] is not None and r['New Label'] is not None)
    resolved_title = extra_info.get('title') or pair.get('title')
    resolved_subtitle = extra_info.get('subtitle') or pair.get('subtitle')
    outputs.pair_extracted_info[main_drawing] = {'title': resolved_title, 'subtitle': resolved_subtitle}
    outputs.summary_data.append({
        '図番': main_drawing,
        '流用元図番': source_drawing,
        '追加ラベル数': added_count,
        '削除ラベル数': deleted_count,
        '変更ラベル数': changed_count,
        '機器符号候補数': ref_designator_count,
        'タイトル': resolved_title,
        'サブタイトル': resolved_subtitle,
    })

    outputs.diff_label_sheets.append({
        'sheet_name': main_drawing,
        'rows': change_rows,
        'old_label_name': f"Old: {source_drawing}",
        'new_label_name': f"New: {main_drawing}"
    })


def _compare_pair_dxf(index, pair, output_filename, temp_output, change_label_count, run):
    """1組の DXF を比較して差分DXFを ZIP に入れ、結果の辞書を返す（失敗しても例外は出さず、失敗の結果を返す）。

    `compare_dxf_files_and_generate_dxf()` は file_old のみに存在するエンティティを DELETED、file_new のみに
    存在するエンティティを ADDED として出力する。流用元図番（旧）を file_old、図番（新）を file_new に渡す
    （逆にすると ADDED/DELETED レイヤーの内容が入れ替わる）。
    """
    settings = run.settings
    main_drawing = pair['main_drawing']
    source_drawing = pair['source_drawing']
    try:
        if run.progress_callback:
            run.progress_callback(index - 1, run.total_pairs, f"{main_drawing} vs {source_drawing} 処理中")

        success, entity_counts = compare_dxf_files_and_generate_dxf(
            pair['source_file_info']['temp_path'],   # 基準ファイルOLD (旧) → DELETED の判定基準
            pair['main_file_info']['temp_path'],     # 比較対象ファイルNEW (新) → ADDED の判定基準
            temp_output,
            tolerance=settings.tolerance,
            deleted_color=settings.deleted_color,
            added_color=settings.added_color,
            unchanged_color=settings.unchanged_color,
            unchanged_offset_old_color=settings.unchanged_offset_old_color,
            unchanged_offset_new_color=settings.unchanged_offset_new_color,
            offset_new=None,
            pair_cache=run.pair_cache,
            ignore_color_only_changes=settings.ignore_color_only_changes,
            offset_detection=settings.offset_detection,
            progress=run.eta_tracker.stage if run.eta_tracker is not None else None,
            doc_loader=run.pair_docs.take,
        )

        if success:
            run.zip_file.write(temp_output, arcname=output_filename)
            return _pair_result(pair, output_filename, True, entity_counts, change_label_count)
        return _pair_result(pair, output_filename, False, None, change_label_count)

    except Exception as e:
        run.report_error(f"ペア {main_drawing} vs {source_drawing} の図面作成中にエラーが発生しました: {str(e)}")
        return _pair_result(pair, output_filename, False, None, change_label_count, error=str(e))
    finally:
        run.pair_docs.clear()
        try:
            os.unlink(temp_output)
        except Exception:
            pass


def _process_pair(index, pair, run):
    """1組（流用元・流用先）の処理: ラベル比較 → 差分DXF → 結果の記録。"""
    output_filename = f"{pair['main_drawing']}_vs_{pair['source_drawing']}.dxf"
    temp_output = tempfile.NamedTemporaryFile(delete=False, suffix=".dxf").name

    if run.eta_tracker is not None:
        run.eta_tracker.begin_item(index - 1)
        run.eta_tracker.stage(STAGE_LABELS_KEY)

    change_rows, change_label_count, extra_info = _compare_labels(pair, run)
    _record_pair_labels(pair, change_rows, extra_info, run)

    run.outputs.results.append(
        _compare_pair_dxf(index, pair, output_filename, temp_output, change_label_count, run))

    if run.eta_tracker is not None:
        run.eta_tracker.end_item()

    if run.progress_callback:
        run.progress_callback(index, run.total_pairs,
                              f"{pair['main_drawing']} vs {pair['source_drawing']} 処理完了")


def _generate_brand_new_dxf(pair, file_info, output_filename, run):
    """完全新規図面の DXF（全要素 ADDED）を作って ZIP に入れる。戻り値は図形数（作れなかったら None）。"""
    settings = run.settings
    main_drawing = pair.get('main_drawing')
    temp_output = tempfile.NamedTemporaryFile(delete=False, suffix=".dxf").name
    if run.eta_tracker is not None:
        run.eta_tracker.begin_item(run.brand_new_eta_index[id(pair)])
        run.eta_tracker.stage(STAGE_NEW_ONLY)
    try:
        success, count = generate_all_added_dxf(
            file_info['temp_path'], temp_output,
            tolerance=settings.tolerance,
            deleted_color=settings.deleted_color,
            added_color=settings.added_color,
            unchanged_color=settings.unchanged_color,
            unchanged_offset_old_color=settings.unchanged_offset_old_color,
            unchanged_offset_new_color=settings.unchanged_offset_new_color,
            ignore_color_only_changes=settings.ignore_color_only_changes,
            doc_loader=run.pair_docs.get,
        )
        if not success or count is None:
            return None
        run.zip_file.write(temp_output, arcname=output_filename)
        return count
    except Exception as e:
        run.report_error(f"完全新規図面のDXF作成中にエラーが発生しました ({main_drawing}): {str(e)}")
        return None
    finally:
        if run.eta_tracker is not None:
            run.eta_tracker.end_item()
        try:
            os.unlink(temp_output)
        except Exception:
            pass


def _extract_brand_new_labels(file_info, run):
    """完全新規図面のラベル一覧とタイトル情報を取る。戻り値は (labels, info_new)。

    DXF は `generate_all_added_dxf()` が読んだ文書を共有する（読めなかったときは doc=None で、
    `extract_labels()` が自分で読んで失敗する）。寸法値・属性値もラベルに足す
    （ペア比較の `label_diff._load_labels_with_cache()` と同じ）。取れなかったら ([], {})。
    """
    try:
        try:
            brand_new_doc = run.pair_docs.get(file_info['temp_path'])
        except Exception:
            brand_new_doc = None
        labels, info_new = extract_labels(
            file_info['temp_path'],
            include_coordinates=True,
            extract_title_option=True,
            extract_drawing_numbers_option=True,
            original_filename=file_info.get('filename'),
            doc=brand_new_doc,
        )
        labels = list(labels) + extract_extra_labels(file_info['temp_path'], doc=brand_new_doc)
    except Exception:
        labels, info_new = [], {}
    brand_new_doc = None
    run.pair_docs.clear()
    return labels, info_new


def _record_brand_new_labels(pair_with_counts, labels, info_new, run):
    """完全新規図面のラベルを diff_labels.xlsx のシート（New 側のみ。Old 側は常に空）と Summary 行に足す。"""
    settings = run.settings
    outputs = run.outputs
    main_drawing = pair_with_counts.get('main_drawing')

    # 方式C（pair_list）はファイル名のみで図番を識別し DXF 解析を行わない（_extract_by_filename）ため、
    # main_file_info に title/subtitle が入っていない。complete ペアは差分抽出時に extra_info から
    # 取得するが、完全新規図面は差分抽出を行わないので、ここで個別に抽出した値を使う。
    # 方式A/Bは title/subtitle 取得済みのためそのまま。
    if not pair_with_counts.get('title'):
        pair_with_counts['title'] = info_new.get('title')
        pair_with_counts['subtitle'] = info_new.get('subtitle')

    resolved_title = pair_with_counts.get('title')
    resolved_subtitle = pair_with_counts.get('subtitle')
    outputs.pair_extracted_info[main_drawing] = {'title': resolved_title, 'subtitle': resolved_subtitle}

    if settings.label_only:
        # ラベルのみ比較モードでは座標を使わない（D2: X/Yは空欄のまま）。
        change_rows = [
            {'X': None, 'Y': None, 'Old Label': None, 'New Label': label}
            for label, _x, _y in labels
        ]
    else:
        rounded_labels = round_labels_with_coordinates(labels, settings.tolerance)
        change_rows = [
            {'X': x, 'Y': y, 'Old Label': None, 'New Label': label}
            for label, x, y in rounded_labels
        ]
    change_rows = filter_change_rows_by_patterns(change_rows, settings.diff_label_patterns)
    change_rows.sort(key=lambda r: r['New Label'] or '')
    ref_designator_count = _annotate_ref_designator_candidates(change_rows, settings.master_index)

    outputs.diff_label_sheets.append({
        'sheet_name': main_drawing,
        'rows': change_rows,
        'old_label_name': 'Old: none',
        'new_label_name': f'New: {main_drawing}',
    })
    outputs.summary_data.append({
        '図番': main_drawing,
        '流用元図番': 'none',
        '追加ラベル数': len(change_rows),
        '削除ラベル数': 0,
        '変更ラベル数': 0,
        '機器符号候補数': ref_designator_count,
        'タイトル': resolved_title,
        'サブタイトル': resolved_subtitle,
    })


def _process_brand_new(pair, run):
    """完全新規図面（流用元の参照がない図面）1件の処理: DXF（全要素 ADDED）→ 結果 → ラベル一覧。

    比較対象が無いため、complete_pairs の処理（`_process_pair`）の対象外で、単独のファイルから作る。
    台帳の作成有無に関わらず出力する。図形数は `generate_all_added_dxf()` が返す値をそのまま使う
    （`count_entities_in_dxf_file()` と同じ抽出経路・重複排除のため、台帳の Added/Total Entities は変わらない）。
    戻り値: 台帳の更新に渡す、図形数つきのペア（スキップ・失敗したら None）。
    """
    run.pair_docs.clear()  # 前の図面の文書を手放す（途中のスキップでも残さない）
    main_drawing = pair.get('main_drawing')
    file_info = pair.get('main_file_info')
    if not file_info or not file_info.get('temp_path'):
        return None  # ファイル未アップロードのため算出不可

    output_filename = f"{main_drawing}_vs_none.dxf"
    count = _generate_brand_new_dxf(pair, file_info, output_filename, run)
    if count is None:
        return None

    run.outputs.results.append({
        'pair_name': f"{main_drawing} vs none",
        'main_drawing': main_drawing,
        'source_drawing': 'none',
        'output_filename': output_filename,
        'success': True,
        'entity_counts': {'added_entities': count, 'total_entities': count},
        'relation': '完全新規図面',
    })

    pair_with_counts = dict(pair, relation='完全新規図面')
    pair_with_counts['entity_counts'] = {'added_entities': count, 'total_entities': count}

    labels, info_new = _extract_brand_new_labels(file_info, run)
    _record_brand_new_labels(pair_with_counts, labels, info_new, run)
    return pair_with_counts


def _update_master(master_df, complete_pairs, results, pair_extracted_info, brand_new_with_counts):
    """図面管理台帳を、成功したペアの結果（図形数つき）と完全新規図面で更新する。"""
    pairs_with_entity_counts = []
    for result in results:
        if result['success']:
            original_pair = next((p for p in complete_pairs
                                 if p['main_drawing'] == result['main_drawing']
                                 and p['source_drawing'] == result['source_drawing']), None)

            if original_pair:
                pair_with_counts = original_pair.copy()
                pair_with_counts['entity_counts'] = result['entity_counts']
                extracted = pair_extracted_info.get(result['main_drawing'], {})
                if extracted.get('title'):
                    pair_with_counts['title'] = extracted['title']
                if extracted.get('subtitle'):
                    pair_with_counts['subtitle'] = extracted['subtitle']
                pairs_with_entity_counts.append(pair_with_counts)

    if pairs_with_entity_counts:
        master_df, _ = update_parent_child_master(master_df, pairs_with_entity_counts)

    if brand_new_with_counts:
        master_df, _ = update_parent_child_master(master_df, brand_new_with_counts)
    return master_df


def _update_package_list(drawing_list_df, pairs, results, pair_extracted_info, master_filename):
    """Drawing List（Package List）を更新する（Child Drawing Number でユニーク、新規のみ追加）。

    Master（master_df）とは異なり、対象は「差分抽出が成功したペア」に限らず pairs 全件
    （Type A: プール内の全ファイル、Type B: 流用先のすべて、Type C: ペアリストの全行）。
    `build_pairs()`/`build_pairs_from_list()` はステータスを問わず main_drawing を1件も欠かさず
    含むため、pairs をそのまま走査すれば各方式の「Step2でアップロードした対象すべて」を過不足なくカバーできる
    （model/pairing.py 参照）。
    """
    shiban, module, side = parse_master_filename(master_filename)
    # main_drawing → entity_counts。Unchanged Offset Entities 列を Package List にも記録するため。
    # results は通常ペア・完全新規図面の両方を含み、いずれも 'entity_counts' キーを持つ
    # （完全新規図面には unchanged_offset_entities キー自体が無いため .get() は None を返し、
    # その場合は空欄のまま記録される——比較対象が無いため妥当な扱い）。
    entity_counts_by_child = {
        r['main_drawing']: r.get('entity_counts')
        for r in results if r.get('success') and r.get('entity_counts')
    }
    drawing_list_entries = []
    seen_children = set()
    for pair in pairs:
        child = pair.get('main_drawing')
        if not child or child in seen_children:
            continue
        seen_children.add(child)

        extracted = pair_extracted_info.get(child)
        if extracted:
            title = extracted.get('title')
            subtitle = extracted.get('subtitle')
        else:
            title = pair.get('title')
            subtitle = pair.get('subtitle')
            file_info = pair.get('main_file_info')
            # complete 以外（missing_source等）やdiff未実行のファイルは title/subtitle 未抽出のことが
            # 多いため、実ファイルがあればここで個別に抽出を試みる（完全新規図面と同じフォールバック）。
            if not title and file_info and file_info.get('temp_path'):
                try:
                    title, subtitle = get_title_and_subtitle(
                        file_info['temp_path'],
                        original_filename=file_info.get('filename'),
                    )
                except Exception:
                    pass

        child_entity_counts = entity_counts_by_child.get(child)
        drawing_list_entries.append({
            'main_drawing': child,
            'source_drawing': pair.get('source_drawing'),
            'title': title,
            'subtitle': subtitle,
            'unchanged_offset_entities': (
                child_entity_counts.get('unchanged_offset_entities')
                if child_entity_counts else None
            ),
        })

    if drawing_list_entries:
        drawing_list_df, _ = update_drawing_list(
            drawing_list_df, drawing_list_entries, shiban, module, side
        )
    return drawing_list_df


def _sort_by_drawing_number(summary_data, diff_label_sheets):
    """Summary シートの「図番」欄・ペアシートの並び順を図番のABC順にして返す。

    summary_data と diff_label_sheets は1ペアにつき1件ずつ同じ順序で追加されているため（同一図番が
    複数ペアに登場する場合は元の順序を保つ = 安定ソート）、インデックスベースで両方を同じ並びに揃える。
    """
    if summary_data:
        sort_order = sorted(range(len(summary_data)), key=lambda i: summary_data[i].get('図番') or '')
        summary_data = [summary_data[i] for i in sort_order]
        diff_label_sheets = [diff_label_sheets[i] for i in sort_order]
    return summary_data, diff_label_sheets


def create_diff_zip(pairs, master_df=None, master_filename=None, tolerance=None,
                    deleted_color=None, added_color=None, unchanged_color=None,
                    unchanged_offset_old_color=None, unchanged_offset_new_color=None,
                    diff_label_patterns=None, progress_callback=None, on_error=None,
                    ignore_moved_labels=False, ignore_color_only_changes=False,
                    step1_mode=None,
                    source_drawing_numbers=None, dest_drawing_numbers=None,
                    drawing_list_df=None, label_only=False, offset_detection=None,
                    master_index=None, eta_callback=None, speed=1.0):
    """
    ペアリストに基づいて差分DXFファイルを作成し、ZIPアーカイブを生成

    Args:
        pairs: ペア情報のリスト
        master_df: 図面管理台帳DataFrame（Noneでない場合はZIPに含める）
        master_filename: 図面管理台帳のファイル名（Noneの場合はconfigのデフォルト名を使用）
        tolerance: 座標許容誤差（Noneの場合はconfigのデフォルト値を使用）
        deleted_color: DELETEDエンティティの色（Noneの場合はconfigのデフォルト値を使用）
        added_color: ADDEDエンティティの色（Noneの場合はconfigのデフォルト値を使用）
        unchanged_color: 変更なしエンティティの色（Noneの場合はconfigのデフォルト値を使用）
        unchanged_offset_old_color: UNCHANGED_OFFSET_OLDエンティティの色
            （Noneの場合はconfigのデフォルト値を使用）
        unchanged_offset_new_color: UNCHANGED_OFFSET_NEWエンティティの色
            （Noneの場合はconfigのデフォルト値を使用）
        diff_label_patterns: diff_labels.xlsx の差分行を絞り込む先頭一致の正規表現リスト
            （Noneの場合は config.label_filter_config.DIFF_LABEL_PREFIX_PATTERNS を使用。
            filter_change_rows_by_patterns 参照。空リストなら絞り込みなし）
        progress_callback: (current, total, message) を受け取る進捗関数（任意）
        on_error: (message) を受け取るエラー通知関数（任意。streamlit非依存のため
            st.error() を直接呼ばず、呼び出し元から渡してもらう）
        ignore_moved_labels: True の場合、diff_labels.xlsx で同一ラベルの削除件数・
            追加件数が一致する分を「移動しただけ」とみなし変更候補から除外する
            （compute_label_differences 参照。差分DXFのエンティティ比較には影響しない）
        ignore_color_only_changes: True の場合、差分DXFで座標・形状が一致し color
            だけが異なるエンティティを UNCHANGED として扱う
            （compare_dxf_files_and_generate_dxf/generate_all_added_dxf 参照。
            diff_labels.xlsx のラベル比較には影響しない）
        step1_mode: ペアリング方式（完全新規図面の判定に使用）
        source_drawing_numbers/dest_drawing_numbers: 完全新規図面判定
            （get_brand_new_drawing_pairs、mode='auto'時のみ使用）に渡す図番集合
        drawing_list_df: Drawing List DataFrame（Noneの場合は空から開始）。
            master_df と異なり、既存の Child Drawing Number は上書きされず、
            新規の Child Drawing Number のみが追加される（update_drawing_list 参照）
        label_only: True の場合、diff_labels.xlsx のラベル比較を座標を使わず
            ラベル文字列だけで行う（compute_label_differences の label_only 参照）。
            差分DXF（図形のADDED/DELETED/UNCHANGED判定）には影響しない。
            True の場合、ignore_moved_labels は無視される（座標を見ないラベルのみ
            比較は移動の吸収を最初から内包しているため）。
        offset_detection: 差分DXFのオフセット補正（変更がなく平行移動した一定の
            図形グループを「変化なし」と判定する機能）の自動検出設定
            （`model.offset_detector.OffsetDetectionConfig`。None なら無効。
            Step4「オフセット補正を行う」チェックボックスから渡される）。
            compare_dxf_files_and_generate_dxf() にそのまま渡す——完全新規図面
            （generate_all_added_dxf()）は比較対象が無いため対象外。
        master_index: 機器符号一覧の索引（`designator_master.DesignatorMasterIndex`。
            `contains(label)` を持つもの）。diff_labels.xlsx の「機器符号候補」列で
            一覧にあるラベルを 'DEF' にする。None（鍵なし等）なら 'CAN'／空欄のみ。
        eta_callback: 段階と残り時間の目安の文面（2行のテキスト）を受け取る関数（省略可。画面の
            `st.empty().text` を渡す）。None なら何もしない（従来と同じ。結果は変わらない）。
            `progress_callback`（組の単位の進捗）とは別で、画面はどちらか一方だけを渡す
            （1つの表示欄に2者が書かない）。文面の作り方は model/progress_eta.py。
        speed: 速さの物差し（`progress_eta.measure_speed_factor()` の値。基準の PC で 1.0）。
            目安の上限を伸び縮みさせる。eta_callback が None なら使わない。

    Returns:
        tuple: (zip_data, results, diff_labels_excel, master_df, drawing_list_df)
    """

    def report_error(message):
        if on_error:
            on_error(message)

    settings = _resolve_settings(
        tolerance, deleted_color, added_color, unchanged_color,
        unchanged_offset_old_color, unchanged_offset_new_color,
        diff_label_patterns, ignore_moved_labels, ignore_color_only_changes,
        label_only, offset_detection, master_index)

    outputs = _DiffOutputs()
    zip_buffer = BytesIO()
    complete_pairs = [p for p in pairs if p['status'] == 'complete']
    total_pairs = len(complete_pairs)

    # 完全新規図面（流用元の参照がない図面）。DXF を出力するのは complete_pairs の処理の後だが、
    # 処理時間の目安（全体の残り）を出すためにここで求める（結果は同じ。`pairs` は変更しない）
    brand_new_pairs = get_brand_new_drawing_pairs(
        pairs, step1_mode,
        source_drawing_numbers=source_drawing_numbers,
        dest_drawing_numbers=dest_drawing_numbers,
    ) if step1_mode else []

    eta_tracker, brand_new_eta_index = _build_eta_tracker(
        complete_pairs, brand_new_pairs, offset_detection, eta_callback, speed)

    # 同じファイルが複数ペアの基準/比較対象として再利用される場合（RevUp/流用チェーンで同じ親図面が
    # 複数の子の流用元になる等）の再解析を避けるキャッシュ。OLD側・NEW側とも EntityExpander の展開は
    # 常に生座標（global_offset=None）で行われるため、キャッシュキーは両側とも (file_path, None) で揃える
    # （オフセット値が違ってもエンティティ展開結果は変わらない）。
    pair_cache_keys = (
        [(p['main_file_info']['temp_path'], None) for p in complete_pairs] +
        [(p['source_file_info']['temp_path'], None) for p in complete_pairs]
    )
    pair_cache = PairFileCache(pair_cache_keys)

    pair_docs = _PairDocs()

    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
        run = _Run(settings, outputs, zip_file, pair_cache, pair_docs, eta_tracker,
                   brand_new_eta_index, report_error, progress_callback, total_pairs)

        for index, pair in enumerate(complete_pairs, start=1):
            _process_pair(index, pair, run)

        brand_new_with_counts = []
        for pair in brand_new_pairs:
            pair_with_counts = _process_brand_new(pair, run)
            if pair_with_counts is not None:
                brand_new_with_counts.append(pair_with_counts)
        pair_docs.clear()

        if eta_tracker is not None:
            eta_tracker.begin_finalize()

        # 図面管理台帳を結果で更新（エンティティ数を含む）
        if master_df is not None:
            master_df = _update_master(master_df, complete_pairs, outputs.results,
                                       outputs.pair_extracted_info, brand_new_with_counts)
            drawing_list_df = _update_package_list(drawing_list_df, pairs, outputs.results,
                                                   outputs.pair_extracted_info, master_filename)

        summary_data, diff_label_sheets = _sort_by_drawing_number(
            outputs.summary_data, outputs.diff_label_sheets)

        diff_labels_excel = build_diff_labels_workbook(
            diff_label_sheets,
            summary_data=summary_data if summary_data else None,
            include_ref_designator_column=True,
        )

        if diff_labels_excel:
            zip_file.writestr(DIFF_LABELS_FILENAME, diff_labels_excel)

        if master_df is not None:
            master_excel_data = save_master_to_bytes(
                master_df, mode=step1_mode,
                drawing_list_df=drawing_list_df,
            )
            output_master_filename = master_filename if master_filename else diff_config.MASTER_FILENAME
            zip_file.writestr(output_master_filename, master_excel_data)

    zip_buffer.seek(0)
    zip_data = zip_buffer.getvalue()
    results = outputs.results

    # メモリ解放: 大きなデータ構造を削除
    del diff_label_sheets, outputs, run
    gc.collect()

    return zip_data, results, diff_labels_excel, master_df, drawing_list_df
