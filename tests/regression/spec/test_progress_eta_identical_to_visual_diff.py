"""
このテストが守るもの: DXF-diff-manager の model/progress_eta.py（正本）が
DXF-visual-diff の utils/progress_eta.py とバイト一致であること。

背景（2026-12-17、処理時間の目安の表示。docs/handoff_eta_display.md）:
    残り時間の計算・文面・速さの物差しは両方の画面で同じものを使う。係数を片方だけ直すと、
    同じ図面の組で2つのアプリが違う目安を出す。`compare_dxf.py`・`offset_detector.py` と同じ扱い。

前提条件の扱い:
    `../DXF-visual-diff` ディレクトリが無い環境だけ skip する（隣にチェックアウトされていない）。
    ディレクトリがあるのにファイルが無い場合は fail する（改名・移動を「未チェックアウト」と
    取り違えて skip し続けないため）。

再同期:
    command cp -f model/progress_eta.py ../DXF-visual-diff/utils/progress_eta.py

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_progress_eta_identical_to_visual_diff.py
"""
import hashlib
import os

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_DIFF_MANAGER_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
_PRIMARY = os.path.join(_DIFF_MANAGER_ROOT, "model", "progress_eta.py")
_COPY_PROJECT = os.path.join(_DIFF_MANAGER_ROOT, "..", "DXF-visual-diff")
_COPY = os.path.join(_COPY_PROJECT, "utils", "progress_eta.py")


def _md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def test_progress_eta_is_byte_identical_to_visual_diff():
    if not os.path.isdir(_COPY_PROJECT):
        pytest.skip(
            "DXF-visual-diff が隣にチェックアウトされていないため比較できません "
            f"(期待パス: {_COPY_PROJECT})"
        )

    assert os.path.exists(_COPY), (
        f"DXF-visual-diff はあるが utils/progress_eta.py が見つかりません: {_COPY}"
    )
    assert _md5(_PRIMARY) == _md5(_COPY), (
        "model/progress_eta.py（正本）が DXF-visual-diff の utils/progress_eta.py と乖離しています。\n"
        "正本を修正した場合は、次のコマンドで再同期してください:\n"
        "  command cp -f model/progress_eta.py ../DXF-visual-diff/utils/progress_eta.py"
    )


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-v"]))
