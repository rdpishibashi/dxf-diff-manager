"""現在時刻（日本時間）を返す。

Streamlit Cloud のサーバーは UTC で動く。`datetime.now()` はサーバーの時刻をそのまま返すので、ZIP の既定名や台帳の
「Recorded Date」が9時間遅れた（2026-12-02）。時刻を記録する箇所は `datetime.now()` を直接呼ばず、`now_jst()` を使う。
"""

from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))  # 日本に夏時間は無いので固定のオフセットでよい（追加パッケージも要らない）


def now_jst() -> datetime:
    """日本時間の現在時刻。

    タイムゾーン情報（tzinfo）は外して返す。pandas 経由で xlsxwriter に書く台帳の Recorded Date は、
    タイムゾーン付きの datetime を Excel に書けず例外になるため（従来の `datetime.now()` と同じ型にそろえる）。"""
    return datetime.now(JST).replace(tzinfo=None)
