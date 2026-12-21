#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「FXスイングトレードのエントリー根拠まとめ」（2026-12-21 に受け取った文書）を、23年ぶんの1分足で確かめる。

【事前登録 2026-12-21。結果を見る前にコミット。後から変えない。1回だけ回す】
  文書の根拠を、そのまま機械で判定できる形にした。数字（期間・本数・倍率）はよく使われる既定値で、データを見て選んでいない。
  足: デューカスコピーの売値(BID)1分足から 1時間足・4時間足・日足を作る（日足は JST 7:00 区切り）。上位足は確定した足だけを使う
  ■ 上位足の向き（マルチタイムフレームの一致）: 2つとも同じ向きの時だけ、その向きに入る
     日足  : 上 = 終値 > EMA50 かつ EMA20 > EMA50（下はその逆）
     4時間足: 上 = 終値 > EMA20 > EMA50（パーフェクトオーダー。下はその逆）
  ■ 仮説H1（押し目買い・戻り売り）: 1時間足で、
     押し目 = 直近6本のどれかの安値が、その足の EMA20 以下まで下げた
     確定足 = 今の足が 終値 > EMA20・陽線・終値 > 1本前の高値（売りは全部逆）
  ■ 仮説H2（ブレイクアウトと確定足）: 1時間足の終値が直前48本（約2日）の高値を上抜け、陽線（売りは逆）
  ■ 共通の補助指標: 1時間足の MACD(12,26,9) のヒストグラムが、買いなら > 0・売りなら < 0
  ■ 損切り（根拠が崩れる場所）: 買いは直近12本の安値、売りは直近12本の高値
     その幅が 1時間足 ATR(14) の 0.5倍未満（狭すぎる）か 3倍超（広すぎる）なら見送る
  ■ 利確（リスクリワード 1:2）: 損切り幅の2倍
  ■ レジサポ（目標までに壁が無いか）: 買いは合図の足より前の120本（約5日）の高値が「入値より上で利確より下」にあれば見送る（売りは安値で逆）
  ■ 約定: 確定足の次の1時間足の始値で入る。以後の1時間足で、損切りと利確に同じ足で両方届いたら損切りが先とみなす。
     窓を開けて損切り（利確）の先から始まった足は、その足の始値で決済（週末の窓も同じ）。240本（約10営業日）で届かなければその足の終値で決済
     1通貨につき同時に1つまで（決済するまで次は入らない）
  ■ コスト: GMOの公表スプレッド（USD 0.2・EUR 0.4・GBP 0.9・AUD 0.5銭）を1回ぶん引く。スワップは入れない（売買別の成績を並べる）
  ■ 期間・通貨: 2003-11-28〜2026-11-27、USD/JPY・EUR/JPY・GBP/JPY・AUD/JPY（4通貨まとめて判定）
  【勝ち確定】仮説ごとに、次の全部がそろった時だけ:
     1) 1回あたりR（コスト後）の95%区間（週ごとの塊で頑健にしたもの）の下限 > 0
     2) 前半・後半（時刻の中央で分ける）とも平均 > 0
     3) 直近5年（2021-11-29〜）の平均 > 0
     4) 片側p値（平均>0）を H1・H2 の2つで Holm 補正して < 0.05
  参考（判定には使わない）: 追加コスト +0.5銭、売買別、通貨別、年別、米雇用統計の日（毎月第1金曜）を除いた場合
  確かめられないこと: 要人発言・FOMC・日銀などの日付（23年分の正確な一覧が無い）、スワップ、税（制度の話で、検証の対象ではない）
"""
import datetime, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

JST = datetime.timezone(datetime.timedelta(hours=9))
SYMS = ("USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY")
SPREAD = {"USD_JPY": 0.2, "EUR_JPY": 0.4, "GBP_JPY": 0.9, "AUD_JPY": 0.5}
PIP = 0.01
FROM, TO = datetime.date(2003, 11, 28), datetime.date(2026, 11, 27)
RECENT_FROM = datetime.date(2021, 11, 29)
H = 3600000
PULL_BARS, SWING_BARS, BREAK_BARS, ROOM_BARS = 6, 12, 48, 120
SL_ATR_MIN, SL_ATR_MAX, RR, MAX_HOLD = 0.5, 3.0, 2.0, 240
STRESS_PIPS = 0.5


# ---------- 足と指標 ----------
def hour_bars(src, sym, start=FROM, end=TO):
    """1分足 → 1時間足 [(開始ms, 始, 高, 安, 終)]。"""
    out, cur = [], None
    d = start - datetime.timedelta(days=1)
    while d <= end:
        for t, o, h, l, c, *_ in src.minutes(sym, d):
            b = t - t % H
            if cur and cur[0] == b:
                cur[2] = max(cur[2], h); cur[3] = min(cur[3], l); cur[4] = c
            else:
                if cur:
                    out.append(tuple(cur))
                cur = [b, o, h, l, c]
        d += datetime.timedelta(days=1)
    if cur:
        out.append(tuple(cur))
    return out


def group(bars, key):
    """1時間足をまとめて上の足にする。key(開始ms) が同じものを1本に。戻り値 [(key, 終了ms, 始, 高, 安, 終)]。"""
    out = []
    for b in bars:
        k = key(b[0])
        if out and out[-1][0] == k:
            _, _, o, h, l, _ = out[-1]
            out[-1] = (k, b[0] + H, o, max(h, b[2]), min(l, b[3]), b[4])
        else:
            out.append((k, b[0] + H, b[1], b[2], b[3], b[4]))
    return out


def key_4h(t):
    return t // (4 * H)


def key_day(t):
    return (t + 2 * H) // (24 * H)        # UTC 22:00 区切り（JST 7:00）


def ema(xs, n):
    out, e, k = [], None, 2 / (n + 1)
    for i, x in enumerate(xs):
        if i + 1 < n:
            out.append(None); continue
        e = sum(xs[i + 1 - n:i + 1]) / n if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def atr(bars, n=14):
    out, prev, a = [], None, None
    for i, (_, o, h, l, c) in enumerate(bars):
        tr = h - l if prev is None else max(h - l, abs(h - prev), abs(l - prev))
        prev = c
        if i + 1 < n:
            out.append(None); a = (a or 0) + tr; continue
        a = (a + tr) / n if i + 1 == n else (a * (n - 1) + tr) / n
        out.append(a)
    return out


def macd_hist(closes):
    f, s = ema(closes, 12), ema(closes, 26)
    line = [None if a is None or b is None else a - b for a, b in zip(f, s)]
    vals = [x for x in line if x is not None]
    sig = ema(vals, 9)
    out, j = [], 0
    for x in line:
        if x is None:
            out.append(None); continue
        out.append(None if sig[j] is None else x - sig[j]); j += 1
    return out


def trend_series(big):
    """上の足の [(key, 終了ms, ...)] → 各足の終了時点の向き（+1/-1/0）。kind は 'day' か '4h'。"""
    closes = [b[5] for b in big]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    return closes, e20, e50


def htf_dir(big, kind):
    closes, e20, e50 = trend_series(big)
    out = []
    for c, a, b in zip(closes, e20, e50):
        if a is None or b is None:
            out.append(0)
        elif kind == "day":
            out.append(1 if (c > b and a > b) else -1 if (c < b and a < b) else 0)
        else:
            out.append(1 if c > a > b else -1 if c < a < b else 0)
    return [(b[1], d) for b, d in zip(big, out)]


def aligned_at(ends_dirs, t_end):
    """t_end（1時間足の終了ms）の時点で確定している一番新しい上の足の向き。"""
    import bisect
    ends = [e for e, _ in ends_dirs]
    i = bisect.bisect_right(ends, t_end) - 1
    return ends_dirs[i][1] if i >= 0 else 0


# ---------- 合図と約定 ----------
def signals(bars, hyp):
    """1時間足から合図 [(足の番号 i, 向き)] を出す。i の足が確定した時点の情報だけを使う。"""
    closes = [b[4] for b in bars]
    e20, at, mh = ema(closes, 20), atr(bars), macd_hist(closes)
    d_dirs = htf_dir(group(bars, key_day), "day")
    f_dirs = htf_dir(group(bars, key_4h), "4h")
    import bisect
    d_end, f_end = [e for e, _ in d_dirs], [e for e, _ in f_dirs]
    out = []
    start = max(ROOM_BARS, BREAK_BARS, SWING_BARS) + 1
    for i in range(start, len(bars) - 1):
        if e20[i] is None or at[i] is None or mh[i] is None:
            continue
        t_end = bars[i][0] + H
        di = bisect.bisect_right(d_end, t_end) - 1
        fi = bisect.bisect_right(f_end, t_end) - 1
        if di < 0 or fi < 0:
            continue
        side = d_dirs[di][1]
        if side == 0 or f_dirs[fi][1] != side:
            continue
        _, o, h, l, c = bars[i]
        if side > 0:
            if hyp == "H1":
                pulled = any(e20[j] is not None and bars[j][3] <= e20[j] for j in range(i - PULL_BARS + 1, i + 1))
                ok = pulled and c > e20[i] and c > o and c > bars[i - 1][2]
            else:
                ok = c > max(b[2] for b in bars[i - BREAK_BARS:i]) and c > o
            ok = ok and mh[i] > 0
        else:
            if hyp == "H1":
                pulled = any(e20[j] is not None and bars[j][2] >= e20[j] for j in range(i - PULL_BARS + 1, i + 1))
                ok = pulled and c < e20[i] and c < o and c < bars[i - 1][3]
            else:
                ok = c < min(b[3] for b in bars[i - BREAK_BARS:i]) and c < o
            ok = ok and mh[i] < 0
        if ok:
            out.append((i, side, at[i]))
    return out


def simulate(bars, sigs, spread_pips):
    """合図 → 取引 [(入った時刻ms, 向き, R(コスト前), コストR, 損切り幅pips, 決済の理由)]。同時に1つまで。"""
    trades, busy_until = [], -1
    for i, side, a in sigs:
        if i <= busy_until:
            continue
        e = bars[i + 1][1]
        lo = min(b[3] for b in bars[i - SWING_BARS + 1:i + 1])
        hi = max(b[2] for b in bars[i - SWING_BARS + 1:i + 1])
        sl = lo if side > 0 else hi
        dist = (e - sl) * side
        if dist <= 0 or dist < SL_ATR_MIN * a or dist > SL_ATR_MAX * a:
            continue
        tp = e + side * RR * dist
        room = bars[i - ROOM_BARS:i]            # 合図の足そのもののヒゲは壁に数えない（その前の120本）
        wall = max(b[2] for b in room) if side > 0 else min(b[3] for b in room)
        if (side > 0 and e < wall < tp) or (side < 0 and tp < wall < e):
            continue
        x, why, k = None, "time", i + 1
        for k in range(i + 1, min(len(bars), i + 1 + MAX_HOLD)):
            _, o, h, l, c = bars[k]
            if side > 0:
                if o <= sl: x, why = o, "sl"; break
                if l <= sl: x, why = sl, "sl"; break
                if o >= tp: x, why = o, "tp"; break
                if h >= tp: x, why = tp, "tp"; break
            else:
                if o >= sl: x, why = o, "sl"; break
                if h >= sl: x, why = sl, "sl"; break
                if o <= tp: x, why = o, "tp"; break
                if l <= tp: x, why = tp, "tp"; break
        if x is None:
            x = bars[k][4]
        busy_until = k
        dist_p = dist / PIP
        trades.append((bars[i + 1][0], side, round((x - e) * side / dist, 4), round(spread_pips / dist_p, 4),
                       round(dist_p, 1), why))
    return trades


# ---------- 判定 ----------
def _week(t):
    d = datetime.datetime.fromtimestamp(t / 1000, JST).date()
    y, w, _ = d.isocalendar()
    return f"{y}-{w:02d}"


def csum(rows):
    """rows = [(時刻ms, R)] → 平均と週ごとの塊で頑健な95%区間・片側p。"""
    n = len(rows)
    if n < 3:
        return None
    m = sum(r for _, r in rows) / n
    g = {}
    for t, r in rows:
        g.setdefault(_week(t), []).append(r - m)
    G = len(g)
    if G < 2:
        return None
    se = math.sqrt(sum(sum(v) ** 2 for v in g.values()) / n ** 2 * G / (G - 1))
    p = 0.5 * math.erfc((m / se if se else 0) / math.sqrt(2))
    wins = sum(1 for _, r in rows if r > 0)
    return {"n": n, "avg_r": round(m, 4), "ci_lo": round(m - 1.96 * se, 4), "ci_hi": round(m + 1.96 * se, 4),
            "p": p, "winrate": round(wins / n * 100), "sum_r": round(sum(r for _, r in rows), 1)}


def judge(trades, extra=0.0):
    """trades = [(通貨, 時刻ms, 向き, R, コストR, 損切りpips, 理由)] → 事前登録の4条件のうち1〜3と、p。"""
    rows = sorted((t, r - c - (extra / sl if sl else 0)) for _, t, _, r, c, sl, _ in trades)
    if len(rows) < 3:
        return {"confirmed_wo_holm": False, "all": None}
    mid = (rows[0][0] + rows[-1][0]) / 2
    rf = int(datetime.datetime(RECENT_FROM.year, RECENT_FROM.month, RECENT_FROM.day, tzinfo=JST).timestamp() * 1000)
    a = csum(rows)
    h1 = csum([x for x in rows if x[0] < mid])
    h2 = csum([x for x in rows if x[0] >= mid])
    rc = csum([x for x in rows if x[0] >= rf])
    ok = bool(a and h1 and h2 and rc and a["ci_lo"] > 0 and h1["avg_r"] > 0 and h2["avg_r"] > 0 and rc["avg_r"] > 0)
    return {"confirmed_wo_holm": ok, "all": a, "first_half": h1, "second_half": h2, "recent5": rc}


def holm(ps):
    items = sorted((p, k) for k, p in ps.items() if p is not None)
    m, out, run = len(items), {}, 0.0
    for i, (p, k) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def first_friday(t):
    d = datetime.datetime.fromtimestamp(t / 1000, JST).date()
    return d.weekday() == 4 and d.day <= 7


def report(by_hyp):
    """by_hyp = {"H1": trades, "H2": trades} → 判定と参考の表。"""
    res = {}
    for k, tr in by_hyp.items():
        j = judge(tr)
        j["stress_plus05"] = (judge(tr, STRESS_PIPS).get("all") or {})
        j["by_side"] = {("買い" if s > 0 else "売り"): judge([x for x in tr if x[2] == s]).get("all") for s in (1, -1)}
        j["by_symbol"] = {s: judge([x for x in tr if x[0] == s]).get("all") for s in SYMS}
        yrs = {}
        for x in tr:
            yrs.setdefault(str(datetime.datetime.fromtimestamp(x[1] / 1000, JST).year), []).append(x)
        j["by_year"] = {y: {"n": len(v), "avg_r": round(sum(r - c for _, _, _, r, c, _, _ in v) / len(v), 3)} for y, v in sorted(yrs.items())}
        j["ex_nfp_day"] = judge([x for x in tr if not first_friday(x[1])]).get("all")
        j["exit_mix"] = {w: sum(1 for x in tr if x[6] == w) for w in ("tp", "sl", "time")}
        j["avg_sl_pips"] = round(sum(x[5] for x in tr) / len(tr), 1) if tr else None
        res[k] = j
    adj = holm({k: (v.get("all") or {}).get("p") for k, v in res.items()})
    for k, v in res.items():
        v["p_holm"] = adj.get(k)
        v["confirmed"] = bool(v["confirmed_wo_holm"] and v["p_holm"] is not None and v["p_holm"] < 0.05)
        if v.get("all"):
            v["all"]["p"] = round(v["all"]["p"], 5)
        for kk in ("first_half", "second_half", "recent5", "stress_plus05"):
            if v.get(kk) and "p" in v[kk]:
                v[kk].pop("p")
        for grp in ("by_side", "by_symbol"):
            for s in (v.get(grp) or {}).values():
                if s and "p" in s:
                    s.pop("p")
        if v.get("ex_nfp_day"):
            v["ex_nfp_day"].pop("p", None)
    return res


# ---------- 入口 ----------
def main_compute():
    import dukascopy as D
    sym = os.environ.get("SD_SYMBOL", "USD_JPY")
    src = D.Source()
    bars = hour_bars(src, sym)
    out = {"symbol": sym, "bars": len(bars), "trades": {}}
    for hyp in ("H1", "H2"):
        tr = simulate(bars, signals(bars, hyp), SPREAD[sym])
        out["trades"][hyp] = [[sym, *x] for x in tr]
        rs = [x[2] - x[3] for x in tr]
        print(f"[{sym} {hyp}] {len(tr)}回 平均{(sum(rs) / len(rs) if rs else 0):+.3f}R", flush=True)
    with open(os.environ.get("SD_OUT") or f"sd_{sym}.json", "w", encoding="utf-8") as f:
        json.dump(out, f)


def merge(paths):
    by = {"H1": [], "H2": []}
    bars = {}
    for p in paths:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        bars[d["symbol"]] = d["bars"]
        for k in by:
            by[k].extend(tuple(x) for x in d["trades"].get(k, []))
    res = report(by)
    res["bars"] = bars
    res["generated_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    res["rule"] = ("事前登録（2026-12-21）: 日足・4時間足の向き一致＋1時間足の押し目(H1)/ブレイク(H2)の確定足＋MACD、"
                   "損切り=直近12本の安値/高値(ATR0.5〜3倍)、利確=2R、壁があれば見送り。4通貨23年。"
                   "週の塊で頑健な95%区間の下限>0・前半後半>0・直近5年>0・Holm補正p<0.05で勝ち確定")
    path = os.path.join(HERE, "..", "data", "backtest.json")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["swing_doc"] = res
    import fx_signal as F
    F.write_json(path, bt)
    for k in ("H1", "H2"):
        v = res[k]
        a = v.get("all") or {}
        print(f"[{k}] {'勝ち確定' if v['confirmed'] else '確定せず'} {a.get('n')}回 平均{a.get('avg_r')}R "
              f"[{a.get('ci_lo')}〜{a.get('ci_hi')}] 勝率{a.get('winrate')}% p(Holm)={v['p_holm']} "
              f"前半{(v.get('first_half') or {}).get('avg_r')} 後半{(v.get('second_half') or {}).get('avg_r')} "
              f"直近5年{(v.get('recent5') or {}).get('avg_r')} / +0.5銭 {(v.get('stress_plus05') or {}).get('avg_r')} "
              f"/ 売買 {json.dumps({s: (x or {}).get('avg_r') for s, x in v['by_side'].items()}, ensure_ascii=False)} "
              f"/ 通貨 {json.dumps({s: (x or {}).get('avg_r') for s, x in v['by_symbol'].items()})} / 決済 {v['exit_mix']}")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "merge":
        merge(sys.argv[2:])
    else:
        main_compute()
