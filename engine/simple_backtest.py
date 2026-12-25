#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""今のアプリのシグナル判定を、過去1〜2年のGMOのデータで試すシンプルなバックテスト。

使い方:
  python engine/simple_backtest.py                                   # USD/JPY・上位足フォロー・2年
  python engine/simple_backtest.py --symbols USD_JPY,GBP_JPY --mode swing --years 1
  python engine/simple_backtest.py --mode day --slip 0.3 --csv trades.csv --md report.md

出す物: 勝率・プロフィットファクター・最大ドローダウンなどの成績表、時間帯別の損益、一番負けている条件
判定  : アプリ本体(fx_signal.py)の関数をそのまま呼ぶ。このファイルに売買ルールは書かない（書き写すとずれるため）
データ: GMOコイン 外国為替FX の公開API（15分足・BID。2023-10-28 から取れる）。1時間足・4時間足は15分足をまとめて作る
        一度取った日は .gmo_cache/ に貯めるので、2回目からは速い
単位  : R = 1回の損切り額を1とした損益。円は「1回の損切りを --risk-yen 円にそろえた場合」
入れていない物: 重要指標の前後の見送り、資金・保有中の重複による見送り、スワップ、「TPを伸ばす」
早朝  : 6〜8時台に建てる取引は数えない（--early で数える）。本番の記録(2026-11-20〜12-26)では、この時間はスプレッドが中央値5〜16pipsまで
        開き、アプリが合図のほぼ100%を見送っている。数えると、実際には取れない利益で成績が良く見える
"""
import argparse, csv, datetime, json, math, os, random, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fx_signal as F

CACHE = os.path.join(HERE, "..", ".gmo_cache")
FIRST = datetime.date(2023, 10, 28)                    # これより前はGMOのAPIに無い
WD = "月火水木金土日"
EARLY = (6, 7, 8)                                      # 建てない時間(JST)
SHUFFLES = 200                                         # 「偶然でもこれくらい悪い条件は出るか」を見る並べ替えの回数
M15, H1, H4 = 900000, 3600000, 14400000


# ---------- データ ----------
class Gmo:
    """15分足だけをGMOから取り、アプリが欲しがる足（15分・1時間・4時間）にして渡す。"""

    def __init__(self, cache=CACHE, get=None, gap=0.17):
        self.dir, self.get, self.gap, self.mem = cache, get or self._api, gap, {}
        self.lock, self.next = threading.Lock(), 0.0

    def _wait(self):
        """全部のスレッド合わせて、公開APIの回数制限にかからない速さ（1秒に約6回）にそろえる。"""
        with self.lock:
            now = time.time(); at = max(now, self.next); self.next = at + self.gap
        time.sleep(at - now)

    def _api(self, sym, key):
        new = key == datetime.datetime.now(F.JST).strftime("%Y%m%d")      # 今日の分は、まだ無い時間帯がある（エラーではない）
        for n in range(1 if new else 4):
            time.sleep(n); self._wait()
            j = F.api_get("/klines", {"symbol": sym, "priceType": "BID", "interval": "15min", "date": key}, retries=1, quiet=True)
            if j is not None:
                return [[int(k["openTime"]), float(k["high"]), float(k["low"]), float(k["close"])] for k in j.get("data") or []]
        return [] if new else None

    def load(self, sym, start, end):
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, f"{sym}_15min.json")
        try:
            with open(path, encoding="utf-8") as f:
                days = json.load(f)
        except (OSError, ValueError):
            days = {}
        today = datetime.datetime.now(F.JST).date()
        want = [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]
        want = [d for d in want if d.weekday() != 6 and (d.strftime("%Y%m%d") not in days or d >= today - datetime.timedelta(days=1))]
        bad = 0

        def save():
            tmp = f"{path}.{os.getpid()}.tmp"                  # 同時に2つ動かしても壊れないように
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(days, f)
            os.replace(tmp, path)
        with ThreadPoolExecutor(max_workers=8) as ex:
            keys = [d.strftime("%Y%m%d") for d in want]
            for i, (k, r) in enumerate(zip(keys, ex.map(lambda k: self.get(sym, k), keys)), 1):
                if r is None:
                    bad += 1
                else:
                    days[k] = r
                if i % 200 == 0 or i == len(keys):              # 途中で止めても、続きから取れる
                    save(); print(f"  {sym} データ取得 {i}/{len(keys)}日", file=sys.stderr, flush=True)
        if bad:
            print(f"[注意] {sym}: {bad}日ぶんを取れませんでした。結果はその日を除いた物です", file=sys.stderr)
        bars = {}
        for d in days.values():
            for t, h, l, c in (d or []):
                bars[t] = (h, l, c)
        self.mem[sym] = self._tables(bars)
        return bars

    @staticmethod
    def _tables(bars):
        """{(足, 日付や年): {開始ms: (高, 安, 終)}}。日付はアプリと同じJST。"""
        out = {}
        for iv, step in (("15min", M15), ("1hour", H1), ("4hour", H4)):
            g = {}
            for t in sorted(bars):
                h, l, c = bars[t]; b = t - t % step; p = g.get(b)
                g[b] = (h, l, c) if p is None else (max(p[0], h), min(p[1], l), c)
            for b, v in g.items():
                d = datetime.datetime.fromtimestamp(b / 1000, F.JST)
                out.setdefault((iv, str(d.year) if step == H4 else d.strftime("%Y%m%d")), {})[b] = v
        return out

    def klines_day(self, symbol, datestr, interval=None):
        return self.mem[symbol].get((interval or F.P["interval"], datestr), {})


# ---------- 取引を作る ----------
def adx_band(v):
    return "ADX20未満" if v < 20 else "ADX20-30" if v < 30 else "ADX30-40" if v < 40 else "ADX40以上"


def run(src, symbols, mode, start, slip=0.0, early=False):
    """アプリの判定で取引を作る。戻り値は1件ずつの辞書（時刻順）。"""
    import evidence as V
    tab = F.load_evidence() or {}
    days = (F._stats_today() - start).days + 1
    first = int(datetime.datetime.combine(start, datetime.time(), F.JST).timestamp() * 1000)
    trades = []

    def grade(sym, times, oh, i, d):
        """建てた時の根拠の点数。本番と同じ関数に、その時点までの足だけを渡す。"""
        keep, V.bars = V.bars, lambda *a: (times[max(0, i - 399):i + 1], oh[max(0, i - 399):i + 1])
        try:
            return V.judge(tab, mode, V.raw(F, sym), d) or {}
        finally:
            V.bars = keep

    def sink(sym, times, oh, closes, i, side, entry, tp, sl, sl_pips, ind, sim, cand, cost, _days, bar_min):
        if times[i] < first:
            return
        at = datetime.datetime.fromtimestamp(times[i] / 1000 + bar_min * 60, F.JST)
        if at.hour in EARLY and not early:
            return
        d = 1 if side == "買い" else -1
        ev = grade(sym, times, oh, i, d)
        if mode == "mtf":                               # 根拠A=🟡でも保有 / それ以外=🟡で売却（アプリの今の決まり）
            r = sim.get("advice" if ev.get("g") == "A" else "advice_watch")
        else:                                           # デイ・スイング=建値へ上げてから追いかける
            r = cand.get(F.EXIT_RULE[mode])
        if r is None:                                   # まだ決着していない最後の取引
            return
        cost += slip / sl_pips
        trades.append({"t": int(at.timestamp() * 1000), "日時": at.strftime("%Y-%m-%d %H:%M"), "通貨": sym.replace("_", "/"), "売買": side,
                       "建値": round(entry, 3), "SL幅": round(sl_pips, 1), "R": round(r - cost, 4),
                       "時刻": f"{at.hour:02d}時台", "時間帯": F.session_of_hour(at.hour), "曜日": WD[at.weekday()] + "曜",
                       "勢い": adx_band(ind["adx"][i][0]),
                       "根拠": {"A": "点数80以上", "B": "点数50-79", "C": "点数50未満"}.get(ev.get("g"), "点数なし"),
                       "コスト": "コスト重い(5%以上)" if cost >= 0.05 else "コスト軽い",
                       "通知": {"win": "🟢", "even": "🟡", "lose": "🔴"}.get(ev.get("st"), "-"),
                       "停止時間": F.session_block_reason(mode, at) is not None})
    keep = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, F.STATS_DAYS, F.STATS_MAX_BARS, F.ENTRY_SINK)
    F.klines_day = src.klines_day
    F.MODE, F.P = mode, F.PARAMS[mode]
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: days for m in F.PARAMS}; F.STATS_MAX_BARS = {m: 10 ** 8 for m in F.PARAMS}
    F.ENTRY_SINK = sink
    try:
        for s in symbols:
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
            F.compute_signal_stats(s)
    finally:
        F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, F.STATS_DAYS, F.STATS_MAX_BARS, F.ENTRY_SINK = keep
    return sorted(trades, key=lambda x: x["t"])


# ---------- 成績 ----------
def stats(tr):
    """勝率・PF・最大ドローダウンなど。R は控除後。"""
    x = [t["R"] for t in tr]; n = len(x)
    if not n:
        return {"n": 0}
    win, loss = [v for v in x if v > 0], [v for v in x if v <= 0]
    eq = peak = dd = 0.0; run_ = worst = 0
    for v in x:
        eq += v; peak = max(peak, eq); dd = max(dd, peak - eq)
        run_ = run_ + 1 if v <= 0 else 0; worst = max(worst, run_)
    m = eq / n; sd = math.sqrt(sum((v - m) ** 2 for v in x) / (n - 1)) if n > 1 else 0.0
    ls = -sum(loss)
    return {"n": n, "win": len(win) / n * 100, "pf": sum(win) / ls if ls > 0 else None, "avg": m, "total": eq, "dd": dd, "streak": worst,
            "avg_win": sum(win) / len(win) if win else 0.0, "avg_loss": sum(loss) / len(loss) if loss else 0.0,
            "err": 1.96 * sd / math.sqrt(n) if n > 1 else None, "sqn": m / sd * math.sqrt(n) if sd else 0.0}


DIMS = ("時間帯", "曜日", "売買", "通貨", "勢い", "根拠", "コスト")


def conditions(tr, min_n):
    """条件（1つ、または2つの組み合わせ）ごとの成績。負けの合計が大きい順。"""
    mid = tr[len(tr) // 2]["t"] if tr else 0
    pos = {id(t): i for i, t in enumerate(tr)}
    dims = [d for d in DIMS if len({t[d] for t in tr}) > 1]
    keys = [(d,) for d in dims + ["時刻"]] + [(a, b) for i, a in enumerate(dims) for b in dims[i + 1:]]
    out = []
    for k in keys:
        g = {}
        for t in tr:
            g.setdefault(tuple(t[d] for d in k), []).append(t)
        for v, xs in g.items():
            if len(xs) < min_n or len(xs) > len(tr) * 0.9:
                continue
            s = stats(xs); h = [stats([t for t in xs if (t["t"] >= mid) == b]) for b in (False, True)]
            s.update(name=" × ".join(v), size=len(k), h=[a.get("avg") for a in h])
            s["both"] = all(a is not None and a < 0 for a in s["h"])
            s["idx"] = [pos[id(t)] for t in xs]
            out.append(s)
    # 条件をたくさん見比べると、中身が無くても「一番悪い条件」は必ずできる。損益を並べ替えて同じことを繰り返し、
    # 偶然でできる一番悪い条件の95%よりさらに悪い物だけを「負けが確か」とする
    x = [t["R"] for t in tr]; r = random.Random(1); low = []
    z = lambda s, v: (sum(v[i] for i in s["idx"]) / s["n"] - mean) / (sd / math.sqrt(s["n"])) if sd else 0.0
    if out:
        mean = sum(x) / len(x); sd = math.sqrt(sum((v - mean) ** 2 for v in x) / len(x))
        for s in out:
            s["z"] = z(s, x)
        for _ in range(SHUFFLES):
            v = x[:]; r.shuffle(v); low.append(min(z(s, v) for s in out))
        cut = sorted(low)[int(SHUFFLES * 0.05)]
        for s in out:
            s["sure"] = s["z"] < cut and s["both"] and s["avg"] + s["err"] < 0
    return sorted(out, key=lambda s: s["total"])


# ---------- 表示 ----------
def yen(r, risk):
    return f"{r * risk:+,.0f}円"


def table(head, rows):
    return "| " + " | ".join(head) + " |\n|" + "---|" * len(head) + "\n" + "\n".join("| " + " | ".join(str(c) for c in r) + " |" for r in rows)


def cells(s, risk):
    return [s["n"], f"{s['win']:.0f}%", f"{s['pf']:.2f}" if s["pf"] is not None else "-", f"{s['avg']:+.3f}R", yen(s["total"], risk)]


def report(tr, a, start, end):
    risk = a.risk_yen; s = stats(tr); label = F.MODE_LABEL[a.mode]
    o = [f"# バックテスト: {label} / {', '.join(x.replace('_', '/') for x in a.symbols)}",
         f"{start} 〜 {end}、スプレッド控除後" + (f"＋追加コスト{a.slip}pips" if a.slip else "") + ("。" if getattr(a, "early", False) else "。6〜8時台は、スプレッドが開いてアプリも見送るので除外。") + f"円は1回の損切りを{risk:,}円にそろえた場合\n"]
    if not s["n"]:
        return "\n".join(o + ["取引がありませんでした。"])
    even = 100 * -s["avg_loss"] / (s["avg_win"] - s["avg_loss"]) if s["avg_win"] > s["avg_loss"] else 0
    judge = "勝ち（誤差を引いてもプラス）" if s["avg"] - (s["err"] or 9) > 0 else "負け（誤差を引いてもマイナス）" if s["avg"] + (s["err"] or 9) < 0 else "五分五分（誤差の範囲）"
    o += ["## 成績", table(["項目", "値"], [
        ["取引回数", f"{s['n']}回"], ["勝率", f"{s['win']:.1f}%（{even:.1f}%で収支トントン）"], ["プロフィットファクター", f"{s['pf']:.2f}" if s["pf"] else "-"],
        ["合計損益", f"{s['total']:+.1f}R（{yen(s['total'], risk)}）"], ["1回の平均", f"{s['avg']:+.3f}R ± {s['err'] or 0:.3f}"],
        ["最大ドローダウン", f"{s['dd']:.1f}R（{s['dd'] * risk:,.0f}円）"], ["平均の勝ち / 負け", f"{s['avg_win']:+.2f}R / {s['avg_loss']:+.2f}R"],
        ["最大連敗", f"{s['streak']}回"], ["SQN（1.6以上で良い）", f"{s['sqn']:.2f}"], ["判定", f"**{judge}**"]]), ""]
    H = ["条件", "回数", "勝率", "PF", "1回平均", "合計"]

    def by(title, key, order=None):
        g = {}
        for t in tr:
            g.setdefault(t[key], []).append(t)
        return [f"## {title}", table(H, [[k, *cells(stats(g[k]), risk)] for k in (order or sorted(g)) if k in g]), ""]
    o += by("時間帯別の損益", "時間帯", F.SESSIONS) + by("時刻別の損益（建てた時刻）", "時刻") + by("曜日別", "曜日", [w + "曜" for w in WD])
    o += by("売買別", "売買") + by("勢い（ADX）別", "勢い") + by("アプリの点数別", "根拠")
    if len(a.symbols) > 1:
        o += by("通貨別", "通貨")
    c = conditions(tr, a.min_n); bad = [x for x in c if x["total"] < 0]
    one, two = [x for x in bad if x["size"] == 1][:5], [x for x in bad if x["size"] == 2][:5]
    show = lambda xs: table(H + ["前半→後半", "確からしさ"], [[x["name"], *cells(x, risk), "→".join("-" if v is None else f"{v:+.2f}" for v in x["h"]),
                                                    "◎ 負けが確か" if x["sure"] and x["both"] else "○ 前半も後半も負け" if x["both"] else "△ 片方だけ"] for x in xs])
    o += ["## 一番負けている条件", "合計の負けが大きい順。" + f"{a.min_n}回以上あった条件だけ。"]
    if not bad:
        o += ["負け越している条件はありませんでした。"]
    else:
        o += ["", "**1つの条件**", show(one), ""] + (["**2つの条件の組み合わせ**", show(two), ""] if two else [])
        firm = [x for x in bad if x["sure"] and x["both"]]
        w = (firm or bad)[0]
        whole = s["avg"] + (s["err"] or 9) < 0
        o += [f"→ **{w['name']}**: {w['n']}回で{yen(w['total'], risk)}。" + ("前半も後半も負けていて、偶然では説明しにくい負けです。" if firm else "ただし、これだけ条件を見比べれば偶然でも出る程度の負けです。"
                 + ("条件ではなく、このモード全体が負けています。" if whole else "はっきり負けている条件は見つかりませんでした。"))
              + f" この分を除くと、残り{s['n'] - w['n']}回の合計は{yen(s['total'] - w['total'], risk)}です。"]
    o += ["", f"※{len(c)}通りの条件を見比べました。◎＝損益を{SHUFFLES}回並べ替えても、ここまで悪い条件は95%の回で出なかった物。"
          + "◎でも、使う前に別の期間で確かめてください。"]
    return "\n".join(o)


def main(argv=None):
    p = argparse.ArgumentParser(description="今のアプリのシグナル判定を、過去1〜2年で試す")
    p.add_argument("--symbols", default="USD_JPY", help="カンマ区切り。all で4通貨")
    p.add_argument("--mode", default="mtf", choices=["mtf", "day", "swing"], help="mtf=上位足フォロー")
    p.add_argument("--years", type=float, default=2.0)
    p.add_argument("--risk-yen", type=int, default=1000, help="1回の損切り額（円の表示に使う）")
    p.add_argument("--slip", type=float, default=0.0, help="スプレッドとは別に、1回ごとに引く pips")
    p.add_argument("--min-n", type=int, default=30, help="条件別の表に出す最低の回数")
    p.add_argument("--early", action="store_true", help="6〜8時台に建てる取引も数える（実際には取れない利益が混ざる）")
    p.add_argument("--csv", help="取引の一覧を書き出すファイル")
    p.add_argument("--md", help="結果を書き出すファイル")
    a = p.parse_args(argv)
    a.symbols = list(F.SYMBOLS) if a.symbols == "all" else [x.strip().upper().replace("/", "_") for x in a.symbols.split(",") if x.strip()]
    wrong = [x for x in a.symbols if x not in F.SYMBOLS]
    if wrong:
        p.error(f"使える通貨は {', '.join(F.SYMBOLS)} です（{', '.join(wrong)} は不可）")
    end = datetime.datetime.now(F.JST).date()
    start = max(end - datetime.timedelta(days=round(365.25 * a.years)), FIRST + datetime.timedelta(days=40))
    src = Gmo()
    for s in a.symbols:
        src.load(s, start - datetime.timedelta(days=40), end)      # 平均線の準備に40日多く取る
    tr = run(src, a.symbols, a.mode, start, a.slip, a.early)
    text = report(tr, a, start, end)
    print(text)
    if a.md:
        with open(a.md, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    if a.csv and tr:
        with open(a.csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=[k for k in tr[0] if k != "t"], extrasaction="ignore"); w.writeheader(); w.writerows(tr)
    return tr


if __name__ == "__main__":
    main()
