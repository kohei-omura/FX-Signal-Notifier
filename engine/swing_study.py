#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""スイングで使える指標を、前回(entry_study.py)と違う種類から探す。

【事前登録 2026-12-22。結果を見る前にコミット。後から変えない。1回だけ回す】
  きっかけ: 前回の19個（その通貨自身の短い動きが中心）では、スイングの良し悪しを見分ける物が無かった。
  データ・合図・降り方(be05_trail)・期間（選ぶ=2003-11〜2018-11の15年 / 答え合わせ=2018-11〜2026-11の8年）は前回と同じ
  ■ 候補（下の FEATS。向きのある物は建てる方向を＋にそろえる）。どれも建てる時に分かる値だけで作る
  ■ 仮説1「1つずつ選ぶ」: 前回と同じ手順（週の塊で頑健・Holm補正の両側p<0.05・3つの5年で同じ向き）で選び、最小二乗で点数にする
  ■ 仮説2「全部を少しずつ使う」: 候補全部のリッジ回帰。縮める強さは、選ぶ15年の中だけで「5年ずつ抜いて当てる」成績で決める
     （何も使わないより良くならなければ、仮説2は「なし」）
  ■ 合格: 答え合わせの8年で、点数が高いほどRも高い片側p < 0.05/3（仮説1・2と、前回見た分の計3回ぶんで割る）、かつ前半・後半とも同じ向き
     さらに「勝ちの根拠」= A（上位20%）の平均Rの95%区間の下限 > 0。両方合格したら、A の下限が高い方を使う
  ■ 正直な注意: この8年は、前回スイング全体の平均と、機械学習の参考値（上位20%で +0.057R）を一度見ている。そのぶん基準を厳しくした
  ■ 使い方: 合格した点数だけを表示・通知に使う。合格が無ければ、スイングは「見分ける指標なし」のまま
"""
import datetime, glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import entry_study as E

FEATS = ("mom5d", "mom20d", "mom60d", "accel", "er24", "er5d", "pos20", "pos60", "volr", "squeeze", "room24", "runs", "rev", "round",
         "yen24", "yen5d", "rel24", "rel5d", "breadth", "lead", "rsid", "age", "adxup", "mon", "fri", "ny", "early", "mstart", "mend",
         "usd", "gbp", "aud")
LABEL = {"mom5d": "5日の値動き", "mom20d": "20日の値動き", "mom60d": "60日の値動き", "accel": "勢いの加速", "er24": "24時間の素直さ",
         "er5d": "5日の素直さ", "pos20": "20日の値幅の中の位置", "pos60": "60日の値幅の中の位置", "volr": "値動きの拡大", "squeeze": "値幅の縮み",
         "room24": "24時間高安までの余地", "runs": "同じ向きの日の数", "rev": "前日からの反転", "round": "節目の値までの余地",
         "yen24": "円全体の24時間の動き", "yen5d": "円全体の5日の動き", "rel24": "ほかの通貨より強いか(24時間)", "rel5d": "ほかの通貨より強いか(5日)",
         "breadth": "ほかの円ペアも同じ向きか", "lead": "ほかの円ペアの直近1時間", "rsid": "日足のRSI", "age": "向きが変わってからの時間",
         "adxup": "ADXの伸び", "mon": "月曜", "fri": "金曜", "ny": "NY時間", "early": "早朝", "mstart": "月初", "mend": "月末",
         "usd": "ドル円", "gbp": "ポンド円", "aud": "豪ドル円"}
WARM = 1440                 # 60日ぶんの1時間足
ALPHA = 0.05 / 3


def closes_of(F, sym, days):
    r = F._htf_window_closes(sym, "1hour", days); ts = sorted(r)
    c = [r[t] for t in ts]
    return ts, c, F.ema_series(c, 12), F.ema_series(c, 26)


def features(F, others, sym, times, oh, closes, i, d, S):
    """建てる足 i までの1時間足だけから作る。others = ほかの円ペア [(時刻, 終値, EMA12, EMA26)]。"""
    import bisect, math
    if i < WARM or not S["atr"][i] or S["adx"][i] is None or S["adx"][i - 6] is None or not S["bb"][i]:
        return None
    a, c, t = S["atr"][i], closes[i], times[i]
    mv = lambda n: (c - closes[i - n]) * d / a
    er = lambda n: abs(c - closes[i - n]) / (sum(abs(closes[k] - closes[k - 1]) for k in range(i - n + 1, i + 1)) or 1e-9)

    def pos(n):
        w = oh[i - n + 1:i + 1]; lo, hi = min(b[1] for b in w), max(b[0] for b in w)
        return ((c - lo) / ((hi - lo) or 1e-9) - 0.5) * d
    rng = lambda n: sum(b[0] - b[1] for b in oh[i - n + 1:i + 1]) / n
    sd = lambda n: (lambda w: (sum((x - sum(w) / n) ** 2 for x in w) / n) ** 0.5)(closes[i - n + 1:i + 1])
    w = oh[i - 24:i]
    room = (max(b[0] for b in w) - c) if d > 0 else (c - min(b[1] for b in w))
    day = [(closes[i - 24 * k] - closes[i - 24 * (k + 1)]) * d for k in range(5)]
    lv = 0.5; up = math.ceil(c / lv + 1e-9) * lv - c; dn = c - math.floor(c / lv - 1e-9) * lv
    ret = lambda n: (c / closes[i - n] - 1) * 1e4
    o24, o5, br, le = [], [], 0, []
    for ts, oc, f, s in others:
        k = bisect.bisect_right(ts, t) - 1                      # 同じ時刻に確定する足まで
        if k < 130 or t - ts[k] > 4 * 3600000 or s[k] is None:
            return None
        o24.append((oc[k] / oc[k - 24] - 1) * 1e4); o5.append((oc[k] / oc[k - 120] - 1) * 1e4)
        le.append((oc[k] / oc[k - 1] - 1) * 1e4); br += 1 if (f[k] - s[k]) * d > 0 else 0
    m = lambda v: sum(v) / len(v)
    dc = [closes[i - 24 * k] for k in range(15)][::-1]
    rs = F.rsi_series(dc, 14)[-1]
    age = 0
    while age < 240 and S["ef"][i - age] is not None and S["es"][i - age] is not None and (S["ef"][i - age] - S["es"][i - age]) * d > 0:
        age += 1
    z = datetime.datetime.fromtimestamp(t / 1000 + 3600, F.JST); h = z.hour
    b = lambda x: 1.0 if x else 0.0
    return [mv(120), mv(480), mv(1440), mv(24) - mv(120) / 5, er(24), er(120), pos(480), pos(1440), rng(24) / rng(480), sd(20) / (sd(240) or 1e-9),
            room / a, float(sum(1 if x > 0 else -1 for x in day)), b(day[0] > 0 > day[1]), (up if d > 0 else dn) / a,
            m(o24) * d, m(o5) * d, (ret(24) - m(o24)) * d, (ret(120) - m(o5)) * d, br / len(others), m(le) * d,
            ((rs if rs is not None else 50) - 50) * d, float(age), S["adx"][i][0] - S["adx"][i - 6][0],
            b(z.weekday() == 0), b(z.weekday() == 4), b(h >= 21 or h < 3), b(6 <= h < 9), b(z.day <= 5), b(z.day >= 25),
            b(sym == "USD_JPY"), b(sym == "GBP_JPY"), b(sym == "AUD_JPY")]


def compute(period, sym, src=None):
    import backtest as B, fx_signal as F
    if src is None:
        import dukascopy
        src = dukascopy.install(F)
    a, b = E.PERIODS[period]
    B.HIST_DAYS = (b - a).days + 100                              # 60日ぶんの準備の足
    first = int(datetime.datetime.combine(a, datetime.time(), F.JST).timestamp() * 1000)
    rows, st = [], {}

    def sink(symbol, times, oh, closes, i, side, entry, tp, sl, slp, S, sim, cand, cost, days, bar):
        r = cand.get("be05_trail")
        if times[i] < first or r is None:
            return
        if "o" not in st:
            st["o"] = [closes_of(F, s, days) for s in F.SYMBOLS if s != symbol]
        f = features(F, st["o"], symbol, times, oh, closes, i, 1 if side == "買い" else -1, S)
        if f:
            rows.append([times[i], r - cost] + f)
    F.STATS_END, F.ENTRY_SINK = b, sink
    try:
        B.run_hist("swing", src, symbols=[sym])
    finally:
        F.STATS_END = F.ENTRY_SINK = None
    return rows


def ridge(D, parts, C, half):
    """仮説2。戻り値は entry_study の check/model と同じ形（だめなら None）。"""
    import numpy as np
    t, y, X = D
    lo, hi = np.percentile(X, 1, 0), np.percentile(X, 99, 0)

    def prep(Xa, k):
        q = np.clip(Xa[k], lo, hi); mu, sd = q.mean(0), q.std(0); return mu, np.where(sd > 1e-9, sd, 1.0)

    def solve(k, lam):
        mu, sd = prep(X, k); Z = (np.clip(X[k], lo, hi) - mu) / sd; m = y[k].mean()
        return mu, sd, m, np.linalg.solve(Z.T @ Z + lam * k.sum() * np.eye(X.shape[1]), Z.T @ (y[k] - m))
    score = {}
    for lam in (0.03, 0.1, 0.3, 1, 3, 10, 30):
        e = b0 = 0.0
        for q in range(3):
            k = parts != q; mu, sd, m, w = solve(k, lam); v = ~k
            e += ((y[v] - m - (np.clip(X[v], lo, hi) - mu) / sd @ w) ** 2).sum(); b0 += ((y[v] - m) ** 2).sum()
        score[lam] = float(1 - e / b0)
    lam = max(score, key=score.get)
    out = {"cv_gain": {str(k): round(v, 6) for k, v in score.items()}, "lam": lam}
    if score[lam] <= 0:
        return out
    mu, sd, m, w = solve(np.ones(len(y), bool), lam)
    f = lambda Xa: m + (np.clip(Xa, lo, hi) - mu) / sd @ w
    pd_, pc = f(X), f(C[2]); qa, qb = np.percentile(pd_, 80), np.percentile(pd_, 50)
    n = lambda v: {FEATS[j]: float(v[j]) for j in range(len(FEATS))}
    out["model"] = {"intercept": float(m), "coef": n(w), "lo": n(lo), "hi": n(hi), "mu": n(mu), "sd": n(sd), "cut_a": float(qa), "cut_b": float(qb),
                    "deciles": [float(v) for v in np.percentile(pd_, range(5, 100, 5))]}
    out["check"] = check(C, half, pc, qa, qb)
    return out


def check(C, half, pc, qa, qb):
    import numpy as np
    tc, yc, _ = C; g = E.weeks(tc)
    line = lambda k: E.ols(np.stack([np.ones(int(k.sum())), pc[k] - pc[k].mean()], 1), yc[k], g[k])
    b, s = line(np.ones(len(yc), bool))
    grp = {"A": pc >= qa, "B": (pc < qa) & (pc >= qb), "C": pc < qb}
    return {"slope": round(float(b[1]), 3), "p": E.pval(b[1] / s[1]) if s[1] else 1.0, "slope_halves": [round(float(line(half == h)[0][1]), 3) for h in (0, 1)],
            "grades": {q: E.mean_ci(yc[k], g[k]) for q, k in grp.items()},
            "grades_halves": {q: [E.mean_ci(yc[k & (half == h)], g[k & (half == h)]) for h in (0, 1)] for q, k in grp.items()}}


def verdict(r):
    c = (r or {}).get("check")
    r["usable"] = bool(c and c["p"] < ALPHA and all(v > 0 for v in c["slope_halves"]))
    r["winning"] = bool(r["usable"] and (c["grades"]["A"].get("ci_lo") or -1) > 0)
    return r


def judge(D, parts, C, half):
    one = verdict(E.fit_mode(D, parts, C, half, ml=False, feats=FEATS))
    two = verdict(ridge(D, parts, C, half))
    ok = [(r["winning"], r["check"]["grades"]["A"].get("ci_lo") or -9, k) for k, r in (("single", one), ("ridge", two)) if r["usable"]]
    return {"single": one, "ridge": two, "use": max(ok)[2] if ok else None}


def merge(folder):
    import numpy as np
    import backtest as B, fx_signal as F
    P = {}
    for p in E.PERIODS:
        x = [np.load(f)["rows"] for f in sorted(glob.glob(f"{folder}/sw_{p}_*.npz"))]
        if len(x) != len(F.SYMBOLS):
            raise SystemExit(f"足りない: {p} {len(x)}")
        P[p] = np.concatenate([v for v in x if len(v)])
    cat = lambda ps: (np.concatenate([P[p] for p in ps]), np.concatenate([np.full(len(P[p]), i) for i, p in enumerate(ps)]))
    n = list(E.PERIODS); (d, kd), (c, kc) = cat(n[:3]), cat(n[3:])
    res = judge((d[:, 0], d[:, 1], d[:, 2:]), kd, (c[:, 0], c[:, 1], c[:, 2:]), kc)
    res["generated_at"] = datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST")
    with open(B.OUT, encoding="utf-8") as f:
        bt = json.load(f)
    bt["swing_study"] = res
    F.write_json(B.OUT, bt)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "merge":
        merge(sys.argv[2])
    else:
        import numpy as np
        p, s = os.environ["ES_PERIOD"], os.environ["ES_SYMBOL"]
        r = compute(p, s)
        np.savez_compressed(f"sw_{p}_{s}.npz", rows=np.asarray(r, dtype="float64").reshape(-1, 2 + len(FEATS)))
        print(f"[OK] {p} {s}: {len(r)}件")
