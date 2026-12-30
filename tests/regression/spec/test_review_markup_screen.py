"""
このテストが守るもの: 「出力内容プレビュー」の書き込みが、ダウンロードする ZIP の差分DXF（レイヤー REVIEW）に入る流れ。

受入条件:
    1. 画面の操作で届いた書き込みは、件数が Step 5 に出て、「ファイル名を確定」で ZIP の該当の差分DXFに入る。
       ほかのメンバーは変わらない。
    2. 確定後に書き込みを変えると、確定をやり直す。全部消すと ZIP は元のまま。
    3. 「表示」を OFF にしても書き込みは残る。「新しい差分抽出を開始」で消える。
    4. ペーパースペースのある差分DXFは、用紙とモデルを別々に持ち、両方が書き出される。

画面の部品（JS）は実行できないので、`view.review_viewer.mount_review_viewer` を差し替えて、
操作で届く一覧（SVG 座標）を `on_message` に渡して模擬する。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_review_markup_screen.py -v
"""
import io
import os
import sys
import zipfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, _ROOT)

import ezdxf
import pytest
from streamlit.testing.v1 import AppTest

from model import review_markup
from view import download as download_view
from view import review_viewer

APP_PATH = os.path.join(_ROOT, 'app.py')
MIME = 'application/octet-stream'
PAIR_OUTPUT = 'EE1234-567-01B_vs_EE1234-567-01A.dxf'
TOGGLE = f'circuit_preview_{PAIR_OUTPUT}'
PAPER = 'ICADSX Layout'
STORE_KEY = f'circuit_preview_review_{PAIR_OUTPUT}'


def _dxf_bytes(tmp_path, label, y, paper):
    doc = ezdxf.new('R2010')
    doc.modelspace().add_text(label, dxfattribs={'insert': (0, y)})
    doc.modelspace().add_line((0, y), (100, y))
    if paper:
        layout = doc.layouts.new(PAPER)
        layout.add_line((0, 0), (400, 0))
        layout.add_text(label, dxfattribs={'insert': (10, 10), 'height': 5})
    path = tmp_path / f'{label}.dxf'
    doc.saveas(str(path))
    return path.read_bytes()


@pytest.fixture
def viewers(monkeypatch):
    """部品の呼び出しを記録する（key → 引数）。"""
    calls = {}

    def fake(html, key, init, height, default_name, on_message):
        calls['last'] = {'html': html, 'key': key, 'init': init, 'on_message': on_message}

    monkeypatch.setattr(review_viewer, 'mount_review_viewer', fake)
    return calls


def _screen(tmp_path, paper=False):
    at = AppTest.from_file(APP_PATH, default_timeout=120).run()
    at.file_uploader(key='all_in_one_upload_0').set_value([
        ('EE1234-567-01A.dxf', _dxf_bytes(tmp_path, 'OLDTXT', 0, paper), MIME),
        ('EE1234-567-01B.dxf', _dxf_bytes(tmp_path, 'NEWTXT', 5, paper), MIME),
    ]).run()
    at.button(key='process_all_in_one_files').click().run()
    at.button(key='generate_pairs').click().run()
    at.button(key='start_comparison').click().run()
    at.toggle(key=TOGGLE).set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _draw(at, viewers, *kinds, name='確認者'):
    """部品から「この書き込みの一覧になった」と届いた状態を作る。"""
    viewers['last']['on_message']({'name': name, 'items': [
        {'id': f'{kind}-{n}', 'type': kind, 'color': 'red', 'size': 100.0, 'text': '要確認' if kind == 'text' else '',
         'pts': [[1000, 1000], [9000, 5000]]} for n, kind in enumerate(kinds)]})
    return at.run()


def _confirm(at):
    at.button(key='confirm_zip_basename').click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error, [e.value for e in at.error]


def _members(data):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _download_data(at):
    state = at.session_state
    return state['final_zip_data'] if 'final_zip_data' in state else state['zip_data']


def test_drawn_items_are_saved_into_the_zipped_diff_dxf(tmp_path, viewers):
    at = _screen(tmp_path)
    html = viewers['last']['html']
    assert 'id="rv-panel"' in html and 'data-status="0"' in html  # 対応済みの切替は出さない
    original = at.session_state['zip_data']

    _draw(at, viewers, 'rect', 'text')
    assert f'ZIP の差分DXFに入る書き込み: {PAIR_OUTPUT.replace("_", chr(92) + "_")} … 2 件' in [
        c.value for c in at.caption]
    _confirm(at)

    before, after = _members(original), _members(_download_data(at))
    assert [n for n in before if before[n] != after[n]] == [PAIR_OUTPUT]
    assert set(before) == set(after)
    items = review_markup.read_reviews(after[PAIR_OUTPUT]).spaces[None]
    assert [(i['type'], i['text'], i['author']) for i in items] == [('rect', '', '確認者'), ('text', '要確認', '確認者')]
    assert at.session_state['zip_data'] == original  # プレビューの元は書き換えない


def test_changing_items_after_confirmation_requires_confirming_again(tmp_path, viewers):
    at = _screen(tmp_path)
    _draw(at, viewers, 'rect')
    _confirm(at)
    assert not [b for b in at.button if b.key == 'confirm_zip_basename']

    _draw(at, viewers, 'rect', 'ellipse')
    assert [b for b in at.button if b.key == 'confirm_zip_basename']
    assert not at.get('bidi_component')  # 確定し直すまで保存ボタンは出ない（viewer は差し替えているので数に入らない）
    _confirm(at)

    _draw(at, viewers)  # 全部消す
    _confirm(at)
    assert _download_data(at) == at.session_state['zip_data']


def test_items_stay_when_hidden_and_are_cleared_on_restart(tmp_path, viewers):
    at = _screen(tmp_path)
    key = viewers['last']['key']
    assert PAIR_OUTPUT in key and str(at.session_state['zip_generated_at']) in key
    _draw(at, viewers, 'pen')
    at.toggle(key=TOGGLE).set_value(False).run()
    _confirm(at)
    assert review_markup.read_reviews(_members(_download_data(at))[PAIR_OUTPUT]).spaces[None]

    at.button(key='restart_button').click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert STORE_KEY not in at.session_state


def test_paper_and_model_items_are_kept_apart_and_both_saved(tmp_path, viewers):
    at = _screen(tmp_path, paper=True)
    paper_key = viewers['last']['key']
    _draw(at, viewers, 'rect')
    assert '書き込み: 用紙 1 件 ／ モデル 0 件' in [c.value for c in at.caption]

    at.radio(key=f'circuit_preview_space_{PAIR_OUTPUT}').set_value('モデル').run()
    assert viewers['last']['key'] != paper_key
    _draw(at, viewers, 'ellipse', 'arrow')
    assert '書き込み: 用紙 1 件 ／ モデル 2 件' in [c.value for c in at.caption]
    _confirm(at)

    spaces = review_markup.read_reviews(_members(_download_data(at))[PAIR_OUTPUT]).spaces
    assert {k: len(v) for k, v in spaces.items()} == {PAPER: 1, None: 2}


def test_download_is_marked_done_only_when_the_save_button_reports_saved(tmp_path, viewers, monkeypatch):
    """保存ボタンには確定した名前と ZIP が渡り、保存できたと返った実行でだけ「ダウンロード済み」になる。"""
    calls, result = [], [None]

    def fake_save(label, data, file_name, mime, key, picker_id):
        calls.append((label, data, file_name, mime))
        return result[0]

    monkeypatch.setattr(download_view, 'save_button', fake_save)
    at = _screen(tmp_path)
    at.text_input(key='zip_basename_input').set_value('review_01').run()
    _confirm(at)
    assert calls[-1] == ('ZIPでダウンロード', at.session_state['zip_data'], 'review_01.zip', 'application/zip')
    assert not at.session_state['downloaded']  # キャンセル・未操作は完了にしない

    result[0] = {'name': 'chosen.zip', 'method': 'picker'}
    at.run()
    assert at.session_state['downloaded']
