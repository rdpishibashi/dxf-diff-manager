"""
このテストが守るもの: viewer の Search の照合（model/dxf_preview.py の `_SEARCH_JS` のうち
`// text-search:begin` 〜 `// text-search:end` の範囲）が、書式の違いを吸収して正しく一致を判定すること。

- 既定は部分一致・大文字小文字を区別しない。オプションで「区別」「完全一致」
- 全角・半角を区別しない（NFKC）。連続する空白は1つとして扱う
- 空のクエリは何にも一致しない（検索ではなくクリアとして扱われる）

囲まれた部分だけを Node の vm で実行して検証する（ブラウザ不要。`node` が無い環境では skip。
`test_zoom_sensitivity.py` と同じ方式）。枠の描画やレイヤーとの連動は DOM を使うので、実ブラウザで確認する。
"""

import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest

from model import dxf_preview

NODE = shutil.which("node")
BEGIN, END = "// text-search:begin", "// text-search:end"

_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const block = fs.readFileSync(process.argv[2], 'utf8');
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const c = { String, Object };
vm.createContext(c); vm.runInContext(block, c);
const out = cases.map((k) => {
  const qn = c.normalizeText(k.query);
  return c.matchText(c.normalizeText(k.text), qn, k.cs, k.exact);
});
console.log(JSON.stringify({ results: out, norm: cases.map((k) => c.normalizeText(k.text)) }));
"""

# (文字, クエリ, 大文字小文字を区別, 完全一致, 期待)
CASES = [
    ("MPD RACK1", "rack", False, False, True),             # 既定: 部分一致・大文字小文字を区別しない
    ("MPD RACK1", "rack", True, False, False),             # 区別あり: 小文字 rack は RACK1 に一致しない
    ("MPD RACK1", "RACK", True, False, True),
    ("MPD RACK1", "MPD", False, True, False),              # 完全一致: 文字列全体でないと一致しない
    ("MPD RACK1", "mpd rack1", False, True, True),         # 完全一致でも大文字小文字は区別しない（区別オプションなし）
    ("MPD RACK1", "mpd rack1", True, True, False),         # 完全一致＋区別
    ("ＳＹＳＴＥＭ　Ｉ／Ｆ　ＢＯＸ", "system i/f", False, False, True),   # 全角の文字を半角のクエリで
    ("SYSTEM I/F BOX", "ＳＹＳＴＥＭ", False, False, True),               # 半角の文字を全角のクエリで
    ("A   B", "a b", False, True, True),                   # 連続する空白は1つ
    ("  XY  ", "xy", False, True, True),                   # 前後の空白は除く
    ("EE1234", "", False, False, False),                   # 空のクエリは一致しない
    ("EE1234", "   ", False, False, False),                # 空白だけのクエリも
    ("CN-IF2-1", "if2", False, False, True),
    ("日本語ラベル", "ラベル", False, False, True),
    ("日本語ラベル", "ﾗﾍﾞﾙ", False, False, True),         # 半角カナのクエリ（NFKC で全角カナになる）
]


@pytest.fixture(scope="module")
def node_result(tmp_path_factory):
    if NODE is None:
        pytest.skip("node が見つからない（照合の JS は Node でしか検証できない）")
    js = dxf_preview._SEARCH_JS
    assert js.count(BEGIN) == 1 and js.count(END) == 1
    block = js[js.index(BEGIN): js.index(END) + len(END)]
    d = tmp_path_factory.mktemp("search")
    (d / "block.js").write_text(block, encoding="utf-8")
    (d / "cases.json").write_text(
        json.dumps([{"text": t, "query": q, "cs": cs, "exact": ex} for t, q, cs, ex, _ in CASES], ensure_ascii=False),
        encoding="utf-8")
    (d / "run.js").write_text(_RUNNER, encoding="utf-8")
    proc = subprocess.run([NODE, str(d / "run.js"), str(d / "block.js"), str(d / "cases.json")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("index", range(len(CASES)), ids=[f"{t}|{q}|cs={cs}|ex={ex}" for t, q, cs, ex, _ in CASES])
def test_match_text(node_result, index):
    expected = CASES[index][4]
    assert node_result["results"][index] is expected


def test_js_normalization_matches_python_normalization(node_result):
    """ブラウザ側の正規化（JS）が、索引を作る Python 側の `normalize_search_text()` と同じ結果になる。"""
    for (text, *_), js_norm in zip(CASES, node_result["norm"]):
        assert js_norm == dxf_preview.normalize_search_text(text), text


_HITBOX_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const block = fs.readFileSync(process.argv[2], 'utf8');
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const c = {};
vm.createContext(c); vm.runInContext(block, c);
console.log(JSON.stringify(cases.map((k) => c.hitBox(k.b, k.view))));
"""

# (文字の矩形 [x, y, w, h], 表示幅)。全体表示（幅 1,000,000）の小さな文字／拡大して文字が画面に大きく映る場合
HITBOX_CASES = [
    ([401851, 251058, 3310, 4096], 1_000_000),   # 三角形の中の小さな文字（全体表示で幅3px・高さ4px程度）
    ([633192, 444488, 2520, 3343], 1_000_000),
    ([401851, 251058, 3310, 4096], 10_000),      # 100倍に拡大: 文字に合わせた余白（高さの0.3倍）に戻る
    ([100, 200, 1000, 400], 20_000),
]


def test_hit_box_is_never_a_dot_and_shrinks_to_the_text_when_zoomed_in(tmp_path):
    """枠は、全体表示で数 px にしかならない文字でも表示幅の 1/60 以上の大きさで、拡大すれば文字の外側 0.3 倍の余白に戻る。

    以前は余白が小さく、全体表示では小さな文字（三角形の中の改訂記号など）の枠が点に見えて検索が効いていないように見えた。
    """
    if NODE is None:
        pytest.skip("node が見つからない（照合の JS は Node でしか検証できない）")
    js = dxf_preview._SEARCH_JS
    block = js[js.index(BEGIN): js.index(END) + len(END)]
    (tmp_path / "block.js").write_text(block, encoding="utf-8")
    (tmp_path / "cases.json").write_text(
        json.dumps([{"b": b, "view": v} for b, v in HITBOX_CASES]), encoding="utf-8")
    (tmp_path / "run.js").write_text(_HITBOX_RUNNER, encoding="utf-8")
    proc = subprocess.run([NODE, str(tmp_path / "run.js"), str(tmp_path / "block.js"), str(tmp_path / "cases.json")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    boxes = json.loads(proc.stdout)
    for (b, view), (x, y, w, h) in zip(HITBOX_CASES, boxes):
        # 文字の中心に置かれ、文字を含む
        assert x + w / 2 == pytest.approx(b[0] + b[2] / 2) and y + h / 2 == pytest.approx(b[1] + b[3] / 2)
        assert x <= b[0] and y <= b[1] and x + w >= b[0] + b[2] and y + h >= b[1] + b[3]
        # 点にならない（表示幅の 1/60 ＝ 幅 1000px の画面で約 17px 以上）か、文字の外側 0.3 倍の余白
        assert (w >= view / 60 and h >= view / 60) or (w == pytest.approx(b[2] + 0.6 * b[3]) and h == pytest.approx(1.6 * b[3]))
    assert boxes[0][2] >= 1_000_000 / 60                      # 全体表示の小さな文字
    assert boxes[2][2] == pytest.approx(3310 + 0.6 * 4096)    # 拡大すると文字に合わせた余白に戻る


def test_search_js_block_markers_are_unique_and_zoom_markers_untouched():
    """Search の目印は1回ずつ。ズーム感度の目印（`// zoom-sens:`）は Search の JS に混ぜない。"""
    js = dxf_preview._SEARCH_JS
    assert js.count(BEGIN) == 1 and js.count(END) == 1
    assert "zoom-sens" not in js
    assert dxf_preview._VIEWER_JS.count("// zoom-sens:begin") == 1
