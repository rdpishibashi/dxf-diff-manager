import ezdxf
from ezdxf.colors import BYLAYER
import hashlib
import json
import math
from collections import defaultdict, Counter
from pathlib import Path
from typing import Dict, List, Tuple, Set, Optional, Any, NamedTuple
from decimal import Decimal, getcontext
import logging
import numpy as np
import tempfile
import os
import gc

from .extract_labels import clean_mtext_format_codes
from .common_utils import is_invisible
from .offset_detector import detect_offsets, OffsetDetectionConfig

# 高精度計算設定
getcontext().prec = 50

logging.basicConfig(level=logging.WARNING, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# 点を持つ属性の名前。変換（EntityExpander._transform_coordinate_attributes）と平行移動
# （translate_absolute_entity）は同じ名前の一覧を見るので、点を持つ属性が増えるときはここに足す
# （取りこぼし防止のため一元管理）。種類の足し方の全体は docs/DIFF_ENGINE.md「図形の種類を足すとき」。
#   COORDINATE_ATTRIBUTES : 1点の属性。'vtx0'〜'vtx3' は SOLID／TRACE の4頂点（寸法線の塗りつぶし矢印など）。
#   POINT_LIST_ATTRIBUTES : 点の列（SPLINE の制御点・フィット点。DXF属性ではなく展開時に詰める）。
#   HATCH_PATHS_ATTRIBUTE : 点の列のリスト（HATCH の境界。折れ線に近似した点列）。
#   'vertices'            : LWPOLYLINE／LEADER の頂点列（名前を直接書いて扱う）。
COORDINATE_ATTRIBUTES = ['insert', 'center', 'start', 'end', 'location', 'base_point',
                         'vtx0', 'vtx1', 'vtx2', 'vtx3']
POINT_LIST_ATTRIBUTES = ['control_points', 'fit_points']
HATCH_PATHS_ATTRIBUTE = 'hatch_paths'

# HATCH の境界（円弧・楕円・スプラインの辺）を折れ線に近似するときの最大誤差
# （ブロック内の局所座標の単位）。
HATCH_FLATTEN_DISTANCE = 0.05

# 進み具合の通知（compare_dxf_files_and_generate_dxf の progress 引数）で使う段階のキー。
# 画面側（model/progress_eta.py の STAGE_LABELS）がこの文字列で文言を引く。
STAGE_LOAD_OLD = 'load_old'            # 旧図面の読み込み・展開の直前
STAGE_LOAD_NEW = 'load_new'            # 新図面の読み込み・展開の直前
STAGE_MATCH = 'match'                  # 署名の突き合わせ（第1パス）の直前
STAGE_DETECT_PREPARE = 'detect_prepare'  # 補正値の自動検出（detect_offsets）の直前
STAGE_DETECT = 'detect'                # 補正値の候補の確認中（done=済んだ候補数, total=候補の総数）
STAGE_OUTPUT = 'output'                # 差分DXFの出力の直前


def _notify_progress(progress, stage: str, done: int = 0, total: int = 0) -> None:
    """進み具合を通知する。progress が None なら何もしない。

    表示側の失敗で比較そのものを失敗させないよう、通知の例外は握りつぶして警告ログだけ残す
    （Streamlit の停止・再実行は BaseException 派生なので、ここでは止めない）。
    """
    if progress is None:
        return
    try:
        progress(stage, done, total)
    except Exception as e:
        logger.warning(f"progress callback failed at stage {stage}: {e}")


# ペーパースペースの比較（ICADSX の図面）。ICADSX で作られた図面は、図面枠・図面情報・注記を
# ペーパースペース「ICADSX Layout」に直接持ち、モデル空間の各ビューを VIEWPORT で縮尺を変えて
# 配置する。比べるペーパースペースはこの1つだけ（dxf_preview.PAPER_LAYOUT_NAME・
# DXF-viewer の `_initial_layout_name()` と同じ値。dxf_preview は重い依存を持つので import しない）。
PAPER_LAYOUT_NAME = "ICADSX Layout"
# 差分DXFに写すビューポートのレイヤー名（元の図面と同じ。表示 ON・印刷しない）。
# 元図面に合わせて ON・印刷なしにする。ezdxf 1.4.5 の描画（Frontend.draw_layout）では画層の ON/OFF は VIEWPORT の中身に効かない
# （tests/regression/spec/test_paper_space_preview.py が固定）が、DXF-viewer など他の描画経路は未確認なので OFF にしない
VIEWPORT_LAYER_NAME = "VIEWPORTS"
# ビューポートの写す属性のうち、add_viewport() の引数にならないもの（dxf.set() で写す）。
# ICADSX のビューポートは view_center_point が (0,0) で、どこを映すかを view_target_point で持つ
VIEWPORT_EXTRA_ATTRIBUTES = ('view_target_point', 'view_direction_vector', 'view_twist_angle',
                             'flags', 'status')
# ビューポート（窓）の変更を差分として出す（旧・新の両方が PAPER_LAYOUT_NAME を持つときだけ）。
# 旧・新の窓は用紙上の枠の IoU（重なり÷和）が大きい順に1対1で結ぶ（下限 VIEWPORT_MIN_IOU）。
# 縮尺の比較は相対誤差、位置・大きさ・映す中心は比較の許容誤差（tolerance）で行う。
VIEWPORT_MIN_IOU = 0.5
VIEWPORT_SCALE_RTOL = 1e-3
# 変更した窓の注記（TEXT）。新の枠の左上から VIEWPORT_NOTE_GAP だけ上に、高さ VIEWPORT_NOTE_HEIGHT で置く
VIEWPORT_NOTE_HEIGHT = 2.5
VIEWPORT_NOTE_GAP = 1.0
# ページ設定として写す属性（layout.dxf_layout.dxf から読む）
PAGE_SETUP_ATTRIBUTES = ('paper_width', 'paper_height', 'top_margin', 'right_margin',
                         'bottom_margin', 'left_margin', 'plot_origin_x_offset',
                         'plot_origin_y_offset', 'limmin', 'limmax')


class ToleranceConfig:
    """許容誤差設定クラス"""
    
    def __init__(self, base_tolerance: float = 0.05):
        self.base_tolerance = base_tolerance
        self.coordinate_tolerance = base_tolerance
        self.connection_tolerance = base_tolerance * 0.1
        self.text_position_tolerance = base_tolerance * 2
        self.angle_tolerance = 0.1
        self.length_tolerance = base_tolerance
        
    def get_tolerance_for_entity(self, entity_type: str, attribute: str = None) -> float:
        """エンティティタイプ・属性に応じた許容誤差を取得"""
        if entity_type in ['TEXT', 'MTEXT', 'ATTRIB']:
            return self.text_position_tolerance
        elif entity_type == 'POINT' or (attribute and 'connection' in attribute.lower()):
            return self.connection_tolerance
        elif attribute and any(angle_attr in attribute for angle_attr in ['angle', 'rotation']):
            return self.angle_tolerance
        else:
            return self.coordinate_tolerance


def _normalize_decimal(value: float, tolerance: float) -> float:
    """座標を許容誤差の格子に丸める（Decimal の計算。丸めの**正**で、遅い）。

    `CoordinateTransformer.normalize_coordinate_precise()` の速い計算が迷うときの行き先であり、
    速い計算の一致を確かめるテスト（`tests/unit/test_normalize_coordinate.py`）の基準でもある。
    """
    if tolerance <= 0:
        return value

    try:
        decimal_value = Decimal(str(value))
        decimal_tolerance = Decimal(str(tolerance))
        normalized = (decimal_value / decimal_tolerance).quantize(Decimal('1')) * decimal_tolerance
        return float(normalized)
    except Exception:
        return round(value / tolerance) * tolerance


# 丸めの速い計算が float の割り算の結果を信用する範囲。四捨五入の境目（小数部が 0.5）からこれ以内、
# または |value / tolerance| がこれを超えるときは _normalize_decimal に任せる。
# float の割り算の誤差（相対 1e-16 程度。座標 ±6万・許容誤差 0.0017 でも絶対 1e-8 程度）より十分大きい。
_NORMALIZE_HALF_MARGIN = 1e-6
_NORMALIZE_MAX_QUOTIENT = 1e12

# 許容誤差 → (10進の仮数, 指数)。float(f"{n * 仮数}e{指数}") が float(Decimal(n) * Decimal(str(tolerance))) と同じ値になる。
_tolerance_decimal_parts: Dict[float, Tuple[int, int]] = {}


class CoordinateTransformer:
    """座標変換専用クラス"""

    def __init__(self, tolerance_config: ToleranceConfig, debug: bool = False):
        self.tolerance_config = tolerance_config
        self.debug = debug

    def normalize_coordinate_precise(self, value: float, tolerance: float) -> float:
        """高精度座標正規化（`_normalize_decimal` と repr まで同じ値を返す高速版）。

        大半の値は float の割り算で格子の番号 n を決め、許容誤差の10進表現との整数の積から結果を作る。
        四捨五入の境目に近い値・巨大な値・数値でない値は `_normalize_decimal` に任せる。
        """
        if tolerance <= 0:
            return value

        try:
            quotient = value / tolerance
            if not math.isfinite(quotient) or abs(quotient) > _NORMALIZE_MAX_QUOTIENT:
                return _normalize_decimal(value, tolerance)
            floor = math.floor(quotient)
            fraction = quotient - floor
            if abs(fraction - 0.5) < _NORMALIZE_HALF_MARGIN:
                return _normalize_decimal(value, tolerance)
            n = floor + 1 if fraction > 0.5 else floor
            if n == 0:
                # Decimal は負の値の丸めで -0 を返す（署名の文字列に -0.0 と出るので合わせる）
                negative = quotient < 0 or (quotient == 0 and math.copysign(1.0, value) < 0)
                return -0.0 if negative else 0.0
            parts = _tolerance_decimal_parts.get(tolerance)
            if parts is None:
                sign, digits, exponent = Decimal(str(tolerance)).as_tuple()
                mantissa = int(''.join(map(str, digits))) * (-1 if sign else 1)
                parts = _tolerance_decimal_parts[tolerance] = (mantissa, exponent)
            return float(f"{n * parts[0]}e{parts[1]}")
        except Exception:
            return _normalize_decimal(value, tolerance)
    
    def normalize_coordinate_with_context(self, coord: Any, entity_type: str, 
                                        attribute: str = None) -> Any:
        """コンテキストを考慮した座標正規化"""
        tolerance = self.tolerance_config.get_tolerance_for_entity(entity_type, attribute)
        
        if hasattr(coord, 'x') and hasattr(coord, 'y') and hasattr(coord, 'z'):
            return tuple(
                self.normalize_coordinate_precise(float(c), tolerance) 
                for c in [coord.x, coord.y, coord.z]
            )
        elif isinstance(coord, (tuple, list)):
            return tuple(
                self.normalize_coordinate_precise(float(c), tolerance) 
                for c in coord
            )
        elif isinstance(coord, (int, float)):
            return self.normalize_coordinate_precise(float(coord), tolerance)
        
        return coord
    
    def create_transformation_matrix(self, insert_entity) -> np.ndarray:
        """INSERTエンティティから4x4変換行列を作成"""
        try:
            # 挿入点
            insert_point = getattr(insert_entity.dxf, 'insert', (0, 0, 0))
            if hasattr(insert_point, 'x'):
                tx, ty, tz = float(insert_point.x), float(insert_point.y), float(getattr(insert_point, 'z', 0))
            else:
                coords = list(insert_point) if insert_point else [0, 0, 0]
                tx = float(coords[0]) if len(coords) > 0 else 0.0
                ty = float(coords[1]) if len(coords) > 1 else 0.0
                tz = float(coords[2]) if len(coords) > 2 else 0.0
            
            # 回転角度
            rotation_deg = getattr(insert_entity.dxf, 'rotation', 0.0)
            rotation = math.radians(float(rotation_deg))
            
            # スケール
            xscale = float(getattr(insert_entity.dxf, 'xscale', 1.0))
            yscale = float(getattr(insert_entity.dxf, 'yscale', 1.0))
            zscale = float(getattr(insert_entity.dxf, 'zscale', 1.0))
            
            # 変換行列を作成
            scale_matrix = np.array([
                [xscale, 0.0, 0.0, 0.0],
                [0.0, yscale, 0.0, 0.0],
                [0.0, 0.0, zscale, 0.0],
                [0.0, 0.0, 0.0, 1.0]
            ], dtype=np.float64)
            
            cos_r, sin_r = math.cos(rotation), math.sin(rotation)
            rotation_matrix = np.array([
                [cos_r, -sin_r, 0.0, 0.0],
                [sin_r, cos_r, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0]
            ], dtype=np.float64)
            
            translation_matrix = np.array([
                [1.0, 0.0, 0.0, tx],
                [0.0, 1.0, 0.0, ty],
                [0.0, 0.0, 1.0, tz],
                [0.0, 0.0, 0.0, 1.0]
            ], dtype=np.float64)
            
            return translation_matrix @ rotation_matrix @ scale_matrix
            
        except Exception as e:
            logger.warning(f"Error creating transformation matrix: {e}")
            return np.eye(4, dtype=np.float64)
    
    def transform_point(self, point: Tuple[float, float, float], 
                       transform_matrix: np.ndarray) -> Tuple[float, float, float]:
        """点を変換行列で変換"""
        try:
            if len(point) == 2:
                point = (point[0], point[1], 0.0)
            elif len(point) < 2:
                point = (point[0] if point else 0.0, 0.0, 0.0)
            
            homogeneous_point = np.array([point[0], point[1], point[2], 1.0])
            transformed = transform_matrix @ homogeneous_point
            return (float(transformed[0]), float(transformed[1]), float(transformed[2]))
            
        except Exception:
            return point
    
    def extract_scale_factors(self, transform_matrix: np.ndarray) -> Tuple[float, float, float]:
        """変換行列からスケールファクターを抽出"""
        try:
            scale_x = math.sqrt(transform_matrix[0, 0]**2 + transform_matrix[1, 0]**2)
            scale_y = math.sqrt(transform_matrix[0, 1]**2 + transform_matrix[1, 1]**2)
            scale_z = math.sqrt(transform_matrix[0, 2]**2 + transform_matrix[1, 2]**2 + transform_matrix[2, 2]**2)
            return (scale_x, scale_y, scale_z)
        except Exception:
            return (1.0, 1.0, 1.0)


class EntityExpander:
    """INSERTエンティティ展開専用クラス"""

    def __init__(self, transformer: CoordinateTransformer, debug: bool = False,
                 global_offset: Optional[Tuple[float, float]] = None):
        self.transformer = transformer
        self.debug = debug
        self.global_offset = global_offset  # グローバルオフセット (dx, dy)
        self.excluded_attributes = {
            'handle', 'owner', 'reactors', 'dictionary', 'extension_dict',
            'objectid', 'uuid', 'app_data', 'doc', 'entitydb', 'is_alive',
            'is_virtual', 'is_copy', 'soft_pointer_ids', 'hard_pointer_ids'
        }
        # ブロック内エンティティのローカル属性（変換行列に依存しない部分）のキャッシュ。
        # 同じブロックが多数のINSERTから参照される手描き回路図（記号の繰り返し配置）で、
        # entity.dxf.all_existing_dxf_attribs() の再計算を避けるため id(entity) で
        # メモ化する。transform_entity_to_absolute() 側は常に .copy() してから
        # 座標変換するため、このキャッシュの中身が書き換わることはない。
        self._local_attrs_cache: Dict[int, Dict] = {}
        # レイヤー名 → 表示されるか（off でも frozen でもない）のマップ。
        # expand_insert_entities() の先頭で対象 doc から構築する。
        self._layer_visible: Dict[str, bool] = {}

    def _build_layer_visibility(self, doc) -> None:
        """レイヤー名 → 可視（off でも frozen でもない）かのマップを構築する。

        off/frozen なレイヤー上のエンティティは図面に表示されない。ビジュアル差分は
        「見えている図形」を比較対象とすべきなので、これらを抽出段階で除外するために使う。
        重なった旧タイトルブロックや改訂履歴メモ等が off/frozen レイヤーに残っている
        DXF で、新旧同一の不可視テキストが UNCHANGED として差分DXFに描画される不具合の対策
        （実データ EE2505-611-79B_vs_79A で確認: ブロック JZB_0004 の MTEXT
        'EE2505-611-57B' 等が off+frozen レイヤー上にあった）。
        """
        vis = {}
        try:
            for layer in doc.layers:
                try:
                    vis[layer.dxf.name] = not (layer.is_off() or layer.is_frozen())
                except Exception:
                    vis[layer.dxf.name] = True  # 判定不能時は表示扱い（安全側）
        except Exception:
            pass
        self._layer_visible = vis

    def _is_layer_visible(self, layer_name) -> bool:
        """レイヤーが表示される（off/frozen でない）か。未知レイヤー・'0' は表示扱い。

        '0' はブロック参照のレイヤーを継承するため、ここでは表示扱いにし、
        参照元 INSERT のレイヤー可視性は呼び出し側で別途判定する。
        """
        if not layer_name or layer_name == '0':
            return True
        return self._layer_visible.get(layer_name, True)

    def safe_get_dxf_attributes(self, entity) -> Dict:
        """安全なDXF属性取得（変換行列に依存しないローカル属性。エンティティ単位でキャッシュする）"""
        cache_key = id(entity)
        if cache_key in self._local_attrs_cache:
            return self._local_attrs_cache[cache_key]

        try:
            all_attrs = entity.dxf.all_existing_dxf_attribs()
            clean_attrs = {k: v for k, v in all_attrs.items()
                          if k not in self.excluded_attributes}

            # DXF属性では持たない形（頂点列・制御点・境界）は、種類ごとの取り出し関数で足す
            extractor = self._LOCAL_GEOMETRY_EXTRACTORS.get(entity.dxftype())
            if extractor is not None:
                extractor(self, entity, clean_attrs)

            self._local_attrs_cache[cache_key] = clean_attrs
            return clean_attrs

        except Exception as e:
            if self.debug:
                logger.debug(f"Error getting attributes for {entity.dxftype()}: {e}")
            return {}

    def _add_polyline_vertices(self, entity, clean_attrs: Dict):
        """LWPOLYLINE / LEADER: 頂点列はDXF属性ではなく専用APIで取得する（取れなければ何も足さない）。"""
        vertices = self._extract_polyline_like_vertices(entity)
        if vertices:
            clean_attrs['vertices'] = vertices

    def _add_spline_geometry(self, entity, clean_attrs: Dict):
        """SPLINE: 制御点・フィット点・ノット・重みを足す。"""
        clean_attrs.update(self._extract_spline_geometry(entity))

    def _add_hatch_paths(self, entity, clean_attrs: Dict):
        """HATCH: 境界（折れ線に近似した点列のリスト）を足す。"""
        clean_attrs[HATCH_PATHS_ATTRIBUTE] = self._extract_hatch_paths(entity)

    # 図形の種類 → 局所属性（`clean_attrs`）へ形を足す関数。DXF属性だけでは形が決まらない種類をここに足す
    # （足したら、変換・平行移動・署名・出力も要る。docs/DIFF_ENGINE.md「図形の種類を足すとき」）。
    # クラス本体の中で作る表なので、値は（束縛前の）関数で、呼ぶときに self を渡す。
    _LOCAL_GEOMETRY_EXTRACTORS = {
        'LWPOLYLINE': _add_polyline_vertices,
        'LEADER': _add_polyline_vertices,
        'SPLINE': _add_spline_geometry,
        'HATCH': _add_hatch_paths,
    }

    @staticmethod
    def _extract_spline_geometry(entity) -> Dict:
        """SPLINE の制御点・フィット点・ノット・重みを取り出す（局所座標）。

        B スプラインはアフィン変換で制御点を変換すれば形が保たれるため、
        ノット・重みはそのまま使う。
        """
        geometry = {}
        try:
            geometry['control_points'] = [tuple(p) for p in entity.control_points]
            geometry['fit_points'] = [tuple(p) for p in entity.fit_points]
            geometry['knots'] = [float(k) for k in entity.knots]
            geometry['weights'] = [float(w) for w in entity.weights]
        except Exception:
            pass
        return geometry

    @staticmethod
    def _extract_hatch_paths(entity) -> List[List[Tuple[float, float, float]]]:
        """HATCH の境界を、閉じた折れ線の点列のリストとして返す（局所座標）。"""
        from ezdxf import path as ezpath
        paths = []
        try:
            for boundary in ezpath.from_hatch(entity):
                points = [tuple(p) for p in boundary.flattening(HATCH_FLATTEN_DISTANCE)]
                if len(points) >= 3:
                    paths.append(points)
        except Exception:
            pass
        return paths

    def _extract_polyline_like_vertices(self, entity) -> List[Tuple[float, float]]:
        """LWPOLYLINE / LEADER の頂点情報を抽出"""
        vertices = []
        
        # 複数の方法で頂点を取得を試行
        methods = [
            lambda: list(entity.get_points()) if hasattr(entity, 'get_points') else [],
            lambda: [(v.x, v.y) for v in entity.vertices] if hasattr(entity, 'vertices') else [],
            lambda: [(v[0], v[1]) for v in entity.vertices] if hasattr(entity, 'vertices') else []
        ]
        
        for method in methods:
            try:
                points = method()
                if points:
                    vertices = [(float(p[0]), float(p[1])) for p in points if len(p) >= 2]
                    break
            except Exception:
                continue
        
        return vertices
    
    def transform_entity_to_absolute(self, entity, transform_matrix: np.ndarray) -> Optional[Dict]:
        """エンティティを絶対座標に変換"""
        try:
            entity_type = entity.dxftype()
            clean_attrs = self.safe_get_dxf_attributes(entity)
            transformed_attrs = clean_attrs.copy()
            
            # スケールファクターを抽出
            scale_x, scale_y, scale_z = self.transformer.extract_scale_factors(transform_matrix)
            is_scaled = not all(math.isclose(s, 1.0, rel_tol=1e-6) for s in [scale_x, scale_y, scale_z])
            
            # 座標属性を変換
            self._transform_coordinate_attributes(clean_attrs, transformed_attrs, transform_matrix)
            
            # サイズ関連属性の変換
            if is_scaled:
                self._transform_size_attributes(entity_type, clean_attrs, transformed_attrs, 
                                              scale_x, scale_y, scale_z)
            
            # テキスト内容の取得
            text_content = getattr(entity, 'text', None) or getattr(entity.dxf, 'text', None)
            
            return {
                'dxftype': entity_type,
                'attributes': transformed_attrs,
                'text_content': text_content,
                'is_transformed': True,
                'original_entity_id': id(entity),
                'scale_factors': (scale_x, scale_y, scale_z) if is_scaled else None
            }
            
        except Exception as e:
            logger.warning(f"Error transforming entity {entity.dxftype()}: {e}")
            return None
    
    def _apply_global_offset(self, point: Tuple[float, float, float]) -> Tuple[float, float, float]:
        """グローバルオフセットを適用"""
        if self.global_offset is None:
            return point

        dx, dy = self.global_offset
        return (point[0] + dx, point[1] + dy, point[2] if len(point) > 2 else 0.0)

    def _transform_coordinate_attributes(self, clean_attrs: Dict, transformed_attrs: Dict,
                                       transform_matrix: np.ndarray):
        """座標属性を変換"""
        for attr_name in COORDINATE_ATTRIBUTES:
            if attr_name in clean_attrs:
                original_point = clean_attrs[attr_name]
                try:
                    if hasattr(original_point, 'x'):
                        point_tuple = (original_point.x, original_point.y,
                                     getattr(original_point, 'z', 0.0))
                    else:
                        point_tuple = tuple(original_point)

                    transformed_point = self.transformer.transform_point(point_tuple, transform_matrix)

                    # グローバルオフセットを適用
                    transformed_point = self._apply_global_offset(transformed_point)

                    transformed_attrs[attr_name] = transformed_point

                except Exception:
                    pass
        
        # ELLIPSE major_axis ベクトルの変換（方向ベクトルなので原点からの変換）
        if 'major_axis' in clean_attrs:
            original_major_axis = clean_attrs['major_axis']
            try:
                if hasattr(original_major_axis, 'x'):
                    axis_tuple = (original_major_axis.x, original_major_axis.y, 
                                getattr(original_major_axis, 'z', 0.0))
                else:
                    axis_tuple = tuple(original_major_axis) if original_major_axis else (1, 0, 0)
                
                # ベクトル変換（平行移動は適用しない）
                axis_homogeneous = np.array([axis_tuple[0], axis_tuple[1], axis_tuple[2], 0.0])
                transformed_axis = transform_matrix @ axis_homogeneous
                transformed_attrs['major_axis'] = (float(transformed_axis[0]), 
                                                 float(transformed_axis[1]), 
                                                 float(transformed_axis[2]))
                
            except Exception:
                pass
        
        # LWPOLYLINE頂点の変換
        if 'vertices' in clean_attrs:
            original_vertices = clean_attrs['vertices']
            transformed_vertices = []

            for vertex in original_vertices:
                if len(vertex) >= 2:
                    vertex_3d = (vertex[0], vertex[1], 0.0) if len(vertex) == 2 else vertex
                    transformed_vertex = self.transformer.transform_point(vertex_3d, transform_matrix)

                    # グローバルオフセットを適用
                    transformed_vertex = self._apply_global_offset(transformed_vertex)

                    transformed_vertices.append(transformed_vertex[:2])

            transformed_attrs['vertices'] = transformed_vertices

        def _transform_points(points):
            out = []
            for p in points:
                p3 = (p[0], p[1], p[2] if len(p) > 2 else 0.0)
                out.append(self._apply_global_offset(self.transformer.transform_point(p3, transform_matrix)))
            return out

        for attr_name in POINT_LIST_ATTRIBUTES:
            if clean_attrs.get(attr_name):
                transformed_attrs[attr_name] = _transform_points(clean_attrs[attr_name])

        if clean_attrs.get(HATCH_PATHS_ATTRIBUTE):
            transformed_attrs[HATCH_PATHS_ATTRIBUTE] = [
                _transform_points(points) for points in clean_attrs[HATCH_PATHS_ATTRIBUTE]]
    
    def _transform_size_attributes(self, entity_type: str, clean_attrs: Dict, 
                                 transformed_attrs: Dict, scale_x: float, scale_y: float, scale_z: float):
        """サイズ関連属性の変換"""
        if entity_type in ['CIRCLE', 'ARC'] and 'radius' in clean_attrs:
            avg_scale = (scale_x + scale_y) / 2.0
            transformed_attrs['radius'] = clean_attrs['radius'] * avg_scale
        
        if entity_type == 'ELLIPSE':
            # ELLIPSE の major_axis ベクトルにスケールを適用
            if 'major_axis' in clean_attrs:
                major_axis = clean_attrs['major_axis']
                if hasattr(major_axis, 'x'):
                    scaled_major_axis = (major_axis.x * scale_x, major_axis.y * scale_y, 
                                       getattr(major_axis, 'z', 0.0) * scale_z)
                else:
                    coords = list(major_axis) if major_axis else [1, 0, 0]
                    scaled_major_axis = (coords[0] * scale_x, 
                                       coords[1] * scale_y if len(coords) > 1 else 0.0,
                                       coords[2] * scale_z if len(coords) > 2 else 0.0)
                transformed_attrs['major_axis'] = scaled_major_axis
            # ratio は変更不要（major と minor の比は保持）
        
        if entity_type in ['TEXT', 'MTEXT', 'ATTRIB'] and 'height' in clean_attrs:
            transformed_attrs['height'] = clean_attrs['height'] * scale_y

        # HATCH の模様の大きさは INSERT の倍率に合わせる
        if entity_type == 'HATCH' and 'pattern_scale' in clean_attrs:
            transformed_attrs['pattern_scale'] = clean_attrs['pattern_scale'] * (scale_x + scale_y) / 2.0

        # MTEXT の文字高さは `char_height`、折り返し幅は `width`。拡大配置した
        # タイトルブロック（xscale=10 の INSERT）内の文字が元の大きさのまま
        # 出力され、極小で読めなくなるのを防ぐ。署名は `char_height` を見ない
        # ので差分判定には影響しない。
        if entity_type == 'MTEXT':
            if 'char_height' in clean_attrs:
                transformed_attrs['char_height'] = clean_attrs['char_height'] * scale_y
            if 'width' in clean_attrs:
                transformed_attrs['width'] = clean_attrs['width'] * scale_x
    
    def expand_insert_entities(self, doc, doc_label: str, layout=None) -> List[Dict]:
        """INSERTエンティティを展開して絶対座標エンティティリストを作成
        （ブロック内にさらにINSERTがある「ネストINSERT」も再帰的に展開する）

        layout: 展開するレイアウト。None（既定）はモデル空間。ペーパースペースのレイアウトを
            渡すと、そのレイアウトの図形を展開する（VIEWPORT は図形として扱わず除く。
            ビューポートの変更は比較しない）。既定の挙動は変えないこと（`extra_labels.py` は
            引数なしで呼び、モデル空間の寸法値・属性値だけを取る）。"""
        expanded_entities = []

        # off/frozen レイヤー上のエンティティ（＝図面に表示されない）を除外するための
        # レイヤー可視性マップを構築する。
        self._build_layer_visibility(doc)

        space = doc.modelspace() if layout is None else layout
        for entity in space:
            entity_type = entity.dxftype()

            if layout is not None and entity_type == 'VIEWPORT':
                continue

            if entity_type == 'INSERT':
                # INSERT 自身が off/frozen レイヤーにあれば、その参照全体が表示されない。
                # invisible属性（非表示設定）が立っている場合も同様に、中身ごと
                # 丸ごと除外する（is_invisibleのdocstring参照。virtual_entities()と
                # 異なりこちらは自前展開のため、INSERT自身のチェックを明示的に行う
                # 必要がある）。
                if not self._is_layer_visible(getattr(entity.dxf, 'layer', '0')) or is_invisible(entity):
                    continue
                try:
                    transform_matrix = self.transformer.create_transformation_matrix(entity)
                    self._expand_insert_recursive(doc, entity, transform_matrix, expanded_entities)
                except Exception as e:
                    logger.warning(f"Error expanding INSERT {entity.dxf.name}: {e}")

            elif entity_type == 'DIMENSION' and self._dimension_block_name(doc, entity):
                if not self._is_layer_visible(getattr(entity.dxf, 'layer', '0')) or is_invisible(entity):
                    continue
                self._expand_dimension(doc, entity, np.eye(4), expanded_entities)

            elif entity_type != 'ATTDEF':
                # 直接エンティティ（off/frozen レイヤー・invisible属性なら表示されないので除外）
                if not self._is_layer_visible(getattr(entity.dxf, 'layer', '0')) or is_invisible(entity):
                    continue
                identity_matrix = np.eye(4)
                absolute_entity = self.transform_entity_to_absolute(entity, identity_matrix)
                if absolute_entity:
                    absolute_entity['is_direct_modelspace'] = True
                    expanded_entities.append(absolute_entity)

        return expanded_entities

    def _expand_insert_recursive(self, doc, insert_entity, transform_matrix: np.ndarray,
                                  expanded_entities: List[Dict], depth: int = 0,
                                  max_depth: int = 20,
                                  attrib_matrix: Optional[np.ndarray] = None) -> None:
        """1つのINSERTエンティティをブロック内容に展開し、結果を expanded_entities に追加する。
        ブロック内にネストしたINSERTがあれば、親の変換行列と合成した行列で再帰展開する。
        depth は循環参照（ブロックが自分自身を間接的に参照する等）による無限再帰を防ぐガード。
        attrib_matrix は、この INSERT の ATTRIB を絶対座標にする行列。ATTRIB の座標は
        「INSERT が置かれている座標系」で記録されるので、親ブロックの合成行列
        （この INSERT 自身の行列を含まない）を渡す。None はモデル空間直下（恒等行列）。"""
        if depth > max_depth:
            logger.warning(
                f"INSERT nesting exceeded max depth ({max_depth}) at block "
                f"'{insert_entity.dxf.name}', stopping recursion")
            return

        block_name = insert_entity.dxf.name
        if block_name not in doc.blocks:
            return
        block = doc.blocks[block_name]

        for block_entity in block:
            if block_entity.dxftype() == 'ATTDEF':
                continue

            # ブロック定義内エンティティが明示的な off/frozen レイヤー上にある場合、
            # 参照元 INSERT のレイヤーに関わらず図面に表示されないため除外する。
            # レイヤー '0' は INSERT のレイヤーを継承する（呼び出し前に INSERT 側の
            # 可視性は確認済みなので表示扱いでよい）。invisible属性についても同様に
            # ここで除外する（ネストしたINSERT自身がinvisibleな場合もこのチェックで
            # 再帰展開ごと止まる）。
            if not self._is_layer_visible(getattr(block_entity.dxf, 'layer', '0')) or is_invisible(block_entity):
                continue

            if block_entity.dxftype() == 'INSERT':
                nested_local_matrix = self.transformer.create_transformation_matrix(block_entity)
                nested_matrix = transform_matrix @ nested_local_matrix
                self._expand_insert_recursive(
                    doc, block_entity, nested_matrix, expanded_entities, depth + 1, max_depth,
                    attrib_matrix=transform_matrix)
                continue

            if block_entity.dxftype() == 'DIMENSION' and self._dimension_block_name(doc, block_entity):
                self._expand_dimension(doc, block_entity, transform_matrix, expanded_entities,
                                       depth + 1, max_depth)
                continue

            absolute_entity = self.transform_entity_to_absolute(block_entity, transform_matrix)
            if absolute_entity:
                absolute_entity['insert_info'] = {
                    'block_name': block_name,
                    'insert_point': tuple(insert_entity.dxf.insert),
                    'rotation': getattr(insert_entity.dxf, 'rotation', 0.0),
                    'scale': (
                        getattr(insert_entity.dxf, 'xscale', 1.0),
                        getattr(insert_entity.dxf, 'yscale', 1.0),
                        getattr(insert_entity.dxf, 'zscale', 1.0)
                    )
                }
                expanded_entities.append(absolute_entity)

        self._append_insert_attribs(insert_entity, block_name, expanded_entities, attrib_matrix)

    @staticmethod
    def _dimension_block_name(doc, dimension) -> Optional[str]:
        """DIMENSION の描画ブロック名（`dxf.geometry`）。ブロックが無ければ None。"""
        name = dimension.dxf.get('geometry')
        if name and name in doc.blocks:
            return name
        return None

    def _expand_dimension(self, doc, dimension, transform_matrix: np.ndarray,
                          expanded_entities: List[Dict], depth: int = 0,
                          max_depth: int = 20) -> None:
        """DIMENSION を描画ブロック（寸法線・寸法値・矢印）に展開する。

        描画ブロックの中身は DIMENSION と同じ座標系（モデル空間直下ならワールド
        座標）で書かれているため、親の変換行列をそのまま使う。矢印は INSERT
        なので既存の再帰展開に渡す。`Defpoints` 画層の POINT（寸法の基準点。
        印刷されない）は出力しない。ブロックが無い DIMENSION は呼び出し側で
        従来どおりプレースホルダにする（`_dimension_block_name()` で判定）。
        """
        block_name = self._dimension_block_name(doc, dimension)
        if block_name is None or depth > max_depth:
            return
        for block_entity in doc.blocks[block_name]:
            block_type = block_entity.dxftype()
            if block_type == 'ATTDEF':
                continue
            layer = getattr(block_entity.dxf, 'layer', '0')
            if block_type == 'POINT' and str(layer).lower() == 'defpoints':
                continue
            if not self._is_layer_visible(layer) or is_invisible(block_entity):
                continue
            if block_type == 'INSERT':
                nested_matrix = transform_matrix @ self.transformer.create_transformation_matrix(block_entity)
                self._expand_insert_recursive(
                    doc, block_entity, nested_matrix, expanded_entities, depth + 1, max_depth,
                    attrib_matrix=transform_matrix)
                continue
            absolute_entity = self.transform_entity_to_absolute(block_entity, transform_matrix)
            if absolute_entity:
                absolute_entity['insert_info'] = {
                    'block_name': block_name,
                    'insert_point': (0.0, 0.0, 0.0),
                    'rotation': 0.0,
                    'scale': (1.0, 1.0, 1.0),
                    # 寸法線の描画ブロック由来（寸法値の MTEXT など）。差分判定の署名には入らない。
                    # `model/extra_labels.py` が寸法値をラベルとして取り出すのに使う
                    'dimension': True,
                }
                expanded_entities.append(absolute_entity)

    def _append_insert_attribs(self, insert_entity, block_name: str,
                               expanded_entities: List[Dict],
                               attrib_matrix: Optional[np.ndarray] = None) -> None:
        """INSERT の ATTRIB を絶対座標エンティティとして追加する。
        attrib_matrix は親ブロックの合成行列（None ならモデル空間直下＝恒等行列）。"""
        if hasattr(insert_entity, 'attribs'):
            for attrib in insert_entity.attribs:
                if is_invisible(attrib):
                    continue
                matrix = np.eye(4) if attrib_matrix is None else attrib_matrix
                absolute_attrib = self.transform_entity_to_absolute(attrib, matrix)
                if absolute_attrib:
                    absolute_attrib['insert_info'] = {
                        'block_name': block_name,
                        'insert_point': tuple(insert_entity.dxf.insert),
                        'is_insert_attrib': True
                    }
                    expanded_entities.append(absolute_attrib)


def _translate_point(point, dx: float, dy: float):
    """座標点（2要素/3要素のタプル・リスト）を (dx, dy) だけ平行移動する"""
    if len(point) >= 3:
        return (point[0] + dx, point[1] + dy, point[2])
    return (point[0] + dx, point[1] + dy)


def translate_absolute_entity(absolute_entity: Dict, offset: Tuple[float, float]) -> Dict:
    """
    展開済みの絶対座標エンティティ（EntityExpander の出力）を、
    ベクトル (dx, dy) だけ平行移動した新しい辞書として返す（元は変更しない）。

    EntityExpander._apply_global_offset() が transform_point() の結果に
    offset を加算するのと数値的に等価な操作を、展開後のデータに対して
    事後的に行う。DXF の再パース・再展開（INSERT展開）は不要。

    平行移動の対象は COORDINATE_ATTRIBUTES に列挙された座標属性と
    'vertices'（LWPOLYLINE/LEADER の頂点群）のみ。'major_axis'（方向ベクトル）や
    'radius'/'height'/'rotation' 等のスカラー値は対象外
    （EntityExpander._apply_global_offset と同じ扱い）。

    オフセット補正の自動検出・手動指定の両方で使う（offset_detector.py に注入する
    translate_fn としても使われる）。
    """
    dx, dy = offset
    translated = dict(absolute_entity)
    attrs = dict(absolute_entity.get('attributes', {}))

    for attr_name in COORDINATE_ATTRIBUTES:
        if attr_name in attrs and attrs[attr_name] is not None:
            attrs[attr_name] = _translate_point(attrs[attr_name], dx, dy)

    if 'vertices' in attrs and attrs['vertices']:
        attrs['vertices'] = [_translate_point(v, dx, dy) for v in attrs['vertices']]

    for attr_name in POINT_LIST_ATTRIBUTES:
        if attrs.get(attr_name):
            attrs[attr_name] = [_translate_point(p, dx, dy) for p in attrs[attr_name]]

    if attrs.get(HATCH_PATHS_ATTRIBUTE):
        attrs[HATCH_PATHS_ATTRIBUTE] = [
            [_translate_point(p, dx, dy) for p in points] for points in attrs[HATCH_PATHS_ATTRIBUTE]]

    translated['attributes'] = attrs
    return translated


def get_paper_layout(doc):
    """比べるペーパースペース（PAPER_LAYOUT_NAME）のレイアウトを返す。無ければ None。"""
    try:
        if PAPER_LAYOUT_NAME in doc.layouts.names():
            return doc.layouts.get(PAPER_LAYOUT_NAME)
    except Exception as e:
        logger.warning(f"Failed to look up paper layout: {e}")
    return None


def _plain(value):
    """ezdxf の Vec3 などを tuple にする（ezdxf のオブジェクトを保持しないため）。"""
    if hasattr(value, 'x') and hasattr(value, 'y'):
        return (value.x, value.y, getattr(value, 'z', 0.0))
    return value


def extract_paper_setup(layout) -> Dict[str, Any]:
    """ペーパースペースのページ設定とビューポートを、ただの dict・list で取り出す。

    差分DXFにペーパースペースを作るときに写す情報。ezdxf のオブジェクトを持たないので、
    DXF の doc を捨ててからでも使え、PairFileCache に入れて複数ペアで共有してよい
    （読み取り専用）。

    Returns:
        {'page': {属性名: 値}（PAGE_SETUP_ATTRIBUTES のうち持っているもの）,
         'viewports': [{'center', 'width', 'height', 'view_center_point', 'view_height',
                        および VIEWPORT_EXTRA_ATTRIBUTES のうち持っているもの}, ...]}
        ビューポートは status 1（ペーパースペース自身の全体ビューポート）を除く。
        ビューポート別の凍結レイヤーは写さない（元のレイヤー名は差分DXFに無い）。
    """
    layout_dxf = layout.dxf_layout.dxf
    page = {}
    for name in PAGE_SETUP_ATTRIBUTES:
        if layout_dxf.hasattr(name):
            page[name] = _plain(layout_dxf.get(name))

    viewports = []
    for viewport in layout.query('VIEWPORT'):
        vdxf = viewport.dxf
        if vdxf.get('status', 0) == 1:
            continue
        item = {
            'center': _plain(vdxf.get('center')),
            'width': vdxf.get('width'),
            'height': vdxf.get('height'),
            'view_center_point': _plain(vdxf.get('view_center_point')),
            'view_height': vdxf.get('view_height'),
        }
        for name in VIEWPORT_EXTRA_ATTRIBUTES:
            if vdxf.hasattr(name):
                item[name] = _plain(vdxf.get(name))
        viewports.append(item)
    return {'page': page, 'viewports': viewports}


def _viewport_geometry(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """窓（extract_paper_setup() の viewports の1件）の、用紙上の枠・縮尺・映す中心を返す。

    枠 = center ± (width, height)/2（用紙の座標）、縮尺 = height / view_height、
    映す中心 = view_target_point + view_center_point（x, y。ICADSX は view_center_point が (0,0)）。
    大きさや view_height が 0 以下・欠けた窓は比べられないので None。
    """
    try:
        cx, cy = item['center'][0], item['center'][1]
        width, height = float(item['width']), float(item['height'])
        view_height = float(item['view_height'])
        if width <= 0 or height <= 0 or view_height <= 0:
            return None
        target = item.get('view_target_point') or (0.0, 0.0, 0.0)
        view_center = item.get('view_center_point') or (0.0, 0.0, 0.0)
        return {
            'frame': (cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2),
            'scale': height / view_height,
            'center': (target[0] + view_center[0], target[1] + view_center[1]),
        }
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def _frame_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    """2つの枠（x0, y0, x1, y1）の重なり ÷ 和。"""
    inter_w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    inter_h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = inter_w * inter_h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def compare_viewports(viewports_old: List[Dict[str, Any]], viewports_new: List[Dict[str, Any]],
                      offsets: List[Tuple[float, float]], tolerance: float) -> List[Dict[str, Any]]:
    """旧・新の窓を比べ、変更・削除・追加だけを返す（変わらない窓は含めない）。

    対応づけ: 用紙の枠の IoU が大きい順に貪欲に1対1（同点は並び順が小さい方を先に。下限
    VIEWPORT_MIN_IOU）。結ばれなかった旧の窓は 'old_only'、新の窓は 'new_only'。
    分類（'changed' の changes に、'縮尺'・'枠'・'範囲' の順で入る）:
      縮尺: 相対誤差が VIEWPORT_SCALE_RTOL を超えて違う
      枠: 用紙の枠の4辺のどれかが tolerance を超えて違う
      範囲: 映す中心が tolerance を超えて違い、かつ、offsets（旧＝新＋補正値の向きの補正値）の
            どれで動かしても旧の中心と一致しない（図形の移動に窓が追従しただけなら変更としない）

    Returns:
        [{'kind': 'changed'|'old_only'|'new_only', 'old': 枠 or None, 'new': 枠 or None,
          'changes': [...], 'scale_old': float, 'scale_new': float}, ...]  旧→新の並び順
    """
    geo_old = [(i, _viewport_geometry(v)) for i, v in enumerate(viewports_old)]
    geo_new = [(i, _viewport_geometry(v)) for i, v in enumerate(viewports_new)]
    geo_old = [(i, g) for i, g in geo_old if g is not None]
    geo_new = [(i, g) for i, g in geo_new if g is not None]

    candidates = []
    for oi, go in geo_old:
        for ni, gn in geo_new:
            score = _frame_iou(go['frame'], gn['frame'])
            if score >= VIEWPORT_MIN_IOU:
                candidates.append((-score, oi, ni))
    candidates.sort()
    used_old, used_new, pairs = set(), set(), {}
    for _, oi, ni in candidates:
        if oi in used_old or ni in used_new:
            continue
        used_old.add(oi)
        used_new.add(ni)
        pairs[oi] = ni

    new_by_index = dict(geo_new)
    results: List[Dict[str, Any]] = []
    for oi, go in geo_old:
        if oi not in pairs:
            results.append({'kind': 'old_only', 'old': go['frame'], 'new': None, 'changes': [],
                            'scale_old': go['scale'], 'scale_new': go['scale']})
            continue
        gn = new_by_index[pairs[oi]]
        changes = []
        if abs(go['scale'] / gn['scale'] - 1) > VIEWPORT_SCALE_RTOL:
            changes.append('縮尺')
        if any(abs(a - b) > tolerance for a, b in zip(go['frame'], gn['frame'])):
            changes.append('枠')

        def _same_center(shift):
            return (abs(go['center'][0] - (gn['center'][0] + shift[0])) <= tolerance
                    and abs(go['center'][1] - (gn['center'][1] + shift[1])) <= tolerance)

        if not _same_center((0.0, 0.0)) and not any(_same_center(offset) for offset in offsets):
            changes.append('範囲')
        if changes:
            results.append({'kind': 'changed', 'old': go['frame'], 'new': gn['frame'], 'changes': changes,
                            'scale_old': go['scale'], 'scale_new': gn['scale']})
    for ni, gn in geo_new:
        if ni not in used_new:
            results.append({'kind': 'new_only', 'old': None, 'new': gn['frame'], 'changes': [],
                            'scale_old': gn['scale'], 'scale_new': gn['scale']})
    return results


def _format_scale(scale: float) -> str:
    """縮尺の表記。1 以下は 1:N、1 を超えるときは N:1（N は小数2桁に丸めて末尾の0を除く）。"""
    def _trim(value):
        return f"{value:.2f}".rstrip('0').rstrip('.')
    return f"1:{_trim(1 / scale)}" if scale <= 1 else f"{_trim(scale)}:1"


def viewport_note(change: Dict[str, Any]) -> str:
    """compare_viewports() の1件に添える注記の文字。"""
    if change['kind'] == 'old_only':
        return 'ビューポート削除'
    if change['kind'] == 'new_only':
        return 'ビューポート追加'
    parts = []
    for name in change['changes']:
        if name == '縮尺':
            parts.append(f"縮尺 {_format_scale(change['scale_old'])}→{_format_scale(change['scale_new'])}")
        else:
            parts.append(name)
    return 'ビューポート変更: ' + '・'.join(parts)


class SignatureGenerator:
    """エンティティ署名生成専用クラス"""

    def __init__(self, transformer: CoordinateTransformer, debug: bool = False,
                 ignore_color: bool = False):
        self.transformer = transformer
        self.debug = debug
        # True の場合、署名に color を含めない。座標・形状（position・text・radius・
        # angle 等）が完全一致するのに color だけ異なるエンティティを UNCHANGED として
        # 扱いたい場合に使う（2026-07 追加。実データ EE2505-633-43E_vs_43D で、
        # 同一座標・同一形状の LINE/CIRCLE が改訂時の色分け（マーキング）だけで
        # DELETED+ADDED の334ペアに誤って見える、という報告を受けて対応。color は
        # 純粋な描画スタイル属性であり、height/radius/start_angle/end_angle のような
        # 幾何形状を表す属性ではないため、これだけを個別に除外可能にする）。
        self.ignore_color = ignore_color
    
    def create_absolute_entity_signature(self, absolute_entity: Dict) -> str:
        """絶対座標エンティティの署名生成"""
        try:
            entity_type = absolute_entity['dxftype']
            attrs = absolute_entity['attributes']
            
            signature_parts = [entity_type]
            
            # 主要位置情報
            position = None
            for pos_attr in ['insert', 'center', 'start', 'location']:
                if pos_attr in attrs:
                    position = attrs[pos_attr]
                    break
            
            line_points = self._canonical_line_points(entity_type, attrs)
            if line_points is not None:
                # LINE は端点の順に依らない（向きだけ逆の線は同じ図形）。位置は小さい方の端点
                signature_parts.append(f"pos_{line_points[0]}")
            elif position:
                normalized_pos = self.transformer.normalize_coordinate_with_context(position, entity_type)
                signature_parts.append(f"pos_{normalized_pos}")
            
            # INSERT位置情報は除外（絶対座標変換済みのため不要）
            # 同じ最終座標・属性の entities は INSERT 元に関係なく同一として扱う
            
            # テキスト内容
            text_content = absolute_entity.get('text_content')
            if text_content and text_content.strip():
                # MTEXT はフォーマットコード（\W 幅係数・\T 文字間隔・\A 揃え等）を
                # 除去してから署名に含める。これらは描画上の書式であり、改訂時に同一
                # ラベルでも僅かに再計算されることがある。生の text_content を使うと、
                # 見た目・文字内容が同一のラベルが新旧で別署名になり、DELETED+ADDED に
                # 大量誤判定される（diff_labels.xlsx は plain_mtext で同コードを除去済みの
                # ため「変化なし」と出るのに、差分DXFだけ大量の偽差分が出る不整合の原因。
                # 実データ EE6588-405C_vs_405B で確認: 偽の DELETED/ADDED 約313件が
                # フォーマットコード差に起因していた）。diff_labels と同じ
                # clean_mtext_format_codes を用いて両者の判定基準を揃える。
                if entity_type == 'MTEXT':
                    clean_text = clean_mtext_format_codes(text_content)
                else:
                    clean_text = text_content.strip().replace('\n', '').replace('\r', '')
                if clean_text:
                    signature_parts.append(f"text_{clean_text}")
            
            # ATTRIB固有情報
            if entity_type == 'ATTRIB':
                attrib_tag = absolute_entity.get('attrib_tag', '')
                signature_parts.append(f"tag_{attrib_tag}")
            
            # 重要な属性
            self._add_important_attributes(signature_parts, attrs, entity_type, absolute_entity)
            
            # ジオメトリ詳細
            self._add_geometry_details(signature_parts, entity_type, attrs, line_points)
            
            return "_".join(str(p) for p in signature_parts)
            
        except Exception as e:
            if self.debug:
                logger.debug(f"Error creating signature: {e}")
            return f"{entity_type}_error_{id(absolute_entity)}"
    
    def _canonical_line_points(self, entity_type: str, attrs: Dict):
        """LINE の端点を正規化し、小さい方を先にした (p, q) を返す（LINE 以外・端点が無いときは None）。

        始点・終点を入れ替えただけの線を同じ署名にするため（2026-12-17。補正値で一致するはずの線が
        向きだけ逆で外れていた）。始点 ≤ 終点の線は、署名の文字列が従来と完全に同じになる。
        """
        if entity_type != 'LINE' or 'start' not in attrs or 'end' not in attrs:
            return None
        start = self.transformer.normalize_coordinate_with_context(attrs['start'], entity_type)
        end = self.transformer.normalize_coordinate_with_context(attrs['end'], entity_type)
        return (start, end) if start <= end else (end, start)

    def _add_important_attributes(self, signature_parts: List, attrs: Dict,
                                entity_type: str, absolute_entity: Dict):
        """重要な属性を署名に追加"""
        important_attrs = ['color', 'height', 'radius', 'start_angle', 'end_angle']
        if self.ignore_color:
            important_attrs = [a for a in important_attrs if a != 'color']

        for attr_name in important_attrs:
            if attr_name in attrs:
                value = attrs[attr_name]
                if isinstance(value, (int, float)):
                    if attr_name in ['height', 'radius'] and absolute_entity.get('scale_factors'):
                        tolerance = self.transformer.tolerance_config.get_tolerance_for_entity(
                            entity_type, attr_name) * 2
                    else:
                        tolerance = self.transformer.tolerance_config.get_tolerance_for_entity(
                            entity_type, attr_name)
                    value = self.transformer.normalize_coordinate_precise(float(value), tolerance)
                signature_parts.append(f"{attr_name}_{value}")
        
        # 回転角度の特別処理
        if 'rotation' in attrs:
            rotation = attrs['rotation']
            if isinstance(rotation, (int, float)):
                normalized_rotation = float(rotation) % (2 * math.pi)
                angle_tolerance = self.transformer.tolerance_config.angle_tolerance
                normalized_rotation = self.transformer.normalize_coordinate_precise(
                    normalized_rotation, math.radians(angle_tolerance))
                signature_parts.append(f"rotation_{normalized_rotation}")
    
    def _add_geometry_details(self, signature_parts: List, entity_type: str, attrs: Dict,
                              line_points=None):
        """ジオメトリ詳細（種類ごとの形）を署名に追加する。種類は `_GEOMETRY_SIGNERS` の表で引く。

        `line_points` は呼び出し側が `_canonical_line_points()` で求めた LINE の正規化した端点
        （同じ丸めを2回しないため。None なら自分で求める）。表に無い種類は何も足さない。
        """
        signer = self._GEOMETRY_SIGNERS.get(entity_type)
        if signer is not None:
            signer(self, signature_parts, entity_type, attrs, line_points)

    # ⚠️ 各 `_sign_*` は先頭のガード条件（必要な属性が無ければ何も足さない）と、足す文字列の形・順番を
    # 変えてはいけない。署名が1文字でも変わると、全図面の一致の判定が変わる。

    def _sign_line(self, signature_parts, entity_type, attrs, line_points):
        if 'start' in attrs and 'end' in attrs:
            start, end = line_points if line_points is not None else self._canonical_line_points(entity_type, attrs)
            signature_parts.append(f"line_{start}_{end}")

    def _sign_circle(self, signature_parts, entity_type, attrs, line_points):
        if 'center' in attrs and 'radius' in attrs:
            center = self.transformer.normalize_coordinate_with_context(attrs['center'], entity_type)
            radius = self.transformer.normalize_coordinate_precise(
                attrs['radius'], self.transformer.tolerance_config.length_tolerance)
            signature_parts.append(f"circle_{center}_{radius}")

    def _sign_arc(self, signature_parts, entity_type, attrs, line_points):
        if 'center' in attrs:
            center = self.transformer.normalize_coordinate_with_context(attrs['center'], entity_type)
            radius = self.transformer.normalize_coordinate_precise(
                attrs.get('radius', 0), self.transformer.tolerance_config.length_tolerance)
            start_angle = self.transformer.normalize_coordinate_precise(
                attrs.get('start_angle', 0),
                math.radians(self.transformer.tolerance_config.angle_tolerance))
            end_angle = self.transformer.normalize_coordinate_precise(
                attrs.get('end_angle', 0),
                math.radians(self.transformer.tolerance_config.angle_tolerance))
            signature_parts.append(f"arc_{center}_{radius}_{start_angle}_{end_angle}")

    def _sign_ellipse(self, signature_parts, entity_type, attrs, line_points):
        if 'center' in attrs:
            center = self.transformer.normalize_coordinate_with_context(attrs['center'], entity_type)
            major_axis = self.transformer.normalize_coordinate_with_context(
                attrs.get('major_axis', (1, 0, 0)), entity_type)
            ratio = self.transformer.normalize_coordinate_precise(
                attrs.get('ratio', 1.0), self.transformer.tolerance_config.length_tolerance)
            start_param = self.transformer.normalize_coordinate_precise(
                attrs.get('start_param', 0.0),
                math.radians(self.transformer.tolerance_config.angle_tolerance))
            end_param = self.transformer.normalize_coordinate_precise(
                attrs.get('end_param', 2 * math.pi),
                math.radians(self.transformer.tolerance_config.angle_tolerance))
            signature_parts.append(f"ellipse_{center}_{major_axis}_{ratio}_{start_param}_{end_param}")

    def _sign_vertices(self, signature_parts, entity_type, attrs, line_points):
        """LWPOLYLINE / LEADER: 最初の5頂点だけを署名に入れる。"""
        if 'vertices' in attrs:
            vertices = attrs['vertices']
            if vertices:
                normalized_vertices = []
                for vertex in vertices[:5]:  # 最初の5頂点のみ
                    if len(vertex) >= 2:
                        norm_vertex = self.transformer.normalize_coordinate_with_context(
                            (vertex[0], vertex[1]), entity_type)
                        normalized_vertices.append(norm_vertex)
                if normalized_vertices:
                    signature_parts.append(f"{entity_type.lower()}_vertices_{normalized_vertices}")

    def _sign_solid(self, signature_parts, entity_type, attrs, line_points):
        """SOLID / TRACE: 4頂点（無い頂点は飛ばす）。"""
        corners = [self.transformer.normalize_coordinate_with_context(attrs[k], entity_type)
                   for k in ('vtx0', 'vtx1', 'vtx2', 'vtx3') if attrs.get(k) is not None]
        signature_parts.append(f"{entity_type.lower()}_{corners}")

    def _sign_spline(self, signature_parts, entity_type, attrs, line_points):
        points = attrs.get('control_points') or attrs.get('fit_points') or []
        normalized = [self.transformer.normalize_coordinate_with_context((p[0], p[1]), entity_type)
                      for p in points]
        signature_parts.append(f"spline_{attrs.get('degree')}_{normalized}")

    def _sign_hatch(self, signature_parts, entity_type, attrs, line_points):
        # 境界は「外接四角形（左下・右上）＋点集合の凸包の面積」で表す。
        # 境界の点数・点の順・つなぎ方（同じ点を余分に通る、自己交差する）が違うだけのハッチを同じ図形にするため。
        # 境界の多角形そのものの面積は、つなぎ方が違うと変わるので使わない。境界の順にも依らない
        paths = attrs.get(HATCH_PATHS_ATTRIBUTE) or []
        normalize = self.transformer.normalize_coordinate_with_context
        shapes = []
        for points in paths:
            xy = [(float(p[0]), float(p[1])) for p in points]
            if not xy:
                continue
            lower_left = normalize((min(x for x, _ in xy), min(y for _, y in xy)), entity_type)
            upper_right = normalize((max(x for x, _ in xy), max(y for _, y in xy)), entity_type)
            shapes.append((lower_left, upper_right, round(_convex_hull_area(xy), 1)))
        shapes.sort()
        fill = 'solid' if attrs.get('solid_fill') else attrs.get('pattern_name')
        signature_parts.append(f"hatch_{fill}_{shapes}")

    # 図形の種類 → 署名に足す形を作る関数。署名に形を入れない種類は、同じ種類が全部1つの署名に潰れる
    # （docs/DIFF_ENGINE.md「図形の種類を足すとき」）。クラス本体の中で作る表なので、呼ぶときに self を渡す。
    _GEOMETRY_SIGNERS = {
        'LINE': _sign_line,
        'CIRCLE': _sign_circle,
        'ARC': _sign_arc,
        'ELLIPSE': _sign_ellipse,
        'LWPOLYLINE': _sign_vertices,
        'LEADER': _sign_vertices,
        'SOLID': _sign_solid,
        'TRACE': _sign_solid,
        'SPLINE': _sign_spline,
        'HATCH': _sign_hatch,
    }


def _convex_hull_area(points: List[Tuple[float, float]]) -> float:
    """点集合の凸包の面積を返す（Andrew の monotone chain。点が3つ未満・一直線上なら 0.0）。

    ハッチ境界の署名に使う。点の順・重複・つなぎ方に依らず、平行移動しても値は変わらない。
    """
    unique = sorted(set(points))
    if len(unique) < 3:
        return 0.0

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: List[Tuple[float, float]] = []
    for point in unique:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], point) <= 0:
            lower.pop()
        lower.append(point)
    upper: List[Tuple[float, float]] = []
    for point in reversed(unique):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], point) <= 0:
            upper.pop()
        upper.append(point)
    hull = lower[:-1] + upper[:-1]
    area = 0.0
    for (x1, y1), (x2, y2) in zip(hull, hull[1:] + hull[:1]):
        area += x1 * y2 - x2 * y1
    return abs(area) / 2


def extract_linetype_patterns(doc) -> Dict[str, Tuple[List[float], str]]:
    """ドキュメントのLTYPEテーブルから簡易線種パターンを抽出する。

    出力DXF（ezdxf.new('R2018', setup=True)）のLTYPEテーブルには ByLayer/ByBlock/
    Continuous と一般的な線種（DASHED/CENTER/PHANTOM等）しか含まれず、HIDDEN等
    CADベンダー固有の線種は含まれない。差分抽出時にそのままコピーした
    'linetype'属性がテーブルに存在しないと、出力ファイルがAutoCAD/DWG TrueView
    で「無効なファイル」として開けなくなる（ezdxfの読み込みは寛容で検出しない）。
    元ファイルの定義をその場で保持しておき、出力時に同名・同パターンで
    テーブルへ追加できるようにする（未使用の線種は追加しないためファイルサイズへの
    影響は最小限）。
    """
    patterns: Dict[str, Tuple[List[float], str]] = {}
    for lt in doc.linetypes:
        name = lt.dxf.name
        if name in ('ByLayer', 'ByBlock', 'Continuous'):
            continue
        try:
            tags = lt.pattern_tags.tags
            total = next((t.value for t in tags if t.code == 40), 0.0)
            elements = [t.value for t in tags if t.code == 49]
            if elements:
                patterns[name] = ([float(total)] + [float(v) for v in elements],
                                   lt.dxf.get('description', ''))
        except Exception:
            continue
    return patterns


class DiffAnalyzer:
    """差分検出専用クラス"""

    def __init__(self, signature_generator: SignatureGenerator, debug: bool = False):
        self.signature_generator = signature_generator
        self.debug = debug
    
    def generate_enhanced_hash(self, entity_data: Dict) -> Optional[str]:
        """改善されたハッシュ生成"""
        if entity_data is None:
            return None
        
        try:
            signature = entity_data.get('absolute_signature', '')
            if signature:
                hash_value = hashlib.sha256(signature.encode('utf-8')).hexdigest()
            else:
                json_str = json.dumps(entity_data, sort_keys=True, ensure_ascii=False, 
                                    separators=(',', ':'), default=str)
                hash_value = hashlib.sha256(json_str.encode('utf-8')).hexdigest()
            
            return hash_value
            
        except Exception as e:
            logger.warning(f"Failed to generate hash: {e}")
            return None
    
    def create_entity_data_from_absolute(self, absolute_entity: Dict) -> Optional[Dict]:
        """絶対座標エンティティからハッシュ用データ作成"""
        try:
            absolute_signature = self.signature_generator.create_absolute_entity_signature(absolute_entity)
            
            entity_data = {
                'dxftype': absolute_entity['dxftype'],
                'absolute_signature': absolute_signature,
                'attributes': absolute_entity['attributes'],
                'text_content': absolute_entity.get('text_content'),
                'is_transformed': absolute_entity.get('is_transformed', False)
            }
            
            if absolute_entity['dxftype'] == 'ATTRIB':
                if 'attrib_tag' in absolute_entity:
                    entity_data['attrib_tag'] = absolute_entity['attrib_tag']
            
            if 'insert_info' in absolute_entity:
                entity_data['insert_info'] = absolute_entity['insert_info']
            
            return entity_data
            
        except Exception as e:
            logger.warning(f"Error creating entity data: {e}")
            return None
    
    def extract_entities_from_doc(self, doc, doc_label: str, expander: EntityExpander,
                                  layout=None) -> Tuple[Dict[str, List], Dict[str, Dict], Dict[str, Set[str]], Dict[str, Tuple[List[float], str]]]:
        """ドキュメントからエンティティを抽出（layout が None ならモデル空間、
        ペーパースペースのレイアウトを渡せばそのレイアウト）"""
        entities_by_hash = defaultdict(list)
        hash_to_entity_data = {}
        hash_to_locations = defaultdict(set)
        linetype_patterns = extract_linetype_patterns(doc)

        absolute_entities = expander.expand_insert_entities(doc, doc_label, layout=layout)
        
        for absolute_entity in absolute_entities:
            try:
                entity_data = self.create_entity_data_from_absolute(absolute_entity)
                if entity_data:
                    entity_hash = self.generate_enhanced_hash(entity_data)
                    if entity_hash:
                        if absolute_entity.get('is_direct_modelspace'):
                            location = 'modelspace'
                        else:
                            insert_info = absolute_entity.get('insert_info', {})
                            block_name = insert_info.get('block_name', 'unknown')
                            location = f"expanded_from_{block_name}"
                        
                        virtual_entity = {
                            'data': entity_data,
                            'absolute_entity': absolute_entity
                        }
                        
                        entities_by_hash[entity_hash].append((location, virtual_entity))
                        hash_to_entity_data[entity_hash] = entity_data
                        hash_to_locations[entity_hash].add(location)
                        
            except Exception as e:
                logger.warning(f"Error processing entity: {e}")

        return entities_by_hash, hash_to_entity_data, hash_to_locations, linetype_patterns


class LayerConfig:
    """レイヤー設定クラス

    差分DXFは5レイヤー構成: ADDED / DELETED / UNCHANGED / UNCHANGED_OFFSET_OLD /
    UNCHANGED_OFFSET_NEW。各図形はちょうど1つのレイヤーに入り、複製は持たない。
    外部CADソフトでは、レイヤーを組み合わせて旧図・新図を見る
    （旧図 = DELETED + UNCHANGED + UNCHANGED_OFFSET_OLD、
    新図 = ADDED + UNCHANGED + UNCHANGED_OFFSET_NEW、差分のみ = ADDED + DELETED）。
    色はレイヤーに持たせ、図形は BYLAYER（`OutputGenerator` 参照）。
    """

    def __init__(self, deleted_color: int = 6, added_color: int = 4, unchanged_color: int = 7,
                 unchanged_offset_old_color: int = 8, unchanged_offset_new_color: int = 9):
        self.layer_settings = {
            'DELETED': {
                'name': 'DELETED',
                'color': deleted_color,  # デフォルト: マゼンタ
                'description': 'Entities present in file OLD but not in file NEW (file OLD coordinates)'
            },
            'ADDED': {
                'name': 'ADDED',
                'color': added_color,  # デフォルト: シアン
                'description': 'Entities present in file NEW but not in file OLD (file NEW coordinates)'
            },
            'UNCHANGED': {
                'name': 'UNCHANGED',
                'color': unchanged_color,  # デフォルト: 白/黒
                'description': 'Entities present in both files (single copy; content is identical regardless of source file)'
            },
            'UNCHANGED_OFFSET_OLD': {
                'name': 'UNCHANGED_OFFSET_OLD',
                'color': unchanged_offset_old_color,  # デフォルト: 濃灰
                'description': 'Entities matched after offset compensation (drawn at file OLD coordinates)'
            },
            'UNCHANGED_OFFSET_NEW': {
                'name': 'UNCHANGED_OFFSET_NEW',
                'color': unchanged_offset_new_color,  # デフォルト: 明灰
                'description': 'Entities matched after offset compensation (drawn at file NEW coordinates)'
            },
        }

    def get_layer_name(self, diff_type: str) -> str:
        """差分タイプからレイヤー名を取得"""
        return self.layer_settings.get(diff_type.upper(), {}).get('name', '0')

    def get_layer_color(self, diff_type: str) -> int:
        """差分タイプからレイヤー色を取得"""
        return self.layer_settings.get(diff_type.upper(), {}).get('color', 256)


class OutputGenerator:
    """出力生成専用クラス"""
    
    def __init__(self, transformer: CoordinateTransformer, layer_config: LayerConfig, debug: bool = False):
        self.transformer = transformer
        self.layer_config = layer_config
        self.debug = debug
        self.excluded_attributes = {
            'handle', 'owner', 'reactors', 'dictionary', 'extension_dict',
            'objectid', 'uuid', 'app_data', 'doc', 'entitydb', 'is_alive',
            'is_virtual', 'is_copy', 'soft_pointer_ids', 'hard_pointer_ids'
        }
        # 出力ドキュメントのLTYPEテーブルに追加済みの線種名（再追加を避けるためのキャッシュ）
        self._registered_linetypes: Set[str] = set()

    # 色番号より優先される色の属性。出力図形に写すと BYLAYER にならないので写さない
    _COLOR_OVERRIDE_ATTRIBUTES = frozenset({'true_color', 'color_name'})

    def _ensure_linetype_defined(self, target_space, linetype_name: Optional[str],
                                  source_patterns: Optional[Dict[str, Tuple[List[float], str]]]):
        """エンティティが参照する線種が出力ドキュメントのLTYPEテーブルに無い場合、
        元ファイルから取得したパターンで1回だけ追加する（ダングリング参照によるAutoCAD/
        DWG TrueViewでの読み込みエラーを防止。未使用の線種は追加しないためファイル
        サイズへの影響は使用された線種分のみ）。"""
        if not linetype_name or linetype_name in self._registered_linetypes:
            return
        self._registered_linetypes.add(linetype_name)
        try:
            doc = target_space.doc
            if linetype_name in doc.linetypes:
                return
            info = (source_patterns or {}).get(linetype_name)
            if info:
                pattern, description = info
                doc.linetypes.add(linetype_name, pattern=pattern, description=description)
        except Exception as e:
            logger.warning(f"Failed to register linetype '{linetype_name}': {e}")

    @staticmethod
    def _basic_dxfattribs(attrs: Dict, layer_name: str) -> Dict:
        """画層・色（BYLAYER）・線の太さ・線種だけの dxfattribs（展開時に詰めた非DXF属性を渡さない）。"""
        dxfattribs = {'layer': layer_name, 'color': BYLAYER}
        for key in ('lineweight', 'linetype'):
            if attrs.get(key) is not None:
                dxfattribs[key] = attrs[key]
        return dxfattribs

    def create_entity_from_absolute(self, absolute_entity: Dict, target_space, layer_name: str,
                                     source_linetypes: Optional[Dict[str, Tuple[List[float], str]]] = None) -> bool:
        """絶対座標エンティティから実際のDXFエンティティを作成（レイヤー指定）

        色は常に BYLAYER（レイヤーの色に従う）。元図形の色番号・`true_color`・`color_name`
        は写さない（RGB や色名が残ると色番号より優先され、BYLAYER にならないため）。
        種類ごとの書き出しは `_ENTITY_WRITERS` の表で引く。書けなかったとき（頂点が足りない等）は False。"""
        try:
            entity_type = absolute_entity['dxftype']
            attrs = absolute_entity['attributes']

            dxfattribs = {k: v for k, v in attrs.items()
                         if k not in self.excluded_attributes and k not in self._COLOR_OVERRIDE_ATTRIBUTES
                         and v is not None}

            # レイヤーと色（BYLAYER）を設定
            dxfattribs['layer'] = layer_name
            dxfattribs['color'] = BYLAYER
            self._ensure_linetype_defined(target_space, dxfattribs.get('linetype'), source_linetypes)

            writer = self._ENTITY_WRITERS.get(entity_type, OutputGenerator._write_unsupported)
            return writer(self, target_space, absolute_entity, attrs, dxfattribs, layer_name)

        except Exception as e:
            if self.debug:
                logger.debug(f"Error creating entity {entity_type}: {e}")
            return False

    # 種類ごとの書き出し。引数は (対象の空間, 絶対座標エンティティ, その属性, 共通の dxfattribs, レイヤー名)。
    # 書いたら True、書けなければ False を返す（例外は create_entity_from_absolute が False にする）。

    def _write_line(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        start = attrs.get('start', (0, 0, 0))
        end = attrs.get('end', (1, 1, 0))
        target_space.add_line(start=start, end=end, dxfattribs=dxfattribs)
        return True

    def _write_circle(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        center = attrs.get('center', (0, 0, 0))
        radius = attrs.get('radius', 1.0)
        target_space.add_circle(center=center, radius=radius, dxfattribs=dxfattribs)
        return True

    def _write_arc(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        center = attrs.get('center', (0, 0, 0))
        radius = attrs.get('radius', 1.0)
        start_angle = attrs.get('start_angle', 0.0)
        end_angle = attrs.get('end_angle', 90.0)
        target_space.add_arc(center=center, radius=radius,
                             start_angle=start_angle, end_angle=end_angle,
                             dxfattribs=dxfattribs)
        return True

    def _write_ellipse(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        center = attrs.get('center', (0, 0, 0))
        major_axis = attrs.get('major_axis', (1, 0, 0))
        ratio = attrs.get('ratio', 1.0)
        start_param = attrs.get('start_param', 0.0)
        end_param = attrs.get('end_param', 2 * math.pi)

        # ELLIPSE パラメータの検証と修正
        if ratio <= 0:
            ratio = 1.0
            logger.warning(f"Invalid ELLIPSE ratio {attrs.get('ratio')}, using default 1.0")

        # major_axis がゼロベクトルかチェック
        if isinstance(major_axis, (list, tuple)) and len(major_axis) >= 2:
            if abs(major_axis[0]) < 1e-10 and abs(major_axis[1]) < 1e-10:
                major_axis = (1, 0, 0)
                logger.warning("Zero major_axis detected, using default (1,0,0)")

        try:
            target_space.add_ellipse(center=center, major_axis=major_axis,
                                     ratio=ratio, start_param=start_param,
                                     end_param=end_param, dxfattribs=dxfattribs)
        except Exception as ellipse_error:
            logger.warning(f"Failed to create ELLIPSE: {ellipse_error}")
            logger.warning(f"ELLIPSE params - center: {center}, major_axis: {major_axis}, ratio: {ratio}")
            # フォールバック: 円として作成
            try:
                # major_axis の長さを半径として使用
                if isinstance(major_axis, (list, tuple)) and len(major_axis) >= 2:
                    radius = math.sqrt(major_axis[0]**2 + major_axis[1]**2)
                else:
                    radius = 1.0
                target_space.add_circle(center=center, radius=radius, dxfattribs=dxfattribs)
                logger.info(f"ELLIPSE converted to CIRCLE with radius {radius}")
            except Exception as circle_error:
                logger.error(f"Failed to create fallback CIRCLE for ELLIPSE: {circle_error}")
                return False
        return True

    def _write_text(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        text_content = absolute_entity.get('text_content', '')
        insert_pos = attrs.get('insert', (0, 0, 0))
        text_attrs = dxfattribs.copy()
        text_attrs['insert'] = insert_pos
        target_space.add_text(text=text_content, dxfattribs=text_attrs)
        return True

    def _write_mtext(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        text_content = absolute_entity.get('text_content', '')
        insert_pos = attrs.get('insert', (0, 0, 0))
        text_attrs = dxfattribs.copy()
        text_attrs['insert'] = insert_pos
        target_space.add_mtext(text=text_content, dxfattribs=text_attrs)
        return True

    def _write_attrib(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        """ブロックの属性値は、見える文字（TEXT）として書く（値が空ならタグを `[タグ]` で示す）。"""
        text_content = absolute_entity.get('text_content', '')
        attrib_tag = absolute_entity.get('attrib_tag', '')
        insert_pos = attrs.get('insert', (0, 0, 0))

        display_text = text_content if text_content else f"[{attrib_tag}]"
        text_height = dxfattribs.get('height', 2.5)

        target_space.add_text(
            text=display_text,
            dxfattribs={
                'layer': layer_name,
                'insert': insert_pos,
                'height': text_height,
                'rotation': dxfattribs.get('rotation', 0.0),
                'color': BYLAYER,
                'style': dxfattribs.get('style', 'Standard')
            }
        )
        return True

    def _write_point(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        location = attrs.get('location', (0, 0, 0))
        target_space.add_point(location=location, dxfattribs=dxfattribs)
        return True

    def _write_leader(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        vertices = attrs.get('vertices', [])
        vertex_points = [(v[0], v[1]) for v in vertices if len(v) >= 2]
        if len(vertex_points) < 2:
            return False
        leader_attrs = {'layer': layer_name, 'color': BYLAYER}
        if 'lineweight' in attrs and attrs['lineweight'] is not None:
            leader_attrs['lineweight'] = attrs['lineweight']
        # dimstyle='Standard' は ezdxf.new(setup=True) で常に用意される
        target_space.add_leader(vertices=vertex_points, dimstyle='Standard',
                                dxfattribs=leader_attrs)
        return True

    def _write_lwpolyline(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        vertices = attrs.get('vertices', [])
        if vertices:
            vertex_points = [(v[0], v[1]) for v in vertices if len(v) >= 2]
            if vertex_points:
                new_entity = target_space.add_lwpolyline(points=vertex_points)
                new_entity.dxf.layer = layer_name
                new_entity.dxf.color = BYLAYER
                if 'lineweight' in attrs and attrs['lineweight'] is not None:
                    try:
                        new_entity.dxf.lineweight = attrs['lineweight']
                    except Exception:
                        pass
                # flags bit 0 = closed; respect original state
                if attrs.get('flags', 0) & 1:
                    new_entity.close()
        return True

    def _write_solid_or_trace(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        entity_type = absolute_entity['dxftype']
        corners = [attrs.get(k) for k in ('vtx0', 'vtx1', 'vtx2', 'vtx3')]
        corners = [c for c in corners if c is not None]
        if len(corners) < 3:
            return False
        add = target_space.add_solid if entity_type == 'SOLID' else target_space.add_trace
        new_entity = add([c[:2] for c in corners[:3]], dxfattribs=self._basic_dxfattribs(attrs, layer_name))
        # DXF の頂点順（ジグザグ順）をそのまま写す
        for i, corner in enumerate(corners[:4]):
            new_entity.dxf.set(f'vtx{i}', corner)
        return True

    def _write_spline(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        control_points = attrs.get('control_points') or []
        fit_points = attrs.get('fit_points') or []
        if not control_points and not fit_points:
            return False
        new_entity = target_space.add_spline(dxfattribs=self._basic_dxfattribs(attrs, layer_name))
        new_entity.dxf.degree = int(attrs.get('degree', 3))
        if control_points:
            new_entity.control_points = control_points
            if attrs.get('knots'):
                new_entity.knots = attrs['knots']
            if attrs.get('weights'):
                new_entity.weights = attrs['weights']
        if fit_points:
            new_entity.fit_points = fit_points
        new_entity.dxf.flags = int(attrs.get('flags', 0))
        return True

    def _write_hatch(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        paths = attrs.get(HATCH_PATHS_ATTRIBUTE) or []
        if not paths:
            return False
        new_entity = target_space.add_hatch(color=BYLAYER,
                                            dxfattribs=self._basic_dxfattribs(attrs, layer_name))
        pattern_name = attrs.get('pattern_name') or 'SOLID'
        if attrs.get('solid_fill') or pattern_name.upper() == 'SOLID':
            new_entity.set_solid_fill(color=BYLAYER)
        else:
            try:
                new_entity.set_pattern_fill(pattern_name, color=BYLAYER,
                                            angle=float(attrs.get('pattern_angle', 0.0)),
                                            scale=float(attrs.get('pattern_scale', 1.0)))
            except Exception:
                new_entity.set_pattern_fill('ANSI31', color=BYLAYER,
                                            angle=float(attrs.get('pattern_angle', 0.0)),
                                            scale=float(attrs.get('pattern_scale', 1.0)))
        for points in paths:
            new_entity.paths.add_polyline_path([(p[0], p[1]) for p in points], is_closed=True)
        return True

    def _write_unsupported(self, target_space, absolute_entity, attrs, dxfattribs, layer_name) -> bool:
        """対応していない種類は、図形の代わりに `[種類名]` の文字を書く（種類が欠けたことに気づけるように）。"""
        entity_type = absolute_entity['dxftype']
        insert_pos = attrs.get('insert', attrs.get('center', (0, 0, 0)))
        target_space.add_text(
            text=f"[{entity_type}]",
            dxfattribs={
                'layer': layer_name,
                'insert': insert_pos,
                'height': 2.5,
                'color': BYLAYER
            }
        )
        return True

    # 図形の種類 → 書き出す関数。表に無い種類は `_write_unsupported`。種類を足したら、
    # 局所属性・変換・平行移動・署名も要る（docs/DIFF_ENGINE.md「図形の種類を足すとき」）。
    # クラス本体の中で作る表なので、呼ぶときに self を渡す。
    _ENTITY_WRITERS = {
        'LINE': _write_line,
        'CIRCLE': _write_circle,
        'ARC': _write_arc,
        'ELLIPSE': _write_ellipse,
        'TEXT': _write_text,
        'MTEXT': _write_mtext,
        'ATTRIB': _write_attrib,
        'POINT': _write_point,
        'LEADER': _write_leader,
        'LWPOLYLINE': _write_lwpolyline,
        'SOLID': _write_solid_or_trace,
        'TRACE': _write_solid_or_trace,
        'SPLINE': _write_spline,
        'HATCH': _write_hatch,
    }

    def _ensure_japanese_text_compatibility(self, output_file: str):
        """日本語テキストの互換性を確保"""
        try:
            # DXF R2018+ はネイティブでUTF-8をサポートするため、
            # ファイルがUTF-8で正しく保存されていることを確認
            with open(output_file, 'rb') as f:
                content = f.read()
            
            # UTF-8として読み込み、正常に読み込めることを確認
            try:
                text_content = content.decode('utf-8')
                # UTF-8で正常に読み込める場合は何もしない
                logger.info("DXF file successfully uses UTF-8 encoding for Japanese text")
                return
            except UnicodeDecodeError:
                # UTF-8で読めない場合のみ修正を試行
                logger.warning("DXF file encoding issue detected, attempting to fix")
                
                # エラー許容でUTF-8として読み込み
                text_content = content.decode('utf-8', errors='replace')
                
                # UTF-8で再保存
                with open(output_file, 'w', encoding='utf-8') as f:
                    f.write(text_content)
                    
        except Exception as e:
            logger.warning(f"Error ensuring Japanese text compatibility: {e}")
            # エラーの場合は元のファイルをそのまま使用
    
    @staticmethod
    def _create_paper_layout(new_doc, setup: Dict[str, Any]):
        """差分DXFにペーパースペースのレイアウト（PAPER_LAYOUT_NAME）を作り、ページ設定と
        ビューポートを setup（extract_paper_setup() の結果）から写して、そのレイアウトを返す。

        ビューポートは VIEWPORT_LAYER_NAME のレイヤー（表示 ON・印刷しない）に置く。
        差分DXFのモデル空間は新図面と同じ座標なので、新図面のビューポートをそのまま写せば
        差分の図形が紙の上の配置・縮尺で映る。
        """
        layout = new_doc.layouts.new(PAPER_LAYOUT_NAME)
        page = setup.get('page', {})
        if 'paper_width' in page and 'paper_height' in page:
            layout.page_setup(
                size=(page['paper_width'], page['paper_height']),
                margins=(page.get('top_margin', 0.0), page.get('right_margin', 0.0),
                         page.get('bottom_margin', 0.0), page.get('left_margin', 0.0)),
                units='mm',
                offset=(page.get('plot_origin_x_offset', 0.0), page.get('plot_origin_y_offset', 0.0)))
        for name in ('limmin', 'limmax'):
            if name in page:
                layout.dxf_layout.dxf.set(name, page[name])

        viewports = setup.get('viewports', [])
        if viewports or VIEWPORT_LAYER_NAME in new_doc.layers:
            # ezdxf がレイアウトを作るときに同名のレイヤーを作ることがあるので、既にあっても
            # 「表示 ON・印刷しない」にそろえる
            if VIEWPORT_LAYER_NAME in new_doc.layers:
                viewport_layer = new_doc.layers.get(VIEWPORT_LAYER_NAME)
            else:
                viewport_layer = new_doc.layers.add(VIEWPORT_LAYER_NAME)
            viewport_layer.dxf.plot = 0
            viewport_layer.on()
        for item in viewports:
            viewport = layout.add_viewport(
                center=item['center'], size=(item['width'], item['height']),
                view_center_point=item['view_center_point'], view_height=item['view_height'],
                dxfattribs={'layer': VIEWPORT_LAYER_NAME})
            for name in VIEWPORT_EXTRA_ATTRIBUTES:
                if name in item:
                    viewport.dxf.set(name, item[name])
        return layout

    def _write_viewport_changes(self, layout, changes: List[Dict[str, Any]]):
        """変わった窓の枠（旧は DELETED・新は ADDED の閉じた LWPOLYLINE）と注記（TEXT）を書く。

        図形の件数・署名の集合には入れない（出力にだけ書く）。色は BYLAYER（color・true_color を
        設定しない）。注記は、新の枠（無ければ旧の枠）の左上に置く。
        """
        deleted_layer = self.layer_config.get_layer_name('DELETED')
        added_layer = self.layer_config.get_layer_name('ADDED')

        def _frame(frame, layer):
            x0, y0, x1, y1 = frame
            layout.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True,
                                  dxfattribs={'layer': layer})

        for change in changes:
            if change['old'] is not None:
                _frame(change['old'], deleted_layer)
            if change['new'] is not None:
                _frame(change['new'], added_layer)
            note_frame = change['new'] if change['new'] is not None else change['old']
            note_layer = added_layer if change['new'] is not None else deleted_layer
            text = layout.add_text(viewport_note(change), height=VIEWPORT_NOTE_HEIGHT,
                                   dxfattribs={'layer': note_layer, 'style': 'Standard'})
            text.set_placement((note_frame[0], note_frame[3] + VIEWPORT_NOTE_GAP))

    def create_diff_dxf(self, entities_old: Dict, entities_new: Dict,
                        deleted_hashes: Set[str], added_hashes: Set[str],
                        common_hashes: Set[str], output_file: str,
                        linetype_patterns_old: Optional[Dict[str, Tuple[List[float], str]]] = None,
                        linetype_patterns_new: Optional[Dict[str, Tuple[List[float], str]]] = None,
                        unchanged_offset_old_hashes: Optional[Set[str]] = None,
                        unchanged_offset_new_hashes: Optional[Set[str]] = None,
                        paper: Optional[Dict[str, Any]] = None):
        """差分DXFファイルを作成（5レイヤー構成: ADDED / DELETED / UNCHANGED /
        UNCHANGED_OFFSET_OLD / UNCHANGED_OFFSET_NEW）

        各図形はちょうど1つのレイヤーに入る（複製しない）。外部CADソフトでは
        レイヤーを組み合わせて見る: 旧図 = DELETED + UNCHANGED + UNCHANGED_OFFSET_OLD、
        新図 = ADDED + UNCHANGED + UNCHANGED_OFFSET_NEW、差分のみ = ADDED + DELETED。
        図形の色は BYLAYER で、色はレイヤー側に持たせる（CADでレイヤーの色を
        変えれば表示の色を変えられる）。
        開いた直後は UNCHANGED_OFFSET_OLD だけ非表示（新図面＋削除部分が見える）。
        UNCHANGED は entities_old の実体から1回だけ描画する（OLD/NEWどちらの
        由来かは座標が同一のため区別する意味がなく、1レイヤーに統合している）。

        Args:
            linetype_patterns_old/linetype_patterns_new: 元ファイルのLTYPEテーブル
                から抽出した線種パターン（extract_linetype_patterns()参照）。
                DXF-diff-manager独自の機能——ダングリング線種参照による
                AutoCAD/DWG TrueViewでの読み込みエラーを防止するため、描画時に
                _ensure_linetype_defined() で出力ドキュメントへ必要な線種のみ
                その場で登録する。
            unchanged_offset_old_hashes: オフセット一致したOLD側ハッシュ集合。
                呼び出し側で common_hashes を除外済みであること（そうしないと
                UNCHANGED と二重描画になる。matched_old_hashes_by_offset は
                common_hashes と重なりうる——NEW側は unmatched_new 由来のため
                構造上重ならないのに対し、OLD側は「未一致NEW要素を平行移動した先」が
                common なOLD要素の位置と偶然一致することがあるため）。
            unchanged_offset_new_hashes: オフセット一致したNEW側ハッシュ集合（file NEW座標で描画）。
            paper: ペーパースペース（ICADSX Layout）の比較結果。None なら出力にペーパースペースを
                作らない（旧図面・新図面のどちらにも無いとき）。dict のキー:
                'entities_old'・'entities_new'（空間ごとの署名→エンティティの辞書）、
                'deleted'・'added'・'common'（署名の集合）、
                'setup'（extract_paper_setup() の結果。新図面にあれば新図面の、無ければ旧図面の）、
                'viewport_changes'（compare_viewports() の結果。無ければ空。件数には数えない）。
                ペーパースペースの図形も DELETED/ADDED/UNCHANGED の同じレイヤー（BYLAYER）に書き、
                ページ設定とビューポートは setup から写す。変わった窓の枠・注記も書く。
        """
        try:
            # R2018以降でより良いUnicode対応
            new_doc = ezdxf.new('R2018', setup=True)
            msp = new_doc.modelspace()

            # レイヤーを作成
            layers = new_doc.layers
            diff_types = ['DELETED', 'ADDED', 'UNCHANGED']
            # UNCHANGED_OFFSET系はオフセット補正で使われた場合のみレイヤーを作る
            # （オフセット未使用時に空レイヤーを増やさないため。OLD側・NEW側は常に対で
            # 作る/作らないを揃える）
            if unchanged_offset_old_hashes or unchanged_offset_new_hashes:
                diff_types.append('UNCHANGED_OFFSET_OLD')
                diff_types.append('UNCHANGED_OFFSET_NEW')
            for diff_type in diff_types:
                layer_name = self.layer_config.get_layer_name(diff_type)
                layer = layers.new(layer_name)
                layer.color = self.layer_config.get_layer_color(diff_type)
                # 開いた直後に旧位置のオフセット一致図形を隠す（新位置と二重に見えるのを
                # 避ける）。ONにすればいつでもレイヤーの色で表示される
                if diff_type == 'UNCHANGED_OFFSET_OLD':
                    layer.off()

            def _write(hashes, entities_source, layer_name, source_linetypes=None, target=None):
                """指定ハッシュ集合のエンティティを layer_name に描画する（色は BYLAYER）。
                target は書き込み先のレイアウト（省略はモデル空間）。"""
                target = msp if target is None else target
                for entity_hash in hashes:
                    if entity_hash in entities_source:
                        for location, virtual_entity in entities_source[entity_hash]:
                            self.create_entity_from_absolute(virtual_entity['absolute_entity'], target, layer_name,
                                                              source_linetypes=source_linetypes)
                            break  # 最初のインスタンスのみ

            # DELETED（file OLD の座標）
            _write(deleted_hashes, entities_old,
                   self.layer_config.get_layer_name('DELETED'),
                   source_linetypes=linetype_patterns_old)

            # ADDED（file NEW の座標）
            _write(added_hashes, entities_new,
                   self.layer_config.get_layer_name('ADDED'),
                   source_linetypes=linetype_patterns_new)

            # UNCHANGED（entities_old の実体から1回だけ描画。OLD/NEW両方の座標が
            # 一致するため由来を分ける意味がなく、1レイヤーに統合している）
            _write(common_hashes, entities_old,
                   self.layer_config.get_layer_name('UNCHANGED'),
                   source_linetypes=linetype_patterns_old)

            # UNCHANGED_OFFSET_OLD（オフセット補正で初めて一致した要素。file OLD の座標で描画する）
            if unchanged_offset_old_hashes:
                _write(unchanged_offset_old_hashes, entities_old,
                       self.layer_config.get_layer_name('UNCHANGED_OFFSET_OLD'),
                       source_linetypes=linetype_patterns_old)

            # UNCHANGED_OFFSET_NEW（オフセット補正で初めて一致した要素。file NEW の座標で描画する）
            if unchanged_offset_new_hashes:
                _write(unchanged_offset_new_hashes, entities_new,
                       self.layer_config.get_layer_name('UNCHANGED_OFFSET_NEW'),
                       source_linetypes=linetype_patterns_new)

            # ペーパースペース（ICADSX Layout）: モデル空間とは別に比べた結果を、同じレイヤー
            # （BYLAYER）に書く。オフセット補正はしないので UNCHANGED_OFFSET 系は無い
            if paper is not None:
                paper_layout = self._create_paper_layout(new_doc, paper['setup'])
                _write(paper['deleted'], paper['entities_old'],
                       self.layer_config.get_layer_name('DELETED'),
                       source_linetypes=linetype_patterns_old, target=paper_layout)
                _write(paper['added'], paper['entities_new'],
                       self.layer_config.get_layer_name('ADDED'),
                       source_linetypes=linetype_patterns_new, target=paper_layout)
                _write(paper['common'], paper['entities_old'],
                       self.layer_config.get_layer_name('UNCHANGED'),
                       source_linetypes=linetype_patterns_old, target=paper_layout)
                self._write_viewport_changes(paper_layout, paper.get('viewport_changes', []))

            # DXFファイルを保存（UTF-8エンコーディングで日本語テキストを保持）
            new_doc.saveas(output_file)

            # 日本語テキストの互換性確保
            self._ensure_japanese_text_compatibility(output_file)
            return True

        except Exception as e:
            logger.error(f"Error creating diff DXF file {output_file}: {e}")
            return False


class _Components(NamedTuple):
    """比較に使う部品一式（`_build_components()` が作る）。`output_generator` は色を渡したときだけ。"""
    transformer: 'CoordinateTransformer'
    signature_generator: 'SignatureGenerator'
    diff_analyzer: 'DiffAnalyzer'
    output_generator: Optional['OutputGenerator']


def _build_components(tolerance: float, ignore_color_only_changes: bool,
                      layer_colors: Optional[Tuple[int, int, int, int, int]] = None) -> _Components:
    """座標変換・署名・抽出（・出力）の部品を組み立てる。公開の3関数が同じ組み立てを使う。

    `layer_colors` は (DELETED, ADDED, UNCHANGED, UNCHANGED_OFFSET_OLD, UNCHANGED_OFFSET_NEW) の色。
    None なら出力の部品は作らない（件数を数えるだけの関数用）。
    `EntityExpander` はここでは作らない（`_new_expander()`。OLD・NEW で別々に作る。理由は同関数）。
    """
    transformer = CoordinateTransformer(ToleranceConfig(tolerance), debug=False)
    signature_generator = SignatureGenerator(transformer, debug=False, ignore_color=ignore_color_only_changes)
    diff_analyzer = DiffAnalyzer(signature_generator, debug=False)
    output_generator = None
    if layer_colors is not None:
        output_generator = OutputGenerator(transformer, LayerConfig(*layer_colors), debug=False)
    return _Components(transformer, signature_generator, diff_analyzer, output_generator)


def _new_expander(transformer: 'CoordinateTransformer') -> 'EntityExpander':
    """展開器を作る（常に生の座標で展開する。オフセットは一致判定にだけ使い、展開には使わない）。

    展開器は図形ごとの局所属性を `id(entity)` でキャッシュするので、**OLD・NEW・図面ごとに別々に作る**
    （1つを共有すると、別の文書の図形と id が衝突しうる）。
    """
    return EntityExpander(transformer, debug=False, global_offset=None)


class _LoadedDrawing(NamedTuple):
    """1つの図面の読み込み・展開の結果。モデル空間の4要素と、ペーパースペース（無ければ None）。"""
    entities: Dict[str, List]
    data: Dict[str, Dict]
    locations: Dict[str, Set[str]]
    linetypes: Dict[str, Tuple[List[float], str]]
    paper_entities: Optional[Dict[str, List]]
    paper_setup: Optional[Dict]


def _load_drawing(file_path: str, doc_label: str, expander: 'EntityExpander',
                  diff_analyzer: 'DiffAnalyzer', doc_loader=None) -> _LoadedDrawing:
    """DXF を読み、モデル空間とペーパースペース（ICADSX Layout）の図形を署名ごとに展開する。

    文書は `doc_loader(file_path)`（None なら `ezdxf.readfile`）で得て、読み取りのみ。読み終えたら手放す。
    """
    doc = (doc_loader or ezdxf.readfile)(file_path)
    model_space = diff_analyzer.extract_entities_from_doc(doc, doc_label, expander)
    paper_layout = get_paper_layout(doc)
    if paper_layout is not None:
        paper_entities = diff_analyzer.extract_entities_from_doc(
            doc, doc_label, expander, layout=paper_layout)[0]
        paper_setup = extract_paper_setup(paper_layout)
    else:
        paper_entities, paper_setup = None, None
    del doc
    return _LoadedDrawing(*model_space, paper_entities, paper_setup)


def _load_both(file_old: str, file_new: str, expander_old: 'EntityExpander', expander_new: 'EntityExpander',
               diff_analyzer: 'DiffAnalyzer', pair_cache: Optional['PairFileCache'], doc_loader,
               progress) -> Tuple[_LoadedDrawing, _LoadedDrawing]:
    """旧・新の図面を読み込んで展開する（OLD → NEW の順。各読み込みの直前に進み具合を通知する）。

    `pair_cache` があれば、バッチ内で同じファイルが他の組にも出てくるとき、読み込み・展開済みの結果を
    再利用する（再利用の無いファイルは覚えない）。キーは両側とも (file_path, None)。
    """
    def load(file_path, doc_label, expander):
        def compute():
            return _load_drawing(file_path, doc_label, expander, diff_analyzer, doc_loader)
        if pair_cache is None:
            return compute()
        return pair_cache.get_or_compute((file_path, None), compute)

    _notify_progress(progress, STAGE_LOAD_OLD)
    loaded_old = load(file_old, "OLD", expander_old)
    _notify_progress(progress, STAGE_LOAD_NEW)
    loaded_new = load(file_new, "NEW", expander_new)
    return loaded_old, loaded_new


class _OffsetMatches(NamedTuple):
    """オフセット補正（手動指定と自動検出の和集合）で一致した図形。"""
    new_hashes: Set[str]          # 補正して OLD と一致した NEW 側の署名（UNCHANGED_OFFSET_NEW）
    old_hashes: Set[str]          # その一致先の OLD 側の署名（common と重なりうる。呼び出し側で除く）
    detected: List[Dict[str, Any]]  # 自動検出で採用されたオフセットの情報（件数の降順）
    rejected: int                 # しきい値未満で不採用になった候補の数


def _match_offsets(loaded_old: _LoadedDrawing, loaded_new: _LoadedDrawing, common_hashes: Set[str],
                   components: _Components, offset_new: Optional[Tuple[float, float]], has_offset: bool,
                   offset_detection: Optional[OffsetDetectionConfig], tolerance: float,
                   progress) -> _OffsetMatches:
    """第1パスで一致しなかった図形を、補正値だけ平行移動して OLD と突き合わせる（第2・第3パス）。

    第2パス: `offset_new`（手動の単一の補正値）。第3パス: `offset_detection`（複数の補正値を自動検出。
    `model/offset_detector.py`）。両方あれば和集合。DXF の再読み込み・再展開はせず、展開済みの NEW の
    図形を平行移動して署名を作り直す。
    """
    entities_old, entities_new = loaded_old.entities, loaded_new.entities
    hashes_old = set(entities_old.keys())
    hashes_new = set(entities_new.keys())
    diff_analyzer = components.diff_analyzer

    new_hashes: Set[str] = set()
    old_hashes: Set[str] = set()

    if has_offset:
        for new_hash in hashes_new - common_hashes:
            instances = entities_new.get(new_hash)
            if not instances:
                continue
            absolute_entity = instances[0][1]['absolute_entity']
            shifted_entity = translate_absolute_entity(absolute_entity, offset_new)
            shifted_data = diff_analyzer.create_entity_data_from_absolute(shifted_entity)
            shifted_hash = diff_analyzer.generate_enhanced_hash(shifted_data)
            if shifted_hash and shifted_hash in hashes_old:
                new_hashes.add(new_hash)
                old_hashes.add(shifted_hash)

    detected_info: List[Dict[str, Any]] = []
    rejected = 0
    if offset_detection is not None:
        # 手動指定で一致した残りの未一致の図形に対して検出する
        unmatched_old = hashes_old - common_hashes - old_hashes
        unmatched_new = hashes_new - common_hashes - new_hashes

        _notify_progress(progress, STAGE_DETECT_PREPARE)
        detected, rejected = detect_offsets(
            entities_old, entities_new, unmatched_old, unmatched_new, hashes_old,
            signature_fn=components.signature_generator.create_absolute_entity_signature,
            hash_fn=diff_analyzer.generate_enhanced_hash,
            entity_data_fn=diff_analyzer.create_entity_data_from_absolute,
            translate_fn=translate_absolute_entity,
            tolerance=tolerance,
            config=offset_detection,
            progress=(None if progress is None else
                      (lambda done, total: _notify_progress(progress, STAGE_DETECT, done, total))),
        )
        for detected_offset in detected:
            new_hashes |= detected_offset.matched_new_hashes
            old_hashes |= detected_offset.matched_old_hashes
            detected_info.append({
                'offset': detected_offset.offset,
                'matches': len(detected_offset.matched_new_hashes),
                'shapes': detected_offset.distinct_shapes,
                'span': detected_offset.span,
                'compact': detected_offset.compact,
            })

    return _OffsetMatches(new_hashes, old_hashes, detected_info, rejected)


def _compare_paper_space(loaded_old: _LoadedDrawing, loaded_new: _LoadedDrawing,
                         detected_offsets: List[Dict[str, Any]], offset_new, has_offset: bool,
                         compare_viewport_changes: bool, tolerance: float
                         ) -> Tuple[Optional[Dict[str, Any]], int, int, int]:
    """ペーパースペース（ICADSX Layout）を、モデル空間とは別に突き合わせる。

    署名の辞書を空間ごとに分けるので、モデル空間の図形と一致と判定されることは無い。オフセット補正はしない。
    旧・新のどちらにも無ければ `(None, 0, 0, 0)`（出力・件数は従来と同じ）。
    戻り値: (出力に渡す用紙の辞書, 削除・追加・変更なしの件数)。
    """
    if loaded_old.paper_entities is None and loaded_new.paper_entities is None:
        return None, 0, 0, 0

    paper_old = loaded_old.paper_entities or {}
    paper_new = loaded_new.paper_entities or {}
    paper_hashes_old = set(paper_old.keys())
    paper_hashes_new = set(paper_new.keys())
    paper_common = paper_hashes_old & paper_hashes_new
    paper_deleted = paper_hashes_old - paper_hashes_new
    paper_added = paper_hashes_new - paper_hashes_old

    # ビューポート（窓）の変更は `compare_viewport_changes=True` のときだけ、旧・新の両方に窓があるときに
    # 比べる（件数には数えず、出力にだけ書く）。補正値は旧＝新＋補正値の向き（自動検出と手動の offset_new）
    viewport_changes = []
    if compare_viewport_changes and loaded_old.paper_setup is not None and loaded_new.paper_setup is not None:
        viewport_offsets = [tuple(info['offset']) for info in detected_offsets]
        if has_offset:
            viewport_offsets.append(tuple(offset_new))
        viewport_changes = compare_viewports(
            loaded_old.paper_setup.get('viewports', []), loaded_new.paper_setup.get('viewports', []),
            viewport_offsets, tolerance)

    paper_setup = loaded_new.paper_setup if loaded_new.paper_setup is not None else loaded_old.paper_setup
    paper = {
        'entities_old': paper_old, 'entities_new': paper_new,
        'deleted': paper_deleted, 'added': paper_added, 'common': paper_common,
        # ページ設定・ビューポートは新図面にあれば新図面から、無ければ旧図面から
        'setup': paper_setup,
        'viewport_changes': viewport_changes,
    }
    return paper, len(paper_deleted), len(paper_added), len(paper_common)


class PairFileCache:
    """create_diff_zip() のバッチ処理内で、同じDXFファイルが複数ペアの
    main/source として再利用される場合に、ezdxf読み込み＋エンティティ展開の
    再計算を避けるキャッシュ（RevUp/流用チェーンで同じ親図面が複数の子の
    比較対象になるケース等で有効）。

    バッチ内での使用予定回数を事前に数えておき、最後の使用が終わったエントリは
    その場で破棄する。1回しか使われないファイルはそもそもキャッシュしない。
    そのため「バッチ内の全ファイルを無条件に保持する」方式とは異なり、
    実際に再利用される分だけピークメモリが増える（メモリ最適化の方針と両立する）。
    """

    def __init__(self, keys):
        self._remaining = Counter(keys)
        self._cache: Dict[Tuple[str, Optional[Tuple[float, float]]], Tuple] = {}

    def get_or_compute(self, key, compute_fn):
        if key in self._cache:
            result = self._cache[key]
        else:
            result = compute_fn()
            if self._remaining[key] > 1:
                self._cache[key] = result

        self._remaining[key] -= 1
        if self._remaining[key] <= 0:
            self._cache.pop(key, None)

        return result


def compare_dxf_files_and_generate_dxf(file_old: str, file_new: str, output_file: str,
                                       tolerance: float = 0.05,
                                       deleted_color: int = 6,
                                       added_color: int = 4,
                                       unchanged_color: int = 7,
                                       unchanged_offset_old_color: int = 8,
                                       unchanged_offset_new_color: int = 9,
                                       offset_new: Optional[Tuple[float, float]] = None,
                                       pair_cache: Optional[PairFileCache] = None,
                                       ignore_color_only_changes: bool = False,
                                       offset_detection: Optional[OffsetDetectionConfig] = None,
                                       compare_viewport_changes: bool = False,
                                       progress=None,
                                       doc_loader=None) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """
    DXFファイル比較メイン処理（Streamlit用インターフェース）

    file_old のみに存在するエンティティを DELETED、file_new のみに存在する
    エンティティを ADDED として出力する（標準的な diff の慣習: file_old=旧基準、
    file_new=新比較対象）。呼び出し元は必ず「旧図面（流用元）ファイルを file_old、
    新図面（流用先）ファイルを file_new」の順で渡すこと。逆にすると
    ADDED/DELETED レイヤーの内容が入れ替わる（model/diff_export.py の呼び出し箇所と
    tests/unit/test_compare_dxf.py 参照）。

    出力は5レイヤー構成（ADDED/DELETED/UNCHANGED/UNCHANGED_OFFSET_OLD/
    UNCHANGED_OFFSET_NEW。詳細は create_diff_dxf()）。各図形は1つのレイヤーにだけ入り、
    色は BYLAYER（レイヤーの色）。外部CADソフトではレイヤーを組み合わせて旧図・新図を見る。

    オフセット補正は和集合型: 補正なしで一致した要素は従来どおり UNCHANGED の
    まま残り、補正して初めて一致した要素だけが
    UNCHANGED_OFFSET_OLD（file OLD座標）・UNCHANGED_OFFSET_NEW（file NEW座標）に
    追加される。ファイルNEWは常に生の座標で展開されるため（global_offsetは
    常にNone）、DELETED/ADDED の座標にオフセットは適用されない。

    オフセット値は2通りの与え方があり、両方指定した場合は両方が適用される
    （和集合）:
    - `offset_new`: 単一のオフセット値を明示的に指定する（従来からの経路）
    - `offset_detection`: 複数のオフセット値を自動検出する（`OffsetDetectionConfig`
      を渡す。`model/offset_detector.py` 参照）。しきい値を満たした候補だけが採用される

    Args:
        file_old: 基準DXFファイルパス（旧図面・流用元。file_old のみに存在する
            エンティティが DELETED になる）
        file_new: 比較対象DXFファイルパス（新図面・流用先。file_new のみに存在する
            エンティティが ADDED になる）
        output_file: 出力DXFファイルパス
        tolerance: 座標許容誤差
        deleted_color: DELETEDレイヤーの色（デフォルト: 6=マゼンタ）
        added_color: ADDEDレイヤーの色（デフォルト: 4=シアン）
        unchanged_color: UNCHANGEDレイヤーの色（デフォルト: 7=白/黒）
        unchanged_offset_old_color: UNCHANGED_OFFSET_OLDレイヤーの色（デフォルト: 8=濃灰）
        unchanged_offset_new_color: UNCHANGED_OFFSET_NEWレイヤーの色（デフォルト: 9=明灰）
        offset_new: ファイルNEWとの一致判定に使うオフセット (dx, dy) のタプル (オプション)。
            座標のtolerance格子（既定0.05）の倍数でない場合、丸め先が1格子ずれて
            一致し損ねる要素が出ることがある。
        pair_cache: バッチ内で同じファイルが複数ペアに登場する場合の再解析回避キャッシュ
                    （省略時はキャッシュなしで毎回読み込む。呼び出し元が
                    create_diff_zip() のバッチ単位で1つ生成し、全ペアに渡す想定。
                    キャッシュキーは OLD・NEW とも (file_path, None)——NEW側も
                    常に生座標で展開するため、offset_new の値でキャッシュを分けない）
        ignore_color_only_changes: True の場合、座標・形状が一致し color だけが
                    異なるエンティティを UNCHANGED として扱う（SignatureGenerator
                    の ignore_color 参照）
        offset_detection: 複数オフセットの自動検出を有効にする場合、
            `OffsetDetectionConfig` を渡す（オプション。`None` なら自動検出しない）。
        compare_viewport_changes: True の場合、ペーパースペースのビューポート（窓）の変更
            （縮尺・枠・範囲）を比べ、変わった窓の枠と注記を用紙に書く（件数には数えない。
            compare_viewports() 参照）。既定は False（窓は比べず新図面の窓を写すだけ。
            コードは必要になったとき用に残してある）。
        progress: 進み具合の通知（オプション。None なら何もしない）。
            `progress(stage, done, total)` を段階の変わり目で呼ぶ（stage は STAGE_* の文字列。
            STAGE_DETECT だけ done=済んだ候補数・total=候補の総数が入る）。通知は比較の結果
            （entity_counts・差分DXFの中身）に一切影響しない。通知の例外は握りつぶす
            （_notify_progress 参照）。
        doc_loader: `doc_loader(file_path)` で文書（`ezdxf` の `Drawing`）を得る関数（オプション）。
            None なら `ezdxf.readfile` で読む。呼び出し側が同じファイルを
            ラベル抽出などでも使うとき、読み込みを1回にするために渡す。渡された文書は
            **読み取りのみ**で、書き換えない（比較の結果は `doc_loader` の有無で変わらない）。
            DXF-visual-diff は渡さない。

    Returns:
        Tuple[bool, Optional[Dict[str, Any]]]: (成功フラグ, エンティティ数情報)
            エンティティ数情報は以下のキーを含む辞書:
                - deleted_entities: DELETEDエンティティ数
                - added_entities: ADDEDエンティティ数
                - unchanged_entities: 変更なしエンティティ数（オフセット無しで一致。
                  UNCHANGEDレイヤーの件数）
                - unchanged_offset_entities: UNCHANGED_OFFSET_NEWエンティティ数
                  （offset_new・offset_detection 両方の一致分を合算。旧仕様との
                  互換のためキー名は変更していない）
                - unchanged_offset_old_entities: UNCHANGED_OFFSET_OLDエンティティ数
                  （NEW側と件数が異なりうる——複数のNEW図形が1つのOLD図形に対応する
                  ことがあるため。バグではない）
                - diff_entities: 差分エンティティ数（削除+追加）
                - total_entities: 総エンティティ数（unchanged_offset_entities を含む。
                  = 新図（ADDED + UNCHANGED + UNCHANGED_OFFSET_NEW）の件数）
                - total_old_entities: 旧図（DELETED + UNCHANGED + UNCHANGED_OFFSET_OLD）の件数に一致する合計。
                  = deleted_entities + unchanged_entities + unchanged_offset_old_entities。
                  ファイルOLDの全図形数に一致する
                - detected_offsets: 自動検出で採用されたオフセットのリスト
                  （[{'offset': (dx, dy), 'matches': int, 'shapes': int,
                  'span': float, 'compact': bool}, ...]、一致件数降順。
                  offset_detection未指定時は空リスト）
                - rejected_offset_candidates: しきい値未満で不採用になった
                  候補オフセット数（offset_detection未指定時は0）
    """
    try:
        components = _build_components(
            tolerance, ignore_color_only_changes,
            (deleted_color, added_color, unchanged_color, unchanged_offset_old_color, unchanged_offset_new_color))
        # OLD・NEW とも生の座標で展開する（和集合型: 補正値は一致判定にだけ使う）
        expander_old = _new_expander(components.transformer)
        expander_new = _new_expander(components.transformer)

        loaded_old, loaded_new = _load_both(
            file_old, file_new, expander_old, expander_new, components.diff_analyzer,
            pair_cache, doc_loader, progress)

        _notify_progress(progress, STAGE_MATCH)

        # 第1パス: オフセット無しでの完全一致
        hashes_old = set(loaded_old.entities.keys())
        hashes_new = set(loaded_new.entities.keys())
        common_hashes = hashes_old & hashes_new

        # 第2・第3パス: オフセット補正（和集合型。補正なしで一致した図形は UNCHANGED のまま残り、
        # 補正して初めて一致した図形だけが UNCHANGED_OFFSET_OLD／NEW に入る）
        has_offset = offset_new is not None and (offset_new[0] != 0 or offset_new[1] != 0)
        matches = _match_offsets(loaded_old, loaded_new, common_hashes, components, offset_new, has_offset,
                                 offset_detection, tolerance, progress)

        deleted_hashes = hashes_old - common_hashes - matches.old_hashes
        added_hashes = hashes_new - common_hashes - matches.new_hashes

        # ⚠️ UNCHANGED_OFFSET_OLD に渡す前に common_hashes を除外する。
        # matches.old_hashes は common_hashes と重なりうる——NEW側は未一致の図形だけから作るので構造上
        # 重ならないのに対し、OLD側は「未一致のNEW図形を平行移動した先」が一致済みのOLD図形の位置と
        # 偶然一致することがある。除外しないと UNCHANGED と UNCHANGED_OFFSET_OLD に同じ図形が二重に描かれる。
        unchanged_offset_old_hashes = matches.old_hashes - common_hashes

        paper, paper_deleted_count, paper_added_count, paper_unchanged_count = _compare_paper_space(
            loaded_old, loaded_new, matches.detected, offset_new, has_offset,
            compare_viewport_changes, tolerance)

        # 件数。ペーパースペースの件数は今の列に合算する（オフセット系の件数には含めない）
        deleted_count = len(deleted_hashes) + paper_deleted_count
        added_count = len(added_hashes) + paper_added_count
        unchanged_count = len(common_hashes) + paper_unchanged_count
        unchanged_offset_count = len(matches.new_hashes)  # UNCHANGED_OFFSET_NEW件数
        unchanged_offset_old_count = len(unchanged_offset_old_hashes)  # UNCHANGED_OFFSET_OLD件数
        diff_count = deleted_count + added_count
        total_count = deleted_count + added_count + unchanged_count + unchanged_offset_count
        total_old_count = deleted_count + unchanged_count + unchanged_offset_old_count

        entity_counts = {
            'deleted_entities': deleted_count,
            'added_entities': added_count,
            'unchanged_entities': unchanged_count,
            'unchanged_offset_entities': unchanged_offset_count,
            'unchanged_offset_old_entities': unchanged_offset_old_count,
            'diff_entities': diff_count,
            'total_entities': total_count,
            'total_old_entities': total_old_count,
            'detected_offsets': matches.detected,
            'rejected_offset_candidates': matches.rejected,
        }

        # 差分DXFファイル生成
        _notify_progress(progress, STAGE_OUTPUT)
        success = components.output_generator.create_diff_dxf(
            loaded_old.entities, loaded_new.entities, deleted_hashes, added_hashes, common_hashes, output_file,
            linetype_patterns_old=loaded_old.linetypes, linetype_patterns_new=loaded_new.linetypes,
            unchanged_offset_old_hashes=unchanged_offset_old_hashes,
            unchanged_offset_new_hashes=matches.new_hashes,
            paper=paper)

        # メモリ解放: 大きな展開結果への参照を手放してから回収する。`pair_cache` が別の組のために
        # 覚えている分は、ここで手放しても実体が残り、最後の使用後に `pair_cache` が自分で破棄する
        del loaded_old, loaded_new, matches, paper
        del deleted_hashes, added_hashes, common_hashes, unchanged_offset_old_hashes
        gc.collect()

        return success, entity_counts if success else None

    except Exception as e:
        logger.error(f"DXF comparison error: {e}")
        # エラー時もメモリ解放
        gc.collect()
        return False, None


def count_entities_in_dxf_file(file_path: str, tolerance: float = 0.05,
                               ignore_color_only_changes: bool = False) -> Optional[int]:
    """
    単一のDXFファイルのエンティティ数を数える（比較対象なし）。

    流用元の参照を持たない完全新規図面を図面管理台帳に登録する際、その図面単独の
    総エンティティ数を求めるために使う。compare_dxf_files_and_generate_dxf() と
    同じ抽出経路（EntityExpander → SignatureGenerator → DiffAnalyzer）を使い、
    シグネチャ単位の重複排除も同様に適用する（複数ファイル比較時の total_entities
    の定義と揃える）。ignore_color_only_changes も同様に揃える必要がある——揃えないと
    Deleted/Added/Unchanged Entities は color 無視で数えているのに、完全新規図面の
    Total Entities だけ color を区別して数えてしまい、台帳内で定義が食い違う。

    Returns:
        Optional[int]: エンティティ数。読み込み失敗時は None。
    """
    try:
        components = _build_components(tolerance, ignore_color_only_changes)
        diff_analyzer = components.diff_analyzer
        expander = _new_expander(components.transformer)

        doc = ezdxf.readfile(file_path)
        entities, _, _, _ = diff_analyzer.extract_entities_from_doc(doc, "OLD", expander)
        count = len(entities)
        # ペーパースペース（ICADSX Layout）の図形も数える（compare_dxf_files_and_generate_dxf() と
        # generate_all_added_dxf() の件数の定義をそろえるため）
        paper_layout = get_paper_layout(doc)
        if paper_layout is not None:
            paper_entities, _, _, _ = diff_analyzer.extract_entities_from_doc(
                doc, "OLD", expander, layout=paper_layout)
            count += len(paper_entities)
            del paper_entities
        del doc

        del entities
        gc.collect()
        return count

    except Exception as e:
        logger.error(f"DXF entity count error: {e}")
        gc.collect()
        return None


def generate_all_added_dxf(file_path: str, output_file: str, tolerance: float = 0.05,
                           deleted_color: int = 6, added_color: int = 4,
                           unchanged_color: int = 7,
                           unchanged_offset_old_color: int = 8,
                           unchanged_offset_new_color: int = 9,
                           ignore_color_only_changes: bool = False,
                           doc_loader=None) -> Tuple[bool, Optional[int]]:
    """
    単一のDXFファイル（比較対象なし）から、全エンティティを ADDED として
    出力する差分DXFファイルを作成する。

    完全新規図面（流用元の参照を持たない図面）を差分DXFと同じ見た目
    （常設3レイヤー: DELETED/ADDED/UNCHANGED）で出力するために使う。
    図面がペーパースペース「ICADSX Layout」を持つときは、差分DXFと同じようにその図形も
    ADDED に入れ、同名のレイアウト（ページ設定・ビューポートつき）を出力する。
    比較対象が無いためオフセット補正の余地はなく、UNCHANGED_OFFSET系の
    2レイヤーは作られない（create_diff_dxf()の既定どおり）。
    DELETED・UNCHANGED レイヤーは定義のみ行い中身は空になる。
    全エンティティは ADDED に入る。
    エンティティ数の算出は count_entities_in_dxf_file() と同じ抽出経路・
    シグネチャ単位の重複排除を使うため、台帳の Added/Total Entities と
    同じ値になる（値の整合性は count_entities_in_dxf_file() 参照）。

    Args:
        file_path: 入力DXFファイルパス
        output_file: 出力DXFファイルパス
        tolerance: 座標許容誤差
        deleted_color/added_color/unchanged_color: レイヤー色（AutoCADカラーインデックス）
        unchanged_offset_old_color/unchanged_offset_new_color: レイヤー色
            （比較対象が無いため実際には使われないが、LayerConfig の引数を
            compare_dxf_files_and_generate_dxf() と揃えるために受け取る）
        ignore_color_only_changes: SignatureGenerator の ignore_color に渡す
            （count_entities_in_dxf_file() と同じ定義を保つため揃える）
        doc_loader: `doc_loader(file_path)` で文書を得る関数（オプション。None なら
            `ezdxf.readfile`）。文書は読み取りのみ（compare_dxf_files_and_generate_dxf() と同じ）

    Returns:
        Tuple[bool, Optional[int]]: (成功フラグ, エンティティ数。失敗時は None)
    """
    try:
        components = _build_components(
            tolerance, ignore_color_only_changes,
            (deleted_color, added_color, unchanged_color, unchanged_offset_old_color, unchanged_offset_new_color))
        expander = _new_expander(components.transformer)

        loaded = _load_drawing(file_path, "NEW", expander, components.diff_analyzer, doc_loader)
        entities = loaded.entities

        added_hashes = set(entities.keys())
        count = len(added_hashes)

        # ペーパースペース（ICADSX Layout）があれば、その図形も全部 ADDED として出す
        # （ページ設定・ビューポートはこの図面から。件数は count_entities_in_dxf_file() と同じ）
        paper = None
        if loaded.paper_entities is not None:
            paper_added = set(loaded.paper_entities.keys())
            count += len(paper_added)
            paper = {
                'entities_old': {}, 'entities_new': loaded.paper_entities,
                'deleted': set(), 'added': paper_added, 'common': set(),
                'setup': loaded.paper_setup,
            }

        success = components.output_generator.create_diff_dxf(
            {}, entities, set(), added_hashes, set(), output_file,
            linetype_patterns_old=None, linetype_patterns_new=loaded.linetypes, paper=paper)

        del loaded
        del entities
        del added_hashes
        gc.collect()

        return success, count if success else None

    except Exception as e:
        logger.error(f"DXF all-added generation error: {e}")
        gc.collect()
        return False, None