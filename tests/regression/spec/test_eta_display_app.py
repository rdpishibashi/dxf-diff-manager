"""
このテストが守るもの: Step 4「差分抽出開始」が、処理時間の目安（段階と残り時間）の表示を `create_diff_zip` に配線していること。

背景（2026-12-17、docs/handoff_eta_display.md の第6章）:
    大きな組は差分比較に100秒〜数分かかり、「処理中」のまま止まって見えた。画面は
    `eta_callback=status_placeholder.text`（段階と残り時間の文面を spinner の下に出す）と、
    開始時に測った速さの物差し `speed` を渡す。1つの表示欄に2者が書かないよう、組単位の
    `progress_callback` は渡さない。

受入条件:
    1. 差分抽出が完了し、結果が1件成功で出る（例外なし）。
    2. create_diff_zip は eta_callback（呼び出せるもの）と speed（0.5〜50 の数）を受け取り、progress_callback は受け取らない。
    3. eta_callback には段階の文面（2行）が届く（ラベル比較の前から、差分DXFの出力、台帳の作成まで）。

AppTest（Playwright は使わない）。表示そのもの（spinner の下の文字）は実ブラウザで見る。

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_eta_display_app.py -v
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, _ROOT)

import ezdxf
from streamlit.testing.v1 import AppTest

import model.diff_export as diff_export

APP_PATH = os.path.join(_ROOT, 'app.py')
MIME = 'application/octet-stream'


def _dxf_bytes(tmp_path, name, label):
    doc = ezdxf.new('R2010')
    doc.modelspace().add_text(label, dxfattribs={'insert': (0, 0)})
    path = tmp_path / name
    doc.saveas(str(path))
    return path.read_bytes()


def test_start_comparison_passes_eta_callback_and_speed(tmp_path, monkeypatch):
    calls = {}
    real = diff_export.create_diff_zip

    def spy(*args, **kwargs):
        calls['kwargs'] = dict(kwargs)
        texts = calls.setdefault('texts', [])
        eta_callback = kwargs.get('eta_callback')
        if eta_callback is not None:
            def recording(text):
                texts.append(text)
                eta_callback(text)
            kwargs = dict(kwargs, eta_callback=recording)
        return real(*args, **kwargs)

    monkeypatch.setattr(diff_export, 'create_diff_zip', spy)

    at = AppTest.from_file(APP_PATH, default_timeout=120).run()
    at.file_uploader(key='all_in_one_upload_0').set_value([
        ('EE1234-567-01A.dxf', _dxf_bytes(tmp_path, 'a.dxf', 'OLD'), MIME),
        ('EE1234-567-01B.dxf', _dxf_bytes(tmp_path, 'b.dxf', 'NEW'), MIME),
    ]).run()
    at.button(key='process_all_in_one_files').click().run()
    at.button(key='generate_pairs').click().run()
    at.button(key='start_comparison').click().run()

    assert not at.exception, [e.value for e in at.exception]
    assert [(r['pair_name'], r['success']) for r in at.session_state['results']] == [
        ('EE1234-567-01B vs EE1234-567-01A', True)]

    kwargs = calls['kwargs']
    assert callable(kwargs.get('eta_callback'))
    assert 0.5 <= kwargs.get('speed') <= 50
    assert kwargs.get('progress_callback') is None

    texts = calls['texts']
    assert texts, "eta_callback に文面が1つも届かなかった"
    assert all(len(t.splitlines()) == 2 for t in texts)
    assert "EE1234-567-01B vs EE1234-567-01A: ラベルを比較中" in texts[0]
    assert any("差分DXFを出力中" in t for t in texts)
    assert texts[-1].startswith("台帳と diff_labels.xlsx を作成中")
