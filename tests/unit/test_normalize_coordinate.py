"""丸めの高速版（normalize_coordinate_precise）が Decimal の計算（_normalize_decimal）と repr まで一致すること。

守る対象: 署名の文字列は丸めた値の repr を含む。高速版が 1 件でも `-0.0` と `0.0`、末尾の桁、
四捨五入の境目の向きを取り違えると、補正の検出（候補ごとに署名を作り直す）と通常の突き合わせで
署名が食い違い、差分の件数が変わる。基準は遅い Decimal の計算（_normalize_decimal）。

許容誤差は ToleranceConfig が実際に作る値をそのまま使う（例: 0.05*0.1 は 0.005000000000000001）。
乱数は seed 固定で決定的。
"""
import math
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from model.compare_dxf import (  # noqa: E402
    CoordinateTransformer, ToleranceConfig, _normalize_decimal,
)


def _tolerances(base):
    tc = ToleranceConfig(base)
    return [
        tc.coordinate_tolerance,
        tc.connection_tolerance,
        tc.text_position_tolerance,
        tc.length_tolerance,
        math.radians(tc.angle_tolerance),
        tc.coordinate_tolerance * 2,     # 高さ・半径（拡大した INSERT）
        tc.text_position_tolerance * 2,
    ]


def _values(rng, tolerance, count):
    for _ in range(count):
        k = rng.randint(-10 ** 6, 10 ** 6)
        yield rng.choice([
            rng.uniform(-6e4, 6e4),          # 図面の座標
            k * tolerance + tolerance / 2,   # 格子のちょうど半分（四捨五入の境目）
            k * tolerance,                   # 格子の上
            rng.uniform(-1.0, 1.0),          # 0 の近く
            rng.uniform(0.0, 2 * math.pi),   # 角度（ラジアン）
            -0.0,
            0.0,
        ])


@pytest.mark.parametrize('base', [0.05, 0.1, 0.01])
def test_fast_normalize_matches_decimal_calculation_exactly(base):
    transformer = CoordinateTransformer(ToleranceConfig(base))
    rng = random.Random(20261217)
    mismatches = []
    for tolerance in _tolerances(base):
        for value in _values(rng, tolerance, 20000):
            fast = transformer.normalize_coordinate_precise(value, tolerance)
            slow = _normalize_decimal(value, tolerance)
            if repr(fast) != repr(slow):
                mismatches.append((value, tolerance, fast, slow))
    assert not mismatches, mismatches[:5]


@pytest.mark.parametrize('value, tolerance', [
    (0.025, 0.05), (-0.025, 0.05), (0.075, 0.05), (-0.075, 0.05),   # 四捨五入の境目（偶数への丸め）
    (-0.01, 0.05), (0.01, 0.05), (-0.0, 0.05), (0.0, 0.05),          # 0 の符号
    (1e13, 0.05), (-1e13, 0.05),                                     # 巨大な値（Decimal に任せる）
    (123456.789, 0.05), (-123456.789, 0.005000000000000001),
])
def test_fast_normalize_edge_values_match_decimal_calculation(value, tolerance):
    transformer = CoordinateTransformer(ToleranceConfig(0.05))
    assert repr(transformer.normalize_coordinate_precise(value, tolerance)) == repr(_normalize_decimal(value, tolerance))


@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf')])
def test_fast_normalize_nonfinite_values_behave_like_decimal_calculation(value):
    """有限でない値は Decimal の計算に任せる（結果・例外の出方が同じ）。"""
    transformer = CoordinateTransformer(ToleranceConfig(0.05))

    def outcome(fn):
        try:
            return ('value', repr(fn(value, 0.05)))
        except Exception as e:  # noqa: BLE001
            return ('error', type(e).__name__)

    assert outcome(transformer.normalize_coordinate_precise) == outcome(_normalize_decimal)


def test_fast_normalize_nonpositive_tolerance_returns_value_unchanged():
    transformer = CoordinateTransformer(ToleranceConfig(0.05))
    assert transformer.normalize_coordinate_precise(1.234, 0) == 1.234
    assert transformer.normalize_coordinate_precise(1.234, -1) == 1.234
