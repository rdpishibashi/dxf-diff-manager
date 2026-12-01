"""
このテストが守るもの: viewer の Search の照合（model/dxf_preview.py の `_SEARCH_JS` のうち
`// text-search:begin` 〜 `// text-search:end` の範囲）が、書式の違いを吸収して正しく一致を判定すること。

- 既定は部分一致・大文字小文字を区別しない。オプションで「区別」「完全一致」
- 全角・半角を区別しない（NFKC）。連続する空白は1つとして扱う
- 空のクエリは何にも一致しない（検索ではなくクリアとして扱われる）

囲まれた部分だけを Node の vm で実行して検証する（ブラウザ不要。`node` が無い環境では skip。
`test_zoom_sensitivity.py` と同じ方式）。赤い表示やレイヤーとの連動は DOM を使うので、実ブラウザで確認する。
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


_RANGES_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const block = fs.readFileSync(process.argv[2], 'utf8');
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const c = { String, Object };
vm.createContext(c); vm.runInContext(block, c);
console.log(JSON.stringify(cases.map((k) => {
  const n = c.normalizeText(k.text), q = c.normalizeText(k.query);
  const r = c.matchRanges(n, q, k.cs, k.exact);
  if (r === null) return null;
  const idx = c.glyphIndexes(n, k.g || null);
  const sel = c.selectedGlyphs(idx, r);
  return { ranges: r, glyphs: Object.keys(sel).map(Number).sort((a, b) => a - b), total: c.glyphTotal(idx) };
})));
"""

# (文字, クエリ, 大文字小文字を区別, 完全一致, 対応表 g, 期待する範囲, 期待する glyph 番号)
RANGE_CASES = [
    ("MPD RACK1", "rack", False, False, None, [[4, 8]], [3, 4, 5, 6]),          # 空白は glyph を数えない
    ("MPD RACK1", "rack", True, False, None, [], []),
    ("ABAB", "ab", False, False, None, [[0, 2], [2, 4]], [0, 1, 2, 3]),         # 複数の出現
    ("AAAA", "aa", False, False, None, [[0, 2], [1, 3], [2, 4]], [0, 1, 2, 3]),  # 重なる出現も含める
    ("MPD RACK1", "mpd rack1", False, True, None, [[0, 9]], [0, 1, 2, 3, 4, 5, 6, 7]),
    ("MPD RACK1", "mpd", False, True, None, [], []),
    ("ＳＹＳＴＥＭ　Ｉ／Ｆ", "i/f", False, False, None, [[7, 10]], [6, 7, 8]),  # 全角は半角に正規化して照合
    ("(株)ABC", "株", False, False, [0, 0, 0, 1, 2, 3], [[1, 2]], [0]),       # 1つの輪郭が複数の文字に対応
    ("(株)ABC", "abc", False, False, [0, 0, 0, 1, 2, 3], [[3, 6]], [1, 2, 3]),
    ("EE1234", "", False, False, None, [], []),
]


def test_match_ranges_and_glyph_selection(tmp_path):
    """検索した文字だけの範囲（部分一致は全ての出現）が、描かれた文字（輪郭）の番号に対応づけられる。"""
    if NODE is None:
        pytest.skip("node が見つからない（照合の JS は Node でしか検証できない）")
    js = dxf_preview._SEARCH_JS
    block = js[js.index(BEGIN): js.index(END) + len(END)]
    (tmp_path / "block.js").write_text(block, encoding="utf-8")
    (tmp_path / "cases.json").write_text(json.dumps(
        [{"text": t, "query": q, "cs": cs, "exact": ex, "g": g} for t, q, cs, ex, g, _r, _s in RANGE_CASES],
        ensure_ascii=False), encoding="utf-8")
    (tmp_path / "run.js").write_text(_RANGES_RUNNER, encoding="utf-8")
    proc = subprocess.run([NODE, str(tmp_path / "run.js"), str(tmp_path / "block.js"), str(tmp_path / "cases.json")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)
    for (text, query, *_rest, ranges, glyphs), got in zip(RANGE_CASES, results):
        assert got["ranges"] == ranges, (text, query)
        assert got["glyphs"] == glyphs, (text, query)


def test_split_glyphs_splits_only_at_absolute_moves(tmp_path):
    """描かれた path の d は、glyph の先頭だけが絶対座標の M（中の別の輪郭は相対の m）なので、M で glyph に分けられる。"""
    if NODE is None:
        pytest.skip("node が見つからない（照合の JS は Node でしか検証できない）")
    js = dxf_preview._SEARCH_JS
    block = js[js.index(BEGIN): js.index(END) + len(END)]
    (tmp_path / "block.js").write_text(block, encoding="utf-8")
    runner = (
        "const vm=require('vm'),fs=require('fs');const c={String,Object};vm.createContext(c);"
        "vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),c);"
        "console.log(JSON.stringify(c.splitGlyphs('M10,20 l1,1 l-1,0 Z m3,3 l1,1 Z M30,40 l1,1 Z')));")
    (tmp_path / "run.js").write_text(runner, encoding="utf-8")
    proc = subprocess.run([NODE, str(tmp_path / "run.js"), str(tmp_path / "block.js")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == ["M10,20 l1,1 l-1,0 Z m3,3 l1,1 Z ", "M30,40 l1,1 Z"]


def test_search_js_block_markers_are_unique_and_zoom_markers_untouched():
    """Search の目印は1回ずつ。ズーム感度の目印（`// zoom-sens:`）は Search の JS に混ぜない。"""
    js = dxf_preview._SEARCH_JS
    assert js.count(BEGIN) == 1 and js.count(END) == 1
    assert "zoom-sens" not in js
    assert dxf_preview._VIEWER_JS.count("// zoom-sens:begin") == 1
