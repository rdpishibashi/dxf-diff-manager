(function(){
// review-geom:begin  書き込みの形の計算。テストがこの範囲を Node で実行する
function reviewBox(pts) {
  var a = pts[0], b = pts[1] || pts[0];
  return { x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]), w: Math.abs(b[0] - a[0]), h: Math.abs(b[1] - a[1]) };
}
// 雲形の path。長辺の 1/14 ごとに外側へふくらむ円弧を並べる（DXF 側の revcloud と同じ分割）
function reviewCloudPath(b) {
  var r = Math.max(b.w, b.h) / 14 || 1, x0 = b.x, y0 = b.y, x1 = b.x + b.w, y1 = b.y + b.h;
  var d = 'M' + x0 + ' ' + y0;
  [[x0, y0, x1, y0], [x1, y0, x1, y1], [x1, y1, x0, y1], [x0, y1, x0, y0]].forEach(function (s) {
    var len = Math.hypot(s[2] - s[0], s[3] - s[1]), n = Math.max(1, Math.round(len / r)), a = len / n * 0.55;
    for (var i = 1; i <= n; i++)
      d += 'A' + a + ' ' + a + ' 0 0 1 ' + (s[0] + (s[2] - s[0]) * i / n) + ' ' + (s[1] + (s[3] - s[1]) * i / n);
  });
  return d;
}
// 矢印（tail → tip）の折れ線。review_markup.py の書き出しと同じ形
function reviewArrowPoints(tail, tip, size) {
  var dx = tail[0] - tip[0], dy = tail[1] - tip[1], len = Math.hypot(dx, dy) || 1;
  var ux = dx / len * size, uy = dy / len * size;
  return [tail, tip, [tip[0] + ux - uy * 0.35, tip[1] + uy + ux * 0.35], tip,
          [tip[0] + ux + uy * 0.35, tip[1] + uy - ux * 0.35]];
}
// 画面に残すほどの大きさがあるか（minSize は SVG 座標）
function reviewDrawable(a, minSize) {
  if (a.type === 'text') return !!String(a.text || '').trim();
  if (a.pts.length < 2) return false;
  if (a.type === 'pen') {
    var xs = a.pts.map(function (p) { return p[0]; }), ys = a.pts.map(function (p) { return p[1]; });
    return Math.max.apply(null, xs) - Math.min.apply(null, xs) >= minSize ||
           Math.max.apply(null, ys) - Math.min.apply(null, ys) >= minSize;
  }
  var b = reviewBox(a.pts);
  if (a.type === 'arrow') return Math.hypot(b.w, b.h) >= minSize;
  return b.w >= minSize && b.h >= minSize;
}
// 同じ書き込みを続けて2回押したか（press は { id, time, x, y }。x・y は画面の px）
function reviewIsDoublePress(prev, press) {
  return !!prev && prev.id === press.id && press.time - prev.time < 500 && Math.hypot(press.x - prev.x, press.y - prev.y) < 6;
}
// 一覧から移るときの表示範囲 [x, y, w, h]。書いた時の拡大率（14px / size）に戻して中央に出す。
// bbox は [x, y, w, h]、full は全体表示の viewBox。返す比は full と同じ（その後のホイール操作のため）。
function reviewFocusView(bbox, size, isText, stageW, stageH, full) {
  var pFull = Math.min(stageW / full[2], stageH / full[3]);
  var fit = Math.min(bbox[2] > 0 ? 0.8 * stageW / bbox[2] : Infinity, bbox[3] > 0 ? 0.8 * stageH / bbox[3] : Infinity);
  var p = Math.min(Math.max(14 / size, pFull * 2), fit);  // 全体表示で書いたものも2倍には寄る。画面の8割に収める
  if (isText) p = Math.max(p, 14 / size);                 // 文字は読める大きさを優先する
  p = Math.max(p, pFull);                                 // 全体表示より引かない
  var ratio = full[2] / full[3];
  var w = Math.max(Math.min(stageW, stageH * ratio) / p, full[2] / 2000), h = w / ratio;  // viewer の拡大の上限
  var cx = bbox[0] + bbox[2] / 2, cy = bbox[1] + bbox[3] / 2;
  if (bbox[2] * p > stageW) cx = bbox[0] + (stageW / 2 - stageW * 0.05) / p;  // 収まらないときは先頭が見える位置
  if (bbox[3] * p > stageH) cy = bbox[1] + (stageH / 2 - stageH * 0.05) / p;
  return [cx - w / 2, cy - h / 2, w, h];
}
// 番号を置く点（x・y は SVG 座標、dx は画面の px）
function reviewBadgeAnchor(a) {
  if (a.type === 'text') return { x: a.pts[0][0], y: a.pts[0][1] + a.size / 2, dx: -14 };
  if (a.type === 'arrow' || a.type === 'pen') return { x: a.pts[0][0], y: a.pts[0][1], dx: 0 };
  var b = reviewBox(a.pts);
  return { x: b.x, y: b.y, dx: 0 };
}
// 一覧の見出し。文字は1行目、図形は種類の名前
function reviewListLabel(a) {
  var names = { rect: '四角', cloud: '雲', ellipse: '丸', arrow: '矢印', pen: 'ペン' };
  if (a.type !== 'text') return names[a.type] || a.type;
  var line = String(a.text || '').split('\n')[0];
  return line.length > 30 ? line.slice(0, 30) + '…' : line;
}
// 「前」(-1)「次」(1) で移る先。端は反対側へ回る。今の選択が一覧に無ければ、次は最初・前は最後
function reviewStep(ids, current, direction) {
  if (!ids.length) return null;
  var i = ids.indexOf(current);
  if (i < 0) return direction > 0 ? ids[0] : ids[ids.length - 1];
  return ids[(i + direction + ids.length) % ids.length];
}
// 文字の描き方。ブラウザは文字の大きさを 10000 で打ち切る（図面の座標は数十万になる）ので、大きさ100で描いて拡大する
function reviewTextLayout(a) {
  var k = a.size * 1.2 / 100;
  return { scale: k, x: a.pts[0][0], y: a.pts[0][1], baseline: a.size / k, step: a.size * 1.67 / k, pad: a.size * 0.2 / k };
}
// 大きさ100で描いた枠 {x, y, width, height} を、図面の座標の [x, y, w, h] にする
function reviewTextBounds(a, local) {
  var t = reviewTextLayout(a);
  return [t.x + local.x * t.scale, t.y + local.y * t.scale, local.width * t.scale, local.height * t.scale];
}
// 選んだ書き込みの情報。何も選んでいなくても同じ3行にする（行数が変わると、下の「前」「次」の位置がずれる）
function reviewInfoLines(a) {
  function who(name, at) { return (name || '（名前なし）') + ' ' + (at || ''); }
  return ['作成: ' + (a ? who(a.author, a.created) : ''),
    '修正: ' + (a && a.edited ? who(a.editor, a.edited) : ''),
    '対応済み: ' + (a && a.status === 'done' ? who(a.status_by, a.status_at) : '')];
}
// 画面に出す文字の大きさ。full（常に読める大きさ）は、どの拡大率でも画面で約14px。view は書き込みに設定した大きさ
function reviewShownSize(size, mode, unitsPerPx) { return mode === 'full' && unitsPerPx ? 14 * unitsPerPx : size; }
// review-geom:end

  var panel = document.getElementById('rv-panel');
  if (!panel) return;
  var svg = document.getElementById('cv'), stage = document.getElementById('stage');
  var NS = 'http://www.w3.org/2000/svg';
  var COLORS = JSON.parse(panel.getAttribute('data-colors'));
  var STATUS = panel.getAttribute('data-status') === '1';
  var POPUP = window.name.indexOf('dxfPreviewPopup') === 0;
  var toggle = document.querySelector('[data-rv-toggle]'), wrap = document.getElementById('wrap');
  var listBox = panel.querySelector('[data-rv-list]');
  var NAME_KEY = 'dxfReviewName', PANEL_KEY = 'dxfReviewPanel', SIZE_KEY = 'dxfReviewTextSize';
  var FULL = svg.getAttribute('viewBox').split(' ').map(Number);  // 起動時（全体表示）の範囲
  var on = false, lastBadgeScale = 0;
  var items = [], history = [], tool = 'move', color = 'red', selected = null, drag = null, editor = null, hideDone = false;
  var lastPress = null, blankPress = null;
  var nameInput = panel.querySelector('[data-rv-name]');
  var layer = document.createElementNS(NS, 'g');
  layer.id = 'review';
  svg.appendChild(layer);
  // 右パネルは #stage の外に置く（#stage の中だと、書き込みの pointer の受け口と競合する）。#wrap の中なので全画面でも出る
  wrap.appendChild(panel);

  function stored(key) { try { return localStorage.getItem(key); } catch (err) { return null; } }
  function store(key, value) { try { localStorage.setItem(key, value); } catch (err) {} }
  var sizeMode = stored(SIZE_KEY) === 'full' ? 'full' : 'view';  // 文字の見せ方（書き込みの大きさは変えない）

  function el(tag, attrs) {
    var e = document.createElementNS(NS, tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }
  function join(points) { return points.map(function (p) { return p[0] + ',' + p[1]; }).join(' '); }
  function shape(a) {
    var b;
    if (a.type === 'rect') { b = reviewBox(a.pts); return el('rect', { x: b.x, y: b.y, width: b.w, height: b.h }); }
    if (a.type === 'cloud') return el('path', { d: reviewCloudPath(reviewBox(a.pts)) });
    if (a.type === 'ellipse') {
      b = reviewBox(a.pts);
      return el('ellipse', { cx: b.x + b.w / 2, cy: b.y + b.h / 2, rx: b.w / 2, ry: b.h / 2 });
    }
    if (a.type === 'arrow') return el('polyline', { points: join(reviewArrowPoints(a.pts[0], a.pts[1] || a.pts[0], a.size)) });
    return el('polyline', { points: join(a.pts) });
  }
  function textElement(a) {
    var at = reviewTextLayout(a), t = el('text', { x: 0, y: at.baseline, 'font-size': 100, fill: COLORS[a.color] });
    String(a.text).split('\n').forEach(function (line, i) {
      var span = el('tspan', { x: 0, dy: i ? at.step : 0 });
      span.textContent = line || ' ';
      t.appendChild(span);
    });
    return t;
  }
  function find(id) { for (var i = 0; i < items.length; i++) if (items[i].id === id) return items[i]; return null; }
  function badgeTransform(badge, scale) {
    badge.setAttribute('transform', 'translate(' + badge.getAttribute('data-x') + ' ' + badge.getAttribute('data-y') + ') scale(' + scale + ')');
  }
  // 番号の丸印（画面では常に同じ大きさ。拡大率が変わったら scale だけを直す）
  function addBadge(g, a, number) {
    var at = reviewBadgeAnchor(a), badge = el('g', { 'class': 'rv-badge', 'data-x': at.x, 'data-y': at.y });
    badge.appendChild(el('circle', { cx: at.dx, cy: 0, r: 9, fill: '#000', stroke: COLORS[a.color], 'stroke-width': 1.5 }));
    var label = el('text', { x: at.dx, y: 4, 'text-anchor': 'middle', 'font-size': 11, fill: COLORS[a.color] });
    label.textContent = number;
    badge.appendChild(label);
    badgeTransform(badge, lastBadgeScale);
    g.appendChild(badge);
  }
  function shownText(a) { return { type: 'text', pts: a.pts, color: a.color, size: reviewShownSize(a.size, sizeMode, lastBadgeScale) }; }
  function placeText(g, a) {
    var shown = shownText(a), at = reviewTextLayout(shown), badge = g.querySelector('.rv-badge');
    g.querySelector('.rv-textbox').setAttribute('transform', 'translate(' + at.x + ' ' + at.y + ') scale(' + at.scale + ')');
    if (badge) badge.setAttribute('data-y', reviewBadgeAnchor(shown).y);
  }
  function updateBadges() {
    var matrix = svg.getScreenCTM();
    if (!matrix || !matrix.a) return;
    var scale = 1 / matrix.a;
    if (scale === lastBadgeScale) return;
    lastBadgeScale = scale;
    layer.querySelectorAll('.rv-item').forEach(function (g) {
      var a = find(g.getAttribute('data-id'));
      if (a && a.type === 'text') placeText(g, a);
    });
    layer.querySelectorAll('.rv-badge').forEach(function (badge) { badgeTransform(badge, scale); });
  }
  function addItem(a, number) {
    var g = el('g', { 'class': 'rv-item' + (a.status === 'done' ? ' rv-done' : '') + (a.id === selected ? ' rv-sel' : '') });
    g.setAttribute('data-id', a.id);
    layer.appendChild(g);
    if (a.type === 'text') {
      var at = reviewTextLayout(a), t = textElement(a);
      var holder = el('g', { 'class': 'rv-textbox' });
      holder.appendChild(t);
      g.appendChild(holder);
      try {
        var box = t.getBBox();
        holder.insertBefore(el('rect', { x: box.x - at.pad, y: box.y - at.pad, width: box.width + at.pad * 2,
          height: box.height + at.pad * 2, 'class': 'rv-bg' }), t);
      } catch (err) {}
      if (number) addBadge(g, a, number);
      placeText(g, a);
      var badge = g.querySelector('.rv-badge');
      if (badge) badgeTransform(badge, lastBadgeScale);
      return;
    }
    var hit = shape(a), line = shape(a);
    hit.setAttribute('class', 'rv-hit');
    line.setAttribute('class', 'rv-line');
    line.setAttribute('stroke', COLORS[a.color]);
    g.appendChild(hit);
    g.appendChild(line);
    if (number) addBadge(g, a, number);
  }
  function hidden(a) { return hideDone && a.status === 'done'; }
  function draw() {
    while (layer.firstChild) layer.removeChild(layer.firstChild);
    var matrix = svg.getScreenCTM();
    if (matrix && matrix.a) lastBadgeScale = 1 / matrix.a;
    // 番号は一覧の順（隠しても詰めない）。書き込みを ON にしている間と、別ウィンドウで出す
    items.forEach(function (a, index) { if (!hidden(a)) addItem(a, on || POPUP ? index + 1 : 0); });
    if (drag && drag.draft && drag.draft.pts.length > 1) addItem(drag.draft);
    window.__reviewItems = items;
    refresh();
  }

  new MutationObserver(updateBadges).observe(svg, { attributes: true, attributeFilter: ['viewBox'] });
  if (window.ResizeObserver) new ResizeObserver(updateBadges).observe(stage);

  if (POPUP) {  // 別ウィンドウは閲覧専用。開いた時点の書き込みを写す
    try { items = JSON.parse(JSON.stringify(window.opener.__reviewItems || [])); } catch (err) {}
    panel.style.display = 'none';
    toggle.style.display = 'none';
    function refresh() {}
    draw();
    return;
  }

  function renderList() {
    var ids = visibleIds();
    listBox.textContent = '';
    items.forEach(function (a, index) {
      if (hidden(a)) return;
      var row = document.createElement('div');
      row.className = 'rv-row' + (a.id === selected ? ' rv-sel' : '') + (a.status === 'done' ? ' rv-done' : '');
      row.setAttribute('data-id', a.id);
      var num = document.createElement('span');
      num.className = 'rv-num';
      num.style.borderColor = num.style.color = COLORS[a.color];
      num.textContent = index + 1;
      var label = document.createElement('span');
      label.className = 'rv-label';
      label.textContent = reviewListLabel(a);
      var who = document.createElement('span');
      who.className = 'rv-who';
      who.textContent = (a.author || '') + (a.status === 'done' ? ' 対応済み' : '');
      row.appendChild(num);
      row.appendChild(label);
      row.appendChild(who);
      row.addEventListener('click', function () { focusItem(a.id); });
      listBox.appendChild(row);
    });
    if (!ids.length) {
      var empty = document.createElement('div');
      empty.className = 'rv-empty';
      empty.textContent = '書き込みはありません';
      listBox.appendChild(empty);
    }
    panel.querySelector('[data-rv-prev]').disabled = panel.querySelector('[data-rv-next]').disabled = !ids.length;
    var current = listBox.querySelector('.rv-row.rv-sel');  // scrollIntoView は親の画面まで動かすので使わない
    if (current) {
      var top = current.offsetTop - listBox.offsetTop;
      if (top < listBox.scrollTop) listBox.scrollTop = top;
      else if (top + current.offsetHeight > listBox.scrollTop + listBox.clientHeight)
        listBox.scrollTop = top + current.offsetHeight - listBox.clientHeight;
    }
  }
  function visibleIds() { return items.filter(function (a) { return !hidden(a); }).map(function (a) { return a.id; }); }
  // 一覧の行・前／次: 選んで、その場所へ拡大する
  function focusItem(id) {
    var a = find(id);
    if (!a) return;
    if (editor) editor.el.blur();
    selected = id;
    tool = 'move';
    draw();
    var shape = layer.querySelector('.rv-item.rv-sel .rv-line, .rv-item.rv-sel .rv-bg');
    if (!shape) return;
    var box = shape.getBBox(), view = svg.getBoundingClientRect();
    var bounds = a.type === 'text' ? reviewTextBounds(a, box) : [box.x, box.y, box.width, box.height];
    svg.dispatchEvent(new CustomEvent('dxfview',
      { detail: reviewFocusView(bounds, a.size, a.type === 'text', view.width, view.height, FULL) }));
  }
  function setOn(value) {
    on = value;
    if (!on) {
      if (editor) editor.el.blur();
      selected = null;
      tool = 'move';
      drag = null;
    }
    wrap.classList.toggle('rv-on', on);
    store(PANEL_KEY, on ? '1' : '0');
    draw();
  }

  function refresh() {
    toggle.textContent = '書き込み' + (items.length ? '（' + items.length + '件）' : '');
    toggle.classList.toggle('on', on);
    panel.querySelectorAll('[data-rv-tool]').forEach(function (b) {
      b.classList.toggle('on', b.getAttribute('data-rv-tool') === tool); });
    panel.querySelectorAll('[data-rv-color]').forEach(function (b) {
      b.classList.toggle('on', b.getAttribute('data-rv-color') === color); });
    svg.classList.toggle('rv-draw', tool !== 'move');
    var current = selected ? find(selected) : null;
    panel.querySelector('[data-rv-undo]').disabled = !history.length;
    panel.querySelector('[data-rv-delete]').disabled = !current;
    panel.querySelector('[data-rv-smaller]').disabled = panel.querySelector('[data-rv-larger]').disabled =
      !(current && current.type === 'text' && sizeMode === 'view');  // 常に読める大きさでは、押しても見た目が変わらない
    panel.querySelectorAll('[data-rv-size]').forEach(function (b) {
      b.classList.toggle('on', b.getAttribute('data-rv-size') === sizeMode); });
    renderList();
    var done = items.filter(function (a) { return a.status === 'done'; }).length;
    panel.querySelector('[data-rv-count]').textContent =
      '書き込み ' + items.length + ' 件' + (STATUS && done ? '（対応済み ' + done + ' 件）' : '');
    if (!STATUS) return;
    var statusButton = panel.querySelector('[data-rv-status]'), info = panel.querySelector('#rv-info');
    statusButton.disabled = !current;
    statusButton.textContent = current && current.status === 'done' ? '未対応に戻す' : '対応済みにする';
    info.textContent = reviewInfoLines(current).join('\n');
    info.title = current ? info.textContent : '';
  }

  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function nowText() {  // 画面の表示用（記録する日時は Python 側で付ける）
    var d = new Date();
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function userName() { return nameInput.value.trim(); }
  function send() { parent.postMessage({ rdpiReview: 'items', items: items, name: userName() }, '*'); }
  function snapshot() { return JSON.stringify(items); }
  function commit(before) {
    history.push(before);
    if (history.length > 200) history.shift();
    draw();
    send();
  }
  function markEdit(a) { if (!a.fresh) { a.editor = userName(); a.edited = nowText(); } }
  function addNew(a) {
    a.fresh = true; a.author = userName(); a.created = nowText();
    var before = snapshot();
    items.push(a);
    commit(before);
  }
  function newId() {
    return 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }
  function deleteSelected() {
    if (!selected) return;
    var before = snapshot();
    items = items.filter(function (a) { return a.id !== selected; });
    selected = null;
    commit(before);
  }
  function undo() {
    if (!history.length) return;
    items = JSON.parse(history.pop());
    selected = null;
    draw();
    send();
  }

  function point(e) {
    var p = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse());
    return [p.x, p.y];
  }
  function unitsPerPx() { return 1 / svg.getScreenCTM().a; }
  function itemAt(e) {
    var target = document.elementFromPoint(e.clientX, e.clientY);
    var g = target && target.closest ? target.closest('.rv-item') : null;
    return g ? find(g.getAttribute('data-id')) : null;
  }

  // 書き込みの操作は preventDefault するので、フォーカスは自分で外す（外さないと名前欄などに残り、
  // Delete や Ctrl/⌘+Z が図形ではなくその欄に効く）
  function releaseFocus() {
    var active = document.activeElement;
    if (active && active !== document.body && active.blur) active.blur();
  }

  function openEditor(clientX, clientY, p, item) {
    var box = stage.getBoundingClientRect(), input = document.createElement('textarea');
    input.className = 'rv-input';
    input.maxLength = 2000;
    input.placeholder = 'コメント（Ctrl/⌘+Enter で確定、Esc で取り消し）';
    input.value = item ? item.text : '';
    input.style.left = Math.max(0, Math.min(clientX - box.left, box.width - 270)) + 'px';
    input.style.top = Math.max(0, Math.min(clientY - box.top, box.height - 80)) + 'px';
    stage.appendChild(input);
    editor = { el: input, p: p, id: item ? item.id : null, color: color, cancel: false, size: 14 * unitsPerPx() };  // 書いた時の表示で約 14px の大きさを保存する
    input.addEventListener('blur', finishEditor);
    input.addEventListener('keydown', function (e) {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;  // 日本語入力の変換中
      if (e.key === 'Escape') { editor.cancel = true; input.blur(); }
      else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); input.blur(); }
    });
    input.focus();  // 開いた直後の入力を取りこぼさないよう、その場で移す
  }
  function finishEditor() {
    var done = editor;
    if (!done) return;
    editor = null;
    var value = done.el.value.replace(/\s+$/, '');
    done.el.remove();
    if (done.cancel || !value.trim()) return;
    if (done.id) {
      var item = find(done.id);
      if (!item || item.text === value) return;
      var before = snapshot();
      item.text = value;
      markEdit(item);
      commit(before);
    } else {
      addNew({ id: newId(), type: 'text', color: done.color, size: done.size, text: value, pts: [done.p], status: 'open' });
    }
  }

  // viewer の移動・全体表示より先に受ける（capture）。書き込みの操作だけ viewer に渡さない
  stage.addEventListener('pointerdown', function (e) {
    if (!on) return;
    if (editor) {
      if (e.target !== editor.el) { e.stopPropagation(); e.preventDefault(); editor.el.blur(); }
      return;
    }
    if (e.button !== 0) return;
    window.focus();
    var p = point(e);
    if (tool === 'move') {
      var hit = itemAt(e);
      if (!hit) {  // 図面の移動は viewer にまかせる。選択は、動かさずに押したときだけ外す（「次」の位置を保つ）
        blankPress = selected ? { x: e.clientX, y: e.clientY } : null;
        return;
      }
      e.stopPropagation();
      e.preventDefault();
      releaseFocus();
      selected = hit.id;
      // 掴むたびに描き直すので、ブラウザの dblclick は起きない。押した間隔で判定する
      var press = { id: hit.id, time: Date.now(), x: e.clientX, y: e.clientY };
      var again = reviewIsDoublePress(lastPress, press);
      lastPress = again ? null : press;
      if (again && hit.type === 'text') { draw(); openEditor(e.clientX, e.clientY, null, hit); return; }
      drag = { mode: 'move', id: hit.id, start: p, orig: JSON.parse(JSON.stringify(hit.pts)), before: snapshot(), moved: false };
      stage.setPointerCapture(e.pointerId);
      draw();
      return;
    }
    e.stopPropagation();
    e.preventDefault();
    releaseFocus();
    selected = null;
    if (tool === 'text') { openEditor(e.clientX, e.clientY, p, null); return; }
    drag = { mode: 'draw', draft: { id: newId(), type: tool, color: color, size: 14 * unitsPerPx(), text: '',
      pts: tool === 'pen' ? [p] : [p, p], status: 'open' } };
    stage.setPointerCapture(e.pointerId);
    draw();
  }, true);
  stage.addEventListener('pointermove', function (e) {
    if (!drag) return;
    e.stopPropagation();
    var p = point(e);
    if (drag.mode === 'move') {
      var item = find(drag.id), dx = p[0] - drag.start[0], dy = p[1] - drag.start[1];
      if (!item || (!drag.moved && Math.hypot(dx, dy) < 3 * unitsPerPx())) return;
      drag.moved = true;
      item.pts = drag.orig.map(function (v) { return [v[0] + dx, v[1] + dy]; });
    } else if (drag.draft.type === 'pen') {
      var last = drag.draft.pts[drag.draft.pts.length - 1];
      if (Math.hypot(p[0] - last[0], p[1] - last[1]) >= unitsPerPx()) drag.draft.pts.push(p);
    } else {
      drag.draft.pts[1] = p;
    }
    draw();
  }, true);
  stage.addEventListener('pointerup', function (e) {
    if (blankPress) {
      var clicked = Math.hypot(e.clientX - blankPress.x, e.clientY - blankPress.y) < 4;
      blankPress = null;
      if (clicked) { selected = null; draw(); }
    }
    if (!drag) return;
    e.stopPropagation();
    var finished = drag;
    drag = null;
    if (finished.mode === 'move') {
      var item = find(finished.id);
      if (finished.moved && item) { markEdit(item); commit(finished.before); } else draw();
    } else if (reviewDrawable(finished.draft, 3 * unitsPerPx())) {
      addNew(finished.draft);
    } else {
      draw();
    }
  }, true);
  stage.addEventListener('pointercancel', function () { drag = null; blankPress = null; draw(); }, true);
  stage.addEventListener('dblclick', function (e) {
    if (!on) return;
    if (tool === 'move' && !itemAt(e)) return;  // 図面の上は viewer の「全体表示」
    e.stopPropagation();
  }, true);

  document.addEventListener('keydown', function (e) {
    if (!on || editor) return;
    var tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === 'z') { e.preventDefault(); undo(); }
    else if ((e.key === 'Delete' || e.key === 'Backspace') && selected) { e.preventDefault(); deleteSelected(); }
    else if (e.key === 'Escape') { selected = null; tool = 'move'; draw(); }
  });

  panel.querySelectorAll('[data-rv-tool]').forEach(function (b) {
    b.addEventListener('click', function () { tool = b.getAttribute('data-rv-tool'); if (tool !== 'move') selected = null; draw(); }); });
  panel.querySelectorAll('[data-rv-color]').forEach(function (b) {
    b.addEventListener('click', function () {
      color = b.getAttribute('data-rv-color');
      var item = selected ? find(selected) : null;
      if (item && item.color !== color) {
        var before = snapshot();
        item.color = color;
        markEdit(item);
        commit(before);
      } else draw();
    }); });
  toggle.addEventListener('click', function () { setOn(!on); });
  panel.querySelector('[data-rv-close]').addEventListener('click', function () { setOn(false); });
  [['[data-rv-prev]', -1], ['[data-rv-next]', 1]].forEach(function (pair) {
    panel.querySelector(pair[0]).addEventListener('click', function () {
      var id = reviewStep(visibleIds(), selected, pair[1]);
      if (id) focusItem(id);
    }); });
  [['[data-rv-smaller]', 1 / 1.5], ['[data-rv-larger]', 1.5]].forEach(function (pair) {
    panel.querySelector(pair[0]).addEventListener('click', function () {
      var item = selected ? find(selected) : null;
      if (!item || item.type !== 'text') return;
      var before = snapshot();
      item.size *= pair[1];
      markEdit(item);
      commit(before);
    }); });
  // 文字の見せ方の切り替え（全部の文字に効く。保存する大きさは変えない）
  panel.querySelectorAll('[data-rv-size]').forEach(function (b) {
    b.addEventListener('click', function () {
      sizeMode = b.getAttribute('data-rv-size');
      store(SIZE_KEY, sizeMode);
      draw();
    }); });
  panel.querySelector('[data-rv-undo]').addEventListener('click', undo);
  panel.querySelector('[data-rv-delete]').addEventListener('click', deleteSelected);
  if (STATUS) {
    panel.querySelector('[data-rv-status]').addEventListener('click', function () {
      var item = selected ? find(selected) : null;
      if (!item) return;
      var before = snapshot();
      item.status = item.status === 'done' ? 'open' : 'done';
      item.status_by = userName();
      item.status_at = nowText();
      commit(before);
    });
    panel.querySelector('[data-rv-hide-done]').addEventListener('change', function () {
      hideDone = this.checked;
      var item = selected ? find(selected) : null;
      if (hideDone && item && item.status === 'done') selected = null;
      draw();
    });
  }
  function storedName() { return stored(NAME_KEY) || ''; }
  function storeName() { store(NAME_KEY, userName()); }
  nameInput.addEventListener('input', storeName);
  nameInput.addEventListener('change', function () { storeName(); send(); });  // 名前が空の書き込みに後から名前を入れる

  window.addEventListener('message', function (e) {
    if (e.source !== parent || !e.data || e.data.rdpiReview !== 'load') return;
    items = (e.data.items || []).slice();
    if (!nameInput.value) nameInput.value = storedName() || e.data.defaultName || '';
    draw();
  });
  setOn(stored(PANEL_KEY) === '1');
  parent.postMessage({ rdpiReview: 'ready' }, '*');
})();
