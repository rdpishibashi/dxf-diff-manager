"""
このテストが守るもの: 差分DXF（`*_vs_*.dxf`）の出力レイヤーが5つ
（ADDED / DELETED / UNCHANGED / UNCHANGED_OFFSET_OLD / UNCHANGED_OFFSET_NEW）であり、
合成レイヤー OLD_ALL / NEW_ALL を持たないこと。各図形は1つのレイヤーにだけ入り、
色は BYLAYER（レイヤーの色に従う）であること。

2026-12-01 のユーザー要求:

    「出力ファイルの *_vs_*.dxf のレイヤーは、ブラウザーの viewer とは違い OLD_ALL, NEW_ALL は
    選択するレイヤーの ON/OFF ができず、外部アプリでみると見づらいので、シンプルに以下としたい。
    Added / Deleted / Unchanged / old_unchanged_offset / new_unchanged_offset」
    （続けて、レイヤー名は大文字の ADDED/DELETED/UNCHANGED/UNCHANGED_OFFSET_OLD/
    UNCHANGED_OFFSET_NEW、開いた直後は UNCHANGED_OFFSET_OLD だけ OFF、色は BYLAYER と決定）

以前どう見づらかったか: OLD_ALL・NEW_ALL は他のレイヤーの図形の複製で、開いた直後はこの2枚だけが
表示されていた。他のレイヤーを ON/OFF しても、複製のほうが見えたままで見え方が変わらなかった。
色も図形ごとに直接書いていたので、外部アプリでレイヤーの色を変えても反映されなかった。

受入条件:
    1. オフセット一致があるとき、レイヤーは5つ。OLD_ALL/NEW_ALL は無い。
    2. オフセット一致が無いとき、レイヤーは ADDED/DELETED/UNCHANGED の3つ
       （オフセットの2つは作らない）。
    3. 旧図 = DELETED + UNCHANGED + UNCHANGED_OFFSET_OLD の件数が total_old_entities に、
       新図 = ADDED + UNCHANGED + UNCHANGED_OFFSET_NEW の件数が total_entities に一致する
       （レイヤーの組み合わせで旧図・新図を再現できる）。
    4. 各図形は1つのレイヤーにだけ入る（モデル空間の図形数 == 5レイヤーの件数の合計）。
    5. UNCHANGED_OFFSET_OLD は旧座標、UNCHANGED_OFFSET_NEW は新座標で描かれる。
    6. ⚠️ UNCHANGED_OFFSET_OLD に common の図形が入らない（UNCHANGED と二重に描かれない）。
    7. 図形の色は BYLAYER（256）で `true_color` を持たず、各レイヤーの色がカテゴリの色になる
       （HATCH の塗りつぶしも BYLAYER）。元図形が `true_color` を持っていても写さない。
    8. 開いた直後は UNCHANGED_OFFSET_OLD だけ OFF、他の4つは ON。
    9. 完全新規図面（`*_vs_none.dxf`）は ADDED/DELETED/UNCHANGED の3つで、図形は ADDED だけ。

DXF-visual-diff の `utils/compare_dxf.py` は本プロジェクトとバイト一致のコピーなので、
この仕様はそちらにも同じように当てはまる（そちらの旧 7 レイヤー仕様テストは skip にした）。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_diff_dxf_five_layers.py -v
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf

from model.compare_dxf import compare_dxf_files_and_generate_dxf, generate_all_added_dxf
from model.offset_detector import OffsetDetectionConfig

TOLERANCE = 0.05
DELETED_COLOR = 6
ADDED_COLOR = 4
UNCHANGED_COLOR = 7
UNCHANGED_OFFSET_OLD_COLOR = 8
UNCHANGED_OFFSET_NEW_COLOR = 9
BYLAYER = 256

FIVE_LAYERS = {'ADDED', 'DELETED', 'UNCHANGED', 'UNCHANGED_OFFSET_OLD', 'UNCHANGED_OFFSET_NEW'}
EZDXF_STANDARD_LAYERS = {'0', 'Defpoints'}
LAYER_COLORS = {
    'DELETED': DELETED_COLOR,
    'ADDED': ADDED_COLOR,
    'UNCHANGED': UNCHANGED_COLOR,
    'UNCHANGED_OFFSET_OLD': UNCHANGED_OFFSET_OLD_COLOR,
    'UNCHANGED_OFFSET_NEW': UNCHANGED_OFFSET_NEW_COLOR,
}


def _layer_names(doc):
    return {layer.dxf.name for layer in doc.layers} - EZDXF_STANDARD_LAYERS


def _circles(doc, layer_name):
    out = set()
    for e in doc.modelspace().query('CIRCLE'):
        if e.dxf.layer == layer_name:
            out.add((round(e.dxf.center.x, 3), round(e.dxf.center.y, 3), round(e.dxf.radius, 3)))
    return out


def _entities_on_layer(doc, layer_name):
    return [e for e in doc.modelspace() if e.dxf.layer == layer_name]


def _default_config():
    return OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20,
                                 max_candidates=50, max_instances_per_shape=8,
                                 compact_min_matches=4, compact_min_distinct_shapes=2,
                                 compact_max_span=15.0)


def _run_compare(path_old, path_new, tmpdir, offset_detection=None):
    output_path = os.path.join(tmpdir, 'diff.dxf')
    success, entity_counts = compare_dxf_files_and_generate_dxf(
        path_old, path_new, output_path,
        tolerance=TOLERANCE,
        deleted_color=DELETED_COLOR,
        added_color=ADDED_COLOR,
        unchanged_color=UNCHANGED_COLOR,
        unchanged_offset_old_color=UNCHANGED_OFFSET_OLD_COLOR,
        unchanged_offset_new_color=UNCHANGED_OFFSET_NEW_COLOR,
        offset_detection=offset_detection,
    )
    assert success, "DXF比較処理が失敗した"
    return ezdxf.readfile(output_path), entity_counts


BLOCK_RADII = [1.0, 2.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0]
DELTA = (50.0, 30.0)


def _save_pair(doc_old, doc_new, tmpdir, tag):
    path_old = os.path.join(tmpdir, f'{tag}_old.dxf')
    path_new = os.path.join(tmpdir, f'{tag}_new.dxf')
    doc_old.saveas(path_old)
    doc_new.saveas(path_new)
    return path_old, path_new


def _build_overlap_pair(tmpdir):
    """OLD側オフセット一致が common と重なる状況を作る合成ペア（DELETED/ADDED は0件）。

      - C: CIRCLE radius=3.0 at (0,0)。両方の同一座標に存在 → common。
      - block: 形状が異なる12個のCIRCLE（radius 3 は欠番）を y=1000 に並べ、NEW側は DELTA だけ
        引いた位置に置く → 正規のオフセット一致グループ（12件・12形状）。
      - D: NEW側だけの CIRCLE radius=3.0 at ((0,0) - DELTA)。DELTA で戻すと C と同じ座標・形状に
        なるので、OLD側の一致先が common のハッシュと衝突する。
    """
    doc_old = ezdxf.new()
    msp_old = doc_old.modelspace()
    msp_old.add_circle(center=(0.0, 0.0), radius=3.0, dxfattribs={'layer': '0'})
    for i, r in enumerate(BLOCK_RADII):
        msp_old.add_circle(center=(i * 20.0, 1000.0), radius=r, dxfattribs={'layer': '0'})

    doc_new = ezdxf.new()
    msp_new = doc_new.modelspace()
    msp_new.add_circle(center=(0.0, 0.0), radius=3.0, dxfattribs={'layer': '0'})
    for i, r in enumerate(BLOCK_RADII):
        msp_new.add_circle(center=(i * 20.0 - DELTA[0], 1000.0 - DELTA[1]), radius=r,
                           dxfattribs={'layer': '0'})
    msp_new.add_circle(center=(0.0 - DELTA[0], 0.0 - DELTA[1]), radius=3.0, dxfattribs={'layer': '0'})
    return _save_pair(doc_old, doc_new, tmpdir, 'overlap')


def _build_full_category_pair(tmpdir, with_hatch=False, true_color_on_common=False):
    """5カテゴリすべてが非空になる合成ペア（DELETED=LINE1・ADDED=LINE1（+HATCH）・UNCHANGED=C・
    オフセット一致=block 12件）。true_color_on_common=True なら common の円に true_color を付ける。"""
    doc_old = ezdxf.new()
    msp_old = doc_old.modelspace()
    common_old = msp_old.add_circle(center=(0.0, 0.0), radius=3.0, dxfattribs={'layer': '0'})
    for i, r in enumerate(BLOCK_RADII):
        msp_old.add_circle(center=(i * 20.0, 1000.0), radius=r, dxfattribs={'layer': '0'})
    msp_old.add_line(start=(500, 500, 0), end=(510, 500, 0), dxfattribs={'layer': '0'})  # DELETED

    doc_new = ezdxf.new()
    msp_new = doc_new.modelspace()
    common_new = msp_new.add_circle(center=(0.0, 0.0), radius=3.0, dxfattribs={'layer': '0'})
    for i, r in enumerate(BLOCK_RADII):
        msp_new.add_circle(center=(i * 20.0 - DELTA[0], 1000.0 - DELTA[1]), radius=r,
                           dxfattribs={'layer': '0'})
    msp_new.add_line(start=(600, 600, 0), end=(610, 600, 0), dxfattribs={'layer': '0'})  # ADDED
    if true_color_on_common:
        for c in (common_old, common_new):
            c.dxf.true_color = 0xFF0000
    if with_hatch:
        hatch = msp_new.add_hatch(color=1, dxfattribs={'layer': '0'})  # ADDED（NEWだけ）
        hatch.set_solid_fill(color=1)
        hatch.paths.add_polyline_path([(700, 700), (720, 700), (720, 720), (700, 720)], is_closed=True)
    return _save_pair(doc_old, doc_new, tmpdir, 'full')


def _build_no_offset_pair(tmpdir):
    """オフセット一致が1件も無い単純なペア（common 1・OLDのみ 1・NEWのみ 1）。"""
    doc_old = ezdxf.new()
    msp_old = doc_old.modelspace()
    msp_old.add_line(start=(0, 0, 0), end=(10, 0, 0), dxfattribs={'layer': '0'})
    msp_old.add_line(start=(200, 200, 0), end=(210, 200, 0), dxfattribs={'layer': '0'})
    doc_new = ezdxf.new()
    msp_new = doc_new.modelspace()
    msp_new.add_line(start=(0, 0, 0), end=(10, 0, 0), dxfattribs={'layer': '0'})
    msp_new.add_line(start=(300, 300, 0), end=(310, 300, 0), dxfattribs={'layer': '0'})
    return _save_pair(doc_old, doc_new, tmpdir, 'simple')


# ── 1. オフセット一致あり → 5レイヤー、OLD_ALL/NEW_ALL は無い ─────────────────

def test_five_layers_when_offset_adopted():
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_overlap_pair(d)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        assert _layer_names(doc) == FIVE_LAYERS
        assert 'OLD_ALL' not in doc.layers and 'NEW_ALL' not in doc.layers


# ── 2. オフセット一致なし → 3レイヤー ───────────────────────────────────────

def test_three_layers_when_no_offset():
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_no_offset_pair(d)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=None)

        assert _layer_names(doc) == {'ADDED', 'DELETED', 'UNCHANGED'}


# ── 3, 4. 組み合わせで旧図・新図を再現でき、図形の重複が無い ──────────────────

def test_layer_combinations_reconstruct_old_and_new_without_duplicates():
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_overlap_pair(d)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        n = {name: len(_entities_on_layer(doc, name)) for name in FIVE_LAYERS}
        # 旧図 = DELETED + UNCHANGED + UNCHANGED_OFFSET_OLD = C(1) + block(12)
        assert n['DELETED'] + n['UNCHANGED'] + n['UNCHANGED_OFFSET_OLD'] == 13
        assert 13 == counts['total_old_entities']
        # 新図 = ADDED + UNCHANGED + UNCHANGED_OFFSET_NEW = C(1) + block(12) + D(1)
        assert n['ADDED'] + n['UNCHANGED'] + n['UNCHANGED_OFFSET_NEW'] == 14
        assert 14 == counts['total_entities']
        # 各図形は1つのレイヤーにだけ入る: C は UNCHANGED に1つだけ（旧図・新図の両方に数えるが複製はしない）
        assert len(list(doc.modelspace())) == sum(n.values()) == 26
        assert n['UNCHANGED'] == 1


# ── 5. オフセットのレイヤーは旧座標・新座標で描かれる ─────────────────────────

def test_offset_layers_use_respective_coordinates():
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_overlap_pair(d)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        old_side = _circles(doc, 'UNCHANGED_OFFSET_OLD')
        new_side = _circles(doc, 'UNCHANGED_OFFSET_NEW')
        assert (0.0, 1000.0, 1.0) in old_side
        assert (0.0 - DELTA[0], 1000.0 - DELTA[1], 1.0) in new_side
        assert (0.0, 1000.0, 1.0) not in new_side
        assert (0.0 - DELTA[0], 1000.0 - DELTA[1], 1.0) not in old_side


# ── 6. ★ UNCHANGED_OFFSET_OLD に common の図形が入らない（最重要） ──────────────

def test_offset_old_layer_excludes_common_overlap():
    """NEW側の D を DELTA で戻すと common の C と同じ座標・形状になる状況で、C が
    UNCHANGED_OFFSET_OLD に紛れ込まない（UNCHANGED と二重に描かれない）こと。"""
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_overlap_pair(d)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        assert (0.0, 0.0, 3.0) not in _circles(doc, 'UNCHANGED_OFFSET_OLD')
        assert (0.0, 0.0, 3.0) in _circles(doc, 'UNCHANGED')
        assert counts['unchanged_offset_old_entities'] == 12
        assert len(_entities_on_layer(doc, 'UNCHANGED_OFFSET_OLD')) == 12
        assert counts['unchanged_offset_entities'] == 13  # block 12 + D


# ── 7. 色は BYLAYER、色はレイヤー側。true_color は写さない ────────────────────

def test_entities_are_bylayer_and_layers_carry_category_colors():
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_full_category_pair(d, with_hatch=True)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        # 前提: 5カテゴリすべてが非空
        assert _layer_names(doc) == FIVE_LAYERS
        for name in FIVE_LAYERS:
            assert _entities_on_layer(doc, name), f"{name} にエンティティが無い"
        # 塗りつぶし（HATCH）は ADDED に入る
        assert [e.dxftype() for e in _entities_on_layer(doc, 'ADDED')].count('HATCH') == 1

        for e in doc.modelspace():
            assert e.dxf.color == BYLAYER, f"{e.dxf.layer} の {e.dxftype()} が BYLAYER でない: {e.dxf.color}"
            assert not e.dxf.hasattr('true_color'), f"{e.dxf.layer} の {e.dxftype()} が true_color を持っている"
        for name, expected in LAYER_COLORS.items():
            assert doc.layers.get(name).color == expected, f"{name} のレイヤー色が {expected} でない"


def test_source_true_color_is_not_copied_to_output():
    """元図形が true_color（RGB）を持っていても、出力には写さない（残ると BYLAYER にならない）。"""
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_full_category_pair(d, true_color_on_common=True)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        unchanged = [e for e in _entities_on_layer(doc, 'UNCHANGED') if e.dxftype() == 'CIRCLE']
        assert len(unchanged) == 1  # 前提: true_color 付きの円が UNCHANGED に出ている
        assert unchanged[0].dxf.color == BYLAYER
        assert not unchanged[0].dxf.hasattr('true_color')


# ── 8. 開いた直後は UNCHANGED_OFFSET_OLD だけ OFF ───────────────────────────

def test_only_offset_old_layer_is_off_by_default():
    with tempfile.TemporaryDirectory() as d:
        path_old, path_new = _build_full_category_pair(d)
        doc, counts = _run_compare(path_old, path_new, d, offset_detection=_default_config())

        assert doc.layers.get('UNCHANGED_OFFSET_OLD').is_off()
        for name in FIVE_LAYERS - {'UNCHANGED_OFFSET_OLD'}:
            assert not doc.layers.get(name).is_off(), f"{name} が既定で非表示になっている"


# ── 9. 完全新規図面（_vs_none） ──────────────────────────────────────────

def test_brand_new_drawing_dxf_has_three_layers_with_all_entities_on_added():
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, 'brand_new.dxf')
        doc_src = ezdxf.new()
        doc_src.modelspace().add_line(start=(0, 0, 0), end=(10, 0, 0), dxfattribs={'layer': '0'})
        doc_src.modelspace().add_circle(center=(5, 5), radius=2.0, dxfattribs={'layer': '0'})
        doc_src.saveas(src)
        out = os.path.join(d, 'brand_new_vs_none.dxf')

        success, total = generate_all_added_dxf(src, out)
        assert success and total == 2
        doc = ezdxf.readfile(out)

        assert _layer_names(doc) == {'ADDED', 'DELETED', 'UNCHANGED'}
        assert {e.dxf.layer for e in doc.modelspace()} == {'ADDED'}
        assert all(e.dxf.color == BYLAYER for e in doc.modelspace())


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-v']))
