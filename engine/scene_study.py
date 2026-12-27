#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「今と似た場面」を過去から大量に探して勝率を読むAIは、勝てるか（将棋AIのような先読みの代わり）。

【事前登録 2026-12-28。結果を見る前にコミット。後から変えない。1回だけ回す】
  ■ やり方: 1年ずつ前へ進む。Y年を当てる時は、Y年より前だけで学ぶ（学習＝Yの2年前まで、境目決め＝直前の2年、本番＝Y年。間を5日空ける）。
     本番は 2010〜2026年の17年。学習に使った年の成績は数えない
  ■ 読み方（2つの平均。どちらも「1回あたりの見込みR」を出す）:
     似た場面 = 特徴をそろえた距離が近い過去の場面（最大500個）の、その後の結果の平均
     機械学習 = 勾配ブースティング（HistGradientBoosting。設定は下の値で固定。振って探さない）
  ■ 対象（4つ）:
     scene = アプリの合図とは無関係に、1時間ごと・4通貨の全場面で、買いと売りの見込みを比べて良い方。境目は直前2年の上位10%、かつ見込みがプラス。
             損切り=1時間ATR×1.8、利確=その1.8倍、72時間で時間切れ。同じ通貨は決済するまで次を建てない
     swing・mtf・day = アプリの合図のうち、見込みが直前2年の上位20%に入る物だけを取る（特徴は entry_study の19個、降り方は今のアプリと同じ）
  ■ 除く物: 6〜8時台に建てる取引、デイのNY時間（実際に取れない）。GMOの公表スプレッドは引く。スワップは入れない
  ■ 合格（全部を満たす）:
     1) 17年の平均R > 0 の片側p（週ごとの塊で頑健）を4つで Holm 補正して <0.05、かつ95%区間の下限 > 0
     2) 前半(2010〜2017)・後半(2018〜2026)・直近5年(2022〜2026)の平均がすべてプラス
     3) 1回あたり0.5pipsの滑りを足しても平均がプラス
     4) 割引シャープ（試した数 N=204。pro_report と同じ計算、1回のリスク1%）が95%以上
     「有望」 = 1)の区間の下限 > 0 と 2) だけを満たす
  ■ 正直な注意: swing・mtf・day は、2018〜2026年の機械学習の参考値（早朝込み）を一度見ている。scene は初めて見る
  ■ 合格しても、すぐ通知には使わない。裏で記録だけして、これから先の実際の結果で確かめてから決める
"""
import datetime, glob, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np

JST = datetime.timezone(datetime.timedelta(hours=9))
SYMS = ("USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY")
SPREAD = {"USD_JPY": 0.2, "EUR_JPY": 0.4, "GBP_JPY": 0.9, "AUD_JPY": 0.5}
YEARS = tuple(range(2010, 2027))
EARLY = (6, 7, 8)
SL_ATR, TP_R, HOLD = 1.8, 1.8, 72
TOP = {"scene": 10, "swing": 20, "mtf": 20, "day": 20}
K, EMBARGO, SLIP, N_TRIALS = 500, 5 * 86400000, 0.5, 204
WARM = 520
RET = (1, 3, 6, 12, 24, 72, 120, 240)
NAMES = [f"r{n}" for n in RET] + ["rsi", "pos24", "pos120", "pos480", "volr", "atrp", "e20_50", "e50_200", "c_200", "body", "range", "hs", "hc", "wd",
                                  "oth3", "oth24", "oth120", "rel24", "dom"]


def year_ms(y):
    return int(datetime.datetime(y, 1, 1, tzinfo=JST).timestamp() * 1000)


# ---------- 場面を作る ----------
def ema(c, p):
    out = np.empty_like(c); k = 2 / (p + 1); e = c[0]
    for i, x in enumerate(c):
        e = x * k + e * (1 - k); out[i] = e
    return out


def wilder(x, p):
    out = np.empty_like(x); a = x[0]
    for i, v in enumerate(x):
        a = a + (v - a) / p; out[i] = a
    return out


def roll(x, n, f):
    """直近 n 本（自分を含む）の最大・最小"""
    from numpy.lib.stride_tricks import sliding_window_view as w
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = f(w(x, n), axis=1)
    return out


def lag(c, n):
    out = np.full(len(c), np.nan); out[n:] = c[:-n]
    return out


def base(t, h, l, c):
    """その通貨だけで決まる特徴。どの行も、その足が確定した時点までの値だけを使う。"""
    pc = lag(c, 1); pc[0] = c[0]
    a = wilder(np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc))), 14)
    d = c - pc; up, dn = wilder(np.maximum(d, 0), 14), wilder(np.maximum(-d, 0), 14)
    R = {n: (c - lag(c, n)) / (a * math.sqrt(n)) for n in RET}
    pos = lambda n: (lambda hi, lo: (c - lo) / np.maximum(hi - lo, 1e-9) - 0.5)(roll(h, n, np.max), roll(l, n, np.min))
    e20, e50, e200 = ema(c, 20), ema(c, 50), ema(c, 200)
    cs = np.cumsum(np.insert(a, 0, 0.0)); m480 = np.full(len(c), np.nan); m480[479:] = (cs[480:] - cs[:-480]) / 480
    j = (t // 1000 + 3600 + 9 * 3600); hour = (j // 3600) % 24; wd = (j // 86400 + 3) % 7
    dom = np.array([datetime.datetime.fromtimestamp(int(x), datetime.timezone.utc).day for x in j])
    X = [R[n] for n in RET] + [up / np.maximum(up + dn, 1e-12) - 0.5, pos(24), pos(120), pos(480), np.log(a / m480), np.log(a / c), (e20 - e50) / a, (e50 - e200) / a,
                               (c - e200) / a / 4, d / a, (h - l) / a, np.sin(hour * math.pi / 12), np.cos(hour * math.pi / 12), wd / 2.0 - 1]
    return np.stack(X, 1), a, R, hour, wd, dom


def outcome(h, l, c, a, side, spread):
    """各足の終値で建てた時のR（コスト後）と、決済までの本数。同じ足で両方に届いたら損切り扱い。"""
    n = len(c); sl = a * SL_ATR; r = np.full(n, np.nan); dur = np.full(n, HOLD); live = np.ones(n, bool)
    for k in range(1, HOLD + 1):
        i = np.nonzero(live[:n - k])[0]; j = i + k
        worst, best = ((l[j], h[j]) if side > 0 else (h[j], l[j])); e = c[i]; s = sl[i]
        lost, won = (worst - e) * side <= -s, (best - e) * side >= TP_R * s
        r[i[lost]] = np.minimum(-1.0, ((best - e) * side / s)[lost])         # 窓を開けて飛んだ時は、その足の一番ましな値で切れたとする
        w = won & ~lost; r[i[w]] = TP_R
        done = lost | won
        if k == HOLD:
            z = ~done; r[i[z]] = ((c[j] - e) * side / s)[z]; done[:] = True
        dur[i[done]] = k; live[i[done]] = False
    return r - spread * 0.01 / sl, dur


def scenes(bars):
    """bars={通貨: (t,h,l,c)} → 全通貨の場面を1つの表に。列は NAMES。"""
    B = {s: base(*bars[s]) for s in SYMS}; out = []
    for q, s in enumerate(SYMS):
        t, h, l, c = bars[s]; X, a, R, hour, wd, dom = B[s]; oth = []
        for n in (3, 24, 120):
            col = []
            for o in SYMS:
                if o != s:
                    i = np.searchsorted(bars[o][0], t, "right") - 1; v = B[o][2][n][np.maximum(i, 0)].copy()
                    v[(i < 0) | (t - bars[o][0][np.maximum(i, 0)] > 4 * 3600000)] = np.nan; col.append(v)
            oth.append(np.mean(col, 0))
        X = np.column_stack([X, *oth, R[24] - oth[1], np.where(dom <= 5, 1.0, np.where(dom >= 25, -1.0, 0.0))])
        L, dl = outcome(h, l, c, a, 1, SPREAD[s]); S, ds = outcome(h, l, c, a, -1, SPREAD[s])
        ok = np.isfinite(X).all(1) & np.isfinite(L) & np.isfinite(S) & ~np.isin(hour, EARLY); ok[:WARM] = False
        out.append(np.column_stack([t, np.full(len(t), q), L, S, dl, ds, SLIP * 0.01 / (a * SL_ATR), X])[ok])
    z = np.concatenate(out)
    return z[np.argsort(z[:, 0], kind="stable")]


# ---------- 読む ----------
def similar(Xa, Ya, Xb, k):
    """似た場面 k 個の結果の平均。"""
    mu, sd = Xa.mean(0), Xa.std(0) + 1e-9; f = lambda x: np.clip((x - mu) / sd, -4, 4).astype("float32")
    A, B, Y = f(Xa), f(Xb), Ya.astype("float32"); a2 = (A * A).sum(1); out = np.empty((len(B), Y.shape[1]), "float32")
    for i in range(0, len(B), 256):
        q = B[i:i + 256]; D = a2 - 2 * (q @ A.T)                               # 自分の長さは全員同じなので足さなくてよい
        out[i:i + 256] = Y[np.argpartition(D, k, axis=1)[:, :k]].mean(1)
    return out


def predict(Xa, Ya, Xb):
    from sklearn.ensemble import HistGradientBoostingRegressor as H
    n = len(Xa); k = min(K, max(50, n // 40))
    g = np.stack([H(max_iter=200, learning_rate=0.04, max_leaf_nodes=15, min_samples_leaf=max(100, n // 400), l2_regularization=10, random_state=0)
                  .fit(Xa, Ya[:, j]).predict(Xb) for j in range(Ya.shape[1])], 1)
    return (g + similar(Xa, Ya, Xb, k)) / 2


def walk(t, X, Y, y):
    """Y年の見込みと、直前2年で決めた境目。戻り値 (Y年の行, 見込み, 直前2年の見込み)"""
    a, c, e = year_ms(y - 2) - EMBARGO, year_ms(y - 2), year_ms(y)
    tr, ca, te = t < a, (t >= c) & (t < e - EMBARGO), (t >= e) & (t < year_ms(y + 1))
    p = predict(X[tr], Y[tr], X[ca | te]); w = ca[ca | te]
    return te, p[~w], p[w]


def scene_year(z, y):
    """→ [[時刻, 通貨, 向き, R, 滑り, 見込み]]"""
    te, p, pc = walk(z[:, 0], z[:, 7:], z[:, 2:4], y); q = z[te]; thr = max(0.0, np.percentile(pc.max(1), 100 - TOP["scene"]))
    side = p.argmax(1); best = p.max(1); free, out = {}, []
    for i in np.nonzero(best >= thr)[0]:
        t, s, d = q[i, 0], q[i, 1], side[i]
        if t < free.get(s, 0):
            continue
        free[s] = t + q[i, 4 + d] * 3600000                                    # 本数で数えるので、週末をまたぐと実際より早く空く（取引が増える側）
        out.append([t, s, 1 - 2 * d, q[i, 2 + d], q[i, 6], best[i]])
    return np.array(out).reshape(-1, 6)


def app_year(z, m, y):
    te, p, pc = walk(z[:, 0], z[:, 4:], z[:, 2:3], y); k = p[:, 0] >= np.percentile(pc[:, 0], 100 - TOP[m]); q = z[te][k]
    return np.column_stack([q[:, 0], q[:, 1], np.zeros(len(q)), q[:, 2], q[:, 3], p[k, 0]])


def load_app(folder, m):
    """entry_study の結果 → [時刻, 通貨, R, 滑り, 特徴19個]。実際に取れない時間は除く。"""
    import entry_study as E
    bar = 60 if m == "swing" else 15; out = []
    for fn in sorted(glob.glob(f"{folder}/es_{m}_*.npz")):
        s = SYMS.index(os.path.basename(fn)[:-4].split("_", 3)[3]); r = np.load(fn)["rows"]
        if len(r):
            out.append(np.column_stack([r[:, 0], np.full(len(r), s), r[:, 1], r[:, 2 + E.FEATS.index("cost")] * SLIP / SPREAD[SYMS[s]], r[:, 2:]]))
    z = np.concatenate(out); h = ((z[:, 0] / 3600000 + bar / 60 + 9) % 24).astype(int)
    z = z[~np.isin(h, EARLY) & ~((m == "day") & ((h >= 21) | (h < 6)))]
    return z[np.argsort(z[:, 0], kind="stable")]


# ---------- 判定 ----------
def judge(T, base_avg):
    from entry_study import mean_ci, ols, pval, holm, weeks
    import pro_report as P
    res, ps = {}, {}
    for m, z in T.items():
        y = z[:, 3]; g = weeks(z[:, 0]); yr = np.array([datetime.datetime.fromtimestamp(t / 1000, JST).year for t in z[:, 0]])
        b, s = ols(np.ones((len(y), 1)), y, g); part = lambda k: mean_ci(y[k], g[k])
        days = [(datetime.datetime.fromtimestamp(t / 1000, JST).date(), v) for t, v in z[:, [0, 3]]]
        _, r = P.daily(days, datetime.date(YEARS[0], 1, 1), datetime.date(2026, 11, 27), 1.0)
        lose = -y[y <= 0].sum(); ps[m] = pval(b[0] / s[0])
        res[m] = {"all": mean_ci(y, g), "base": round(base_avg[m], 4), "p": ps[m], "first": part(yr < 2018), "second": part(yr >= 2018), "recent5": part(yr >= 2022),
                  "slip_avg": round(float((y - z[:, 4]).mean()), 4), "pf": round(float(y[y > 0].sum() / lose), 3) if lose else None,
                  "sharpe": round(P.metrics(r)["sharpe"], 3), "mdd": round(P.metrics(r)["mdd"], 1), "dsr": round(P.deflated(r, N_TRIALS)["dsr"], 1),
                  "by_year": {str(v): [int((yr == v).sum()), round(float(y[yr == v].mean()), 3)] for v in np.unique(yr)}, "pred": round(float(z[:, 5].mean()), 4)}
    adj = holm(ps)
    for m, r in res.items():
        r["p_holm"] = round(adj[m], 5); r["p"] = round(r["p"], 6)
        same = all((r[k].get("avg_r") or -1) > 0 for k in ("first", "second", "recent5"))
        r["hope"] = bool((r["all"].get("ci_lo") or -1) > 0 and same)
        r["pass"] = bool(r["hope"] and adj[m] < 0.05 and r["slip_avg"] > 0 and r["dsr"] >= 95)
    return res


def hourly(src, sym, a, b):
    rows, d = {}, a
    while d <= b:
        rows.update(src.klines(sym, d.strftime("%Y%m%d"), "1hour")); d += datetime.timedelta(days=1)
    t = np.array(sorted(rows), dtype="float64"); v = np.array([rows[int(x)] for x in t])
    return np.column_stack([t, v])


# ---------- 結果を見た後の点検（2026-12-28。合否には使わない） ----------
# スワップを入れていない・週末をまたぐ時に次を早く建てている、の2点で成績が良く見えていないかを見る。
# 金利は各年の政策金利のおおよその平均（%）。買いは差から0.4%を引いて受け取り、売りは0.4%を足して払うとする（業者の取り分の目安）
RATE = {"USD": (.2, .1, .1, .1, .1, .1, .4, 1.0, 1.9, 2.2, .4, .1, 1.9, 5.1, 5.15, 4.2, 3.6), "EUR": (.5, .9, .3, .1, .05, -.2, -.4, -.4, -.4, -.4, -.5, -.5, .1, 3.3, 3.7, 2.2, 2.0),
        "GBP": (.5, .5, .5, .5, .5, .5, .4, .3, .6, .75, .2, .1, 1.5, 4.7, 5.1, 4.2, 3.6), "AUD": (4.4, 4.7, 3.6, 2.7, 2.5, 2.1, 1.7, 1.5, 1.5, 1.1, .3, .1, 1.3, 3.9, 4.35, 3.9, 3.8),
        "JPY": (.1, .1, .1, .1, .1, .1, 0, 0, 0, 0, 0, 0, 0, 0, .15, .5, .9)}


def after(t, bars):
    """t から取引時間で bars 時間あと（土曜7時〜月曜7時は飛ばす）の時刻。"""
    d = datetime.datetime.fromtimestamp(t / 1000 + 3600, JST); left = int(bars)
    while left > 0:
        d += datetime.timedelta(hours=1)
        if not ((d.weekday() == 5 and d.hour >= 7) or d.weekday() == 6 or (d.weekday() == 0 and d.hour < 7)):
            left -= 1
    return d.timestamp() * 1000 - 3600000


def explain(folder):
    from entry_study import mean_ci, weeks
    import pro_report as P
    z = np.load(f"{folder}/scenes.npy"); T = np.concatenate([np.load(f"{folder}/t_scene_{y}.npy") for y in YEARS])
    key = {(a, b): i for i, (a, b) in enumerate(zip(z[:, 0], z[:, 1]))}; free, rows = {}, []
    for t, q, side, r, slip, pred in T:
        i = key[(t, q)]; dur = z[i, 4 if side > 0 else 5]; end = after(t, dur); n = slip and SLIP / slip        # n = 損切り幅(pips)
        d = datetime.datetime.fromtimestamp(t / 1000 + 3600000 / 1000, JST); y = d.year - 2010; s = SYMS[int(q)]
        nights = (end - t) / 86400000; diff = RATE[s[:3]][y] - RATE["JPY"][y]; atr = n * 0.01 / SL_ATR; px = atr / math.exp(z[i, 7 + NAMES.index("atrp")])
        swap = px * (diff * side - 0.4) / 100 / 365 * nights / (n * 0.01)
        ok = t >= free.get(q, 0)
        if ok:
            free[q] = end
        rows.append([t, q, side, r, swap, nights, ok, d.hour, n])
    x = np.array(rows, float); g = weeks(x[:, 0]); yr = np.array([datetime.datetime.fromtimestamp(t / 1000, JST).year for t in x[:, 0]])
    f = lambda k, y=None: (lambda v: [v.get("n"), v.get("avg_r"), v.get("ci_lo"), v.get("ci_hi")])(mean_ci((x[:, 3] if y is None else y)[k], g[k]))
    al, one, net = np.ones(len(x), bool), x[:, 6] > 0, x[:, 3] + x[:, 4]
    def dsr(k, v):
        _, r = P.daily([(datetime.datetime.fromtimestamp(t / 1000, JST).date(), w) for t, w in zip(x[k, 0], v[k])], datetime.date(2010, 1, 1), datetime.date(2026, 11, 27), 1.0)
        return {a: round(b, 2) for a, b in {**P.metrics(r), **P.deflated(r, N_TRIALS)}.items() if a in ("sharpe", "mdd", "dsr", "cagr")}
    ses = lambda a, b: (x[:, 7] >= a) & (x[:, 7] < b)
    out = {"all": f(al), "buy": f(x[:, 2] > 0), "sell": f(x[:, 2] < 0), "nights": round(float(x[:, 5].mean()), 2), "sl_pips": round(float(np.median(x[:, 8])), 1),
           "swap_buy": round(float(x[x[:, 2] > 0, 4].mean()), 4), "swap_sell": round(float(x[x[:, 2] < 0, 4].mean()), 4),
           "one_at_a_time": f(one), "with_swap": f(al, net), "one_with_swap": f(one, net), "one_with_swap_recent5": f(one & (yr >= 2022), net), "one_with_swap_2018on": f(one & (yr >= 2018), net),
           "score_one_with_swap": dsr(one, net), "pairs": {s: f(one & (x[:, 1] == i), net) for i, s in enumerate(SYMS)},
           "hours": {"9-15": f(one & ses(9, 15), net), "15-21": f(one & ses(15, 21), net), "21-24": f(one & ses(21, 24), net), "0-6": f(one & ses(0, 6), net)},
           "gross_cost_break_even_pips": round(float(net[one].mean() / (SLIP / x[one, 8]).mean() * SLIP), 2)}
    print("[点検]", json.dumps(out, ensure_ascii=False))
    return out


def main(cmd, *a):
    if cmd == "bars":
        import dukascopy
        np.save(f"bars_{a[0]}.npy", hourly(dukascopy.Source(), a[0], datetime.date(2003, 11, 28), datetime.date(2026, 11, 27)))
    elif cmd == "scenes":
        b = {s: tuple(np.load(f"{a[0]}/bars_{s}.npy").T) for s in SYMS}; z = scenes(b); np.save("scenes.npy", z.astype("float64")); print("場面", len(z))
    elif cmd == "year":
        y = int(a[1]); z = np.load(f"{a[0]}/scenes.npy"); r = scene_year(z, y); np.save(f"t_scene_{y}.npy", r); print(y, len(r))
    elif cmd == "app":
        z = load_app(a[0], a[1])
        for y in YEARS:
            np.save(f"t_{a[1]}_{y}.npy", app_year(z, a[1], y))
        np.save(f"b_{a[1]}.npy", z[z[:, 0] >= year_ms(YEARS[0]), 2])
    elif cmd == "explain":
        import fx_signal as F, backtest as B
        with open(B.OUT, encoding="utf-8") as f:
            bt = json.load(f)
        bt["scene_study"]["after"] = explain(a[0]); F.write_json(B.OUT, bt)
    elif cmd == "merge":
        import fx_signal as F, backtest as B
        T, base_ = {}, {}
        for m in TOP:
            fs = [f"{a[0]}/t_{m}_{y}.npy" for y in YEARS]; T[m] = np.concatenate([np.load(f) for f in fs])
        z = np.load(f"{a[0]}/scenes.npy"); base_["scene"] = float(z[z[:, 0] >= year_ms(YEARS[0]), 2:4].mean())
        for m in ("swing", "mtf", "day"):
            base_[m] = float(np.load(f"{a[0]}/b_{m}.npy").mean())
        res = judge(T, base_)
        with open(B.OUT, encoding="utf-8") as f:
            bt = json.load(f)
        bt["scene_study"] = {"generated_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"), "scenes": len(z), "modes": res}
        F.write_json(B.OUT, bt); print(json.dumps(bt["scene_study"], ensure_ascii=False))


if __name__ == "__main__":
    main(*sys.argv[1:])
