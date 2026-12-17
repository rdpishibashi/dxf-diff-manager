"""create_diff_zip が、1組・完全新規図面1件につき各 DXF を1回だけ読むこと（読み込み回数の仕様）。

守る対象: ラベル比較（extract_labels）・寸法値と属性値の抽出（extract_extra_labels）・差分DXFの比較
（compare_dxf_files_and_generate_dxf / generate_all_added_dxf）は、どれも同じ DXF を `ezdxf.readfile` で読んでいた。
大きな図面（17.8 MB）の読み込みは約1.4秒・約100 MB なので、1組につき3回読むと大きな組で約5.6秒を無駄にする。
`model.diff_export._PairDocs` で文書を共有し、1回にした。

受入条件:
1. 1組 → 旧・新とも1回だけ読む。
2. 同じ旧図面を2組で使う → ラベルのキャッシュ（label_cache）と PairFileCache で、2組目は旧図面を読み直さない。
3. 完全新規図面1件 → 1回だけ読む。
4. 文書を共有してもしなくても、entity_counts と diff_labels.xlsx の中身が同じ（共有しても結果は変わらない）。
5. 読めない DXF は、共有の有無にかかわらず従来どおりの失敗（エラー通知・その組だけ失敗）になる。

合成の DXF（ezdxf.new）で作る。読み込み回数は `ezdxf.readfile` を包んで数える（どのモジュールから読んでも数える）。
"""
import io
import os
import sys
import zipfile
from collections import Counter

import ezdxf
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

import model.diff_export as diff_export  # noqa: E402
from model.diff_export import create_diff_zip  # noqa: E402
from model.pairing import STATUS_COMPLETE, STATUS_NO_SOURCE_DEFINED  # noqa: E402


def _save_drawing(tmp_path, name, dim_length, label):
    """寸法線1本と文字1つを持つ DXF を保存してパスを返す（寸法値は extra_labels の対象）。"""
    doc = ezdxf.new('R2010', setup=True)
    msp = doc.modelspace()
    msp.add_text(label, dxfattribs={'insert': (0, 0)})
    dim = msp.add_linear_dim(base=(0, 20), p1=(0, 0), p2=(dim_length, 0), override={'dimlfac': 1})
    dim.render()
    path = str(tmp_path / f'{name}.dxf')
    doc.saveas(path)
    return path


def _pair(new_path, new_name, old_path, old_name):
    return {
        'main_drawing': new_name, 'source_drawing': old_name, 'status': STATUS_COMPLETE, 'relation': '流用',
        'title': None, 'subtitle': None,
        'main_file_info': {'temp_path': new_path, 'filename': f'{new_name}.dxf'},
        'source_file_info': {'temp_path': old_path, 'filename': f'{old_name}.dxf'},
    }


def _brand_new(path, name):
    return {
        'main_drawing': name, 'source_drawing': None, 'status': STATUS_NO_SOURCE_DEFINED, 'relation': None,
        'title': None, 'subtitle': None,
        'main_file_info': {'temp_path': path, 'filename': f'{name}.dxf'}, 'source_file_info': None,
    }


@pytest.fixture
def read_counter(monkeypatch):
    """ezdxf.readfile の呼び出しをパスごとに数える。"""
    counts = Counter()
    original = ezdxf.readfile

    def counting(filename, *args, **kwargs):
        counts[os.path.basename(str(filename))] += 1
        return original(filename, *args, **kwargs)

    monkeypatch.setattr(ezdxf, 'readfile', counting)
    return counts


def _run(pairs, errors=None):
    errors = [] if errors is None else errors
    return create_diff_zip(pairs, on_error=errors.append, step1_mode='pair_list')


def test_each_file_of_one_pair_is_read_once(tmp_path, read_counter):
    old = _save_drawing(tmp_path, 'OLD1', 100, 'R1')
    new = _save_drawing(tmp_path, 'NEW1', 120, 'R1')
    read_counter.clear()

    _run([_pair(new, 'NEW1', old, 'OLD1')])

    assert read_counter == {'OLD1.dxf': 1, 'NEW1.dxf': 1}


def test_shared_old_drawing_is_not_read_again_for_the_second_pair(tmp_path, read_counter):
    old = _save_drawing(tmp_path, 'OLD1', 100, 'R1')
    new_b = _save_drawing(tmp_path, 'NEWB', 120, 'R1')
    new_c = _save_drawing(tmp_path, 'NEWC', 130, 'R2')
    read_counter.clear()

    _run([_pair(new_b, 'NEWB', old, 'OLD1'), _pair(new_c, 'NEWC', old, 'OLD1')])

    assert read_counter == {'OLD1.dxf': 1, 'NEWB.dxf': 1, 'NEWC.dxf': 1}


def test_brand_new_drawing_is_read_once(tmp_path, read_counter):
    path = _save_drawing(tmp_path, 'BRANDNEW', 100, 'R1')
    read_counter.clear()

    _, results, _, _, _ = _run([_brand_new(path, 'BRANDNEW')])

    assert [r['relation'] for r in results] == ['完全新規図面']
    assert read_counter == {'BRANDNEW.dxf': 1}


class _NoSharing:
    """文書を共有しない版（従来の読み方）。get・take とも毎回読んで覚えない。"""

    def get(self, path):
        return ezdxf.readfile(path)

    take = get

    def clear(self):
        pass


def _workbook_cells(xlsx_bytes):
    sheets = pd.read_excel(io.BytesIO(xlsx_bytes), sheet_name=None, header=None)
    return {name: df.fillna('').astype(str).values.tolist() for name, df in sheets.items()}


def test_sharing_documents_does_not_change_counts_or_diff_labels(tmp_path, monkeypatch):
    old = _save_drawing(tmp_path, 'OLD1', 100, 'R1')
    new_b = _save_drawing(tmp_path, 'NEWB', 120, 'R1')
    new_c = _save_drawing(tmp_path, 'NEWC', 130, 'R2')
    brand = _save_drawing(tmp_path, 'BRANDNEW', 90, 'R9')
    pairs = [_pair(new_b, 'NEWB', old, 'OLD1'), _pair(new_c, 'NEWC', old, 'OLD1'), _brand_new(brand, 'BRANDNEW')]

    _, shared_results, shared_xlsx, _, _ = _run(pairs)
    monkeypatch.setattr(diff_export, '_PairDocs', _NoSharing)
    _, plain_results, plain_xlsx, _, _ = _run(pairs)

    def summary(results):
        return [(r['pair_name'], r['success'], r['entity_counts'], r.get('change_label_count')) for r in results]

    assert summary(shared_results) == summary(plain_results)
    assert any(r['entity_counts'] for r in shared_results)
    shared_cells = _workbook_cells(shared_xlsx)
    assert shared_cells == _workbook_cells(plain_xlsx)
    # 寸法値（extra_labels）が diff_labels に入っている = 共有した文書から寸法値も取れている
    assert any('120' in str(row) for row in shared_cells['NEWB'])


@pytest.mark.parametrize('sharing', [True, False])
def test_unreadable_drawing_fails_only_its_own_pair(tmp_path, monkeypatch, sharing):
    if not sharing:
        monkeypatch.setattr(diff_export, '_PairDocs', _NoSharing)
    old = _save_drawing(tmp_path, 'OLD1', 100, 'R1')
    good_new = _save_drawing(tmp_path, 'NEWGOOD', 120, 'R1')
    bad_new = str(tmp_path / 'NEWBAD.dxf')
    with open(bad_new, 'w') as f:
        f.write('not a dxf')
    errors = []

    zip_data, results, _, _, _ = _run(
        [_pair(good_new, 'NEWGOOD', old, 'OLD1'), _pair(bad_new, 'NEWBAD', old, 'OLD1')], errors)

    by_name = {r['main_drawing']: r for r in results}
    assert by_name['NEWGOOD']['success'] is True
    assert by_name['NEWBAD']['success'] is False
    # 壊れた組があっても ZIP は最後まで作られ、成功した組の差分DXFが入っている
    with zipfile.ZipFile(io.BytesIO(zip_data)) as z:
        assert 'NEWGOOD_vs_OLD1.dxf' in z.namelist()
        assert 'NEWBAD_vs_OLD1.dxf' not in z.namelist()
