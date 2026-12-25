#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""エントリーの根拠（点数）を作り直すための検証と、上位足フォローの降り方の検証。

【事前登録 2026-12-22。結果を見る前にコミット。後から変えない。1回だけ回す】
  きっかけ: 実際の取引258件で、今の総合スコアが高いほど儲かる関係が無かった。
     「モードごとに一番利益が出て損を抑える指標を調べ、それを根拠として表示・通知してほしい」
  データ: デューカスコピー、4通貨。アプリと同じ合図・同じ降り方（mtf=advice、day/swing=be05_trail、scalp=TP/SLのまま）、
     GMOの公表スプレッド控除後のR。スキャルは件数が多いので5件に1件を使う
  ■ 選ぶ期間  D = 2003-11-28〜2018-11-27（5年×3）
  ■ 答え合わせ C = 2018-11-28〜2026-11-27（8年）。D で決めた式と境目をそのまま当てる。1回だけ
  ■ 指標の候補（モードごとに同じ19個。下の FEATS。向きのある物は建てる方向を＋にそろえる）
  ■ 選び方（D だけで）:
     1) 指標1つずつ、R との直線の関係を調べる（週ごとの塊で頑健な誤差）。19個で Holm 補正して両側p<0.05、
        かつ D の3つの5年すべてで同じ向き、の物だけを残す
     2) 残った物をまとめて1つの式（最小二乗）にし、1回あたりの見込みRを点数にする
     3) D での点数の上位20%=A、次の30%=B、残り50%=C とする（境目は D で固定）
  ■ 合格（C の8年で）:
     「使える点数」 = 点数が高いほどRも高い（片側p を4モードで Holm 補正して <0.05）、かつ 前半4年・後半4年とも同じ向き
     「勝ちの根拠」 = 使える点数で、しかも A の平均Rの95%区間の下限 > 0
     1) で1つも残らなければ、そのモードは「使える指標なし」
  ■ 参考（合格には使わない）: 同じ指標を機械学習(勾配ブースティング)に入れた時の C の成績。直線で拾えない関係が無いかを見るだけ
  ■ 使い方: 合格した点数だけを根拠として表示・通知する。表示する勝率・平均は C の8年の実績だけを使う（D の数字は良く見えすぎるため）
     合格しなかったモードは、点数を出さずに「使える根拠なし」と過去の実績をそのまま出す

  ■ 上位足フォローの降り方（同じ日の登録。5期間とも使う・全取引で比べる）:
     sell = 🟡が出たら売る / hold = 🟡を無視して今の決まりまで持つ（どちらも watch_study と同じ）
     brk  = 🟡は無視。4時間足の向きが外れるか、1時間足のEMA12/26の並びが逆転したら、その15分足の終値で降りる（ほかは hold と同じ）
     brk − sell の95%区間の下限 > 0 かつ 5期間のうち4つ以上でプラスなら brk を採用。だめなら sell（先に登録した結論）のまま

【追加の事前登録 2026-12-22（上の結果を見た後・この組み合わせの結果を見る前）。点数の評価ごとの降り方】
  上の結果: 全体では sell。でも mtf の A評価（24時間の値動きが建てる方向に強い）が合格したのは hold の降り方。
  決まり: A評価の取引で hold − sell の95%区間の上限 < 0（売る方がはっきり良い）なら A も sell。そうでなければ A は hold
     （合格した時の降り方を変えない）。B・C は全体の結論どおり sell。式と境目は上で決めた物をそのまま使う
"""
import datetime, glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
D_ = datetime.date
PERIODS = {"d1": (D_(2003, 11, 28), D_(2008, 11, 27)), "d2": (D_(2008, 11, 28), D_(2013, 11, 27)),
           "d3": (D_(2013, 11, 28), D_(2018, 11, 27)),
           "c1": (D_(2018, 11, 28), D_(2022, 11, 27)), "c2": (D_(2022, 11, 28), D_(2026, 11, 27))}
MODES = ("scalp", "day", "swing", "mtf")
SCALP_EVERY = 5
FEATS = ("tech", "adx", "rsi", "macd", "stretch", "trend", "bb", "vol", "h1", "h4", "daypos", "dayslope", "mom24", "room",
         "body", "cost", "tokyo", "europe", "buy")
LABEL = {"tech": "テクニカル点数", "adx": "ADX（勢い）", "rsi": "RSIの向き", "macd": "MACD", "stretch": "平均線からの離れ",
         "trend": "短い足の平均線の並び", "bb": "ボリンジャー内の位置", "vol": "値動きの大きさ", "h1": "1時間足の向き", "h4": "4時間足の向き",
         "daypos": "約20日平均との位置", "dayslope": "約20日平均の向き", "mom24": "24時間の値動き", "room": "5日高安までの余地",
         "body": "直前の足の勢い", "cost": "スプレッドの重さ", "tokyo": "東京時間", "europe": "欧州時間", "buy": "買い"}


def ema_last(F, closes, p):
    return F.ema_series(closes, p)


class Ctx:
    """通貨ごとの上位足（確定した足だけ）。同じ通貨の間は使い回す。"""

    def __init__(self, F, symbol, days):
        import bisect
        self.b, self.F = bisect.bisect_right, F
        self.tf = {}
        for tf in F.MTF_TFS:
            rows = F._htf_window_closes(symbol, tf, days)
            ts = sorted(rows); c = [rows[t] for t in ts]
            ef, es = F.ema_series(c, F.MTF_EMA[0]), F.ema_series(c, F.MTF_EMA[1])
            dr, od = [0] * len(ts), [0] * len(ts)
            for i in range(1, len(ts)):
                if None in (ef[i], es[i], ef[i - 1]):
                    continue
                od[i] = 1 if ef[i] > es[i] else -1 if ef[i] < es[i] else 0
                dr[i] = od[i] if (ef[i] - ef[i - 1]) * od[i] > 0 else 0
            self.tf[tf] = (ts, dr, od, F.BARMIN[tf] * 60000)
            if tf == "4hour":
                self.e120 = F.ema_series(c, 120)

    def at(self, tf, t):
        ts, dr, od, dur = self.tf[tf]
        i = self.b(ts, t - dur) - 1                  # 既存の htf_aligned_series と同じ切り方
        return (i, dr[i], od[i]) if i >= 0 else (-1, 0, 0)


def features(F, x, t, oh, closes, i, d, S, cost, bar_min):
    a, c = S["atr"][i], closes[i]
    ef, es, rv, md, bb, ax = S["ef"][i], S["es"][i], S["rsi"][i], S["md"][i], S["bb"][i], S["adx"][i]
    sc = F._compose_score(S["sym"], c, ef, es, rv, md[0], md[1], bb[0], bb[1], a, ax[0])
    k4, h4, _ = x.at("4hour", t); _, h1, _ = x.at("1hour", t)
    e = x.e120[k4] if k4 >= 6 else None; e0 = x.e120[k4 - 6] if k4 >= 6 else None
    if e is None or e0 is None:
        return None
    n24, n5 = 1440 // bar_min, 7200 // bar_min
    if i < n5:
        return None
    w = oh[i - n5:i + 1]
    room = (max(b[0] for b in w) - c) if d > 0 else (c - min(b[1] for b in w))
    h = datetime.datetime.fromtimestamp(t / 1000 + bar_min * 60, F.JST).hour
    return [sc["tech"] * d, ax[0], (rv - 50) * d, md[0] * d / a, (c - ef) * d / a, (ef - es) * d / a,
            (c - bb[0]) * d / bb[1] if bb[1] else 0.0, a / c * 1e4, h1 * d, h4 * d, (c / e - 1) * d * 100, (e / e0 - 1) * d * 1e4,
            (c - closes[i - n24]) * d / a, room / a, (c - closes[i - 1]) * d / a, cost,
            1.0 if 9 <= h < 15 else 0.0, 1.0 if 15 <= h < 21 else 0.0, 1.0 if d > 0 else 0.0]


def brk_exit(F, x, symbol, times, oh, i, side, entry, tp, sl, risk, S):
    """brk の降り方のR（コスト前）。今の決まり(advice)に「崩れたら降りる」を足した物。"""
    buy, d, mfe = side == "買い", (1 if side == "買い" else -1), entry
    for j in range(i + 1, len(oh)):
        h, l, c = oh[j]
        if (buy and l <= sl) or (not buy and h >= sl):
            return -1.0
        if (buy and h >= tp) or (not buy and l <= tp):
            return F.P.get("tsr", F.TP_SL_RATIO)
        a = S["atr"][j]
        if None in (S["ef"][j], S["es"][j], S["rsi"][j], a, S["md"][j], S["bb"][j], S["adx"][j]):
            continue
        p = (c - entry) * d
        mfe = max(mfe, c) if buy else min(mfe, c)
        if a and p / a >= F.PROFIT_ATR and (mfe - c) * d / a >= F.TRAIL_ATR:
            return p / risk
        if x.at("4hour", times[j])[1] != d or x.at("1hour", times[j])[2] != d:
            return p / risk
    return None


def compute(mode, period, sym, src=None):
    import backtest as B, fx_signal as F
    if src is None:
        import dukascopy
        src = dukascopy.install(F)
    a, b = PERIODS[period]
    B.HIST_DAYS = (b - a).days
    first = int(datetime.datetime.combine(a, datetime.time(), F.JST).timestamp() * 1000)
    st = {"x": None, "k": 0}
    rows, exits = [], []

    def sink(symbol, times, oh, closes, i, side, entry, tp, sl, sl_pips, S, sim, cand, cost, days, bar_min):
        t = times[i]
        if t < first:
            return
        st["k"] += 1
        if mode == "scalp" and st["k"] % SCALP_EVERY:
            return
        if st["x"] is None:
            st["x"] = Ctx(F, symbol, days)
        S = dict(S, sym=symbol); d = 1 if side == "買い" else -1
        rule = {"mtf": sim.get("advice"), "scalp": sim.get("tp_sl")}.get(mode, cand.get("be05_trail"))
        if rule is not None:
            f = features(F, st["x"], t, oh, closes, i, d, S, cost, bar_min)
            if f:
                rows.append([t, rule - cost] + f)
        if mode == "mtf":
            k = brk_exit(F, st["x"], symbol, times, oh, i, side, entry, tp, sl, sl_pips * F.PIP_SIZE, S)
            if k is not None and sim.get("advice") is not None and sim.get("advice_watch") is not None:
                exits.append([t, sim["advice_watch"] - cost, sim["advice"] - cost, k - cost])
    F.STATS_END, F.ENTRY_SINK = b, sink
    try:
        B.run_hist(mode, src, symbols=[sym])
    finally:
        F.STATS_END = F.ENTRY_SINK = None
    return rows, exits


# ---------- 判定 ----------
def weeks(t):
    import numpy as np
    return (np.asarray(t, dtype="int64") // 1000 + 3 * 86400) // (7 * 86400)      # 月曜(UTC)区切りの週


def ols(X, y, g):
    """最小二乗と、週の塊で頑健な誤差。X は定数項込み。"""
    import numpy as np
    A = np.linalg.pinv(X.T @ X); b = A @ X.T @ y; r = (y - X @ b)[:, None] * X
    _, k = np.unique(g, return_inverse=True); G = k.max() + 1
    s = np.stack([np.bincount(k, r[:, j], G) for j in range(X.shape[1])], 1)
    V = A @ (s.T @ s) @ A * G / max(1, G - 1)
    return b, np.sqrt(np.maximum(np.diag(V), 0))


def mean_ci(y, g):
    import numpy as np
    if len(y) < 10:
        return {"n": int(len(y))}
    b, s = ols(np.ones((len(y), 1)), y, g)
    loss = y[y <= 0]; win = y[y > 0]
    return {"n": int(len(y)), "avg_r": round(float(b[0]), 4), "ci_lo": round(float(b[0] - 1.96 * s[0]), 4), "ci_hi": round(float(b[0] + 1.96 * s[0]), 4),
            "winrate": round(float((y > 0).mean() * 100), 1), "avg_win": round(float(win.mean()), 3) if len(win) else None,
            "avg_loss": round(float(loss.mean()), 3) if len(loss) else None}


def pval(z, two=False):
    import math
    p = 0.5 * math.erfc((abs(z) if two else z) / math.sqrt(2))
    return 2 * p if two else p


def holm(ps):
    out, run = {}, 0.0
    for i, (k, p) in enumerate(sorted(ps.items(), key=lambda kv: kv[1])):
        run = max(run, min(1.0, (len(ps) - i) * p)); out[k] = run
    return out


def fit_mode(D, parts, C, half, ml=True, feats=FEATS):
    """D=(t,y,X), parts=Dの5年の番号, C, half=Cの前半/後半の番号 → 結果。"""
    import numpy as np
    t, y, X = D; g = weeks(t)
    lo, hi = np.percentile(X, 1, 0), np.percentile(X, 99, 0)
    mu, sd = np.clip(X, lo, hi).mean(0), np.clip(X, lo, hi).std(0)
    sd = np.where(sd > 1e-9, sd, 1.0)
    Z = lambda x: (np.clip(x, lo, hi) - mu) / sd
    zd, one = Z(X), np.ones((len(y), 1))
    single, ps = {}, {}
    for j, f in enumerate(feats):
        if zd[:, j].std() < 1e-6:
            single[f] = {"slope": 0.0, "p": 1.0, "same_sign": False}; ps[f] = 1.0; continue
        b, s = ols(np.hstack([one, zd[:, [j]]]), y, g)
        sub = [ols(np.hstack([one[parts == k], zd[parts == k][:, [j]]]), y[parts == k], g[parts == k])[0][1] for k in range(3)]
        ps[f] = pval(b[1] / s[1], True) if s[1] else 1.0
        single[f] = {"slope": round(float(b[1]), 4), "p": ps[f], "by5y": [round(float(v), 4) for v in sub],
                     "same_sign": bool(all(v * b[1] > 0 for v in sub))}
    adj = holm(ps)
    for f in feats:
        single[f]["p_holm"] = round(adj[f], 5); single[f]["p"] = round(single[f]["p"], 6)
    keep = [j for j, f in enumerate(feats) if adj[f] < 0.05 and single[f]["same_sign"]]
    tc, yc, Xc = C; gc = weeks(tc); zc = Z(Xc)
    res = {"n_select": int(len(y)), "n_check": int(len(yc)), "all_select": mean_ci(y, g), "all_check": mean_ci(yc, gc), "single": single,
           "chosen": [feats[j] for j in keep]}
    for f in res["chosen"]:                                       # 選んだ指標が答え合わせの期間でも同じ向きか（参考）
        j = feats.index(f); b, s = ols(np.hstack([np.ones((len(yc), 1)), zc[:, [j]]]), yc, gc)
        single[f]["check_slope"] = round(float(b[1]), 4); single[f]["check_p"] = round(pval(b[1] / s[1] * (1 if single[f]["slope"] > 0 else -1)), 5)
    if keep:
        b, _ = ols(np.hstack([one, zd[:, keep]]), y, g)
        pd_, pc = b[0] + zd[:, keep] @ b[1:], b[0] + zc[:, keep] @ b[1:]
        qa, qb = np.percentile(pd_, 80), np.percentile(pd_, 50)
        k, s = ols(np.stack([np.ones(len(pc)), pc - pc.mean()], 1), yc, gc)
        hs = [float(ols(np.stack([np.ones(int((half == h).sum())), pc[half == h]], 1), yc[half == h], gc[half == h])[0][1]) for h in (0, 1)]
        grp = {"A": pc >= qa, "B": (pc < qa) & (pc >= qb), "C": pc < qb}
        res["model"] = {"intercept": float(b[0]), "coef": {feats[j]: float(v) for j, v in zip(keep, b[1:])},
                        "lo": {feats[j]: float(lo[j]) for j in keep}, "hi": {feats[j]: float(hi[j]) for j in keep},
                        "mu": {feats[j]: float(mu[j]) for j in keep}, "sd": {feats[j]: float(sd[j]) for j in keep},
                        "cut_a": float(qa), "cut_b": float(qb), "deciles": [float(v) for v in np.percentile(pd_, range(5, 100, 5))]}
        res["check"] = {"slope": round(float(k[1]), 3), "p": pval(k[1] / s[1]) if s[1] else 1.0, "slope_halves": [round(v, 3) for v in hs],
                        "grades": {q: mean_ci(yc[m], gc[m]) for q, m in grp.items()},
                        "grades_halves": {q: [mean_ci(yc[m & (half == h)], gc[m & (half == h)]) for h in (0, 1)] for q, m in grp.items()},
                        "grades_select": {q: mean_ci(y[m], g[m]) for q, m in (("A", pd_ >= qa), ("B", (pd_ < qa) & (pd_ >= qb)), ("C", pd_ < qb))}}
    if ml:
        try:
            from sklearn.ensemble import HistGradientBoostingRegressor as H
            m = H(max_iter=150, learning_rate=0.04, max_leaf_nodes=8, min_samples_leaf=max(100, len(y) // 200), l2_regularization=10, random_state=0).fit(X, y)
            q, p = m.predict(X), m.predict(Xc); qa = np.percentile(q, 80)
            k, s = ols(np.stack([np.ones(len(p)), p - p.mean()], 1), yc, gc)
            res["ml"] = {"slope": round(float(k[1]), 3), "p": round(pval(k[1] / s[1]), 5), "top20": mean_ci(yc[p >= qa], gc[p >= qa]), "rest": mean_ci(yc[p < qa], gc[p < qa])}
        except ImportError:
            res["ml"] = None
    return res


def finish(res):
    adj = holm({m: (r.get("check") or {}).get("p", 1.0) for m, r in res.items()})
    for m, r in res.items():
        c = r.get("check")
        r["p_holm"] = round(adj[m], 5)
        r["usable"] = bool(c and adj[m] < 0.05 and all(v > 0 for v in c["slope_halves"]))
        r["winning"] = bool(r["usable"] and (c["grades"]["A"].get("ci_lo") or -1) > 0)
        if c:
            c["p"] = round(c["p"], 6)
    return res


def judge_exits(E, per):
    """E = [[t, sell, hold, brk]]、per = 期間の番号。"""
    import numpy as np
    E = np.asarray(E); g = weeks(E[:, 0]); out = {"n": int(len(E))}
    for k, n in enumerate(("sell", "hold", "brk"), 1):
        out[n] = mean_ci(E[:, k], g); out[n]["sd"] = round(float(E[:, k].std()), 3)
        out[n]["by_period"] = [round(float(E[per == q, k].mean()), 4) for q in range(5)]
    for n, a, b in (("brk_sell", 3, 1), ("brk_hold", 3, 2)):
        out[n] = mean_ci(E[:, a] - E[:, b], g); out[n]["by_period"] = [round(float((E[per == q, a] - E[per == q, b]).mean()), 4) for q in range(5)]
    ok = out["brk_sell"]["ci_lo"] > 0 and sum(v > 0 for v in out["brk_sell"]["by_period"]) >= 4
    out["rule"] = "brk" if ok else "sell"
    return out


def merge(folder):
    import numpy as np
    import backtest as B, fx_signal as F
    res, names = {}, list(PERIODS)
    load = lambda m, p, k: [np.load(f)[k] for f in sorted(glob.glob(f"{folder}/es_{m}_{p}_*.npz"))]
    for m in MODES:
        P = {}
        for p in names:
            x = load(m, p, "rows")
            if len(x) != len(F.SYMBOLS):
                raise SystemExit(f"足りない: {m} {p} {len(x)}")
            P[p] = np.concatenate([v for v in x if len(v)])
        cat = lambda ps: (np.concatenate([P[p] for p in ps]), np.concatenate([np.full(len(P[p]), i) for i, p in enumerate(ps)]))
        (d, kd), (c, kc) = cat(names[:3]), cat(names[3:])
        res[m] = fit_mode((d[:, 0], d[:, 1], d[:, 2:]), kd, (c[:, 0], c[:, 1], c[:, 2:]), kc)
    finish(res)
    ex = [np.concatenate([v for v in load("mtf", p, "exits") if len(v)]) for p in names]
    now = datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST")
    with open(B.OUT, encoding="utf-8") as f:
        bt = json.load(f)
    bt["entry_study"] = {"generated_at": now, "modes": res}
    bt["mtf_exit_study"] = dict(judge_exits(np.concatenate(ex), np.concatenate([np.full(len(v), i) for i, v in enumerate(ex)])), generated_at=now)
    F.write_json(B.OUT, bt)
    print(json.dumps({"entry": bt["entry_study"], "exit": bt["mtf_exit_study"]}, ensure_ascii=False))


def exit_by_grade(folder):
    """mtf の評価(A/B/C)ごとに sell / hold / brk を比べる（5期間すべて）。"""
    import numpy as np
    import backtest as B, fx_signal as F
    with open(B.OUT, encoding="utf-8") as f:
        bt = json.load(f)
    m = bt["entry_study"]["modes"]["mtf"]["model"]
    R, E, per = [], [], []
    for q, p in enumerate(PERIODS):
        for fn in sorted(glob.glob(f"{folder}/es_mtf_{p}_*.npz")):
            z = np.load(fn); ex = {int(e[0]): e for e in z["exits"]}
            for r in z["rows"]:
                if int(r[0]) in ex:
                    R.append(r[2:]); E.append(ex[int(r[0])]); per.append(q)
    X, E, per = np.asarray(R), np.asarray(E), np.asarray(per)
    pred = np.full(len(X), m["intercept"])
    for f, c in m["coef"].items():
        pred += c * (np.clip(X[:, FEATS.index(f)], m["lo"][f], m["hi"][f]) - m["mu"][f]) / m["sd"][f]
    out = {}
    for g, k in (("A", pred >= m["cut_a"]), ("B", (pred < m["cut_a"]) & (pred >= m["cut_b"])), ("C", pred < m["cut_b"])):
        t = weeks(E[k][:, 0]); o = {n: mean_ci(E[k][:, j], t) for j, n in enumerate(("sell", "hold", "brk"), 1)}
        for n in o:
            o[n]["check"] = mean_ci(E[k & (per >= 3)][:, ("sell", "hold", "brk").index(n) + 1], weeks(E[k & (per >= 3)][:, 0]))
        o["hold_sell"] = mean_ci(E[k][:, 2] - E[k][:, 1], t)
        o["hold_sell"]["by_period"] = [round(float((E[k & (per == q)][:, 2] - E[k & (per == q)][:, 1]).mean()), 4) for q in range(5)]
        out[g] = o
    out["rule"] = {"A": "sell" if out["A"]["hold_sell"]["ci_hi"] < 0 else "hold", "B": "sell", "C": "sell"}
    bt["mtf_exit_study"]["by_grade"] = out
    F.write_json(B.OUT, bt)
    print(json.dumps(out, ensure_ascii=False))


def without_early(folder, hours=(6, 7, 8)):
    """答え合わせの8年を、6〜8時台(JST)に建てた取引を除いて集計し直す（2026-12-26）。
       本番の記録では、この時間はスプレッドが中央値5〜16pipsまで開き、合図のほぼ100%をアプリが見送っている。
       式と境目は変えない（選び直さない）。"""
    import numpy as np
    import backtest as B, fx_signal as F
    with open(B.OUT, encoding="utf-8") as f:
        bt = json.load(f)
    out = {}
    for m, bar in (("mtf", 15), ("day", 15), ("swing", 60)):
        r = bt["entry_study"]["modes"][m]; o = out[m] = {}
        z = [np.load(fn)["rows"] for p in ("c1", "c2") for fn in sorted(glob.glob(f"{folder}/es_{m}_{p}_*.npz"))]
        half = np.concatenate([np.full(len(v), i // 4) for i, v in enumerate(z)]); z = np.concatenate(z)
        h = ((z[:, 0] / 3600000 + bar / 60 + 9) % 24).astype(int); early = np.isin(h, hours)
        X, y, g = z[:, 2:], z[:, 1], weeks(z[:, 0])
        o["all"] = {"in": mean_ci(y[~early], g[~early]), "early": mean_ci(y[early], g[early])}
        if "model" not in r:
            continue
        k = r["model"]; pred = np.full(len(X), k["intercept"])
        for f_, c in k["coef"].items():
            pred += c * (np.clip(X[:, FEATS.index(f_)], k["lo"][f_], k["hi"][f_]) - k["mu"][f_]) / k["sd"][f_]
        for q, w in (("A", pred >= k["cut_a"]), ("B", (pred < k["cut_a"]) & (pred >= k["cut_b"])), ("C", pred < k["cut_b"])):
            a = w & ~early
            o[q] = {"in": dict(mean_ci(y[a], g[a]), halves=[mean_ci(y[a & (half == i)], g[a & (half == i)]).get("avg_r") for i in (0, 1)]),
                    "early": mean_ci(y[w & early], g[w & early])}
    bt["entry_study"]["without_early"] = out
    # 降り方（sell/hold）も、同じ取引から早朝を除いて比べ直す。5期間すべて
    k = bt["entry_study"]["modes"]["mtf"]["model"]; R, E, per = [], [], []
    for q, p in enumerate(PERIODS):
        for fn in sorted(glob.glob(f"{folder}/es_mtf_{p}_*.npz")):
            z = np.load(fn); ex = {int(e[0]): e for e in z["exits"]}
            for r in z["rows"]:
                if int(r[0]) in ex and int((r[0] / 3600000 + 0.25 + 9) % 24) not in hours:
                    R.append(r[2:]); E.append(ex[int(r[0])]); per.append(q)
    X, E, per = np.asarray(R), np.asarray(E), np.asarray(per); pred = np.full(len(X), k["intercept"])
    for f_, c in k["coef"].items():
        pred += c * (np.clip(X[:, FEATS.index(f_)], k["lo"][f_], k["hi"][f_]) - k["mu"][f_]) / k["sd"][f_]
    ex_ = {}
    for g_, w in (("A", pred >= k["cut_a"]), ("BC", pred < k["cut_a"]), ("ALL", pred > -9)):
        t = weeks(E[w][:, 0]); ex_[g_] = {n: mean_ci(E[w][:, j], t) for j, n in enumerate(("sell", "hold"), 1)}
        ex_[g_]["hold_sell"] = dict(mean_ci(E[w][:, 2] - E[w][:, 1], t), by_period=[round(float((E[w & (per == q)][:, 2] - E[w & (per == q)][:, 1]).mean()), 4) for q in range(5)])
        c8 = w & (per >= 3); ex_[g_]["check_sell"] = mean_ci(E[c8][:, 1], weeks(E[c8][:, 0]))
    bt["mtf_exit_study"]["without_early"] = ex_
    print(json.dumps(ex_, ensure_ascii=False))
    F.write_json(B.OUT, bt)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "noearly":
        without_early(sys.argv[2])
    elif len(sys.argv) > 2 and sys.argv[1] == "bygrade":
        exit_by_grade(sys.argv[2])
    elif len(sys.argv) > 2 and sys.argv[1] == "merge":
        merge(sys.argv[2])
    else:
        import numpy as np
        m, p, s = os.environ["ES_MODE"], os.environ["ES_PERIOD"], os.environ["ES_SYMBOL"]
        r, e = compute(m, p, s)
        np.savez_compressed(f"es_{m}_{p}_{s}.npz", rows=np.asarray(r, dtype="float64").reshape(-1, 2 + len(FEATS)), exits=np.asarray(e, dtype="float64").reshape(-1, 4))
        print(f"[OK] {m} {p} {s}: {len(r)}件 出口{len(e)}件")
