"""差分DXFへのレビュー書き込み（雲形・四角・丸・矢印・ペン・文字）。streamlit 非依存。

- 書き込みは専用レイヤー `REVIEW` の図形。付加情報（作成者・日時・対応状況・元の座標）は XDATA（APPID `RDPI_REVIEW`）に持つ。
- 「項目」は dict: id, type, color, size, text, pts, author, created, editor, edited, status, status_by, status_at。
  `pts` と `size` の座標系は呼び出し側で決める。読み書き（`read_reviews`／`write_reviews`）は DXF 座標、
  画面の部品は SVG 座標を使い、`svg_to_dxf()`／`dxf_to_svg()` で行き来する。
- 空間は `None`（モデル空間）かペーパースペースのレイアウト名。
- 消す・書き直すのは、自分の XDATA を持つ図形だけ。CAD で `REVIEW` に足された図形は残す。
- 正本は DXF-diff-manager。DXF-browser-viewer はバイト一致のコピー。
"""

import hashlib
import io
import json
import math
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from ezdxf import recover, revcloud
from ezdxf.enums import MTextEntityAlignment
from ezdxf.math import Matrix44, Vec3

REVIEW_LAYER = "REVIEW"
APPID = "RDPI_REVIEW"
TYPES = ("rect", "cloud", "ellipse", "arrow", "pen", "text")
# 色の名前 → (AutoCAD カラーインデックス, 画面の色)。差分DXFのレイヤー色（マゼンタ・シアン・白・灰）と重ならない4色
COLORS = {"red": (1, "#ff0000"), "orange": (30, "#ff7f00"), "yellow": (2, "#ffff00"), "green": (3, "#00ff00")}
DEFAULT_COLOR = "red"
STATUS_OPEN, STATUS_DONE = "open", "done"
LINEWEIGHT = 50  # 0.50mm
DONE_TRANSPARENCY = 0.65  # 対応済みは色を変えず薄くする
MAX_TEXT_CHARS = 2000
MAX_NAME_CHARS = 100
MAX_PEN_POINTS = 20000
XDATA_CHUNK = 240          # 1つの文字列グループ（1000）に入れる文字数
MAX_PAYLOAD_CHARS = 15000  # XDATA は1図形 16KB まで
# 図形を書き直すときに比べる項目（変わっていれば「修正」）
CONTENT_KEYS = ("pts", "text", "color", "size")
ATTRIBUTION_KEYS = ("author", "created", "editor", "edited", "status_by", "status_at")
_ID_RE = re.compile(r"[0-9A-Za-z_-]{1,32}")
_JST = timezone(timedelta(hours=9))
# 読み戻しで認める図形の型（種類ごと）。CAD で分解・変換された図形は自分のものとして扱わない（消さない）
_ENTITY_TYPES = {"rect": "LWPOLYLINE", "cloud": "LWPOLYLINE", "arrow": "LWPOLYLINE", "pen": "LWPOLYLINE",
                 "ellipse": "ELLIPSE", "text": "MTEXT"}


def timestamp() -> str:
    """記録する日時（日本時間。Streamlit Cloud のサーバーは UTC で動くため `datetime.now()` を使わない）。"""
    return datetime.now(_JST).strftime("%Y-%m-%d %H:%M")


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def sanitize_item(raw) -> Optional[dict]:
    """画面・DXF から来た項目を検査して、使える形にする。使えないものは None。"""
    if not isinstance(raw, dict) or raw.get("type") not in TYPES:
        return None
    kind = raw["type"]
    points = []
    for p in raw.get("pts") or []:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            return None
        x, y = _number(p[0]), _number(p[1])
        if x is None or y is None:
            return None
        points.append([x, y])
    if kind == "text":
        points = points[:1]
    elif kind != "pen":
        points = points[:2]
    else:
        points = points[:MAX_PEN_POINTS]
    if len(points) < (1 if kind == "text" else 2):
        return None
    text = str(raw.get("text") or "")[:MAX_TEXT_CHARS] if kind == "text" else ""
    if kind == "text" and not text.strip():
        return None
    size = _number(raw.get("size"))
    item_id = str(raw.get("id") or "")
    item = {
        "id": item_id if _ID_RE.fullmatch(item_id) else uuid.uuid4().hex[:12],
        "type": kind,
        "color": raw.get("color") if raw.get("color") in COLORS else DEFAULT_COLOR,
        "size": size if size is not None and size > 0 else 1.0,
        "text": text,
        "pts": points,
        "status": STATUS_DONE if raw.get("status") == STATUS_DONE else STATUS_OPEN,
    }
    for key in ATTRIBUTION_KEYS:
        item[key] = str(raw.get(key) or "")[:MAX_NAME_CHARS]
    return item


# ---------------------------------------------------------------------------
# 座標の行き来（`PreviewResult.transform` は DXF → SVG の行列）
# ---------------------------------------------------------------------------

def _convert(items, matrix: Matrix44) -> List[dict]:
    scale = matrix.transform_direction(Vec3(1, 0, 0)).magnitude
    out = []
    for item in items:
        points = [matrix.transform(Vec3(x, y, 0)) for x, y in item["pts"]]
        out.append(dict(item, pts=[[p.x, p.y] for p in points], size=item["size"] * scale))
    return out


def dxf_to_svg(items, transform) -> List[dict]:
    return _convert(items, Matrix44(transform))


def svg_to_dxf(items, transform) -> List[dict]:
    matrix = Matrix44(transform)
    matrix.inverse()
    return _convert(items, matrix)


# ---------------------------------------------------------------------------
# 作成者・修正者の記録
# ---------------------------------------------------------------------------

def _same(a, b) -> bool:
    """座標の行き来で出る誤差（1e-10 程度）は同じとみなす。"""
    if isinstance(a, (list, tuple)):
        return (isinstance(b, (list, tuple)) and len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b)))
    if isinstance(a, float) or isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
    return a == b


def merge_items(prev, incoming, name: str, now: str, track_edits: bool) -> List[dict]:
    """画面から届いた現在の一覧に、作成者・日時・修正者・状態の記録を付けて返す。

    prev はこれまでに知っている項目（消したものも含めて呼び出し側が持つ。消して元に戻しても作成者が残る）。
    画面からは形・色・文字・状態だけを信じ、記録は prev から引き継ぐ。
    - 新しい項目: 作成者 name・日時 now。この画面で作った印 `mine`（DXF には書かない）を付ける
    - 名前が空のまま作った項目（`mine`）は、後で名前が入ったときにその名前で埋める。読み込んだ項目は埋めない
    - track_edits=True: 読み込んだ項目の形・色・文字が変われば、修正者と修正日時を足す
    - 状態が変われば、変えた人と日時を記録する
    """
    known = {item["id"]: item for item in prev}
    out, seen = [], set()
    name = (name or "").strip()[:MAX_NAME_CHARS]
    for raw in incoming:
        item = sanitize_item(raw)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        old = known.get(item["id"])
        if old is None:
            item.update(author=name, created=now, editor="", edited="", status_by="", status_at="", mine=True)
        else:
            for key in ATTRIBUTION_KEYS:
                item[key] = old.get(key, "")
            item["mine"] = bool(old.get("mine"))
            if item["mine"] and not item["author"]:
                item["author"] = name
            changed = any(not _same(old.get(key), item[key]) for key in CONTENT_KEYS)
            if not changed:  # 座標の行き来の誤差を積もらせない
                item.update({key: old[key] for key in CONTENT_KEYS})
            elif track_edits and not item["mine"]:
                item.update(editor=name, edited=now)
            if item["status"] != old.get("status", STATUS_OPEN):
                item.update(status_by=name, status_at=now)
        out.append(item)
    return out


def default_author_name() -> str:
    """名前欄の初期値。Windows ではログイン名。ほかは空（サーバーのユーザー名を出さない）。"""
    return os.environ.get("USERNAME", "") if os.name == "nt" else ""


# ---------------------------------------------------------------------------
# DXF への読み書き
# ---------------------------------------------------------------------------

@dataclass
class ReviewData:
    spaces: Dict[Optional[str], List[dict]] = field(default_factory=dict)  # 空間 → 項目（DXF 座標）。項目のある空間だけ
    foreign: int = 0  # `REVIEW` にあるのに読み込めない図形（CAD で足した・分解したもの）の数


def _read_doc(dxf_bytes: bytes):
    doc, _auditor = recover.read(io.BytesIO(dxf_bytes))
    return doc


def _spaces(doc):
    """(空間のキー, レイアウト) をモデル空間、ペーパースペースの順に返す。"""
    yield None, doc.modelspace()
    for name in doc.layouts.names():
        if name != "Model":
            yield name, doc.layouts.get(name)


def _anchor(entity):
    """CAD で移動されたかを調べる代表点。"""
    kind = entity.dxftype()
    if kind == "LWPOLYLINE":
        points = entity.get_points("xy")
        return [points[0][0], points[0][1]] if points else None
    point = entity.dxf.center if kind == "ELLIPSE" else entity.dxf.insert
    return [point.x, point.y]


def _parse(entity) -> Optional[dict]:
    """自分が書いた図形なら項目にする。そうでなければ None。"""
    if not entity.has_xdata(APPID):
        return None
    try:
        payload = json.loads("".join(value for code, value in entity.get_xdata(APPID) if code == 1000))
        if entity.dxftype() != _ENTITY_TYPES[payload["type"]]:
            return None
        anchor = _anchor(entity)
        if anchor is None:
            return None
        if payload["type"] == "pen":
            payload["pts"] = [[x, y] for x, y in entity.get_points("xy")]
        else:
            # CAD で動かされた分だけずらす（拡大・回転は反映しない）
            dx, dy = anchor[0] - payload["anchor"][0], anchor[1] - payload["anchor"][1]
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                payload["pts"] = [[x + dx, y + dy] for x, y in payload["pts"]]
        return sanitize_item(payload)
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def read_reviews(dxf_bytes: bytes) -> ReviewData:
    """DXF の書き込みを読む。読めない DXF は例外をそのまま上げる（`REVIEW` の文字が無ければ解析しない）。"""
    if REVIEW_LAYER.encode("ascii") not in dxf_bytes:
        return ReviewData()
    doc = _read_doc(dxf_bytes)
    data, seen = ReviewData(), set()
    for space, layout in _spaces(doc):
        for entity in layout:
            item = _parse(entity)
            if item is None:
                if entity.dxf.layer == REVIEW_LAYER:
                    data.foreign += 1
                continue
            if item["id"] in seen:  # CAD で複製された書き込みは別の項目にする
                item["id"] = uuid.uuid4().hex[:12]
            seen.add(item["id"])
            data.spaces.setdefault(space, []).append(item)
    return data


def _escape_mtext(text: str) -> str:
    text = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("^", "^ ")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\P")


def _payload(item: dict, anchor) -> str:
    data = {"v": 1, "anchor": anchor}
    for key in ("id", "type", "color", "size", "text", "status") + ATTRIBUTION_KEYS:
        data[key] = item.get(key, "")
    if item["type"] != "pen":  # ペンの点列は図形から読む（XDATA の容量を超えないように）
        data["pts"] = item["pts"]
    encoded = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    while len(encoded) > MAX_PAYLOAD_CHARS and data["text"]:
        data["text"] = data["text"][:len(data["text"]) * 9 // 10]
        encoded = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    return encoded


def _add_entity(layout, item: dict):
    """項目1件を図形にして返す。大きさの無い図形は None。"""
    attribs = {"layer": REVIEW_LAYER, "color": COLORS[item["color"]][0], "lineweight": LINEWEIGHT}
    kind, points = item["type"], item["pts"]
    if kind == "text":
        entity = layout.add_mtext(_escape_mtext(item["text"]),
                                  dxfattribs=dict(attribs, char_height=item["size"]))
        entity.set_location(points[0], attachment_point=MTextEntityAlignment.TOP_LEFT)
        entity.set_bg_color("canvas", scale=1.1)
        return entity
    if kind == "pen":
        return layout.add_lwpolyline(points, dxfattribs=attribs)
    if kind == "arrow":
        tail, tip = Vec3(points[0]), Vec3(points[1])
        if tail.isclose(tip):
            return None
        head = (tail - tip).normalize(item["size"])
        side = head.orthogonal() * 0.35
        return layout.add_lwpolyline([tail, tip, tip + head + side, tip, tip + head - side], dxfattribs=attribs)
    (x0, y0), (x1, y1) = points
    left, right, bottom, top = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
    width, height = right - left, top - bottom
    if width <= 0 or height <= 0:
        return None
    corners = [(left, bottom), (right, bottom), (right, top), (left, top)]
    if kind == "rect":
        return layout.add_lwpolyline(corners, close=True, dxfattribs=attribs)
    if kind == "cloud":
        return revcloud.add_entity(layout, corners, segment_length=max(width, height) / 14, dxfattribs=attribs)
    center = ((left + right) / 2, (bottom + top) / 2)
    major, ratio = ((width / 2, 0, 0), height / width) if width >= height else ((0, height / 2, 0), width / height)
    return layout.add_ellipse(center, major, ratio=max(ratio, 1e-6), dxfattribs=attribs)


def _write_item(layout, item: dict) -> None:
    entity = _add_entity(layout, item)
    if entity is None:
        return
    if item["status"] == STATUS_DONE:
        entity.transparency = DONE_TRANSPARENCY
    encoded = _payload(item, _anchor(entity))
    entity.set_xdata(APPID, [(1000, encoded[i:i + XDATA_CHUNK]) for i in range(0, len(encoded), XDATA_CHUNK)])


def write_reviews(dxf_bytes: bytes, spaces: Dict[Optional[str], List[dict]]) -> bytes:
    """spaces にある空間の書き込みを、渡した項目（DXF 座標）で置き換えた DXF を返す。

    spaces に無い空間の書き込みと、`REVIEW` にある自分のものではない図形は残す。
    書き込みが1件も無く元の DXF にも無いときは、元のバイト列をそのまま返す（`REVIEW` レイヤーも作らない）。
    """
    has_items = any(spaces.values())
    if not has_items and APPID.encode("ascii") not in dxf_bytes:
        return dxf_bytes
    doc = _read_doc(dxf_bytes)
    if has_items:
        if REVIEW_LAYER not in doc.layers:
            doc.layers.add(REVIEW_LAYER, color=COLORS[DEFAULT_COLOR][0])
        if APPID not in doc.appids:
            doc.appids.add(APPID)
    layouts = dict(_spaces(doc))
    for space, items in spaces.items():
        layout = layouts.get(space)
        if layout is None:
            if items:
                raise ValueError(f"レイアウト「{space}」がありません")
            continue
        for entity in [e for e in layout if _parse(e) is not None]:
            layout.delete_entity(entity)
        for item in items:
            clean = sanitize_item(item)
            if clean is not None:
                _write_item(layout, clean)
    buffer = io.StringIO()
    doc.write(buffer)
    encoding = "utf-8" if doc.dxfversion >= "AC1021" else doc.encoding
    return buffer.getvalue().encode(encoding, errors="replace")


# ---------------------------------------------------------------------------
# 1ファイル分の書き込みの状態
# ---------------------------------------------------------------------------

class ReviewStore:
    """差分DXF 1件の書き込みの状態（DXF 座標）。画面から届く SVG 座標の一覧を `apply()` で反映する。

    `history` は、消したものも含めて知っている項目（消して元に戻しても作成者が残る）。
    """

    def __init__(self, data: Optional[ReviewData] = None):
        data = data or ReviewData()
        self.spaces = {space: list(items) for space, items in data.spaces.items()}
        self.history = {item["id"]: item for items in self.spaces.values() for item in items}
        self.foreign = data.foreign
        self._loaded_signature = self.signature()

    def apply(self, space, screen_items, transform, name: str, now: str, track_edits: bool) -> None:
        """space（`None` はモデル空間）の画面の一覧を反映する。壊れた項目は捨てる。"""
        clean = [item for item in map(sanitize_item, screen_items or []) if item is not None]
        merged = merge_items(list(self.history.values()), svg_to_dxf(clean, transform), name, now, track_edits)
        self.history.update({item["id"]: item for item in merged})
        self.spaces[space] = merged

    def screen_items(self, space, transform) -> List[dict]:
        return dxf_to_svg(self.spaces.get(space, []), transform)

    def count(self, space="all") -> int:
        if space == "all":
            return sum(len(items) for items in self.spaces.values())
        return len(self.spaces.get(space, []))

    def signature(self) -> str:
        """書き込みの中身を表す値（変わると、出力をやり直す）。何も無ければ空文字。"""
        content = sorted((str(space), [{k: v for k, v in item.items() if k != "mine"} for item in items])
                         for space, items in self.spaces.items() if items)
        if not content:
            return ""
        return hashlib.sha1(json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    def changed(self) -> bool:
        """読み込んだ時（無ければ空）から中身が変わったか。"""
        return self.signature() != self._loaded_signature
