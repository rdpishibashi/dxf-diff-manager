"""複数の Step で使う画面の小さな部品（Streamlit に依存する）。"""
import re
import time

import streamlit as st

# st.spinner は開始から 0.5 秒経ってから表示される（streamlit/elements/spinner.py の
# DELAY_SECS）。その前に進捗用の st.empty() を作ると進捗メッセージが先に出て、
# spinner が出た時点でその下へ動いてしまう。spinner の表示後に作るため少し待つ。
SPINNER_APPEAR_WAIT_SEC = 0.6


def status_placeholder_after_spinner():
    """spinner が表示されるのを待ってから進捗表示用の `st.empty()` を返す。"""
    time.sleep(SPINNER_APPEAR_WAIT_SEC)
    return st.empty()


def md_plain(text):
    """ファイル名を Markdown の特殊文字として解釈させないためのエスケープ。"""
    return re.sub(r'([\\`*_~\[\]<>|$])', r'\\\1', text)
