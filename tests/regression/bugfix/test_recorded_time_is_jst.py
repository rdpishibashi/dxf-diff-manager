"""
このテストが守るもの: ZIP の既定名の時刻と、台帳の「Recorded Date」が、サーバーのタイムゾーンに関係なく日本時間で記録されること。

不具合（2026-12-02）:
    Streamlit Cloud のサーバーは UTC で動くため、`datetime.now()` を使っていた ZIP の既定名（`_YYYYMMDD_HHMM`）と
    台帳の Recorded Date（差分ペアの更新・新規行・Package List の3か所）が日本時間より9時間遅れた。
    今は `model.clock.now_jst()` を使う。タイムゾーン付きの datetime は Excel（xlsxwriter）に書けないので、
    tzinfo は外した「日本時間の素の datetime」を返す。

サーバーが UTC のときをこのテストで再現する（TZ=UTC にして `time.tzset()`）。Windows など tzset が無い環境では skip する。
"""
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from model.clock import now_jst
from model.master_ledger import (
    create_empty_drawing_list_df,
    create_empty_master_df,
    save_master_to_bytes,
    update_drawing_list,
    update_parent_child_master,
)

pytestmark = pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset が無い環境（Windows）では TZ を切り替えられない")

TOLERANCE = timedelta(seconds=10)


@pytest.fixture
def server_in_utc(monkeypatch):
    """サーバーが UTC のとき（Streamlit Cloud）を再現する。"""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _expected_jst():
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=9)


def test_now_jst_is_japan_time_even_when_server_is_utc(server_in_utc):
    assert datetime.now().hour == datetime.now(timezone.utc).hour  # 前提: このプロセスは UTC で動いている
    value = now_jst()
    assert value.tzinfo is None  # Excel に書けるよう、タイムゾーン情報は持たない
    assert abs(value - _expected_jst()) < TOLERANCE


def test_ledger_recorded_date_is_japan_time_when_server_is_utc(server_in_utc):
    """差分ペアの台帳: 新規行も、既存行の更新も、Recorded Date は日本時間。Excel にも書ける。"""
    pair = {'main_drawing': 'B1', 'source_drawing': 'A1', 'relation': '流用'}
    updated, _ = update_parent_child_master(create_empty_master_df(), [pair])
    new_value = updated[updated['Child'] == 'B1'].iloc[0]['Recorded Date']
    assert abs(new_value - _expected_jst()) < TOLERANCE

    updated.loc[updated['Child'] == 'B1', 'Recorded Date'] = datetime(2000, 1, 1)
    updated, added = update_parent_child_master(updated, [pair])
    assert added == 0  # 既存行の更新の経路
    assert abs(updated[updated['Child'] == 'B1'].iloc[0]['Recorded Date'] - _expected_jst()) < TOLERANCE

    assert save_master_to_bytes(updated)  # タイムゾーン付きだと xlsxwriter が例外にする


def test_package_list_recorded_date_is_japan_time_when_server_is_utc(server_in_utc):
    entries = [{'main_drawing': 'C1', 'source_drawing': 'P1', 'title': 'T', 'subtitle': 'S'}]
    updated, _ = update_drawing_list(create_empty_drawing_list_df(), entries, 'AA11-1111-1', 'ZM00', '405')
    assert abs(updated.iloc[0]['Recorded Date'] - _expected_jst()) < TOLERANCE
