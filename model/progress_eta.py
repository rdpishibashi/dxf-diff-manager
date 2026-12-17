"""
差分比較の残り時間の目安（モデル層。streamlit・ezdxf に依存しない）

compare_dxf_files_and_generate_dxf() の進み具合の通知（progress）を受けて、
「今どの段階か」と「残り時間の目安」の文面を作る。画面（Streamlit）は、その文面を
spinner の下の st.empty() に出すだけ。DXF-diff-manager が正本で、DXF-visual-diff の
utils/progress_eta.py はバイト一致のコピー。

目安の出し方（2段階。docs/handoff_eta_display.md の第6章）:
- 検出（補正値の候補の確認）が始まる前は、ファイルの大きさから出した**最悪の場合の上限**
  （「長くても約○分」）から経過を引く。上限は、図面の中身がまったく違う組でも外れない値にしてある。
- 検出のループが始まったら、その場で測った速さ（済んだ候補数と経過）から残りを出す。
  検出の1候補あたりの重さはほぼ同じなので精度よく出せる。PC の速さにも依らない。

係数はこの PC（Apple M4・macOS・Python 3.14）の実測の最大値の 1.3 倍。実行する PC の速さの違い
（Streamlit Cloud・Windows の個別 PC）は、開始時の「速さの物差し」（measure_speed_factor）で上限を
伸び縮みさせる。実測の根拠は docs/eta_investigation_20261217/results_stages.jsonl。
"""
import hashlib
import logging
import math
import statistics
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, getcontext
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---- 係数（この PC〈Apple M4〉の実測の最大値 × 1.3。測り方は docs/eta_investigation_20261217/eta_check.py） ----
# 検出以外（ラベル比較＋読込＋展開＋出力）の秒/MB（OLD+NEW の合計）
WORST_BASE_SEC_PER_MB = 0.58
# 補正の検出の秒/MB（NEW）。未一致が NEW の全部のとき・候補数 200 のときの値。max_candidates/200 倍する
WORST_DETECT_SEC_PER_MB_NEW = 11.6
# 出力（DM は ZIP への書き込みを含む）の秒/MB（OLD+NEW の合計）
OUTPUT_SEC_PER_MB = 0.25
# 検出の候補数の基準（WORST_DETECT_SEC_PER_MB_NEW を測ったときの max_candidates）
DETECT_REF_CANDIDATES = 200

# 速さの物差し（measure_speed_factor）の、この PC での1回の時間（秒）。速さ 1.0 の基準
BENCH_REF_SEC = 0.0050
BENCH_ITERATIONS = 4000
BENCH_RUNS = 5
SPEED_FACTOR_MIN = 0.5
SPEED_FACTOR_MAX = 50.0

MB = 1_000_000

KIND_PAIR = 'pair'
KIND_NEW_ONLY = 'new_only'

# 段階のキー。compare_dxf.py の STAGE_* と同じ文字列（一致は tests/unit/test_progress_eta.py が検査する。
# compare_dxf は重い依存を持つので import しない）。LABELS・NEW_ONLY・FINALIZE は diff_export.py が使う
STAGE_LABELS_KEY = 'labels'
STAGE_LOAD_OLD = 'load_old'
STAGE_LOAD_NEW = 'load_new'
STAGE_MATCH = 'match'
STAGE_DETECT_PREPARE = 'detect_prepare'
STAGE_DETECT = 'detect'
STAGE_OUTPUT = 'output'
STAGE_NEW_ONLY = 'new_only'
STAGE_FINALIZE = 'finalize'

STAGE_LABELS = {
    STAGE_LABELS_KEY: "ラベルを比較中",
    STAGE_LOAD_OLD: "旧図面を読み込み中",
    STAGE_LOAD_NEW: "新図面を読み込み中",
    STAGE_MATCH: "図形を照合中",
    STAGE_DETECT_PREPARE: "補正値の候補を探索中",
    STAGE_DETECT: "補正値を確認中（{done}/{total}）",
    STAGE_OUTPUT: "差分DXFを出力中",
    STAGE_NEW_ONLY: "完全新規図面を出力中",
    STAGE_FINALIZE: "台帳と diff_labels.xlsx を作成中",
}


@dataclass
class EtaItem:
    """1つの処理単位（1組、または完全新規図面1枚）。"""
    label: str
    old_bytes: int = 0
    new_bytes: int = 0
    offset_detection: bool = False
    max_candidates: int = DETECT_REF_CANDIDATES
    kind: str = KIND_PAIR


def _mb(item: EtaItem) -> float:
    return (item.old_bytes + item.new_bytes) / MB


def worst_case_seconds(item: EtaItem, speed: float = 1.0) -> float:
    """1つの処理単位の最悪の場合の上限（秒）。

    組: 検出以外は OLD+NEW の合計に比例。補正の検出ありなら、未一致が NEW の全部のときの検出の時間を足す。
    完全新規図面: 検出以外の項だけ（ファイルは1つ）。
    """
    base = WORST_BASE_SEC_PER_MB * _mb(item)
    if item.kind == KIND_PAIR and item.offset_detection:
        base += (WORST_DETECT_SEC_PER_MB_NEW * (item.max_candidates / DETECT_REF_CANDIDATES)
                 * (item.new_bytes / MB))
    return speed * base


def output_seconds(item: EtaItem, speed: float = 1.0) -> float:
    """出力の段階の見込み（秒）。"""
    return speed * OUTPUT_SEC_PER_MB * _mb(item)


def _bench_once() -> None:
    """比較処理の重い部分（Decimal の丸め・文字列・SHA-256）に似た、小さな計算。"""
    getcontext().prec = 50
    q = Decimal('0.05')
    one = Decimal('1')
    acc = 0
    for i in range(BENCH_ITERATIONS):
        x = Decimal(str(i * 0.731 + 12.3456789))
        y = (x / q).quantize(one, rounding=ROUND_HALF_UP) * q
        s = f"LINE_{y}_{i % 7}_{float(y):.6f}"
        acc ^= hashlib.sha256(s.encode()).digest()[0]


def measure_speed_factor(clock: Callable[[], float] = time.perf_counter,
                         run: Callable[[], None] = _bench_once,
                         ref_sec: Optional[float] = None) -> float:
    """この PC・この実行環境の速さの物差し（基準の PC で 1.0。遅いほど大きい）。

    1回空回し（初回の遅れを除く）してから BENCH_RUNS 回測り、中央値を基準値で割る。
    SPEED_FACTOR_MIN〜SPEED_FACTOR_MAX に収める。開始時に1回だけ呼ぶ（この PC で約 35 ms）。
    計算が速い・遅いだけを測る。ファイル読み込みの遅さ（ディスク・ウイルス対策ソフト）は映らない。
    """
    reference = BENCH_REF_SEC if ref_sec is None else ref_sec
    run()
    times = []
    for _ in range(BENCH_RUNS):
        start = clock()
        run()
        times.append(clock() - start)
    factor = statistics.median(times) / reference
    return min(SPEED_FACTOR_MAX, max(SPEED_FACTOR_MIN, factor))


def format_duration(seconds: float, round_up: bool = False) -> str:
    """時間を「約1分30秒」のような目安の文字にする。

    10秒未満は「数秒」、2分未満は10秒単位、10分未満は30秒単位、それ以上は1分単位。
    round_up=True は単位に切り上げ（上限の表示用）、False は四捨五入（その場の残り時間用）。
    """
    if seconds < 10:
        return "数秒"
    if seconds < 120:
        unit = 10
    elif seconds < 600:
        unit = 30
    else:
        unit = 60
    ratio = seconds / unit
    steps = math.ceil(ratio) if round_up else math.floor(ratio + 0.5)
    rounded = int(steps * unit)
    minutes, secs = divmod(rounded, 60)
    if minutes == 0:
        return f"約{secs}秒"
    if secs == 0:
        return f"約{minutes}分"
    return f"約{minutes}分{secs}秒"


class EtaTracker:
    """進み具合の通知を受けて、段階と残り時間の文面を作り、on_update に渡す。

    使い方（1組ごと）: begin_item(index) → stage(...)（compare_dxf の progress にそのまま渡せる）… → end_item()。
    すべての組の後に台帳などをまとめる処理があれば begin_finalize()。
    on_update(text) は段階が変わったとき必ず、同じ段階の中では min_interval 秒以上空いたときだけ呼ぶ。
    on_update の例外は握りつぶす（表示の失敗で処理を止めない）。
    """

    def __init__(self, items: List[EtaItem], on_update: Callable[[str], None], speed: float = 1.0,
                 clock: Callable[[], float] = time.monotonic, min_interval: float = 1.0):
        self.items = list(items)
        self.on_update = on_update
        self.speed = speed
        self.clock = clock
        self.min_interval = min_interval
        self._current: Optional[int] = None
        self._last_index = -1                      # 最後に始めた組の番号（組の間の全体の残りに使う）
        self._item_start = 0.0
        self._stage: Optional[str] = None
        self._stage_start = 0.0
        self._done = 0
        self._total = 0
        self._detect_start: Optional[float] = None
        self._last_emit: Optional[float] = None
        self._finalizing = False

    # ---- 通知を受ける ----
    def begin_item(self, index: int) -> None:
        """index（0 始まり。items の番号）の処理を始める。"""
        now = self.clock()
        self._current = index
        self._last_index = index
        self._item_start = now
        self._stage = None
        self._detect_start = None
        self._done = self._total = 0
        self._finalizing = False
        self._last_emit = None

    def end_item(self) -> None:
        self._current = None
        self._stage = None

    def stage(self, stage: str, done: int = 0, total: int = 0) -> None:
        """段階の通知（compare_dxf の progress と同じ引数）。組の外で呼ばれたら無視する。"""
        if self._current is None:
            return
        now = self.clock()
        changed = stage != self._stage
        if changed:
            self._stage = stage
            self._stage_start = now
        self._done, self._total = done, total
        if stage == STAGE_DETECT and self._detect_start is None:
            self._detect_start = now
        if changed or self._last_emit is None or now - self._last_emit >= self.min_interval:
            self._emit(now)

    def begin_finalize(self) -> None:
        """すべての組の後の、台帳・Excel をまとめる段階。"""
        self._current = None
        self._finalizing = True
        self._emit(self.clock())

    # ---- 文面 ----
    def remaining(self) -> Tuple[Optional[float], Optional[float], bool]:
        """(今の組の残り秒, 全体の残り秒, 今の組の残りが上限か) を返す。

        上限を経過が超えたら（想定外）今の組・全体とも None（「計算中」と表示する）。
        組の間や最後の処理中は、今の組の残りは 0。
        """
        now = self.clock()
        unstarted = sum(worst_case_seconds(i, self.speed) for i in self.items[self._last_index + 1:])
        if self._current is None:
            return 0.0, unstarted, False
        seconds, exact = self._current_remaining(now)
        if seconds is None:
            return None, None, True
        return seconds, seconds + unstarted, not exact

    def _current_remaining(self, now: float) -> Tuple[Optional[float], bool]:
        item = self.items[self._current]
        upper = worst_case_seconds(item, self.speed)
        out = output_seconds(item, self.speed)
        if item.kind == KIND_PAIR:
            if self._stage == STAGE_DETECT and self._total > 0 and self._done >= 1 and self._detect_start is not None:
                per_candidate = (now - self._detect_start) / self._done
                return per_candidate * (self._total - self._done) + out, True
            if self._stage == STAGE_OUTPUT:
                return max(0.0, out - (now - self._stage_start)), True
        remaining = upper - (now - self._item_start)
        if remaining <= 0:
            return None, False
        return remaining, False

    def message(self) -> str:
        """今の文面（2行）。何も始まっていなければ空文字。"""
        if self._finalizing:
            return f"{STAGE_LABELS[STAGE_FINALIZE]}\n残り 数秒"
        if self._current is None or self._stage is None:
            return ""
        item = self.items[self._current]
        count = f"（{self._current + 1}/{len(self.items)}組）" if len(self.items) > 1 else ""
        stage_text = STAGE_LABELS.get(self._stage, self._stage).format(done=self._done, total=self._total)
        first = f"{item.label}{count}: {stage_text}"

        current, total, is_upper = self.remaining()
        if current is None:
            second = "残り時間を計算中"
        elif len(self.items) <= 1:
            if is_upper:
                second = f"残り 長くても{format_duration(current, True)}（処理が進むと詳しい残り時間を出します）"
            else:
                second = f"残り {format_duration(current)}"
        else:
            current_text = (f"長くても{format_duration(current, True)}" if is_upper
                            else format_duration(current))
            has_upper = is_upper or self._last_index + 1 < len(self.items)
            total_text = (f"長くても{format_duration(total, True)}" if has_upper
                          else format_duration(total))
            second = f"この組の残り {current_text}・全体の残り {total_text}"
        return f"{first}\n{second}"

    def _emit(self, now: float) -> None:
        self._last_emit = now
        try:
            self.on_update(self.message())
        except Exception as e:
            logger.warning(f"eta update failed: {e}")
