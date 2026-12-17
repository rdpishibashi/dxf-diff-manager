"""
このテストが守るもの: 処理時間の目安（model/progress_eta.py）の計算と文面。
  最悪の場合の上限の式、検出ループ中の残り時間、秒数の書き方、更新の間引き、PC の速さの物差し。

背景（2026-12-17、docs/handoff_eta_display.md の第6章）:
    大きな組は差分比較に100秒〜数分かかる。開始直後は大きさから「最悪の場合の上限」を出し、補正値の確認が
    始まったらその場で測った速さから残り時間を出す。上限が実際より短いと「長くても」という表示が嘘になるので、
    実測した組（ユーザーの EE6313-392-01F→EE7380-392-01A は実測101秒、OLD/NEW を入れ替えた組は441秒）より
    上限が大きいことをここで固定する。時計は差し替えて決定的にする。

実行:
    cd DXF-diff-manager
    python -m pytest tests/unit/test_progress_eta.py -v
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest

from model import compare_dxf, progress_eta
from model.progress_eta import (
    EtaItem, EtaTracker, format_duration, measure_speed_factor, worst_case_seconds,
    STAGE_DETECT, STAGE_DETECT_PREPARE, STAGE_LOAD_NEW, STAGE_LOAD_OLD, STAGE_MATCH, STAGE_OUTPUT,
    STAGE_LABELS_KEY, STAGE_NEW_ONLY,
)

MB = 1_000_000


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _pair(label='A vs B', old_mb=17.77, new_mb=17.70, offset=True, candidates=200):
    return EtaItem(label, int(old_mb * MB), int(new_mb * MB), offset_detection=offset, max_candidates=candidates)


def _tracker(items, clock=None, speed=1.0, min_interval=1.0):
    clock = clock or FakeClock()
    messages = []
    tracker = EtaTracker(items, messages.append, speed=speed, clock=clock, min_interval=min_interval)
    return tracker, clock, messages


# ---- 段階のキーは compare_dxf.py と同じ文字列 ----

def test_stage_keys_match_compare_dxf():
    """画面側（ここ）と compare_dxf.py の通知が別々に直されて、段階の文字列がずれていない。"""
    assert progress_eta.STAGE_LOAD_OLD == compare_dxf.STAGE_LOAD_OLD
    assert progress_eta.STAGE_LOAD_NEW == compare_dxf.STAGE_LOAD_NEW
    assert progress_eta.STAGE_MATCH == compare_dxf.STAGE_MATCH
    assert progress_eta.STAGE_DETECT_PREPARE == compare_dxf.STAGE_DETECT_PREPARE
    assert progress_eta.STAGE_DETECT == compare_dxf.STAGE_DETECT
    assert progress_eta.STAGE_OUTPUT == compare_dxf.STAGE_OUTPUT
    for key in (compare_dxf.STAGE_LOAD_OLD, compare_dxf.STAGE_LOAD_NEW, compare_dxf.STAGE_MATCH,
                compare_dxf.STAGE_DETECT_PREPARE, compare_dxf.STAGE_DETECT, compare_dxf.STAGE_OUTPUT):
        assert key in progress_eta.STAGE_LABELS


# ---- 最悪の場合の上限 ----

@pytest.mark.parametrize("old_mb,new_mb,measured,expected", [
    (17.77, 17.70, 39.9, 226),   # ユーザーの EE6313-392-01F→EE7380-392-01A（実測 39.9 秒）
    (1.96, 18.46, 175.1, 226),   # 入れ替えた組（中身がまったく違う場合の実測 175.1 秒）
    (18.46, 1.96, 20.8, 35),     # EE6868-500-01C→EE6666-610-05A（実測 20.8 秒）
])
def test_worst_case_upper_bound_covers_measured_time(old_mb, new_mb, measured, expected):
    upper = worst_case_seconds(_pair(old_mb=old_mb, new_mb=new_mb))
    assert upper == pytest.approx(expected, abs=1.5)
    assert upper > measured


def test_worst_case_without_offset_detection_has_no_detect_term():
    item = _pair(offset=False)
    assert worst_case_seconds(item) == pytest.approx(0.58 * 35.47, abs=0.1)


def test_worst_case_scales_with_max_candidates():
    half = worst_case_seconds(_pair(candidates=100))
    full = worst_case_seconds(_pair(candidates=200))
    base = 0.58 * 35.47
    assert (half - base) == pytest.approx((full - base) / 2, rel=1e-6)


def test_worst_case_new_only_has_base_term_only():
    item = EtaItem('X', 0, int(10 * MB), offset_detection=True, kind=progress_eta.KIND_NEW_ONLY)
    assert worst_case_seconds(item) == pytest.approx(5.8)


def test_worst_case_scales_with_speed():
    """物差しが 20 倍遅いと、上限も 20 倍になる。"""
    assert worst_case_seconds(_pair(), speed=20.0) == pytest.approx(20 * worst_case_seconds(_pair()))


# ---- 秒数の書き方 ----

@pytest.mark.parametrize("seconds,round_up,expected", [
    (0, False, "数秒"),
    (9.9, True, "数秒"),
    (10, False, "約10秒"),
    (41, True, "約50秒"),
    (41, False, "約40秒"),
    (90, True, "約1分30秒"),
    (119, True, "約2分"),
    (120, True, "約2分"),
    (121, True, "約2分30秒"),
    (121, False, "約2分"),
    (569, True, "約9分30秒"),
    (570, True, "約9分30秒"),
    (599, True, "約10分"),
    (600, True, "約10分"),
    (601, True, "約11分"),
    (601, False, "約10分"),
    (725, False, "約12分"),
])
def test_format_duration(seconds, round_up, expected):
    assert format_duration(seconds, round_up) == expected


# ---- 開始直後の表示 ----

def test_first_message_is_upper_bound_with_note():
    tracker, clock, messages = _tracker([_pair('EE7380-392-01A vs EE6313-392-01F')])
    tracker.begin_item(0)
    tracker.stage(STAGE_LABELS_KEY)
    assert messages[-1] == ("EE7380-392-01A vs EE6313-392-01F: ラベルを比較中\n"
                            "残り 長くても約4分（処理が進むと詳しい残り時間を出します）")


def test_upper_bound_counts_down_with_elapsed_time():
    tracker, clock, messages = _tracker([_pair()])
    tracker.begin_item(0)
    tracker.stage(STAGE_LOAD_OLD)
    clock.advance(100)
    tracker.stage(STAGE_LOAD_NEW)
    current, total, is_upper = tracker.remaining()
    assert is_upper
    assert current == pytest.approx(226 - 100, abs=1.5)
    assert total == pytest.approx(current)


def test_elapsed_beyond_upper_bound_says_calculating():
    tracker, clock, messages = _tracker([_pair(old_mb=1, new_mb=1, offset=False)])   # 上限 1.2 秒
    tracker.begin_item(0)
    tracker.stage(STAGE_LOAD_OLD)
    clock.advance(30)
    tracker.stage(STAGE_LOAD_NEW)
    assert messages[-1].endswith("残り時間を計算中")


# ---- 検出ループ中の残り ----

def test_remaining_in_detect_loop_uses_measured_speed():
    """10 候補に 5 秒かかったら、残り 190 候補で 95 秒。出力の見込みを足す。"""
    item = _pair()
    tracker, clock, messages = _tracker([item])
    tracker.begin_item(0)
    tracker.stage(STAGE_DETECT_PREPARE)
    tracker.stage(STAGE_DETECT, 0, 200)
    clock.advance(5)
    tracker.stage(STAGE_DETECT, 10, 200)
    current, total, is_upper = tracker.remaining()
    out = progress_eta.output_seconds(item)
    assert not is_upper
    assert current == pytest.approx(95 + out)
    assert messages[-1].startswith("A vs B: 補正値を確認中（10/200）\n残り 約")
    assert "長くても" not in messages[-1]


def test_detect_loop_before_first_candidate_still_uses_upper_bound():
    tracker, clock, messages = _tracker([_pair()])
    tracker.begin_item(0)
    tracker.stage(STAGE_DETECT, 0, 200)
    assert tracker.remaining()[2] is True


def test_remaining_in_output_stage_counts_down_from_output_estimate():
    item = _pair()
    tracker, clock, messages = _tracker([item])
    tracker.begin_item(0)
    tracker.stage(STAGE_OUTPUT)
    out = progress_eta.output_seconds(item)
    clock.advance(2)
    assert tracker.remaining()[0] == pytest.approx(out - 2)
    clock.advance(1000)
    assert tracker.remaining()[0] == 0.0           # 出力が見込みより長くても負にしない（「数秒」）


def test_without_candidates_or_offset_detection_output_stage_gives_exact_remaining():
    """補正 OFF・候補 0 件では検出の通知が来ないまま出力の段階に入る。その時点から精密な残りに切り替わる。"""
    tracker, clock, messages = _tracker([_pair(offset=False)])
    tracker.begin_item(0)
    for stage in (STAGE_LOAD_OLD, STAGE_LOAD_NEW, STAGE_MATCH):
        tracker.stage(stage)
    assert tracker.remaining()[2] is True
    tracker.stage(STAGE_OUTPUT)
    assert tracker.remaining()[2] is False


# ---- 複数の組 ----

def test_multiple_items_show_item_and_total_remaining():
    first, second = _pair('P1'), _pair('P2', old_mb=1.0, new_mb=1.0, offset=False)
    tracker, clock, messages = _tracker([first, second])
    tracker.begin_item(0)
    tracker.stage(STAGE_LABELS_KEY)
    upper_first = worst_case_seconds(first)
    upper_second = worst_case_seconds(second)
    assert messages[-1].splitlines()[0] == "P1（1/2組）: ラベルを比較中"
    assert messages[-1].splitlines()[1] == (
        f"この組の残り 長くても{format_duration(upper_first, True)}"
        f"・全体の残り 長くても{format_duration(upper_first + upper_second, True)}")


def test_total_remaining_is_not_flagged_upper_for_last_exact_item():
    """最後の組で検出ループ中なら、全体の残りも「長くても」を付けない。"""
    first, second = _pair('P1', old_mb=1, new_mb=1), _pair('P2')
    tracker, clock, messages = _tracker([first, second])
    tracker.begin_item(0)
    tracker.end_item()
    tracker.begin_item(1)
    tracker.stage(STAGE_DETECT, 0, 200)
    clock.advance(5)
    tracker.stage(STAGE_DETECT, 10, 200)
    assert "長くても" not in messages[-1]
    assert messages[-1].splitlines()[0] == "P2（2/2組）: 補正値を確認中（10/200）"


def test_between_items_total_is_unstarted_upper_bounds():
    first, second = _pair('P1', old_mb=1, new_mb=1), _pair('P2')
    tracker, clock, messages = _tracker([first, second])
    tracker.begin_item(0)
    tracker.stage(STAGE_LABELS_KEY)
    tracker.end_item()
    current, total, is_upper = tracker.remaining()
    assert current == 0.0
    assert total == pytest.approx(worst_case_seconds(second))
    assert not is_upper


def test_new_only_item_label_and_stage():
    item = EtaItem('EE9999-111-01A', 0, int(5 * MB), kind=progress_eta.KIND_NEW_ONLY)
    tracker, clock, messages = _tracker([_pair('P1', old_mb=1, new_mb=1), item])
    tracker.begin_item(1)
    tracker.stage(STAGE_NEW_ONLY)
    assert messages[-1].splitlines()[0] == "EE9999-111-01A（2/2組）: 完全新規図面を出力中"


def test_finalize_message():
    tracker, clock, messages = _tracker([_pair()])
    tracker.begin_item(0)
    tracker.end_item()
    tracker.begin_finalize()
    assert messages[-1] == "台帳と diff_labels.xlsx を作成中\n残り 数秒"


# ---- 更新の間引き・例外 ----

def test_updates_throttled_within_same_stage_but_not_on_stage_change():
    tracker, clock, messages = _tracker([_pair()], min_interval=1.0)
    tracker.begin_item(0)
    tracker.stage(STAGE_DETECT, 0, 200)                 # 段階が変わった → 出す
    clock.advance(0.3)
    tracker.stage(STAGE_DETECT, 1, 200)                 # 同じ段階で 1 秒未満 → 出さない
    clock.advance(0.3)
    tracker.stage(STAGE_DETECT, 2, 200)
    assert len(messages) == 1
    clock.advance(0.5)
    tracker.stage(STAGE_DETECT, 3, 200)                 # 1 秒を超えた → 出す
    assert len(messages) == 2
    assert "（3/200）" in messages[-1]
    tracker.stage(STAGE_OUTPUT)                         # 段階が変われば、すぐ出す
    assert len(messages) == 3


def test_stage_outside_item_is_ignored():
    tracker, clock, messages = _tracker([_pair()])
    tracker.stage(STAGE_LOAD_OLD)
    assert messages == []


def test_failing_on_update_does_not_raise():
    def broken(text):
        raise RuntimeError('画面の更新に失敗')

    tracker = EtaTracker([_pair()], broken, clock=FakeClock())
    tracker.begin_item(0)
    tracker.stage(STAGE_LOAD_OLD)                       # 例外が出ない


def test_message_is_empty_before_any_stage():
    tracker, clock, messages = _tracker([_pair()])
    assert tracker.message() == ""
    tracker.begin_item(0)
    assert tracker.message() == ""


# ---- 速さの物差し ----

def _fake_run_factory(clock, durations):
    queue = list(durations)

    def run():
        clock.advance(queue.pop(0))
    return run


def test_speed_factor_uses_median_after_warmup():
    clock = FakeClock()
    # 1回目は空回し（測らない。ここで遅くても無視される）。続く5回〈0.020 0.010 0.009 0.011 0.100〉の
    # 中央値 0.011 ÷ 基準 0.005 = 2.2（外れ値の 0.100 に引きずられない）
    run = _fake_run_factory(clock, [0.5, 0.020, 0.010, 0.009, 0.011, 0.100])
    assert measure_speed_factor(clock=clock, run=run, ref_sec=0.005) == pytest.approx(2.2)


@pytest.mark.parametrize("duration,expected", [
    (0.0001, progress_eta.SPEED_FACTOR_MIN),     # 非常に速い → 下限
    (100.0, progress_eta.SPEED_FACTOR_MAX),      # 非常に遅い → 上限
])
def test_speed_factor_is_clamped(duration, expected):
    clock = FakeClock()
    run = _fake_run_factory(clock, [duration] * (progress_eta.BENCH_RUNS + 1))
    assert measure_speed_factor(clock=clock, run=run, ref_sec=0.005) == expected


def test_speed_factor_on_real_machine_is_in_range_and_fast():
    """本物の計算で測る。範囲内に収まり、約 35 ms（遅い環境でも数秒以内）で終わる。"""
    import time
    start = time.perf_counter()
    factor = measure_speed_factor()
    assert progress_eta.SPEED_FACTOR_MIN <= factor <= progress_eta.SPEED_FACTOR_MAX
    assert time.perf_counter() - start < 5.0
