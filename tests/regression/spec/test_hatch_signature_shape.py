"""
このテストが守るもの: ハッチ（HATCH）の署名は、境界の点数・点の順・つなぎ方ではなく「形」
（境界ごとの外接四角形＋点集合の凸包の面積）で決まる。

背景（2026-12-17、DXF-visual-diff での報告）:
    EE7380-392-01A（NEW）と EE6313-392-01F（OLD）の比較で、(4400, -1700) 付近の斜線で塗られた4つのハッチが、
    +45.07 平行移動しただけなのに ADDED／DELETED のまま残った（斜線はハッチの模様線で、1本ずつの ID は無い）。
    旧の境界は同じ頂点を通りながらつなぎ方が違い（自己交差）、点数が 85 と 77 で違った。署名が「境界の先頭5点＋点数」
    だったため別の図形と判定された。境界の多角形の面積も、つなぎ方で変わる（307 と 172）ので使えない。
    詳細は docs/handoff_hatch_signature.md。共有ファイル compare_dxf.py は DXF-visual-diff とバイト一致。

対応する受入条件（ユーザー承認済み。案1: 外接四角形＋面積。面積は凸包の面積）:
    1. 同じ外接四角形・同じ形で、境界の点数・点の順だけが違うハッチは同じ図形（補正なしで UNCHANGED）。
    2. 1 のハッチを補正値で動かしたものも一致する（unchanged_offset）。
    3. 外接四角形が違うハッチは別の図形のまま。
    4. 外接四角形が同じで凸包の面積が違うハッチは別の図形のまま。
    5. 境界が2つ（外周と穴）のハッチで、境界の順だけが違うものは同じ図形。
    6. 模様名・solid の違いは別の図形（従来どおり）。
    7. 凸包の面積の補助関数: 順・重複・平行移動に依らず、3点未満・一直線上は 0.0。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_hatch_signature_shape.py -v
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf

from model.compare_dxf import compare_dxf_files_and_generate_dxf, _convex_hull_area
from model.offset_detector import OffsetDetectionConfig

TOLERANCE = 0.05

SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10)]
# 同じ外接四角形・同じ形で、点数・順が違う（共線の点を足し、始点も変える）
SQUARE_MORE_POINTS = [(10, 0), (10, 10), (0, 10), (0, 5), (0, 0), (5, 0)]


def _config():
    return OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20, max_candidates=50,
                                  max_instances_per_shape=8, compact_min_matches=4,
                                  compact_min_distinct_shapes=2, compact_max_span=15.0)


def _hatch(msp, paths, pattern='ANSI31', solid=False, dx=0.0, dy=0.0):
    hatch = msp.add_hatch(color=7, dxfattribs={'layer': '0'})
    if solid:
        hatch.set_solid_fill()
    else:
        hatch.set_pattern_fill(pattern, scale=1.0)
    for points in paths:
        hatch.paths.add_polyline_path([(x + dx, y + dy) for x, y in points], is_closed=True)
    return hatch


def _save_pair(build_old, build_new, d):
    old_doc, new_doc = ezdxf.new(), ezdxf.new()
    build_old(old_doc.modelspace())
    build_new(new_doc.modelspace())
    path_old, path_new = os.path.join(d, 'old.dxf'), os.path.join(d, 'new.dxf')
    old_doc.saveas(path_old)
    new_doc.saveas(path_new)
    return path_old, path_new


def _compare(path_old, path_new, d, offset_detection=None):
    ok, counts = compare_dxf_files_and_generate_dxf(
        path_old, path_new, os.path.join(d, 'diff.dxf'), tolerance=TOLERANCE, offset_detection=offset_detection)
    assert ok
    return counts


def _run_single_hatch(paths_old, paths_new, **kwargs_new):
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _save_pair(lambda m: _hatch(m, paths_old),
                                         lambda m: _hatch(m, paths_new, **kwargs_new), d)
        return _compare(path_old, path_new, d)


def test_hatch_with_different_point_count_and_order_is_unchanged():
    """同じ外接四角形・同じ形で、境界の点数・点の順だけが違うハッチは同じ図形（削除・追加が 0）。"""
    counts = _run_single_hatch([SQUARE], [SQUARE_MORE_POINTS])
    assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (0, 0, 1)


def test_hatch_with_self_crossing_boundary_is_unchanged():
    """同じ頂点を通りながらつなぎ方が違う（行って戻る・自己交差する）境界のハッチも、外接四角形と凸包が同じなら同じ図形。"""
    spur = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0), (10, 0), (10, 10)]
    counts = _run_single_hatch([SQUARE], [spur])
    assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (0, 0, 1)


def test_hatch_with_different_point_count_matches_after_offset():
    """点数の違うハッチも、12個の別の図形と一緒に (50, 30) 動いたとき、補正で一致する（13件すべて unchanged_offset）。"""
    delta = (50.0, 30.0)
    with tempfile.TemporaryDirectory() as d:
        def build_old(msp):
            for i in range(12):
                msp.add_circle(center=(i * 20.0, 0.0), radius=1.0 + i, dxfattribs={'layer': '0'})
            _hatch(msp, [SQUARE], dx=300.0, dy=300.0)

        def build_new(msp):
            for i in range(12):
                msp.add_circle(center=(i * 20.0 - delta[0], -delta[1]), radius=1.0 + i, dxfattribs={'layer': '0'})
            _hatch(msp, [SQUARE_MORE_POINTS], dx=300.0 - delta[0], dy=300.0 - delta[1])

        path_old, path_new = _save_pair(build_old, build_new, d)
        counts = _compare(path_old, path_new, d, _config())
        assert counts['deleted_entities'] == 0
        assert counts['added_entities'] == 0
        assert counts['unchanged_offset_entities'] == 13


def test_hatch_with_different_bounding_box_stays_different():
    """外接四角形が違うハッチは別の図形のまま（削除1・追加1）。"""
    counts = _run_single_hatch([SQUARE], [[(0, 0), (10, 0), (10, 11), (0, 11)]])
    assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (1, 1, 0)


def test_hatch_with_same_bounding_box_but_different_hull_area_stays_different():
    """外接四角形は同じで、凸包の面積が違う（正方形と直角三角形）ハッチは別の図形のまま。"""
    counts = _run_single_hatch([SQUARE], [[(0, 0), (10, 0), (0, 10), (0, 0)]])
    assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (1, 1, 0)


def test_hatch_boundary_order_does_not_matter():
    """外周と穴の2つの境界を持つハッチで、境界の順だけが違うものは同じ図形。"""
    outer = SQUARE
    hole = [(3, 3), (6, 3), (6, 6), (3, 6)]
    counts = _run_single_hatch([outer, hole], [hole, outer])
    assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (0, 0, 1)


def test_hatch_hole_presence_stays_different():
    """穴（2つ目の境界）の有無は別の図形のまま。"""
    hole = [(3, 3), (6, 3), (6, 6), (3, 6)]
    counts = _run_single_hatch([SQUARE], [SQUARE, hole])
    assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (1, 1, 0)


def test_hatch_pattern_and_solid_differences_stay_different():
    """模様名の違い・solid との違いは別の図形（従来どおり）。"""
    other_pattern = _run_single_hatch([SQUARE], [SQUARE], pattern='ANSI32')
    assert (other_pattern['deleted_entities'], other_pattern['added_entities']) == (1, 1)
    solid = _run_single_hatch([SQUARE], [SQUARE], solid=True)
    assert (solid['deleted_entities'], solid['added_entities']) == (1, 1)


def test_convex_hull_area_ignores_order_duplicates_and_translation():
    """凸包の面積: 点の順・重複・平行移動に依らず、3点未満・一直線上は 0.0。"""
    assert _convex_hull_area(SQUARE) == 100.0
    assert _convex_hull_area(SQUARE_MORE_POINTS) == 100.0
    assert _convex_hull_area(list(reversed(SQUARE)) + SQUARE) == 100.0
    assert abs(_convex_hull_area([(x + 45.07266, y - 3.1) for x, y in SQUARE]) - 100.0) < 1e-9
    assert _convex_hull_area([(0, 0), (5, 0)]) == 0.0
    assert _convex_hull_area([(0, 0), (5, 0), (10, 0)]) == 0.0
    assert _convex_hull_area([]) == 0.0
