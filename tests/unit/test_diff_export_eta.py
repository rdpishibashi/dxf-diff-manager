"""
このテストが守るもの: `create_diff_zip(eta_callback=…)` が処理時間の目安の文面を出し、しかも結果を変えないこと。

背景（2026-12-17、docs/handoff_eta_display.md の第6章）:
    大きな組は差分比較に100秒〜数分かかる。画面（app.py）は eta_callback に `st.empty().text` を渡し、
    ラベル比較の前から、段階と残り時間の文面を出す。eta_callback を渡さない（既定 None）ときは従来と同じで、
    渡しても ZIP の中身・results は変わらない。完全新規図面を求める位置を関数の先頭に移したので、
    完全新規図面を含む組み合わせでも結果が同じことをここで確かめる。

実行:
    cd DXF-diff-manager
    python -m pytest tests/unit/test_diff_export_eta.py -v
"""
import io
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ezdxf
import pandas as pd
import pytest

import model.diff_export as diff_export
from model.diff_export import create_diff_zip
from model.offset_detector import OffsetDetectionConfig
from model.pairing import build_pairs_from_list


def _dxf(path, *labels):
    doc = ezdxf.new()
    for i, label in enumerate(labels):
        doc.modelspace().add_text(label, dxfattribs={'insert': (i * 10, 0)})
    doc.saveas(path)
    return path


@pytest.fixture
def mixed_pairs(tmp_path):
    """通常の組1つ（OLD-001 → NEW-001）と、完全新規図面1つ（BRANDNEW-001）。"""
    d = str(tmp_path)
    files = {
        'OLD-001': {'temp_path': _dxf(os.path.join(d, 'OLD-001.dxf'), 'OLD_ONLY', 'COMMON'),
                    'title': None, 'subtitle': None, 'filename': 'OLD-001.dxf'},
        'NEW-001': {'temp_path': _dxf(os.path.join(d, 'NEW-001.dxf'), 'NEW_ONLY', 'COMMON'),
                    'title': None, 'subtitle': None, 'filename': 'NEW-001.dxf'},
        'BRANDNEW-001': {'temp_path': _dxf(os.path.join(d, 'BRANDNEW-001.dxf'), 'X1', 'X2'),
                         'title': None, 'subtitle': None, 'filename': 'BRANDNEW-001.dxf'},
    }
    df = pd.DataFrame({'流用元図番': ['OLD-001', ''], '流用先図番': ['NEW-001', 'BRANDNEW-001']})
    return build_pairs_from_list(df, files)


def _config():
    return OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20, max_candidates=50,
                                  max_instances_per_shape=8, compact_min_matches=4,
                                  compact_min_distinct_shapes=2, compact_max_span=15.0)


def _zip_summary(zip_data):
    with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
        return sorted(zf.namelist())


def test_messages_cover_labels_pair_stages_new_only_and_finalize(mixed_pairs):
    messages = []
    create_diff_zip(mixed_pairs, step1_mode='pair_list', offset_detection=_config(),
                    eta_callback=messages.append)
    joined = '\n'.join(messages)
    assert "NEW-001 vs OLD-001（1/2組）: ラベルを比較中" in joined
    assert "NEW-001 vs OLD-001（1/2組）: 差分DXFを出力中" in joined
    assert "BRANDNEW-001（2/2組）: 完全新規図面を出力中" in joined
    assert messages[-1] == "台帳と diff_labels.xlsx を作成中\n残り 数秒"
    # どの文面も2行（段階の行と残り時間の行）
    assert all(len(m.splitlines()) == 2 for m in messages)


def test_first_message_arrives_before_label_comparison(mixed_pairs, monkeypatch):
    """ラベル比較は大きな図面で数秒かかる。その前に最初の文面が出ている。"""
    messages = []
    seen_at_label_start = []
    original = diff_export.compute_label_differences

    def spy(*args, **kwargs):
        seen_at_label_start.append(list(messages))
        return original(*args, **kwargs)

    monkeypatch.setattr(diff_export, 'compute_label_differences', spy)
    create_diff_zip(mixed_pairs, step1_mode='pair_list', eta_callback=messages.append)
    assert seen_at_label_start
    assert seen_at_label_start[0] and "ラベルを比較中" in seen_at_label_start[0][-1]


@pytest.mark.parametrize("offset", [None, 'on'])
def test_eta_callback_does_not_change_results_or_zip_members(mixed_pairs, offset):
    """eta_callback を渡しても渡さなくても、results・ZIP の中身の一覧・台帳の戻り値は同じ。"""
    config = _config() if offset else None
    plain = create_diff_zip(mixed_pairs, step1_mode='pair_list', offset_detection=config)
    with_eta = create_diff_zip(mixed_pairs, step1_mode='pair_list', offset_detection=config,
                               eta_callback=lambda text: None, speed=2.5)
    assert with_eta[1] == plain[1]                       # results（entity_counts を含む）
    assert _zip_summary(with_eta[0]) == _zip_summary(plain[0])
    assert any(n.endswith('_vs_none.dxf') for n in _zip_summary(plain[0]))   # 完全新規図面も出ている
    assert (with_eta[3] is None) == (plain[3] is None)


def test_failing_pair_does_not_stop_progress_to_next_pair(tmp_path):
    """読めない組があっても、次の組の文面が出る（end_item が必ず呼ばれる）。"""
    d = str(tmp_path)
    files = {
        'OLD-BAD': {'temp_path': os.path.join(d, 'missing.dxf'), 'title': None, 'subtitle': None,
                    'filename': 'OLD-BAD.dxf'},
        'NEW-BAD': {'temp_path': _dxf(os.path.join(d, 'NEW-BAD.dxf'), 'A'), 'title': None, 'subtitle': None,
                    'filename': 'NEW-BAD.dxf'},
        'OLD-OK': {'temp_path': _dxf(os.path.join(d, 'OLD-OK.dxf'), 'A'), 'title': None, 'subtitle': None,
                   'filename': 'OLD-OK.dxf'},
        'NEW-OK': {'temp_path': _dxf(os.path.join(d, 'NEW-OK.dxf'), 'B'), 'title': None, 'subtitle': None,
                   'filename': 'NEW-OK.dxf'},
    }
    df = pd.DataFrame({'流用元図番': ['OLD-BAD', 'OLD-OK'], '流用先図番': ['NEW-BAD', 'NEW-OK']})
    pairs = build_pairs_from_list(df, files)
    messages = []
    _, results, _, _, _ = create_diff_zip(pairs, step1_mode='pair_list', eta_callback=messages.append,
                                          on_error=lambda m: None)
    assert [r['success'] for r in results] == [False, True]
    assert any("NEW-OK vs OLD-OK（2/2組）" in m for m in messages)


def test_failing_eta_callback_does_not_break_the_zip(mixed_pairs):
    """画面の更新が例外を出しても、差分抽出は完了する。"""
    def broken(text):
        raise RuntimeError('画面の更新に失敗')

    _, results, _, _, _ = create_diff_zip(mixed_pairs, step1_mode='pair_list', eta_callback=broken)
    assert all(r['success'] for r in results)


def test_no_eta_callback_means_no_tracker_and_old_behaviour(mixed_pairs):
    """eta_callback=None（既定）は従来どおり: progress_callback の呼び出しも変わらない。"""
    calls = []
    create_diff_zip(mixed_pairs, step1_mode='pair_list',
                    progress_callback=lambda current, total, message: calls.append((current, total, message)))
    assert calls == [(0, 1, "NEW-001 vs OLD-001 処理中"), (1, 1, "NEW-001 vs OLD-001 処理完了")]
