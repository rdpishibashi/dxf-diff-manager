"""
このテストが守るもの: ICADSX の図面が持つペーパースペース「ICADSX Layout」（図面枠・図面情報・注記）も
差分として比べ、差分DXFに同名のレイアウト（新図面のページ設定とビューポート）を出すこと。
ペーパースペースを持たない図面の出力は変わらないこと。

2026-12-15 のユーザー要求:

    「やりたいことは、このようなペーパースペースの図形も較べたい」
    （組立図の差分DXFを DXF-viewer で開いても、図面枠・注記が無く、各ビューが紙の上と違う位置・縮尺で
    散らばって見えた。原因は compare_dxf.py がモデル空間だけを比べ、モデル空間だけを出力していたこと）

以前どう壊れていたか: ペーパースペースの注記・タイトルブロックの変更が差分として検出されず、
差分DXFにも「ICADSX Layout」・ビューポートが無かった。実データ EE5322-455-14A／07A
（ICADSX Layout に図面枠と注記、VIEWPORT 3個〈status 1 を含む〉）で確認。

受入条件（確定した設計判断はそれぞれ docs/handoff_paper_space_diff.md）:
    1. 旧・新ともペーパースペースあり: 注記の違いが ICADSX Layout 上で旧は DELETED・新は ADDED、
       同じ図面枠の線は UNCHANGED。ペーパースペースの図形はモデル空間に出ない。
       ビューポート自体の違い（縮尺・表示範囲）は比べない。
    2. 件数は今の列に合算される（deleted/added/unchanged/diff/total/total_old）。
       オフセットの件数（unchanged_offset_*）にはペーパースペースを含めない。
    3. 出力の ICADSX Layout に、新図面のビューポート（status 1 を除く）が同じ中心・大きさ・縮尺・
       注視点（view_target_point）で入り、レイヤーは VIEWPORTS（表示 ON・印刷しない）。
       用紙サイズも新図面と同じ。
    4. 旧だけあり: 全部 DELETED でページ設定・ビューポートは旧図面から。新だけあり: 全部 ADDED で新図面から。
    5. 旧・新ともペーパースペース無し: レイアウト・レイヤー・件数が従来どおり（ICADSX Layout・VIEWPORTS を作らない）。
    6. ペーパースペースの VIEWPORT 自体は図形として比べない（`[VIEWPORT]` のプレースホルダが出ない）。
    7. 完全新規図面（generate_all_added_dxf）: ペーパースペースも ADDED、件数は count_entities_in_dxf_file と一致。
    8. pair_cache を使っても、使わないときと同じ結果（ペーパースペースの辞書・ページ設定もキャッシュされる）。
    9. オフセット補正（offset_detection）を使っても、ペーパースペースの件数は変わらない。
   10. expand_insert_entities(doc, label)（layout 省略）はペーパースペースの図形を返さない
       （model/extra_labels.py が引数なしで呼び、モデル空間の寸法値・属性値だけを取る）。
   11. ignore_color_only_changes は、ペーパースペースの色だけの違いにも効く。
   12. 実データ EE5322-455-07A（旧）→ EE5322-455-14A（新）で ICADSX Layout・ビューポートが出る。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_paper_space_diff.py -v
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import ezdxf
import pytest

from model.compare_dxf import (
    CoordinateTransformer, DiffAnalyzer, EntityExpander, PairFileCache, SignatureGenerator,
    ToleranceConfig, compare_dxf_files_and_generate_dxf, count_entities_in_dxf_file,
    generate_all_added_dxf,
)
from model.offset_detector import OffsetDetectionConfig

PAPER = 'ICADSX Layout'
COUNT_KEYS = ('deleted_entities', 'added_entities', 'unchanged_entities', 'unchanged_offset_entities',
              'unchanged_offset_old_entities', 'diff_entities', 'total_entities', 'total_old_entities')


# ── 合成データの組み立て ────────────────────────────────────────────────────

def _viewports(psp, specs):
    """specs: [(center, size, view_target_point, view_height, status)]"""
    for center, size, target, view_height, status in specs:
        vp = psp.add_viewport(center=center, size=size, view_center_point=(0, 0), view_height=view_height,
                              dxfattribs={'layer': 'VIEWPORTS'})
        vp.dxf.view_target_point = (target[0], target[1], 0.0)
        vp.dxf.status = status


def _make_doc(*, paper=True, drawing_no='NO-A', note='NOTE A', viewport_specs=None, paper_size=(841, 594),
              frame_color=None, model_extra=()):
    """モデル空間に LINE 1本＋CIRCLE（model_extra の半径）、ペーパースペースに図面枠のブロック
    （LINE 2本＋図番の MTEXT）と注記の MTEXT・ビューポートを持つ図面。"""
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0))
    for radius in model_extra:
        msp.add_circle((50, 50), radius)
    if paper:
        frame = doc.blocks.new('JZB_0001')
        line_attribs = {} if frame_color is None else {'color': frame_color}
        frame.add_line((0, 0), (400, 0), dxfattribs=line_attribs)
        frame.add_line((0, 0), (0, 300), dxfattribs=line_attribs)
        frame.add_mtext(drawing_no, dxfattribs={'insert': (350, 10), 'char_height': 5})
        psp = doc.layouts.new(PAPER)
        psp.page_setup(size=paper_size, margins=(20, 7.5, 20, 7.5), units='mm', offset=(116, 67))
        psp.add_blockref('JZB_0001', (0, 0))
        psp.add_mtext(note, dxfattribs={'insert': (30, 280), 'char_height': 4})
        if viewport_specs is None:
            viewport_specs = [((128, 98), (314, 222), (128, 98), 222, 1),
                              ((281, 242), (468, 339), (366.66, 287.96), 677.4, 2)]
        if 'VIEWPORTS' not in doc.layers:
            doc.layers.add('VIEWPORTS').dxf.plot = 0
        _viewports(psp, viewport_specs)
    return doc


def _save(doc, tmpdir, name):
    path = os.path.join(tmpdir, name)
    doc.saveas(path)
    return path


def _run(path_old, path_new, tmpdir, **kwargs):
    output_path = os.path.join(tmpdir, 'diff.dxf')
    success, counts = compare_dxf_files_and_generate_dxf(path_old, path_new, output_path, **kwargs)
    assert success, 'DXF比較処理が失敗した'
    return ezdxf.readfile(output_path), counts


def _paper_texts(doc, layer):
    return sorted(e.text for e in doc.layouts.get(PAPER).query('MTEXT') if e.dxf.layer == layer)


def _paper_on_layer(doc, layer, dxftype=None):
    return [e for e in doc.layouts.get(PAPER) if e.dxf.layer == layer and e.dxftype() != 'VIEWPORT'
            and (dxftype is None or e.dxftype() == dxftype)]


def _output_viewports(doc):
    """出力の ICADSX Layout のビューポート（status 1 = ezdxf が自動で作る全体ビューポートを除く）。"""
    return [v for v in doc.layouts.get(PAPER).query('VIEWPORT') if v.dxf.status != 1]


def _delta(counts_with, counts_without):
    return {k: counts_with[k] - counts_without[k] for k in COUNT_KEYS}


# ── 1. 旧・新ともペーパースペースあり ───────────────────────────────────────

def test_paper_space_differences_are_detected_in_the_paper_layout():
    with tempfile.TemporaryDirectory() as d:
        old = _make_doc(drawing_no='OLD-NO', note='NOTE OLD',
                        viewport_specs=[((128, 98), (314, 222), (128, 98), 222, 1),
                                        ((281, 242), (468, 339), (366.66, 287.96), 677.4, 2)])
        # 新図面はビューポートの縮尺・範囲も違う（比べない）
        new = _make_doc(drawing_no='NEW-NO', note='NOTE NEW',
                        viewport_specs=[((128, 98), (314, 222), (128, 98), 222, 1),
                                        ((300, 200), (400, 300), (10, 20), 400.0, 2)])
        doc, counts = _run(_save(old, d, 'old.dxf'), _save(new, d, 'new.dxf'), d)

        assert PAPER in doc.layouts.names()
        # 旧の文字は DELETED、新の文字は ADDED
        assert any('OLD-NO' in t for t in _paper_texts(doc, 'DELETED'))
        assert any('NOTE OLD' in t for t in _paper_texts(doc, 'DELETED'))
        assert any('NEW-NO' in t for t in _paper_texts(doc, 'ADDED'))
        assert any('NOTE NEW' in t for t in _paper_texts(doc, 'ADDED'))
        # 同じ図面枠の線は UNCHANGED（ビューポートの違いは差分にならない）
        assert len(_paper_on_layer(doc, 'UNCHANGED', 'LINE')) == 2
        assert _paper_on_layer(doc, 'DELETED', 'LINE') == []
        assert _paper_on_layer(doc, 'ADDED', 'LINE') == []
        # ペーパースペースの図形はモデル空間に出ない（モデル空間は同じ LINE が UNCHANGED に1本だけ）
        model = list(doc.modelspace())
        assert [(e.dxftype(), e.dxf.layer) for e in model] == [('LINE', 'UNCHANGED')]


# ── 2. 件数は今の列に合算される ──────────────────────────────────────────────

def test_counts_include_paper_space_and_not_the_offset_columns():
    with tempfile.TemporaryDirectory() as d:
        with_paper, _ = _run(_save(_make_doc(drawing_no='OLD-NO', note='NOTE OLD'), d, 'old.dxf'),
                             _save(_make_doc(drawing_no='NEW-NO', note='NOTE NEW'), d, 'new.dxf'), d)
        counts_with = _run(os.path.join(d, 'old.dxf'), os.path.join(d, 'new.dxf'), d)[1]
        without = _run(_save(_make_doc(paper=False), d, 'old0.dxf'),
                       _save(_make_doc(paper=False), d, 'new0.dxf'), d)[1]

        # ペーパースペース: 図面枠の線2本が一致、図番の MTEXT と注記が旧・新で1つずつ違う
        assert _delta(counts_with, without) == {
            'deleted_entities': 2, 'added_entities': 2, 'unchanged_entities': 2,
            'unchanged_offset_entities': 0, 'unchanged_offset_old_entities': 0,
            'diff_entities': 4, 'total_entities': 6, 'total_old_entities': 4,
        }


# ── 3. 出力の ICADSX Layout（ページ設定とビューポート） ─────────────────────

def test_output_layout_copies_page_setup_and_viewports_from_new_drawing():
    specs_new = [((128, 98), (314, 222), (128, 98), 222, 1),
                 ((281, 242), (468, 339), (366.66, 287.96), 677.4, 2),
                 ((475, 370), (59, 32), (-64.65, -687.27), 16.0, 3)]
    with tempfile.TemporaryDirectory() as d:
        old = _make_doc(paper_size=(594, 420), viewport_specs=[((10, 10), (50, 50), (1, 1), 50, 1),
                                                               ((20, 20), (60, 60), (2, 2), 60, 2)])
        new = _make_doc(note='NOTE NEW', paper_size=(841, 594), viewport_specs=specs_new)
        doc, _ = _run(_save(old, d, 'old.dxf'), _save(new, d, 'new.dxf'), d)

        layout = doc.layouts.get(PAPER)
        assert (layout.dxf_layout.dxf.paper_width, layout.dxf_layout.dxf.paper_height) == (841, 594)
        viewports = sorted(_output_viewports(doc), key=lambda v: v.dxf.status)
        assert len(viewports) == 2  # 新図面の status 1 を除く数
        for viewport, (center, size, target, view_height, status) in zip(viewports, specs_new[1:]):
            assert (round(viewport.dxf.center.x, 3), round(viewport.dxf.center.y, 3)) == center
            assert (round(viewport.dxf.width, 3), round(viewport.dxf.height, 3)) == size
            assert round(viewport.dxf.view_height, 3) == view_height
            assert (round(viewport.dxf.view_target_point.x, 2), round(viewport.dxf.view_target_point.y, 2)) == target
            assert viewport.dxf.status == status
            assert viewport.dxf.layer == 'VIEWPORTS'
        # VIEWPORTS レイヤーは元図面に合わせて表示 ON・印刷しない（ezdxf 1.4.5 の draw_layout では画層の ON/OFF は描画に効かない: test_paper_space_preview.py）
        layer = doc.layers.get('VIEWPORTS')
        assert layer.dxf.plot == 0
        assert layer.is_on()


# ── 4. 旧だけあり／新だけあり ────────────────────────────────────────────────

def test_paper_space_only_in_old_is_all_deleted_with_old_setup():
    with tempfile.TemporaryDirectory() as d:
        old = _make_doc(paper_size=(594, 420), viewport_specs=[((10, 10), (50, 50), (1, 1), 50, 1),
                                                               ((20, 20), (60, 60), (2, 2), 60, 2)])
        doc, _ = _run(_save(old, d, 'old.dxf'), _save(_make_doc(paper=False), d, 'new.dxf'), d)

        assert _paper_on_layer(doc, 'ADDED') == [] and _paper_on_layer(doc, 'UNCHANGED') == []
        assert len(_paper_on_layer(doc, 'DELETED')) == 4  # 線2本＋MTEXT 2つ
        assert doc.layouts.get(PAPER).dxf_layout.dxf.paper_width == 594
        assert [(round(v.dxf.center.x), round(v.dxf.center.y)) for v in _output_viewports(doc)] == [(20, 20)]


def test_paper_space_only_in_new_is_all_added_with_new_setup():
    with tempfile.TemporaryDirectory() as d:
        new = _make_doc(paper_size=(594, 420), viewport_specs=[((10, 10), (50, 50), (1, 1), 50, 1),
                                                               ((20, 20), (60, 60), (2, 2), 60, 2)])
        doc, _ = _run(_save(_make_doc(paper=False), d, 'old.dxf'), _save(new, d, 'new.dxf'), d)

        assert _paper_on_layer(doc, 'DELETED') == [] and _paper_on_layer(doc, 'UNCHANGED') == []
        assert len(_paper_on_layer(doc, 'ADDED')) == 4
        assert doc.layouts.get(PAPER).dxf_layout.dxf.paper_width == 594
        assert [(round(v.dxf.center.x), round(v.dxf.center.y)) for v in _output_viewports(doc)] == [(20, 20)]


# ── 5. 旧・新ともペーパースペース無し → 従来どおり ───────────────────────────

def test_no_paper_space_leaves_output_unchanged():
    with tempfile.TemporaryDirectory() as d:
        old = _make_doc(paper=False, model_extra=(5.0,))
        new = _make_doc(paper=False, model_extra=(7.0,))
        doc, counts = _run(_save(old, d, 'old.dxf'), _save(new, d, 'new.dxf'), d)

        assert PAPER not in doc.layouts.names()
        assert doc.layouts.names_in_taborder() == ['Model', 'Layout1']
        assert 'VIEWPORTS' not in doc.layers
        # LINE は一致、CIRCLE は旧が DELETED・新が ADDED
        assert (counts['deleted_entities'], counts['added_entities'], counts['unchanged_entities']) == (1, 1, 1)
        assert counts['total_entities'] == 3 and counts['total_old_entities'] == 2


# ── 6. VIEWPORT 自体は比べない ───────────────────────────────────────────────

def test_viewport_entities_are_not_compared_or_turned_into_placeholders():
    with tempfile.TemporaryDirectory() as d:
        doc, counts = _run(_save(_make_doc(), d, 'old.dxf'), _save(_make_doc(), d, 'new.dxf'), d)

        # 同じ図面どうし: ペーパースペースは全部 UNCHANGED、差分は無い
        assert counts['diff_entities'] == 0
        assert _paper_on_layer(doc, 'DELETED') == [] and _paper_on_layer(doc, 'ADDED') == []
        for space in (doc.modelspace(), doc.layouts.get(PAPER)):
            assert not [e for e in space.query('TEXT MTEXT') if 'VIEWPORT' in (getattr(e.dxf, 'text', '') or e.text)]


# ── 7. 完全新規図面 ──────────────────────────────────────────────────────────

def test_brand_new_drawing_includes_paper_space_and_counts_match():
    with tempfile.TemporaryDirectory() as d:
        path = _save(_make_doc(), d, 'drawing.dxf')
        output_path = os.path.join(d, 'vs_none.dxf')
        success, count = generate_all_added_dxf(path, output_path)
        assert success

        assert count == count_entities_in_dxf_file(path) == 1 + 4  # モデル空間の線1本＋ペーパースペース4件
        doc = ezdxf.readfile(output_path)
        assert len(_paper_on_layer(doc, 'ADDED')) == 4
        assert _paper_on_layer(doc, 'DELETED') == [] and _paper_on_layer(doc, 'UNCHANGED') == []
        assert len(_output_viewports(doc)) == 1


def test_brand_new_drawing_without_paper_space_is_unchanged():
    with tempfile.TemporaryDirectory() as d:
        path = _save(_make_doc(paper=False), d, 'drawing.dxf')
        output_path = os.path.join(d, 'vs_none.dxf')
        success, count = generate_all_added_dxf(path, output_path)
        assert success

        assert count == count_entities_in_dxf_file(path) == 1
        doc = ezdxf.readfile(output_path)
        assert PAPER not in doc.layouts.names() and 'VIEWPORTS' not in doc.layers


# ── 8. pair_cache ────────────────────────────────────────────────────────────

def test_pair_cache_gives_the_same_result_for_a_shared_drawing():
    with tempfile.TemporaryDirectory() as d:
        old_path = _save(_make_doc(drawing_no='OLD-NO', note='NOTE OLD'), d, 'old.dxf')
        new_a = _save(_make_doc(drawing_no='NEW-A', note='NOTE A'), d, 'new_a.dxf')
        new_b = _save(_make_doc(drawing_no='NEW-B', note='NOTE B',
                                viewport_specs=[((1, 1), (10, 10), (0, 0), 10, 1), ((5, 5), (20, 20), (3, 3), 30, 2)]),
                      d, 'new_b.dxf')

        _, expected_b = _run(old_path, new_b, d)
        expected_viewport = [(round(v.dxf.center.x), round(v.dxf.view_height)) for v in _output_viewports(
            ezdxf.readfile(os.path.join(d, 'diff.dxf')))]

        # 旧図面が2ペアで共有される（2ペア目は旧図面がキャッシュから来る）
        cache = PairFileCache([(old_path, None), (new_a, None), (old_path, None), (new_b, None)])
        _run(old_path, new_a, d, pair_cache=cache)
        doc, counts_b = _run(old_path, new_b, d, pair_cache=cache)

        assert counts_b == expected_b
        assert [(round(v.dxf.center.x), round(v.dxf.view_height)) for v in _output_viewports(doc)] == expected_viewport


# ── 9. オフセット補正との関係 ────────────────────────────────────────────────

def test_offset_compensation_does_not_change_the_paper_space_counts():
    block_radii = [1.0, 2.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0]

    def build(paper, shift):
        doc = _make_doc(paper=paper, drawing_no='OLD-NO' if shift == 0 else 'NEW-NO')
        for i, radius in enumerate(block_radii):
            doc.modelspace().add_circle((i * 20.0 - shift * 50.0, 1000.0 - shift * 30.0), radius)
        return doc

    config = OffsetDetectionConfig(min_matches=10, min_distinct_shapes=5, max_offsets=20, max_candidates=50,
                                   max_instances_per_shape=8, compact_min_matches=4,
                                   compact_min_distinct_shapes=2, compact_max_span=15.0)
    with tempfile.TemporaryDirectory() as d:
        counts_paper = _run(_save(build(True, 0), d, 'old.dxf'), _save(build(True, 1), d, 'new.dxf'), d,
                            offset_detection=config)[1]
        counts_plain = _run(_save(build(False, 0), d, 'old0.dxf'), _save(build(False, 1), d, 'new0.dxf'), d,
                            offset_detection=config)[1]

        # モデル空間のオフセット一致（12個）はペーパースペースがあっても同じ
        assert counts_plain['unchanged_offset_entities'] == 12
        delta = _delta(counts_paper, counts_plain)
        assert delta['unchanged_offset_entities'] == 0 and delta['unchanged_offset_old_entities'] == 0
        # ペーパースペース: 図面枠の線2本と同じ文言の注記（3件）はオフセットではなく UNCHANGED、
        # 図番の MTEXT だけが旧・新で違う（DELETED 1・ADDED 1）
        assert (delta['deleted_entities'], delta['added_entities'], delta['unchanged_entities']) == (1, 1, 3)


# ── 10. 展開の既定はモデル空間 ───────────────────────────────────────────────

def test_expand_insert_entities_defaults_to_model_space():
    doc = _make_doc(note='NOTE A', model_extra=(5.0,))
    expander = EntityExpander(CoordinateTransformer(ToleranceConfig(0.05)))

    default = expander.expand_insert_entities(doc, 'X')
    assert sorted(e['dxftype'] for e in default) == ['CIRCLE', 'LINE']  # extra_labels.py が使う既定

    paper = expander.expand_insert_entities(doc, 'X', layout=doc.layouts.get(PAPER))
    assert sorted(e['dxftype'] for e in paper) == ['LINE', 'LINE', 'MTEXT', 'MTEXT']  # VIEWPORT は入らない


# ── 11. 色だけの違い ─────────────────────────────────────────────────────────

def test_ignore_color_only_changes_applies_to_the_paper_space():
    with tempfile.TemporaryDirectory() as d:
        old = _save(_make_doc(frame_color=1), d, 'old.dxf')
        new = _save(_make_doc(frame_color=2), d, 'new.dxf')

        _, default_counts = _run(old, new, d)
        _, ignored_counts = _run(old, new, d, ignore_color_only_changes=True)

        # 既定: 色が違う図面枠の線2本が DELETED／ADDED。無視する: UNCHANGED
        assert (default_counts['deleted_entities'], default_counts['added_entities']) == (2, 2)
        assert (ignored_counts['deleted_entities'], ignored_counts['added_entities']) == (0, 0)
        # 色だけが違う線2本（旧と新で DELETED 2・ADDED 2）が、1つにまとまって UNCHANGED 2件になる
        assert ignored_counts['unchanged_entities'] == default_counts['unchanged_entities'] + 2


# ── 12. 実データ ─────────────────────────────────────────────────────────────

_SAMPLE_POOL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'sample-dxf')


def _find_sample(name):
    """sample-dxf 配下をファイル名で再帰探索する（見つからなければ失敗。skip しない）。"""
    for dirpath, dirnames, filenames in os.walk(_SAMPLE_POOL):
        dirnames.sort()
        if name in filenames:
            return os.path.join(dirpath, name)
    raise AssertionError(f'{name} が {_SAMPLE_POOL} 配下（再帰）に無い（データ欠落）')


def test_real_icadsx_drawings_get_a_paper_layout_with_viewports():
    path_old = _find_sample('EE5322-455-07A.dxf')
    path_new = _find_sample('EE5322-455-14A.dxf')
    source_viewports = [v for v in ezdxf.readfile(path_new).layouts.get(PAPER).query('VIEWPORT')
                        if v.dxf.status != 1]
    assert len(source_viewports) == 2  # データの前提（新図面 14A）

    with tempfile.TemporaryDirectory() as d:
        doc, counts = _run(path_old, path_new, d)

        assert PAPER in doc.layouts.names()
        assert len(_output_viewports(doc)) == len(source_viewports)
        # 新図面（14A）の注記の文言が ADDED に出る
        assert any('図番変更' in t for t in _paper_texts(doc, 'ADDED'))
        # ペーパースペースの件数が合算されている（モデル空間だけなら DELETED は 2000 件を超えない）
        paper_total = sum(1 for e in doc.layouts.get(PAPER) if e.dxftype() != 'VIEWPORT')
        model_total = len(list(doc.modelspace()))
        assert paper_total > 0
        # 窓の変更の枠・注記は件数に数えない（2026-12-17、ユーザー決定）ので、出力の図形数から引く。
        # 注記1つにつき 削除＝旧の枠1＋注記1、追加＝新の枠1＋注記1、変更＝旧・新の枠2＋注記1。
        notes = sorted(e.dxf.text for e in doc.layouts.get(PAPER).query('TEXT')
                       if e.dxf.text.startswith('ビューポート'))
        # 別図面の流用: 旧6個・新2個の窓の枠が重ならない → 全部 削除／追加
        assert notes == ['ビューポート削除'] * 6 + ['ビューポート追加'] * 2
        marks = sum(3 if t.startswith('ビューポート変更') else 2 for t in notes)
        assert counts['deleted_entities'] + counts['added_entities'] + counts['unchanged_entities'] \
            == paper_total + model_total - marks
        assert not doc.audit().errors
