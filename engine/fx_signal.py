#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FX Signal & Position Navigator  — スキャル/デイトレ用 加重スコア版
"""

import os, re, sys, json, math, time, bisect, calendar, smtplib, datetime, threading, contextlib
from concurrent.futures import ThreadPoolExecutor
from email.mime.text import MIMEText
from email.utils import formatdate
from zoneinfo import ZoneInfo
import requests

# 生成物・状態ファイルはすべて data/ にまとめる。実行ディレクトリに依存しないよう
# リポジトリのルート（このファイルの1つ上）から解決する。
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

# 個人の記録は、非公開のリポジトリを開けた時だけそちらに置く（engine/private_repo.py が環境変数で知らせる）。
# PRIVATE_STATE: ok=使う / fail=鍵はあるのに開けなかった / 空=使っていない（今までどおり data/）
PRIVATE_STATE = os.environ.get("PRIVATE_STATE", "")
PRIVATE_DIR = os.environ.get("PRIVATE_DIR", "")
PRIVATE_MODE = os.environ.get("PRIVATE_MODE", "")
if not PRIVATE_MODE:
    try:
        with open(os.path.join(DATA_DIR, "private.json"), encoding="utf-8") as _f:
            PRIVATE_MODE = json.load(_f).get("mode") or "mirror"
    except (OSError, ValueError):
        PRIVATE_MODE = "mirror"
if not PRIVATE_STATE and os.environ.get("GITHUB_ACTIONS") == "true" and (os.environ.get("HAS_PRIVATE") == "true" or PRIVATE_MODE == "only"):
    PRIVATE_STATE = "fail"        # 開く手順が動かなかった・鍵が消えた。個人の情報を公開側へ書かない側に倒す
PRIVATE_FILES = ("positions.json", "account.json", "entry_log.json", "margin_alert.json", "line_pending.json", "trade_review.json",
                 "carry_positions.json", "status_private.json")


def data_path(name):
    if PRIVATE_STATE == "ok" and name in PRIVATE_FILES:
        return os.path.join(PRIVATE_DIR, name)
    return os.path.join(DATA_DIR, name)


def plog(msg):
    """建玉・損益・通知の本文など、個人の情報が入るログ。公開リポジトリの実行ログは誰でも読めるので、GitHub の上では出さない。"""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print(msg)


JST = ZoneInfo("Asia/Tokyo")
SYMBOLS = ["USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY"]
PRICE_TYPE = "BID"

MODE = os.environ.get("MODE", "scalp").lower()
PARAMS = {
    "scalp": {"interval":"1min","ema_f":5,"ema_s":13,"rsi":7,"macd":(6,13,5),
              "bb":(20,2.0),"adx":14,"atr":14,"th":0.35,"slm":1.0,"tsr":1.5},
    "day":   {"interval":"15min","ema_f":9,"ema_s":21,"rsi":14,"macd":(12,26,9),
              "bb":(20,2.0),"adx":14,"atr":14,"th":0.40,"slm":1.3,"tsr":1.6},
    # judge="tech": 向きは tech（テクニカルだけの点数）で決める。
    # スイングは テク:ファンダ=0.45:0.55 で、ファンダは通貨ごとの固定値（USD/JPY +0.5 等）なので
    # total が常に +0.275 前後かさ上げされ、売りの -0.45 に構造上届かなかった
    # （1年374件すべて買い。10月の実際のスイング取引も30件すべて買いで -5.0R）。
    # tech は -1〜+1 で対称。2026-11-01 の1年検証で 前半 +0.046→+0.052R・後半 -0.148→-0.043R と
    # 両方の半期で良くなったので採用（後半はまだマイナス＝勝てると証明されたわけではない）。
    "swing": {"interval":"1hour","ema_f":12,"ema_s":26,"rsi":14,"macd":(12,26,9),
              "bb":(20,2.0),"adx":14,"atr":14,"th":0.45,"slm":1.8,"tsr":1.8,"judge":"tech"},
    # 上位足(1h/4h)で方向を決め、15分足の押し目/戻りで入る。デイとスイングの併用形。
    # 候補6種の検証で、唯一ノイズ帯を安定して超えた構造（1年781件・素の実力+0.052R）。
    # SL幅はデイの1.5倍。素の実力を保ったままスプレッド比率を4.3%→2.8%に下げられる
    # （4通りの中で最良だったが、統計的に有意な差ではない点は承知のうえで採る）。
    # ※手取りの95%区間は0をまたぐ。プラス確定ではない。
    "mtf":   {"interval":"15min","ema_f":9,"ema_s":21,"rsi":14,"macd":(12,26,9),
              "bb":(20,2.0),"adx":14,"atr":14,"th":0.40,"slm":1.95,"tsr":1.6,
              "rule":"mtf_pullback"},
}
MODE_LABEL = {"scalp": "スキャル", "day": "デイ", "swing": "スイング",
              "mtf": "上位足フォロー"}
# mtf_pullback の押し目/戻り判定。上位足が上昇ならRSIがこの下限以下、下降なら上限以上。
MTF_PULLBACK_RSI = (40, 60)
BARMIN = {"1min":1,"5min":5,"10min":10,"15min":15,"30min":30,"1hour":60,"4hour":240,"1day":1440}
P = PARAMS.get(MODE, PARAMS["scalp"])

W_EMA, W_MACD, W_RSI, W_BB = 0.35, 0.25, 0.20, 0.20
TECH_W, FUND_W = 0.9, 0.1
FUND_BIAS = {"USD_JPY":0.5, "EUR_JPY":0.4, "GBP_JPY":0.5, "AUD_JPY":0.4}

SL_ATR_MULT = 1.0
TP_SL_RATIO = 1.5

# ===== 通知の宛先ルーティング =====
# LINE : シグナル（エントリー）通知だけを送る。画面(index.html)発の「⚡ライブ」通知はWorker側で遮断。
# メール: エントリー・推奨レベル設定・保有中の利確/損切り/利確検討を、すべて送る（取りこぼし防止）。
LINE_ENABLED = True             # LINE無料枠が復活したのでON。枠が厳しくなったらFalseで全停止できる
NOTIFY_ENTRY_TO_LINE = True     # エントリーシグナルをLINEへ
NOTIFY_ENTRY_TO_MAIL = True     # エントリーシグナルをメールへ
# 別モードの「🔎参考」はメールだけ。運用していない戦略で急ぐ理由が無く、
# 2026-11-10〜11 はLINEの24通のうち9通がこれだった（月200通の枠を半月で使い切った主因）。
NOTIFY_SUB_TO_LINE = False
# 保有中の 🎯利確推奨 / 🛑損切り推奨 はメールだけ。エントリー直後にTP/SLのOCOを入れる運用なので、
# LINEに来ても既に注文が入っている（2026-10-05に一度Trueにしたが、使う人の運用に合わず戻した）。
NOTIFY_POSITION_TO_LINE = False
# 保有中に「利益を守る／早めに降りる」合図をLINEに送るルール（モード別）。
# 使う人はTP/SLをOCOで置いてそのまま持つ。比べる相手はその持ち方（tp_sl）で、
# 2026-11-01 の1年検証で前半・後半の両方で上回ったものだけをモードごとに選んである。
#   mtf   advice  … アプリの早めの合図（🎯利確推奨/🛑損切り推奨。TP/SL到達の知らせは除く）
#                   前半 +0.076R / 後半 +0.043R （OCOのまま +0.043R / -0.032R）
#   day   be05_trail … +0.5Rに届いたらSLを建値へ。+1Rからは最高値の0.5R下を追う
#                   2026-11-03 の検証（デイ4,102件）: 全体 -0.049R / 前半 -0.053R / 後半 -0.045R / 勝率34%
#                   （OCOのまま -0.077R / -0.098R / -0.057R、旧ルールの trail10 は -0.061R / -0.074R / -0.049R）
#                   前半・後半とも旧ルールを上回った。それでもデイ全体はマイナスなので、緑の時だけ取る前提は変わらない。
#   swing be05_trail … +0.5Rに届いたらSLを建値へ。+1Rからは最高値の0.5R下を追う
#                   2026-11-03 の検証（判定をtechに直した後の710件）:
#                   全体 +0.057R / 前半 +0.072R / 後半 +0.045R / 勝率36%
#                   （OCOのまま -0.031R / +0.037R / -0.099R、建値だけ +0.055R / +0.086R / +0.027R・勝率22%）
#                   建値だけとは合計がほぼ同じだが、前半・後半の差が小さく、伸びた分も残せる。
# 実際の取引131件(9〜10月)の再現でも、10月は -13.8R → trail10 で -6.1R だった。
EXIT_RULE = {"mtf": "advice", "day": "be05_trail", "swing": "be05_trail"}
LOCK_STEP_R = 0.3     # トレールの通知は、SLを前回より0.3R以上上げられる時だけ（通知が多くなりすぎないように）
# TPの手前で「TPを伸ばす」（使う人の発案・2026-12-01）。指値TPに届くのは稀なので、届きそうな時の伸びを取る。
#   ① 含み益がTPまでの70%に来たら: 指値TPを +2R 先へ、逆指値を TPの半分 へ
#   ② 元のTPを越えたら: 逆指値を 元のTP−0.2R へ（逆指値は今の値より不利な側にしか置けないので、越えてから）
# 5年検証（デューカスコピー・今の降り方と組み合わせ・同じ取引で比較）で、3モードとも前半・後半の両方で上回った:
#   mtf   +0.007R → +0.018R（前半 +0.004→+0.016 / 後半 +0.010→+0.020。6年すべてで上）
#   swing +0.018R → +0.019R（前半 +0.049→+0.050 / 後半 -0.014→-0.013）
#   day   -0.023R → -0.020R（前半 -0.018→-0.015 / 後半 -0.027→-0.025。デイは伸ばしても負けが確定のまま）
TP_EXT_MODES = ("mtf", "swing", "day")
# 合図はTPまで70%（2026-12-02 に90%から変更）。5分ごとの確認では、90%からTPまでの間に間に合わず
# OCOが先に約定することがあった（GBP/JPY 15:20 約8割 → 15:25 約定済み）。5年検証で、70%は
# 3モードとも今の降り方より前半・後半とも上、90%と比べても同等以上:
#   mtf +0.018→+0.019R / swing +0.021→+0.023R / day -0.019→-0.011R（今の降り方＋TP延長+2Rどうし）
TP_EXT_TRIGGER_LIVE = 0.7
TP_EXT_NEW_TP_R = 2.0
TP_EXT_BUF_R = 0.2
NOTIFY_TP_EXT_TO_LINE = True   # 急ぐ通知（その場で注文を直す）なのでLINEへ
NOTIFY_EXIT_TO_LINE = True
# mtf の保有中に「入った根拠（上位足の向き）」が弱まった・なくなった・戻った時はLINEにも送る。
# OCOでは拾えない情報で、判断に使うのはこちら。状態が変わった時の1通だけ。
NOTIFY_BASIS_TO_LINE = True

VALID_BARS = 3
MAX_CHASE_RATIO = 0.5

# ===== 保有中の利確/損切り判定（建値ベース・シグナル監視） =====
ADV_OPP   = 0.25   # スコア×保有方向 がこの値以下なら「逆シグナル」
ADV_SUPP  = 0.15   # この値以上なら順方向継続（ホールド）
ADV_DECAY = 0.10   # |スコア| がこの値未満なら勢い減衰
TRAIL_ATR = 1.0    # 最高益から ×ATR 押し戻したらトレール利確
TOUCH_LOOKBACK_MIN = 12  # B: cron間隔(最短5分)＋遅延を吸収。直近この分数の足の高安でTP/SLタッチを検出
PROFIT_ATR = 1.0   # この含み益(×ATR)以上＋反転でしっかり利確
ADX_WEAK  = 20.0   # ADXがこの値未満で勢い喪失

# ===== シグナル統計（想定保有時間・TP勝率）：重いので約60分キャッシュ =====
STATS_TTL_SEC = 3600
# モード別の統計期間。シグナル頻度が低いモードほど長く取らないと
# 最低件数(8件)に届かず統計が作れない。
# mtf は上位足と押し目が揃ったときだけ入るため 1通貨あたり1日0.7件しか出ない。
# 3日(既定)では平均2件で毎回 None になり、前のモードの統計が残り続けていた。
STATS_DAYS = {"scalp": 3, "day": 8, "swing": 20, "mtf": 45}
STATS_MAX_BARS = {"scalp": 1000, "day": 1000, "swing": 1000, "mtf": 4500}

NEWS_BLACKOUT = []          # 手書きの予備リスト（"YYYY-MM-DD HH:MM"・全通貨一律）。通常は空でOK
BLACKOUT_MIN = 15           # 発表前後この分数はエントリー見送り
WARN_BEFORE_MIN = 60        # 保有ポジションは発表この分前から「まもなく発表」警告
NEWS_FILE = data_path("news_blackout.json")   # news-calendar.yml が毎日生成する自動取得カレンダー
NEWS_STALE_DAYS = 3         # カレンダーがこの日数より古かったら警告（回避が黙って無効化されるのを防ぐ）
# 通貨ペア → 影響する国/通貨。クロス円なのでJPYは全ペア共通。AUDは最大輸出先の中国(CNY)も対象。
PAIR_COUNTRIES = {
    "USD_JPY": {"USD", "JPY"},
    "EUR_JPY": {"EUR", "JPY"},
    "GBP_JPY": {"GBP", "JPY"},
    "AUD_JPY": {"AUD", "JPY", "CNY"},
}
_NEWS_CACHE = None

# ===== MTF（マルチタイムフレーム）=====
# "show"  … 上位足トレンドを表示するだけ（エントリーは止めない）※推奨・初期値
# "filter"… 上位足と方向が一致しないエントリーを見送る（効果を実データで確認してから）
# "off"   … 何もしない
MTF_MODE = "block_opposite"
# "show"           … 表示のみ（エントリーを止めない）
# "block_opposite" … ★上位足と逆行するエントリーだけ見送る（レンジは通す）※実トレード337件で検証済み
#                    順張り46%/レンジ32%/逆行25%（勝率）、逆行は平均-66円で順張りの5.5倍の損失だった
# "filter"         … 順張り時のみ許可（最も厳格）
# "off"            … 無効
MTF_TFS = ("1hour", "4hour")   # 中期足・長期足
MTF_EMA = (12, 26)             # 上位足のトレンド判定EMA

# ===== 時間帯フィルタ（現在は無効） =====
# 【撤去の経緯】当初は「実績で負けが集中した時間帯」を避ける目的で導入したが、
#   ① その集計は GMO CSV に建玉時刻が無いため“決済時刻”ベースになっていた（実データで55%の取引が別の時台に計上）
#   ② エントリー時刻で集計し直したところ、遮断していた 16時台(+333円) と 21時台(+716円) は
#      実際にはプラスで、止めるべきではなかった
#   ③ 24時台すべてで勝率のWilson95%信頼区間が基準勝率を跨いでおり、
#      「有意に悪い時間帯」は1つも無い（＝学習補正で偶然を排除したのと同じ基準では採用できない）
# 以上より、統計的根拠のないフィルタとして無効化した。
# 再検討するなら、エントリー時刻ベースで各時台30件以上を貯め、Wilson下限/上限で判定すること。
HOUR_FILTER_ON = False
BAD_HOURS = set()   # JSTの時台。HOUR_FILTER_ON=True にする場合のみ使う
# モード別に、建てない時間帯（JST）。採用の条件は先に決めてある：
#   1年検証で前半・後半とも負け、かつ95%区間の上限が0未満、かつ実際の取引でも負けている。
# デイのNY時間（21〜6時）は 2026-10-11 の検証で
#   1年 1,406件 -0.208R/回 [-0.271,-0.144]・前半 -0.196R・後半 -0.220R（TPかSLまで持った場合）
#   実際のデイ取引（9/1〜10/10）でもこの時間帯は20件3勝・合計 -12.2R。
# デイの欧州時間(15〜21時)も1年では負け(-0.092R)だが、実際の取引では20件13勝 +13.8R と
# 食い違うので止めない（答え合わせパネルで見続ける）。上位足フォロー・スイングのNY時間は
# 1年の区間が0をまたぐか片方の半期だけの負けなので、条件を満たさず止めない。
SESSION_BLOCK = {
    "day": {"NY(21-6)": "NY時間(21〜6時)のデイは1年検証で前半・後半とも負け（約-0.2R/回）のため見送り"},
}


def session_block_reason(mode, now=None):
    """そのモードで、今の時間帯は建てないことにしているか。理由の文字列か None。"""
    now = now or datetime.datetime.now(JST)
    return (SESSION_BLOCK.get(mode) or {}).get(session_of_hour(now.hour))

# 往復コスト(pips)。index.html の SPREAD と同じ値。バックテストで引かないと
# 「1Rが数pips」のスキャルほど結果が実態より良く出てしまう。
SPREAD_PIPS = {"USD_JPY": 0.2, "EUR_JPY": 0.4, "GBP_JPY": 0.9, "AUD_JPY": 0.5}
DEFAULT_SPREAD_PIPS = 0.5
# 1Rに対するスプレッド比率がこれを超えたら警告する。実測でscalpは0.347だった。
COST_R_WARN = 0.15
# 併用時のリスク管理
BLOCK_DUPLICATE = True      # 同じ通貨・同じ方向を複数モードで同時に持たない
RISK_CAP_PCT = float(os.environ.get("RISK_CAP_PCT", "5"))   # 合計リスクの上限（資金比%）
ACCOUNT_JPY = float(os.environ.get("ACCOUNT_JPY", "0"))     # 資金。0なら上限判定しない

PIP_SIZE = 0.01
DEFAULT_LOT = 10000
POSITIONS_FILE = data_path("positions.json")
STATUS_FILE = data_path("status.json")
# ===== エントリー記録簿 =====
# ポジションを削除しても消えない追記専用ログ。GMOのCSV(銘柄名＋建単価)と後から突き合わせ、
# 「上位足と逆行していたエントリーの成績」などを検証するために使う。
ENTRY_LOG_FILE = data_path("entry_log.json")
ENTRY_LOG_MAX = 2000            # 古いものから間引く上限
STRONG_MULT = 1.5               # スコアが新規閾値のこの倍以上なら「強シグナル」扱い
CHART_POINTS = 60
BASE = "https://forex-api.coin.z.com/public/v1"
API_TIMEOUT = 15
API_WORKERS = int(os.environ.get("API_WORKERS", "4"))   # 同時接続数。増やしすぎるとAPI側に弾かれる
_OHLC_CACHE = {}
_KLINE_DAY_CACHE = {}     # (symbol, interval, date) -> {openTime: (high,low,close)}
_MTF_CACHE = {}           # symbol -> mtf_view の結果
_SCORE_CACHE = {}         # symbol -> score_pair の結果
_SERIES_CACHE = {}        # (symbol, 足, 本数) -> 指標の系列（しきい値スイープで使い回す）
_WARNINGS = []            # 実行中に起きた異常。status.json に載せて画面から見えるようにする
_tls = threading.local()
_warn_lock = threading.Lock()
_kline_lock = threading.Lock()
_kline_locks = {}


@contextlib.contextmanager
def use_mode(mode):
    """一時的に別モードの設定で計算する。

       保有ポジションは『そのポジション自身のモード』の物差しで評価しないといけない。
       例えばスイング建玉(SL=1時間ATR×1.8≒36pips)をデイの15分ATRで見ると、
       含み益の評価が約2.9倍に膨らみ、トレール利確が本来より早く発火する。"""
    global MODE, P, TECH_W, FUND_W
    prev = (MODE, P, TECH_W, FUND_W)
    if mode in PARAMS:
        MODE = mode
        P = PARAMS[mode]
        TECH_W, FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    try:
        yield MODE
    finally:
        MODE, P, TECH_W, FUND_W = prev


def pos_mode(p):
    """ポジションが属するモード。無ければ現在のモード。"""
    m = (p.get("mode") or p.get("entry_mode") or "").lower()
    return m if m in PARAMS else MODE


def is_private_text(msg, tag=None):
    """建玉や金額が分かる警告か。公開のログと公開の status.json には出さない。"""
    return tag in ("margin", "risk-cap") or bool(re.search(r"\d円|建玉|保有", str(msg)))


def warn(msg, tag=None, surface=True):
    """警告をログに出す。surface=True のものだけ status.json 経由で画面にも出す。

       画面に出すのは「ユーザーが見ているものが実際に劣化した時」だけにする。
       内部のリトライやフォールバックで自動的に埋め合わせが効く失敗まで出すと、
       正常に動いているのにエラーが出ているように見えてしまう。"""
    hide = os.environ.get("GITHUB_ACTIONS") == "true" and is_private_text(msg, tag)
    print(f"[WARN] {tag or '個人の情報を含む警告'}（内容は画面で確認）" if hide else f"[WARN] {msg}", file=sys.stderr)
    if not surface:
        return
    with _warn_lock:
        if tag and any(w.get("tag") == tag for w in _WARNINGS):
            return
        if len(_WARNINGS) < 20:
            _WARNINGS.append({"tag": tag or "warn", "msg": msg})


def _session():
    """スレッドごとに使い回すHTTPセッション。TLSハンドシェイクの繰り返しを避ける。"""
    s = getattr(_tls, "sess", None)
    if s is None:
        s = requests.Session()
        try:
            s.headers.update({"User-Agent": "fx-signal-notifier"})
        except Exception:
            pass
        _tls.sess = s
    return s


API_BREAKER_AFTER = 5     # 連続でこの回数コケたらAPI全体がダメとみなし、以降は1発勝負にする
_fail_streak = [0]
# GMOのメンテナンス中（ERR-5201）に当たったか。毎週土曜の朝などのメンテ中に検証を回すと、
# 足が1本も取れずに「失敗」になっていた（Long Backtest の失敗7回はすべて土曜）。呼び出し側が見て「見送り」にする
API_MAINTENANCE = [False]


def api_get(path, params=None, retries=3, timeout=API_TIMEOUT, quiet=False):
    """GMO Public API を叩く共通口。接続を使い回し、失敗は指数バックオフで再試行する。
       status!=0 / 5xx / 429 / 例外 のいずれもリトライ対象。全滅なら None を返す。

       API側が完全に落ちている時に全リクエストで律儀に待つと1回の実行が何分もかかるので、
       連続失敗が続いたらリトライを打ち切る（サーキットブレーカー）。
       1件でも成功したら通常動作に戻す。"""
    if _fail_streak[0] >= API_BREAKER_AFTER:
        retries = 1
    last = None
    for n in range(1, retries+1):
        try:
            r = _session().get(f"{BASE}{path}", params=params, timeout=timeout)
            code = getattr(r, "status_code", 200)
            if code == 429:
                last = "HTTP 429 (レート制限)"
                warn("APIにレート制限されています。環境変数 API_WORKERS を下げてください"
                     f"（現在 {API_WORKERS}）", tag="rate-limit")
            elif code >= 500:
                last = f"HTTP {code}"
            else:
                j = r.json()
                if j.get("status") == 0:
                    _fail_streak[0] = 0
                    return j
                # status も messages も無い想定外の応答は、中身そのものを残さないと後で追えない
                detail = j.get("messages") if j.get("messages") is not None else j
                last = f"status={j.get('status')} {str(detail)[:120]}"
                if "ERR-5201" in str(detail) or "MAINTENANCE" in str(detail).upper():
                    API_MAINTENANCE[0] = True
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        if n < retries:
            time.sleep(min(2 ** (n-1), 4))
    _fail_streak[0] += 1
    if _fail_streak[0] == API_BREAKER_AFTER:
        warn(f"API連続失敗{API_BREAKER_AFTER}回。以降は再試行を打ち切って早く抜ける", tag="breaker")
    warn(f"API失敗 {path} {params or ''}: {last}", tag=f"api:{path}", surface=not quiet)
    return None


def klines_day(symbol, datestr, interval=None):
    """1日(または1年)ぶんのローソク足。同じ日を二度取りに行かないよう実行中はキャッシュする。
       並列取得でも同じ日に同時に飛ばないようキー単位でロックする。"""
    interval = interval or P["interval"]
    key = (symbol, interval, datestr)
    hit = _KLINE_DAY_CACHE.get(key)
    if hit is not None:
        return hit
    with _kline_lock:
        lk = _kline_locks.setdefault(key, threading.Lock())
    with lk:
        hit = _KLINE_DAY_CACHE.get(key)
        if hit is not None:
            return hit
        rows = {}
        # 1日ぶんが取れなくても前日以前で埋まるので、ここでは画面に出さない（ログには残る）。
        # 例: JSTの日付が変わった直後は当日ぶんがまだ無く、毎日必ず1回は空振りする。
        j = api_get("/klines", {"symbol": symbol, "priceType": PRICE_TYPE,
                                "interval": interval, "date": datestr}, quiet=True)
        if j:
            for k in j.get("data", []):
                rows[int(k["openTime"])] = (float(k["high"]), float(k["low"]), float(k["close"]))
        _KLINE_DAY_CACHE[key] = rows
        return rows


def warm_up(symbols):
    """1回の実行で要る外部データ（市場状態・現在値・ローソク足・上位足）をまとめて並列取得する。
       APIは待ち時間が支配的なので、ここで束ねるだけで実行時間が大きく縮む。
       戻り値: (market_open, ticker)"""
    syms = [x for x in dict.fromkeys(symbols) if x]
    with ThreadPoolExecutor(max_workers=max(1, API_WORKERS)) as ex:
        f_open = ex.submit(market_is_open)
        f_tick = ex.submit(fetch_ticker)
        futs = [ex.submit(get_ohlc, x) for x in syms]
        if MTF_MODE != "off":
            futs += [ex.submit(mtf_view, x) for x in syms]
        for f in futs:
            try:
                f.result()
            except Exception as e:
                warn(f"先読み失敗: {e}", tag="prefetch")
        try:
            mo = f_open.result()
        except Exception:
            mo = True
        try:
            tk = f_tick.result()
        except Exception as e:
            warn(f"ticker取得失敗: {e}", tag="ticker"); tk = {}
    return mo, tk


def get_ohlc(symbol):
    need = max(P["ema_s"], P["macd"][1], P["adx"]*2, P["atr"]) + CHART_POINTS + 30
    # 足の種類と必要本数ごとに持つ。足が同じでもモードで必要本数が違うことがあり、
    # 一緒にすると本数の足りないリストを使い回してしまう。
    key = (symbol, P["interval"], need)
    if key in _OHLC_CACHE:
        return _OHLC_CACHE[key]
    today = datetime.datetime.now(JST).date()
    rows = {}
    for back in range(0, 7):
        d = today - datetime.timedelta(days=back)
        rows.update(klines_day(symbol, d.strftime("%Y%m%d")))
        if len(rows) >= need:
            break
    out = [rows[t] for t in sorted(rows)]
    if not out:
        warn(f"{symbol} のローソク足が取得できませんでした", tag=f"ohlc:{symbol}")
    _OHLC_CACHE[key] = out
    return out


def fetch_ticker():
    """現在値を取る。1件も取れないと画面から価格も保有ポジションも消えるため、必ず再試行する。"""
    out = {}
    j = api_get("/ticker", retries=3, timeout=10)
    for d in ((j or {}).get("data") or []):
        try:
            out[d["symbol"]] = {"bid": float(d["bid"]), "ask": float(d["ask"])}
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        warn("現在値(ticker)を取得できませんでした", tag="ticker")
    return out


def market_is_open():
    j = api_get("/status", retries=2, timeout=10, quiet=True)
    if not j:
        return True   # 判定できない時は開いている前提（判定を止めない）
    return (j.get("data") or {}).get("status") == "OPEN"


def read_json(path, default=None):
    """JSONを読む。開いたファイルは必ず閉じる。読めなければ default。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj, indent=2):
    """JSONを書く。一時ファイルに書いてから置き換える（途中で止まっても壊れない）。

       直接書くと、書いている最中にジョブが打ち切られた時（timeout-minutes）に
       中身が途中までのファイルが残る。status.json が壊れると次の回は前回の合図を
       読めず、出ている合図を全部「新規」とみなして通知し直す。
       positions.json なら保有ポジションそのものが消える。"""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


# ===== status.json のうち個人の情報だけを分ける =====
# 非公開の場所を使っている時は status_private.json に個人の分を書く。only の段階では、公開の status.json からそれを抜く。
# 画面（priv.js の mergeStatus）と同じ形で合わせる。
STATUS_PRIVATE_FILE = data_path("status_private.json")
STATUS_PRIVATE_KEYS = ("risk", "margin", "open_positions", "closed_positions")
GOTOBI_PRIVATE_KEYS = ("units", "equity", "max_loss_yen", "bias", "by_lev", "alone", "risk_pct")
_SKIP_PRIVATE = re.compile(r"保有|合計リスク|円")


def split_status(st):
    """status → (公開してよい分, 個人の分)"""
    pub, prv = dict(st), {"generated_at": st.get("generated_at"), "top": {}, "gotobi": {}, "gotobi_next": {}, "skip": {}}
    for k in STATUS_PRIVATE_KEYS:
        if k in pub:
            prv["top"][k] = pub.pop(k)
    pub["open_positions"], pub["closed_positions"] = [], []
    if "warnings" in pub:
        prv["top"]["warnings"] = pub["warnings"]
        pub["warnings"] = [w for w in pub["warnings"] if not is_private_text(w.get("msg"), w.get("tag"))]
        if not pub["warnings"]:
            del pub["warnings"]
    for g in ("gotobi", "gotobi_next"):
        if isinstance(pub.get(g), dict):
            prv[g] = {k: v for k, v in pub[g].items() if k in GOTOBI_PRIVATE_KEYS}
            pub[g] = {k: v for k, v in pub[g].items() if k not in GOTOBI_PRIVATE_KEYS}
    pairs = []
    for p in pub.get("pairs") or []:
        if p.get("skip_reason") and _SKIP_PRIVATE.search(p["skip_reason"]):
            prv["skip"][p["symbol"]] = p["skip_reason"]; p = dict(p, skip_reason=None)
        pairs.append(p)
    if "pairs" in pub:
        pub["pairs"] = pairs
    return pub, prv


def merge_status(pub, prv):
    """split_status の逆。"""
    if not prv:
        return pub
    st = dict(pub, **(prv.get("top") or {}))
    if "margin" not in (prv.get("top") or {}):
        st.pop("margin", None)
    for g in ("gotobi", "gotobi_next"):
        if isinstance(st.get(g), dict):
            st[g] = dict(st[g], **(prv.get(g) or {}))
    sk = prv.get("skip") or {}
    if sk and st.get("pairs"):
        st["pairs"] = [dict(p, skip_reason=sk[p["symbol"]]) if p.get("symbol") in sk else p for p in st["pairs"]]
    return st


def read_status(default=None):
    st = read_json(STATUS_FILE, default)
    if PRIVATE_STATE == "ok" and isinstance(st, dict) and os.path.exists(STATUS_PRIVATE_FILE):
        st = merge_status(st, read_json(STATUS_PRIVATE_FILE))
    return st


def write_status(st):
    if not PRIVATE_STATE:
        write_json(STATUS_FILE, st)
        return
    st = {k: v for k, v in st.items() if k != "private"}
    pub, prv = split_status(st)
    if PRIVATE_STATE == "ok":
        write_json(STATUS_PRIVATE_FILE, prv)
    out = pub if PRIVATE_MODE == "only" else st
    write_json(STATUS_FILE, dict(out, private="on" if PRIVATE_STATE == "ok" else "error"))


PRIVATE_ALERT_FILE = data_path("private_alert.json")


def private_guard(line=None, mail=None, now=None):
    """非公開の場所を開けない時に知らせる。1回の失敗は通信の不調のことがあるので、2回続いたら送り、6時間ごとに繰り返す。
       戻り値: 建玉が分からないまま動いているか（only の段階で開けない時）。"""
    st = read_json(PRIVATE_ALERT_FILE) or {}
    if PRIVATE_STATE != "fail":
        if st.get("n"):
            write_json(PRIVATE_ALERT_FILE, {"n": 0})
            if st.get("at"):
                (line or notify_line)("✅ 建玉の保管場所（非公開）をまた読めるようになりました。見張りを再開しています")
        return False
    now = now or datetime.datetime.now(JST)
    n, at = int(st.get("n") or 0) + 1, st.get("at")
    blind = PRIVATE_MODE == "only"
    if n >= 2 and (not at or now.timestamp() - at >= 6 * 3600):
        msg = ("🚨 建玉の保管場所（非公開）を読めません\n"
               + ("保有中の建玉の見張り（利確・損切り・維持率の通知）が止まっています。GMOの画面で直接確認してください。\n" if blind
                  else "今は公開側の写しで見張りを続けています。\n")
               + "鍵（トークン）の期限切れが一番多い原因です。GitHubで PRIVATE_DATA_TOKEN を作り直してください")
        (line or notify_line)(msg); (mail or notify_mail)("【FX】🚨 建玉の保管場所を読めません", msg)
        at = now.timestamp()
    write_json(PRIVATE_ALERT_FILE, dict({"n": n}, **({"at": at} if at else {})))
    return blind


def clamp(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def ema_series(v, p):
    if len(v) < p:
        return [None]*len(v)
    k = 2/(p+1); out = [None]*len(v); e = sum(v[:p])/p; out[p-1] = e
    for i in range(p, len(v)):
        e = v[i]*k + e*(1-k); out[i] = e
    return out


def ema(v, p):
    s = ema_series(v, p)
    return s[-1] if s else None


def rsi(v, p):
    if len(v) < p+1:
        return None
    d = [v[i]-v[i-1] for i in range(1, len(v))]
    g = [max(x, 0.0) for x in d]; l = [max(-x, 0.0) for x in d]
    ag, al = sum(g[:p])/p, sum(l[:p])/p
    for i in range(p, len(d)):
        ag = (ag*(p-1)+g[i])/p; al = (al*(p-1)+l[i])/p
    return 100.0 if al == 0 else 100.0 - 100.0/(1.0+ag/al)


def macd(v, f, s, sig):
    ef, es = ema_series(v, f), ema_series(v, s)
    ml = [ (ef[i]-es[i]) if (ef[i] is not None and es[i] is not None) else None for i in range(len(v))]
    vals = [m for m in ml if m is not None]
    if len(vals) < sig+1:
        return None
    ss = ema_series(vals, sig)
    if ss[-1] is None or ss[-2] is None:
        return None
    hist = vals[-1]-ss[-1]; hist_prev = vals[-2]-ss[-2]
    return vals[-1], ss[-1], hist, hist_prev


def bollinger(v, p, k):
    if len(v) < p:
        return None
    w = v[-p:]; mid = sum(w)/p
    sd = (sum((x-mid)**2 for x in w)/p) ** 0.5
    return mid, mid+k*sd, mid-k*sd, sd


def atr(ohlc, p):
    if len(ohlc) < p+1:
        return None
    trs = []
    for i in range(1, len(ohlc)):
        h, l, _ = ohlc[i]; pc = ohlc[i-1][2]
        trs.append(max(h-l, abs(h-pc), abs(l-pc)))
    a = sum(trs[:p])/p
    for i in range(p, len(trs)):
        a = (a*(p-1)+trs[i])/p
    return a


def adx(ohlc, p):
    if len(ohlc) < 2*p+1:
        return None
    pdm, mdm, tr = [], [], []
    for i in range(1, len(ohlc)):
        h, l, c = ohlc[i]; ph, pl, pc = ohlc[i-1]
        up, dn = h-ph, pl-l
        pdm.append(up if (up > dn and up > 0) else 0.0)
        mdm.append(dn if (dn > up and dn > 0) else 0.0)
        tr.append(max(h-l, abs(h-pc), abs(l-pc)))
    def wilder(a):
        s = sum(a[:p]); out = [s]
        for i in range(p, len(a)):
            s = s - s/p + a[i]; out.append(s)
        return out
    atrs, pds, mds = wilder(tr), wilder(pdm), wilder(mdm)
    pdi = [100*pds[i]/atrs[i] if atrs[i] else 0 for i in range(len(atrs))]
    mdi = [100*mds[i]/atrs[i] if atrs[i] else 0 for i in range(len(atrs))]
    dx = [100*abs(pdi[i]-mdi[i])/((pdi[i]+mdi[i]) or 1) for i in range(len(pdi))]
    if len(dx) < p:
        av = sum(dx)/len(dx)
    else:
        av = sum(dx[:p])/p
        for i in range(p, len(dx)):
            av = (av*(p-1)+dx[i])/p
    return av, pdi[-1], mdi[-1]


# ---------------- 指標の「系列版」 ----------------
# EMA/RSI/MACD/BB/ATR/ADX はいずれも causal（そのバーまでの値だけで決まる）。
# よって末尾までまとめて計算した系列の i 番目は、oh[:i+1] で計算し直した値と一致する。
# バックテストでバーごとに全指標を作り直す O(n^2) を O(n) にするための土台。

def rsi_series(v, p):
    out = [None]*len(v)
    if len(v) < p+1:
        return out
    d = [v[i]-v[i-1] for i in range(1, len(v))]
    g = [max(x, 0.0) for x in d]; l = [max(-x, 0.0) for x in d]
    ag, al = sum(g[:p])/p, sum(l[:p])/p
    out[p] = 100.0 if al == 0 else 100.0 - 100.0/(1.0+ag/al)
    for i in range(p, len(d)):
        ag = (ag*(p-1)+g[i])/p; al = (al*(p-1)+l[i])/p
        out[i+1] = 100.0 if al == 0 else 100.0 - 100.0/(1.0+ag/al)
    return out


def atr_series(ohlc, p):
    out = [None]*len(ohlc)
    if len(ohlc) < p+1:
        return out
    trs = []
    for i in range(1, len(ohlc)):
        h, l, _ = ohlc[i]; pc = ohlc[i-1][2]
        trs.append(max(h-l, abs(h-pc), abs(l-pc)))
    a = sum(trs[:p])/p
    out[p] = a
    for i in range(p, len(trs)):
        a = (a*(p-1)+trs[i])/p
        out[i+1] = a
    return out


def adx_series(ohlc, p):
    """各バー末尾での (ADX, +DI, -DI)。データ不足のバーは None（adx()の判定条件と同じ）。"""
    out = [None]*len(ohlc)
    if len(ohlc) < 2*p+1:
        return out
    pdm, mdm, tr = [], [], []
    for i in range(1, len(ohlc)):
        h, l, c = ohlc[i]; ph, pl, pc = ohlc[i-1]
        up, dn = h-ph, pl-l
        pdm.append(up if (up > dn and up > 0) else 0.0)
        mdm.append(dn if (dn > up and dn > 0) else 0.0)
        tr.append(max(h-l, abs(h-pc), abs(l-pc)))
    def wilder(a):
        s = sum(a[:p]); res = [s]
        for i in range(p, len(a)):
            s = s - s/p + a[i]; res.append(s)
        return res
    atrs, pds, mds = wilder(tr), wilder(pdm), wilder(mdm)
    pdi = [100*pds[i]/atrs[i] if atrs[i] else 0 for i in range(len(atrs))]
    mdi = [100*mds[i]/atrs[i] if atrs[i] else 0 for i in range(len(atrs))]
    dx = [100*abs(pdi[i]-mdi[i])/((pdi[i]+mdi[i]) or 1) for i in range(len(pdi))]
    av = sum(dx[:p])/p
    # dx[j] は「oh[:j+p+1] まで見た時点」の値。adx()のガード(2p+1本必要)に合わせて j>=p から出す。
    for j in range(p, len(dx)):
        av = (av*(p-1)+dx[j])/p
        out[j+p] = (av, pdi[j], mdi[j])
    return out


def macd_hist_series(v, f, s, sig):
    """各バーの (ヒストグラム, 1本前のヒストグラム)。データ不足は None。"""
    out = [None]*len(v)
    ef, es = ema_series(v, f), ema_series(v, s)
    idx, vals = [], []
    for i in range(len(v)):
        if ef[i] is not None and es[i] is not None:
            idx.append(i); vals.append(ef[i]-es[i])
    if len(vals) < sig+1:
        return out
    ss = ema_series(vals, sig)
    for j in range(1, len(vals)):
        if ss[j] is None or ss[j-1] is None:
            continue
        out[idx[j]] = (vals[j]-ss[j], vals[j-1]-ss[j-1])
    return out


def bb_series(v, p, k):
    """各バーの (中心線, 標準偏差)。bollinger()と同じ式（丸め誤差も含めて一致させる）。"""
    out = [None]*len(v)
    for i in range(p-1, len(v)):
        w = v[i-p+1:i+1]
        mid = sum(w)/p
        sd = (sum((x-mid)**2 for x in w)/p) ** 0.5
        out[i] = (mid, sd)
    return out


def _compose_score(symbol, price, ef, es, rv, hist, hist_prev, bb_mid, bb_sd, a, adx_val):
    """スコア合成の唯一の実装。ライブ判定(score_pair)とバックテストが必ず同じ式を通る。"""
    adxf = max(clamp(adx_val/40.0, 0.0, 1.0), 0.25)
    ema_sig = clamp((ef-es)/(a if a else 1e-9))
    macd_sig = clamp(hist/(0.6*a if a else 1e-9))
    if hist > hist_prev: macd_sig = clamp(macd_sig+0.1)
    elif hist < hist_prev: macd_sig = clamp(macd_sig-0.1)
    rsi_sig = clamp((rv-50)/50.0)
    bb_sig = clamp((price-bb_mid)/(P["bb"][1]*bb_sd if bb_sd else 1e-9))
    tech = clamp(W_EMA*ema_sig*adxf + W_MACD*macd_sig*adxf + W_RSI*rsi_sig + W_BB*bb_sig)
    fund = clamp(FUND_BIAS.get(symbol, 0.0))
    total = clamp(TECH_W*tech + FUND_W*fund)
    return {"tech": tech, "fund": fund, "total": total,
            "ema_sig": ema_sig, "macd_sig": macd_sig, "bb_sig": bb_sig}


def judge_value(r):
    """しきい値と比べる点数。judge="tech" のモードはテクニカルだけ、それ以外は total。"""
    return r["tech"] if P.get("judge") == "tech" else r["total"]


def entry_side(symbol, total, rv, th, aligned=None, pullback=None):
    """そのモードのエントリー判定。ライブもバックテストもここを通す。

       aligned は上位足の一致方向。バックテストは過去の値を渡し、
       ライブは省略して mtf_view() の現在値を使う。
       pullback は押し目/戻りのRSI基準 (lo, hi)。検証で振るためだけの差し替え口で、
       省略すれば運用値 MTF_PULLBACK_RSI を使う。

       mtf_pullback は th（スコアしきい値）を一切見ない。
       そのためスコアのしきい値スイープはこのモードでは何も動かせず、
       代わりにここを振る必要がある（sweep_pullback）。"""
    if P.get("rule") == "mtf_pullback":
        al = aligned if aligned is not None else (mtf_view(symbol) or {}).get("aligned")
        lo, hi = pullback or MTF_PULLBACK_RSI
        if al == 1 and rv is not None and rv <= lo:
            return "買い"
        if al == -1 and rv is not None and rv >= hi:
            return "売り"
        return None
    return "買い" if total >= th else ("売り" if total <= -th else None)


def suggest_tp_sl(a):
    sl_pips = a * P.get("slm", SL_ATR_MULT) / PIP_SIZE
    tp_pips = sl_pips * P.get("tsr", TP_SL_RATIO)
    return (round(tp_pips, 1), round(sl_pips, 1))


def score_pair(symbol, ohlc=None):
    """1回の実行内では同じ足から同じスコアになるのでメモ化する（同一シンボルの再計算をやめる）。"""
    key = (symbol, MODE)
    if key in _SCORE_CACHE:
        return _SCORE_CACHE[key]
    r = _score_pair_uncached(symbol, get_ohlc(symbol) if ohlc is None else ohlc)
    _SCORE_CACHE[key] = r
    return r


def _score_pair_uncached(symbol, ohlc):
    closes = [r[2] for r in ohlc]
    if len(closes) < max(P["ema_s"], P["macd"][1], P["adx"]*2) + 2:
        return None
    price = closes[-1]
    ef, es = ema(closes, P["ema_f"]), ema(closes, P["ema_s"])
    rv = rsi(closes, P["rsi"])
    md = macd(closes, *P["macd"])
    bb = bollinger(closes, P["bb"][0], P["bb"][1])
    a = atr(ohlc, P["atr"])
    ax = adx(ohlc, P["adx"])
    if None in (ef, es, rv, a) or md is None or bb is None or ax is None:
        return None
    adx_val, pdi, mdi = ax
    r = _compose_score(symbol, price, ef, es, rv, md[2], md[3], bb[0], bb[3], a, adx_val)
    ema_sig, macd_sig, bb_sig = r["ema_sig"], r["macd_sig"], r["bb_sig"]
    tech, fund, total = r["tech"], r["fund"], r["total"]

    reasons = []
    if abs(ema_sig) > 0.2: reasons.append(f"EMA{'上' if ema_sig>0 else '下'}({P['ema_f']}vs{P['ema_s']})")
    if abs(macd_sig) > 0.2: reasons.append(f"MACDヒスト{'+' if md[2]>0 else '-'}")
    reasons.append(f"RSI{rv:.0f}")
    reasons.append(f"ADX{adx_val:.0f}{'(強)' if adx_val>=25 else '(弱)'}")
    _win = closes[-1-P["adx"]:-1]
    _hh = max(_win) if _win else price; _ll = min(_win) if _win else price
    _method = (("ブレイク" if (price>_hh or price<_ll) else "順張りMA") if adx_val>=25
               else ("レンジ逆張り" if abs(bb_sig)>=0.8 else "様子見"))
    reasons.insert(0, "手法:"+_method)

    th = P["th"]
    side = entry_side(symbol, judge_value(r), rv, th)
    tp_pips, sl_pips = suggest_tp_sl(a)
    return {"price":price, "ef":ef, "es":es, "rsi":round(rv,1), "adx":round(adx_val,1),
            "atr":round(a,4), "tp_pips":tp_pips, "sl_pips":sl_pips,
            "tech":round(tech,3), "fund":round(fund,3), "score":round(total,3),
            "side":side, "reasons":reasons,
            "ef_series":[round(x,3) if x is not None else None for x in ema_series(closes,P["ema_f"])[-CHART_POINTS:]],
            "es_series":[round(x,3) if x is not None else None for x in ema_series(closes,P["ema_s"])[-CHART_POINTS:]],
            "closes":[round(c,3) for c in closes[-CHART_POINTS:]]}


# ---------------- シグナル統計（想定保有時間・TP勝率） ----------------
def get_ohlc_hist(symbol, days, cap):
    """統計用の長めの足。日次キャッシュ経由なので get_ohlc が取った日は取り直さない。"""
    return get_ohlc_hist_timed(symbol, days, cap)[1]


# 検証の終わりの日。None なら今日。過去の期間（まだ使っていない年）で同じルールを試す時だけ入れる
STATS_END = None


def _stats_today():
    return STATS_END or datetime.datetime.now(JST).date()


def get_ohlc_hist_timed(symbol, days, cap):
    """(時刻リスト, 足リスト) を返す。上位足との突き合わせに時刻が要る。"""
    today = _stats_today()
    rows = {}
    for back in range(0, days+2):
        d = today - datetime.timedelta(days=back)
        rows.update(klines_day(symbol, d.strftime("%Y%m%d")))
        if len(rows) >= cap:
            break
    ts = sorted(rows)
    if len(ts) > cap:
        ts = ts[-cap:]
    return ts, [rows[t] for t in ts]


def _htf_window_closes(symbol, interval, days):
    """バックテスト期間ぶんの上位足終値。klines_day のキャッシュを共有する。"""
    today = _stats_today()
    if interval in ("4hour", "8hour", "12hour", "1day"):
        # 年単位で返る足。検証期間の最初の年まで遡る（1年なら今年と去年、3年なら4年ぶん）
        first = (today - datetime.timedelta(days=days + 2)).year
        keys = [{"date": str(y)} for y in range(today.year, first - 1, -1)]
    else:
        keys = [{"date": (today - datetime.timedelta(days=b)).strftime("%Y%m%d")}
                for b in range(0, days + 2)]
    return _htf_closes(symbol, interval, keys)


def htf_aligned_series(symbol, times, days):
    """各時刻における上位足の一致方向(1/-1/0)。htf_trend と同じ判定を過去に当てる。

       ただし『その時点で終値が確定しているバー』だけを使う。ライブは形成中のバーを
       見ているが、過去に対して同じことをすると未来の終値を覗くことになるため。"""
    if MTF_MODE == "off" or not times:
        return [0] * len(times)
    ef_p, es_p = MTF_EMA
    per_tf = []
    for tf in MTF_TFS:
        rows = _htf_window_closes(symbol, tf, days)
        ts = sorted(rows)
        closes = [rows[t] for t in ts]
        ef, es = ema_series(closes, ef_p), ema_series(closes, es_p)
        tr = []
        for i in range(len(ts)):
            if i < 1 or ef[i] is None or es[i] is None or ef[i-1] is None:
                tr.append(0)
            elif ef[i] > es[i] and ef[i] > ef[i-1]:
                tr.append(1)
            elif ef[i] < es[i] and ef[i] < ef[i-1]:
                tr.append(-1)
            else:
                tr.append(0)
        per_tf.append((ts, tr, BARMIN.get(tf, 60) * 60000))
    out = []
    for t in times:
        vals = []
        for ts, tr, dur in per_tf:
            i = bisect.bisect_right(ts, t - dur) - 1      # 終値が確定している最後のバー
            vals.append(tr[i] if 0 <= i < len(tr) else 0)
        out.append(vals[0] if (vals and all(v == vals[0] and v != 0 for v in vals)) else 0)
    return out


def _median(a):
    if not a:
        return None
    s = sorted(a); m = len(s)//2
    return s[m] if len(s) % 2 else (s[m-1]+s[m])/2


def _mark_context(symbol, times, oh, days):
    """総合判定（🟢/🟡/🔴）をバックテストで再現するための下準備（confluence_bt）。"""
    import confluence_bt as CB
    rows4 = _htf_window_closes(symbol, "4hour", days)
    ts4 = sorted(rows4)
    table = {}
    try:
        with open(BT_FILE, encoding="utf-8") as f:
            for m, v in ((json.load(f).get("modes") or {}).items()):
                d = {}
                for band, x in (((v.get("fast") or {}).get("adx")) or {}).items():
                    a = (x or {}).get("advice") or {}
                    if a.get("n"):
                        d[band] = [a["n"], a["avg_r"], a["ci_lo"], a["ci_hi"]]
                if d:
                    table[m] = d
    except Exception:
        table = {}
    return CB.MarkContext(MODE, symbol, times, oh, BARMIN.get(P["interval"], 1),
                          P["atr"], ts4, [rows4[t] for t in ts4], table)


# 長期検証用。リストを入れておくと compute_signal_stats が取引ごとに
# (エントリー時刻ms, 売買, {決済ポリシー: R}, 往復コストR) を足していく。通常は None。
TRADE_SINK = None


def compute_signal_stats(symbol, th_override=None, entry_range=None, rule=None,
                         pullback_override=None, marks=False):
    """過去バーを歩いて『シグナル→TP/SLのどちらに先に当たったか』を数える。

       th_override: しきい値を差し替えて検証する（「0.60で運用したら」を実際に回すため。
                    事後にスコア帯で切り分けるのとは別物で、エントリー地点も変わる）。
       pullback_override: mtfの押し目/戻りRSI基準 (lo, hi) を差し替える。
                    mtfは th を見ないので、しきい値検証はこちらで行う。
       rule: エントリー判定を差し替える。rule(ctx, i) -> "買い"/"売り"/None。
             別の仮説を、同じ検証手順（コスト控除・信頼区間・アウトオブサンプル）で
             比べるための差し替え口。None なら現行ロジック。
       entry_range: (下限, 上限) を0〜1の割合で指定し、エントリーする区間を限定する。
                    前半で決めたルールを後半で試す（アウトオブサンプル検証）ために使う。
                    指標は常に全期間で計算するので、区切りによる境界の歪みは出ない。
       指標はバーごとに作り直さず、全バーぶんを1回だけ計算して参照する（O(n^2)→O(n)）。
       判定式は _compose_score に一本化してあるのでライブ判定と必ず一致する。"""
    days = STATS_DAYS.get(MODE, 3); cap = STATS_MAX_BARS.get(MODE, 1000)
    times, oh = get_ohlc_hist_timed(symbol, days, cap)
    if len(oh) < 120:
        return None
    closes = [r[2] for r in oh]
    # 本番は上位足と逆行するシグナルを通知しない。ここで同じ条件にしないと
    # 「実際には届かないシグナル」まで混ざった数字になり、比較の意味が無くなる。
    blocked = 0
    warm = max(P["ema_s"], P["macd"][1], P["adx"]*2) + 5
    min_len = max(P["ema_s"], P["macd"][1], P["adx"]*2) + 2
    bar_min = BARMIN.get(P["interval"], 1)
    th = P["th"] if th_override is None else th_override
    # しきい値スイープでは同じ足に対して何度も呼ばれる。指標はしきい値に依存しないので
    # 1回だけ作って使い回す（スイープ18通りぶんの作り直しをやめる）。
    # モードを含める。足が同じでも指標の設定が違えば別の系列になるため。
    ck = (symbol, MODE, P["interval"], len(oh), days)
    cached = _SERIES_CACHE.get(ck)
    if cached is None:
        _atr = atr_series(oh, P["atr"])
        cached = (ema_series(closes, P["ema_f"]), ema_series(closes, P["ema_s"]),
                  rsi_series(closes, P["rsi"]), macd_hist_series(closes, *P["macd"]),
                  bb_series(closes, P["bb"][0], P["bb"][1]),
                  _atr, adx_series(oh, P["adx"]),
                  htf_aligned_series(symbol, times, days), _atr_pct_series(_atr))
        _SERIES_CACHE[ck] = cached
    ef_s, es_s, rsi_s, md_s, bb_s, atr_s, adx_s, aligned_s, atrpct_s = cached
    wins, losses = [], []
    policy_r = {}; band_r = {}; atr_r = {}; atr_skipped = [0]; fast_r = {}; filt_r = {}; cand_r = {}
    sess_r = {}
    n = len(oh); i = warm
    i_end = n - 1
    if entry_range:
        lo, hi = entry_range
        i = max(i, int(n * lo))
        i_end = min(i_end, int(n * hi))
    # marks=True の時だけ、各取引に画面と同じ総合判定を付ける（重いので本番集計でだけ使う）
    mctx = _mark_context(symbol, times, oh, days) if marks else None
    ctx = {"symbol": symbol, "oh": oh, "closes": closes, "times": times, "th": th,
           "ef": ef_s, "es": es_s, "rsi": rsi_s, "macd": md_s, "bb": bb_s,
           "atr": atr_s, "adx": adx_s, "aligned": aligned_s, "min_len": min_len}
    while i < i_end:
        side = None; total = 0.0
        a = atr_s[i]
        if a is not None and i+1 >= min_len:
            if rule is not None:
                side = rule(ctx, i)
            else:
                ef, es, rv = ef_s[i], es_s[i], rsi_s[i]
                md, bb, ax = md_s[i], bb_s[i], adx_s[i]
                if None not in (ef, es, rv) and None not in (md, bb, ax):
                    _r = _compose_score(symbol, closes[i], ef, es, rv,
                                        md[0], md[1], bb[0], bb[1], a, ax[0])
                    total = _r["total"]
                    side = entry_side(symbol, judge_value(_r), rv, th, aligned=aligned_s[i],
                                      pullback=pullback_override)
        if not side:
            i += 1; continue
        want = 1 if side == "買い" else -1
        al = aligned_s[i] if i < len(aligned_s) else 0
        if (MTF_MODE == "block_opposite" and al == -want) or \
           (MTF_MODE == "filter" and al != want):
            blocked += 1; i += 1; continue          # 本番と同じく見送る
        sl_pips = a * P.get("slm", SL_ATR_MULT) / PIP_SIZE
        tp_pips = sl_pips * P.get("tsr", TP_SL_RATIO)
        entry = closes[i]
        tp = entry + tp_pips*PIP_SIZE if side == "買い" else entry - tp_pips*PIP_SIZE
        sl = entry - sl_pips*PIP_SIZE if side == "買い" else entry + sl_pips*PIP_SIZE
        res = None; xj = None
        for j in range(i+1, n):
            h, l, _ = oh[j]
            if side == "買い":
                if l <= sl:
                    res = "sl"; xj = j; break
                if h >= tp:
                    res = "tp"; xj = j; break
            else:
                if h >= sl:
                    res = "sl"; xj = j; break
                if l <= tp:
                    res = "tp"; xj = j; break
        if res is None:
            break
        (wins if res == "tp" else losses).append(xj - i)
        # 同じシグナルを別の決済ポリシーで回した場合のRも記録する（比較の公平性のため
        # エントリー地点は共通、出口だけ変える）
        sim = _simulate_exit_policies(
            symbol, oh, closes, i, side, entry, tp, sl, sl_pips,
            ef_s, es_s, rsi_s, md_s, bb_s, atr_s, adx_s, th, aligned_s=aligned_s)
        # 往復スプレッドは1Rに対する比率で効く。SLが狭いほど重い。
        cost = SPREAD_PIPS.get(symbol, DEFAULT_SPREAD_PIPS) / sl_pips if sl_pips else 0.0
        for name, r in sim.items():
            policy_r.setdefault(name, []).append((r, cost))
        if TRADE_SINK is not None:     # 長期検証で、1回の計算から年別・前後半・時間帯別を出すため
            rs_ = {k: sim[k] for k in ("advice", "tp_sl") if k in sim}
            if TP_EXT_SINK:
                ext_ = _simulate_tp_extend(oh, i, side, entry, sl_pips)
                comb_ = _simulate_tp_extend_combined(symbol, oh, i, side, entry, sl_pips, ef_s, es_s, rsi_s,
                                                     md_s, bb_s, atr_s, adx_s, aligned_s=aligned_s)
                if ext_ and comb_:     # どちらかが決着しない取引は両方から外し、全部の形を同じ取引でそろえる
                    rs_.update(ext_); rs_.update(comb_)
            if LIMIT_SINK:
                rs_.update(_simulate_limit_entry(oh, i, side, entry, tp, sl, sl_pips))
            if TP_EXT_SINK:
                if TP_EXT_CHECK is not None and "c_rule" in rs_:   # テスト用: 同じ取引の既存の値と並べて残す
                    TP_EXT_CHECK.append((dict(rs_), dict(sim), _simulate_exit_candidates(
                        oh, i, side, entry, tp, sl, sl_pips, aligned_s=aligned_s)))
            TRADE_SINK.append((times[i], side, rs_, cost))
        if WATCH_SINK is not None:
            import watch_study
            WATCH_SINK.append({"t": times[i], "c": cost, "w": watch_study.study_trade(
                sys.modules[__name__], symbol, oh, i, side, entry, tp, sl, sl_pips * PIP_SIZE,
                {"ef": ef_s, "es": es_s, "rsi": rsi_s, "atr": atr_s, "md": md_s, "bb": bb_s, "adx": adx_s, "al": aligned_s}, th),
                "sim": {k: sim.get(k) for k in ("advice", "advice_watch")}})
        cand_ = _simulate_exit_candidates(oh, i, side, entry, tp, sl, sl_pips, aligned_s=aligned_s)
        if ENTRY_SINK is not None:
            ENTRY_SINK(symbol, times, oh, closes, i, side, entry, tp, sl, sl_pips,
                       {"ef": ef_s, "es": es_s, "rsi": rsi_s, "atr": atr_s, "md": md_s, "bb": bb_s, "adx": adx_s},
                       sim, cand_, cost, days, bar_min)
        for name, r in cand_.items():
            cand_r.setdefault(name, []).append((r, cost))
        # 建てた時間帯（JST）別。実際の取引の答え合わせで、欧州時間だけが大きく勝ち、
        # NY・東京時間が大きく負けていた。偶然かどうかを1年で確かめる。
        # OCOで持つ使い方なので tp_sl を主に見る（advice も並べる）。
        if i < len(times):
            sess = session_of_ms(times[i] + bar_min * 60000)
            for name in ("tp_sl", "advice"):
                if name in sim:
                    sess_r.setdefault(name, {}).setdefault(sess, []).append((sim[name], cost))
        band_r.setdefault(_score_band(abs(total), th, rsi_s[i], side), []).append((sim, cost))
        # 値幅が広い時ほど勝ちやすい、という体感を検証できるようにレジーム別にも残す。
        # 期間の頭は順位を出すだけの本数が無く区分が付かない。黙って落とすと
        # 帯の合計が採用数と合わなくなるので、件数を数えて表に出せるようにする。
        # 初動（短時間でどこまで含み益が伸びたか）を、型ごとに残す。
        # 期待値と別に持つ理由は FAST_BARS の定義のとおり。
        mfe = early_excursion(oh, i, side, entry, tp, sl, sl_pips * PIP_SIZE)
        if mfe is not None:
            adv = sim.get("advice")
            ctx_f = {"adx": adx_s[i][0] if adx_s[i] else None,
                     "aligned": al, "want": want, "rsi": rsi_s[i]}
            for fname, fn in DAY_FILTERS.items():
                try:
                    ok = fn(ctx_f)
                except Exception:
                    ok = False
                if ok and adv is not None:
                    filt_r.setdefault(fname, []).append((adv, cost))
            etp = early_tp_r(oh, i, side, entry, sl, sl_pips * PIP_SIZE)
            row = (mfe, 1 if mfe >= FAST_NEED_R else 0, adv, cost, etp)
            _ef = ef_s[i] if i < len(ef_s) else None
            stretch = (((closes[i] - _ef) * want / a)
                       if (_ef is not None and a) else None)
            for kind, band in (
                    ("adx", _band_of(ADX_BANDS, adx_s[i][0] if adx_s[i] else None)),
                    ("stretch", _band_of(STRETCH_BANDS, stretch)),
                    # al は相場そのものの向き。売買の向きを掛けないと
                    # 「売り＋下降トレンド（＝順行）」を逆行と数えてしまう。
                    ("aligned", ALIGNED_LABEL.get(al * want)),
                    ("side", "買い" if side == "買い" else "売り"),
                    ("rsi", _rsi_band(rsi_s[i], side))):
                if band:
                    fast_r.setdefault(kind, {}).setdefault(band, []).append(row)
            if mctx is not None:
                # 画面と同じ総合判定。ADXの配点は backtest.json 自身から来るので、
                # 同じ1年で採点して同じ1年で成績を見ることになる（甘く出る）。
                # それを除いたもの(mark_noadx)も並べて、ADXに頼った差かどうかを見る。
                _adx = adx_s[i][0] if adx_s[i] else None
                try:
                    _mk = mctx.marks(i, side, _adx, tp_pips, sl_pips)
                except Exception:
                    _mk = (None, None, {}, None)
                for kind, mk in zip(("mark", "mark_noadx", "mark_v2"),
                                    (_mk[0], _mk[1], _mk[3])):
                    if mk:
                        fast_r.setdefault(kind, {}).setdefault(mk, []).append(row)
                # 部品ごとにも分ける。総合判定が逆を向いていた時に、どの部品が
                # 逆を向いているのかを見分けるため（配点を直すならここが根拠になる）。
                import confluence_bt as _CB
                for pname, pv in (_mk[2] or {}).items():
                    if pname == "blackout":
                        continue            # 過去には再現できず全件✓なので分けても意味が無い
                    fast_r.setdefault("mp_" + pname, {}).setdefault(
                        _CB.part_label(pv), []).append(row)
        ab = _atr_band(atrpct_s[i] if i < len(atrpct_s) else None)
        if ab:
            slot = atr_r.setdefault(ab, {})
            for name, r in sim.items():
                slot.setdefault(name, []).append((r, cost))
        else:
            atr_skipped[0] += 1
        if mctx is not None:
            mctx.add_trade(i, xj, res)       # 次の取引の「期待値」判定に使う（決着済みだけ）
        i = xj + 1
    nn = len(wins) + len(losses)
    if nn < 8:
        return None
    tm = _median(wins); sm = _median(losses)
    out = {"n": nn, "th": round(th, 3), "tp_winrate": round(len(wins)/nn*100),
           "hold_tp_min": round(tm*bar_min) if tm is not None else None,
           "hold_sl_min": round(sm*bar_min) if sm is not None else None,
           "stats_ts": int(datetime.datetime.now(JST).timestamp()), "stats_mode": MODE}
    if P.get("rule") == "mtf_pullback":
        out["pullback"] = list(pullback_override or MTF_PULLBACK_RSI)
    pol = {k: _r_summary(v) for k, v in policy_r.items() if v}
    if pol:
        out["policies"] = pol
    if blocked:
        out["mtf_blocked"] = blocked          # 上位足フィルタで見送った数
    bands = {}
    for band, rows in band_r.items():
        bands[band] = {"n": len(rows)}
        for name in EXIT_POLICIES:
            nets = [x[name] - c for x, c in rows if name in x]
            if nets:
                bands[band][name] = round(sum(nets)/len(nets), 3)   # スプレッド控除後
    if bands:
        out["bands"] = bands
        out["band_by"] = "pullback" if P.get("rule") == "mtf_pullback" else "score"
    atr_bands = {}
    for band, per in atr_r.items():
        row = {"n": max(len(v) for v in per.values())}
        for name, rows in per.items():
            if rows:
                row[name] = _r_summary(rows)
        atr_bands[band] = row
    if atr_bands:
        out["atr_bands"] = atr_bands
        out["atr_bands_warmup"] = atr_skipped[0]   # 本数不足で区分が付かなかった件数
    fast = {}
    for kind, per in fast_r.items():
        slot = {}
        for band, rows in per.items():
            if len(rows) < 8:
                continue
            nb = len(rows)
            nets = [(r, c) for _m, _f, r, c, _e in rows if r is not None]
            cell = {
                "n": nb,
                "mfe": round(sum(m for m, _f, _r, _c, _e in rows) / nb, 3),
                "fast_rate": round(sum(f for _m, f, _r, _c, _e in rows) / nb * 100),
                "advice": _r_summary(nets) if nets else None,
            }
            etp = {}
            for k in FAST_TP_TARGETS:
                vals = [(e[k], c) for _m, _f, _r, c, e in rows if k in e]
                if vals:
                    etp[str(k)] = _r_summary(vals)
            if etp:
                cell["early_tp"] = etp
            slot[band] = cell
        if slot:
            fast[kind] = slot
    if filt_r:
        out["filters"] = {k: _r_summary(v) for k, v in filt_r.items() if v}
    if cand_r:
        out["exit_cand"] = {k: _r_summary(v) for k, v in cand_r.items() if v}
    if sess_r:
        out["sessions"] = {pol: {k: _r_summary(v) for k, v in per.items() if v}
                           for pol, per in sess_r.items()}
    if fast:
        fast["bars"] = FAST_BARS
        fast["bar_min"] = bar_min
        fast["need_r"] = FAST_NEED_R
        fast["tp_targets"] = list(FAST_TP_TARGETS)
        out["fast"] = fast
    return out


# スコアの強さ別に分ける。しきい値の何倍かで見る（モードが変わっても意味が保てる）。
SCORE_BANDS = ((1.5, "強(1.5倍〜)"), (1.2, "中(1.2〜1.5倍)"), (1.0, "弱(1.0〜1.2倍)"))


# 値幅（ATR）の状態別に分ける。画面の「レジーム」チップと同じ区切りにしてある。
# 直近ATR_PCT_WINDOW本の中でのATRの順位(%)で見るので、通貨やモードが変わっても意味が保てる。
# ===== 「短時間で大きく動くのはどういう型か」を測るための区分 =====
# 期待値（最終的にいくら残るか）とは別に、初動の速さ・大きさを測る。
# 勝率が悪い型でも初動だけは速い、ということが有り得る。その場合の使い道は
# 「その型で入る」ではなく「その型では早めに利確する」なので、混同しないよう
# 期待値とは別の指標として持つ。
FAST_BARS = 4          # 「短時間」＝ 4本（day/mtfなら1時間、swingなら4時間）
FAST_NEED_R = 1.0      # 「大きな金額」＝ 1R（損切り幅ぶん）
# ADXは高ければ良いわけではない。区分を切って実測で確かめる。
ADX_BANDS = ((50, "極端(50〜)"), (40, "強(40〜50)"), (30, "適正(30〜40)"),
             (25, "弱め(25〜30)"), (20, "弱(20〜25)"), (0, "無風(〜20)"))
# 短期EMAからどれだけ離れたところで入ったか（ATR倍）。
# 大きいほど「すでに走った後を追いかけている」。
STRETCH_BANDS = ((1.5, "追いかけ(1.5ATR〜)"), (0.8, "やや遅い(0.8〜1.5ATR)"),
                 (0.3, "順当(0.3〜0.8ATR)"), (-0.3, "初動(-0.3〜0.3ATR)"),
                 (-1e9, "逆張り(-0.3ATR〜)"))
ALIGNED_LABEL = {1: "上位足と一致", 0: "上位足はレンジ", -1: "上位足と逆行"}


def _rsi_band(rsi, side):
    """RSIの位置を『その方向にとって行き過ぎているか』で区分する。

       買いならRSIが高いほど行き過ぎ、売りなら低いほど行き過ぎ。
       方向を揃えないと、買いと売りの数字が打ち消し合って何も見えなくなる。"""
    if rsi is None:
        return None
    v = rsi if side == "買い" else 100.0 - rsi
    for need, label in ((75, "行き過ぎ(75〜)"), (65, "強め(65〜75)"),
                        (50, "順張り(50〜65)"), (35, "押し目/戻り(35〜50)"),
                        (0, "逆張り(〜35)")):
        if v >= need:
            return label
    return None


def _band_of(bands, v):
    if v is None:
        return None
    for need, label in bands:
        if v >= need:
            return label
    return bands[-1][1]


def early_excursion(oh, i, side, entry, tp, sl, risk, bars=None):
    """建てた直後 bars 本のあいだに、含み益が最大どこまで行ったか（R倍）。

       SLに触れた足より先は数えない（そこで建玉は死んでいるので、その後の
       含み益は取りに行けない）。同じ足の中の順序は分からないので、
       SLに触れた足の含み益は数えない側に倒す。"""
    bars = FAST_BARS if bars is None else bars
    if not risk:
        return None
    d = 1 if side == "買い" else -1
    mfe = 0.0
    for j in range(i + 1, min(len(oh), i + 1 + bars)):
        h, l, _ = oh[j]
        if (side == "買い" and l <= sl) or (side == "売り" and h >= sl):
            break
        fav = (h - entry) if side == "買い" else (entry - l)
        if fav > mfe:
            mfe = fav
    return round(mfe / risk, 4)


# 近いTPに置き換えた場合のR。SLは変えない。
# 「初動が速い型は、早めに利確すれば勝てるのか」を実際に当てて確かめる。
# 速いだけで最終的に負ける型は、その型で入るのではなく早く降りるべきなので、
# その差をここで測る。
FAST_TP_TARGETS = (0.6, 0.8, 1.0, 1.2)

# 「デイの中に、通知する価値のある部分集合はあるか」を確かめるための絞り込み。
# 後から良さそうな条件を探すと、約90区分もあれば必ず何か当たってしまう
# （実際 早利確の検証では、偶然に期待される数を下回る1区分しか出なかった）。
# そこで条件は3つだけに固定し、しかも前半で測って後半で当てる。
# 仕組みから説明が付くものだけを選んである。
DAY_FILTERS = {
    "ADX40以上": lambda c: (c["adx"] or 0) >= 40,
    "上位足と一致": lambda c: c["aligned"] == c["want"],
    "ADX40以上かつ上位足と一致": lambda c: ((c["adx"] or 0) >= 40
                                    and c["aligned"] == c["want"]),
}


def early_tp_r(oh, i, side, entry, sl, risk):
    """TPを近くに置いた各水準でのR。SL先着なら-1。1回の走査で全水準を解く。

       同じ足でSLとTPの両方に触れた場合はSLを採る（順序が分からないので
       甘く出さない）。バックテスト本体の走査と同じ向きに倒してある。"""
    if not risk:
        return {}
    d = 1 if side == "買い" else -1
    tps = [(k, entry + d * k * risk) for k in FAST_TP_TARGETS]
    out = {}
    for j in range(i + 1, len(oh)):
        h, l, _ = oh[j]
        if (side == "買い" and l <= sl) or (side == "売り" and h >= sl):
            for k, _t in tps:
                out.setdefault(k, -1.0)
            break
        for k, t in tps:
            if k in out:
                continue
            if (side == "買い" and h >= t) or (side == "売り" and l <= t):
                out[k] = float(k)
        if len(out) == len(tps):
            break
    return out


# ===== 型ごとの「初動プロファイル」をカードに載せる =====
# 実測(1年)で分かったこと:
#   ・行き過ぎた所・すでに走った所で入るほど、初動は速くて大きい（デイで
#     速攻率 37% 対 17%、平均初動 +0.98R 対 +0.57R）。体感どおり本当に速い。
#   ・しかし最終的な期待値は上がらない。近いTP(0.6〜1.2R)へ置き換えて当てても、
#     全モード約90区分のうち現行の利確推奨を有意に上回ったのは1つだけで、
#     これは偶然に期待される数（約4.5）を下回る＝改善は無い。
# つまり「速い型で入る」「速いから早く利確する」はどちらも根拠が無い。
# 根拠が無いものを機能にすると損が増えるので、ここでやるのは
# 『その型の速さと期待値を並べて出す』ことだけにする。速さと儲けが
# 別物だと毎回見えるようにするのが、この数字の正しい使い道。
BT_FILE = data_path("backtest.json")
_FAST_PROFILE = {}
_HIST5 = None


def load_hist5():
    """5年検証（backtest.json の hist5）。週1回、デューカスコピーの1分足で全モードを検証したもの。"""
    global _HIST5
    if _HIST5 is None:
        try:
            with open(BT_FILE, encoding="utf-8") as f:
                _HIST5 = json.load(f).get("hist5") or {}
        except FileNotFoundError:
            _HIST5 = {}
        except Exception as e:
            warn(f"backtest.json(5年検証) を読めませんでした: {e}", tag="bt-read", surface=False)
            _HIST5 = {}
    return _HIST5


def hist5_cell(mode, sym=None):
    """そのモード×通貨（sym=None なら全通貨）の5年成績を、画面と通知に出す形で返す。"""
    m = load_hist5().get(mode) or {}
    adv = (((m.get("symbols") or {}).get(sym) or {}).get("advice") if sym else m.get("advice")) or {}
    a = adv.get("all") or {}
    if not a.get("n"):
        return None
    h1, h2 = adv.get("first_half") or {}, adv.get("second_half") or {}
    return {"n": a["n"], "avg_r": a.get("avg_r"), "ci_lo": a.get("ci_lo"), "ci_hi": a.get("ci_hi"),
            "winrate": a.get("winrate"), "h1": h1.get("avg_r"), "h2": h2.get("avg_r"),
            "verdict": adv.get("verdict"), "from": adv.get("from"), "to": adv.get("to")}


HIST5_WORD = {"good": "✅勝ち確定", "bad": "⛔負け確定", "und": "未確定"}


def hist5_line(mode, sym):
    """通知に入れる1行。「5年で見るとこの組み合わせはどうだったか」。"""
    c = hist5_cell(mode, sym)
    if not c:
        return ""
    w = HIST5_WORD.get(c["verdict"], "未確定")
    tail = ("　95%区間が0未満＝続けるほど減る組み合わせです" if c["verdict"] == "bad" else
            "" if c["verdict"] == "good" else "　プラスともマイナスとも言えません")
    return (f"\n  📚5年検証({MODE_LABEL.get(mode, mode)}×{sym}): 1回平均{c['avg_r']:+.3f}R"
            f"［{c['ci_lo']:+.3f}〜{c['ci_hi']:+.3f}］{c['n']}件 {w}{tail}")


def hist5_sessions(mode):
    """そのモード（全通貨）の時間帯ごとの5年成績。確定の判定は全体と同じ条件（前半・後半とも同じ向き）。"""
    m = load_hist5().get(mode) or {}
    bs = (m.get("advice") or {}).get("by_session") or {}
    keep = ("n", "avg_r", "ci_lo", "ci_hi", "winrate", "h1", "h2", "verdict", "years_plus")
    out = {}
    for k, v in bs.items():
        if not (v and v.get("n")):
            continue
        c = {f: v.get(f) for f in keep if f in v}
        if v.get("ex_roll") and v["ex_roll"].get("n"):
            # 早朝は 6〜7時（ロールオーバー）を除いた取引を正とする。BIDだけのデータだとこの時間は値が飛び、
            # スプレッドを10倍にしてもまだ「取れない勝ち」が残るため。込みの値は参考に残す
            c["raw_avg_r"] = c.get("avg_r")
            c["roll_avg_r"] = (v.get("roll") or {}).get("avg_r")
            c.update({f: v["ex_roll"].get(f) for f in ("n", "avg_r", "ci_lo", "ci_hi", "h1", "h2", "verdict")})
            c.pop("winrate", None); c.pop("years_plus", None)    # 6〜7時込みの数字なので混ぜない
            c["ex_roll"] = True
        out[k] = c
    return out


def hist5_session_line(mode, session=None):
    """通知に入れる「今の時間帯は5年でどうだったか」。確定している時だけ出す（未確定は情報が薄い）。"""
    if session is None and datetime.datetime.fromtimestamp(_now_ts(), JST).hour in (6, 7):
        return ""                      # ロールオーバー中の値は当てにしない（6〜7時を除いた数字しか持っていない）
    session = session or session_of_ms(int(_now_ts() * 1000))
    c = hist5_sessions(mode).get(session)
    if not c or c.get("verdict") not in ("good", "bad") or c.get("avg_r") is None:
        return ""
    return (f"\n  🕒今の時間帯 {session}: 5年で1回平均{c['avg_r']:+.3f}R"
            f"［{c['ci_lo']:+.3f}〜{c['ci_hi']:+.3f}］{c['n']}件 {HIST5_WORD[c['verdict']]}"
            + ("（6〜7時を除く）" if c.get("ex_roll") else ""))


def hist5_table():
    """status.json に載せる小さな表（画面が読む）。全モード×(4通貨＋全体)。"""
    out = {}
    for mode in load_hist5():
        row = {sym: hist5_cell(mode, sym) for sym in SYMBOLS}
        row["ALL"] = hist5_cell(mode)
        row = {k: v for k, v in row.items() if v}
        if row:
            out[mode] = row
    return out


def load_fast_profile(mode=None):
    """backtest.json から現在モードの型別実測を読む。無ければ空。"""
    mode = mode or MODE
    if mode in _FAST_PROFILE:
        return _FAST_PROFILE[mode]
    prof = {}
    try:
        with open(BT_FILE, encoding="utf-8") as f:
            prof = ((json.load(f).get("modes") or {}).get(mode) or {}).get("fast") or {}
    except FileNotFoundError:
        pass
    except Exception as e:
        warn(f"backtest.json を読めませんでした: {e}", tag="bt-read", surface=False)
    _FAST_PROFILE[mode] = prof
    return prof


def fast_profile(sc, side, prof=None):
    """いまの場面が属する型と、その型の実測（速攻率・平均初動・期待R）。

       side が無い（シグナルが出ていない）場面でも、買い側を仮に当てて
       『いま入るとどういう型か』を出す。カードの説明が目的なので、
       判定そのものには一切使わない。"""
    prof = load_fast_profile() if prof is None else prof
    if not prof or not sc:
        return None
    d = 1 if side != "売り" else -1
    a = sc.get("atr") or 0
    ef = sc.get("ef")
    stretch = ((sc["price"] - ef) * d / a) if (ef is not None and a) else None
    out = {"bars": prof.get("bars"), "bar_min": prof.get("bar_min"),
           "need_r": prof.get("need_r")}
    for kind, band in (("stretch", _band_of(STRETCH_BANDS, stretch)),
                       ("adx", _band_of(ADX_BANDS, sc.get("adx"))),
                       ("rsi", _rsi_band(sc.get("rsi"), side or "買い"))):
        cell = ((prof.get(kind) or {}) if isinstance(prof.get(kind), dict) else {}).get(band)
        if not cell:
            continue
        adv = cell.get("advice") or {}
        out[kind] = {"band": band, "n": cell.get("n"),
                     "fast_rate": cell.get("fast_rate"), "mfe": cell.get("mfe"),
                     "avg_r": adv.get("avg_r"), "ci_lo": adv.get("ci_lo"),
                     "ci_hi": adv.get("ci_hi")}
    return out if len(out) > 3 else None


ATR_PCT_WINDOW = 200
ATR_REGIME_BANDS = ((95, "クライマックス(95%〜)"), (80, "拡大(80〜95%)"),
                    (20, "適正(20〜80%)"), (0, "閑散(〜20%)"))


def _atr_pct_series(atr_s, win=ATR_PCT_WINDOW):
    """各バーのATRが『直近win本の中で何%の位置にいるか』。

       その時点までの値だけで計算する（未来のATRを見て順位を付けない）。
       画面の atrRegime() と同じ定義: 自分以下の本数 / 窓の本数。"""
    out = [None] * len(atr_s)
    for i, cur in enumerate(atr_s):
        if cur is None:
            continue
        lo = max(0, i - win + 1)
        w = [v for v in atr_s[lo:i+1] if v is not None]
        if len(w) < 30:
            continue
        out[i] = sum(1 for v in w if v <= cur) / len(w) * 100
    return out


def _atr_band(pct):
    if pct is None:
        return None
    for lo, label in ATR_REGIME_BANDS:
        if pct >= lo:
            return label
    return ATR_REGIME_BANDS[-1][1]


# mtf は押し目/戻りの深さで入るので、スコアで分けても意味が無い。
# 実際 mtf の1年分は 弱693 / 中18 / 強6 と96%が1つの帯に落ち、何も分からなかった。
# 基準(RSI40/60)をどれだけ超えたかで分ける。先頭の文字は並び順に使われるので揃える。
PULLBACK_BANDS = ((10.0, "強(基準+10pt〜)"), (3.0, "中(基準+3〜10pt)"), (-1e9, "弱(基準〜+3pt)"))


def _score_band(abs_score, th, rsi=None, side=None):
    if P.get("rule") == "mtf_pullback":
        if rsi is None:
            return PULLBACK_BANDS[-1][1]
        lo, hi = MTF_PULLBACK_RSI
        over = (lo - rsi) if side == "買い" else (rsi - hi)
        for need, label in PULLBACK_BANDS:
            if over >= need:
                return label
        return PULLBACK_BANDS[-1][1]
    for mult, label in SCORE_BANDS:
        if abs_score >= th * mult:
            return label
    return SCORE_BANDS[-1][1]


# ===== 決済ポリシーの比較 =====
# 実測(406件)で「設計ペイオフ1.6 → 実現1.19」と2割以上目減りしていた。
# 勝ちだけ早く切って負けは-1Rまで走らせると必ずこうなるので、
# 同じシグナルに対して出口だけ変えた場合のRを並べて比較できるようにする。
#   tp_sl        … TP/SLに当たるまで持つ（設計どおり）
#   advice       … 現行の「🎯利確推奨 / 🛑損切り推奨」で降りる（LINE+メールで届く分）
#   advice_watch … 「🟡利確検討」でも降りる（メールに届く分に全部従った場合）
EXIT_POLICIES = ("tp_sl", "advice", "advice_watch", "advice_tech")


def _simulate_exit_policies(symbol, oh, closes, i, side, entry, tp, sl, sl_pips,
                            ef_s, es_s, rsi_s, md_s, bb_s, atr_s, adx_s, th,
                            aligned_s=None):
    """1つのシグナルを各決済ポリシーで最後まで回し、R倍率を返す。
       position_advice() と同じ順序・同じ閾値で判定する（指標接近だけは過去再現できないので除外）。"""
    n = len(oh)
    d = 1 if side == "買い" else -1
    risk = sl_pips * PIP_SIZE
    out = {}
    # 設計どおり（TP/SLのみ）
    for j in range(i+1, n):
        h, l, _ = oh[j]
        if (side == "買い" and l <= sl) or (side == "売り" and h >= sl):
            out["tp_sl"] = -1.0; break
        if (side == "買い" and h >= tp) or (side == "売り" and l <= tp):
            out["tp_sl"] = P.get("tsr", TP_SL_RATIO); break
    # アドバイスに従って降りる場合
    #   advice_tech は「入った根拠が消えたか」を tech だけで見る版。
    #   現行は total(=TECH_W*tech + FUND_W*fund) で見ているが、fund は通貨ごとの
    #   固定値（USD/JPY +0.5 等）なので、スイング(0.45:0.55)では +0.275 の下駄に
    #   なる。その結果 total の下限が -0.175 までしか下がらず、損切りの
    #   しきい値 -0.25 に構造上届かない＝買い建玉で「根拠が消えた」の損切りが
    #   一度も出なかった。tech は [-1,1] で対称なので、どのモード・どちらの
    #   向きでも同じ基準で判定できる。どちらが良いかは実測で決める。
    for name in ("advice", "advice_watch", "advice_tech"):
        use_watch = (name == "advice_watch")
        use_tech = (name == "advice_tech")
        mfe = entry
        for j in range(i+1, n):
            h, l, c = oh[j]
            # まず価格でTP/SLに触れていないか（ライブと同じく到達を優先）
            if (side == "買い" and l <= sl) or (side == "売り" and h >= sl):
                out[name] = -1.0; break
            if (side == "買い" and h >= tp) or (side == "売り" and l <= tp):
                out[name] = P.get("tsr", TP_SL_RATIO); break
            a, ax, md, bb = atr_s[j], adx_s[j], md_s[j], bb_s[j]
            ef, es, rv = ef_s[j], es_s[j], rsi_s[j]
            if None in (ef, es, rv, a) or None in (md, bb, ax):
                continue
            _sc = _compose_score(symbol, c, ef, es, rv, md[0], md[1],
                                 bb[0], bb[1], a, ax[0])
            score = _sc["total"]
            adx_v = ax[0]
            profit = (c - entry) * d
            if use_tech and P.get("rule") != "mtf_pullback":
                # mtfは上位足の向きで見るので変えない（元から対称で到達できる）
                aligned = _sc["tech"] * d
            else:
                aligned = hold_alignment(symbol, {"score": score}, d,
                                         aligned=aligned_s[j] if aligned_s else None)
            mfe = max(mfe, c) if side == "買い" else min(mfe, c)
            retrace = (mfe - c) if side == "買い" else (c - mfe)
            hit = None
            if aligned <= -ADV_OPP and profit <= 0:
                hit = "cut"
            elif a and profit/a >= PROFIT_ATR and retrace/a >= TRAIL_ATR:
                hit = "take"
            elif profit > 0 and aligned <= -ADV_OPP:
                hit = "take"
            elif use_watch and profit > 0 and (
                    aligned < th
                    or (side == "買い" and rv >= 70) or (side == "売り" and rv <= 30)
                    or adx_v < ADX_WEAK):
                hit = "watch"
            if hit:
                out[name] = (profit / risk) if risk else 0.0
                break
    return out


# ===== 出口の候補（検証専用。ライブの助言・通知は変えない） =====
# mtf の前向き検証は 9/24〜 の7件がすべて損切りで、うち4件は一度「🟡利確検討」まで
# 伸びてから戻っていた（伸びた利益を守る仕組みが無い）。
# 候補は先に決めた少数だけにする（何通りも試せば偶然どれかは良く見える）。
#   be05     … 含み益が+0.5Rに届いたら、SLを建値へ（以後は負けない）
#   be08     … 同じく+0.8Rで建値へ
#   trail10  … +1.0Rに届いたら、最高値から0.5R戻ったところへSLを引き上げる
#   htf_off  … 上位足の向きが建てた方向でなくなったら（レンジ化・逆転）その足の終値で降りる
#   time16   … 16本（15分足で4時間）経っても含み益が無ければ降りる
# SLの引き上げは「その足で届いたら、次の足から」効かせる（同じ足の中の順序は分からないため）。
#   be05_trail … be05 と trail10 を合わせる。+0.5Rで建値へ、+1.0Rからは最高値の0.5R下を追う
#                （早い段階の戻りは建値で守り、伸びた分はトレールで確保する、先に決めた組み合わせ1案だけ）
EXIT_CANDIDATES = ("be05", "be08", "trail10", "htf_off", "time16", "be05_trail")


# 建てた時刻(JST)の時間帯。実際の取引の答え合わせ(review_trades.py)と同じ区切り。
SESSIONS = ("東京(9-15)", "欧州(15-21)", "NY(21-6)", "早朝(6-9)")


def session_of_hour(h):
    if 6 <= h < 9:
        return "早朝(6-9)"
    if 9 <= h < 15:
        return "東京(9-15)"
    if 15 <= h < 21:
        return "欧州(15-21)"
    return "NY(21-6)"


def session_of_ms(ms):
    return session_of_hour(datetime.datetime.fromtimestamp(ms / 1000, JST).hour)


def _simulate_exit_candidates(oh, i, side, entry, tp, sl, sl_pips, aligned_s=None):
    n = len(oh)
    buy = (side == "買い")
    d = 1 if buy else -1
    risk = sl_pips * PIP_SIZE
    if not risk:
        return {}
    tsr = P.get("tsr", TP_SL_RATIO)

    def run(be_at=None, trail_at=None, trail_gap=None, htf_off=False, time_bars=None):
        stop = sl; best = 0.0
        for j in range(i + 1, n):
            h, l, c = oh[j]
            if (buy and l <= stop) or (not buy and h >= stop):
                return (stop - entry) * d / risk
            if (buy and h >= tp) or (not buy and l <= tp):
                return tsr
            best = max(best, ((h - entry) if buy else (entry - l)) / risk)
            new = None
            if be_at is not None and best >= be_at:
                new = entry
            if trail_at is not None and best >= trail_at:
                new = entry + d * (best - trail_gap) * risk
            if new is not None:
                stop = max(stop, new) if buy else min(stop, new)
            if htf_off and aligned_s is not None and j < len(aligned_s):
                al = aligned_s[j]
                if al is not None and al * d <= 0:
                    return (c - entry) * d / risk
            if time_bars and j - i >= time_bars and (c - entry) * d <= 0:
                return (c - entry) * d / risk
        return None

    out = {}
    for name, kw in (("be05", {"be_at": 0.5}), ("be08", {"be_at": 0.8}),
                     ("trail10", {"trail_at": 1.0, "trail_gap": 0.5}),
                     ("be05_trail", {"be_at": 0.5, "trail_at": 1.0, "trail_gap": 0.5}),
                     ("htf_off", {"htf_off": True}), ("time16", {"time_bars": 16})):
        r = run(**kw)
        if r is not None:
            out[name] = r
    return out


# ===== TPの手前で「TPを伸ばす」降り方の検証（5年検証で手動で回す） =====
# 使う人の発想: TPに届きそうになったら、指値TPを先へ伸ばし、逆指値を利益の出る位置へ上げる。
# 注文の制約: 逆指値の決済は今の値段より不利な側にしか置けない（買いなら今より下）。
# 「元のTP」に逆指値を置けるのは、値段が元のTPを越えてから。なので検証は次の形にする:
#   1) 含み益がTPまでの90%に来たら（TP_EXT_TRIGGER）、逆指値を TPの半分 へ上げる
#   2) 指値TPを伸ばす（+1R / +2R / 指値なし）
#   3) 値段が元のTPを越えたら、逆指値を 元のTP−0.2R へ上げる（指値なしは最高値−0.5Rを追う）
# 1本の足の中で逆指値と指値の両方に触れたら、逆指値を先とみなす（保守的）。
# 伸ばすか決める足で元のTPにも届いていたら、元のTPで約定したとみなす（伸ばす前に約定）。
ENTRY_SINK = None          # 関数の時だけ、エントリーの根拠の検証（entry_study.py）に1件ずつ渡す
WATCH_SINK = None          # リストの時だけ、🟡利確検討の検証（watch_study.py）の記録を貯める
TP_EXT_SINK = False        # True の時だけ TRADE_SINK に下の結果も載せる（普段の検証は重くしない）
TP_EXT_CHECK = None        # テスト用
TP_EXT_TRIGGER = 0.9
TP_EXT_AFTER_BUF = 0.2
TP_EXT_VARIANTS = (
    ("x_oco", {}),                                       # 比べる相手: OCOのまま（同じ計算で）
    ("x_lock", {"lock": True}),                          # 守るだけ（TPはそのまま）
    ("x_ext1", {"lock": True, "new_tp": 1.0}),           # TPを+1R伸ばす
    ("x_ext2", {"lock": True, "new_tp": 2.0}),           # TPを+2R伸ばす
    ("x_run", {"lock": True, "trail": 0.5}),             # 指値なし。元のTPを越えたら最高値−0.5Rを追う
)


def _simulate_tp_extend(oh, i, side, entry, sl_pips):
    n = len(oh)
    buy = (side == "買い")
    risk = sl_pips * PIP_SIZE
    if not risk:
        return {}
    tsr = P.get("tsr", TP_SL_RATIO)

    def run(lock=False, new_tp=None, trail=None):
        stop_r, tp_r, best, armed = -1.0, tsr, 0.0, False
        for j in range(i + 1, n):
            h, l, _ = oh[j]
            lo_r = ((l - entry) if buy else (entry - h)) / risk
            hi_r = ((h - entry) if buy else (entry - l)) / risk
            if lo_r <= stop_r:
                return stop_r
            if tp_r is not None and hi_r >= tp_r:
                return tp_r
            best = max(best, hi_r)
            if not armed and lock and best >= TP_EXT_TRIGGER * tsr:
                armed = True
                stop_r = max(stop_r, tsr * 0.5)
                if new_tp is not None:
                    tp_r = tsr + new_tp
                elif trail is not None:
                    tp_r = None
            if armed and best >= tsr:
                stop_r = max(stop_r, tsr - TP_EXT_AFTER_BUF)
                if trail is not None:
                    stop_r = max(stop_r, best - trail)
        return None

    out = {}
    for name, kw in TP_EXT_VARIANTS:
        r = run(**kw)
        if r is None:                 # データの終わりまでに決着しない形があれば、この取引は全部の形から外す
            return {}                 # （形ごとに件数が変わると、同じ入り方で比べられない）
        out[name] = r
    return out


# 今の降り方（EXIT_RULE）と組み合わせた形。通知に入れる前に、単独ではなく組み合わせで確かめる。
#   c_rule … 今の降り方だけ（mtf=アプリの利確/損切り推奨, day/swing=建値→トレール）
#   c_ext1 / c_ext2 … 今の降り方 ＋ TPの手前で +1R / +2R 伸ばす
#   c_run  … 今の降り方 ＋ 指値なしで最高値−0.5Rを追う
TP_EXT_COMBINED = (("c_rule", {}), ("c_ext1", {"new_tp": 1.0}), ("c_ext2", {"new_tp": 2.0}),
                   ("c_run", {"trail": 0.5}),
                   # 合図を早める案（2026-12-02）。5分ごとの確認ではTPの手前90%からTPまでの間に
                   # 間に合わないことがある。早めても成績が保てるか
                   ("c_ext2_t80", {"new_tp": 2.0, "trig": 0.8}), ("c_ext2_t70", {"new_tp": 2.0, "trig": 0.7}))


def _simulate_tp_extend_combined(symbol, oh, i, side, entry, sl_pips, ef_s, es_s, rsi_s, md_s, bb_s,
                                 atr_s, adx_s, aligned_s=None, rule=None):
    n = len(oh)
    buy = (side == "買い")
    d = 1 if buy else -1
    risk = sl_pips * PIP_SIZE
    if not risk:
        return {}
    tsr = P.get("tsr", TP_SL_RATIO)
    rule = rule or EXIT_RULE.get(MODE, "advice")

    def advice_exit(j, c):
        """_simulate_exit_policies の advice と同じ条件。降りるなら (c-entry)/risk を返す。"""
        a, ax, md, bb = atr_s[j], adx_s[j], md_s[j], bb_s[j]
        ef, es, rv = ef_s[j], es_s[j], rsi_s[j]
        if None in (ef, es, rv, a) or None in (md, bb, ax):
            return None
        sc = _compose_score(symbol, c, ef, es, rv, md[0], md[1], bb[0], bb[1], a, ax[0])
        profit = (c - entry) * d
        aligned = hold_alignment(symbol, {"score": sc["total"]}, d,
                                 aligned=aligned_s[j] if aligned_s else None)
        state["mfe"] = max(state["mfe"], c) if buy else min(state["mfe"], c)
        retrace = (state["mfe"] - c) if buy else (c - state["mfe"])
        if (aligned <= -ADV_OPP and profit <= 0) or (a and profit / a >= PROFIT_ATR and retrace / a >= TRAIL_ATR) \
                or (profit > 0 and aligned <= -ADV_OPP):
            return profit / risk
        return None

    def run(new_tp=None, trail=None, ext=True, trig=None):
        trig = TP_EXT_TRIGGER if trig is None else trig
        stop_r, tp_r, best, armed = -1.0, tsr, 0.0, False
        state["mfe"] = entry
        for j in range(i + 1, n):
            h, l, c = oh[j]
            lo_r = ((l - entry) if buy else (entry - h)) / risk
            hi_r = ((h - entry) if buy else (entry - l)) / risk
            if lo_r <= stop_r:
                return stop_r
            if tp_r is not None and hi_r >= tp_r:
                return tp_r
            best = max(best, hi_r)
            if rule == "advice":
                r = advice_exit(j, c)
                if r is not None:
                    return r
            elif rule == "be05_trail":
                if best >= 0.5:
                    stop_r = max(stop_r, 0.0)
                if best >= 1.0:
                    stop_r = max(stop_r, best - 0.5)
            if ext and (new_tp is not None or trail is not None):
                if not armed and best >= trig * tsr:
                    armed = True
                    stop_r = max(stop_r, tsr * 0.5)
                    tp_r = (tsr + new_tp) if new_tp is not None else None
                if armed and best >= tsr:
                    stop_r = max(stop_r, tsr - TP_EXT_AFTER_BUF)
                    if trail is not None:
                        stop_r = max(stop_r, best - trail)
        return None

    state = {"mfe": entry}
    out = {}
    for name, kw in TP_EXT_COMBINED:
        r = run(**kw)
        if r is None:                 # 決着しない形があれば、この取引は全部の形から外す（件数をそろえる）
            return {}
        out[name] = r
    return out


# ===== 指値で有利な価格に入る（検証専用・5年検証で手動で回す） =====
# 使う人の発想: 成行ではなく「通常」の指値で有利な価格に入り、TP/SLの価格は成行の時と同じ位置に置く。
# 入れれば TP は遠く・SL は近くなる。ただし伸びる取引ほど指値まで戻らず約定しない。
#   深さ k … 成行の価格より k×R 有利な位置に指値（R＝成行で入った時のSLまでの幅）
#   待つのは合図の有効時間（VALID_BARS 本）。届かなければ見送り＝0R
#   結果は成行の1Rを単位に出す（勝ち = tsr + k、負け = −(1 − k)）
#   約定した足でSLにも触れていたら、SLを先とみなす（保守的）。TPは次の足から
# 記録するキー: lim{k}（合図1回あたり。見送りは0） / lim{k}_f（約定した取引だけ）
#   2026-12-01 の結果（5年）: 成行のまま。mtf・swing はどの深さも条件を満たさなかった。
#     約定した取引は勝率が大きく下がる（mtf 39%→19〜34%）。伸びる取引ほど指値まで戻らないため。
#     day は深い指値ほど「負けが小さく」なったが、入る回数が減っただけ（約定した取引は -0.053R で負けのまま）。
LIMIT_SINK = False
LIMIT_DEPTHS = (0.1, 0.2, 0.3, 0.5)


def _simulate_limit_entry(oh, i, side, entry, tp, sl, sl_pips):
    n = len(oh)
    buy = (side == "買い")
    risk = sl_pips * PIP_SIZE
    if not risk:
        return {}
    out = {}
    for k in LIMIT_DEPTHS:
        key = f"lim{int(round(k * 100)):02d}"
        lim = entry - k * risk if buy else entry + k * risk
        fill = None
        for j in range(i + 1, min(n, i + 1 + VALID_BARS)):
            h, l, _ = oh[j]
            if (buy and l <= lim) or (not buy and h >= lim):
                fill = j
                break
        if fill is None:
            out[key] = 0.0
            continue
        win, loss = (abs(tp - lim) / risk), -(abs(lim - sl) / risk)
        h, l, _ = oh[fill]
        res = None
        if (buy and l <= sl) or (not buy and h >= sl):
            res = loss
        else:
            for j in range(fill + 1, n):
                h, l, _ = oh[j]
                if (buy and l <= sl) or (not buy and h >= sl):
                    res = loss
                    break
                if (buy and h >= tp) or (not buy and l <= tp):
                    res = win
                    break
        if res is None:
            continue                  # 期間の終わりまで決着しない取引は数えない（成行と同じ）
        out[key] = res
        out[key + "_f"] = res
    return out


def _r_summary(rows):
    """[(グロスR, 往復コストR)] を 勝率 / 期待R / PF にまとめる。

       avg_r はスプレッド控除後の値。ここを控除しないと、1Rが数pipsのスキャルで
       実態よりずっと良い数字が出てしまう。
       ci_lo/ci_hi は期待Rの95%信頼区間。件数が少ないうちに小さなプラスを
       「優位性あり」と読み違えないための歯止め。"""
    n = len(rows)
    if not n:
        return {"n": 0}
    rs = [r for r, _ in rows]
    nets = [r - c for r, c in rows]
    win = [r for r in rs if r > 0]; lose = [r for r in rs if r <= 0]
    gp = sum(win); gl = -sum(lose)
    avg_win = (gp/len(win)) if win else 0.0
    avg_lose = (gl/len(lose)) if lose else 0.0
    mean = sum(nets)/n
    var = sum((x-mean)**2 for x in nets)/(n-1) if n > 1 else 0.0
    se = (var/n) ** 0.5
    return {"n": n,
            "winrate": round(len(win)/n*100),
            "avg_r": round(mean, 3),                 # スプレッド控除後の期待R
            "avg_r_gross": round(sum(rs)/n, 3),      # 控除前
            "cost_r": round(sum(c for _, c in rows)/n, 3),
            "sd": round(var ** 0.5, 4),              # 通貨をまたいで合算する時に要る
            "ci_lo": round(mean - 1.96*se, 3),
            "ci_hi": round(mean + 1.96*se, 3),
            "payoff": round(avg_win/avg_lose, 2) if avg_lose else None,
            "pf": round(gp/gl, 2) if gl else None}


def load_prev_stats():
    """前回 status.json からキャッシュ済み統計を読む（再計算間隔の節約）。"""
    out = {}
    if not os.path.exists(STATUS_FILE):
        return out
    try:
        prev = read_status() or {}
        for p in prev.get("pairs", []):
            if p.get("stats_ts"):
                out[p["symbol"]] = {"n": p.get("stats_n"), "tp_winrate": p.get("tp_winrate"),
                                    "hold_tp_min": p.get("hold_tp_min"), "hold_sl_min": p.get("hold_sl_min"),
                                    "stats_ts": p.get("stats_ts"), "stats_mode": p.get("stats_mode"),
                                    "policies": p.get("policies"), "bands": p.get("bands"),
                                    "mtf_blocked": p.get("mtf_blocked")}
    except Exception:
        pass
    return out


def gather_stats(prev):
    """新鮮なキャッシュは再利用、古い/無いものだけ再計算する。
       再計算は通貨ごとに独立なので並列に回す（1時間に1回の重い処理をここで畳む）。"""
    stats = {}
    now_ts = int(datetime.datetime.now(JST).timestamp())
    todo = []
    for sym in SYMBOLS:
        c = prev.get(sym)
        fresh = (c and c.get("stats_ts") and c.get("stats_mode") == MODE
                 and (now_ts - c["stats_ts"] < STATS_TTL_SEC))
        # 前回値を使うのは「同じモードの」統計だけ。別モードの数字を出すと、
        # 想定保有時間や勝率が実態と何時間もズレて表示される。
        stats[sym] = c if (c and c.get("stats_mode") == MODE) else None
        if not fresh:
            todo.append(sym)
    if not todo:
        return stats

    def one(sym):
        try:
            return sym, compute_signal_stats(sym)
        except Exception as e:
            warn(f"{sym} 統計計算失敗: {e}", tag=f"stats:{sym}")
            return sym, None
    with ThreadPoolExecutor(max_workers=max(1, API_WORKERS)) as ex:
        for sym, st in ex.map(one, todo):
            if st:
                stats[sym] = st
    return stats


def _htf_closes(symbol, interval, keys):
    """指定キー（日付 or 年）でklinesを取り、openTime->終値 の辞書を返す。"""
    rows = {}
    for extra in keys:
        for t, hlc in klines_day(symbol, extra["date"], interval).items():
            rows[t] = hlc[2]
    return rows


def confirmed_bars(rows, interval, now_ms=None):
    """終値が確定した足だけを、時刻順に返す。形成中の足は捨てる。

       なぜ捨てるか。APIが返す最後の足は【いま形成中】で、その終値は現在値そのもの。
       それを含めて EMA の傾き(ef[-1]>ef[-2])を見ると、現在値が少し上下しただけで
       上位足の向きが反転する。実際そうなっていて、mtf の「上位足が揃っている」状態が
       数分おきに消えていた（9/10〜9/19 の実測で、揃っているサンプル3,139件のうち
       押し目/戻りのRSI条件を満たしたものは0件。ADXでもRSIでもなく、揃った状態が
       続かないことが原因だった）。
       バックテスト側の htf_aligned_series は最初から確定足だけで判定している。
       ここが食い違っていると、ライブは『検証していない別のルール』を動かすことになる。"""
    dur = BARMIN.get(interval, 60) * 60000
    if now_ms is None:
        now_ms = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
    ts = sorted(rows)
    # 形成中になり得るのは最後の1本だけ。条件で丸ごと絞ると、時計がずれていた時に
    # 系列が空になって「上位足が判定できない＝レンジ」に倒れる。落とすのは1本まで。
    if ts and ts[-1] + dur > now_ms:
        ts = ts[:-1]
    return ts


HTF_BARS_WANT = 130        # 平均線(EMA26)の出だしの誤差が消える本数。5日ぶん(月曜は約70本)では向きがずれることがあった
HTF_DAYS_MAX = 16          # 1時間足を遡る日数の上限（年末年始・連休でも足りるように）
HTF_KEEP_MIN = 180         # 取得に失敗した時、前回の判定をそのまま使ってよい時間（分）


def htf_state(symbol, interval):
    """上位足の状態 (向き, 平均線の並び, 使えるか) を返す。

       向き … 1=上昇 / -1=下降 / 0=どちらでもない。EMA(12/26)の並びと、速いEMAの傾きが両方揃った時だけ
       並び … EMA12 が EMA26 より上=1 / 下=-1。向きが0でも並びが残っていれば「一息」、並びも逆転したら「崩れた」
       使えるか … 足が足りない・最新の足が取れていない時は False（レンジと見分けるため）

       以前は1時間足を直近5日ぶんしか使わず、2026-11-05〜12-22 の表示の0.7%（月曜・火曜が多い）で向きがずれていた。
       年末年始は本数が足りず、相場と関係なく「レンジ」になる所だった。"""
    now = datetime.datetime.now(JST)
    today = now.date()
    ef_p, es_p = MTF_EMA
    need = es_p + 3
    # 4時間足以上は年指定、1時間足以下は日付指定（GMO APIの仕様）
    if interval in ("4hour", "8hour", "12hour", "1day"):
        rows = dict(_htf_closes(symbol, interval, [{"date": str(today.year)}]))
        # 年明けは当年の足だけでは足りない（29本あっても出だしの誤差が残る）。足りない時だけ前年も取る
        if len(rows) < HTF_BARS_WANT:
            rows.update(_htf_closes(symbol, interval, [{"date": str(today.year - 1)}]))
    else:
        rows = {}
        for back in range(HTF_DAYS_MAX):
            d = today - datetime.timedelta(days=back)
            if d.weekday() == 6:                  # 日曜(JST)の足は無い
                continue
            rows.update(_htf_closes(symbol, interval, [{"date": d.strftime("%Y%m%d")}]))
            if len(rows) > HTF_BARS_WANT:
                break
    ts = confirmed_bars(rows, interval)
    closes = [rows[t] for t in ts]
    if len(closes) < need:
        warn(f"{symbol} の{interval}足が{len(closes)}本しか取れず、上位足の判定ができません",
             tag=f"mtf:{interval}")
        return 0, 0, False
    # 最新の足が抜けていないか。当日ぶん・当年ぶんの取得だけが失敗すると、古い足で判定した向きが「今」として出てしまう
    dur = BARMIN.get(interval, 60)
    end = datetime.datetime.fromtimestamp(ts[-1] / 1000, JST) + datetime.timedelta(minutes=dur)
    ok = now - end < datetime.timedelta(days=10) and (fx_closed(now) or trading_minutes(end, now) < dur + _htf_grace(today, now.hour))
    ef = ema_series(closes, ef_p); es = ema_series(closes, es_p)
    order = 1 if ef[-1] > es[-1] else -1 if ef[-1] < es[-1] else 0
    return (order if (ef[-1] - ef[-2]) * order > 0 else 0), order, ok


def _htf_grace(d, hour=12):
    """最新の足が遅れてよい分数。GMOは朝6時台（夏は5時台）の足が毎日無いので、その直後は1時間多く見る。
       クリスマスと元日の前後は休場・短縮で足が無い日があるので、1日ぶん多く見る。"""
    holiday = (d.month == 12 and (24 <= d.day <= 29 or d.day == 31)) or (d.month == 1 and d.day <= 5)
    return 30 * 60 if holiday else (80 if 5 <= hour <= 8 else 20)


def htf_trend(symbol, interval):
    """上位足のトレンド方向。1=上昇 / -1=下降 / 0=どちらでもない。"""
    return htf_state(symbol, interval)[0]


def _last_mtf(symbol):
    """前回の実行が status.json に残した上位足（HTF_KEEP_MIN 分以内の時だけ）。"""
    st = read_status() or {}
    try:
        at = datetime.datetime.strptime(st["generated_at"], "%Y-%m-%d %H:%M JST").replace(tzinfo=JST)
        if datetime.datetime.now(JST) - at > datetime.timedelta(minutes=HTF_KEEP_MIN):
            return None
        m = next(x["mtf"] for x in st["pairs"] if x["symbol"] == symbol)
        return dict(m) if m and not m.get("na") else None
    except (KeyError, TypeError, ValueError, StopIteration):
        return None


def mtf_view(symbol):
    """ペアの上位足トレンドをまとめて返す。{"1hour":1, "4hour":-1, "label":"1h↑ / 4h↓"}
       1回の実行内では同じ結果になるので、記録簿と画面生成で二重取得しないようメモ化する。"""
    if MTF_MODE == "off":
        return None
    if symbol in _MTF_CACHE:
        return _MTF_CACHE[symbol]
    out = {}; order = {}; ok = True
    for tf in MTF_TFS:
        try:
            out[tf], order[tf], good = htf_state(symbol, tf)
            ok = ok and good
        except Exception as e:
            print(f"[WARN] {symbol} {tf} MTF判定失敗: {e}", file=sys.stderr)
            out[tf], order[tf], ok = 0, 0, False
    if not ok:
        # 取れていないのに「レンジ」と見せない。少し前の判定があればそれを使い、無ければ「取得できず」と出す
        warn(f"{symbol} の上位足の最新の足を取れませんでした。前回の判定を使います", tag=f"mtf:{symbol}")
        prev = _last_mtf(symbol)
        out = prev or {**{tf: 0 for tf in MTF_TFS}, "aligned": 0, "na": True, "label": "上位足を取得できず"}
        out["late"] = True
        _MTF_CACHE[symbol] = out
        return out
    out["order"] = order
    arrow = {1: "↑上昇", -1: "↓下降", 0: "→レンジ"}
    short = {"1hour": "1h", "4hour": "4h", "1day": "日足"}
    # 向きが消えても、平均線の並びが残っていれば「一息」（2026-12-22 の実測で、外れた時の96%がこれ。83%は同じ向きに戻った）
    rest = {1: "↗上昇の一息", -1: "↘下降の一息", 0: "→レンジ"}
    out["label"] = " / ".join(f"{short.get(tf, tf)}{arrow[out[tf]] if out[tf] else rest[order[tf]]}" for tf in MTF_TFS)
    vals = [out[tf] for tf in MTF_TFS]
    # 全上位足が同じ方向に揃っていれば「目線が固定」できている状態
    out["aligned"] = vals[0] if (vals and all(v == vals[0] and v != 0 for v in vals)) else 0
    _MTF_CACHE[symbol] = out
    return out


# ===== 副通知（運用モード以外のモードからの参考通知） =====
# mtfは「戻りを待つ」ルールなので、戻りの無い一方向相場では通知が一度も
# 出ない。実際 9/3〜9/9 は全通貨が500pips前後の一方向で、上位足は全期間
# 4h↓、15分足RSIが60以上になったのは全体の5.8%だけ。ルールは正しく
# 動いていて、相場が条件を出さなかった（7,088サンプルで確認）。
#
# そこで運用モードはmtfのまま、別モードのシグナルを『参考』として足せる
# ようにする。ただしデイ全体は1年4,069件で -0.077R [-0.115,-0.039]＝
# 負けが確定しているので、そのまま流すと通知1件ごとに期待値マイナスを積む。
# 前半で測って後半で当てる検証で、唯一そのまま通用したのが ADX40以上だった。
#   絞り込みなし 前半 -0.083 → 後半 -0.071（どちらも負け）
#   ADX40以上   前半 +0.043 → 後半 +0.041（どちらもプラス・ほぼ同値）
#   上位足と一致  前半 -0.042 → 後半 -0.092（効かない）
# 条件は仕組みから説明が付く3つに固定してあり、後から探したものではない。
SUB_FILTERS = {
    # 名前: (判定, 説明, 実測の期待R)
    "adx40": (lambda sc: (sc.get("adx") or 0) >= 40,
              "ADX40以上に限定", "+0.04R"),
    "all": (lambda sc: True, "絞り込みなし", None),
}
SUB_DEFAULT_FILTER = {"day": "adx40", "scalp": "adx40", "swing": "all", "mtf": "all"}
# 前回どの合図を出したか。本体は status.json の前回値を見て「変わった時だけ」
# 通知しているが、副通知は status.json に載らないので自前で持つ。
# これが無いと、条件が続いているあいだ5分ごとに同じ通知が飛び続ける。
SUB_STATE_FILE = data_path("sub_signals.json")

# ===== 同じ合図の再通知を止める（LINE枠の節約） =====
# 合図は条件の境目で「出る→消える→また出る」を5〜20分おきに繰り返すことがある。
# 2026-11-13 はスイングの参考通知「AUD/JPY 売り」が1日に約10回出直し、そのたびにLINEを1通使った
# （本体の上位足も 11/13 01:10〜01:55 に同じ組み合わせで出直していた）。
# 11/14 には今月の200通のうち190通を使い切りかけ、残り半月は🔒利益を守る通知も届かなくなる状態だった。
# 同じモード・通貨・向きの合図が「最後に見えてから」この時間内にまた出た時は、同じ場面とみなして送らない。
# 目安は足4本ぶん（画面のライブ通知 index.html の SIGNAL_REARM_MIN と同じ値）。
SIGNAL_REARM_MIN = {"scalp": 4, "day": 60, "swing": 240, "mtf": 60}
SEEN_FILE = data_path("signal_seen.json")
SEEN_KEEP_SEC = 3 * 86400
_SEEN = None


def _now_ts():
    return datetime.datetime.now(JST).timestamp()


def _seen():
    global _SEEN
    if _SEEN is None:
        d = read_json(SEEN_FILE) if os.path.exists(SEEN_FILE) else None
        _SEEN = dict((d or {}).get("seen") or {})
    return _SEEN


def signal_rearmed(mode, sym, sig, now_ts=None):
    """この合図を新しい合図として送ってよいか（最後に見えてから再通知の間隔があいたか）。"""
    now_ts = _now_ts() if now_ts is None else now_ts
    last = _seen().get(f"{mode}|{sym}|{sig}")
    return last is None or now_ts - float(last) >= SIGNAL_REARM_MIN.get(mode, 60) * 60


def mark_seen(mode, sym, sig, now_ts=None):
    _seen()[f"{mode}|{sym}|{sig}"] = int(_now_ts() if now_ts is None else now_ts)


def save_seen(now_ts=None):
    if _SEEN is None:
        return
    now_ts = _now_ts() if now_ts is None else now_ts
    keep = {k: v for k, v in _SEEN.items() if now_ts - float(v) < SEEN_KEEP_SEC}
    try:
        write_json(SEEN_FILE, {"updated": datetime.datetime.now(JST).isoformat(timespec="seconds"),
                               "seen": keep})
    except Exception as e:
        warn(f"合図の記録を保存できませんでした: {e}", tag="seen", surface=False)


def sub_modes():
    """mode.json の sub 指定を読む。[{"mode":"day","filter":"adx40"}] の形。

       運用モードと同じものは黙って落とす（同じ通知が二重に飛ぶため）。"""
    out = []
    try:
        with open(MODE_FILE, encoding="utf-8") as f:
            raw = (json.load(f) or {}).get("sub") or []
    except FileNotFoundError:
        return out
    except Exception as e:
        warn(f"mode.json の副通知設定を読めませんでした: {e}", tag="sub", surface=False)
        return out
    for item in raw if isinstance(raw, list) else []:
        m = (item.get("mode") if isinstance(item, dict) else item) or ""
        m = str(m).lower()
        if m not in PARAMS or m == MODE:
            continue
        fname = (item.get("filter") if isinstance(item, dict) else None) \
            or SUB_DEFAULT_FILTER.get(m, "all")
        if fname not in SUB_FILTERS:
            fname = "all"
        if not any(x["mode"] == m for x in out):
            out.append({"mode": m, "filter": fname})
    return out[:2]            # 増やしすぎると通知が埋もれるので2つまで


# ===== エントリーの根拠（2026-12-22。engine/evidence.py） =====
# 以前の総合スコアは、実際の取引258件でも1年検証でも、高いほど儲かる関係が無かった。
# 23年（15年で選び8年で答え合わせ）で合格した指標だけの点数に置き換えた。
#   🟢根拠あり・上位足フォローの80点以上 … LINEとメール / 🟡五分五分 … メールだけ / 🔴見送り … 送らない（画面には出す）
# 2026-12-26 訂正: 80点以上を「根拠あり」としたのは、本番では見送る早朝(6〜8時台)の取引を数えていたため。
#   除くと +0.065R（95%区間 -0.018〜+0.147）で、まだ勝ちとは言えない → 「有望・未確定」
_EVI_TAB = None            # この回で使う表（main が入れる）
_EVI = {}                  # この回の 通貨→{モード:{buy,sell}}
_PREV_EVI = {}             # 前回の 通貨→判定（合図が続いている間に🟢へ上がったかを見る）
_ENTRY_ST = {}             # 送る文 → 判定(win/even/lose)


def load_evidence():
    import evidence
    return evidence.table(read_json(BT_FILE) or {})


def evidence_of(symbol, mode, side):
    """side は 'long'/'short' か '買い'/'売り'。根拠の表が無い時は None（以前と同じ動き）。"""
    if not _EVI_TAB:
        return None
    if symbol not in _EVI:
        import evidence
        _EVI[symbol] = evidence.both(sys.modules[__name__], _EVI_TAB, symbol, tuple(PARAMS))
    return (_EVI[symbol].get(mode) or {}).get("buy" if side in ("long", "買い") else "sell")


def evidence_text(mode, ev):
    if not ev or not _EVI_TAB:
        return ""
    import evidence
    return evidence.text(_EVI_TAB, mode, ev)


def to_line(ev):
    return bool(ev.get("line", ev.get("st") == "win"))


def entry_to_line(text):
    """エントリーの合図をLINEにも送るか。根拠の表がある時は evidence.py が line とした物だけ（表が無い時は以前どおり送る）。"""
    return _ENTRY_ST.get(text) in (None, True)


def sub_mode_signals(data, subs=None):
    """副モードのシグナルを本文の断片にして返す。運用モードの判定には触らない。

       保有中の重複/両建ては本体と同じ理由で避ける。副モードで入った建玉を
       そのモードで監視できるよう、通知文にモード名を必ず入れる。"""
    subs = sub_modes() if subs is None else subs
    if not subs:
        return [], []
    held = {(p.get("symbol"), p.get("side")) for p in data.get("positions", [])
            if p.get("status", "open") == "open"}
    prev = _fwd_read(SUB_STATE_FILE, {})
    prev = prev.get("signals") if isinstance(prev, dict) else {}
    if not isinstance(prev, dict):
        prev = {}
    cur = {}
    out, events = [], []
    for cfg in subs:
        m, fname = cfg["mode"], cfg["filter"]
        ok, flabel, fr = SUB_FILTERS[fname]
        with use_mode(m):
            if session_block_reason(m):      # この時間帯はこのモードでは建てない
                continue
            for sym in SYMBOLS:
                if in_blackout(sym):
                    continue
                try:
                    sc = score_pair(sym, get_ohlc(sym))
                except Exception as e:
                    warn(f"副通知 {m}/{sym} の判定に失敗: {e}",
                         tag="sub-calc", surface=False)
                    continue
                if not sc or not sc.get("side") or not ok(sc):
                    continue
                sig = sc["side"]
                # 上位足と逆行するものは出さない。実測(+0.041R)を出した
                # バックテストが同じ条件で見送っているので、ここで通すと
                # 「測っていないもの」を通知することになる。
                want = 1 if sig == "買い" else -1
                al = (mtf_view(sym) or {}).get("aligned")
                if MTF_MODE == "block_opposite" and al == -want:
                    continue
                if MTF_MODE == "filter" and al != want:
                    continue
                side = "long" if sig == "買い" else "short"
                cur[f"{m}|{sym}"] = sig
                if (sym, side) in held or any(hs == sym for hs, _ in held):
                    continue
                # 本体と同じく「合図が変わった時だけ」送る。条件が続いている
                # あいだ5分ごとに同じ通知が飛ぶのを防ぐ。
                if prev.get(f"{m}|{sym}") == sig:
                    mark_seen(m, sym, sig)
                    continue
                # 消えてすぐ出直した合図は同じ場面（出たり消えたりでLINEを使い切っていた）
                rearmed = signal_rearmed(m, sym, sig)
                mark_seen(m, sym, sig)
                if not rearmed:
                    continue
                d = 1 if sig == "買い" else -1
                ev = evidence_of(sym, m, sig)
                if ev and ev["st"] == "lose":          # 過去8年で負けが確定している場面は送らない
                    print(f"[INFO] 参考 {m} {sym} {sig}: 根拠の判定が🔴見送りのため送らない（{ev.get('pts')}点）")
                    continue
                bias_b = yen_bias(side, sc["sl_pips"], sc["price"], held=side_risk_yen(data))
                if bias_b and bias_b["full"]:
                    plog(f"[INFO] 参考 {m} {sym} {sig}: {bias_skip_reason(bias_b)}")
                    continue
                tp = sc["price"] + d * sc["tp_pips"] * PIP_SIZE
                sl = sc["price"] - d * sc["sl_pips"] * PIP_SIZE
                out.append(
                    f"🔎 参考：{MODE_LABEL.get(m, m)} {sym} {sig}\n"
                    f"  ※運用は{MODE_LABEL.get(MODE, MODE)}です。これは別モードの合図です"
                    f"（アプリを開いていれば前向き検証にも残ります）\n"
                    + evidence_text(m, ev) +
                    f"  条件：{flabel}"
                    + (f"（この条件での実測 {fr}／絞り込み前は -0.077R）" if fr and not ev else "")
                    + f"\n"
                    f"  ADX{sc.get('adx')} RSI{sc.get('rsi')} スコア{sc['score']:+.2f}\n"
                    f"  推奨 TP:+{sc['tp_pips']}pips / SL:-{sc['sl_pips']}pips\n"
                    f"  📍{sc['price']:.3f}で建てた場合のOCO → TP {tp:.3f} / SL {sl:.3f}\n"
                    f"  ▶登録するときは必ずモードを「{MODE_LABEL.get(m, m)}」にしてください"
                    f"（別モードの物差しで監視すると利確/損切りの判断がずれます）"
                    + ("" if ev else hist5_line(m, sym) + hist5_session_line(m)) + bias_text(bias_b) + intervention_line(sig))
                if ev:
                    _ENTRY_ST[out[-1]] = to_line(ev)
                events.append((sig, sym))
    # 合図が消えた組み合わせも「消えた」と記録する（次に出た時は新規扱いになる）
    try:
        tmp = SUB_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"updated": datetime.datetime.now(JST).isoformat(timespec="seconds"),
                       "signals": cur}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SUB_STATE_FILE)
    except Exception as e:
        warn(f"副通知の状態を保存できませんでした: {e}", tag="sub-state", surface=False)
    return out, events


# ===== 急落注意日（合図に目立つ注意を添える） =====
# 使う人の希望（2026-12-02）: 急落の可能性が高い日だけ、通知で気づけるように目立たせる。
# 5年検証（backtest.json の monthday）で分かったことをそのまま使う:
#   ・月初（1〜5日）… 直近2年半は通貨ごとの急落が2〜3倍（5年を通しては確定していない＝その旨を書く）
#   ・夜（21時〜翌2時）… 急落が昼の約1.7〜3.2倍（5年・4通貨すべてで確認）
#   ・重要指標（High）の日 … 経済指標カレンダーにある日
# 「注意日」は月初か重要指標の日。その日の夜は一段強く出す。合図は止めない（表示だけ）。
CRASH_MONTH_START = (1, 5)
CRASH_NIGHT_HOURS = (21, 22, 23, 0, 1)
CRASH_COUNTRIES = {"JPY", "USD", "EUR", "GBP", "AUD"}


def crash_alert(now=None):
    """今日が急落注意日なら {"on", "night", "label", "reasons", "events"} を返す。違えば None。"""
    now = now or datetime.datetime.now(JST)
    # 夜は日付をまたぐ（0〜2時は前日の夜の続き）。月初の判定は「その夜が始まった日」で見る
    base = now - datetime.timedelta(hours=3) if now.hour in (0, 1) else now
    month_start = CRASH_MONTH_START[0] <= base.day <= CRASH_MONTH_START[1]
    day_s = base.strftime("%Y-%m-%d")
    evs = []
    for c, t, title in load_news_events():
        if c in CRASH_COUNTRIES and t.strftime("%Y-%m-%d") == day_s:
            evs.append(f"{t:%H:%M} {c} {title}")
    if not (month_start or evs):
        return None
    night = now.hour in CRASH_NIGHT_HOURS
    reasons = []
    if month_start:
        reasons.append(f"月初（{base.day}日）: 直近2年半は急落が2〜3倍（5年を通しては未確定）")
    if night:
        reasons.append("夜（21時〜翌2時）: 急落が昼の約2〜3倍（5年・4通貨で確認）")
    if evs:
        reasons.append("重要指標: " + "／".join(evs[:4]))
    label = "・".join(x for x, ok in (("月初", month_start), ("重要指標", bool(evs)), ("夜", night)) if ok)
    return {"on": True, "night": night, "label": label, "reasons": reasons, "events": evs[:6]}


def crash_banner(alert):
    """通知のいちばん上に置く注意（LINEのプレビューでも目に入るように）。"""
    if not alert:
        return ""
    bar = "🚨🚨🚨" if alert.get("night") else "🚨"
    return (f"{bar} 急落注意日（{alert['label']}） {bar}\n"
            + "".join(f"  ・{r}\n" for r in alert["reasons"])
            + "  ▶ロットは上限内で控えめに。建てたらすぐOCO（損切り）を入れる\n\n")


def load_news_events():
    """news_blackout.json を読み、(country, datetime(JST), title) のリストを返す（1回キャッシュ）。"""
    global _NEWS_CACHE
    if _NEWS_CACHE is not None:
        return _NEWS_CACHE
    out = []
    try:
        if not os.path.exists(NEWS_FILE):
            warn(f"{NEWS_FILE} が無いため指標回避が働きません", tag="news-missing")
        else:
            d = read_json(NEWS_FILE) or {}
            # 日次で取り直す前提のファイル。取得が続けて失敗すると中身が過去の予定だけになり、
            # in_blackout() が常にFalse＝回避が黙って無効化される。古くなったら気づけるようにする。
            gen = str(d.get("generated_at", ""))[:10]
            try:
                age = (datetime.datetime.now(JST).date()
                       - datetime.datetime.strptime(gen, "%Y-%m-%d").date()).days
                if age > NEWS_STALE_DAYS:
                    warn(f"経済指標カレンダーが{age}日前のままです（指標回避が効いていない可能性）",
                         tag="news-stale")
            except ValueError:
                warn(f"{NEWS_FILE} の generated_at を読めません", tag="news-genat")
            bad = 0
            for e in d.get("events", []):
                try:
                    t = datetime.datetime.strptime(e["time"], "%Y-%m-%d %H:%M").replace(tzinfo=JST)
                    out.append((e.get("country"), t, e.get("title", "")))
                except Exception:
                    bad += 1
            # 1件も読めないなら、指標回避が黙って止まっている（取得元の形式が変わった等）。
            # 1件ずつ捨てるのは構わないが、全滅は必ず知らせる。
            if bad and not out:
                warn(f"{NEWS_FILE} の予定を1件も読めません（{bad}件すべて形式違い）。"
                     f"指標回避が効いていません", tag="news-parse")
    except Exception as ex:
        warn(f"{NEWS_FILE}読込失敗: {ex}", tag="news-read")
    _NEWS_CACHE = out
    return out


def in_blackout(symbol=None):
    """発表前後 BLACKOUT_MIN 分はエントリー見送り。
       symbol指定時は、そのペアに影響する国(PAIR_COUNTRIES)の指標だけで判定（通貨別）。"""
    now = datetime.datetime.now(JST)
    countries = PAIR_COUNTRIES.get(symbol) if symbol else None
    # 自動取得分（news_blackout.json）
    for c, t, _title in load_news_events():
        if countries is not None and c not in countries:
            continue
        if abs((now - t).total_seconds()) <= BLACKOUT_MIN*60:
            return True
    # 手書き予備分（NEWS_BLACKOUT・全通貨一律・従来互換）
    naive = now.replace(tzinfo=None)
    for s in NEWS_BLACKOUT:
        try:
            t = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M")
            if abs((naive - t).total_seconds()) <= BLACKOUT_MIN*60:
                return True
        except Exception:
            pass
    return False


def upcoming_news(symbol):
    """保有ペアに影響する直近の重要指標を返す。
       発表 WARN_BEFORE_MIN 分前 〜 発表後 BLACKOUT_MIN 分 の範囲にあれば (country, dt, title, 残り分) を返す。"""
    now = datetime.datetime.now(JST)
    countries = PAIR_COUNTRIES.get(symbol, set())
    best = None
    for c, t, title in load_news_events():
        if c not in countries:
            continue
        dmin = (t - now).total_seconds() / 60.0
        if -BLACKOUT_MIN <= dmin <= WARN_BEFORE_MIN:
            if best is None or dmin < best[3]:
                best = (c, t, title, dmin)
    return best


def load_positions():
    if not os.path.exists(POSITIONS_FILE):
        return {"positions": []}
    try:
        data = read_json(POSITIONS_FILE)
        if data is None:
            raise ValueError("読み込めません")
        return data if "positions" in data else {"positions": []}
    except Exception as e:
        print(f"[WARN] positions.json読込失敗: {e}", file=sys.stderr)
        return {"positions": []}


def save_positions(data):
    write_json(POSITIONS_FILE, data)


def _tp_sl_prices(p):
    side = p.get("side", "long"); entry = float(p["entry"])
    tp, sl = p.get("tp"), p.get("sl")
    if tp is None and p.get("tp_pips") is not None:
        tp = entry + float(p["tp_pips"])*PIP_SIZE if side == "long" else entry - float(p["tp_pips"])*PIP_SIZE
    if sl is None and p.get("sl_pips") is not None:
        sl = entry - float(p["sl_pips"])*PIP_SIZE if side == "long" else entry + float(p["sl_pips"])*PIP_SIZE
    return (float(tp) if tp is not None else None, float(sl) if sl is not None else None)


def load_entry_log():
    """追記専用のエントリー記録簿を読む。{"entries":[...]}"""
    if not os.path.exists(ENTRY_LOG_FILE):
        return {"entries": []}
    try:
        d = read_json(ENTRY_LOG_FILE)
        if d is None:
            raise ValueError("読み込めません")
        if isinstance(d.get("entries"), list):
            return d
    except Exception as e:
        print(f"[WARN] {ENTRY_LOG_FILE}読込失敗: {e}", file=sys.stderr)
    return {"entries": []}


def _hold_basis(score, aligned_raw, state=None):
    """保有中の判定の『根拠』を、実際に使った値で書く。

       判定は hold_alignment() を通していて、mtf では上位足の向き(±1)、
       他モードではスコアを見ている。ところが理由文はどのモードでも
       スコアを書いていたため、mtf では判定と無関係な数字が理由として
       表示されていた（売り建てなのに「シグナル順方向（スコア-0.31）」など）。"""
    if P.get("rule") == "mtf_pullback":
        if aligned_raw == 1:
            return "上位足は上昇のまま"
        if aligned_raw == -1:
            return "上位足は下降のまま"
        return {"pause": "1時間足が一息ついた（上位足の並びはまだ続いている）",
                "na": "上位足を取得できず"}.get(state, "上位足の並びが崩れた")
    if P.get("judge") == "tech":
        return f"テクニカル{score:+.2f}"
    return f"スコア{score:+.2f}"


def score_range(symbol=None):
    """今のモードで total(スコア) が取り得る範囲。

       total = TECH_W*tech + FUND_W*fund で、tech は [-1,1]、fund は
       FUND_BIAS の固定値。つまり範囲は固定で、この外のしきい値は
       一度も通らない（スイングの売りが実際そうなっていた）。
       symbol を省いた時は、全通貨のうち最も外側まで届く範囲を返す。"""
    if P.get("judge") == "tech":
        return -1.0, 1.0                 # tech は -1〜+1 で対称（ファンダの下駄が乗らない）
    syms = [symbol] if symbol else list(SYMBOLS)
    los, his = [], []
    for sym in syms:
        fb = FUND_BIAS.get(sym, 0.0)
        los.append(TECH_W * -1 + FUND_W * fb)
        his.append(TECH_W * 1 + FUND_W * fb)
    return min(los), max(his)


def can_signal(want, symbol=None):
    """今のモードで、その向きのシグナルが構造的に出せるか。

       mtf は RSI で判定するので th を使わない＝常に出せる。"""
    if P.get("rule") == "mtf_pullback":
        return True
    lo, hi = score_range(symbol)
    th = P.get("th", 0.40)
    return (hi >= th) if want > 0 else (lo <= -th)


NEAR_FILE = data_path("near_miss.json")


def entry_gap(score, rsi, aligned):
    """合図の条件まで、あとどれだけ足りないかを返す。

       {"now":いまの値, "need":必要な値, "label":"RSI"/"スコア", "gap":不足分}
       gap<=0 なら条件を満たしている。判定しようがない時は None
       （mtfで上位足がレンジの時など。そもそもこの足では合図が出ない）。

       なぜ要るか: 合図が出ない日が続くと「壊れているのか、相場が条件を
       出していないのか」が区別できない。実際その区別が付かなくなり、
       10日近く原因を取り違えた。あと何ポイントだったかが残っていれば、
       黙っていることが正常かどうかを毎日その場で判断できる。"""
    if P.get("rule") == "mtf_pullback":
        if rsi is None or not aligned:
            return None
        lo, hi = MTF_PULLBACK_RSI
        if aligned == 1:
            return {"now": round(rsi, 1), "need": lo, "label": "RSI",
                    "way": "下", "gap": round(rsi - lo, 1)}
        return {"now": round(rsi, 1), "need": hi, "label": "RSI",
                "way": "上", "gap": round(hi - rsi, 1)}
    if score is None:
        return None
    th = P["th"]
    return {"now": round(abs(score), 3), "need": th, "label": "スコア",
            "way": "上", "gap": round(th - abs(score), 3)}


def update_near_miss(gaps, fired):
    """その日いちばん条件に近づいたところを、通貨ごとに残す。

       gaps: {symbol: entry_gap() の戻り} / fired: 今回合図が出た symbol の集合。
       日付かモードが変わったら作り直す（別モードの最接近を混ぜない）。"""
    now = datetime.datetime.now(JST)
    today = now.strftime("%Y-%m-%d")
    d = _fwd_read(NEAR_FILE, {}) or {}
    if d.get("date") != today or d.get("mode") != MODE:
        d = {"date": today, "mode": MODE, "pairs": {}}
    for sym, g in gaps.items():
        cur = d["pairs"].setdefault(sym, {"best": None, "at": None, "fired": 0})
        if g is not None and (cur.get("best") is None or g["gap"] < cur["best"]):
            cur.update({"best": g["gap"], "at": now.strftime("%H:%M"),
                        "now": g["now"], "need": g["need"], "label": g["label"],
                        "way": g["way"]})
        if sym in fired:
            cur["fired"] = int(cur.get("fired") or 0) + 1
    d["updated"] = now.strftime("%Y-%m-%d %H:%M")
    try:
        tmp = NEAR_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, NEAR_FILE)
    except Exception as e:
        warn(f"最接近の記録を保存できませんでした: {e}", tag="near-save", surface=False)
    return d


# ===== スプレッドの実測と、それが広すぎる場面の扱い =====
# 1週間ぶんの status.json を数えると、6〜8時台と23時台はスプレッドが桁違いに開く。
#   AUD/JPY 通常0.7 → 最大7.4pips ／ GBP/JPY 通常0.9 → 最大14.8pips
# 開いている間は、仲値が動かなくても【売値(bid)だけ】が下がる。
# 買い建てのSLは売値で判定するので、相場が動いていないのにSLに触れる。
# 実例 2026-09-22 AUD/JPY（SL幅8.2pips の建玉）:
#   05:41 bid 112.052 / ask 112.059（0.7pips）仲値 112.056
#   05:51 bid 111.999 / ask 112.073（7.4pips）仲値 112.036  ← SL111.999に「到達」
#   仲値は2.0pipsしか下げていないのに、売値は5.3pips下げている。
# バックテストは固定スプレッド(0.5〜0.9pips)で回しているので、この場面は
# 一度も検証していない。検証していない場面で合図を出してはいけない。
SPREAD_WIDE_MULT = 3.0    # 普段の何倍から「拡大中」とみなすか
# 「普段」は、このAPI(ticker)で実測した中央値（1週間・時間帯を問わず）。
# SPREAD_PIPS はGMOの公表値(USD 0.2 等)で、APIの普段値とは違う。公表値を基準にすると
# USD/JPY は普段の0.5pipsでも「2.5倍」になり、何でもない時に「拡大中」と出る。
SPREAD_NORMAL_API = {"USD_JPY": 0.5, "EUR_JPY": 0.5, "GBP_JPY": 0.9, "AUD_JPY": 0.7}
SPREAD_COST_MAX = 0.15    # スプレッドが1R(SL幅)のこの割合を超えたら新規を見送る


def spread_state(symbol, ticker):
    """いまのスプレッドと、それが普段の何倍か。取れなければ None。"""
    t = (ticker or {}).get(symbol) or {}
    b, a = t.get("bid"), t.get("ask")
    if not b or not a or a <= b:
        return None
    pips = (a - b) / PIP_SIZE
    base = SPREAD_NORMAL_API.get(symbol, SPREAD_PIPS.get(symbol, DEFAULT_SPREAD_PIPS))
    return {"pips": round(pips, 1), "base": base,
            "mult": round(pips / base, 1) if base else None,
            "wide": bool(base and pips >= base * SPREAD_WIDE_MULT)}


def spread_blocks_entry(sp, sl_pips):
    """スプレッドが1R(SL幅)を食い過ぎているか。食い過ぎなら見送る理由を返す。"""
    if not sp or not sl_pips:
        return None
    cost = sp["pips"] / sl_pips
    if cost <= SPREAD_COST_MAX:
        return None
    return (f"スプレッドが広すぎる（{sp['pips']}pips＝SL幅{sl_pips}pipsの{cost*100:.0f}%"
            + (f"・普段の{sp['mult']}倍" if sp.get("mult") else "") + "）")


QUOTE_FILE = data_path("quote_hist.json")
QUOTE_KEEP_MIN = 90       # スイングの1時間足1本＋APIの遅れを覆う長さ
_QUOTES = None


def record_quotes(ticker, now_ms=None):
    """この回の売値/買値を、通貨ごとに直近 QUOTE_KEEP_MIN 分だけ残す。

       なぜ要るか: ローソク足は売値(BID)しか無い。スプレッドが開いていた間の
       安値が足に残るので、スプレッドが戻った後の回で「足の安値がSLに触れた」と
       拾ってしまう。実際 2026-09-22 AUD/JPY で、08:56(スプレッド3.2pips)までは
       「SL接触（スプレッド拡大中）」と正しく出ていたのに、09:01 にスプレッドが
       0.7pipsへ戻った途端「🛑 損切り推奨」に変わり、通知まで飛んだ。
       足からは仲値が分からないので、自分で5分ごとに見た仲値を覚えておく。"""
    global _QUOTES
    # time.time() は使わない（テストが time を差し替えるため。他の箇所と同じく datetime で取る）
    now_ms = now_ms or int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
    d = _fwd_read(QUOTE_FILE, {}) or {}
    lo = now_ms - QUOTE_KEEP_MIN * 60000
    for sym, t in (ticker or {}).items():
        b, a = (t or {}).get("bid"), (t or {}).get("ask")
        if not b or not a or a < b:
            continue
        rows = [r for r in d.get(sym, []) if r[0] >= lo]
        rows.append([now_ms, b, a])
        d[sym] = rows
    for sym in list(d):
        d[sym] = [r for r in d[sym] if r[0] >= lo]
    try:
        tmp = QUOTE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, QUOTE_FILE)
    except Exception as e:
        warn(f"売値/買値の履歴を保存できませんでした: {e}", tag="quote-save", surface=False)
    _QUOTES = d
    return d


def quotes_since(symbol, since_ms, until_ms=None):
    """since_ms 以降（until_ms まで）に見た [時刻, 売値, 買値] の一覧。"""
    d = _QUOTES if _QUOTES is not None else (_fwd_read(QUOTE_FILE, {}) or {})
    return [r for r in d.get(symbol, [])
            if r[0] >= since_ms and (until_ms is None or r[0] < until_ms)]


def touch_was_spread(symbol, side, level, since_ms, until_ms=None, way=None):
    """足の高安で拾った接触が、スプレッドの拡大によるものだったか。

       way は、価格がどちら向きに level へ届いたか（"down"=下げて届いた / "up"=上げて届いた）。
       省略時は side から決める（買い建てのSL＝down、売り建てのSL＝up）。
       その間に自分で見た仲値が一度も level に届いておらず、かつ
       スプレッドが普段の SPREAD_WIDE_MULT 倍以上に開いた回があれば、
       動いたのは相場ではなくスプレッド。見た記録が無ければ判断しない（False）。

       足は売値(BID)なので、スプレッドが開くと安値だけが下に伸びる。誤って拾うのは
       「下げて届いた」側：買い建てのSL と 売り建てのTP（偽の勝ち）。"""
    if way is None:
        way = "down" if side == "long" else "up"
    rows = quotes_since(symbol, since_ms, until_ms)
    if not rows:
        return False
    base = SPREAD_NORMAL_API.get(symbol, SPREAD_PIPS.get(symbol, DEFAULT_SPREAD_PIPS))
    wide = any((a - b) / PIP_SIZE >= base * SPREAD_WIDE_MULT for _, b, a in rows)
    if not wide:
        return False
    mids = [(b + a) / 2.0 for _, b, a in rows]
    if way == "down":
        return min(mids) > level
    return max(mids) < level


def pair_bias(score, rsi, aligned):
    """シグナルが出ていない時にカードへ出す『今どんな状態か』。

       mtf は「上位足の方向へ、短期が逆行しきったところ」で入る設計なので、
       売りの直前は必ず短期スコアがプラスになる。それを『買い優勢』と出すと、
       同じ瞬間に売りシグナルが出ていても矛盾しているようにしか読めない
       （実際そう見えていた）。何を待っているのかをそのまま書く。"""
    if P.get("rule") == "mtf_pullback":
        if aligned == 1:
            lo = MTF_PULLBACK_RSI[0]
            return (f"押し目待ち RSI{rsi:.1f}→{lo}以下で買い" if rsi is not None
                    else f"押し目待ち（RSI{lo}以下で買い）")
        if aligned == -1:
            hi = MTF_PULLBACK_RSI[1]
            return (f"戻り待ち RSI{rsi:.1f}→{hi}以上で売り" if rsi is not None
                    else f"戻り待ち（RSI{hi}以上で売り）")
        return "対象外（上位足が揃っていない）"
    # スイングは構造上、売りシグナルを出せない。
    # スコアの到達範囲は 0.45*tech + 0.55*fund で、fund は通貨ごとの固定値
    # （USD/JPY +0.5 等）。下限は -0.175〜-0.230 にしかならず、売りに必要な
    # -0.45 に届かない。実測1年386件はすべて買いだった。
    # それを「売り優勢」と出すと、絶対に出ない合図を待たせることになる。
    if not can_signal(-1):
        return ("買い優勢" if (score or 0) >= 0
                else f"売り優勢（ただし{MODE_LABEL.get(MODE, MODE)}は買いしか出せません）")
    return "買い優勢" if (score or 0) >= 0 else "売り優勢"


def _entry_strength(score, rsi, side, th):
    """記録簿に残す『強さ』。モードによって根拠が違うので判定も変える。

       mtf は押し目/戻りの深さで入るので、スコアの大小には意味が無い。
       実際 RSI8.9 の戻り売りが「強」、RSI36.9 が「弱」と、
       押し目の深さと逆の記録が残っていた。mtf では基準をどれだけ
       超えたかで測る（超えるほど深く引きつけている）。"""
    if P.get("rule") == "mtf_pullback":
        if rsi is None:
            return "不明"
        lo, hi = MTF_PULLBACK_RSI
        over = (lo - rsi) if side == "long" else (rsi - hi)
        return "強" if over >= 10 else ("標準" if over >= 3 else "弱")
    if score is None:
        return "不明"
    return ("強" if abs(score) >= th*STRONG_MULT else
            ("標準" if abs(score) >= th else "弱"))


def _strength_in_mode(mode, score, rsi, side, th):
    """シグナルの強さは、その建玉のモードの物差しで測る。
       mtf は押し目の深さ、他はスコアの倍率で測るので、取り違えると区分がずれる。"""
    with use_mode(mode):
        return _entry_strength(score, rsi, side, th)


def stamp_new_entries(data):
    """新しく登録された保有ポジションに、その時点の判断材料をスタンプして記録簿へ追記する。
       ポジションを『削除』しても記録は残るので、後からGMOのCSVと突き合わせて検証できる。
       突き合わせキー: symbol（銘柄名）＋ entry（建単価）。
       戻り値: 追記した件数。"""
    log = load_entry_log()
    known = {e.get("pos_id") for e in log["entries"] if e.get("pos_id")}
    # 建値でも重複判定（アプリ側でidが振り直された場合の保険）
    known_key = {(e.get("symbol"), e.get("entry")) for e in log["entries"]}
    added = 0
    for p in data.get("positions", []):
        if p.get("status", "open") != "open":
            continue
        pid = p.get("id"); sym = p.get("symbol")
        try:
            entry = float(p.get("entry"))
        except (TypeError, ValueError):
            continue
        if (pid and pid in known) or ((sym, entry) in known_key):
            continue
        # ★その建玉のモードで記録する。運用モードではない。
        #   以前は MODE（運用モード）をそのまま書いていたため、スイングの参考通知で
        #   建てた玉が「mtf」として残っていた（実際 9/11 の USD/JPY 2件がそうなった。
        #   tp_pips 73〜76 はスイングの値幅で、mtfなら20〜30pips）。
        #   モードが違えば足も指標もスコアの配分も閾値も違う。ここを取り違えると、
        #   モード別の成績がそのまま混ざって使い物にならなくなる。
        pmode = pos_mode(p)
        with use_mode(pmode):
            sc = score_pair(sym, get_ohlc(sym))
            th = P.get("th", 0.40)
            tw, fw = TECH_W, FUND_W
        mtf = mtf_view(sym) or {}
        side = p.get("side", "long")
        want = 1 if side == "long" else -1
        # 記録簿は5分ごとの実行時に書くので、ここで指標を取り直すと
        # 「エントリーした時」ではなく「記録した時」の値が残る。値動きが出た後に
        # 記録されると、押し目で入ったはずのものが極値で入ったように見えてしまう
        # （実際 mtf の売り6件が RSI 8.9〜36.9 で記録され、売りの基準60と
        #  正反対の値が並んでいた）。
        # アプリはエントリーした瞬間の値を entry_* に保存しているので、そちらを優先する。
        ent_rsi, ent_tech, ent_fund = p.get("entry_rsi"), p.get("entry_tech"), p.get("entry_fund")
        from_entry = None not in (ent_rsi, ent_tech, ent_fund)
        if from_entry:
            rsi_v, tech_v, fund_v = ent_rsi, ent_tech, ent_fund
            # スコアはそのモードの比率で組み直す（_compose_score と同じ式）。
            # 比率は建玉のモードのものを使う（swing は 0.45/0.55、他は 0.85/0.15）。
            score = clamp(tw * tech_v + fw * fund_v)
            adx_v = sc.get("adx") if sc else None      # ADXはエントリー時の保存が無い
        else:
            # 判定材料が取れなかった回に 0.0 を書くと「スコア0の弱シグナルで入った」記録が
            # 残り、後の検証（強さ別の成績）が狂う。取れない時は None のまま残す。
            score = sc.get("score") if sc else None
            rsi_v = sc.get("rsi") if sc else None
            tech_v = sc.get("tech") if sc else None
            fund_v = sc.get("fund") if sc else None
            adx_v = sc.get("adx") if sc else None
        rec = {
            "pos_id": pid,
            "logged_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S"),
            "symbol": sym,                      # ← CSVの「銘柄名」と対応
            "side": "買" if side == "long" else "売",
            "entry": entry,                     # ← CSVの「建単価」と対応（突き合わせキー）
            "mode": "gotobi" if p.get("strategy") == "gotobi" else pmode,
            # モードの出所。position=建玉自身のモード（正しい）。
            # 2026-09-11 より前の記録は operating＝その時の運用モードを
            # そのまま書いていたもので、実際に取引したモードとは限らない。
            "mode_src": "position",
            "score": round(score, 3) if score is not None else None,
            "tech": round(tech_v, 3) if tech_v is not None else None,
            "fund": round(fund_v, 3) if fund_v is not None else None,
            "rsi": rsi_v, "adx": adx_v,
            # entry=エントリーした瞬間の値 / logged=記録した時の値（アプリ経由でない登録）
            "ctx_src": "entry" if from_entry else "logged",
            # アプリが記録した総合判定（confluence）。エントリー時点の値。
            "conf_pct": p.get("entry_score"), "conf_mark": p.get("entry_mark"), "evi": p.get("entry_evi") or ({k: v for k, v in (evidence_of(p.get("symbol"), pos_mode(p), p.get("side", "long")) or {}).items()
                                                  if k in ("pts", "g", "st")} or None),
            # 強さはそのモードが向きを決める点数で測る（スイングは tech）
            "strength": (lambda _s: _entry_strength(_s, rsi_v, side, th)
                         if pmode == MODE else _strength_in_mode(pmode, _s, rsi_v, side, th))(
                tech_v if (PARAMS.get(pmode) or {}).get("judge") == "tech" and tech_v is not None else score),
            "mtf_label": mtf.get("label"),
            "mtf_aligned": mtf.get("aligned"),
            # 上位足との関係：順張り / 逆行 / レンジ
            "mtf_vs_entry": ("順張り" if mtf.get("aligned") == want else
                             ("逆行" if mtf.get("aligned") == -want else "レンジ")),
            "news_near": bool(upcoming_news(sym)),
            "tp_pips": p.get("tp_pips"), "sl_pips": p.get("sl_pips"),
        }
        log["entries"].append(rec)
        known.add(pid); known_key.add((sym, entry))
        added += 1
        stxt = f"{score:+.2f}" if score is not None else "取得失敗"
        plog(f"[INFO] 記録簿に追記: {sym} {rec['side']} {entry} "
              f"/ スコア{stxt}({rec['strength']}) / 上位足{rec['mtf_vs_entry']}")
    if added:
        log["entries"] = log["entries"][-ENTRY_LOG_MAX:]
        log["updated_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")
        try:
            write_json(ENTRY_LOG_FILE, log, indent=1)
        except Exception as e:
            print(f"[WARN] {ENTRY_LOG_FILE}保存失敗: {e}", file=sys.stderr)
            return 0
    return added


def gotobi_window(now=None):
    """五十日の 7:00〜9:55 JST か（この間に「ATRで自動」で建てたドル円の買いは五十日として扱う）。"""
    now = now or datetime.datetime.now(JST)
    return (7, 0) <= (now.hour, now.minute) < (9, 55) and gotobi_trade_day(now.date())


def mark_gotobi(p, plan=None):
    """建玉を五十日として固める（TP/SL は五十日の決まり。ほかのモードの助言は出さない）。"""
    plan = plan or gotobi_plan({})
    p["strategy"] = "gotobi"
    p["sl_pips"] = float(plan.get("stop") or 30)
    if plan.get("tp"):
        p["tp_pips"] = float(plan["tp"])
    p["auto"] = False
    p["auto_set"] = True


def auto_set_levels(data):
    msgs, changed = [], False
    for p in data.get("positions", []):
        if p.get("status", "open") != "open" or not p.get("auto") or p.get("auto_set"):
            continue
        if not p.get("symbol"):
            continue
        if p.get("symbol") == "USD_JPY" and p.get("side", "long") == "long" and gotobi_window():
            mark_gotobi(p)
            changed = True
            msgs.append(f"🗓 五十日として登録 USD/JPY 買い（建値 {p.get('entry')}）\n"
                        f"  OCO: 指値 +{p.get('tp_pips', 0):.0f}pips / 逆指値 -{p['sl_pips']:.0f}pips・9:55に決済")
            continue
        # そのポジションのモードの足でATRを取る（デイの物差しでスイング建玉を測らない）
        with use_mode(pos_mode(p)) as m:
            a = atr(get_ohlc(p["symbol"]), P["atr"])
            if not a:
                continue
            tp_pips, sl_pips = suggest_tp_sl(a)
        p["tp_pips"], p["sl_pips"], p["atr_used"], p["auto_set"] = tp_pips, sl_pips, round(a, 3), True
        p["mode"] = m
        changed = True
        side = p.get("side", "long"); entry = float(p["entry"]); tp_pr, sl_pr = _tp_sl_prices(p)
        msgs.append(f"🧭 推奨レベル設定 {p['symbol']} ({'買い' if side=='long' else '売り'})\n"
                    f"  建値:{entry} / ATR:{a:.3f}（{MODE}）\n"
                    f"  TP:+{tp_pips}pips({tp_pr:.3f}) / SL:-{sl_pips}pips({sl_pr:.3f})")
    return msgs, changed


def pos_opened_ms(p):
    """建玉を持った時刻(epoch ms)。取れなければ None。

       アプリの id は 'p' + Date.now() なので、opened_at が無くてもここから拾える。"""
    t = p.get("opened_at")
    if t:
        try:
            return int(datetime.datetime.strptime(
                str(t).replace(" JST", "").strip(), "%Y-%m-%d %H:%M"
            ).replace(tzinfo=JST).timestamp() * 1000)
        except Exception:
            pass
    pid = str(p.get("id") or "")
    if pid.startswith("p") and pid[1:].isdigit():
        return int(pid[1:])
    return None


def bars_after_entry(rec, bar_min, opened_ms, now_ms=None):
    """直近の足のうち『建てた後に始まった足』だけを残す。

       建てた瞬間はたいてい足の途中なので、その足の高安には建てる前の
       値動きが混ざっている。それをTP/SL接触の判定に使うと、まだ建てても
       いない時間帯の価格で「SLに接触」と出る。
       実際 9/10 の EUR/JPY で、19:42に建てた直後に「SLに接触(178.955)」と
       通知が出た。178.95台を付けていたのは19:30〜19:33で、建てる9分前だった。
       形成中の足は捨てる側に倒す（見逃しても現在値の判定は生きている）。"""
    if not rec or not opened_ms:
        return rec
    bar_ms = max(1, int(bar_min)) * 60000
    if now_ms is None:
        now_ms = int(datetime.datetime.now(JST).timestamp() * 1000)
    cur_start = (now_ms // bar_ms) * bar_ms      # 形成中の足の開始時刻
    keep = []
    for i, b in enumerate(reversed(rec)):        # i=0 が形成中の足
        if cur_start - i * bar_ms >= opened_ms:
            keep.append(b)
    keep.reverse()
    return keep


# ---------------- 前向き検証（forward test）の決着判定 ----------------
# 記録の作成はアプリ側（🟢OKが出た瞬間の判定が要るため）。
# 決着（TP/SL到達）の判定だけをここに持ってくる。理由は2つ。
#   1) アプリは「開いている間」しか価格を見ていない。SLに触れてから戻ってTPに
#      行った場合、順序が分からず「TP勝ち」として記録してしまう。
#   2) アプリは売りでも bid で TP/SL を見ていた。売りの決済は ask なので、
#      TPは早く当たりSLは遅く当たる＝両方とも勝ち側に甘い。
# サーバは5分ごとに高安つきの足を古い順に走査するので、順序どおりに決着できる。
#
# 書き込むのは forward_close.json だけにする。forward_log.json はアプリが
# GitHub Contents API で書くファイルで、同じものを両方から書くと 5分ごとの
# コミットとぶつかり、ワークフローの rebase -X ours でこちら側の判定が捨てられる。
# 書き手をファイル単位で分ければ衝突しない。
FWD_LOG_FILE = data_path("forward_log.json")      # アプリが書く（記録の作成）
FWD_CLOSE_FILE = data_path("forward_close.json")  # ここが書く（決着の判定）

# 記録の期限（足の本数）。これを超えたら時間切れとして、その足の終値で決着させる。
# 期限が無いと「TPにもSLにも当たらない記録」が1件残っただけで、その銘柄は
# 二度と記録されなくなる（fwdRecord は銘柄ごとにopenを1件しか持たない）。
# 実測の平均保有は day/mtf で6時間前後、swing で3日前後なので、
# 通常は当たらず「本当に動かなくなった記録」だけを拾う長さにしてある。
FWD_MAX_BARS = {"scalp": 480, "day": 192, "swing": 240, "mtf": 192}
FWD_KEEP = 400                                    # 判定結果の保持件数


def fwd_key(rec):
    """記録の同一性キー。アプリ側の fwdCloseKey() と必ず同じ形にすること。

       価格は JS と Python で文字列化がずれる可能性があるのでキーに入れない。
       ts はミリ秒なので、これと銘柄・方向があれば衝突しない。"""
    return "{}|{}|{}".format(rec.get("ts"), rec.get("sym"), rec.get("side"))


def fwd_fill(side, entry, spread):
    """実際に約定する価格。記録の entry は bid（通知に載る建値の目安）。

       買いは ask で約定するのでスプレッドぶん不利になる。
       売りは bid で約定するので entry がそのまま約定価格。"""
    return entry + spread if side == "long" else entry


def fwd_touch_levels(side, tp, sl, spread):
    """bid建ての足で到達を見るときの水準。

       買い: 決済(売り)は bid で約定する。OCOは通知どおりの tp/sl に置くので
             bid の高安をそのまま比べてよい。コストは建値側（ask約定）に出る。
       売り: 決済(買い)は ask で約定する。ask = bid + spread なので、
             bid の足では spread ぶん手前で当たる。水準を下げて判定する。"""
    if side == "long":
        return tp, sl
    return tp - spread, sl - spread


def fwd_window(sym, mode, ts_ms, now_ms):
    """記録の判定に使う足の窓を返す: (足の分数, times, oh, i0, days)。

       i0 は「記録した時刻を含む足」のindex。決着はこれより後の足だけで見る。
       指標の助走ぶんも手前に含めて返すので、決済ポリシーの再現にも使える。
       get_ohlc は直近ぶんしか持たないため、古い記録は日付を遡って取り直す
       （klines_day のキャッシュを通るので同じ日は二度取らない）。"""
    with use_mode(mode):
        bar_min = BARMIN.get(P["interval"], 1)
        warm = max(P["ema_s"], P["macd"][1], P["adx"]*2, P["atr"]) + 60
    span_min = max(1, (now_ms - ts_ms) // 60000)
    days = int(span_min // 1440) + 3
    cap = int(span_min // max(1, bar_min)) + warm + 200
    times, oh = get_ohlc_hist_timed(sym, days, cap)
    bar_ms = max(1, bar_min) * 60000
    cur_start = (now_ms // bar_ms) * bar_ms        # 形成中の足は使わない
    cut = [k for k, t in enumerate(times) if t < cur_start]
    if not cut:
        return bar_min, [], [], None, days
    end = cut[-1] + 1
    times, oh = times[:end], oh[:end]
    i0 = None
    for k, t in enumerate(times):
        if t <= ts_ms:
            i0 = k
        else:
            break
    return bar_min, times, oh, i0, days


def fwd_policy_r(sym, mode, times, oh, i0, side, entry, tp, sl, sl_pips, days, cost):
    """同じシグナルを別の決済ポリシーで回した時のRを返す。

       前向き検証の本体は設計どおりの TP/SL 到達を測っているが、実際には
       利確推奨を見て降りている。バックテストの実測では mtf で
       tp_sl +0.034R に対し advice +0.069R と、出口の違いが期待値の半分を占める。
       つまり TP/SL だけを測ると『運用していない戦略』の成績になる。
       ここはバックテスト(_simulate_exit_policies)と同じ関数・同じコスト流儀
       （往復スプレッドをRから引く）で出し、backtest.json の数字と直接比べられる
       ようにしておく。本体のRは実約定ベースなので流儀が違う点に注意。"""
    if i0 is None or i0 < 30 or not oh:
        return None
    closes = [r[2] for r in oh]
    with use_mode(mode):
        need = max(P["ema_s"], P["macd"][1], P["adx"]*2) + 5
        if i0 < need:
            return None
        _atr = atr_series(oh, P["atr"])
        aligned_s = (htf_aligned_series(sym, times, days)
                     if P.get("rule") == "mtf_pullback" or MTF_MODE != "off" else None)
        sim = _simulate_exit_policies(
            sym, oh, closes, i0, "買い" if side == "long" else "売り",
            entry, tp, sl, sl_pips,
            ema_series(closes, P["ema_f"]), ema_series(closes, P["ema_s"]),
            rsi_series(closes, P["rsi"]), macd_hist_series(closes, *P["macd"]),
            bb_series(closes, P["bb"][0], P["bb"][1]), _atr,
            adx_series(oh, P["adx"]), P["th"], aligned_s=aligned_s)
    out = {}
    for name in ("tp_sl", "advice", "advice_watch"):
        if name in sim:
            out[name] = round(sim[name] - cost, 4)
    return out or None


def resolve_forward_record(rec, now_ms=None, excused=None):
    """前向き検証の記録を1件、足の高安で決着させる。未決着なら None。

       excused: スプレッドの拡大による偽の接触と分かった足（開始時刻の集合）。
       呼び出し側が持ち回る。この関数は新たに分かった足をここに足す。
       毎回エントリーから数え直すので、一度見抜いた足を覚えておかないと、
       売値/買値の履歴(90分)が切れた後の回で結局その足を拾ってしまう。"""
    if excused is None:
        excused = set()
    sym, side, ts = rec.get("sym"), rec.get("side"), rec.get("ts")
    if not sym or side not in ("long", "short") or not ts:
        return None
    try:
        entry, tp, sl = float(rec["entry"]), float(rec["tp"]), float(rec["sl"])
    except (KeyError, TypeError, ValueError):
        return None
    risk = abs(entry - sl)
    if not risk:
        return None
    mode = rec.get("mode") if rec.get("mode") in PARAMS else MODE
    if now_ms is None:
        now_ms = int(datetime.datetime.now(JST).timestamp() * 1000)
    bar_min, times, oh, i0, days = fwd_window(sym, mode, int(ts), now_ms)
    rows = list(zip(times[i0+1:], oh[i0+1:])) if i0 is not None else []
    if not rows:
        return None
    # 記録時に実測したスプレッドがあればそれを使う（既定値より実態に近い）。
    # 桁が明らかにおかしい値は信用しない（1銘柄ぶんの想定幅を超えるもの）。
    sp = rec.get("sp")
    spread = SPREAD_PIPS.get(sym, DEFAULT_SPREAD_PIPS) * PIP_SIZE
    try:
        if sp is not None and 0 < float(sp) <= 5 * PIP_SIZE:
            spread = float(sp)
    except (TypeError, ValueError):
        pass
    fill = fwd_fill(side, entry, spread)
    tp_l, sl_l = fwd_touch_levels(side, tp, sl, spread)
    maxb = FWD_MAX_BARS.get(mode, 192)
    d = 1 if side == "long" else -1
    sl_pips = risk / PIP_SIZE

    def close(result, exit_px, j, t):
        out = {"result": result, "R": round((exit_px - fill) * d / risk, 4),
               "bars": j + 1, "held_min": (j + 1) * bar_min,
               "fill": round(fill, 3), "exit": round(exit_px, 3),
               "closed": int(t) + bar_min * 60000, "src": "server",
               "mode": mode, "sym": sym, "side": side}
        # 実運用の出口（利確推奨）でのRも併記する。落ちても本体の判定は止めない。
        try:
            pol = fwd_policy_r(sym, mode, times, oh, i0, side, entry, tp, sl,
                               sl_pips, days, spread / risk)
            if pol:
                out["policies"] = pol
        except Exception as e:
            warn(f"前向き検証の決済ポリシー再現に失敗 {sym}: {e}",
                 tag="fwd-policy", surface=False)
        return out

    for j, (t, (hi, lo, c)) in enumerate(rows):
        if side == "long":
            sl_hit, tp_hit = lo <= sl_l, hi >= tp_l
        else:
            sl_hit, tp_hit = hi >= sl_l, lo <= tp_l
        # 足は売値(BID)なので、スプレッドが開くと安値だけが下に伸びる。
        # 買い建てなら偽の損切り、売り建てなら偽の利確になる。仲値の履歴で見抜く。
        down_hit = sl_hit if side == "long" else tp_hit
        if down_hit:
            lvl = sl if side == "long" else tp
            if int(t) in excused or touch_was_spread(sym, side, lvl, int(t),
                                                     int(t) + bar_min * 60000, way="down"):
                excused.add(int(t))
                if side == "long":
                    sl_hit = False
                else:
                    tp_hit = False
        # 同じ足で両方に触れた場合、どちらが先かは足からは分からない。
        # 負けの側に倒す（甘く出さない）。バックテストの走査と同じ順序。
        if sl_hit:
            return close("sl", sl, j, t)
        if tp_hit:
            return close("tp", tp, j, t)
        if j + 1 >= maxb:
            # 時間切れ。その時点の終値で手仕舞う。売りの決済は ask なので
            # spread ぶん不利な価格で降りる。
            return close("time", c if side == "long" else c + spread, j, t)
    return None


def _fwd_read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        warn(f"{os.path.basename(path)} を読めませんでした: {e}",
             tag="fwd-read", surface=False)
        return default


def resolve_forward(now_ms=None):
    """アプリが作った前向き検証の記録を、まとめて決着させる。

       戻り値は今回あらたに決着した件数。判定済みの記録は再計算しない
       （古い記録の足を毎回取りに行かないため）。"""
    log = _fwd_read(FWD_LOG_FILE, {})
    entries = log.get("entries") if isinstance(log, dict) else log
    if not isinstance(entries, list) or not entries:
        return 0
    store = _fwd_read(FWD_CLOSE_FILE, {})
    closes = store.get("closes") if isinstance(store, dict) else {}
    if not isinstance(closes, dict):
        closes = {}
    keys = {fwd_key(r) for r in entries if isinstance(r, dict)}
    closes = {k: v for k, v in closes.items() if k in keys}   # 消えた記録は捨てる
    exc_prev = store.get("excused") if isinstance(store, dict) else {}
    exc_prev = exc_prev if isinstance(exc_prev, dict) else {}
    excused = {k: set(v) for k, v in exc_prev.items() if k in keys and k not in closes}
    added = 0
    for rec in entries:
        if not isinstance(rec, dict):
            continue
        k = fwd_key(rec)
        if k in closes:
            continue
        try:
            res = resolve_forward_record(rec, now_ms, excused.setdefault(k, set()))
        except Exception as e:
            warn(f"前向き検証の判定に失敗 {k}: {e}", tag="fwd-resolve", surface=False)
            continue
        if res:
            closes[k] = res; added += 1
    exc_out = {k: sorted(v) for k, v in excused.items() if v and k not in closes}
    if (added or closes != (store.get("closes") if isinstance(store, dict) else None)
            or exc_out != exc_prev):
        if len(closes) > FWD_KEEP:
            closes = dict(sorted(closes.items(),
                                 key=lambda kv: kv[1].get("closed") or 0)[-FWD_KEEP:])
        tmp = FWD_CLOSE_FILE + ".tmp"
        doc = {"updated": datetime.datetime.now(JST).isoformat(timespec="seconds"),
               "closes": closes}
        if exc_out:
            doc["excused"] = exc_out     # スプレッド拡大で見抜いた足（未決着の記録ぶんだけ）
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, FWD_CLOSE_FILE)
    if added:
        print(f"[INFO] 前向き検証: {added}件を決着させた（累計{len(closes)}件）")
    return added


def position_pl(p, ticker):
    sym, side = p.get("symbol"), p.get("side", "long")
    entry, lot = float(p["entry"]), float(p.get("lot", DEFAULT_LOT))
    bid, ask = ticker[sym]["bid"], ticker[sym]["ask"]
    cur = bid if side == "long" else ask
    diff = (cur-entry) if side == "long" else (entry-cur)
    tp_pr, sl_pr = _tp_sl_prices(p)
    return {"id":p.get("id"), "symbol":sym, "side":side, "entry":entry, "lot":lot,
            "current":round(cur,3), "pips":round(diff/PIP_SIZE,1), "yen":round(diff*lot),
            "tp_price":round(tp_pr,3) if tp_pr else None, "sl_price":round(sl_pr,3) if sl_pr else None}


def hold_alignment(symbol, sc, d, aligned=None):
    """保有中に『入った根拠がまだ生きているか』を -1〜+1 で返す。

       モードによって根拠が違うので、判定もそれに合わせる。
       mtf は押し目/戻り（RSIが低い/高い）で入る設計なので、短期スコアは
       構造的に低い。実測では1,688件すべてがエントリー時点で『弱化』扱い、
       79%が『逆シグナル』扱いになっていた。入った瞬間に降りる判定が出るのは
       根拠と判定がズレているため。mtf では入った根拠そのもの（上位足の方向）で見る。
       aligned は過去検証用。省略時は現在の上位足を使う。"""
    if P.get("rule") == "mtf_pullback":
        al = aligned if aligned is not None else (mtf_view(symbol) or {}).get("aligned")
        return (al or 0) * d
    # スイングは向きを tech（テクニカルだけ）で決めて入る（judge="tech"）。保有中も同じ物差しで見る。
    # total で見ると、ファンダの固定加点(+0.275)に打ち消されて、テク-0.54で売った直後から
    # 「スコア+0.03＝根拠が弱い」となり、入った瞬間に🟡様子見／利確検討が出ていた（2026-11-17 GBP/JPY）。
    return _hold_score(sc) * d


def _hold_score(sc):
    """保有中の判定に使う点数。エントリーと同じ物差し（judge="tech" なら tech）。"""
    if P.get("judge") == "tech" and sc.get("tech") is not None:
        return sc["tech"]
    return sc.get("score", 0.0)


def position_advice(p, ticker, sc, prev_mfe=None):
    """保有中の利確/損切り判定。最高益(MFE)は前回status.json由来の値から更新して返す
       （positions.jsonは書き換えない＝アプリとのコミット競合を避ける）。
       未来予測ではなく、現在価格＋ライブシグナルから『降りるサインが出たか』を判定。"""
    sym = p.get("symbol"); side = p.get("side", "long")
    if sym not in ticker or not sc:
        return None
    entry = float(p["entry"]); bid, ask = ticker[sym]["bid"], ticker[sym]["ask"]
    cur = bid if side == "long" else ask
    d = 1 if side == "long" else -1
    a = sc.get("atr") or 0.0
    score = _hold_score(sc); rsi_v = sc.get("rsi", 50); adx_v = sc.get("adx", 0)
    th = P.get("th", 0.40)   # 新規エントリー閾値。保有中スコアがこれを割る=シグナル弱化
    profit = (cur - entry) * d
    profit_atr = (profit / a) if a else 0.0
    aligned = hold_alignment(sym, sc, d)
    # 理由文に書く根拠。mtfは上位足の向きで判定しているので、その値を書く。
    aligned_raw = ((mtf_view(sym) or {}).get("aligned")
                   if P.get("rule") == "mtf_pullback" else None)
    basis = _hold_basis(score, aligned_raw, mtf_hold_state(sym, side) if P.get("rule") == "mtf_pullback" else None)
    # 最高益(MFE)を更新（保存先はstatus.json側）。
    # 初回は建値だけで初期化すると、その回すでに乗っていた含み益のピークを取りこぼす
    # （＝トレール利確の押し戻し量を過小評価する）ので、現在値も必ず取り込む。
    mfe = entry if prev_mfe is None else prev_mfe
    mfe = max(mfe, cur) if side == "long" else min(mfe, cur)
    retrace = (mfe - cur) if side == "long" else (cur - mfe)
    retrace_atr = (retrace / a) if a else 0.0
    tp_pr, sl_pr = _tp_sl_prices(p)
    hit_tp = tp_pr is not None and ((side == "long" and bid >= tp_pr) or (side == "short" and ask <= tp_pr))
    hit_sl = sl_pr is not None and ((side == "long" and bid <= sl_pr) or (side == "short" and ask >= sl_pr))
    touched = False          # 現在値ではなく、足の高安で拾った（＝すでに戻している）
    # B: cron実行の合間にTP/SLへ「タッチ」していたかを直近の足の高値/安値で救済（現在値が戻っていても拾う）
    #
    # ローソク足は BID で取っている（PRICE_TYPE="BID"）。
    # 買い建ては BID で決済するのでそのまま比べてよいが、
    # 売り建ては ASK で買い戻すため、BIDの高安をそのまま使うとスプレッドのぶんずれる。
    #   ・利確 … 実際より早く「到達」と出る（届いていないのにTP到達の通知が出る）
    #   ・損切り … 実際より遅くなり、本当に刺さった損切りを見落とす
    # そこで売り建てでは BID の値にスプレッドを足して ASK 相当に直してから比べる。
    spread = max(0.0, ask - bid)
    bm = BARMIN.get(P["interval"], 1)
    nb = max(1, -(-TOUCH_LOOKBACK_MIN // bm))
    rec = (get_ohlc(sym) or [])[-nb:]
    # 建てる前の値動きで「接触」と判定しないよう、建玉より後の足だけを見る
    rec = bars_after_entry(rec, bm, pos_opened_ms(p))
    bar_best = None
    if rec:
        hi = max(b[0] for b in rec); lo = min(b[1] for b in rec)
        bar_best = hi if side == "long" else lo + spread     # 直近の足で一番有利だった値（売りは買値に直す）
        if side == "long":
            tp_touch = tp_pr is not None and hi >= tp_pr
            sl_touch = sl_pr is not None and lo <= sl_pr
        else:
            tp_touch = tp_pr is not None and (lo + spread) <= tp_pr
            sl_touch = sl_pr is not None and (hi + spread) >= sl_pr
        if tp_touch and not hit_tp: hit_tp = touched = True
        if sl_touch and not hit_sl: hit_sl = touched = True
    rsi_against = (side == "long" and rsi_v >= 70) or (side == "short" and rsi_v <= 30)
    nw = upcoming_news(sym)   # このペアに効く重要指標が接近していれば手仕舞い検討

    # GMOにOCOを入れてあれば、本当に到達したなら自動で約定している。
    # 「すでに戻している足の高安で拾った」場合は、決済を促すのではなく
    # 約定したかどうかの確認を促すのが正しい（未約定なら建玉は続いている）。
    def _reached(kind, price):
        if not touched:
            return f"{kind}到達"
        return (f"{kind}に接触（{price:.3f}）— 現在値は{cur:.3f}まで戻しています。"
                f"GMOのOCOが約定済みか確認してください")

    # スプレッドが開いただけでSLに触れていないか。
    # 買い建てのSLは売値で判定する。スプレッドが開くと、仲値が動かなくても
    # 売値だけが下がってSLに届く。仲値がまだSLの手前なら、下げたのは相場ではない。
    spw = spread_state(sym, ticker)
    mid = (bid + ask) / 2.0
    spread_driven = bool(hit_sl and spw and spw.get("wide")
                         and ((side == "long" and mid > sl_pr)
                              or (side == "short" and mid < sl_pr)))
    # 足の高安で拾った接触（＝いまは戻している）は、スプレッドが既に戻っていても
    # 接触した当時は開いていたかもしれない。自分で見た仲値の履歴で確かめる。
    # トレール利確（高値からの押し戻し）も、スプレッドが開いている間は仲値で測る。
    # 売値で測ると、スプレッドが開いただけで「押し戻した」ことになる
    # （含み益1ATR以上の玉なら、ロールオーバーの度に利確推奨が飛ぶ）。
    if spw and spw.get("wide"):
        _px = mid
    else:
        _px = cur
    trail_profit_atr = ((_px - entry) * d / a) if a else 0.0
    trail_retrace_atr = (((mfe - _px) if side == "long" else (_px - mfe)) / a) if a else 0.0
    spread_hist = False
    tp_spread_hist = False
    if hit_tp and touched and side == "short" and rec and tp_pr is not None:
        # 売り建てのTPは買値で決まる。足(BID)の安値にスプレッドを足して買値に直しているが、
        # 足に残っているのはスプレッドが開いていた時の安値。戻った後の回で拾うと偽の利確になる。
        _bar = bm * 60000
        _now = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        _since = max((_now // _bar) * _bar - (len(rec) - 1) * _bar, pos_opened_ms(p) or 0)
        tp_spread_hist = touch_was_spread(sym, side, tp_pr, _since, way="down")
        if tp_spread_hist:
            hit_tp = False
    if hit_sl and touched and not spread_driven and rec:
        # 見ている足の始まり（足に時刻は無いので、形成中の足から数えて出す）
        _bar = bm * 60000
        _now = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        _since = (_now // _bar) * _bar - (len(rec) - 1) * _bar
        _since = max(_since, pos_opened_ms(p) or 0)
        spread_hist = spread_driven = touch_was_spread(sym, side, sl_pr, _since)
    if hit_sl and spread_hist:
        level, label = "watch", "🟡 SL接触（スプレッド拡大時）"
        reason = (f"足の安値がSL({sl_pr:.3f})に触れていますが、その間スプレッドが開いており、"
                  f"5分ごとに見ていた仲値は一度もSLに届いていません。"
                  f"相場が下げたのではなく、スプレッドが開いた時の売値です。"
                  f"いまはスプレッドも戻っています（現在値{cur:.3f}）。"
                  f"GMOのOCOが約定していないか、念のため確認してください")
    elif hit_sl and spread_driven:
        level, label = "watch", "🟡 SL接触（スプレッド拡大中）"
        reason = (f"売値だけがSL({sl_pr:.3f})に触れています。"
                  f"スプレッドが{spw['pips']}pips（普段の{spw['mult']}倍）まで開いており、"
                  f"仲値は{mid:.3f}でまだSLより{(mid - sl_pr) * d / PIP_SIZE:.1f}pips手前です。"
                  f"相場が下げたのではなく、スプレッドが開いた結果です。"
                  f"GMOのOCOは自社の売値で判定するので、約定していない可能性があります。"
                  f"スプレッドが戻るまで待ってから決めてください")
    elif hit_sl:
        level, label, reason = "cut", "🛑 損切り推奨", _reached("SL", sl_pr)
    elif aligned <= -ADV_OPP and profit <= 0:
        level, label, reason = "cut", "🛑 損切り推奨", f"入った根拠が消えた（{basis}）のに含み損"
    elif hit_tp:
        level = "take"
        label = "🎯 利確推奨" if not touched else "🎯 TP接触（要確認）"
        reason = _reached("TP", tp_pr)
    elif nw is not None:
        when = f"約{int(nw[3])}分後" if nw[3] >= 0 else f"発表中(±{BLACKOUT_MIN}分)"
        level, label, reason = "watch", "🟡 利確検討", f"まもなく重要指標（{nw[2]}/{when}）"
    elif trail_profit_atr >= PROFIT_ATR and trail_retrace_atr >= TRAIL_ATR:
        level, label, reason = "take", "🎯 利確推奨", f"高値から{trail_retrace_atr:.1f}ATR押し戻し（トレール）"
    elif profit > 0 and aligned <= -ADV_OPP:
        level, label, reason = "take", "🎯 利確推奨", f"利益が出ている間に根拠が反転（{basis}）"
    elif profit > 0 and (aligned < th or rsi_against or adx_v < ADX_WEAK):
        rs = []
        if aligned < th: rs.append(f"根拠が弱まった（{basis}）" if P.get("rule") == "mtf_pullback"
                                else f"シグナル弱化({'テクニカル' if P.get('judge') == 'tech' else 'スコア'}{score:+.2f}/新規基準{th}未満)")
        if rsi_against: rs.append("RSI過熱")
        if adx_v < ADX_WEAK: rs.append("ADX低下")
        level, label, reason = "watch", "🟡 利確検討", "・".join(rs)
    elif aligned >= ADV_SUPP:
        level, label, reason = "hold", "🟢 ホールド", f"入った根拠が続いている（{basis}）"
    else:
        level, label, reason = "watch", "🟡 様子見", "明確なサインなし"
    return {"level": level, "label": label, "reason": reason, "touched": touched,
            "hit_tp": bool(hit_tp), "bar_best": round(bar_best, 3) if bar_best is not None else None,
            "score": round(score, 3), "rsi": rsi_v, "adx": adx_v,
            "profit_atr": round(profit_atr, 2), "retrace_atr": round(retrace_atr, 2), "mfe": round(mfe, 3)}


def load_prev_signals():
    """前回 status.json の pairs から各通貨の signal を読む（同じシグナルの再通知＝送りすぎを防ぐ）。"""
    out = {}
    if not os.path.exists(STATUS_FILE):
        return out
    try:
        prev = read_status() or {}
        for pr in prev.get("pairs", []):
            if pr.get("symbol"):
                out[pr["symbol"]] = pr.get("signal")
    except Exception:
        pass
    return out


def load_prev_state():
    """前回 status.json の open_positions から判定レベルとMFEを読む
       （MFE/判定はstatus.jsonに保存＝positions.jsonを毎回書き換えないことで競合を防ぐ）。"""
    out = {}
    if not os.path.exists(STATUS_FILE):
        return out
    try:
        prev = read_status() or {}
        for op in prev.get("open_positions", []):
            if op.get("id"):
                out[op["id"]] = {"adv_level": op.get("adv_level"), "mfe": op.get("mfe"),
                                 "basis": op.get("basis"), "lock_r": op.get("lock_r"),
                                 "overstay": op.get("overstay"), "oversize": op.get("oversize"), "ext": op.get("ext"),
                                 "ext_tp": op.get("ext_tp"), "ext_sl": op.get("ext_sl"),
                                 "evi": op.get("evi"), "sell": op.get("sell"),
                                 "notified": op.get("notified")}
    except Exception:
        pass
    return out


def mtf_hold_state(symbol, side):
    """建てた方向から見た上位足。full=揃っている / pause=4時間足は同じ向きで1時間足も並びは同じ（一息） / broken=崩れた / na=取得できず"""
    mv = mtf_view(symbol) or {}
    if mv.get("na"):
        return "na"
    d = 1 if side == "long" else -1
    if all((mv.get(tf, 0) or 0) * d > 0 for tf in MTF_TFS):
        return "full"
    o = (mv.get("order") or {}).get("1hour", 0)
    return "pause" if (mv.get("4hour", 0) or 0) * d > 0 and o * d > 0 else "broken"


def mtf_basis(symbol, side):
    """mtf 建玉の根拠（上位足の向き）が今どうなっているか。

       full … 全部の上位足が建てた方向（入った時と同じ）
       weak … 逆向きは無いが、レンジ化した上位足がある（勢いが落ちた）
       gone … 建てた方向と逆向きの上位足がある（根拠がなくなった）"""
    mv = mtf_view(symbol)
    if not mv:
        return None
    d = 1 if side == "long" else -1
    vals = [mv.get(tf, 0) or 0 for tf in MTF_TFS]
    if any(v * d < 0 for v in vals):
        lv = "gone"
    elif all(v * d > 0 for v in vals):
        lv = "full"
    else:
        lv = "weak"
    return {"level": lv, "label": mv.get("label", "")}


# 根拠の変化の通知文。数字は 2026-10-05 の1年検証（mtf 706件）から。
BASIS_TEXT = {
    "weak": ("⚠️ 根拠が弱まった",
             "1時間足か4時間足の動きが、建てた方向から外れました（入った時は全部が建てた方向）。\n"
             "  ※一息つくだけで、また同じ向きに戻ることも多い変化です（約8割）。\n"
             "  保有か売却かは、保有カードと「💰売却」の通知で知らせます。"),
    "gone": ("⛔ 根拠がなくなった",
             "建てた方向と逆向きの上位足が出ました。入った理由（上位足の向きに乗る）は今は成り立っていません。"),
    "back": ("✅ 根拠が戻った",
             "上位足がまた全部、建てた方向に揃いました。"),
}


def basis_message(prev_level, cur, info, side, mode):
    """前回から根拠の状態が変わった時だけ通知文を返す（同じ状態では繰り返さない）。"""
    lv = cur["level"]
    if lv == "gone" and prev_level != "gone":
        key = "gone"
    elif lv == "weak" and prev_level in (None, "full"):
        key = "weak"
    elif lv == "full" and prev_level in ("weak", "gone"):
        key = "back"
    else:
        return None, None
    head, why = BASIS_TEXT[key]
    msg = (f"{head} [{mode}] {info['symbol']} ({'買い' if side == 'long' else '売り'})\n"
           f"  上位足: {cur['label']}\n  {why}\n"
           f"  建値:{info['entry']} → 現在:{info['current']} / {info['pips']:+}pips / {info['yen']:+,}円")
    return key, msg


# ===== 想定保有時間の2倍を超えた建玉をメールで知らせる =====
# 想定保有時間＝その通貨・そのモードで、利確(TP)に届くまでの中央値（アプリの「⏱想定保有」と同じ）。
# 統計の前提から外れた建玉は、手仕舞いサインに特に注意が要る。LINEには送らない（メールだけ）。
# 経過時間は市場が閉まっている時間(金曜NY17時〜日曜NY17時)を除いて数える。
HOLD_MULT = 2.0
HOLD_FILE = data_path("hold_stats.json")
HOLD_TTL_SEC = 6 * 3600
NOTIFY_OVERSTAY_TO_MAIL = True
_NY = ZoneInfo("America/New_York")


def _now_jst():
    return datetime.datetime.now(JST)


def fx_closed(dt):
    """その時刻にFX市場が閉まっているか（ニューヨーク時間で判定。夏冬時間に追従）。"""
    n = dt.astimezone(_NY)
    wd = n.weekday()
    return wd == 5 or (wd == 4 and n.hour >= 17) or (wd == 6 and n.hour < 17)


def trading_minutes(a, b, step=5):
    """a〜b のうち、市場が開いていた分数。"""
    if b <= a:
        return 0.0
    total = 0.0; t = a
    while t < b:
        nxt = min(t + datetime.timedelta(minutes=step), b)
        if not fx_closed(t):
            total += (nxt - t).total_seconds() / 60
        t = nxt
    return total


def position_opened_at(p):
    """建玉を建てた時刻。idが p+エポックms ならそれ、無ければ opened_at から。"""
    try:
        ms = int(str(p.get("id", "")).lstrip("p"))
        if ms > 10**11:
            return datetime.datetime.fromtimestamp(ms / 1000, JST)
    except (TypeError, ValueError):
        pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})", str(p.get("opened_at") or ""))
    if m:
        return datetime.datetime(*[int(x) for x in m.groups()], tzinfo=JST)
    return None


def expected_hold_min(mode, sym, stats=None, now_ts=None):
    """そのモード・通貨の、利確までの想定保有（分）。取れなければ None。
       運用中のモードは今回の統計をそのまま使い、別モードの建玉は6時間キャッシュで持つ
       （毎回その場で計算すると、5分ごとの通知が重くなる）。"""
    now_ts = now_ts if now_ts is not None else int(_now_jst().timestamp())
    if mode == MODE and stats and (stats.get(sym) or {}).get("hold_tp_min"):
        return stats[sym]["hold_tp_min"]
    cache = {}
    try:
        cache = read_json(HOLD_FILE) or {}
    except Exception:
        cache = {}
    c = ((cache.get(mode) or {}).get(sym)) or {}
    if c.get("hold_tp_min") and now_ts - int(c.get("ts") or 0) < HOLD_TTL_SEC:
        return c["hold_tp_min"]
    try:
        with use_mode(mode):
            st = compute_signal_stats(sym)
    except Exception as e:
        warn(f"想定保有時間の計算に失敗 {mode}/{sym}: {e}", tag=f"hold:{mode}:{sym}", surface=False)
        return c.get("hold_tp_min")
    val = (st or {}).get("hold_tp_min")
    if val:
        cache.setdefault(mode, {})[sym] = {"hold_tp_min": val, "n": st.get("n"), "ts": now_ts}
        try:
            write_json(HOLD_FILE, cache)
        except Exception as e:
            warn(f"想定保有時間のキャッシュ保存に失敗: {e}", tag="hold-cache", surface=False)
    return val or c.get("hold_tp_min")


def _fmt_dur(minutes):
    m = int(round(minutes))
    if m < 120:
        return f"約{m}分"
    h = m / 60
    return f"約{h:.0f}時間" if h < 48 else f"約{h / 24:.1f}日"


def overstay_message(p, info, side, mode, expected, elapsed, adv):
    return (f"⏱ 想定の{HOLD_MULT:.0f}倍を超えて保有中 [{mode}] {info['symbol']} ({'買い' if side == 'long' else '売り'})\n"
            f"  想定保有（利確まで中央値）: {_fmt_dur(expected)} ／ 経過（市場が開いていた時間）: {_fmt_dur(elapsed)}\n"
            f"  建値:{info['entry']} → 現在:{info['current']} / {info['pips']:+}pips / {info['yen']:+,}円\n"
            f"  現在の判定: {adv['label'] if adv else '—'}\n"
            f"  ※統計の前提から外れた保有です。手仕舞いのサインとOCOの水準を確認してください")


def revert_overstay(ids):
    """メールに送れなかった「2倍超」の記録を取り消す（次の回に再度判定して送る）。"""
    if not ids or not os.path.exists(STATUS_FILE):
        return
    try:
        st = read_status()
        for op in (st or {}).get("open_positions", []):
            if op.get("id") in ids:
                op["overstay"] = False
        write_status(st)
    except Exception as e:
        print(f"[WARN] 2倍超の記録を戻せませんでした: {e}", file=sys.stderr)


def lock_stop_r(rule, best_r):
    """そのルールで、今SLを置くべき位置（建値からのR）。まだ動かさない時は None。"""
    if rule == "be05":
        return 0.0 if best_r >= 0.5 else None
    if rule == "trail10":
        return round(best_r - 0.5, 2) if best_r >= 1.0 else None
    if rule == "be05_trail":
        if best_r >= 1.0:
            return round(best_r - 0.5, 2)
        return 0.0 if best_r >= 0.5 else None
    return None


def lock_message(rule, prev_lock, p, info, side, mode, mfe_price):
    """利益を守るためにSLを動かす合図。動かす位置が前回より上がる時だけ返す。
       戻り値: (新しいSL位置R, 通知文) 。通知しない時は (前回値, None)。"""
    try:
        entry = float(p["entry"]); slp = float(p.get("sl_pips") or 0)
    except (KeyError, TypeError, ValueError):
        return prev_lock, None
    if slp <= 0 or mfe_price is None:
        return prev_lock, None
    d = 1 if side == "long" else -1
    risk = slp * PIP_SIZE
    best_r = (float(mfe_price) - entry) * d / risk
    cur_r = (float(info["current"]) - entry) * d / risk
    stop_r = lock_stop_r(rule, best_r)
    if stop_r is None:
        return prev_lock, None
    if prev_lock is not None and stop_r < prev_lock + LOCK_STEP_R:
        return prev_lock, None
    if cur_r <= stop_r:
        # もうその位置より下まで戻っている。今動かすと即決済になるので送らない
        # （記録もしない＝値が戻ってくれば次の回に送る）。
        return prev_lock, None
    price = round(entry + d * stop_r * risk, 3)
    what = ("建値" if stop_r == 0 else f"建値{'+' if stop_r > 0 else ''}{stop_r:.1f}R")
    why = {"be05": "+0.5Rに届いたので、SLを建値へ。ここから戻っても損は出ません（プラスマイナスゼロで終わります）。",
           "be05_trail": ("+0.5Rに届いたので、SLを建値へ。ここから戻っても損は出ません（プラスマイナスゼロで終わります）。"
                          if best_r < 1.0 else
                          f"最高 +{best_r:.1f}R まで伸びました。SLを最高値から0.5R下へ上げると、戻っても +{stop_r:.1f}R が残ります。"),
           "trail10": f"最高 +{best_r:.1f}R まで伸びました。SLを最高値から0.5R下へ上げると、"
                      f"戻っても +{stop_r:.1f}R が残ります。"}[rule]
    msg = (f"🔒 利益を守る [{mode}] {info['symbol']} ({'買い' if side == 'long' else '売り'})\n"
           f"  {why}\n"
           f"  OCOの損切りを {price}（{what}）へ変更\n"
           f"  建値:{info['entry']} → 現在:{info['current']} / {info['pips']:+}pips / {info['yen']:+,}円\n"
           f"  ※このモードでは1年検証で、TP/SLまで放置するより前半・後半とも成績が良かった降り方です")
    return stop_r, msg


def tp_ext_message(prev_stage, p, info, side, mode, mfe_price, lock_r=None):
    """TPの手前で伸ばす合図。段階が進む時だけ通知文を返す。
       戻り値: (段階 0/1/2, 通知文 or None, {"tp":新TP価格, "sl":逆指値価格, "lock_r":逆指値の位置R})"""
    stage = int(prev_stage or 0)
    try:
        entry = float(p["entry"]); slp = float(p.get("sl_pips") or 0)
    except (KeyError, TypeError, ValueError):
        return stage, None, {}
    tp0, _ = _tp_sl_prices(p)
    if slp <= 0 or mfe_price is None or tp0 is None or mode not in TP_EXT_MODES:
        return stage, None, {}
    d = 1 if side == "long" else -1
    risk = slp * PIP_SIZE
    tsr = (tp0 - entry) * d / risk
    if tsr <= 0:
        return stage, None, {}
    best_r = (float(mfe_price) - entry) * d / risk
    cur_r = (float(info["current"]) - entry) * d / risk
    px = lambda r: round(entry + d * r * risk, 3)
    new_tp = px(tsr + TP_EXT_NEW_TP_R)
    sideJ = "買い" if side == "long" else "売り"
    head = f"🚀 TPを伸ばす [{mode}] {info['symbol']} ({sideJ})\n"
    tail = (f"  建値:{info['entry']} → 現在:{info['current']} / {info['pips']:+}pips / {info['yen']:+,}円\n"
            f"  ※5年検証で、TP/SLまで放置・今の降り方だけ、のどちらより前半・後半とも成績が良かった持ち方です")
    if stage == 0:
        # 回の合間に元のTPを越えていたら、OCOが約定しているはず。伸ばす合図は出さない
        if best_r < TP_EXT_TRIGGER_LIVE * tsr or best_r >= tsr:
            return 0, None, {}
        stop_r = max(tsr * 0.5, lock_r if lock_r is not None else -1.0)
        if cur_r <= stop_r:
            return 0, None, {}
        msg = (head + f"  TPまで{best_r / tsr * 100:.0f}%まで来ました。届いても終わりにせず、伸びた分を取りにいきます。\n"
               f"  ① 指値TPを {tp0:.3f} → {new_tp}（+{tsr + TP_EXT_NEW_TP_R:.1f}R）へ\n"
               f"  ② 逆指値SLを {px(stop_r)}（建値+{stop_r:.1f}R）へ。ここから戻っても利益が残ります\n"
               f"  元のTP {tp0:.3f} を越えたら、逆指値をもう一段上げる通知を送ります\n" + tail)
        return 1, msg, {"tp": new_tp, "sl": px(stop_r), "lock_r": round(stop_r, 2)}
    if stage == 1:
        keep = {"tp": new_tp}
        if best_r < tsr:
            return 1, None, keep
        stop_r = max(tsr - TP_EXT_BUF_R, lock_r if lock_r is not None else -1.0)
        if cur_r <= stop_r:
            return 1, None, keep
        msg = (head + f"  元のTP {tp0:.3f} を越えました。\n"
               f"  逆指値SLを {px(stop_r)}（建値+{stop_r:.1f}R・元のTPの少し下）へ上げてください。指値TPは {new_tp} のまま\n" + tail)
        return 2, msg, {"tp": new_tp, "sl": px(stop_r), "lock_r": round(stop_r, 2)}
    return stage, None, {"tp": new_tp}


# ===== 上位足フォローの「🟡利確検討」を、保有か売却かの指示にする（2026-12-22） =====
# 23年・15,190回の検証（backtest.json の mtf_exit_study）で、結果を見る前に決めた手順で決めた:
#   根拠A（80点以上）… 🟡でも持つ（1回平均 +0.070R。🟡で売ると +0.054R）
#   それ以外        … 🟡で売る（B: +0.028R / C: -0.001R。持つと B: +0.022R / C: -0.042R）
# 検証は確定した15分足の終値で判定しているので、本番も確定した足で決める（途中の値で点いたり消えたりさせない）。
# 一度「売却」を出したら戻さない（検証も最初の🟡で売った結果のため）。
def watch_confirmed(p, side):
    """最後に確定した15分足（建てた後の足）で、含み益があり🟡の条件を満たすか。"""
    import evidence
    with use_mode("mtf"):
        ts, oh = evidence.bars(sys.modules[__name__], p["symbol"])
        if len(oh) < 60 or ts[-1] < (pos_opened_ms(p) or 0) - 600000:
            return False
        d = 1 if side == "long" else -1
        if (oh[-1][2] - float(p["entry"])) * d <= 0:
            return False
        sc = score_pair(p["symbol"], oh[-400:])
        if not sc:
            return False
        rv = sc.get("rsi", 50)
        return bool(hold_alignment(p["symbol"], sc, d) < P["th"] or (rv >= 70 if d > 0 else rv <= 30)
                    or (sc.get("adx") or 0) < ADX_WEAK)


def position_grade(p, side, prev):
    """建てた時の根拠の評価(A/B/C)。登録した時の値 → 前回までに覚えた値 → 建てて1時間以内なら今の値。"""
    g = (p.get("entry_evi") or {}).get("g") or prev.get("evi")
    if g in ("A", "B", "C"):
        return g
    at = pos_opened_ms(p)
    if at and datetime.datetime.now(JST).timestamp() * 1000 - at < 3600000:
        return (evidence_of(p["symbol"], "mtf", side) or {}).get("g")
    return None


def decide_watch(adv, p, info, side, prev):
    """🟡利確検討・🟡様子見を、保有/売却のどちらかに決める。指標の発表前・スプレッド拡大・🎯・🛑はそのまま。"""
    g = adv["evi"] = position_grade(p, side, prev)
    adv["sell"] = bool(prev.get("sell"))
    if adv["level"] in ("take", "cut"):
        return
    watch = "利確検討" in adv["label"] and "重要指標" not in adv["reason"]
    if g != "A" and watch and not adv["sell"]:
        adv["sell"] = watch_confirmed(p, side)
        if not adv["sell"]:
            adv.update(label="🟢 保有", level="hold", reason=f"売却の合図はまだです（15分足の確定で判定）。{adv['reason']}")
            return
    if adv["sell"]:
        if "利確検討" in adv["label"] or adv["level"] == "hold" or "様子見" in adv["label"]:
            adv.update(level="take", label="💰 売却", reason="根拠が弱まりました。23年の検証では、ここで売る方が持ち続けるより"
                       "損が少なく、成績も同じか少し上でした" + (f"（{adv['reason']}）" if watch else "（合図は出済み）"))
    elif watch:
        adv.update(level="hold", label="🟢 保有", reason=f"根拠が強い取引（80点以上）は、一息ついても持つ方が23年の成績が良いです。"
                   f"OCOのまま持ってください（{adv['reason']}）")
    elif "様子見" in adv["label"]:
        adv.update(level="hold", label="🟢 保有", reason="売却の合図はまだです。OCOのまま持ってください")


# ===== 同じ建玉への同じ通知を繰り返さない（2026-12-27） =====
# 判定は「前回と段階(level)が変わったら送る」だった。含み損益が0付近を行き来すると
# 🟡利確検討 ⇄ 🟢ホールド が5分ごとに入れ替わり、12/23 の AUD/JPY には「シグナル弱化」が10通届いた。
# 12/24 の USD/JPY も、SL到達後に価格がSL前後を行き来して「🛑損切り推奨（SL到達）」が4通届いた。
# そこで、建玉ごとに「何を送ったか」を status.json に残し、
#   ・TP/SLの到達・接触（take/cut の到達系）… 1つの建玉につき1回だけ
#   ・早めの🎯/🛑（到達ではない合図）……… 同じ合図は1回だけ（理由が違えば送る）
#   ・🟡利確検討（重要指標の前を除く）……… 前回から NOTIFY_WATCH_GAP_MIN 分たつまで送らない
#   ・🟡利確検討（まもなく重要指標）………… 指標ごとに1回
# とする。画面の表示（status.json の adv_*）は今までどおり毎回更新する。
NOTIFY_WATCH_GAP_MIN = 240


def notify_key(adv):
    """送った通知を覚えるための鍵。同じ鍵の通知は notify_due の決まりで間引く。"""
    lv, label, reason = adv.get("level"), adv.get("label") or "", adv.get("reason") or ""
    if lv in ("take", "cut"):
        if adv.get("touched") or adv.get("hit_tp") or "到達" in reason or "接触" in reason:
            return f"{lv}:hit"
        return f"{lv}:{reason[:24]}"
    if "利確検討" in label:
        if "重要指標" in reason:
            return "watch:news:" + reason.split("/")[0][:40]
        return "watch"
    return None


def notify_due(key, notified, now_ms):
    """鍵 key の通知を今送ってよいか。notified は {鍵: 送った時刻(ms)}。"""
    if not key:
        return True
    last = (notified or {}).get(key)
    if last is None:
        return True
    if key == "watch":
        return now_ms - last >= NOTIFY_WATCH_GAP_MIN * 60_000
    return False


def check_positions(data, ticker, prev_state=None, stats=None, market_open=True):
    """保有ポジションを評価して通知メッセージと判定マップを返す。
       戻り値は (mail_msgs, line_msgs, advice_map, pos_events)。
       メール: 利確/損切り(take/cut) ＋『利確検討』(watch) を、判定が変わった時に送る（取りこぼし防止）。
       LINE : 最重要の take/cut だけに絞る（無料枠の節約）。『様子見(明確なサインなし)』は通知しない。
       MFE/判定はstatus.json側に保存するため、ここではpositions.jsonを書き換えない。"""
    prev_state = prev_state or {}
    mail_msgs, line_msgs = [], []
    pos_events = []          # 実際に通知した内容（メール件名の組み立て用）
    advice_map = {}
    for p in data.get("positions", []):
        if p.get("status", "open") != "open" or p.get("symbol") not in ticker:
            continue
        if p.get("strategy") == "gotobi":
            # 五十日の建玉は、OCO（TP・SL）と 9:55 の時間決済だけで降りる（検証どおり）。
            # ほかのモードの物差しで「利益を守る」「TPを伸ばす」を出すと、確かめていない別のやり方になる
            continue
        info = position_pl(p, ticker); side = info["side"]
        prev = prev_state.get(p.get("id"), {})
        # 建てたときのモードの物差しで見る。混在運用でここを取り違えると、
        # スイング建玉が15分足のATRで測られて早々に利確推奨になる。
        # TPを伸ばした後は、伸ばした先をTPとして見る（元のTPを越えても「TP到達」にしない）
        p_eval = dict(p, tp=prev["ext_tp"]) if (prev.get("ext") and prev.get("ext_tp") is not None) else p
        with use_mode(pos_mode(p)) as pmode:
            sc = score_pair(p["symbol"])
            adv = position_advice(p_eval, ticker, sc, prev.get("mfe"))
        if adv:
            adv["mode"] = pmode
            if pmode == "mtf" and _EVI_TAB:
                try:
                    decide_watch(adv, p, info, side, prev)
                except Exception as e:
                    warn(f"保有/売却の判定に失敗 {p.get('symbol')}: {e}", tag="watch", surface=False)
        plog(f"[INFO] {info['symbol']} {side} 建値{info['entry']} 現在{info['current']} "
              f"{info['pips']:+}pips {info['yen']:+,}円" + (f" [{adv['label']} {adv['reason']}]" if adv else ""))
        if adv and adv.get("mode") == "mtf":
            try:
                cur = mtf_basis(p["symbol"], side)
            except Exception as e:
                warn(f"根拠の判定に失敗 {p.get('symbol')}: {e}", tag="basis", surface=False)
                cur = None
            if cur:
                adv["basis"] = cur["level"]; adv["basis_label"] = cur["label"]
                key, msg = basis_message(prev.get("basis"), cur, info, side, "mtf")
                if msg:
                    mail_msgs.append(msg)
                    # 一息ついた・戻った は迷いのもとなのでメールだけ（降りる時は「💰売却」を送る）。逆向きになった時はLINEへ
                    if key == "gone" or not _EVI_TAB:
                        line_msgs.append(("basis", msg))
                    pos_events.append(("basis_" + key, info["symbol"]))
        # 1つの建玉で合計リスクの上限を超えていたら、登録された直後に1回だけ知らせる（LINEとメール）
        if adv:
            adv["oversize"] = bool(prev.get("oversize"))
            if not adv["oversize"]:
                try:
                    om = oversize_message(p, info, side, adv.get("mode") or pos_mode(p), account_jpy())
                except Exception as e:
                    warn(f"ロットの判定に失敗 {p.get('symbol')}: {e}", tag="oversize", surface=False)
                    om = None
                if om:
                    adv["oversize"] = True
                    mail_msgs.append(om)
                    line_msgs.append(("exit", om))
                    pos_events.append(("oversize", info["symbol"]))
        # 想定保有時間の2倍超（メールだけ・1建玉につき1回）
        if adv:
            adv["overstay"] = bool(prev.get("overstay"))
            if not adv["overstay"] and market_open:
                try:
                    opened = position_opened_at(p)
                    exp = expected_hold_min(adv.get("mode") or pos_mode(p), p["symbol"], stats) if opened else None
                    if opened and exp:
                        el = trading_minutes(opened, _now_jst())
                        if el > HOLD_MULT * exp:
                            adv["overstay"] = True
                            if NOTIFY_OVERSTAY_TO_MAIL:
                                mail_msgs.append(overstay_message(p, info, side, adv.get("mode") or pos_mode(p),
                                                                  exp, el, adv))
                                pos_events.append(("overstay", info["symbol"]))
                except Exception as e:
                    warn(f"保有時間の判定に失敗 {p.get('symbol')}: {e}", tag="overstay", surface=False)
        rule = EXIT_RULE.get(adv.get("mode")) if adv else None
        if adv and rule in ("be05", "trail10", "be05_trail"):
            new_lock, msg = lock_message(rule, prev.get("lock_r"), p, info, side,
                                         adv.get("mode"), adv.get("mfe"))
            adv["lock_r"] = new_lock
            if msg:
                mail_msgs.append(msg)
                line_msgs.append(("exit", msg))
                pos_events.append(("lock", info["symbol"]))
        if adv and market_open and not adv.get("sell"):
            try:
                # 5分ごとの確認の合間に元のTPへ触れていたら、OCOは約定しているはず（2026-12-02 GBP/JPY:
                # 15:20 は約8割、15:25 には高値がTPに触れて約定済みなのに「93%」で伸ばす合図を出した）。
                # 伸び具合は現在値だけでなく、直近の足の高値（売りは安値）も含めて測る。
                best_px = adv.get("mfe")
                bb = adv.get("bar_best")
                if bb is not None and best_px is not None:
                    best_px = max(best_px, bb) if side == "long" else min(best_px, bb)
                if adv.get("hit_tp") and not prev.get("ext"):
                    stage, emsg, ext = 0, None, {}
                else:
                    stage, emsg, ext = tp_ext_message(prev.get("ext"), p, info, side, adv.get("mode"),
                                                      best_px, adv.get("lock_r", prev.get("lock_r")))
            except Exception as e:
                warn(f"TP延長の判定に失敗 {p.get('symbol')}: {e}", tag="tp-ext", surface=False)
                stage, emsg, ext = prev.get("ext") or 0, None, {}
            adv["ext"] = stage or None
            adv["ext_tp"] = ext.get("tp", prev.get("ext_tp"))
            adv["ext_sl"] = ext.get("sl", prev.get("ext_sl"))
            if ext.get("lock_r") is not None:
                # 次の🔒（トレール）は、ここで上げた位置からさらに上がる時だけ出す
                adv["lock_r"] = max(ext["lock_r"], adv.get("lock_r") if adv.get("lock_r") is not None else -1.0)
            if emsg:
                mail_msgs.append(emsg)
                if NOTIFY_TP_EXT_TO_LINE:
                    line_msgs.append(("exit", emsg))
                pos_events.append(("ext", info["symbol"]))
        elif adv:
            adv["ext"], adv["ext_tp"], adv["ext_sl"] = prev.get("ext"), prev.get("ext_tp"), prev.get("ext_sl")
        if adv:
            adv["symbol"] = info["symbol"]
            advice_map[p.get("id")] = adv
            prev_level = prev.get("adv_level")
            changed = prev_level != adv["level"]
            # 「利確検討(watch)」のうち“利確検討”ラベルだけ拾う（“様子見/明確なサインなし”は除外＝ノイズ抑制）
            is_watch_actionable = adv["level"] == "watch" and "利確検討" in adv["label"]
            notified = dict(prev.get("notified") or {})
            adv["notified"] = notified
            nkey = notify_key(adv) if (adv["level"] in ("take", "cut") or is_watch_actionable) else None
            now_ms = int(_now_jst().timestamp() * 1000)
            if changed and nkey and not notify_due(nkey, notified, now_ms):
                plog(f"[INFO] {info['symbol']} 同じ通知を送り済みのため省略: {adv['label']} {adv['reason']}")
                changed = False
            if changed and nkey:
                notified[nkey] = now_ms
            if changed and (adv["level"] in ("take", "cut") or is_watch_actionable):
                mtag = f"[{adv.get('mode', MODE)}] "
                body = (f"{adv['label']} {mtag}{info['symbol']} ({'買い' if side=='long' else '売り'})\n"
                        f"  {adv['reason']}\n"
                        f"  建値:{info['entry']} → 現在:{info['current']} / {info['pips']:+}pips / {info['yen']:+,}円")
                if adv.get("touched"):
                    # 現在値では届いていない。OCOを入れてあるなら約定済みのはずなので、
                    # 「決済してください」ではなく「約定したか確認してください」が正しい。
                    tail = ("\n  ※現在値では届いていません。GMOでOCOが約定済みかを先に確認し、"
                            "約定していればアプリに結果を登録してください")
                else:
                    tail = ("\n  ※GMOで決済後、アプリに実際の結果を登録してください"
                            if adv["level"] in ("take", "cut") else "")
                # メールには全部（利確/損切り/利確検討）
                mail_msgs.append(body + tail)
                pos_events.append(("touch" if adv.get("touched") else adv["level"],
                                   info["symbol"]))
                # LINEには最重要(take/cut)だけ
                if adv["level"] in ("take", "cut"):
                    # TP/SLの到達はOCOで済んでいるので送らない。早めに降りる合図(mtf)だけ別枠で送る。
                    kind = "exit" if (rule == "advice" and not adv.get("touched")) else "pos"
                    line_msgs.append((kind, body + tail))
    return mail_msgs, line_msgs, advice_map, pos_events


# ===== 介入警戒（円の一斉高に注意） =====
# 2026-12-02 22:10〜22:15、ドル円が4か月ぶりの161円台で介入が警戒される中、円が全通貨に対して一斉に
# 買われ、AUD/JPY の買いが損切りまで一気に届いた。こうした場面を「介入警戒ゾーン」として知らせる。
#   ゾーン: 前日のドル円終値が、その前120営業日（約半年）の最高値から1%以内
#   （2022年9・10月、2024年4・5・7月の実際の介入は、どれもこの条件の中で起きている）
# 注意の表示だけで、合図は止めない。5年検証の結果（介入警戒ゾーンの中と外の比較）は backtest.json の intervention。
INTV_LOOKBACK_D = 120
INTV_GAP = 0.01
INTV_KNOWN = ("2022-09-22", "2022-10-21", "2022-10-24", "2024-04-29", "2024-05-01", "2024-07-11", "2024-07-12")


def intervention_zone_by_day(daily):
    """daily: 時刻順の [(日付文字列, 高値, 終値)]。戻り値: {日付: (ゾーンか, 前日終値, 半年高値)}。
       その日の判定には前日までの足だけを使う（その日の値動きは見ない）。"""
    out = {}
    for i in range(1, len(daily)):
        prev = daily[max(0, i - 1 - INTV_LOOKBACK_D):i - 1]
        if len(prev) < 20:
            continue
        hi = max(h for _, h, _ in prev)
        c = daily[i - 1][2]
        out[daily[i][0]] = (c >= hi * (1 - INTV_GAP), c, hi)
    return out


# 2026-12-02 の5年検証の結果: 出さない（先に決めた条件を満たさなかった）。
#   円の一斉高（4通貨すべて1時間で0.5%以上下落）はゾーン内 11回/9,901時間、外 33回/20,818時間で、
#   ゾーン内の方がむしろ少ない（0.7倍）。円クロスの買いの成績もゾーン内で悪くない
#   （mtf +0.023R vs 外 +0.032R、swing +0.118R vs 外 -0.020R）。
#   大きな円高（日銀の政策変更・選挙など）はゾーンの外でも同じように起きている。
#   ゾーンで注意を出すと、根拠の無い注意になるので止めておく（コードは再検証のために残す）。
INTV_SHOW = False
_INTV = None              # この回の判定（build_status で1回だけ取る）


def intervention_evidence():
    """5年検証の要約（通知と画面の一言に使う）。無ければ None。"""
    try:
        with open(BT_FILE, encoding="utf-8") as f:
            r = ((json.load(f).get("intervention") or {}).get("jpy")) or {}
        if not r.get("events"):
            return None
        return {"ratio": r.get("ratio"), "in": r["events"].get("in"), "out": r["events"].get("out"),
                "show": r.get("show_caution")}
    except Exception:
        return None


def intervention_line(sig):
    """円売り（円クロスの買い）の合図に添える注意。ゾーン外・売りの合図には付けない。"""
    z = _INTV
    if not (INTV_SHOW and z and z.get("on") and sig == "買い"):
        return ""
    ev = intervention_evidence()
    tail = (f"5年では、この状態の時に円の一斉高が約{ev['ratio']:g}倍起きやすかった。" if ev and ev.get("ratio") else "")
    return (f"\n  ⚠️介入警戒: ドル円が半年の高値圏（{z['usd']}／高値{z['high']}）。{tail}"
            f"円が一斉に買われると、この買いは損切りまで一気に届きやすい。ロットは上限内で控えめに")


def intervention_status():
    """今が介入警戒ゾーンか（画面と通知に出す）。ドル円の日足から判定。取れなければ None。"""
    try:
        now = datetime.datetime.now(JST)
        rows = {}
        for y in (now.year - 1, now.year):
            rows.update(klines_day("USD_JPY", str(y), "1day") or {})
        ts = sorted(rows)
        if len(ts) < 30:
            return None
        today = now.strftime("%Y-%m-%d")
        daily = [(datetime.datetime.fromtimestamp(t / 1000, JST).strftime("%Y-%m-%d"), rows[t][0], rows[t][2]) for t in ts]
        daily = [d for d in daily if d[0] < today]          # 確定した日だけ
        prev = daily[-INTV_LOOKBACK_D:]
        if len(prev) < 20:
            return None
        hi = max(h for _, h, _ in prev)
        cur = (get_ohlc("USD_JPY") or [[None, None, daily[-1][2]]])[-1][2]
        on = cur is not None and cur >= hi * (1 - INTV_GAP)
        return {"on": bool(on), "usd": round(cur, 3) if cur else None, "high": round(hi, 3),
                "gap_pct": round((hi - cur) / hi * 100, 2) if cur else None}
    except Exception as e:
        warn(f"介入警戒の判定に失敗: {e}", tag="intervention", surface=False)
        return None


def account_jpy():
    """資金（円）。環境変数 ACCOUNT_JPY が無ければ、アプリで入れた資金（data/account.json）を使う。
       以前は環境変数しか見ておらず未設定のため0＝合計リスクの上限が一度も働いていなかった
       （2026-12-02 AUD/JPY: 資金91,462円の8%にあたる7,314円の損切りを、上限5%のまま通していた）。"""
    if ACCOUNT_JPY > 0:
        return ACCOUNT_JPY
    try:
        d = read_json(data_path("account.json")) or {}
        return max(0.0, float(d.get("equity") or 0))
    except Exception:
        return 0.0


def position_risk_yen(p):
    try:
        return float(p.get("sl_pips") or 0) * PIP_SIZE * float(p.get("lot", DEFAULT_LOT))
    except (TypeError, ValueError):
        return 0.0


def oversize_message(p, info, side, mode, equity):
    """1つの建玉だけで合計リスクの上限（資金×RISK_CAP_PCT%）を超えていたら、ロットを減らす目安を返す。"""
    cap = equity * RISK_CAP_PCT / 100 if equity > 0 else 0
    risk = position_risk_yen(p)
    if not cap or risk <= cap:
        return None
    try:
        slp = float(p.get("sl_pips") or 0)
    except (TypeError, ValueError):
        return None
    lot_ok = int(cap / (slp * PIP_SIZE) // 1000 * 1000) if slp > 0 else 0
    return (f"⚠️ ロットが大きすぎます [{mode}] {info['symbol']} ({'買い' if side == 'long' else '売り'})\n"
            f"  損切りに届くと -{risk:,.0f}円（資金{equity:,.0f}円の{risk / equity * 100:.1f}%）。"
            f"上限は資金の{RISK_CAP_PCT:g}%＝{cap:,.0f}円です。\n"
            f"  同じSL幅（{slp:g}pips）なら目安は {lot_ok:,}通貨まで（今 {float(p.get('lot', DEFAULT_LOT)):,.0f}通貨）。"
            f"一部を決済して減らすか、次からロットを下げてください。\n"
            f"  ※相場全体が急に動く時（円の一斉高など）は、どの手法でも損切りまで一気に届きます。1回の損失を小さく保つのが一番の備えです")


# ===== 証拠金維持率（GMOの追証・ロスカットの物差し） =====
# 維持率 =（資金 + 評価損益）÷ 必要証拠金（数量 × 値段 ÷ 25）。GMOは100%未満でNYクローズ時に追証、50%でロスカット。
# 2026-12-12 GBP/JPY 11,000通貨（25倍の上限を少し超えた数）を夜またぎで持ち、少しの逆行で追証になった。
# 「1回の損が資金の5%以内」だけ見ていて、維持率は誰も見ていなかった。
# ロットと証拠金の決まりは data/risk_rules.json が正本（画面の index.html も同じファイルを読む）。
# 2026-12-12 の追証（25倍いっぱい・維持率98.7%）を受けて、「最大」は実効レバレッジ eff_lev_cap 倍までに下げた
RISK_RULES_DEFAULT = {"leverage": 25, "eff_lev_cap": 15, "margin_warn_pct": 150, "margin_alert_pct": 120,
                      "gotobi_risk_pct": 2, "risk_choices": [1, 2, 3, 5], "lot_step": 1000,
                      "yen_cap_pct": 3, "yen_cap_choices": [2, 3, 5]}


def load_risk_rules():
    try:
        d = read_json(data_path("risk_rules.json")) or {}
    except Exception:
        d = {}
    return {k: d.get(k, v) for k, v in RISK_RULES_DEFAULT.items()}


RISK_RULES = load_risk_rules()
LEVERAGE = RISK_RULES["leverage"]
MARGIN_SAFE_PCT = RISK_RULES["margin_warn_pct"]    # 画面で警告する線
MARGIN_ALERT_PCT = RISK_RULES["margin_alert_pct"]  # LINE・メールで知らせる線（金曜の夜〜週末は MARGIN_SAFE_PCT で知らせる）


def lot_cap(stop_pips, risk_pct, equity, price, used_need_yen=0.0, value_yen=None, rules=None):
    """新しく建てられる数量の唯一の計算（画面の lotCap() と同じ式。テストで一致を確かめる）。
       by_risk: 損切りにかかった時の損 ≦ 資金×risk_pct%
       by_lev : 全建玉の名目（今の建玉＋新しい分）≦ (資金＋含み損益)×実効レバレッジの上限
       used_need_yen は今の建玉の必要証拠金（名目÷25倍）、value_yen は資金＋含み損益（無ければ資金）。"""
    R = rules or RISK_RULES
    step = R["lot_step"]
    if not equity or not price or equity <= 0 or price <= 0:
        return {"units": 0, "by_risk": 0, "by_lev": 0}
    value = equity if value_yen is None else value_yen
    room = value * R["eff_lev_cap"] - (used_need_yen or 0.0) * R["leverage"]
    by_lev = max(0, int(room / price // step * step))
    by_risk = by_lev if not stop_pips or stop_pips <= 0 else \
        max(0, int(equity * risk_pct / 100 / (stop_pips * PIP_SIZE) // step * step))
    return {"units": min(by_risk, by_lev), "by_risk": by_risk, "by_lev": by_lev}


# ===== 円の偏り（同じ向きの建玉の合計リスク） =====
# 4ペアはすべて対円。買いは4つとも「円売り」、売りは4つとも「円買い」で、直近2年(2024-12〜2026-12)の相関は平均0.69、
# 4つ持っても分散は実質1.3個ぶん。円高が最もきつい日（下位5%・26日）の92%で4つとも同時に下げた。
# そこで QuantConnect LEAN の MaximumSectorExposureRiskManagementModel（業種ごとに保有＋新規を合計し、上限を超えたら数量を縮める）
# の「業種」を「円の向き」に置き換えて使う。危ない日に一緒に負けるので、相関で割り引かず損切り額をそのまま足す。
YEN_SIDE = {"long": "円売り", "short": "円買い"}
_HELD_RISK = {"long": 0.0, "short": 0.0}       # この回の保有中のリスク（五十日の建玉を除く。五十日のロットを出すのに使う）


def side_risk_yen(data, skip_gotobi=False):
    """保有中の損切り額（円）を向きごとに合計する。{"long": 円売り, "short": 円買い}"""
    out = {"long": 0.0, "short": 0.0}
    for p in (data or {}).get("positions", []):
        if p.get("status", "open") != "open" or (skip_gotobi and p.get("strategy") == "gotobi"):
            continue
        out["short" if p.get("side") == "short" else "long"] += max(0.0, position_risk_yen(p))
    out["long"] += float(_CARRY.get("risk") or 0)        # Carry Navi の円ペアも円売り（同じ財布）
    return out


def bias_room(equity, held_same, held_all, cap_pct, total_pct):
    """新しい建玉の損切り額に使ってよい残り（円）。保有が無ければ None＝この制限はかけない（画面の biasRoom() と同じ式）。"""
    if not equity or equity <= 0 or held_all <= 0:
        return None
    room = equity * total_pct / 100 - held_all
    if held_same > 0:
        room = min(room, equity * cap_pct / 100 - held_same)
    return max(0.0, room)


def fit_units(units, stop_pips, room_yen, step=1000):
    """損切り額が room_yen に収まるまで数量を減らす（LEAN と同じく、超えた分だけ縮める）。画面の fitUnits() と同じ式。"""
    if room_yen is None or not stop_pips or stop_pips <= 0:
        return units
    return min(units, max(0, int(room_yen / (stop_pips * PIP_SIZE) // step * step)))


def _account_num(key):
    try:
        return float((read_json(data_path("account.json")) or {}).get(key) or 0)
    except Exception:
        return 0.0


def yen_cap_pct():
    """同じ向きの合計リスクの上限（資金の%）。画面で選んだ値（data/account.json）が無ければ risk_rules の既定。"""
    v = _account_num("yen_cap_pct")
    return v if v in [float(x) for x in RISK_RULES["yen_cap_choices"]] else float(RISK_RULES["yen_cap_pct"])


def entry_risk_pct():
    """ふだんの1回のリスク（資金の%）。画面の「リスク」の値。まだ届いていなければ画面の既定と同じ1%。"""
    v = _account_num("risk_pct")
    return v if 0 < v <= 10 else 1.0


def yen_bias(side, sl_pips, price=None, held=None, equity=None, risk_pct=None):
    """この向きに新しく建てる時の偏りの判定。保有が無い・資金が無い時は None。
       {name, held, cap, room, units(調整後), alone(調整前), full(1,000通貨も入らない), by}"""
    held = _HELD_RISK if held is None else held
    eq = account_jpy() if equity is None else equity
    cap_pct = yen_cap_pct(); same, total = held[side], held["long"] + held["short"]
    room = bias_room(eq, same, total, cap_pct, RISK_CAP_PCT)
    if room is None:
        return None
    need, value = (_MARGIN["need_yen"], _MARGIN["value_yen"]) if _MARGIN else (_CARRY["need"], eq + _CARRY["pnl"])
    alone = lot_cap(sl_pips, risk_pct or entry_risk_pct(), eq, price, used_need_yen=need, value_yen=value)["units"] if price else 0
    by_same = same > 0 and eq * cap_pct / 100 - same <= eq * RISK_CAP_PCT / 100 - total
    return {"name": YEN_SIDE[side], "held": round(same if by_same else total), "cap": round(eq * (cap_pct if by_same else RISK_CAP_PCT) / 100),
            "cap_pct": cap_pct if by_same else RISK_CAP_PCT, "by": "side" if by_same else "total", "room": round(room),
            "units": fit_units(alone, sl_pips, room, RISK_RULES["lot_step"]), "alone": alone,
            "full": fit_units(RISK_RULES["lot_step"], sl_pips, room, RISK_RULES["lot_step"]) <= 0}


def bias_label(b):
    return b["name"] + "の合計リスク" if b["by"] == "side" else "全部の建玉の合計リスク"


def bias_skip_reason(b):
    return f"{bias_label(b)}が上限のため見送り（保有中{b['held']:,}円／上限{b['cap']:,}円）"


def bias_text(b):
    """エントリーの合図に添える1行。保有が無ければ空。"""
    if not b:
        return ""
    lot = (f"ロットは{b['units']:,}通貨まで（単独なら{b['alone']:,}通貨）" if 0 < b["units"] < b["alone"]
           else f"ロットの目安 {b['units']:,}通貨" if b["units"] else "証拠金の空きが無いため見送り")
    return (f"\n  ⚖️{bias_label(b)}: 保有中{b['held']:,}円＋新規を、資金の{b['cap_pct']:g}%＝{b['cap']:,}円以内に → {lot}")


def gotobi_risk_pct():
    """五十日の1回のリスク（資金の%）。画面で選んだ値（data/account.json）が無ければ risk_rules の既定。"""
    try:
        v = float((read_json(data_path("account.json")) or {}).get("gotobi_risk_pct") or 0)
    except Exception:
        v = 0
    return v if v in [float(x) for x in RISK_RULES["risk_choices"]] else float(RISK_RULES["gotobi_risk_pct"])
MARGIN_SENT_FILE = data_path("margin_alert.json")


CARRY_RAW = "https://raw.githubusercontent.com/kohei-omura/Carry-Navi/main/"
_CARRY = {"need": 0.0, "pnl": 0.0, "n": 0}     # この回の Carry Navi の必要証拠金・含み損益（資金は2つのアプリで1つの財布）


def _carry_json(name):
    """Carry Navi のファイルを読む（非公開の場所にあればそちら）。読めなければ None（FXの処理は止めない）。"""
    if PRIVATE_STATE == "ok" and name in PRIVATE_FILES and os.path.exists(data_path(name)):
        return read_json(data_path(name))
    try:
        r = requests.get(CARRY_RAW + name, timeout=8)
        return r.json() if r.status_code == 200 else None
    except Exception as e:
        print(f"[INFO] Carry Naviの{name}を読めません（0件として続行）: {e}")
        return None


def carry_margin(pos, status):
    """Carry Navi の建玉の必要証拠金と含み損益（円）。画面の pool() と同じ数え方（lot は1万通貨、qjpy で円に直す）。"""
    out = {"need": 0.0, "pnl": 0.0, "n": 0}
    px = {x.get("symbol"): x for x in ((status or {}).get("pairs") or []) if isinstance(x, dict)}
    for q in ((pos or {}).get("positions") or []):
        try:
            u, entry, c = float(q.get("lot") or 0) * 10000, float(q.get("entry") or 0), px.get(q.get("sym")) or {}
            now = float(c.get("bid") if c.get("bid") is not None else (c.get("price") or entry))
            jpy = float(c.get("qjpy") or 1)
        except (AttributeError, TypeError, ValueError):
            continue
        if not u or not now:
            continue
        out["n"] += 1
        out["need"] += u * now * jpy / LEVERAGE
        out["pnl"] += (now - entry) * u * jpy
    return out


def carry_risk(pos):
    """Carry Navi の円ペア（買いだけ）の損切り額の合計（円）。損切り価格が無い建玉は数えられない（画面の carryRisk() と同じ式）。"""
    yen = 0.0
    for q in ((pos or {}).get("positions") or []):
        try:
            u, e, s = float(q.get("lot") or 0) * 10000, float(q.get("entry") or 0), float(q.get("sl") or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        if str(q.get("sym") or "").endswith("_JPY") and u > 0 and e > 0 and s > 0:
            yen += max(0.0, e - s) * u
    return yen


def load_carry():
    pos = _carry_json("carry_positions.json")
    if not ((pos or {}).get("positions") or []):
        return carry_margin(None, None)
    return dict(carry_margin(pos, _carry_json("carry_status.json")), risk=carry_risk(pos))


def margin_status(data, ticker, equity=None):
    """保有中の建玉の証拠金維持率。建玉が無い・資金が分からない時は None。
       五十日の建玉は 9:55 に決済する（NYクローズをまたがない）ので、知らせる判定とは別に印を付ける。"""
    eq = account_jpy() if equity is None else equity
    need = pnl = 0.0
    rows = []
    for p in data.get("positions", []):
        if p.get("status", "open") != "open" or p.get("symbol") not in (ticker or {}):
            continue
        q = ticker[p["symbol"]]
        try:
            mid = (float(q["bid"]) + float(q["ask"])) / 2
            lot = float(p.get("lot", DEFAULT_LOT))
        except (KeyError, TypeError, ValueError):
            continue
        need += lot * mid / LEVERAGE
        try:
            pnl += float(position_pl(p, ticker)["yen"])
        except Exception:
            pass
        rows.append({"id": p.get("id"), "symbol": p["symbol"], "lot": lot, "side": p.get("side", "long"),
                     "entry": p.get("entry"),
                     "gotobi": p.get("strategy") == "gotobi"})
    if not rows or not eq or need <= 0:
        return None
    fx_need = need
    need += _CARRY["need"]; pnl += _CARRY["pnl"]
    pct = (eq + pnl) / need * 100
    # 維持率 MARGIN_SAFE_PCT% に戻すには、必要証拠金をここまで減らす → FXの数量をこの割合に（Carry Navi の分は動かさない）
    keep = max(0.0, min(1.0, ((eq + pnl) / (MARGIN_SAFE_PCT / 100) - _CARRY["need"]) / fx_need))
    # 同じ通貨・向き・建値・数量が2つ＝登録の二度押しかもしれない（別々の約定が同じ値になることもあるので、数は減らさず知らせる）
    same = [(r["symbol"], r["side"], r["lot"], r["entry"]) for r in rows]
    return {"pct": round(pct, 1), "need_yen": round(need), "value_yen": round(eq + pnl), "rows": rows,
            "carry_need": round(_CARRY["need"]), "dup": len(same) != len(set(same)),
            "keep_ratio": round(keep, 3), "only_gotobi": all(r["gotobi"] for r in rows)}


def pips_to_margin_call(ms):
    """あと何pips逆に動くと維持率100%になるか。建玉が1つ（Carry Naviも無し）で、まだ100%以上の時だけ。"""
    if len(ms["rows"]) != 1 or ms.get("carry_need") or ms["value_yen"] < ms["need_yen"]:
        return None
    r = ms["rows"][0]
    # 買いは下がると必要証拠金も減り、売りは上がると増える（数量×値段÷25）
    slope = r["lot"] * (1 - 1 / LEVERAGE if r["side"] == "long" else 1 + 1 / LEVERAGE)
    return round((ms["value_yen"] - ms["need_yen"]) / slope / PIP_SIZE, 1)


def margin_message(ms, weekend=False):
    called = ms["pct"] < 100
    lines = [("🚨" if called else "⚠️") + f" 証拠金維持率 {ms['pct']:.0f}%"
             + ("（追証ラインを下回っています）" if called else "") + ("（週末をまたぐ前に）" if weekend else ""),
             "100%を切るとNYクローズ（朝6〜7時）の判定で追証、50%でロスカット（強制決済）です。"]
    d = pips_to_margin_call(ms)
    if d is not None and d <= 100:
        lines.append(f"あと約{d:g}pips 逆に動くと100%を切ります。")
    if ms.get("dup"):
        lines.append("※同じ建玉が2つ登録されています。二重登録なら、アプリで片方を削除してください（実際の維持率はもっと高い）。")
    for r in ms["rows"]:
        cut = min(int(r["lot"]), int(-(-(r["lot"] * (1 - ms["keep_ratio"])) // 1000)) * 1000)    # 1,000通貨単位で切り上げ
        side = "買い" if r["side"] == "long" else "売り"
        lines.append(f"  {r['symbol'].replace('_', '/')} {side} {r['lot']:,.0f}通貨"
                     + (f" → 約{cut:,}通貨 決済すると維持率{MARGIN_SAFE_PCT}%に戻ります" if cut > 0 else ""))
    if weekend:
        lines.append("週明けは値が飛んで始まることがあります。持ち越すならロットを減らしてください。")
    return "\n".join(lines)


def margin_tick(data, ticker, market_open, now=None, line=None, mail=None):
    """維持率が低い時に、1日1回（同じ建玉の組み合わせで）だけ LINE とメールで知らせる。戻り値: margin_status。"""
    line = line or notify_line; mail = mail or notify_mail
    ms = margin_status(data, ticker)
    if not ms or not market_open:
        return ms
    now = now or datetime.datetime.now(JST)
    # 金曜の 20時〜（週末のNYクローズ前）は、厳しめの線で知らせる
    weekend = (now.weekday() == 4 and now.hour >= 20) or (now.weekday() == 5 and now.hour < 7)
    line_at = MARGIN_SAFE_PCT if weekend else MARGIN_ALERT_PCT
    # 五十日だけなら 9:55 に決済するので、追証の判定をまたがない。ロスカット（50%）に近い時だけ知らせる
    if ms["only_gotobi"]:
        line_at = 70
    if ms["pct"] >= line_at:
        return ms
    base = ",".join(sorted(str(r["id"]) for r in ms["rows"])) + ("|w" if weekend else "")
    called = ms["pct"] < 100 and not ms["only_gotobi"]
    key = base + ("|c" if called else "")             # 100%を割ったら、その日に1回送っていてもすぐもう1回
    path = MARGIN_SENT_FILE
    st = read_json(path) or {}
    # 20時で日を区切る。持ち続けている間の知らせ直しは、NYクローズ（朝6〜7時）の判定より前で手を打てる夜に届ける。
    # 以前は朝7時で区切っていて、2回目が判定の直後に届いていた（2026-12-22）
    day = (now - datetime.timedelta(hours=20)).date().isoformat()
    if st.get("day") == day and key in (st.get("keys") or []):
        return ms
    msg = margin_message(ms, weekend)
    line(msg); mail("【FX】⚠️ 証拠金維持率 " + f"{ms['pct']:.0f}%", msg)
    keys = (st.get("keys") or []) if st.get("day") == day else []
    write_json(path, {"day": day, "keys": keys + [k for k in (base, key) if k not in keys][:2 if called else 1]})
    return ms


def open_risk_yen(data):
    """保有中ポジションの合計リスク額（円）。SL幅×数量の合計。"""
    total = 0.0
    for p in data.get("positions", []):
        if p.get("status", "open") != "open":
            continue
        try:
            sl = float(p.get("sl_pips") or 0); lot = float(p.get("lot", DEFAULT_LOT))
        except (TypeError, ValueError):
            continue
        total += sl * PIP_SIZE * lot
    return total


def held_directions(data):
    """保有中の (通貨, 方向) の集合。併用時の重複エントリー防止に使う。"""
    out = set()
    for p in data.get("positions", []):
        if p.get("status", "open") != "open" or not p.get("symbol"):
            continue
        out.add((p["symbol"], "買い" if p.get("side", "long") == "long" else "売り"))
    return out


def build_status(ticker, data, market_open, stats=None, advice_map=None, prev_signals=None):
    """status.json を書き出し、(通知本文リスト, 通知したシグナルの一覧) を返す。"""
    pairs, notify, sig_events = [], [], []
    gaps, fired_today = {}, set()
    global _INTV
    _INTV = intervention_status() if market_open else None
    held = held_directions(data) if BLOCK_DUPLICATE else set()
    side_risk = side_risk_yen(data)
    risk_now = sum(side_risk.values())
    _eq = account_jpy()
    risk_cap = _eq * RISK_CAP_PCT / 100 if _eq > 0 else 0
    risk_full = bool(risk_cap and risk_now >= risk_cap)
    if _MARGIN and _MARGIN["pct"] < MARGIN_SAFE_PCT and not _MARGIN["only_gotobi"]:
        warn(f"証拠金維持率が{_MARGIN['pct']:.0f}%です。100%を切るとNYクローズの判定で追証、50%でロスカット。"
             f"一部を決済して{MARGIN_SAFE_PCT}%以上に戻してください", tag="margin")
    if risk_full:
        warn(f"合計リスクが上限に達しています（{risk_now:,.0f}円 / 上限{risk_cap:,.0f}円）。"
             f"新規シグナルは見送ります", tag="risk-cap")
    any_blackout = False
    now = datetime.datetime.now(JST)
    bar_min = BARMIN.get(P["interval"], 1)
    valid_min = VALID_BARS * bar_min
    for sym in SYMBOLS:
        sc = score_pair(sym, get_ohlc(sym))
        if not sc:
            continue
        blackout = in_blackout(sym)          # 通貨別：このペアに効く指標の発表前後だけ停止
        if blackout:
            any_blackout = True
        nw = upcoming_news(sym)              # このペアに近接する重要指標（画面表示用）
        mtf = mtf_view(sym)                  # 上位足(1h/4h)のトレンド方向
        sig = None if blackout else sc["side"]
        skip_reason = None
        if sig and mtf:
            want = 1 if sig == "買い" else -1
            al = mtf.get("aligned")
            if MTF_MODE == "block_opposite" and al == -want:
                sig = None; skip_reason = "上位足と逆行"
            elif MTF_MODE == "filter" and al != want:
                sig = None; skip_reason = "上位足が順張りでない"
        if sig and HOUR_FILTER_ON and now.hour in BAD_HOURS:
            sig = None; skip_reason = f"{now.hour}時台は除外設定のため見送り"
        if sig:
            _sb = session_block_reason(MODE, now)
            if _sb:
                sig = None; skip_reason = _sb
        # 併用時の重複。同じ方向はリスクが倍になり、逆方向は両建てになる。
        # 逆方向は以前止めていなかったが、モードを切り替えた直後などに
        # 「デイの買いを持ったまま mtf の売りシグナル」が実際に起こりうる。
        # 建玉同士が打ち消し合ってスプレッドだけ二重に払うので、どちらも止める。
        if sig and BLOCK_DUPLICATE:
            if (sym, sig) in held:
                sig = None; skip_reason = "同じ方向を既に保有中（重複を回避）"
            elif any(hs == sym for hs, _ in held):
                sig = None; skip_reason = "同じ通貨を逆方向で保有中（両建てを回避）"
        if sig and risk_full:
            sig = None; skip_reason = "合計リスクが上限のため見送り"
        # 同じ向き（円売り同士・円買い同士）に偏る時。1,000通貨も入らなければ見送り、入るなら通知に調整後のロットを添える
        bias_b = None
        if sig:
            bias_b = yen_bias("long" if sig == "買い" else "short", sc["sl_pips"],
                              (ticker.get(sym) or {}).get("bid"), held=side_risk, equity=_eq)
            if bias_b and bias_b["full"]:
                sig = None; skip_reason = bias_skip_reason(bias_b)
        # スプレッドが1R(SL幅)を食い過ぎている場面は、検証した条件の外にある。
        # 実測で6〜8時台と23時台は普段の10倍近くまで開く。
        spw = spread_state(sym, ticker)
        if sig:
            _blk = spread_blocks_entry(spw, sc.get("sl_pips"))
            if _blk:
                sig = None; skip_reason = _blk
        bias = pair_bias(sc["score"], sc.get("rsi"), (mtf or {}).get("aligned"))
        gaps[sym] = entry_gap(sc["tech"] if P.get("judge") == "tech" else sc["score"],
                              sc.get("rsi"), (mtf or {}).get("aligned"))
        if sig:
            fired_today.add(sym)

        entry = {}
        if market_open and sig:
            ref = ticker.get(sym, {}).get("bid")
            if ref is not None:
                maxchase = round(sc["sl_pips"] * MAX_CHASE_RATIO, 1)
                limit = round(ref + maxchase*PIP_SIZE, 3) if sig == "買い" else round(ref - maxchase*PIP_SIZE, 3)
                until = now + datetime.timedelta(minutes=valid_min)
                entry = {"entry_ref": round(ref, 3), "entry_limit": limit, "maxchase_pips": maxchase,
                         "valid_minutes": valid_min, "valid_until": until.strftime("%H:%M"),
                         "valid_until_ts": int(until.timestamp()*1000)}

        st = stats.get(sym) if stats else None
        pair = {
            "symbol":sym, "bid":ticker.get(sym,{}).get("bid"), "ask":ticker.get(sym,{}).get("ask"),
            "rsi":sc["rsi"], "adx":sc["adx"], "ema_f":round(sc["ef"],3), "ema_s":round(sc["es"],3),
            "atr":sc["atr"], "tp_pips":sc["tp_pips"], "sl_pips":sc["sl_pips"],
            "score":sc["score"], "tech":sc["tech"], "fund":sc["fund"],
            "signal":sig, "bias":bias, "reasons":sc["reasons"],
            "closes":sc["closes"], "ema_f_series":sc["ef_series"], "ema_s_series":sc["es_series"],
            "blackout": blackout,
            # スプレッドが1R(=SL幅)の何割を食うか。SLが狭いほど致命的になる。
            # 実データでは scalp が平均0.347R（勝率が10pt上がっても取り返せない水準）。
            # ★いまのスプレッドで出す。固定表(0.2〜0.9pips)で出していた頃は、
            #   実際に7.4pips開いていた場面でも「2%」と表示していた（実際は90%）。
            "cost_r": round((spw["pips"] if spw else SPREAD_PIPS.get(sym, DEFAULT_SPREAD_PIPS))
                            / sc["sl_pips"], 3) if sc.get("sl_pips") else None,
            "cost_r_base": round(SPREAD_PIPS.get(sym, DEFAULT_SPREAD_PIPS) / sc["sl_pips"], 3)
                            if sc.get("sl_pips") else None,
            "spread": spw,
            "mtf": mtf,
            "evi": {m: {k: evidence_of(sym, m, k2) for k, k2 in (("buy", "long"), ("sell", "short"))}
                    for m in PARAMS} if _EVI_TAB else None,
            # 実測(1年)の型別プロファイル。判定には使わず、表示だけに使う。
            "fast": fast_profile(sc, sig),
            "skip_reason": skip_reason,
            "next_news": ({"title": nw[2], "time": nw[1].strftime("%H:%M"),
                           "in_min": int(nw[3]), "country": nw[0]} if nw else None),
            **entry,
        }
        if st and st.get("n"):
            pair.update({"hold_tp_min":st.get("hold_tp_min"), "hold_sl_min":st.get("hold_sl_min"),
                         "tp_winrate":st.get("tp_winrate"), "stats_n":st.get("n"),
                         "stats_ts":st.get("stats_ts"), "stats_mode":st.get("stats_mode")})
            for k in ("policies", "bands", "mtf_blocked"):
                if st.get(k) is not None:
                    pair[k] = st[k]                    # 決済ポリシー比較・スコア帯別（画面が読む）
        pairs.append(pair)

        # 消えてすぐ出直した合図は同じ場面として送らない（画面の表示はそのまま）
        rearmed = True
        if market_open and sig:
            rearmed = sig == (prev_signals or {}).get(sym) or signal_rearmed(MODE, sym, sig)
            mark_seen(MODE, sym, sig)
        # 合図が続いている間に根拠が🟢へ上がった時も知らせる（🔴で送らなかった合図を取りこぼさない）
        ev = evidence_of(sym, MODE, sig) if sig else None
        raised = bool(ev and to_line(ev) and sig == (prev_signals or {}).get(sym)
                      and _PREV_EVI.get(sym) is False)
        if market_open and sig and entry and (raised or (sig != (prev_signals or {}).get(sym) and rearmed)):
            rtxt = " / ".join(sc["reasons"])
            arrow = "以下" if sig == "買い" else "以上"
            # mtfは「上位足の方向へ、短期の逆行が一定まで進んだところ」で入る設計。
            # そのため売りシグナルでもスコアはプラスになり、理由欄にも上昇の材料が並ぶ。
            # スコア基準の強弱判定はこのモードでは意味を持たないので、
            # 何を見て入るのかをそのまま書く（受け手が矛盾と誤解しないように）。
            pull = P.get("rule") == "mtf_pullback"
            if ev and ev["st"] == "lose":
                print(f"[INFO] {sym} {sig}: 根拠の判定が🔴見送りのため通知しない（{ev.get('pts')}点）")
                continue
            if pull:
                lo, hi = MTF_PULLBACK_RSI
                need = f"RSI{lo}以下" if sig == "買い" else f"RSI{hi}以上"
                kind = "押し目買い" if sig == "買い" else "戻り売り"
                s_mark = f"↩︎{kind}（{need}で入る設定 → 今RSI{sc['rsi']}）"
            elif abs(sc["score"]) >= P["th"] * STRONG_MULT:
                s_mark = f"⭐強シグナル（{P['th']*STRONG_MULT:.2f}以上）"
            else:
                s_mark = f"⚠️標準シグナル — 過去データでは低スコアほど成績が悪い傾向"
            mtf_txt = ""
            if mtf and mtf.get("label"):
                want = 1 if sig == "買い" else -1
                mark = "✅順張り" if mtf.get("aligned") == want else (
                       "⚠️上位足と逆行" if mtf.get("aligned") == -want else "🟡上位足はレンジ")
                mtf_txt = f"\n  🔭上位足: {mtf['label']} — {mark}"
            stat_txt = ""
            if st and st.get("n"):
                stat_txt = (f"\n  ⏱想定保有: 利確まで約{st.get('hold_tp_min','?')}分 / 損切りまで約{st.get('hold_sl_min','?')}分"
                            f"\n  📊TP勝率 {st.get('tp_winrate')}%（直近{st.get('n')}回）")
            # 通知価格でそのまま建てた場合のOCO価格。pips幅だけだと受け手が毎回暗算する必要があり、
            # その間に相場が動く＝発注レベルがずれる。絶対価格を先に出して取り違えを防ぐ。
            _ref = float(entry["entry_ref"])
            _d = 1 if sig == "買い" else -1
            _tp_ref = _ref + _d * sc["tp_pips"] * PIP_SIZE
            _sl_ref = _ref - _d * sc["sl_pips"] * PIP_SIZE
            # mtfではスコアと理由が「逆方向」に見えるのが正常。先に断っておく。
            if pull:
                _dir = "上昇" if sc["score"] >= 0 else "下降"
                score_txt = (f"  {s_mark}\n"
                             f"  ⚠️短期は{_dir}中（スコア{sc['score']:+.2f}）"
                             f"— 短期の勢いに逆らって入る形が仕様どおりです\n"
                             f"  （参考）{rtxt}\n")
            else:
                score_txt = (f"  スコア{sc['score']:+.2f}"
                             f"（テク{sc['tech']:+.2f}/ファンダ{sc['fund']:+.2f}） {s_mark}\n"
                             f"  {rtxt}\n")
            if ev:
                # 意味の無かったスコアと強弱は書かず、過去の実績で裏付けのある物だけを書く
                score_txt = evidence_text(MODE, ev) + (f"  {s_mark}\n" if pull else "")
            notify.append(f"{'🟢' if sig=='買い' else '🔴'} {sym} {sig}"
                          f"（{MODE_LABEL.get(MODE, MODE)}）\n"
                          + score_txt
                          + f"  推奨 TP:+{sc['tp_pips']}pips / SL:-{sc['sl_pips']}pips\n"
                          f"  📍{entry['entry_ref']}で建てた場合のOCO → TP {_tp_ref:.3f} / SL {_sl_ref:.3f}\n"
                          f"  ※建値が変われば発注価格も変わります。確定値は登録後の保有カード「発注レベル」を参照\n"
                          f"  ▶エントリー目安: 通知価格 {entry['entry_ref']}\n"
                          f"   ・{valid_min}分以内（{entry['valid_until']}まで）\n"
                          f"   ・現在値が {entry['entry_limit']} {arrow}なら可"
                          f"（+{entry['maxchase_pips']}pipsまで追い、超過は見送り）"
                          + mtf_txt + (stat_txt + hist5_line(MODE, sym) + hist5_session_line(MODE) if not ev else "")
                          + bias_text(bias_b) + intervention_line(sig))
            if ev:
                _ENTRY_ST[notify[-1]] = to_line(ev)
            sig_events.append((sig, sym))

    open_pos, closed_pos = [], []
    for p in data.get("positions", []):
        if p.get("status","open") == "open" and p.get("symbol") in ticker:
            op = position_pl(p, ticker)
            adv = (advice_map or {}).get(p.get("id"))
            if adv:
                op.update({"adv_level":adv["level"], "adv_label":adv["label"], "adv_reason":adv["reason"],
                           "mfe":adv.get("mfe"), "profit_atr":adv.get("profit_atr"),
                           "mode":adv.get("mode"), "basis":adv.get("basis"),
                           "basis_label":adv.get("basis_label"), "lock_r":adv.get("lock_r"),
                           "evi":adv.get("evi"), "sell":adv.get("sell"),
                           "overstay":adv.get("overstay"), "oversize":adv.get("oversize"), "ext":adv.get("ext"),
                           "ext_tp":adv.get("ext_tp"), "ext_sl":adv.get("ext_sl"),
                           "notified":adv.get("notified")})
            open_pos.append(op)
        elif p.get("status") == "closed":
            closed_pos.append({k:p.get(k) for k in
                ("id","symbol","side","entry","close_price","close_pips","close_yen","close_reason","closed_at")})

    # その日の最接近を更新し、各通貨のカードに載せる。
    # 「合図が出ていない」と「仕組みが止まっている」を毎日その場で見分けるため。
    near = update_near_miss(gaps, fired_today) if market_open else _fwd_read(NEAR_FILE, {})
    for p in pairs:
        nb = ((near or {}).get("pairs") or {}).get(p["symbol"])
        p["near"] = dict(nb, gap_now=(gaps.get(p["symbol"]) or {}).get("gap")) if nb else None

    # 「SL幅が狭すぎる」はモードの作りの問題なので、ふだんのスプレッド(cost_r_base)で判断する。
    # いまのスプレッド(cost_r)で見ると、早朝のロールオーバー(6〜8時)や休場中に開いた
    # スプレッドで毎日「mtfはSL幅が狭すぎます」と出ていた（11/9〜11/15、実際は3%前後）。
    # 一時的に開いている方は、通貨カードのスプレッド表示とエントリーの見送りで扱っている。
    costs = [p["cost_r_base"] for p in pairs if p.get("cost_r_base") is not None] if market_open else []
    if costs and sum(costs)/len(costs) >= COST_R_WARN:
        warn(f"スプレッドが1リスクの{sum(costs)/len(costs)*100:.0f}%を占めています"
             f"（{MODE}モードはSL幅が狭すぎます）", tag="cost")
    # LINEの残り（送った回にAPIで確かめた最新の数）。送らない回も画面に出し続ける。
    lq = load_line_quota()
    if lq and lq["used"] >= lq["limit"] * LINE_QUOTA_WARN:
        warn(f"LINEの今月の送信数が上限に近づいています（{lq['used']}/{lq['limit']}通）。"
             f"残り{line_reserve()}通からは🔒利益を守る通知・根拠の変化・五十日・維持率の警告だけをLINEへ送ります", tag="line-quota")
    status = {
        "risk": {"open_yen": round(risk_now), "cap_yen": round(risk_cap),
                 "pct": round(risk_now/risk_cap*100) if risk_cap else None,
                 "full": risk_full, "long_yen": round(side_risk["long"]), "short_yen": round(side_risk["short"]),
                 "side_cap_yen": round(_eq * yen_cap_pct() / 100), "side_cap_pct": yen_cap_pct()},
        "generated_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "market_open": market_open, "mode": MODE, "blackout": any_blackout,
        "weights": {"tech": TECH_W, "fund": FUND_W},
        **({"evi_tab": {m: {k: v for k, v in t.items() if k != "model"} for m, t in _EVI_TAB.items()}} if _EVI_TAB else {}),
        **({"hist5": hist5_table()} if hist5_table() else {}),
        **({"hist5_sess": {m: hist5_sessions(m) for m in load_hist5()}} if load_hist5() else {}),
        **({"intervention": dict(_INTV, evidence=intervention_evidence())}
           if (INTV_SHOW and _INTV and _INTV.get("on")) else {}),
        **({"crash_alert": _ca} if (market_open and (_ca := crash_alert())) else {}),
        **({"gotobi": _GOTOBI} if _GOTOBI else {}),
        **({"gotobi_next": _GOTOBI_NEXT} if _GOTOBI_NEXT else {}),
        **({"margin": {k: v for k, v in _MARGIN.items() if k != "rows"}} if _MARGIN else {}),
        **({"line": {"used": lq["used"], "limit": lq["limit"], "at": lq.get("at"),
                     "reserve": line_reserve(), **(line_day_budget(lq) or {})}} if lq else {}),
        "pairs": pairs, "open_positions": open_pos, "closed_positions": closed_pos[-20:],
    }
    # 異常があった回だけ載せる（正常時にキーを増やして毎回コミットを起こさない）。
    # 画面はこれを読んで「なぜ表示がおかしいか」を出す。
    if _WARNINGS:
        status["warnings"] = list(_WARNINGS)
    write_status(status)
    return notify, sig_events


def save_degraded_status():
    """価格が取れず status.json を作り直せない回。前回の内容はそのまま残し、
       『今おかしい』ことだけを書き足して画面から見えるようにする。
       同じ警告が続く間は書き換えない（無駄なコミットを増やさない）。"""
    if not (_WARNINGS and os.path.exists(STATUS_FILE)):
        return
    st = read_status()
    if not isinstance(st, dict):
        return
    if st.get("degraded") and st.get("warnings") == list(_WARNINGS):
        return
    st["degraded"] = True
    st["degraded_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    st["warnings"] = list(_WARNINGS)
    try:
        write_status(st)
    except Exception as e:
        print(f"[WARN] status.json への警告書き込みに失敗: {e}", file=sys.stderr)


def flush_warnings_to_status():
    """通知の送信は status.json を書いた後に行うため、そこで出た警告は
       そのままだと画面に届かない（プロセスが終わって消える）。
       送信後にもう一度 status.json へ書き戻して、届かなかったことを可視化する。"""
    if not (_WARNINGS and os.path.exists(STATUS_FILE)):
        return
    st = read_status()
    if not isinstance(st, dict):
        return
    if st.get("warnings") == list(_WARNINGS):
        return
    st["warnings"] = list(_WARNINGS)
    try:
        write_status(st)
    except Exception as e:
        print(f"[WARN] status.json への警告書き込みに失敗: {e}", file=sys.stderr)


def mail_subject(sig_events, pos_events, level_count):
    """件名だけで何が起きたか分かるようにする（スマホの通知を開かずに判断できるように）。"""
    def f(sym):
        return sym.replace("_", "/")
    def pick(lv):
        return [s for l, s in pos_events if l == lv]
    bits = []
    for lv, mark in (("cut", "🛑損切り"), ("take", "🎯利確"), ("touch", "🎯TP/SL接触・要確認")):
        got = pick(lv)
        if got:
            bits.append(f"{mark} " + "・".join(f(x) for x in got))
    for sg, mark in (("買い", "🟢買い"), ("売り", "🔴売り")):
        got = [s for g, s in sig_events if g == sg]
        if got:
            bits.append(f"{mark} " + "・".join(f(x) for x in got))
    if pick("overstay"):
        bits.append("⏱保有2倍超 " + "・".join(f(x) for x in pick("overstay")))
    if pick("oversize"):
        bits.append("⚠️ロット過大 " + "・".join(f(x) for x in pick("oversize")))
    if pick("ext"):
        bits.append("🚀TP延長 " + "・".join(f(x) for x in pick("ext")))
    if pick("lock"):
        bits.append("🔒利益確保 " + "・".join(f(x) for x in pick("lock")))
    for lv, mark in (("basis_gone", "⛔根拠消失"), ("basis_weak", "⚠️根拠弱化"), ("basis_back", "✅根拠回復")):
        got = pick(lv)
        if got:
            bits.append(f"{mark} " + "・".join(f(x) for x in got))
    if pick("watch"):
        bits.append("🟡利確検討 " + "・".join(f(x) for x in pick("watch")))
    if level_count:
        bits.append(f"🧭推奨レベル{level_count}件")
    body = " / ".join(bits) if bits else "シグナル通知"
    if len(body) > 70:
        body = body[:69] + "…"
    return f"【FX/{MODE}】{body}"


# ===== LINEに送れなかった大事な通知の再送 =====
# 2026-10-31 04:25 から、LINEの月の上限(200通)で送信が拒否されていた(HTTP 429)。
# 「通知済み」の状態(🔒の位置・根拠の状態)だけが先に進むため、拒否された🔒や根拠の変化は
# 二度と送られず消えていた。送れなかった時は控えておき、次の回で送り直す。
# 対象は「利益を守る」と「根拠の変化」だけ（古くなるとかえって誤解を招くので3時間で捨てる）。
# 新規エントリーの合図は鮮度が命なので、ここでは扱わない。
LINE_PENDING_FILE = data_path("line_pending.json")
LINE_PENDING_TTL_MIN = 30     # LINEは「今動けば間に合う」ものだけ。古い再送は誤解のもと（メールには届いている）
LINE_QUOTA_WARN = 0.8        # 月の上限の何割を超えたら画面に警告するか
# LINEの残りがこの通数以下になったら、エントリーと参考の合図はメールだけにして、
# 残りを🔒利益を守る通知・根拠の変化（OCOでは拾えないもの）のために取っておく。
# 2026-11-14 は月の半分で190/200通に達し、そのままだと残り半月は🔒も届かなかった。
LINE_RESERVE = 10
LINE_QUOTA_FILE = data_path("line_quota.json")


def load_line_pending(now_ts=None):
    now_ts = now_ts if now_ts is not None else int(datetime.datetime.now(JST).timestamp())
    try:
        items = (read_json(LINE_PENDING_FILE) or {}).get("items") or []
    except Exception:
        return []
    return [x for x in items if isinstance(x, dict) and x.get("text")
            and now_ts - int(x.get("at") or 0) <= LINE_PENDING_TTL_MIN * 60]


def save_line_pending(items):
    # 空でもファイルは消さない。消すと Actions の保存で「削除」を拾えず、状態の保存が丸ごと止まった
    # （2026-12-01 0:00〜2:20。控えが残り続け、同じ再送が5分ごとにLINEへ届いた）
    write_json(LINE_PENDING_FILE, {"items": list(items or [])})


def pending_still_held(text, positions):
    """再送の控えが、まだ持っている建玉のものか。削除・決済した建玉の🔒を送り続けないため。"""
    for p in positions or []:
        if (p.get("status") or "open") != "open":
            continue
        side = {"long": "買い", "short": "売り"}.get(p.get("side"), p.get("side"))
        if f"{p.get('symbol')} ({side})" in text:
            return True
    return False


def check_line_quota(token=None):
    """今月の送信数が上限に近づいたら、画面に警告を出す。取得に失敗しても通知には影響しない。"""
    token = token or os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        return None
    try:
        h = {"Authorization": f"Bearer {token}"}
        q = requests.get("https://api.line.me/v2/bot/message/quota", headers=h, timeout=10).json()
        u = requests.get("https://api.line.me/v2/bot/message/quota/consumption", headers=h, timeout=10).json()
        limit, used = q.get("value"), u.get("totalUsage")
        if q.get("type") != "limited" or not limit or used is None:
            return None
        save_line_quota(used, limit)
        if used >= limit * LINE_QUOTA_WARN:
            warn(f"LINEの今月の送信数が上限に近づいています（{used}/{limit}通）。"
                 f"残り{line_reserve()}通からは🔒利益を守る通知・根拠の変化・五十日・維持率の警告だけをLINEへ送ります",
                 tag="line-quota")
        return used, limit
    except Exception:
        return None


def save_line_quota(used, limit):
    """最後に分かったLINEの送信数。画面の表示と、送らない回の警告に使う（APIは送る回だけ叩く）。
       その日の最初に分かった数を day_start に残す（1日の配分＝今日あと何通使えるかの基準）。"""
    now = datetime.datetime.now(JST)
    month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
    prev = read_json(LINE_QUOTA_FILE) if os.path.exists(LINE_QUOTA_FILE) else None
    prev = prev if isinstance(prev, dict) else {}
    if prev.get("day") == day and prev.get("day_start") is not None:
        day_start = int(prev["day_start"])
    elif prev.get("month") == month and prev.get("used") is not None:
        day_start = min(int(prev["used"]), int(used))      # 前日までに使った数
    else:
        day_start = 0                                       # 月が変わった＝枠が戻った
    try:
        write_json(LINE_QUOTA_FILE, {"month": month, "used": int(used), "limit": int(limit),
                                     "day": day, "day_start": day_start,
                                     "at": now.strftime("%Y-%m-%d %H:%M JST")})
    except Exception as e:
        warn(f"LINEの送信数を保存できませんでした: {e}", tag="line-quota-save", surface=False)


def load_line_quota():
    """今月ぶんの記録だけ返す（月が変わったら枠も戻るので古い数字は使わない）。"""
    d = read_json(LINE_QUOTA_FILE) if os.path.exists(LINE_QUOTA_FILE) else None
    if not isinstance(d, dict) or d.get("month") != datetime.datetime.now(JST).strftime("%Y-%m"):
        return None
    if not d.get("limit") or d.get("used") is None:
        return None
    return d


def _weekdays_left(today):
    """今日から月末までの平日（FXが開いている日）の数。今日が土日でも1は返す。"""
    d, n = today, 0
    while d.month == today.month:
        if d.weekday() < 5:
            n += 1
        d += datetime.timedelta(days=1)
    return max(1, n)


MARGIN_LINE_SLOTS = 5      # 維持率の警告に取っておく通数（1日1回まで）


def line_reserve(today=None):
    """LINEの取り置き。🔒・根拠の変化の LINE_RESERVE 通に、今月の残りの五十日（買い・決済で2通ずつ）と
       維持率の警告の分を足す。月の上限で五十日の決済の合図や追証の警告が届かなくなるのを防ぐ。"""
    today = today or datetime.datetime.now(JST).date()
    try:
        import gotobi as G
        last = datetime.date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
        left = len(G.gotobi_days(today, last, _gotobi_off()))
    except Exception:
        left = 2
    return LINE_RESERVE + 2 * left + MARGIN_LINE_SLOTS


def line_day_budget(lq, today=None):
    """今日エントリーの合図に使ってよいLINEの通数。月の上限から取り置き(LINE_RESERVE)を引き、
       残りの平日で割る。🔒利益を守る・根拠の変化はこの配分の外（取り置きから出す）。
       戻り値: {"budget": 今日の配分, "today": 今日使った数, "entry_ok": まだ送れるか} か None"""
    if not lq or lq.get("limit") is None or lq.get("used") is None:
        return None
    today = today or datetime.datetime.now(JST).date()
    start = lq.get("day_start") if lq.get("day") == today.strftime("%Y-%m-%d") else lq.get("used")
    start = int(start if start is not None else lq["used"])
    budget = max(0, int(lq["limit"]) - line_reserve(today) - start) // _weekdays_left(today)
    used_today = max(0, int(lq["used"]) - start)
    return {"budget": budget, "today": used_today, "entry_ok": used_today < budget}


def line_reserve_filter(line_parts, important, quota, reserve=None):
    """残りが LINE_RESERVE 通以下なら、大事な通知（🔒・根拠の変化・その再送）だけを残す。
       戻り値: (LINEに送るもの, メールだけにしたものの数)"""
    if not quota or not line_parts:
        return line_parts, 0
    used, limit = quota
    if limit - used > (line_reserve() if reserve is None else reserve):
        return line_parts, 0
    keep_set = set(important or [])
    # 再送の控え(line_pending)には大事な通知しか入らないので、再送はそのまま残す
    keep = [t for t in line_parts if t in keep_set or t.startswith("（再送")]
    return keep, len(line_parts) - len(keep)


def notify_line(text):
    """LINEへ送る。失敗は必ず warn() を通す。

       以前は stderr に出すだけで status.json にも画面にも出ず、
       送れていないことに気づく手段が無かった。
       ステータスコードも見ていなかったため、401(トークン失効)や
       429(上限超過)でも「送信した」ことになっていた。"""
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        print("[INFO] LINE未設定。スキップ"); return False
    try:
        r = requests.post("https://api.line.me/v2/bot/message/broadcast",
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                          json={"messages": [{"type": "text", "text": text}]}, timeout=15)
        print(f"[INFO] LINE送信 status={r.status_code} {r.text[:120]}")
        if r.status_code // 100 != 2:
            warn(f"LINE送信が拒否されました (HTTP {r.status_code}): {r.text[:120]}", tag="line-send")
            return False
        return True
    except Exception as e:
        warn(f"LINE送信失敗: {e}", tag="line-send")
        return False


def notify_mail(subject, body):
    addr = os.environ.get("GMAIL_ADDRESS"); pw = os.environ.get("GMAIL_APP_PASSWORD")
    to = os.environ.get("MAIL_TO") or addr
    if not (addr and pw):
        print("[INFO] Gmail未設定。スキップ"); return False
    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"], msg["From"], msg["To"] = subject, addr, to
        msg["Date"] = formatdate(localtime=True)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
            s.login(addr, pw); s.send_message(msg)
        print("[INFO] メール送信完了")
        return True
    except Exception as e:
        # 送れていないことは画面から見えないと分からない（LINEと同じ理由）
        warn(f"メール送信失敗: {e}", tag="mail-send")
        return False


MODE_FILE = data_path("mode.json")
def xmarket_note():
    """通知に足す「株×FX地合い」の2行。姉妹アプリ（株オラクル・GLOBE ORACLE・Carry Navi）の
    公開ファイルを読むだけの補助情報で、FXの判定・通知の可否には一切使わない。
    読めない・判定できない時は空文字（通知は従来どおり送る）。"""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "xmarket", os.path.join(os.path.dirname(os.path.abspath(__file__)), "xmarket.py"))
        xm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(xm)
        own = read_json(data_path("status.json"))     # 自分の分は、いま書き出した最新を使う
        return xm.notify_line("fx", own={"fx": own} if isinstance(own, dict) else None)
    except Exception as e:
        print(f"[WARN] 株×FX連動の注記を作れませんでした: {e}", file=sys.stderr)
        return ""


def get_selected_mode():
    """モードの唯一の指示元は mode.json（ダッシュボードのスタイルボタンが書き込む）。
       mode.json が無い/壊れている時だけ env MODE、それも無ければ既定 scalp。
       どこから決めたかをログに必ず出す（設定の取り違えを一目で分かるように）。"""
    try:
        if os.path.exists(MODE_FILE):
            m = (read_json(MODE_FILE) or {}).get("mode", "").lower()
            if m in PARAMS:
                print(f"[INFO] モード採用元: mode.json → {m}")
                return m
            print(f"[WARN] mode.jsonのmode値が不正: '{m}'。env/既定にフォールバック")
    except Exception as e:
        print(f"[INFO] mode.json読込スキップ: {e}")
    src = "env MODE" if os.environ.get("MODE") else "既定"
    print(f"[INFO] モード採用元: {src} → {MODE}（mode.json無し）")
    return MODE


# ===== 五十日（ごとび）・仲値のドル買い =====
# 23年の検証で、結果を見る前に決めた3条件をすべて満たした（data/backtest.json の gotobi）。
# 損切り幅とロットは gotobi_risk.pick（損切り時の損が資金の5%以内の最大ロット・上限25倍）。
# 五十日の朝に「8:00に買い」、9:55の前に「決済」を LINE とメールで送る（月に約12通）。
GOTOBI_SENT_FILE = data_path("gotobi_sent.json")
GOTOBI_OPEN_WIN = ((7, 30), (8, 0))     # この間の最初の回で「8:00に買い」
GOTOBI_CLOSE_WIN = ((9, 40), (9, 55))   # この間の最初の回で「9:55に決済」
_GOTOBI = None                          # この回の五十日の情報（画面に出す）
_GOTOBI_NEXT = None                     # 次の五十日と、その日の計画（画面に常に出す）
_MARGIN = None                          # この回の証拠金維持率（画面に出す）


def _gotobi_off():
    import gotobi as G
    try:
        return G.jp_bank_holiday_fn()
    except ImportError:
        warn("祝日の表（holidays）が読めないため、五十日は土日と年末年始だけでずらしています", tag="gotobi-holiday",
             surface=False)
        return lambda d: d.weekday() >= 5 or (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)


def is_gotobi(d, off=None):
    """d が五十日（休業日なら前の営業日にずらした後）か。翌月5日が前の月末にずれる場合も拾う。"""
    import gotobi as G
    off = off or _gotobi_off()
    return d in G.gotobi_days(d - datetime.timedelta(days=3), d + datetime.timedelta(days=12), off)


GOTOBI_DAYS_FILE = data_path("gotobi_days.json")


def ensure_gotobi_days(today=None):
    """data/gotobi_days.json（前後2年の五十日）を、残りが60日を切ったら作り直す。ツール画面が未登録の取引の判定に使う。"""
    import gotobi as G
    today = today or datetime.datetime.now(JST).date()
    path = GOTOBI_DAYS_FILE
    cur = read_json(path) or {}
    try:
        if datetime.date.fromisoformat(cur.get("to", "")) >= today + datetime.timedelta(days=60):
            return False
    except ValueError:
        pass
    a, b = datetime.date(today.year - 2, 1, 1), datetime.date(today.year + 2, 12, 31)
    days = G.gotobi_days(a, b, _gotobi_off())
    write_json(path, {"from": a.isoformat(), "to": b.isoformat(), "days": [d.isoformat() for d in days],
                      "note": "五十日（5・10・15・20・25日と月末。休業日は前の営業日へ）。engine の ensure_gotobi_days が作る"})
    return True


# 年末年始（12/24〜1/7）の五十日は取引しない。事前登録（2026-12-20, docs/prereg/2026-12-20_review.md）の決まりで
# 「その窓の平均≦0（23年64回で −0.13pips）かつ外した残りで勝ち確定」を満たしたため。通知もカードも出さない
GOTOBI_SKIP_YEAR_END = True


def gotobi_trade_day(d, off=None):
    """五十日で、しかも取引する日か（年末年始は見送り）。"""
    import gotobi as G
    return is_gotobi(d, off) and not (GOTOBI_SKIP_YEAR_END and G.in_year_end(d))


def gotobi_skipped(today, off=None, days=45):
    """today から days 日のうち、年末年始のため見送る五十日（画面に出す）。"""
    import gotobi as G
    off = off or _gotobi_off()
    if not GOTOBI_SKIP_YEAR_END:
        return []
    return [d for d in G.gotobi_days(today, today + datetime.timedelta(days=days), off) if G.in_year_end(d)]


def next_gotobi(today, off=None):
    """today 以降で一番近い、取引する五十日（今日がそうなら今日）。年末年始の五十日は飛ばす。"""
    import gotobi as G
    off = off or _gotobi_off()
    days = G.gotobi_days(today - datetime.timedelta(days=3), today + datetime.timedelta(days=45), off)
    return next((d for d in days if d >= today and not (GOTOBI_SKIP_YEAR_END and G.in_year_end(d))), None)


def gotobi_plan(ticker, alone=False):
    """五十日の計画。alone=True は先の日付の目安（その日まで今の建玉を持っているとは限らないので引かない）。"""
    import gotobi as G
    bt = read_json(BT_FILE) or {}
    pick = (bt.get("gotobi_risk") or {}).get("pick") or {}
    oco = (bt.get("gotobi_oco") or {}).get("pick") or {}
    stop = float(oco.get("sl") or pick.get("stop") or 30)
    tp = oco.get("tp")
    q = (ticker or {}).get("USD_JPY") or {}
    ask = q.get("ask") or q.get("bid")
    if not ask:          # 休場中は今の値段が無い。前回の画面の値段でロットの目安を出す
        try:
            ask = next((float(x.get("ask") or x.get("bid")) for x in (read_status() or {}).get("pairs") or []
                        if x.get("symbol") == "USD_JPY" and (x.get("ask") or x.get("bid"))), None)
        except (TypeError, ValueError):
            ask = None
    eq = account_jpy()
    ms = _MARGIN
    # ロットは画面と同じ lot_cap()。リスクは資金の gotobi_risk_pct()%（既定2%）、上限は実効レバレッジ15倍。
    # ほかの建玉がある時は、その名目も足して上限をかける（五十日の建玉は数えない＝これから建てる分なので）
    other = bool(ms and not ms["only_gotobi"])
    risk_pct = gotobi_risk_pct()
    used, value = (0.0, eq) if alone else ((ms["need_yen"], ms["value_yen"]) if other
                                           else (_CARRY["need"], eq + _CARRY["pnl"]))
    cap = lot_cap(stop, risk_pct, eq, float(ask), used_need_yen=used, value_yen=value) if (eq and ask) else {"units": 0}
    # ほかの建玉と同じ向き（円売り）に偏る分は、ロットを縮める。先の日付の目安では引かない
    room = None if alone else bias_room(eq, _HELD_RISK["long"], sum(_HELD_RISK.values()), yen_cap_pct(), RISK_CAP_PCT)
    units = fit_units(cap["units"], stop, room, RISK_RULES["lot_step"])
    v = next((x for x in (bt.get("gotobi_risk") or {}).get("variants") or [] if x.get("stop") == pick.get("stop")), {})
    avg = (((v.get("judge") or {}).get("all") or {}).get("avg_pips")
           or ((bt.get("gotobi") or {}).get("all") or {}).get("avg_pips"))
    if oco.get("avg_pips") is not None:
        avg = oco["avg_pips"]
    return {"stop": stop, "tp": tp, "units": units, "ask": ask, "equity": round(eq),
            "sl_now": round(float(ask) - stop * PIP_SIZE, 3) if ask else None,
            "tp_now": round(float(ask) + float(tp) * PIP_SIZE, 3) if (ask and tp) else None,
            "max_loss_yen": round(stop * PIP_SIZE * units), "avg_pips": avg, "risk_pct": risk_pct,
            "by_lev": cap.get("by_lev"), "alone": bool(alone and (other or _CARRY["n"])), "eff_lev_cap": RISK_RULES["eff_lev_cap"],
            "bias": {"held": round(_HELD_RISK["long"]), "alone": cap["units"], "cap_pct": yen_cap_pct()} if units < cap["units"] else None,
            "winrate": oco.get("winrate")}


def gotobi_open_message(pl):
    pct = f"（資金の{pl['max_loss_yen'] / pl['equity'] * 100:.1f}%）" if pl.get("equity") else ""
    if pl.get("units"):
        lot = f"{pl['units']:,}通貨"
        if pl.get("bias"):
            lot += f"（ほかの建玉と合わせた損切り額を上限に収めるため、{pl['bias']['alone']:,}通貨から減らしています）"
    elif pl.get("bias"):
        lot = "は見送り（ほかの建玉と合わせた損切り額が上限いっぱい。減らしてから）"
    elif pl.get("equity") and pl.get("ask"):
        lot = f"は見送り（今の建玉で資金の{pl.get('eff_lev_cap', RISK_RULES['eff_lev_cap'])}倍の枠がいっぱい。減らしてから）"
    else:
        lot = "（資金の設定が無いためロットを出せません）"
    sl = f"（今の値段なら {pl['sl_now']:.3f}）" if pl.get("sl_now") else ""
    avg = f"1回平均 +{pl['avg_pips']:.1f}pips・" if pl.get("avg_pips") else ""
    wr = f"勝率{pl['winrate']}%" if pl.get("winrate") else "勝率約60%"
    if pl.get("tp"):
        tp = f"（今の値段なら {pl['tp_now']:.3f}）" if pl.get("tp_now") else ""
        oco = (f"▶ 建てたらすぐ OCO\n"
               f"　・指値（利確）＝買った値段の{float(pl['tp']):.0f}pips上{tp}\n"
               f"　・逆指値（損切り）＝買った値段の{pl['stop']:.0f}pips下{sl}\n"
               f"▶ 9:55までにどちらにも届かなければ、成行で決済してOCOを取り消す\n")
    else:
        oco = (f"▶ 建てたらすぐ 逆指値＝買った値段の{pl['stop']:.0f}pips下{sl}\n"
               f"▶ 9:55に決済（成行）。逆指値は取り消す\n")
    return (f"🗓 今日は五十日（ドル円の仲値買いの日）\n"
            f"▶ 8:00に ドル円を【買い】{lot}（成行）\n"
            f"{oco}"
            f"▶ 8:00のスプレッドが約{(pl.get('avg_pips') or 2.6) + 0.2:.1f}pipsより広ければ、狭まるまで待つか見送る\n\n"
            f"23年の検証で勝ち確定: {avg}{wr}\n"
            f"1回の最大の損 約{pl['max_loss_yen']:,}円{pct}\n"
            f"アプリに登録する時は、決め方で「🗓 五十日」を選ぶ")


GOTOBI_CLOSE_MESSAGE = ("⏰ 9:55に五十日のドル円を決済（成行）\n"
                        "OCOでもう決済済みなら何もしない。残っていれば成行で決済し、OCOを取り消す")


def gotobi_tick(now, ticker, market_open, line=None, mail=None):
    """五十日なら、決まった時間帯の最初の回に1回だけ送る。戻り値: 画面に出す情報（五十日でなければ None）。"""
    line = line or notify_line; mail = mail or notify_mail
    d = now.date()
    if not market_open or now.hour >= 10 or not gotobi_trade_day(d):
        return None
    pl = gotobi_plan(ticker)
    path = GOTOBI_SENT_FILE
    st = read_json(path) or {}
    if st.get("date") != d.isoformat():
        st = {"date": d.isoformat()}
    hm = (now.hour, now.minute)
    if GOTOBI_OPEN_WIN[0] <= hm < GOTOBI_OPEN_WIN[1] and not st.get("open"):
        msg = gotobi_open_message(pl)
        line(msg); mail("【FX】🗓 五十日: 8:00にドル円を買い", msg)
        st["open"] = True
    if GOTOBI_CLOSE_WIN[0] <= hm < GOTOBI_CLOSE_WIN[1] and not st.get("close"):
        line(GOTOBI_CLOSE_MESSAGE); mail("【FX】⏰ 五十日: 9:55に決済", GOTOBI_CLOSE_MESSAGE)
        st["close"] = True
    write_json(path, st)
    return dict(pl, today=True, opened=bool(st.get("open")), closed=bool(st.get("close")))


def main():
    global MODE, P, TECH_W, FUND_W
    sel = get_selected_mode()
    if sel != MODE:
        print(f"[INFO] モード切替: {MODE} → {sel}")
    MODE = sel; P = PARAMS.get(MODE, PARAMS["scalp"])
    # スタイル別 テク:ファンダ 比率（短期=テク重視 / スイング=ファンダ重視）
    TECH_W, FUND_W = (0.45, 0.55) if MODE == "swing" else (0.85, 0.15)
    now_str = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    if os.environ.get("TEST_NOTIFY", "").lower() == "true":
        m = f"✅ テスト通知\n時刻: {now_str}\nLINEとメールの疎通確認です。"
        print(m); notify_line(m); notify_mail("【FX】テスト通知", m); return

    private_guard()
    data = load_positions()
    # 外部データは待ち時間が支配的。必要なぶんを最初にまとめて並列取得しておく。
    open_pos_list = [p for p in data.get("positions", []) if p.get("status", "open") == "open"]
    market_open, ticker = warm_up(list(SYMBOLS) + [p.get("symbol") for p in open_pos_list])
    # 保有ポジションが別モードなら、その足も先に取っておく（監視で使うため）
    other = {pos_mode(p) for p in open_pos_list} - {MODE}
    for m in other:
        with use_mode(m):
            warm_up([p["symbol"] for p in open_pos_list if pos_mode(p) == m and p.get("symbol")])
    # 売値/買値を5分ごとに覚えておく。足(BID)だけでは、スプレッドが開いて売値が
    # 下がったのか、相場そのものが下げたのかを区別できないため。
    if market_open and ticker:
        try:
            record_quotes(ticker)
        except Exception as e:
            warn(f"売値/買値の履歴を残せませんでした: {e}", tag="quote-rec", surface=False)
    global _GOTOBI, _GOTOBI_NEXT, _MARGIN, _CARRY, _EVI_TAB, _HELD_RISK
    _EVI.clear(); _ENTRY_ST.clear(); _PREV_EVI.clear()
    for x in (read_status() or {}).get("pairs") or []:
        e = ((x.get("evi") or {}).get(MODE) or {}).get("buy" if x.get("signal") == "買い" else "sell")
        if x.get("signal") and e:
            _PREV_EVI[x.get("symbol")] = to_line(e)
    try:
        _EVI_TAB = load_evidence()
    except Exception as e:
        _EVI_TAB = None
        warn(f"根拠の表を読めませんでした: {e}", tag="evidence")
    try:
        _CARRY = load_carry()
    except Exception as e:
        _CARRY = carry_margin(None, None)
        warn(f"Carry Naviの建玉を合算できませんでした: {e}", tag="carry", surface=False)
    _HELD_RISK = side_risk_yen(data, skip_gotobi=True)
    try:
        _MARGIN = margin_tick(data, ticker, market_open)
    except Exception as e:
        _MARGIN = None
        warn(f"証拠金維持率を出せませんでした: {e}", tag="margin", surface=False)
    try:
        _now = datetime.datetime.now(JST)
        _GOTOBI = gotobi_tick(_now, ticker, market_open)
        ensure_gotobi_days(_now.date())
        _nd = next_gotobi(_now.date() + datetime.timedelta(days=1 if _now.hour >= 10 else 0))
        _sk = [x.isoformat() for x in gotobi_skipped(_now.date())]
        _GOTOBI_NEXT = dict(gotobi_plan(ticker, alone=bool(_nd and _nd > _now.date())), date=_nd.isoformat(), skipped=_sk) if _nd else None
    except Exception as e:
        _GOTOBI = _GOTOBI_NEXT = None
        warn(f"五十日の通知を作れませんでした: {e}", tag="gotobi")
    prev_stats = load_prev_stats()
    prev_state = load_prev_state()
    prev_signals = load_prev_signals()
    stats = gather_stats(prev_stats)
    m1, c1 = auto_set_levels(data)
    try:
        stamp_new_entries(data)   # 新規ポジションを記録簿へ追記（削除されても残る）
    except Exception as e:
        print(f"[WARN] エントリー記録簿の追記に失敗: {e}", file=sys.stderr)
    m2_mail, m2_line, advice_map, pos_events = check_positions(data, ticker, prev_state, stats=stats,
                                                              market_open=market_open)
    if c1:  # positions.jsonの書込はauto_set（新規autoのTP/SL設定）時のみ＝競合を最小化
        save_positions(data)
    if ticker:
        notify, sig_events = build_status(ticker, data, market_open, stats, advice_map, prev_signals)
    else:
        # 価格が1件も取れない回に status.json を書き換えると、画面から価格も保有ポジションも
        # 消えてしまう（bid/ask=null・open_positions=[]）。前回の内容を残し、次回実行で作り直す。
        notify, sig_events = [], []
        warn("価格取得に失敗。status.jsonは更新せず前回の表示を維持する（次回再生成）", tag="skip-status")
        save_degraded_status()   # 表示内容は残したまま「今おかしい」ことだけ画面に伝える
    # 副通知（運用モード以外の参考シグナル）。運用モードの判定には触れない。
    sub_parts, sub_events = [], []
    try:
        sub_parts, sub_events = sub_mode_signals(data)
    except Exception as e:
        warn(f"副通知の作成に失敗: {e}", tag="sub", surface=False)
    if market_open:
        save_seen()                # 合図が最後に見えた時刻（再通知の判定に使う）
    # 前向き検証の決着判定。通知の可否とは無関係なので、通知が無い回でも必ず通す。
    try:
        resolve_forward()
    except Exception as e:
        warn(f"前向き検証の判定に失敗: {e}", tag="fwd", surface=False)
    # m1=推奨レベル設定（情報）, m2=保有中の利確/損切り/利確検討（要判断）, notify=エントリーシグナル
    # LINE: 無料枠オーバー中(LINE_ENABLED=False)は一切送らない。Trueでも保有中の最重要(take/cut)だけ。
    # LINE: シグナル通知＋mtf建玉の根拠の変化（NOTIFY_BASIS_TO_LINE）。利確/損切りはメールだけ（OCO運用のため）。
    line_parts = ((([t for t in notify if entry_to_line(t)] if NOTIFY_ENTRY_TO_LINE else [])
                   + (list(sub_parts) if (NOTIFY_ENTRY_TO_LINE and NOTIFY_SUB_TO_LINE) else [])
                   + [t for k, t in m2_line
                      if (k == "basis" and NOTIFY_BASIS_TO_LINE) or (k == "pos" and NOTIFY_POSITION_TO_LINE)
                      or (k == "exit" and NOTIFY_EXIT_TO_LINE)])
                  if LINE_ENABLED else [])
    # メール: 推奨レベル設定 + 保有監視(利確/損切り/利確検討) + エントリー、すべて送る。
    mail_parts = (list(m1) + list(m2_mail)
                  + ((list(notify) + list(sub_parts)) if NOTIFY_ENTRY_TO_MAIL else []))

    if not market_open:
        print(f"[INFO] {now_str} 市場クローズ（エントリー判定スキップ）")
    # 大事な通知（🔒・根拠の変化）のうち今回LINEに乗せるもの。送れなかった時の控えにする。
    important = ([t for k, t in m2_line if (k == "basis" and NOTIFY_BASIS_TO_LINE)
                  or (k == "exit" and NOTIFY_EXIT_TO_LINE)] if LINE_ENABLED else [])
    pending = load_line_pending() if LINE_ENABLED else []
    # 削除・決済した建玉の🔒は送り直さない（メールには元の通知が届いている）
    pending = [x for x in pending if pending_still_held(x["text"], (data or {}).get("positions"))]
    if pending:
        have = set(line_parts)
        resend = [("（再送・前回はLINEに届きませんでした）\n" + x["text"]) for x in pending
                  if x["text"] not in have]
        line_parts = list(resend) + list(line_parts)
    if not (line_parts or mail_parts):
        print(f"[INFO] {now_str} 通知なし（mode={MODE}）。"); return
    subject = mail_subject(sig_events, pos_events, len(m1))
    # 急落注意日に合図を送る時は、件名の先頭とLINEのいちばん上に目立つ注意を置く
    _alert = crash_alert() if (market_open and (notify or sub_parts)) else None
    if _alert:
        subject = subject.replace(f"【FX/{MODE}】",
                                  f"【FX/{MODE}】{'🚨🚨' if _alert['night'] else '🚨'}急落注意日 / ", 1)
    # 1行目に要約を置く。LINEの通知プレビューとメール件名の両方が中身で分かるようになる。
    head = f"{subject[len(f'【FX/{MODE}】'):]}\n📊 FX通知 [{MODE}] {now_str}\n\n"
    tail = "\n\n※過去の実績で、これからの利益を約束するものではありません。" if _EVI_TAB else \
           "\n\n※スコアは目安です。最適値の保証ではなく自己責任で。"
    # エントリーの合図がある回だけ、株の地合い（株オラクル・GLOBE ORACLE）を2行添える。判定には使わない。
    if market_open and (notify or sub_parts):
        tail = xmarket_note() + tail
    if line_parts and LINE_ENABLED and os.environ.get("LINE_CHANNEL_ACCESS_TOKEN"):
        q = check_line_quota()
        line_parts, held_back = line_reserve_filter(line_parts, important, q)
        if held_back:
            warn(f"LINEの今月の残りが{q[1] - q[0]}通のため、エントリーと参考の合図はメールだけにしています"
                 f"（🔒利益を守る通知と根拠の変化は引き続きLINEへ）", tag="line-reserve")
        else:
            # 1日の配分を超えたら、その日のエントリーの合図はメールだけ（月末まで枠を残すため）
            b = line_day_budget(load_line_quota())
            if b and not b["entry_ok"]:
                keep = [t for t in line_parts if t in set(important) or t.startswith("（再送")]
                if len(keep) < len(line_parts):
                    warn(f"今日のLINEの配分（{b['budget']}通）を使い切ったため、今日のエントリーの合図は"
                         f"メールだけにしています（🔒利益を守る・根拠の変化はLINEへ）", tag="line-budget",
                         surface=False)
                line_parts = keep
    if line_parts:
        plog("[LINE]\n" + "\n\n".join(line_parts))
        # 注意はエントリーの合図をLINEに載せる時だけ（🔒だけの回には付けない）
        _ban = crash_banner(_alert) if (_alert and any(t in notify or t in sub_parts for t in line_parts)) else ""
        sent = notify_line(head + _ban + "\n\n".join(line_parts) + tail)
        if sent:
            save_line_pending([])
            check_line_quota()
        elif LINE_ENABLED and os.environ.get("LINE_CHANNEL_ACCESS_TOKEN"):
            now_ts = int(datetime.datetime.now(JST).timestamp())
            keep = {x["text"]: x for x in pending}
            for t in important:
                keep.setdefault(t, {"text": t, "at": now_ts})
            save_line_pending(list(keep.values()))
    if mail_parts:
        mail_ok = notify_mail(subject, head + crash_banner(_alert) + "\n\n".join(mail_parts) + tail)
        if not mail_ok:
            # 送れなかった「2倍超」は、次の回にもう一度知らせる（状態を元に戻す）
            fresh = [i for i, a in (advice_map or {}).items()
                     if a.get("overstay") and not (prev_state.get(i) or {}).get("overstay")]
            revert_overstay(fresh)
    # 送信で出た警告を画面へ回す（送れていないことに気づけるように）
    flush_warnings_to_status()


if __name__ == "__main__":
    main()
