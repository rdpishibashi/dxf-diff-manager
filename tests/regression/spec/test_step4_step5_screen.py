"""
このテストが守るもの: Step 4・5（差分抽出の実行・結果・プレビュー・ZIP のダウンロード・やり直し）の画面の動き。

背景（2026-12-17、docs/handoff_modularity_cleanup.md の R0）:
    Step 4・5 を `app.py` から `view/` へ移して関数に分ける整理（振る舞いは変えない）の前に、
    今の画面の動きを固定した。整理の後も、このテストを書き換えずに合格させる。
    `test_eta_display_app.py` は「比較に渡す引数」だけを見る。結果の表・プレビュー・ZIP 名の確定・
    やり直しを画面で確かめるテストはここにしか無い。

受入条件（全方式の Step 4・5。ここでは「全 DXF を一括」方式で、通常の1組＋完全新規図面1件）:
    1. 「差分抽出開始」の後、成功の文言と、結果の表（列名・各行の値）が出る。ボタンは押せなくなる。
    2. 「出力内容プレビュー」に、回路差分と diff_labels.xlsx の開閉枠があり、
       出力ファイルごとの「表示」トグルを ON にすると図面が描かれる（例外なし）。diff_labels のシートを選べる。
    3. Step 5: ZIP 名の既定値（`dxf_diff_results_` ＋ 日時）。「ファイル名を確定」で「ZIPでダウンロード」に変わり、
       名前を編集すると再び「ファイル名を確定」に戻る。
    4. 「🔄 新しい差分抽出を開始」で結果・ZIP・プレビューのトグルが消え、最初の画面に戻る。

AppTest（Playwright は使わない）。見た目そのものは実ブラウザで見る。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_step4_step5_screen.py -v
"""
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, _ROOT)

import ezdxf
import pytest
from streamlit.testing.v1 import AppTest

APP_PATH = os.path.join(_ROOT, 'app.py')
MIME = 'application/octet-stream'

PAIR_OUTPUT = 'EE1234-567-01B_vs_EE1234-567-01A.dxf'
NEW_ONLY_OUTPUT = 'EE7777-100-01A_vs_none.dxf'
PAIR_TOGGLE = f'circuit_preview_{PAIR_OUTPUT}'
NEW_ONLY_TOGGLE = f'circuit_preview_{NEW_ONLY_OUTPUT}'


def _dxf_bytes(tmp_path, label, y):
    doc = ezdxf.new('R2010')
    modelspace = doc.modelspace()
    modelspace.add_text(label, dxfattribs={'insert': (0, y)})
    modelspace.add_line((0, y), (100, y))
    path = tmp_path / f'{label}.dxf'
    doc.saveas(str(path))
    return path.read_bytes()


@pytest.fixture
def screen(tmp_path):
    """差分抽出を終えた画面（通常の1組 EE1234-567-01A→01B と、完全新規図面 EE7777-100-01A）。"""
    at = AppTest.from_file(APP_PATH, default_timeout=120).run()
    at.file_uploader(key='all_in_one_upload_0').set_value([
        ('EE1234-567-01A.dxf', _dxf_bytes(tmp_path, 'OLDTXT', 0), MIME),
        ('EE1234-567-01B.dxf', _dxf_bytes(tmp_path, 'NEWTXT', 5), MIME),
        ('EE7777-100-01A.dxf', _dxf_bytes(tmp_path, 'ALONE', 9), MIME),
    ]).run()
    at.button(key='process_all_in_one_files').click().run()
    at.button(key='generate_pairs').click().run()
    at.button(key='start_comparison').click().run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _save_button_labels(at):
    """保存先を選べるダウンロードボタン（`view/save_button.py` の部品）のラベル。部品の data はヘッダー長＋ヘッダー＋本体。"""
    labels = []
    for part in at.get('bidi_component'):
        data = part.proto.bytes
        if data:
            labels.append(json.loads(data[4:4 + int.from_bytes(data[:4], 'big')])['label'])
    return labels


def _button_keys(at):
    return [b.key for b in at.button]


def test_result_summary_and_table_after_extraction(screen):
    assert '全2組のペアの差分抽出が完了しました' in [s.value for s in screen.success]
    assert [s.value for s in screen.subheader][-3:] == [
        '差分抽出結果', '出力内容プレビュー', 'Step 5: 差分抽出ファイルのダウンロード']

    result_table = next(d.value for d in screen.dataframe
                        if '出力ファイル名' in d.value.columns)
    assert result_table.columns.tolist() == [
        '流用先（新）', '流用元（旧）', '出力ファイル名', '関係',
        '削除図形数', '追加図形数', '変更なし図形数', '総図形数', '変更ラベル数', 'ステータス']
    assert result_table.values.tolist() == [
        ['EE1234-567-01B', 'EE1234-567-01A', PAIR_OUTPUT, 'RevUp', '2', 2, '-', 4, '2', '✅ 成功'],
        ['EE7777-100-01A', 'none', NEW_ONLY_OUTPUT, '完全新規図面', '-', 2, '-', 2, '-', '✅ 成功'],
    ]
    # 実行済みなので「差分抽出開始」は押せない
    assert screen.button(key='start_comparison').disabled


def test_output_preview_sections_and_circuit_toggle(screen):
    labels = [e.label for e in screen.expander]
    assert '回路差分プレビュー' in labels
    assert 'diff_labels.xlsx プレビュー' in labels
    assert [(t.key, t.label) for t in screen.toggle] == [(PAIR_TOGGLE, '表示'), (NEW_ONLY_TOGGLE, '表示')]
    assert not screen.get('bidi_component')  # 表示 OFF の間は描かない

    screen.toggle(key=PAIR_TOGGLE).set_value(True).run()
    assert not screen.exception, [e.value for e in screen.exception]
    assert not screen.warning
    assert len(screen.get('bidi_component')) == 1  # 図面を描いた（書き込みつきの viewer）

    sheet = screen.selectbox(key='diff_labels_preview_sheet')
    assert sheet.options == ['Summary', 'EE1234-567-01B', 'EE7777-100-01A']
    sheet.select('EE7777-100-01A').run()
    assert not screen.exception, [e.value for e in screen.exception]
    assert screen.dataframe[-1].value.columns.tolist() == [
        '機器符号候補', 'X', 'Y', 'Old: none', 'New: EE7777-100-01A']


def test_zip_name_confirmation_and_download_button(screen):
    default_name = screen.text_input(key='zip_basename_input').value
    assert re.fullmatch(r'dxf_diff_results_\d{8}_\d{4}', default_name)
    # 未確定の間は「ファイル名を確定」だけで、ダウンロードボタンは出ない
    assert 'confirm_zip_basename' in _button_keys(screen)
    assert not _save_button_labels(screen)

    screen.text_input(key='zip_basename_input').set_value('mytest_01').run()
    screen.button(key='confirm_zip_basename').click().run()
    assert 'confirm_zip_basename' not in _button_keys(screen)
    assert _save_button_labels(screen) == ['ZIPでダウンロード']
    assert screen.caption[-1].value == 'ダウンロードされるファイル名: **mytest_01.zip**'

    # 確定後に名前を編集すると、また未確定に戻る
    screen.text_input(key='zip_basename_input').set_value('mytest_02').run()
    assert 'confirm_zip_basename' in _button_keys(screen)
    assert not _save_button_labels(screen)


def test_restart_clears_results_and_returns_to_start(screen):
    screen.toggle(key=PAIR_TOGGLE).set_value(True).run()
    assert len(screen.get('bidi_component')) == 1

    screen.button(key='restart_button').click().run()
    assert not screen.exception, [e.value for e in screen.exception]
    assert 'results' not in screen.session_state
    assert 'zip_data' not in screen.session_state
    assert not screen.toggle  # プレビューの「表示」も消える
    assert _button_keys(screen) == ['process_all_in_one_files', 'generate_pairs']
