#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上位足フォロー(mtf)の「🟡利確検討」で、売るか持つかを別の指標で決められるかを23年ぶんで確かめる。

【事前登録 2026-12-22。結果を見る前にコミット。後から変えない。1回だけ回す】
  きっかけ: 「利確検討が想定保有時間よりずっと早く出て、売るか持つか毎回迷う。別の指標で明確に指示してほしい」
  対象: アプリと同じ mtf の合図（USD/EUR/GBP/AUD × 円）。2003-11-28〜2011-11-27 / 〜2021-11-27 / 〜2026-11-27 の3期間
  場面: 建てた後、🎯🛑・TP・SL より先に、はじめて 🟡利確検討 が出た15分足（その足の終値）。取引ごとに1回
     🟡の条件 = 含み益 > 0 で、(a)上位足の向きが揃わない (b)RSIが70以上(買い)/30以下(売り) (c)ADX<20 のどれか
  売る = その足の終値で決済。 持つ = 🟡は無視して、今の決まり（🎯利確推奨・🛑損切り推奨・TP・SL）まで持つ
  くらべる数字: 差 = 持つR − 売るR（同じ取引どうし。スプレッドは同じなので打ち消し合う）
  ■ Q1 どちらが得か: 差の平均の95%区間（週ごとの塊で頑健）が0をまたがず、3期間とも同じ向きなら、得な方に決める
  ■ Q2 別の指標で分けられるか: 次の4つだけ試す。「持て」と言った場面の差 − 「売れ」と言った場面の差 が
       > 0（片側p、4つでHolm補正して <0.05）で、3期間とも > 0 なら「使える」
     S1 テクニカル点数が建てた方向 → 持て。逆なら売れ
     S2 MACDヒストグラムが建てた方向 → 持て。逆なら売れ
     S3 含み益が +0.5R 未満 → 持て。+0.5R以上なら売れ（十分乗ったら確定）
     S4 上位足はまだ揃っている（RSI・ADXだけの🟡）→ 持て。上位足が揃わない → 売れ
  ■ 指示の決め方: Q2で使える指標があれば、p が一番小さいもの1つで「保有」「売却」を出す。
     無ければ Q1 の得な方に統一。Q1 も差が無ければ「保有」に統一する
     （検証済みの降り方＝EXIT_RULE が🟡を無視する形で、途中で判断する回数も減るため）
  参考（決めるのには使わない）: 🟡が出るまでの時間、決済までの時間、🟡の理由の内訳、売る・持つそれぞれの勝率とばらつき
"""
import datetime, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PERIODS = {"old2": (datetime.date(2003, 11, 28), datetime.date(2011, 11, 27)),
           "old": (datetime.date(2011, 11, 28), datetime.date(2021, 11, 27)),
           "recent": (datetime.date(2021, 11, 28), datetime.date(2026, 11, 27))}
RULES = ("S1", "S2", "S3", "S4")
LABEL = {"S1": "テクニカル点数", "S2": "MACD", "S3": "含み益0.5R", "S4": "上位足の揃い"}


def says_hold(rule, x):
    """x = 1件の記録。指標が「持て」と言うか。"""
    if rule == "S1":
        return x["tech"] > 0
    if rule == "S2":
        return x["macd"] > 0
    if rule == "S3":
        return x["sell"] < 0.5
    return x["al"] > 0


def study_trade(F, symbol, oh, i, side, entry, tp, sl, risk, S, th):
    """1つの取引を回し、はじめて🟡が出た場面と、売る・持つの結果を返す（🟡が先に出なければ None）。
       判定の順番と数字は fx_signal._simulate_exit_policies の advice / advice_watch と同じ。"""
    buy, d, mfe, w = side == "買い", (1 if side == "買い" else -1), entry, None
    for j in range(i + 1, len(oh)):
        h, l, c = oh[j]
        end = None
        if (buy and l <= sl) or (not buy and h >= sl):
            end, why = -1.0, "sl"
        elif (buy and h >= tp) or (not buy and l <= tp):
            end, why = F.P.get("tsr", F.TP_SL_RATIO), "tp"
        else:
            ef, es, rv, a, md, bb, ax = S["ef"][j], S["es"][j], S["rsi"][j], S["atr"][j], S["md"][j], S["bb"][j], S["adx"][j]
            if None in (ef, es, rv, a, md, bb, ax):
                continue
            sc = F._compose_score(symbol, c, ef, es, rv, md[0], md[1], bb[0], bb[1], a, ax[0])
            p = (c - entry) * d
            al = F.hold_alignment(symbol, {"score": sc["total"]}, d, aligned=S["al"][j])
            mfe = max(mfe, c) if buy else min(mfe, c)
            back = (mfe - c) * d
            if al <= -F.ADV_OPP or (a and p / a >= F.PROFIT_ATR and back / a >= F.TRAIL_ATR):
                end, why = p / risk, "app"
            elif w is None and p > 0:
                hot = rv >= 70 if buy else rv <= 30
                if al < th or hot or ax[0] < F.ADX_WEAK:
                    w = {"wj": j - i, "sell": round(p / risk, 4), "tech": round(sc["tech"] * d, 4), "macd": md[0] * d,
                         "al": al, "why": [k for k, v in (("al", al < th), ("rsi", hot), ("adx", ax[0] < F.ADX_WEAK)) if v]}
        if end is not None:
            return dict(w, hold=round(end, 4), hj=j - i, end=why) if w else None
    return None


def compute(sym, period, src=None):
    import backtest as B, fx_signal as F
    if src is None:
        import dukascopy
        src = dukascopy.install(F)
    a, b = PERIODS[period]
    B.HIST_DAYS = (b - a).days
    F.STATS_END, F.WATCH_SINK = b, []
    try:
        res = B.run_hist("mtf", src, symbols=[sym])
        rows = F.WATCH_SINK
    finally:
        F.STATS_END = F.WATCH_SINK = None
    first = int(datetime.datetime.combine(a, datetime.time(), F.JST).timestamp() * 1000)
    rows = [r for r in rows if r["t"] >= first]
    return {"sym": sym, "period": period, "trades": len(rows), "base": ((res or {}).get("advice") or {}).get("all"),
            "rows": [dict(r["w"], t=r["t"], c=r["c"]) for r in rows if r["w"]]}


def contrast(rows, rule=None):
    """rule=None: 差(持つ−売る)の平均。rule あり: 「持て」の場面の差 − 「売れ」の場面の差。週ごとの塊で頑健な誤差。"""
    import backtest as B
    x = [(B._week_key(r["t"]), r["hold"] - r["sell"], 1 if rule is None or says_hold(rule, r) else 0) for r in rows]
    n1 = sum(z for _, _, z in x); n0 = len(x) - n1
    if n1 < 3 or (rule and n0 < 3):
        return None
    m1 = sum(y for _, y, z in x if z) / n1
    m0 = sum(y for _, y, z in x if not z) / n0 if rule else 0.0
    g = {}
    for k, y, z in x:
        g[k] = g.get(k, 0.0) + ((y - m1) / n1 if z else -(y - m0) / n0)
    se = math.sqrt(sum(v * v for v in g.values()) * len(g) / max(1, len(g) - 1))
    e = m1 - m0
    out = {"est": round(e, 4), "ci_lo": round(e - 1.96 * se, 4), "ci_hi": round(e + 1.96 * se, 4),
           "p": 0.5 * math.erfc(e / se / math.sqrt(2)) if se else 1.0}
    if rule:
        out.update(n_hold=n1, n_sell=n0, diff_hold=round(m1, 4), diff_sell=round(m0, 4))
    return out


def judge(parts):
    import backtest as B
    by = {p: [r for x in parts if x["period"] == p for r in x["rows"]] for p in PERIODS}
    rows = [r for v in by.values() for r in v]
    same = lambda f, s: all((f(by[p]) or {"est": 0})["est"] * s > 0 for p in PERIODS)
    q1 = contrast(rows); q1["n"] = len(rows)
    q1["by_period"] = {p: (contrast(v) or {}).get("est") for p, v in by.items()}
    sig = 1 if q1["ci_lo"] > 0 else -1 if q1["ci_hi"] < 0 else 0
    q1["better"] = ("持つ" if sig > 0 else "売る") if sig and same(contrast, sig) else None
    q2 = {k: contrast(rows, k) for k in RULES}
    adj = B._holm({k: v["p"] for k, v in q2.items() if v})
    for k, v in q2.items():
        if v:
            v.update(label=LABEL[k], p_holm=adj[k], by_period={p: (contrast(r, k) or {}).get("est") for p, r in by.items()})
            v["usable"] = adj[k] < 0.05 and same(lambda r, k=k: contrast(r, k), 1)
            pick = [r["hold"] if says_hold(k, r) else r["sell"] for r in rows]
            v["avg_if_used"] = round(sum(p - r["c"] for p, r in zip(pick, rows)) / len(rows), 4)
    ok = sorted((v["p"], k) for k, v in q2.items() if v and v["usable"])
    med = lambda xs: sorted(xs)[len(xs) // 2]
    def st(key):
        xs = [r[key] - r["c"] for r in rows]; m = sum(xs) / len(xs)
        return {"avg_r": round(m, 4), "winrate": round(sum(x > 0 for x in xs) / len(xs) * 100),
                "sd": round(math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1)), 3)}
    tp = [r["hj"] * 15 for r in rows if r["end"] == "tp"]
    info = {"trades": sum(x["trades"] for x in parts), "watch_first": len(rows), "sell": st("sell"), "hold": st("hold"),
            "median_min_to_watch": med([r["wj"] * 15 for r in rows]), "median_min_to_end": med([r["hj"] * 15 for r in rows]),
            "median_min_to_tp": med(tp) if tp else None, "median_profit_r_at_watch": med([r["sell"] for r in rows]),
            "within_30min": round(sum(r["wj"] <= 2 for r in rows) / len(rows) * 100),
            "why": {k: round(sum(k in r["why"] for r in rows) / len(rows) * 100) for k in ("al", "rsi", "adx")},
            "end": {k: round(sum(r["end"] == k for r in rows) / len(rows) * 100) for k in ("tp", "sl", "app")}}
    return {"q1": q1, "q2": q2, "info": info,
            "directive": {"rule": ok[0][1]} if ok else {"rule": None, "always": q1["better"] or "持つ"}}


def merge(paths):
    import backtest as B, fx_signal as F
    parts = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            parts.append(json.load(f))
    want = {(s, p) for s in F.SYMBOLS for p in PERIODS}
    miss = want - {(x["sym"], x["period"]) for x in parts}
    if miss:
        raise SystemExit(f"足りない組がある: {sorted(miss)}")
    res = judge(parts)
    res["generated_at"] = datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST")
    with open(B.OUT, encoding="utf-8") as f:
        bt = json.load(f)
    bt["watch_study"] = res
    F.write_json(B.OUT, bt)
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "merge":
        merge(sys.argv[2:])
    else:
        out = compute(os.environ["WS_SYMBOL"], os.environ["WS_PERIOD"])
        with open(f"ws_{out['period']}_{out['sym']}.json", "w", encoding="utf-8") as f:
            json.dump(out, f)
        print(f"[OK] {out['sym']} {out['period']}: 取引{out['trades']} 🟡{len(out['rows'])} {out['base']}")
