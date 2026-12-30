"""
このテストが守るもの: viewer の書き込みの層（view/assets/review_markup.js・review_host.js と view/review_viewer.py）。

- 形の計算（`// review-geom:begin`〜`end`）: 雲形・矢印・小さすぎる図形の扱い。矢印は DXF への書き出し（review_markup.py）と同じ形
- ホスト部品: 図面の準備ができたら書き込みを渡す。操作のたびに Streamlit へ渡す。ページ内に下書きを持ち、
  同じ図面の部品が作り直されても消えない（用紙／モデルの切替で書き込みが消えないのはこのため）
- viewer の HTML への差し込み（左パネルの先頭と viewer の JS の前）

Node の vm で実行する（ブラウザ不要）。`node` が無いと skip。
"""

import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ezdxf
import pytest

from model import review_markup as rm
from model.dxf_preview import build_viewer_html, render_layers_svg
from view import review_viewer

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node が無いので JS を実行できない")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _node(tmp_path, script):
    path = tmp_path / "run.js"
    path.write_text(script, encoding="utf-8")
    done = subprocess.run([NODE, str(path)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _geom_block():
    source = review_viewer._read_asset("review_markup.js")
    return source[source.index("// review-geom:begin"):source.index("// review-geom:end")]


@needs_node
def test_shapes_and_the_minimum_size(tmp_path):
    out = _node(tmp_path, _geom_block() + """
const box = reviewBox([[30, 40], [10, 20]]);
const cloud = reviewCloudPath(box);
console.log(JSON.stringify({
  box, arcs: (cloud.match(/A/g) || []).length, starts: cloud.slice(0, 6),
  arrow: reviewArrowPoints([0, 0], [100, 0], 10),
  drawable: [
    reviewDrawable({type: 'rect', pts: [[0, 0], [10, 10]]}, 3),
    reviewDrawable({type: 'rect', pts: [[0, 0], [10, 1]]}, 3),
    reviewDrawable({type: 'arrow', pts: [[0, 0], [2, 1]]}, 3),
    reviewDrawable({type: 'arrow', pts: [[0, 0], [20, 0]]}, 3),
    reviewDrawable({type: 'pen', pts: [[0, 0], [1, 0]]}, 3),
    reviewDrawable({type: 'pen', pts: [[0, 0], [10, 0]]}, 3),
    reviewDrawable({type: 'text', text: '  '}, 3),
    reviewDrawable({type: 'text', text: 'A'}, 3),
  ]}));
""")
    assert out["box"] == {"x": 10, "y": 20, "w": 20, "h": 20}
    assert out["starts"] == "M10 20" and out["arcs"] == 4 * 14
    assert out["drawable"] == [True, False, False, True, False, True, False, True]


@needs_node
def test_double_press_on_the_same_item(tmp_path):
    """文字を直す2回押しの判定（掴むと図形を描き直すので、ブラウザの dblclick は使えない）。"""
    out = _node(tmp_path, _geom_block() + """
const first = { id: 'a', time: 1000, x: 10, y: 10 };
console.log(JSON.stringify([
  reviewIsDoublePress(null, first),
  reviewIsDoublePress(first, { id: 'a', time: 1300, x: 12, y: 11 }),
  reviewIsDoublePress(first, { id: 'b', time: 1300, x: 10, y: 10 }),
  reviewIsDoublePress(first, { id: 'a', time: 1600, x: 10, y: 10 }),
  reviewIsDoublePress(first, { id: 'a', time: 1300, x: 30, y: 10 }),
]));
""")
    assert out == [False, True, False, False, False]


@needs_node
def test_focus_view_returns_to_the_scale_of_writing(tmp_path):
    """一覧から移ると、書いた時の拡大率に戻る。全体表示で書いたものは2倍、長い文字は先頭が見える。"""
    out = _node(tmp_path, _geom_block() + """
const full = [0, 0, 1000000, 700000], W = 1070, H = 720;
const pFull = Math.min(W / full[2], H / full[3]);
const run = (zoom, wpx, hpx, isText) => {
  const unit = 1 / (pFull * zoom), size = 14 * unit, bbox = [300000, 200000, wpx * unit, hpx * unit];
  const v = reviewFocusView(bbox, size, isText, W, H, full);
  const p = Math.min(W / v[2], H / v[3]);
  return { zoom: p / pFull, textPx: size * p, widthPx: bbox[2] * p, ratio: v[2] / v[3],
    center: [v[0] + v[2] / 2 - (bbox[0] + bbox[2] / 2), v[1] + v[3] / 2 - (bbox[1] + bbox[3] / 2)],
    headPx: (bbox[0] - (v[0] + v[2] / 2 - W / 2 / p)) * p };
};
console.log(JSON.stringify({
  zoomed: run(10, 200, 14, true), atFull: run(1, 14, 14, true), longText: run(10, 1700, 14, true),
  bigCloud: run(1, 900, 600, false), tiny: run(5000, 20, 20, false) }));
""")
    zoomed, at_full, long_text = out["zoomed"], out["atFull"], out["longText"]
    assert (zoomed["zoom"], zoomed["textPx"]) == pytest.approx((10, 14))
    assert zoomed["center"] == pytest.approx([0, 0], abs=1e-6) and zoomed["ratio"] == pytest.approx(1000 / 700)
    assert (at_full["zoom"], at_full["textPx"]) == pytest.approx((2, 28))
    assert long_text["textPx"] == pytest.approx(14) and long_text["widthPx"] > 1070
    assert long_text["headPx"] == pytest.approx(1070 * 0.05)
    assert out["bigCloud"]["zoom"] == pytest.approx(1)  # 全体表示より引かない
    assert out["tiny"]["zoom"] <= 2000 * 1.0001 * (1070 / 1000000) / min(1070 / 1000000, 720 / 700000)


@needs_node
def test_text_is_drawn_small_and_scaled_up(tmp_path):
    """ブラウザは文字の大きさを 10000 で打ち切るので、大きさ100で描いて拡大する（座標が数十万の図面で文字が小さくなった不具合）。"""
    out = _node(tmp_path, _geom_block() + """
const a = { type: 'text', size: 16470, pts: [[1000, 2000]] };
console.log(JSON.stringify({ t: reviewTextLayout(a), b: reviewTextBounds(a, { x: -10, y: 0, width: 500, height: 100 }) }));
""")
    layout, k = out["t"], 16470 * 1.2 / 100
    assert layout["scale"] == pytest.approx(k) and layout["scale"] * 100 == pytest.approx(16470 * 1.2)
    assert layout["baseline"] * k == pytest.approx(16470) and layout["step"] * k == pytest.approx(16470 * 1.67)
    assert out["b"] == pytest.approx([1000 - 10 * k, 2000, 500 * k, 100 * k])
    source = review_viewer._read_asset("review_markup.js")
    assert "'font-size': 100," in source and "'font-size': a.size" not in source


@needs_node
def test_info_keeps_three_lines_so_the_buttons_do_not_move(tmp_path):
    """選んでいなくても作成・修正・対応済みの3行を出す（行数が変わると「前」「次」の位置がずれる）。"""
    out = _node(tmp_path, _geom_block() + """
console.log(JSON.stringify([reviewInfoLines(null),
  reviewInfoLines({ author: 'A', created: 't1', status: 'open' }),
  reviewInfoLines({ author: '', created: 't1', editor: 'B', edited: 't2', status: 'done', status_by: 'C', status_at: 't3' })]));
""")
    assert out[0] == ["作成: ", "修正: ", "対応済み: "]
    assert out[1] == ["作成: A t1", "修正: ", "対応済み: "]
    assert out[2] == ["作成: （名前なし） t1", "修正: B t2", "対応済み: C t3"]


def test_text_box_is_measured_independently_of_the_screen_scale():
    """Chrome は SVG の文字を画面に出る大きさのフォントで組むので、縮尺をかける前に枠を測ると、Windows では字面の何倍もの
    背景になって図面を隠した。geometricPrecision を指定した文字は、画面の大きさに関係なく組まれる。"""
    assert "#review .rv-textbox text{text-rendering:geometricPrecision}" in review_viewer._read_asset("review_markup.css")
    assert "'class': 'rv-textbox'" in review_viewer._read_asset("review_markup.js")


@needs_node
def test_shown_size_follows_the_display_choice(tmp_path):
    """「常に読める大きさ」はどの拡大率でも画面で14px、「設定の大きさ」は拡大率によらず設定のまま。"""
    out = _node(tmp_path, _geom_block() + """
console.log(JSON.stringify([reviewShownSize(5, 'view', 7), reviewShownSize(5, 'full', 7),
  reviewShownSize(500, 'full', 0.5), reviewShownSize(5, 'full', 0)]));
""")
    assert out == [5, 98, 7, 5]


@needs_node
def test_badge_points_list_labels_and_steps(tmp_path):
    out = _node(tmp_path, _geom_block() + """
const ids = ['a', 'b', 'c'];
console.log(JSON.stringify({
  anchors: [reviewBadgeAnchor({type: 'rect', pts: [[30, 40], [10, 20]]}), reviewBadgeAnchor({type: 'arrow', pts: [[5, 6], [50, 60]]}),
            reviewBadgeAnchor({type: 'text', size: 10, pts: [[100, 200]]})],
  labels: [reviewListLabel({type: 'cloud'}), reviewListLabel({type: 'text', text: '1行目\\n2行目'}),
           reviewListLabel({type: 'text', text: 'あ'.repeat(40)}).length],
  steps: [reviewStep(ids, null, 1), reviewStep(ids, null, -1), reviewStep(ids, 'c', 1), reviewStep(ids, 'a', -1),
          reviewStep(ids, 'a', 1), reviewStep([], 'a', 1)] }));
""")
    assert out["anchors"] == [{"x": 10, "y": 20, "dx": 0}, {"x": 5, "y": 6, "dx": 0}, {"x": 100, "y": 205, "dx": -14}]
    assert out["labels"] == ["雲", "1行目", 31]
    assert out["steps"] == ["a", "c", "a", "c", "b", None]


@needs_node
def test_arrow_drawn_on_screen_has_the_same_shape_as_in_dxf(tmp_path):
    """画面の矢じり（SVG の y は下向き）と、DXF に書く矢じりが同じ位置になる（左右対称なので点の集合で比べる）。"""
    screen = _node(tmp_path, _geom_block() + "console.log(JSON.stringify(reviewArrowPoints([10, -20], [90, -50], 12)));")
    doc = ezdxf.new("R2018")
    doc.layers.add(rm.REVIEW_LAYER)
    item = {"type": "arrow", "pts": [[10, 20], [90, 50]], "size": 12.0, "color": "red"}
    entity = rm._add_entity(doc.modelspace(), item)
    dxf = sorted((round(x, 6), round(y, 6)) for x, y in entity.get_points("xy"))
    assert sorted((round(x, 6), round(-y, 6)) for x, y in screen) == dxf


_HOST_HARNESS = """
const vm = require('vm'), fs = require('fs');
const source = fs.readFileSync(HOST, 'utf8').replace('export default function', 'function component');
const listeners = [], window = {
  addEventListener: (t, f) => { if (listeners.indexOf(f) < 0) listeners.push(f); },  // 本物と同じく二重登録しない
  removeEventListener: (t, f) => { const i = listeners.indexOf(f); if (i >= 0) listeners.splice(i, 1); }};
function makeElement() {
  const frame = { attrs: {}, style: {}, posted: [], setAttribute(k, v) { this.attrs[k] = v; }, srcdocCount: 0,
    contentWindow: { postMessage: (m) => frame.posted.push(m) },
    set srcdoc(v) { this.srcdocCount += 1; this._src = v; }, get srcdoc() { return this._src; } };
  return frame;
}
const frames = [];
const document = { createElement: () => { const f = makeElement(); frames.push(f); return f; } };
const context = { window, document, Date, console };
vm.createContext(context);
vm.runInContext(source + '\\nthis.component = component;', context);
const sent = [];
const host = () => ({ appendChild() {} });
const element = () => ({ querySelector: () => host() });
function mount(parentElement, data) {
  return context.component({ data, parentElement, setStateValue: (n, v) => sent.push([n, v]) });
}
const emit = (frame, message) => listeners.slice().forEach((f) => f({ source: frame.contentWindow, data: message }));
"""


@needs_node
def test_host_keeps_drafts_across_remounts_and_reports_every_operation(tmp_path):
    host_path = os.path.join(_ROOT, "view", "assets", "review_host.js")
    out = _node(tmp_path, f"const HOST = {json.dumps(host_path)};\n" + _HOST_HARNESS + """
const data = (key) => ({ key, html: '<html>' + key, init: [{id: 'init'}], height: 720, defaultName: 'me' });
const first = element();
const cleanup = mount(first, data('k1'));
emit(frames[0], { rdpiReview: 'ready' });
emit(frames[0], { rdpiReview: 'items', items: [{id: 'a'}], name: 'N' });
mount(first, data('k1'));                                   // 再実行: iframe は作り直さない
const reloads = frames[0].srcdocCount;
cleanup();
const listenersAfterCleanup = listeners.length;
const second = element();
mount(second, data('k1'));                                  // 部品が作り直されても下書きが戻る
emit(frames[1], { rdpiReview: 'ready' });
const third = element();
mount(third, data('k2'));                                   // 別の図面は別の下書き
emit(frames[2], { rdpiReview: 'ready' });
listeners.slice().forEach((f) => f({ source: {}, data: { rdpiReview: 'items', items: [], name: '' } }));  // 他所からは無視
console.log(JSON.stringify({
  load1: frames[0].posted[0], reloads, listenersAfterCleanup, state: sent[0][0], items: sent[0][1].items,
  name: sent[0][1].name, sentCount: sent.length, load2: frames[1].posted[0], load3: frames[2].posted[0],
  height: frames[0].style.height, allow: frames[0].attrs.allow }));
""")
    assert out["load1"] == {"rdpiReview": "load", "items": [{"id": "init"}], "defaultName": "me"}
    assert out["reloads"] == 1 and out["listenersAfterCleanup"] == 0
    assert (out["state"], out["items"], out["name"], out["sentCount"]) == ("review", [{"id": "a"}], "N", 1)
    assert out["load2"]["items"] == [{"id": "a"}]
    assert out["load3"]["items"] == [{"id": "init"}]
    assert out["height"] == "720px" and out["allow"] == "fullscreen"


@pytest.mark.parametrize("status_controls", [False, True])
def test_review_parts_are_inserted_into_the_viewer(status_controls):
    """左パネルの先頭に「書き込み」欄、viewer の JS の前に書き込みの JS。状態の切り替えは指定したときだけ。"""
    doc = ezdxf.new("R2018")
    doc.layers.add("ADDED")
    doc.modelspace().add_line((0, 0), (10, 10), dxfattribs={"layer": "ADDED"})
    import io
    buf = io.StringIO()
    doc.write(buf)
    result = render_layers_svg(buf.getvalue().encode("utf-8"))
    extra, side = review_viewer.review_html_parts(status_controls)
    html = build_viewer_html(result, extra_html=extra, side_top_html=side)
    assert html.index('id="rv-panel"') < html.index("<h4>表示プリセット</h4>")
    assert html.index("review-geom:begin") < html.index("zoom-sens:begin")
    assert ('data-rv-status disabled' in html) is status_controls
    assert all(f'data-rv-color="{color}"' in side for color in rm.COLORS)
    assert all(f'data-rv-tool="{tool}"' in side for tool in ("move",) + rm.TYPES)
