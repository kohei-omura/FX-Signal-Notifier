#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""trend_filter.py のフィルター（Freqtrade・NOFX の設計を為替向けに直した物）で、ダマシが減るかの検証。

【事前登録 2026-12-26。結果を見る前にコミット。後から変えない。1回だけ回す】
  データ: デューカスコピー、4通貨。アプリと同じ合図・同じ降り方（mtf=根拠A評価は advice、ほかは advice_watch。day/swing=be05_trail）、
     GMOの公表スプレッド控除後のR。6〜8時台(JST)に建てる取引と、アプリが止めている時間帯（デイのNY）は除く（実際に取れないため）
  ■ フィルター6つ × モード3つ（mtf・day・swing）= 18通り。しきい値は trend_filter.py の値で固定（振って探さない）
  ■ 選ぶ期間 D = 2003-11-28〜2018-11-27（5年×3）:
     「通した取引の平均R − 見送った取引の平均R」> 0 の片側p（週ごとの塊で頑健）を18通りで Holm 補正して <0.05、
     かつ3つの5年すべてで差がプラス の物だけを残す
  ■ 答え合わせ C = 2018-11-28〜2026-11-27（8年）。残った物だけに1回当てる。この8年は別の検証でも見ているので、普段(0.05)より厳しくする:
     採用候補 = 差の片側p を残った数で Holm 補正して <0.025、前半4年・後半4年とも差がプラス、
                しかも見送った取引の平均Rの95%区間の上限 < 0（＝見送った物が本当に負けている）
     勝ち     = 採用候補で、しかも通した取引の平均Rの95%区間の下限 > 0
  ■ 参考（合否に使わない）: 残らなかった物の C の数字、根拠の点数(A/B/C)ごとの差（今の点数に上乗せの効果があるか）、
     NOFX の元の値のままだと何%が「狭いレンジ」になるか
  ■ 採用候補が出ても、本番の判定に入れるのは利用者の了解を得てから
"""
import datetime, glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from entry_study import PERIODS, FEATS, Ctx, features, holm, mean_ci, ols, pval, weeks
import trend_filter as T

MODES = ("mtf", "day", "swing")
EARLY = (6, 7, 8)
COLS = 4 + len(T.FILTERS)                    # 時刻・R・評価・NOFXの元の値で狭いか・フィルター6つ


def grade(m, f):
    """点数の評価。2=A, 1=B, 0=C, -1=点数なし。"""
    if not m:
        return -1
    p = m["intercept"] + sum(c * (min(max(f[FEATS.index(k)], m["lo"][k]), m["hi"][k]) - m["mu"][k]) / m["sd"][k] for k, c in m["coef"].items())
    return 2 if p >= m["cut_a"] else 1 if p >= m["cut_b"] else 0


def compute(mode, period, sym, src=None):
    import backtest as B, fx_signal as F
    if src is None:
        import dukascopy
        src = dukascopy.install(F)
    with open(B.OUT, encoding="utf-8") as f:
        model = json.load(f)["entry_study"]["modes"][mode].get("model")
    a, b = PERIODS[period]; B.HIST_DAYS = (b - a).days
    first = int(datetime.datetime.combine(a, datetime.time(), F.JST).timestamp() * 1000)
    st, rows, err = {}, [], []

    def sink(*a):                                  # run_hist は例外を握りつぶすので、ここで覚えておいて最後に止める
        try:
            one(*a)
        except Exception as e:
            err.append(e); raise

    def one(symbol, times, oh, closes, i, side, entry, tp, sl, sl_pips, S, sim, cand, cost, days, bar_min):
        t = times[i]; now = t + bar_min * 60000; at = datetime.datetime.fromtimestamp(now / 1000, F.JST)
        if t < first or at.hour in EARLY or F.session_block_reason(mode, at):
            return
        if not st:
            st.update(x=Ctx(F, symbol, days), f=T.load(F, symbol, days))
        d = 1 if side == "買い" else -1
        v = features(F, st["x"], t, oh, closes, i, d, dict(S, sym=symbol), cost, bar_min); p = st["f"].at(now, d)
        if v is None or p is None:
            return
        g = grade(model, v)
        r = cand.get("be05_trail") if mode != "mtf" else sim.get("advice" if g == 2 else "advice_watch")
        if r is not None:
            rows.append([t, r - cost, g, st["f"].nofx_narrow(now)] + [p[k] for k in T.FILTERS])
    F.STATS_END, F.ENTRY_SINK = b, sink
    try:
        B.run_hist(mode, src, symbols=[sym])
    finally:
        F.STATS_END = F.ENTRY_SINK = None
    if err:
        raise err[0]
    return rows


def compare(y, on, g):
    """通した取引と見送った取引の比較。"""
    import numpy as np
    if min(on.sum(), (~on).sum()) < 30:
        return {"n": int(len(y)), "blocked_pct": round(float((~on).mean() * 100), 1), "p": 1.0, "diff": 0.0}
    b, s = ols(np.stack([np.ones(len(y)), on.astype(float)], 1), y, g)
    return {"blocked_pct": round(float((~on).mean() * 100), 1), "diff": round(float(b[1]), 4), "diff_lo": round(float(b[1] - 1.96 * s[1]), 4),
            "diff_hi": round(float(b[1] + 1.96 * s[1]), 4), "p": pval(b[1] / s[1]), "pass": mean_ci(y[on], g[on]), "blocked": mean_ci(y[~on], g[~on])}


def judge(data):
    """data = {モード: [期間ごとの配列×5]}"""
    import numpy as np
    out = {}
    for m, ps in data.items():
        z = np.concatenate(ps); per = np.concatenate([np.full(len(p), i) for i, p in enumerate(ps)])
        t, y, gr = z[:, 0], z[:, 1], z[:, 2]; g = weeks(t); D, C = per < 3, per >= 3
        r = out[m] = {"nofx_narrow_pct": round(float(z[:, 3].mean() * 100), 1), "all_select": mean_ci(y[D], g[D]), "all_check": mean_ci(y[C], g[C]), "filters": {}}
        for j, k in enumerate(T.FILTERS):
            on = z[:, 4 + j] > 0.5
            part = lambda w: compare(y[w], on[w], g[w])
            r["filters"][k] = {"select": dict(part(D), by5y=[part(per == q)["diff"] for q in range(3)]),
                               "check": dict(part(C), halves=[part(per == q)["diff"] for q in (3, 4)]),
                               "check_by_grade": {n: part(C & (gr == q)) for n, q in (("A", 2), ("B", 1), ("C", 0)) if (gr == q).any()}}
    cell = {(m, k): v for m, r in out.items() for k, v in r["filters"].items()}
    adj = holm({c: v["select"]["p"] for c, v in cell.items()})
    keep = [c for c, v in cell.items() if adj[c] < 0.05 and all(x > 0 for x in v["select"]["by5y"])]
    adj2 = holm({c: cell[c]["check"]["p"] for c in keep})
    for c, v in cell.items():
        k = v["check"]; v["p_select"] = round(adj[c], 5); v["selected"] = c in keep
        v["p_check"] = round(adj2[c], 5) if c in keep else None
        v["adopt"] = bool(c in keep and adj2[c] < 0.025 and all(x > 0 for x in k["halves"]) and k["blocked"]["ci_hi"] < 0)
        v["win"] = bool(v["adopt"] and k["pass"]["ci_lo"] > 0)
        for w in [v["select"], k] + list(v["check_by_grade"].values()):
            w["p"] = round(w["p"], 6)
    return out


def merge(folder):
    import numpy as np
    import backtest as B, fx_signal as F
    data = {}
    for m in MODES:
        data[m] = []
        for p in PERIODS:
            fs = sorted(glob.glob(f"{folder}/fs_{m}_{p}_*.npz"))
            if len(fs) != len(F.SYMBOLS):
                raise SystemExit(f"足りない: {m} {p} {len(fs)}")
            data[m].append(np.concatenate([np.load(f)["rows"] for f in fs]))
    res = judge(data)
    with open(B.OUT, encoding="utf-8") as f:
        bt = json.load(f)
    bt["filter_study"] = {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"), "modes": res}
    F.write_json(B.OUT, bt)
    print(json.dumps(bt["filter_study"], ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "merge":
        merge(sys.argv[2])
    else:
        import numpy as np
        m, p, s = os.environ["ES_MODE"], os.environ["ES_PERIOD"], os.environ["ES_SYMBOL"]
        r = compute(m, p, s)
        np.savez_compressed(f"fs_{m}_{p}_{s}.npz", rows=np.asarray(r, dtype="float64").reshape(-1, COLS))
        print(f"[OK] {m} {p} {s}: {len(r)}件")
