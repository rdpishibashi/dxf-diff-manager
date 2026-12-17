"""
このテストが守るもの: 差分比較の進み具合の通知（`compare_dxf_files_and_generate_dxf(progress=…)`・
`detect_offsets(progress=…)`）の仕様。画面の残り時間の目安（model/progress_eta.py）はこの通知で動く。

背景（2026-12-17、DXF-diff-manager の処理時間の目安表示。docs/handoff_eta_display.md）:
    組立図のような大きな組は差分比較に100秒〜数分かかり（補正の検出が約85%）、途中の様子が画面に出なかった。
    共有ファイル compare_dxf.py・offset_detector.py に進み具合の通知を足した（既定 None で何もしない）。
    通知を足しても比較の結果が変わってはいけない。DXF-visual-diff へバイト一致でコピーする共有ファイルなので、
    通知を壊すと両方の画面の目安が止まる。

対応する受入条件:
    1. 補正の検出ありで、段階が load_old → load_new → match → detect_prepare → detect(0/n) → … → detect(n/n) → output の順に来る。
    2. 補正の検出なし（offset_detection=None）では detect_prepare・detect が来ない。
    3. 補正の候補が 0 件のときは detect_prepare は来るが detect は来ない（detect_offsets が投票の直後に返る）。
    4. progress あり・なしで entity_counts（detected_offsets の値と順を含む）が完全一致する。
    5. progress が例外を出しても比較は成功し、entity_counts は変わらない（表示の失敗で比較を失敗させない）。
    6. pair_cache（同じファイルを使い回す2組目）でも段階が来る。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_progress_notifications.py -v
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf
import pytest

from model.compare_dxf import (
    compare_dxf_files_and_generate_dxf, PairFileCache,
    STAGE_LOAD_OLD, STAGE_LOAD_NEW, STAGE_MATCH, STAGE_DETECT_PREPARE, STAGE_DETECT, STAGE_OUTPUT,
)
from model.offset_detector import OffsetDetectionConfig

TOLERANCE = 0.05
SHIFT = 45.073


def _config():
    return OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20, max_candidates=50,
                                  max_instances_per_shape=8, compact_min_matches=4,
                                  compact_min_distinct_shapes=2, compact_max_span=15.0)


def _circles(msp, shift):
    for i in range(12):
        msp.add_circle(center=(54.953 + i * 20.0 + shift, 10.0), radius=1.0 + i, dxfattribs={'layer': '0'})


def _save(d, name, shift):
    doc = ezdxf.new()
    _circles(doc.modelspace(), shift)
    path = os.path.join(d, name)
    doc.saveas(path)
    return path


@pytest.fixture
def shifted_pair(tmp_path):
    """OLD は NEW を x 方向に SHIFT だけ動かしたもの（12個の異なる円。補正の候補が1つ出る）。"""
    return _save(str(tmp_path), 'old.dxf', SHIFT), _save(str(tmp_path), 'new.dxf', 0.0), str(tmp_path)


@pytest.fixture
def identical_pair(tmp_path):
    """同じ内容の2つ（未一致が0件。補正の候補は出ない）。"""
    return _save(str(tmp_path), 'old.dxf', 0.0), _save(str(tmp_path), 'new.dxf', 0.0), str(tmp_path)


def _run(old, new, d, offset_detection, progress=None, pair_cache=None, out='diff.dxf'):
    ok, counts = compare_dxf_files_and_generate_dxf(
        old, new, os.path.join(d, out), tolerance=TOLERANCE, offset_detection=offset_detection,
        progress=progress, pair_cache=pair_cache)
    assert ok
    return counts


def test_stages_arrive_in_order_with_offset_detection(shifted_pair):
    """補正の検出ありの段階の順番（detect は 0/n から n/n まで1つずつ増える）。"""
    old, new, d = shifted_pair
    events = []
    _run(old, new, d, _config(), progress=lambda stage, done, total: events.append((stage, done, total)))

    stages = [e[0] for e in events]
    detect = [e for e in events if e[0] == STAGE_DETECT]
    assert stages[:4] == [STAGE_LOAD_OLD, STAGE_LOAD_NEW, STAGE_MATCH, STAGE_DETECT_PREPARE]
    assert stages[-1] == STAGE_OUTPUT
    assert stages[4:-1] == [STAGE_DETECT] * len(detect)
    assert len(detect) >= 2                        # 0/n と n/n
    total = detect[0][2]
    assert total >= 1
    assert [e[1] for e in detect] == list(range(total + 1))
    assert all(e[2] == total for e in detect)


def test_no_detect_stages_without_offset_detection(shifted_pair):
    old, new, d = shifted_pair
    stages = []
    _run(old, new, d, None, progress=lambda stage, done, total: stages.append(stage))
    assert stages == [STAGE_LOAD_OLD, STAGE_LOAD_NEW, STAGE_MATCH, STAGE_OUTPUT]


def test_no_candidates_gives_prepare_but_no_detect(identical_pair):
    """未一致が無ければ候補は 0 件。detect_prepare は来るが、detect_offsets は投票の直後に返るので detect は来ない。"""
    old, new, d = identical_pair
    stages = []
    _run(old, new, d, _config(), progress=lambda stage, done, total: stages.append(stage))
    assert stages == [STAGE_LOAD_OLD, STAGE_LOAD_NEW, STAGE_MATCH, STAGE_DETECT_PREPARE, STAGE_OUTPUT]


@pytest.mark.parametrize('use_offset_detection', [True, False])
def test_progress_does_not_change_results(shifted_pair, use_offset_detection):
    """progress を渡しても渡さなくても、entity_counts（detected_offsets を含む）は同じ。"""
    old, new, d = shifted_pair
    config = _config() if use_offset_detection else None
    plain = _run(old, new, d, config, out='plain.dxf')
    with_progress = _run(old, new, d, config, progress=lambda *a: None, out='progress.dxf')
    assert with_progress == plain
    if use_offset_detection:
        assert plain['unchanged_offset_entities'] == 12   # 補正が実際に働く組で比べている


def test_failing_progress_does_not_fail_the_comparison(shifted_pair):
    """通知が例外を出しても比較は成功し、結果は変わらない。"""
    old, new, d = shifted_pair
    plain = _run(old, new, d, _config(), out='plain.dxf')

    def broken(stage, done, total):
        raise RuntimeError('表示側の失敗')

    assert _run(old, new, d, _config(), progress=broken, out='broken.dxf') == plain


def test_stages_arrive_when_files_come_from_pair_cache(shifted_pair):
    """同じファイルを2組で使い回す（pair_cache）ときも、2組目で段階が来る。"""
    old, new, d = shifted_pair
    cache = PairFileCache([(old, None), (new, None), (old, None), (new, None)])
    first, second = [], []
    _run(old, new, d, _config(), progress=lambda s, dn, t: first.append(s), pair_cache=cache, out='a.dxf')
    _run(old, new, d, _config(), progress=lambda s, dn, t: second.append(s), pair_cache=cache, out='b.dxf')
    for stages in (first, second):
        assert stages[:4] == [STAGE_LOAD_OLD, STAGE_LOAD_NEW, STAGE_MATCH, STAGE_DETECT_PREPARE]
        assert stages[-1] == STAGE_OUTPUT
