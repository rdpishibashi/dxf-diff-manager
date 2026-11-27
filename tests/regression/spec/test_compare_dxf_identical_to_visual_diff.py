"""
このテストが守るもの: DXF-diff-manager の model/compare_dxf.py（正本）が
DXF-visual-diff の utils/compare_dxf.py とバイト一致であること。

背景（2026-11-27）:
    DXF-visual-diff の compare_dxf.py は意図的に乖離したコピーとして別管理されていた。
    その結果、2026-11-06 に本プロジェクトで直した「10倍の座標で描いた図面」への対応
    （拡大 INSERT 内 MTEXT の文字高さ、DIMENSION・SPLINE・HATCH・SOLID の展開、LEADER の出力）が
    DXF-visual-diff に入らず、図面情報欄の文字が 1/10 になる・寸法線や引出線が `[DIMENSION]`
    `[LEADER]` の文字になる、という差が出た（実データ EE7319-300-01A vs EE6094-300-01C）。
    そこで正本を本プロジェクトに置き、DXF-visual-diff はバイト一致のコピーにした。
    `offset_detector.py`・`dxf_preview.py` と同じ扱い。

    `common_utils.py`・`config.py` は引き続き意図的に乖離している（このテストの対象外）。

前提条件の扱い:
    `../DXF-visual-diff` ディレクトリが無い環境だけ skip する（隣にチェックアウトされていない）。
    ディレクトリがあるのにファイルが無い場合は fail する（改名・移動を「未チェックアウト」と
    取り違えて skip し続けないため）。

再同期:
    command cp -f model/compare_dxf.py ../DXF-visual-diff/utils/compare_dxf.py

実行:
    cd DXF-diff-manager
    python -m pytest tests/regression/spec/test_compare_dxf_identical_to_visual_diff.py
"""
import hashlib
import os

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_DIFF_MANAGER_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
_PRIMARY = os.path.join(_DIFF_MANAGER_ROOT, "model", "compare_dxf.py")
_COPY_PROJECT = os.path.join(_DIFF_MANAGER_ROOT, "..", "DXF-visual-diff")
_COPY = os.path.join(_COPY_PROJECT, "utils", "compare_dxf.py")


def _md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def test_compare_dxf_is_byte_identical_to_visual_diff():
    if not os.path.isdir(_COPY_PROJECT):
        pytest.skip(
            "DXF-visual-diff が隣にチェックアウトされていないため比較できません "
            f"(期待パス: {_COPY_PROJECT})"
        )

    assert os.path.exists(_COPY), (
        f"DXF-visual-diff はあるが utils/compare_dxf.py が見つかりません: {_COPY}"
    )
    assert _md5(_PRIMARY) == _md5(_COPY), (
        "model/compare_dxf.py（正本）が DXF-visual-diff の utils/compare_dxf.py と乖離しています。\n"
        "正本を修正した場合は、次のコマンドで再同期してください:\n"
        "  command cp -f model/compare_dxf.py ../DXF-visual-diff/utils/compare_dxf.py"
    )


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-v"]))
