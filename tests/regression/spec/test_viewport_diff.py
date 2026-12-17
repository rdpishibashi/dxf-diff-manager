"""
このテストが守るもの: ペーパースペース「ICADSX Layout」のビューポート（用紙上の窓）が旧と新で変わったとき、
差分DXFの用紙に、変わった窓の旧の枠（DELETED）・新の枠（ADDED）と注記を書くこと。
窓が変わらないとき・窓を比べられないとき・件数は、従来どおりであること。

2026-12-17 のユーザー要求:

    「ビューポートの変更（縮尺・範囲）を差分として出すことを進めたい」
    （ペーパースペースの比較〈2026-12-16〉で、窓自体は比べず新図面の窓を写すだけにしていた「後で」の件）

ユーザー決定（2026-12-17。docs/handoff_viewport_diff.md 10.2）:
    出し方は「枠＋注記」／件数（Deleted/Added Entities など）には数えない／オフセット補正の移動量と
    同じだけ映す中心が動いただけの窓（追従）は変更なし扱い。

以前どう壊れていたか: 窓（枠の位置・大きさ、縮尺、映すモデルの中心）の違いは、差分DXFのどこにも出なかった
（実データ EE6313-392-01F→EE7380-392-01A は12個中7個が枠・範囲の変更、4個が +45.07 の移動への追従）。

受入条件:
    1. 窓が同じ（または追従のみ）なら、用紙に枠・注記が増えない。件数も窓の比較なしと同じ。
    2. 枠だけ変わった → 旧の枠が DELETED・新の枠が ADDED の矩形、注記「ビューポート変更: 枠」。
    3. 縮尺だけ変わった → 注記「ビューポート変更: 縮尺 1:2→1:4」の形。
    4. 映す中心だけ変わった → 注記「ビューポート変更: 範囲」。
    5. 追従: モデル空間の図形が動き、窓の中心も同じだけ動いた → 補正 ON なら変更なし、補正 OFF なら「範囲」。
    6. 窓の増減 → 「ビューポート削除」（DELETED）・「ビューポート追加」（ADDED）。
    7. 片方だけが ICADSX Layout を持つ・完全新規図面 → 窓の枠・注記は出ない。
    8. 枠・注記の色は BYLAYER。件数（entity_counts の全キー）は窓を変えても変わらない。
    9. compare_viewports() の単体: IoU での対応づけ（並び順に依らない）、大きさ 0 の窓は比べない。

    10. 既定（compare_viewport_changes を渡さない）では窓を比べない＝枠・注記は出ない（2026-12-17、ユーザー決定。
        見え方を確かめた結果、窓の差分表示は使わないことにした。コードは必要になったとき用に残してあり、
        compare_viewport_changes=True で働く）。
    11. 実データ（別図面の流用 EE5322-455-07A→14A）で、ON のとき件数の合計＝出力の図形数−窓の印の数。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_viewport_diff.py -v
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf
import pytest

from model.compare_dxf import (
    compare_dxf_files_and_generate_dxf, compare_viewports, generate_all_added_dxf, viewport_note,
)
from model.offset_detector import OffsetDetectionConfig

PAPER = 'ICADSX Layout'
TOLERANCE = 0.05
COUNT_KEYS = ('deleted_entities', 'added_entities', 'unchanged_entities', 'unchanged_offset_entities',
              'unchanged_offset_old_entities', 'diff_entities', 'total_entities', 'total_old_entities')

# 窓: (用紙上の中心, 用紙上の大きさ, 映すモデルの中心, view_height)。縮尺 = 大きさの高さ ÷ view_height
MAIN = ((200.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)      # 1:3
DETAIL = ((350.0, 80.0), (60.0, 50.0), (900.0, 410.0), 100.0)      # 1:2


# ── 合成データの組み立て ────────────────────────────────────────────────────

def _model_shapes(msp, dx=0.0):
    """補正が採用される数・種類の図形（長さと向きの違う12本の線。基準点をそろえて dx だけ動かす）。"""
    for i in range(12):
        x = 1000.0 + 37.0 * i
        msp.add_line((x + dx, 10.0 * i), (x + dx + 5.0 + i, 10.0 * i + 3.0 + 2 * i), dxfattribs={'layer': '0'})
        msp.add_circle((x + dx, -50.0 - 7.0 * i), 2.0 + i, dxfattribs={'layer': '0'})


def _make_doc(windows, *, paper=True, model_dx=0.0):
    doc = ezdxf.new()
    msp = doc.modelspace()
    _model_shapes(msp, model_dx)
    if paper:
        psp = doc.layouts.new(PAPER)
        psp.page_setup(size=(420, 297), margins=(10, 10, 10, 10), units='mm')
        psp.add_line((0, 0), (400, 0))
        if 'VIEWPORTS' not in doc.layers:
            doc.layers.add('VIEWPORTS').dxf.plot = 0
        for center, size, target, view_height in windows:
            vp = psp.add_viewport(center=center, size=size, view_center_point=(0, 0), view_height=view_height,
                                  dxfattribs={'layer': 'VIEWPORTS'})
            vp.dxf.view_target_point = (target[0], target[1], 0.0)
            vp.dxf.status = 2
    return doc


def _run(old_doc, new_doc, tmpdir, **kwargs):
    path_old, path_new = os.path.join(tmpdir, 'old.dxf'), os.path.join(tmpdir, 'new.dxf')
    old_doc.saveas(path_old)
    new_doc.saveas(path_new)
    out = os.path.join(tmpdir, 'diff.dxf')
    kwargs.setdefault('compare_viewport_changes', True)   # 既定は OFF（窓は比べない）。このファイルは ON の挙動を守る
    ok, counts = compare_dxf_files_and_generate_dxf(path_old, path_new, out, tolerance=TOLERANCE, **kwargs)
    assert ok, 'DXF比較処理が失敗した'
    return ezdxf.readfile(out), counts


def _paper_marks(doc):
    """用紙の、窓の変更として書かれた図形（LWPOLYLINE と注記の TEXT）。"""
    layout = doc.layouts.get(PAPER)
    frames = [(e.dxf.layer, [(round(x, 3), round(y, 3)) for x, y in e.get_points('xy')])
              for e in layout.query('LWPOLYLINE')]
    notes = [(e.dxf.layer, e.dxf.text) for e in layout.query('TEXT')]
    return frames, notes


def _offset_config():
    return OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20, max_candidates=50,
                                 max_instances_per_shape=8, compact_min_matches=4,
                                 compact_min_distinct_shapes=2, compact_max_span=15.0)


def _counts(counts):
    return {k: counts[k] for k in COUNT_KEYS}


# ── 受入条件 1: 窓が同じなら何も出ない ───────────────────────────────────

def test_same_windows_add_no_frames_or_notes_and_counts_unchanged():
    with tempfile.TemporaryDirectory() as d:
        doc_diff, counts = _run(_make_doc([MAIN, DETAIL]), _make_doc([MAIN, DETAIL]), d)
        frames, notes = _paper_marks(doc_diff)
    assert frames == [] and notes == []
    assert counts['deleted_entities'] == 0 and counts['added_entities'] == 0


# ── 受入条件 2〜4: 枠・縮尺・範囲 ─────────────────────────────────────────

def test_frame_only_change_writes_old_deleted_new_added_and_note():
    moved = ((205.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)   # 枠だけ用紙上で 5 動かす（縮尺・中心は同じ）
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([MAIN]), _make_doc([moved]), d)
        frames, notes = _paper_marks(doc_diff)
    assert sorted(layer for layer, _ in frames) == ['ADDED', 'DELETED']
    old_frame = [pts for layer, pts in frames if layer == 'DELETED'][0]
    new_frame = [pts for layer, pts in frames if layer == 'ADDED'][0]
    assert old_frame[0] == (50.0, 50.0) and old_frame[2] == (350.0, 250.0)      # 旧: 中心 200,150 ± (150,100)
    assert new_frame[0] == (55.0, 50.0) and new_frame[2] == (355.0, 250.0)
    assert notes == [('ADDED', 'ビューポート変更: 枠')]


def test_scale_only_change_note_shows_both_scales():
    doubled = ((200.0, 150.0), (300.0, 200.0), (500.0, 400.0), 1200.0)   # view_height 2倍 → 1:3 → 1:6
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([MAIN]), _make_doc([doubled]), d)
        _, notes = _paper_marks(doc_diff)
    assert notes == [('ADDED', 'ビューポート変更: 縮尺 1:3→1:6')]


def test_range_only_change_note():
    panned = ((200.0, 150.0), (300.0, 200.0), (530.0, 400.0), 600.0)   # 映す中心だけ x が 30 動く
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([MAIN]), _make_doc([panned]), d)
        frames, notes = _paper_marks(doc_diff)
    assert notes == [('ADDED', 'ビューポート変更: 範囲')]
    assert len(frames) == 2          # 枠は変わらないが、変更した窓は旧・新の枠が出る（重なって見える）


# ── 受入条件 5: 追従 ───────────────────────────────────────────────────────

FOLLOW = 45.0


def _followed_pair():
    """モデル空間の図形を FOLLOW だけ動かし、窓の映す中心も同じだけ動かした旧・新。

    旧＝新＋補正値 の向きなので、補正値は旧の x − 新の x ＝ −FOLLOW、窓の中心も旧 − 新 ＝ −FOLLOW。
    """
    new_window = ((200.0, 150.0), (300.0, 200.0), (500.0 + FOLLOW, 400.0), 600.0)
    return _make_doc([MAIN], model_dx=0.0), _make_doc([new_window], model_dx=FOLLOW)


def test_window_that_only_follows_the_shifted_content_is_not_a_change_with_offset_on():
    old_doc, new_doc = _followed_pair()
    with tempfile.TemporaryDirectory() as d:
        doc_diff, counts = _run(old_doc, new_doc, d, offset_detection=_offset_config())
        frames, notes = _paper_marks(doc_diff)
    assert counts['unchanged_offset_entities'] > 0      # 補正が採用されている（前提）
    assert frames == [] and notes == []


def test_the_same_follow_is_a_range_change_with_offset_off():
    old_doc, new_doc = _followed_pair()
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(old_doc, new_doc, d)
        _, notes = _paper_marks(doc_diff)
    assert notes == [('ADDED', 'ビューポート変更: 範囲')]


# ── 受入条件 6: 窓の増減 ─────────────────────────────────────────────────

def test_window_removed_and_added():
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([MAIN, DETAIL]), _make_doc([MAIN]), d)
        frames, notes = _paper_marks(doc_diff)
        assert notes == [('DELETED', 'ビューポート削除')]
        assert [layer for layer, _ in frames] == ['DELETED']
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([MAIN]), _make_doc([MAIN, DETAIL]), d)
        frames, notes = _paper_marks(doc_diff)
        assert notes == [('ADDED', 'ビューポート追加')]
        assert [layer for layer, _ in frames] == ['ADDED']


# ── 受入条件 7: 比べない場合 ─────────────────────────────────────────────

def test_only_one_side_has_the_paper_layout_writes_no_window_marks():
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([MAIN]), _make_doc([], paper=False), d)
        frames, notes = _paper_marks(doc_diff)
    assert frames == [] and notes == []
    with tempfile.TemporaryDirectory() as d:
        doc_diff, _ = _run(_make_doc([], paper=False), _make_doc([MAIN]), d)
        frames, notes = _paper_marks(doc_diff)
    assert frames == [] and notes == []


def test_brand_new_drawing_writes_no_window_marks():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'new.dxf')
        _make_doc([MAIN, DETAIL]).saveas(path)
        out = os.path.join(d, 'all_added.dxf')
        assert generate_all_added_dxf(path, out)[0]
        frames, notes = _paper_marks(ezdxf.readfile(out))
    assert frames == [] and notes == []


# ── 受入条件 8: BYLAYER と件数 ──────────────────────────────────────────

def test_marks_are_bylayer_and_counts_do_not_change_with_window_changes():
    changed = ((205.0, 150.0), (300.0, 200.0), (530.0, 400.0), 1200.0)   # 枠・縮尺・範囲がすべて違う
    with tempfile.TemporaryDirectory() as d:
        doc_same, counts_same = _run(_make_doc([MAIN]), _make_doc([MAIN]), d)
    with tempfile.TemporaryDirectory() as d:
        doc_changed, counts_changed = _run(_make_doc([MAIN]), _make_doc([changed]), d)
        layout = doc_changed.layouts.get(PAPER)
        marks = list(layout.query('LWPOLYLINE')) + list(layout.query('TEXT'))
    assert _counts(counts_changed) == _counts(counts_same)
    assert len(marks) == 3
    for entity in marks:
        assert entity.dxf.get('color', 256) == 256 and not entity.dxf.hasattr('true_color')
    assert _paper_marks(doc_changed)[1] == [('ADDED', 'ビューポート変更: 縮尺 1:3→1:6・枠・範囲')]


# ── 受入条件 9: compare_viewports() の単体 ────────────────────────────────

def _vp(center, size, target, view_height):
    return {'center': (center[0], center[1], 0.0), 'width': size[0], 'height': size[1],
            'view_center_point': (0.0, 0.0, 0.0), 'view_height': view_height,
            'view_target_point': (target[0], target[1], 0.0)}


def test_windows_are_paired_by_frame_overlap_not_by_order():
    a, b = _vp(*MAIN), _vp(*DETAIL)
    changes = compare_viewports([a, b], [b, a], [], TOLERANCE)
    assert changes == []              # 並びが入れ替わっても、同じ窓どうしが結ばれて変更なし


def test_window_with_zero_size_is_not_compared():
    zero = _vp((10, 10), (0, 0), (0, 0), 1)
    assert compare_viewports([zero], [], [], TOLERANCE) == []
    assert compare_viewports([_vp(*MAIN), zero], [_vp(*MAIN)], [], TOLERANCE) == []


def test_viewport_note_scale_format():
    def note(scale_old, scale_new):
        return viewport_note({'kind': 'changed', 'changes': ['縮尺'], 'scale_old': scale_old, 'scale_new': scale_new})
    assert note(1 / 3, 1.0) == 'ビューポート変更: 縮尺 1:3→1:1'
    assert note(0.5, 2.0) == 'ビューポート変更: 縮尺 1:2→2:1'
    assert note(1 / 6, 1 / 4) == 'ビューポート変更: 縮尺 1:6→1:4'


def test_follow_offset_sign_old_equals_new_plus_offset():
    old = _vp(MAIN[0], MAIN[1], (500.0, 400.0), 600.0)
    new = _vp(MAIN[0], MAIN[1], (545.0, 400.0), 600.0)      # 新の中心が +45
    assert compare_viewports([old], [new], [(-45.0, 0.0)], TOLERANCE) == []        # 旧＝新＋(−45)
    wrong_sign = compare_viewports([old], [new], [(45.0, 0.0)], TOLERANCE)
    assert [c['changes'] for c in wrong_sign] == [['範囲']]


def test_windows_that_do_not_overlap_are_removed_and_added_not_changed():
    """用紙の枠が重ならない窓は同じ窓とみなさない（IoU の下限）。削除1・追加1になる。"""
    far = _vp((200.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)
    far_moved = _vp((900.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)
    changes = compare_viewports([far], [far_moved], [], TOLERANCE)
    assert sorted(c['kind'] for c in changes) == ['new_only', 'old_only']


def test_competing_candidates_pair_with_the_larger_overlap_not_the_first_in_order():
    """旧の窓1つに、重なりが下限を超える新の窓が2つあるとき、並び順ではなく重なりが大きい方と結ぶ。"""
    old = _vp((200.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)
    far = _vp((260.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)     # 60 ずれ: IoU 0.67
    near = _vp((205.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)    # 5 ずれ: IoU 0.97
    changes = compare_viewports([old], [far, near], [], TOLERANCE)
    changed = [c for c in changes if c['kind'] == 'changed']
    assert len(changed) == 1 and changed[0]['new'][0] == 55.0          # near の枠（x0 = 205 - 150）
    assert [c['new'][0] for c in changes if c['kind'] == 'new_only'] == [110.0]   # far は「追加」


# ── 受入条件 10: 既定は OFF ───────────────────────────────────────────────

def test_default_does_not_compare_viewports():
    """窓の差分表示は既定で OFF（ユーザー決定 2026-12-17）。枠が変わっていても枠・注記を書かず、件数も同じ。"""
    moved = ((205.0, 150.0), (300.0, 200.0), (500.0, 400.0), 600.0)
    with tempfile.TemporaryDirectory() as d:
        doc_off, counts_off = _run(_make_doc([MAIN]), _make_doc([moved]), d, compare_viewport_changes=False)
        doc_on, counts_on = _run(_make_doc([MAIN]), _make_doc([moved]), d)
        # 引数を渡さない呼び出し（アプリ・diff_export.py と同じ）
        path_old, path_new, out = (os.path.join(d, n) for n in ('old.dxf', 'new.dxf', 'diff.dxf'))
        ok, counts_default = compare_dxf_files_and_generate_dxf(path_old, path_new, out, tolerance=TOLERANCE)
        assert ok
        doc_default = ezdxf.readfile(out)
    assert _paper_marks(doc_off) == ([], []) and _paper_marks(doc_default) == ([], [])
    assert _paper_marks(doc_on)[1] != []                                   # ON なら書かれる（比較の対照）
    assert _counts(counts_default) == _counts(counts_off) == _counts(counts_on)


# ── 受入条件 11: 実データ ─────────────────────────────────────────────────

_SAMPLE_POOL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'sample-dxf')


def _find_sample(name):
    """sample-dxf 配下をファイル名で再帰探索する（見つからなければ失敗。skip しない）。"""
    for dirpath, dirnames, filenames in os.walk(_SAMPLE_POOL):
        dirnames.sort()
        if name in filenames:
            return os.path.join(dirpath, name)
    raise AssertionError(f'{name} が {_SAMPLE_POOL} 配下（再帰）に無い（データ欠落）')


def test_real_drawings_counts_exclude_viewport_marks():
    """ON のとき、件数の合計は出力の図形数から窓の印（枠・注記）を引いた数に一致する（印は件数に数えない）。

    別図面の流用（EE5322-455-07A→14A）は旧6個・新2個の窓が重ならず、全部 削除／追加になる。
    注記1つにつき 削除＝旧の枠1＋注記1、追加＝新の枠1＋注記1、変更＝旧・新の枠2＋注記1。
    """
    path_old = _find_sample('EE5322-455-07A.dxf')
    path_new = _find_sample('EE5322-455-14A.dxf')
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, 'diff.dxf')
        ok, counts = compare_dxf_files_and_generate_dxf(path_old, path_new, out, compare_viewport_changes=True)
        assert ok
        doc = ezdxf.readfile(out)
        paper = doc.layouts.get(PAPER)
        notes = sorted(e.dxf.text for e in paper.query('TEXT') if e.dxf.text.startswith('ビューポート'))
        assert notes == ['ビューポート削除'] * 6 + ['ビューポート追加'] * 2
        marks = sum(3 if t.startswith('ビューポート変更') else 2 for t in notes)
        paper_total = sum(1 for e in paper if e.dxftype() != 'VIEWPORT')
        model_total = len(list(doc.modelspace()))
        assert counts['deleted_entities'] + counts['added_entities'] + counts['unchanged_entities'] \
            == paper_total + model_total - marks

        # OFF（既定）なら印は無く、元の式がそのまま成り立つ
        out_off = os.path.join(d, 'diff_off.dxf')
        ok, counts_off = compare_dxf_files_and_generate_dxf(path_old, path_new, out_off)
        assert ok
        doc_off = ezdxf.readfile(out_off)
        assert counts_off == counts
        paper_off = sum(1 for e in doc_off.layouts.get(PAPER) if e.dxftype() != 'VIEWPORT')
        assert paper_off == paper_total - marks
