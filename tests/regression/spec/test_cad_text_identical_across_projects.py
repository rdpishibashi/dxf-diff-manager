"""
このテストが守るもの: DXF-diff-manager の model/cad_text.py（正本。viewer の文字を CAD の字送りで描く）と、
dxf_preview.py を使わない3プロジェクトのコピー（DXF-extract-labels・Cable-checker・DXF-viewer）がバイト一致であること。

dxf_preview.py と一緒に配るコピー（DXF-visual-diff・HostPL-comparer・DXF-browser-viewer）は、
それぞれの test_dxf_preview_identical_to_*.py が守る。
変更は先にこちらで行い、`command cp -f model/cad_text.py ../<プロジェクト>/<コピー先>` で伝播する。
プロジェクトが隣にない環境では skip する。プロジェクトがあるのにコピーが無い場合は fail する。
"""
import hashlib
import os

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
_PRIMARY = os.path.join(_ROOT, "model", "cad_text.py")

_COPIES = [
    ("DXF-extract-labels", os.path.join("model", "cad_text.py")),
    ("Cable-checker", os.path.join("model", "cad_text.py")),
    ("DXF-viewer", os.path.join("core", "cad_text.py")),
]


def _md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


@pytest.mark.parametrize("project,copy_rel", _COPIES)
def test_cad_text_is_byte_identical(project, copy_rel):
    assert os.path.exists(_PRIMARY), f"正本が見つかりません: {_PRIMARY}"
    root = os.path.join(_ROOT, "..", project)
    if not os.path.isdir(root):
        pytest.skip(f"{project} が隣にチェックアウトされていないため比較できません")
    copy = os.path.join(root, copy_rel)
    assert os.path.exists(copy), f"{project} 側にコピーがありません: {copy}"
    assert _md5(_PRIMARY) == _md5(copy), (
        f"model/cad_text.py（正本）が {project} の {copy_rel} と乖離しています。command cp -f で再同期してください。"
    )
