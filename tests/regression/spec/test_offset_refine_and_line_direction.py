"""
このテストが守るもの: オフセット補正の取りこぼしを防ぐ2つの仕様。
  A. 補正値は、投票した格子（許容誤差）の値ではなく、そのマスに入った実際のずれの中央値にする
     （本当のずれが格子に乗らないとき〈45.07 が 45.05 になる等〉に、丸めの境目をまたぐ図形が一致しない不具合）。
  B. LINE の署名は端点の順に依らない（始点・終点を入れ替えただけの線は同じ図形。始点 ≤ 終点の線の署名は従来と同じ文字列）。

背景（2026-12-16、DXF-visual-diff での報告）:
    EE7380-392-01A（NEW）と EE6313-392-01F（OLD）の比較で、補正で一致するはずの図形が ADDED/DELETED のまま残った。
    原因は (1) 補正値が 0.05 の格子（45.05）に丸められ、本当のずれ 45.07 との 0.02 の差で、丸めの境目をまたぐ図形（+45.07 の線・折れ線で
    163 組が一致、51 組が外れた）、(2) LINE の署名が `line_{start}_{end}` で向きだけ逆の線が別の図形になった（補正値で一致するはずの線のうち 84 組）。
    詳細は docs/handoff_offset_precision_line_direction.md。共有ファイル compare_dxf.py・offset_detector.py は DXF-visual-diff とバイト一致。

対応する受入条件（ユーザー承認済み）:
    1. 本当のずれが格子に乗らない（45.073）グループが、全件 UNCHANGED_OFFSET になり、検出された補正値は実際のずれに近い（1e-6 以内）。
    2. 向きだけ逆の LINE は、補正が無くても UNCHANGED。
    3. 向きだけ逆の LINE も、補正で一致する（補正の検出は向きが同じ線で行われ、逆向きの線は一致判定で拾われる）。
    4. 同じ図面の中で逆向きに重なった2本の線は1件に数える（compare も count_entities_in_dxf_file も）。
    5. 端点が違う線は、向きを無視しても別の図形のまま。
    6. 始点 ≤ 終点の線の署名は、従来の形式（pos_{start}…line_{start}_{end}）と同じ文字列。逆向きの線は同じ署名になる。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_offset_refine_and_line_direction.py -v
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf

from model.compare_dxf import (
    ToleranceConfig, CoordinateTransformer, SignatureGenerator,
    compare_dxf_files_and_generate_dxf, count_entities_in_dxf_file,
)
from model.offset_detector import OffsetDetectionConfig

TOLERANCE = 0.05


def _config():
    return OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20, max_candidates=50,
                                  max_instances_per_shape=8, compact_min_matches=4,
                                  compact_min_distinct_shapes=2, compact_max_span=15.0)


def _save_pair(build_old, build_new, d):
    old_doc, new_doc = ezdxf.new(), ezdxf.new()
    build_old(old_doc.modelspace())
    build_new(new_doc.modelspace())
    path_old, path_new = os.path.join(d, 'old.dxf'), os.path.join(d, 'new.dxf')
    old_doc.saveas(path_old)
    new_doc.saveas(path_new)
    return path_old, path_new


def _compare(path_old, path_new, d, offset_detection):
    ok, counts = compare_dxf_files_and_generate_dxf(
        path_old, path_new, os.path.join(d, 'diff.dxf'), tolerance=TOLERANCE, offset_detection=offset_detection)
    assert ok
    return counts


def _line(msp, start, end):
    msp.add_line(start, end, dxfattribs={'layer': '0'})


def test_offset_off_grid_shift_is_matched_with_refined_value():
    """本当のずれ（45.073）が許容誤差 0.05 の格子に乗らなくても、12個の異なる形が全部オフセット一致になり、補正値は実際のずれに近い。

    NEW の x 座標の端数を、格子の値 45.05 で動かすと丸めの境目をまたぐ値（54.953 + 20i）にしてある
    （変更前のコードでは全件が外れて D=A=12 になる）。
    """
    shift = 45.073
    with tempfile.TemporaryDirectory() as d:
        def build_new(msp):
            for i in range(12):
                msp.add_circle(center=(54.953 + i * 20.0, 10.0), radius=1.0 + i, dxfattribs={'layer': '0'})

        def build_old(msp):
            for i in range(12):
                msp.add_circle(center=(54.953 + i * 20.0 + shift, 10.0), radius=1.0 + i, dxfattribs={'layer': '0'})

        path_old, path_new = _save_pair(build_old, build_new, d)
        counts = _compare(path_old, path_new, d, _config())
        assert counts['deleted_entities'] == 0
        assert counts['added_entities'] == 0
        assert counts['unchanged_offset_entities'] == 12
        offsets = [o['offset'] for o in counts['detected_offsets']]
        assert len(offsets) == 1
        assert abs(offsets[0][0] - shift) < 1e-6 and abs(offsets[0][1]) < 1e-6


def test_reversed_line_is_unchanged_without_offset():
    """向きだけ逆の LINE は、補正を使わなくても UNCHANGED（削除・追加にならない）。"""
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _save_pair(lambda m: _line(m, (0, 0), (10, 0)),
                                         lambda m: _line(m, (10, 0), (0, 0)), d)
        counts = _compare(path_old, path_new, d, None)
        assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (0, 0, 1)


def test_reversed_lines_join_the_offset_group():
    """12本の長さの違う線（向き同じ）が (50, 30) 動き、別の4本は向きも逆にして動いたとき、16本とも補正で一致する。"""
    delta = (50.0, 30.0)
    with tempfile.TemporaryDirectory() as d:
        def build_old(msp):
            for i in range(12):
                _line(msp, (i * 20.0 + delta[0], delta[1]), (i * 20.0 + delta[0] + i + 1, delta[1]))
            for i in range(4):  # 向きを逆にして動いた線（NEW は始点→終点、OLD は終点→始点）
                _line(msp, (500.0 + i * 30.0 + 7 + i + delta[0], 200.0 + delta[1]),
                      (500.0 + i * 30.0 + delta[0], 200.0 + delta[1]))

        def build_new(msp):
            for i in range(12):
                _line(msp, (i * 20.0, 0.0), (i * 20.0 + i + 1, 0.0))
            for i in range(4):
                _line(msp, (500.0 + i * 30.0, 200.0), (500.0 + i * 30.0 + 7 + i, 200.0))

        path_old, path_new = _save_pair(build_old, build_new, d)
        counts = _compare(path_old, path_new, d, _config())
        assert counts['deleted_entities'] == 0
        assert counts['added_entities'] == 0
        assert counts['unchanged_offset_entities'] == 16


def test_overlapping_opposite_lines_count_once():
    """同じ図面の中で、向きだけ逆に重なった2本の線は1件に数える（compare も count_entities_in_dxf_file も）。"""
    with tempfile.TemporaryDirectory() as d:
        def build(msp):
            _line(msp, (0, 0), (10, 0))
            _line(msp, (10, 0), (0, 0))

        path_old, path_new = _save_pair(build, build, d)
        counts = _compare(path_old, path_new, d, None)
        assert counts['unchanged_entities'] == 1
        assert counts['total_entities'] == 1
        assert count_entities_in_dxf_file(path_new, TOLERANCE) == 1


def test_lines_with_different_endpoints_stay_different():
    """向きを無視しても、端点が違う線は別の図形のまま（削除1・追加1）。"""
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _save_pair(lambda m: _line(m, (0, 0), (10, 0)),
                                         lambda m: _line(m, (0, 0), (10, 1)), d)
        counts = _compare(path_old, path_new, d, None)
        assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (1, 1, 0)


def test_line_signature_is_unchanged_for_forward_lines_and_equal_for_reversed():
    """始点 ≤ 終点の線の署名は従来の形式と同じ文字列で、逆向きの線も同じ署名になる。"""
    transformer = CoordinateTransformer(ToleranceConfig(TOLERANCE))
    generator = SignatureGenerator(transformer)

    def signature(start, end):
        return generator.create_absolute_entity_signature(
            {'dxftype': 'LINE', 'attributes': {'start': start, 'end': end, 'layer': '0'}})

    norm = lambda p: transformer.normalize_coordinate_with_context(p, 'LINE')
    start, end = (1.0, 2.0, 0.0), (11.0, 2.0, 0.0)
    forward = signature(start, end)
    assert f"pos_{norm(start)}" in forward
    assert f"line_{norm(start)}_{norm(end)}" in forward
    assert signature(end, start) == forward
