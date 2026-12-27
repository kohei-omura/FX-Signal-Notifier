#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""長期バックテスト（1日1回・5分ごとの通知とは別枠）。

status.json に載る統計は直近8日ぶんしかない。しかも4通貨とも円クロスで値動きが
強く相関するため、実質の独立サンプルは件数が示すよりずっと少ない。
「判定そのものに優位性があるのか」「しきい値を上げれば直るのか」を判断するには
足りないので、期間を延ばして同じ集計をやり直す。

判定ロジックは fx_signal.py のものをそのまま使う（二重実装を作らない）。
出力: backtest.json（ツール画面が読む）
"""
import datetime, json, os, sys, time

import fx_signal as F

# モード別の検証期間。1分足は本数が多いので短めにする。
# swing は120日で125件しか出ず判定不能だったため1年に延ばした。
# day も90日では有望候補(上位足押し目)が205件しか出ず判定できなかったため1年に延ばす。
WINDOWS = {"scalp": (14, 30000), "day": (365, 40000), "swing": (365, 9000),
           "mtf": (365, 40000)}
# しきい値を実際の運用ルールとして振ってみる。事後にスコア帯で切り分けるのとは違い、
# エントリー地点そのものが変わる。
SWEEP_TH = [0.40, 0.50, 0.55, 0.60, 0.65, 0.70]
# mtfの押し目/戻りRSI基準。50をはさんで対称に振る（買いは lo 以下、売りは hi 以上）。
# 実運用は (40,60)。緩めるほど当たりは増えるが浅い戻りで入ることになる。
SWEEP_PULLBACK = [(30, 70), (35, 65), (38, 62), (40, 60), (42, 58), (45, 55), (48, 52)]
MODES = [m.strip() for m in os.environ.get("BACKTEST_MODES", "scalp,day,swing,mtf").split(",") if m.strip()]
OUT = F.data_path("backtest.json")


def pool_summary(parts):
    """通貨ごとの集計を1つにまとめる。

       期待Rは件数で重み付けした平均でよいが、信頼区間は各通貨の区間を平均しても
       正しくない。全体の分散＝群内分散＋群間分散（全分散の法則）で出し直す。"""
    n = sum(p["n"] for p in parts)
    if not n:
        return {"n": 0}
    mean = sum(p["avg_r"] * p["n"] for p in parts) / n
    within = sum((p["n"] - 1) * (p.get("sd", 0.0) ** 2) for p in parts)
    between = sum(p["n"] * (p["avg_r"] - mean) ** 2 for p in parts)
    var = (within + between) / (n - 1) if n > 1 else 0.0
    se = (var / n) ** 0.5
    return {"n": n,
            "winrate": round(sum((p.get("winrate") or 0) * p["n"] for p in parts) / n),
            "avg_r": round(mean, 3),
            "avg_r_gross": round(sum(p.get("avg_r_gross", p["avg_r"]) * p["n"] for p in parts) / n, 3),
            "cost_r": round(sum(p.get("cost_r", 0.0) * p["n"] for p in parts) / n, 3),
            "sd": round(var ** 0.5, 4),
            "ci_lo": round(mean - 1.96 * se, 3),
            "ci_hi": round(mean + 1.96 * se, 3)}


def sweep_thresholds(mode):
    """しきい値を振って、それぞれを運用ルールとして回した場合の期待Rを出す。

       ★注意: 6通り試せば、優位性が無くても偶然どれかが良く見える（多重比較）。
       そのため前半だけで最良のしきい値を選び、後半（未使用データ）で検証する。
       後半でも保っていなければ、それは過去に合わせただけの数字。"""
    rows = []
    for th in SWEEP_TH:
        parts = []
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, th_override=th)
            except Exception as e:
                print(f"[WARN] sweep {mode}/{sym}/th={th} 失敗: {e}", file=sys.stderr)
                continue
            if st and st.get("policies"):
                parts.append(st["policies"])
        if not parts:
            continue
        row = {"th": th}
        for k in F.EXIT_POLICIES:
            got = [p[k] for p in parts if k in p]
            if got:
                row[k] = pool_summary(got)
        if any(k in row for k in F.EXIT_POLICIES):
            rows.append(row)
    return rows


def sweep_pullback(mode):
    """mtfの押し目/戻りRSI基準を振る。

       mtfの entry_side は th を見ないため sweep_thresholds では何も動かない
       （6通りとも同じ結果になる）。エントリー地点が実際に変わるのはこちら。

       ★7通り試せば、優位性が無くても偶然どれかは良く見える。
       採否は holdout_pullback（前半で選び後半で試す）で必ず確認すること。"""
    rows = []
    for pb in SWEEP_PULLBACK:
        parts = []
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, pullback_override=pb)
            except Exception as e:
                print(f"[WARN] pullback {mode}/{sym}/{pb} 失敗: {e}", file=sys.stderr)
                continue
            if st and st.get("policies"):
                parts.append(st["policies"])
        if not parts:
            continue
        row = {"lo": pb[0], "hi": pb[1]}
        for k in F.EXIT_POLICIES:
            got = [p[k] for p in parts if k in p]
            if got:
                row[k] = pool_summary(got)
        if any(k in row for k in F.EXIT_POLICIES):
            rows.append(row)
    return rows


def holdout_pullback(mode, policy="advice"):
    """前半で最良のRSI基準を選び、後半（選定に使っていないデータ）で試す。"""
    def run(pb, rng):
        parts = []
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, pullback_override=pb, entry_range=rng)
            except Exception:
                continue
            if st and st.get("policies", {}).get(policy):
                parts.append(st["policies"][policy])
        return pool_summary(parts) if parts else None

    first = {}
    for pb in SWEEP_PULLBACK:
        r = run(pb, (0.0, 0.5))
        if r and r["n"] >= 30:
            first[pb] = r
    if not first:
        return None
    best = max(first, key=lambda t: first[t]["avg_r"])
    second = run(best, (0.5, 1.0))
    return {"policy": policy, "best": list(best),
            "first_half": first[best], "second_half": second,
            "candidates": {f"{a}/{b}": first[(a, b)]["avg_r"] for a, b in first}}


def holdout(mode, policy="advice"):
    """前半で最良のしきい値を選び、後半（選定に使っていないデータ）で試す。
       前半だけを見て決めたルールが後半でも通用するかを見る、過学習のチェック。"""
    def run(th, rng):
        parts = []
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, th_override=th, entry_range=rng)
            except Exception:
                continue
            if st and st.get("policies", {}).get(policy):
                parts.append(st["policies"][policy])
        return pool_summary(parts) if parts else None

    first = {}
    for th in SWEEP_TH:
        r = run(th, (0.0, 0.5))
        if r and r["n"] >= 30:
            first[th] = r
    if not first:
        return None
    best = max(first, key=lambda t: first[t]["avg_r"])
    second = run(best, (0.5, 1.0))
    return {"policy": policy, "best_th": best,
            "first_half": first[best], "second_half": second,
            "candidates": {str(t): first[t]["avg_r"] for t in first}}


def _tech_entry_rule(ctx, i):
    """tech だけでエントリーを判定する候補ルール。

       現行は total(=TECH_W*tech + FUND_W*fund) をしきい値と比べている。
       fund は通貨ごとの固定値（USD/JPY +0.5 等）なので、スイング(0.45:0.55)
       では +0.275 の下駄になり、total の下限が -0.175 までしか下がらない。
       売りには -0.45 が要るので、スイングは構造上1件も売れない
       （実測1年386件すべて買い）。tech は [-1,1] で対称なので両方向に出せる。"""
    a = ctx["atr"][i]
    if a is None or i + 1 < ctx["min_len"]:
        return None
    ef, es, rv = ctx["ef"][i], ctx["es"][i], ctx["rsi"][i]
    md, bb, ax = ctx["macd"][i], ctx["bb"][i], ctx["adx"][i]
    if None in (ef, es, rv) or None in (md, bb, ax):
        return None
    t = F._compose_score(ctx["symbol"], ctx["closes"][i], ef, es, rv,
                         md[0], md[1], bb[0], bb[1], a, ax[0])["tech"]
    th = ctx["th"]
    return "買い" if t >= th else ("売り" if t <= -th else None)


def entry_variant_holdout(mode):
    """エントリー候補（tech判定）を、前半で測って後半で当てる。

       現行ルールも同じ区間で測って並べる。片方だけ良い区間を選んで
       比べてしまわないため。"""
    out = {}
    for lab, rng in (("first_half", (0.0, 0.5)), ("second_half", (0.5, 1.0))):
        cur, var = [], []
        for sym in F.SYMBOLS:
            try:
                a = F.compute_signal_stats(sym, entry_range=rng)
                b = F.compute_signal_stats(sym, entry_range=rng, rule=_tech_entry_rule)
            except Exception as e:
                print(f"[WARN] {mode}/{sym} エントリー候補 失敗: {e}", file=sys.stderr)
                continue
            if a and (a.get("policies") or {}).get("advice"):
                cur.append(a["policies"]["advice"])
            if b and (b.get("policies") or {}).get("advice"):
                var.append(b["policies"]["advice"])
        row = {}
        if cur:
            row["現行(total判定)"] = pool_summary(cur)
        if var:
            row["候補(tech判定)"] = pool_summary(var)
        out[lab] = row
    return out


def filter_holdout(mode):
    """前半で測った絞り込みが、後半でも通用するかを確かめる。

       条件を後から探すと必ず何か当たるので、条件は DAY_FILTERS に固定し、
       前半(0〜50%)と後半(50〜100%)を別々に測って並べるだけにする。
       前半だけ良くて後半で消えるものは、採用してはいけない。"""
    out = {}
    for lab, rng in (("first_half", (0.0, 0.5)), ("second_half", (0.5, 1.0))):
        parts = {}
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, entry_range=rng)
            except Exception as e:
                print(f"[WARN] {mode}/{sym} 絞り込み検証 失敗: {e}", file=sys.stderr)
                continue
            if not st:
                continue
            for k, v in (st.get("filters") or {}).items():
                parts.setdefault(k, []).append(v)
            base = (st.get("policies") or {}).get("advice")
            if base:
                parts.setdefault("絞り込みなし", []).append(base)
        out[lab] = {k: pool_summary(v) for k, v in parts.items() if v}
    return out


def exit_holdout(mode):
    """出口の候補（F.EXIT_CANDIDATES）を、前半と後半で別々に測る。

       比べる相手は現行の「🎯推奨で降りる」(advice) と「TPまで持つ」(tp_sl)。
       採用の条件は先に決めておく：前半・後半の両方で advice を上回ること。"""
    out = {}
    for lab, rng in (("first_half", (0.0, 0.5)), ("second_half", (0.5, 1.0)), ("all", None)):
        parts = {}
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, entry_range=rng)
            except Exception as e:
                print(f"[WARN] {mode}/{sym} 出口候補 失敗: {e}", file=sys.stderr)
                continue
            if not st:
                continue
            for k in ("tp_sl", "advice"):
                v = (st.get("policies") or {}).get(k)
                if v:
                    parts.setdefault(k, []).append(v)
            for k, v in (st.get("exit_cand") or {}).items():
                parts.setdefault(k, []).append(v)
        out[lab] = {k: pool_summary(v) for k, v in parts.items() if v}
    a, b = out.get("first_half") or {}, out.get("second_half") or {}
    def beats(base):
        return [k for k in ("advice",) + tuple(F.EXIT_CANDIDATES)
                if k != base and k in a and k in b and base in a and base in b
                and a[k]["avg_r"] > a[base]["avg_r"] and b[k]["avg_r"] > b[base]["avg_r"]]
    out["passed"] = [k for k in beats("advice") if k != "advice"]
    # 使う人はOCOでTP/SLまで持つ。比べる相手はその持ち方（tp_sl）。
    # fx_signal.EXIT_RULE はここに出たものから選ぶ。
    out["passed_vs_oco"] = beats("tp_sl")
    return out


def session_holdout(mode):
    """建てた時間帯（JST）別の成績を、前半と後半で別々に測る。
       実際の取引では欧州時間だけが勝っていた。1年でも前半・後半とも同じ向きかを見る。"""
    out = {}
    for lab, rng in (("first_half", (0.0, 0.5)), ("second_half", (0.5, 1.0)), ("all", None)):
        parts = {}
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, entry_range=rng)
            except Exception as e:
                print(f"[WARN] {mode}/{sym} 時間帯検証 失敗: {e}", file=sys.stderr)
                continue
            for pol, per in ((st or {}).get("sessions") or {}).items():
                for k, v in per.items():
                    parts.setdefault(pol, {}).setdefault(k, []).append(v)
        out[lab] = {pol: {k: pool_summary(v) for k, v in per.items() if v} for pol, per in parts.items()}
    return out


# 出口候補を測るモード（重いので運用候補だけ）
EXIT_MODES = ("mtf", "day", "swing")


# ===== 3年検証（週1回・上位足だけ） =====
# 1年では平均+0.06R前後の差を95%区間で0と区別できない（必要件数 ≒ (1.96×0.2/0.06)²...
# 実際は (1.96×SD/平均)² 件。上位足は約2.4年ぶん要る）。GMOの足が取れる限り3年で集計する。
# 重い検証（しきい値の振り直し等）は付けず、「どこで戦うか」の判定に要るものだけを出す。
LONG_WINDOWS = {"mtf": (1095, 110000)}
TRADING_DAYS_PER_YEAR = 261          # days_covered（足が取れた日数＝平日）を年に直す
# 判定ルール（先に決めておく。数字を見てから変えない）:
#   確定的に勝ち … 全期間の95%区間が0より上 かつ 前半・後半の平均がどちらもプラス
#   確定的に負け … 全期間の95%区間が0より下 かつ 前半・後半の平均がどちらもマイナス
#   それ以外     … まだ分からない
LONG_RULE = "全期間の95%区間が0の片側に収まり、前半・後半の平均も同じ向きの時だけ確定"


def long_verdict(all_, h1, h2):
    try:
        if all_["ci_lo"] > 0 and h1["avg_r"] > 0 and h2["avg_r"] > 0:
            return "good"
        if all_["ci_hi"] < 0 and h1["avg_r"] < 0 and h2["avg_r"] < 0:
            return "bad"
    except (KeyError, TypeError):
        return None
    return "und"


def _advice(st):
    return ((st or {}).get("policies") or {}).get("advice")


def run_long(mode):
    """mode を3年ぶんで集計する（推奨決済=advice のみ。全期間・前半・後半）。"""
    days, cap = LONG_WINDOWS[mode]
    F.MODE = mode
    F.P = F.PARAMS[mode]
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: days for m in F.PARAMS}
    F.STATS_MAX_BARS = {m: cap for m in F.PARAMS}
    for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
        c.clear()
    syms, parts = {}, {"all": [], "first_half": [], "second_half": []}
    for sym in F.SYMBOLS:
        try:
            row = {"all": _advice(F.compute_signal_stats(sym)),
                   "first_half": _advice(F.compute_signal_stats(sym, entry_range=(0.0, 0.5))),
                   "second_half": _advice(F.compute_signal_stats(sym, entry_range=(0.5, 1.0)))}
        except Exception as e:
            print(f"[WARN] 3年検証 {mode}/{sym} 失敗: {e}", file=sys.stderr)
            continue
        if not row["all"] or not row["all"].get("n"):
            continue
        row["verdict"] = long_verdict(row["all"], row["first_half"], row["second_half"])
        syms[sym] = row
        for k in parts:
            if row.get(k):
                parts[k].append(row[k])
    if not syms:
        return None
    pooled = {k: pool_summary(v) for k, v in parts.items() if v}
    covered = len({k[2] for k in F._KLINE_DAY_CACHE
                   if k[1] == F.P["interval"] and F._KLINE_DAY_CACHE[k]})
    return {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "days": days, "days_covered": covered,
            "years_covered": round(covered / TRADING_DAYS_PER_YEAR, 2),
            "policy": "advice", "rule": LONG_RULE,
            **pooled,
            "verdict": long_verdict(pooled.get("all"), pooled.get("first_half"), pooled.get("second_half")),
            "symbols": syms}


# ===== 5年検証（デューカスコピーの1分足・週1回） =====
# GMOは約3年しか遡れない。5年ぶんの足はデューカスコピーの公開データから作る（engine/dukascopy.py）。
# 判定は fx_signal.py のロジックそのまま。1回の計算で取引ごとのRを受け取り、
# 全期間・前半/後半・年ごと・時間帯ごとに分けて集計する（何度も回し直さない）。
HIST_DAYS = int(os.environ.get("HIST_DAYS", str(int(365.25 * 5))))
HIST_CAP = 10 ** 8
HIST_POLICIES = ("advice", "tp_sl")


def _jst(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, F.JST)


ROLLOVER_HOURS = (6, 7)       # JST。ツールの「何をやめるか」と同じ（スプレッドが普段の約10倍）
ROLLOVER_COST_MULT = 10


def summarize_trades(trades, policy="advice"):
    """[(時刻ms, 売買, {方針: R}, コスト)] → 全期間・前半/後半・年別・時間帯別・売買別。
       前半/後半は件数ではなく時刻の中央で分ける（相場の時期で分けるため）。"""
    rows = [(t, side, rs[policy], c) for t, side, rs, c in trades if policy in rs]
    if not rows:
        return None
    rows.sort(key=lambda x: x[0])
    mid = (rows[0][0] + rows[-1][0]) / 2
    pick = lambda xs: F._r_summary([(r, c) for _, _, r, c in xs])
    out = {"all": pick(rows),
           "first_half": pick([x for x in rows if x[0] < mid]),
           "second_half": pick([x for x in rows if x[0] >= mid]),
           "by_year": {}, "by_session": {}, "by_side": {}}
    groups = (("by_year", lambda x: str(_jst(x[0]).year)),
              ("by_session", lambda x: F.session_of_hour(_jst(x[0]).hour)),
              ("by_side", lambda x: x[1]))
    for key, fn in groups:
        b = {}
        for x in rows:
            b.setdefault(fn(x), []).append(x)
        out[key] = {k: pick(v) for k, v in sorted(b.items())}
        if key == "by_session":
            # 時間帯は後から分けた数字なので、全体と同じ「先に決めた条件」（前半・後半とも同じ向き）で
            # 確定/未確定を付ける。年ごとに何年プラスだったかも残す（1年だけの大勝ちを見分ける）
            for k, v in b.items():
                s = out[key][k]
                if not s:
                    continue
                h1 = pick([x for x in v if x[0] < mid]) or {}
                h2 = pick([x for x in v if x[0] >= mid]) or {}
                s["h1"], s["h2"] = h1.get("avg_r"), h2.get("avg_r")
                s["verdict"] = long_verdict(s, h1, h2) if h1 and h2 else "und"
                yrs = {}
                for x in v:
                    yrs.setdefault(_jst(x[0]).year, []).append(x)
                ys = [pick(xs) for xs in yrs.values() if len(xs) >= 30]
                s["years_plus"] = [sum(1 for y in ys if y and y["avg_r"] > 0), len(ys)]
                if any(_jst(x[0]).hour in ROLLOVER_HOURS for x in v):
                    # 6〜7時はロールオーバーでスプレッドが普段の約10倍に開く。公表スプレッドのままだと
                    # 早朝だけ良く見えるので、その時間の取引はコストを10倍にした控えめな値も出す
                    rv = [(t, sd, r, c * ROLLOVER_COST_MULT if _jst(t).hour in ROLLOVER_HOURS else c)
                          for t, sd, r, c in v]
                    ra = pick(rv) or {}
                    rh1 = pick([x for x in rv if x[0] < mid]) or {}
                    rh2 = pick([x for x in rv if x[0] >= mid]) or {}
                    s["roll"] = {"avg_r": ra.get("avg_r"), "ci_lo": ra.get("ci_lo"), "ci_hi": ra.get("ci_hi"),
                                 "h1": rh1.get("avg_r"), "h2": rh2.get("avg_r"),
                                 "verdict": long_verdict(ra, rh1, rh2) if ra and rh1 and rh2 else "und",
                                 "mult": ROLLOVER_COST_MULT}
                    # 6〜7時は売値(BID)だけのデータだと値が飛び、実際には取れない勝ちが混ざる。
                    # アプリも6〜7時は避ける前提なので、確定/未確定は6〜7時を除いた取引で決める
                    ex = [x for x in v if _jst(x[0]).hour not in ROLLOVER_HOURS]
                    ea = pick(ex) or {}
                    eh1 = pick([x for x in ex if x[0] < mid]) or {}
                    eh2 = pick([x for x in ex if x[0] >= mid]) or {}
                    s["ex_roll"] = {"n": ea.get("n", 0), "avg_r": ea.get("avg_r"), "ci_lo": ea.get("ci_lo"),
                                    "ci_hi": ea.get("ci_hi"), "h1": eh1.get("avg_r"), "h2": eh2.get("avg_r"),
                                    "verdict": long_verdict(ea, eh1, eh2) if ea and eh1 and eh2 else "und"}
    hours = {}
    for x in rows:
        hours.setdefault(f"{_jst(x[0]).hour:02d}", []).append(x)
    out["by_hour"] = {k: {f: v.get(f) for f in ("n", "avg_r", "avg_r_gross", "cost_r", "ci_lo", "ci_hi")}
                      for k, v in ((k, pick(xs)) for k, xs in sorted(hours.items())) if v}
    out["verdict"] = long_verdict(out["all"], out["first_half"], out["second_half"])
    out["from"] = _jst(rows[0][0]).strftime("%Y-%m-%d")
    out["to"] = _jst(rows[-1][0]).strftime("%Y-%m-%d")
    return out


def run_hist(mode, source=None, symbols=None, keep=None):
    """mode を5年ぶんで集計する。足はデューカスコピー（install済みであること）。
       symbols で通貨を絞る。keep にリストを渡すと、取引を (通貨, 時刻ms, 売買, {方針: R}, コスト) で足す。"""
    F.MODE = mode
    F.P = F.PARAMS[mode]
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: HIST_DAYS for m in F.PARAMS}
    F.STATS_MAX_BARS = {m: HIST_CAP for m in F.PARAMS}
    for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
        c.clear()
    per_sym, every = {}, []
    for sym in (symbols or F.SYMBOLS):
        t0 = time.time()
        F.TRADE_SINK = []
        try:
            F.compute_signal_stats(sym)
            trades = list(F.TRADE_SINK)
        except Exception as e:
            print(f"[WARN] 5年検証 {mode}/{sym} 失敗: {e}", file=sys.stderr)
            continue
        finally:
            F.TRADE_SINK = None
        every.extend(trades)
        if keep is not None:
            keep.extend((sym, t, side, {p: rs[p] for p in HIST_POLICIES if p in rs}, c) for t, side, rs, c in trades)
        per_sym[sym] = {p: summarize_trades(trades, p) for p in HIST_POLICIES}
        a = (per_sym[sym].get("advice") or {}).get("all") or {}
        print(f"[5年] {mode}/{sym} {len(trades)}件 平均{a.get('avg_r', 0):+.3f}R "
              f"[{a.get('ci_lo', 0):+.3f}〜{a.get('ci_hi', 0):+.3f}] {time.time() - t0:.0f}秒", flush=True)
        # 足のキャッシュは通貨ごとに捨てる（1分足5年×4通貨を同時に持つとメモリが足りない）
        if mode == "scalp":
            F._KLINE_DAY_CACHE.clear(); F._SERIES_CACHE.clear()
    if not per_sym:
        return None
    covered = {s: len((source.days_with_data if source else {}).get(s, ())) for s in F.SYMBOLS}
    res = {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
           "source": "Dukascopy 公開データ（BID 1分足を集約）", "days": HIST_DAYS,
           "days_covered": covered,
           "rule": LONG_RULE, "cost": "GMOの公表スプレッドを往復ぶん控除",
           "symbols": {s: v for s, v in per_sym.items()}}
    for p in HIST_POLICIES:
        res[p] = summarize_trades(every, p)
    # 年数は最初と最後の取引の間隔で出す（足のある日数で割ると、日曜の短い足まで1日に数えて長く見える）
    adv = res.get("advice") or {}
    try:
        d0 = datetime.date.fromisoformat(adv["from"]); d1 = datetime.date.fromisoformat(adv["to"])
        res["years_covered"] = round((d1 - d0).days / 365.25, 2)
    except (KeyError, TypeError, ValueError):
        res["years_covered"] = None
    return res


# ===== ファンダ点を0にした再現性の確認（事前登録 2026-12-20。結果を見る前にコミット。後から変えない） =====
#   第三者レビューの指摘: ファンダ点（FUND_BIAS: USD/JPY +0.5 等）は「今の金利差・円安」を前提にした固定値なので、
#   過去の検証に入れると未来の相場観を先に混ぜたことになる（2003〜2021年の検証も同じ値を使っていた）。
#   確かめ方: FUND_ZERO=1 で FUND_BIAS を全部0にし、5年検証（hist5 と同じ期間・コスト・出口）で swing と mtf を1回だけ回す。
#     swing は 2026-11-01 から向きを tech だけで決めている（judge="tech"）ので、ほぼ同じになるはず。
#     mtf は total = 0.85×tech + 0.15×fund なので、USD/JPY は +0.075 の買い寄りの下駄が消える。
#   判定（採否ではなく診断）: 「ファンダ点に頼っていない」と言えるのは、アプリの降り方(advice)で
#     判定（verdict）が hist5 と同じ かつ 平均Rの差が hist5 の95%区間の半幅以内 の時だけ。
#     頼っていたら、そのモードの過去の成績はファンダ点込みの数字として扱い、ナビの説明にそう書く
def zero_fund():
    """FUND_BIAS を全部0にする（過去の検証に今の相場観を混ぜないための確認用）。"""
    F.FUND_BIAS = {k: 0.0 for k in F.FUND_BIAS}


def main_hist():
    """BACKTEST_MODES=hist5 HIST_MODES=mtf,day ... で呼ばれる（週1回の別ジョブ）。
       結果は HIST_OUT（既定 hist5_<モード>.json）に書き、まとめるのは merge_hist()。"""
    import dukascopy
    src = dukascopy.install(F)
    modes = [m.strip() for m in os.environ.get("HIST_MODES", "mtf,swing,day,scalp").split(",") if m.strip()]
    if os.environ.get("FUND_ZERO") == "1":
        zero_fund()
    out = {}
    for m in modes:
        r = run_hist(m, src)
        if r:
            out[m] = r
            a = (r.get("advice") or {}).get("all") or {}
            print(f"[OK] 5年検証 {m}: n={a.get('n')} 平均{a.get('avg_r', 0):+.3f}R "
                  f"[{a.get('ci_lo', 0):+.3f}〜{a.get('ci_hi', 0):+.3f}] 判定:{(r.get('advice') or {}).get('verdict')}"
                  f" 年別:" + " ".join(f"{y}:{v['avg_r']:+.3f}" for y, v in
                                      ((r.get('advice') or {}).get('by_year') or {}).items() if v.get('n')))
    path = os.environ.get("HIST_OUT") or f"hist5_{'_'.join(modes)}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存（{list(out)}）")
    return out


# ===== 損切り幅（SL）の5年検証 =====
# 「mtfは短時間でSLに掛かる。損切り幅を広げた方が良いか」を5年分で確かめる。
# 候補と採用の条件は、結果を見る前にここで決めておく（見てから選ぶと過去に合わせるだけになる）。
#   SL = ATR × slm。今の mtf は 1.95。TP の決め方は2通り:
#     ratio … TP = SL × 今の比(1.6)。SLを広げるとTPも遠くなる
#     tp    … TP の位置は今のまま（ATR×3.12）。SLだけを動かす
#   採用の条件: 前半・後半・全体の平均Rが、すべて今の設定より上。
#               しかも全体の95%区間の下限が、今の設定より下がっていないこと。
#   2026-12-01 の結果（5年・3,156〜3,930件）: 今の1.95を据え置く。
#     OCOのままでは 2.7 が条件を満たした（-0.014R → -0.007/-0.004R）が、差は+0.01R前後で
#     95%区間の幅(±0.04R)よりずっと小さく、9通り試した中の2つ＝偶然でも起きる差。
#     アプリの降り方(advice)では今の1.95(+0.007R)を上回る候補は無かった。
#     広げると勝率は上がる(39%→47%)が、同じロットなら1回の損切りの円が約1.4倍になる。
SL_SWEEP = {"mtf": (1.3, 1.6, 1.95, 2.3, 2.7)}
SL_SWEEP_POLICIES = ("tp_sl", "advice")


def _compact(sm):
    if not sm:
        return None
    a, h1, h2 = sm.get("all") or {}, sm.get("first_half") or {}, sm.get("second_half") or {}
    return {"n": a.get("n"), "avg_r": a.get("avg_r"), "ci_lo": a.get("ci_lo"), "ci_hi": a.get("ci_hi"),
            "winrate": a.get("winrate"), "cost_r": a.get("cost_r"), "h1": h1.get("avg_r"), "h2": h2.get("avg_r"),
            "verdict": sm.get("verdict"), "from": sm.get("from"), "to": sm.get("to"),
            "by_year": {y: v.get("avg_r") for y, v in (sm.get("by_year") or {}).items() if v and v.get("n")}}


def sl_sweep_better(v, cur):
    """先に決めた採用の条件。v と cur は _compact() の形。"""
    try:
        return (v["h1"] > cur["h1"] and v["h2"] > cur["h2"] and v["avg_r"] > cur["avg_r"]
                and v["ci_lo"] >= cur["ci_lo"])
    except (KeyError, TypeError):
        return False


def run_sl_sweep(mode, source=None, slms=None):
    base = dict(F.PARAMS[mode])
    cur_slm, cur_tsr = base["slm"], base["tsr"]
    tp_atr = cur_slm * cur_tsr
    slms = slms or SL_SWEEP.get(mode) or (cur_slm,)
    F.MODE = mode
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: HIST_DAYS for m in F.PARAMS}
    F.STATS_MAX_BARS = {m: HIST_CAP for m in F.PARAMS}
    for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
        c.clear()
    variants = []
    try:
        for slm in slms:
            for keep in ("ratio", "tp"):
                if keep == "tp" and abs(slm - cur_slm) < 1e-9:
                    continue                                # 今の設定は1回だけ
                tsr = cur_tsr if keep == "ratio" else tp_atr / slm
                F.P = dict(base, slm=slm, tsr=round(tsr, 4))
                every, t0 = [], time.time()
                for sym in F.SYMBOLS:
                    F.TRADE_SINK = []
                    try:
                        F.compute_signal_stats(sym)
                        every.extend(F.TRADE_SINK)
                    except Exception as e:
                        print(f"[WARN] SL検証 {mode}/{sym} slm={slm} 失敗: {e}", file=sys.stderr)
                    finally:
                        F.TRADE_SINK = None
                v = {"slm": slm, "tsr": round(tsr, 3), "keep": keep, "tp_atr": round(slm * tsr, 3),
                     "current": abs(slm - cur_slm) < 1e-9}
                for pol in SL_SWEEP_POLICIES:
                    v[pol] = _compact(summarize_trades(every, pol))
                a = v.get("tp_sl") or {}
                print(f"[SL] {mode} slm={slm} tsr={tsr:.2f}({keep}) n={a.get('n')} OCO平均{(a.get('avg_r') or 0):+.3f}R "
                      f"前半{(a.get('h1') or 0):+.3f} 後半{(a.get('h2') or 0):+.3f} 勝率{a.get('winrate')}% "
                      f"{time.time() - t0:.0f}秒", flush=True)
                variants.append(v)
    finally:
        F.P = F.PARAMS[mode]
    cur = next((v for v in variants if v["current"]), None)
    verdict = {}
    for pol in SL_SWEEP_POLICIES:
        c = (cur or {}).get(pol)
        better = [f"{v['slm']}/{v['keep']}" for v in variants if not v["current"] and c and v.get(pol)
                  and sl_sweep_better(v[pol], c)]
        verdict[pol] = better
    return {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "source": "Dukascopy 公開データ（BID 1分足を集約）", "days": HIST_DAYS,
            "current": {"slm": cur_slm, "tsr": cur_tsr},
            "rule": "前半・後半・全体の平均Rがすべて今の設定より上、かつ95%区間の下限が下がらないこと",
            "variants": variants, "better": verdict}


def main_sl_sweep():
    """BACKTEST_MODES=slsweep SWEEP_MODES=mtf で呼ばれる（手動）。結果は SWEEP_OUT に書く。"""
    import dukascopy
    src = dukascopy.install(F)
    modes = [m.strip() for m in os.environ.get("SWEEP_MODES", "mtf").split(",") if m.strip()]
    out = {m: run_sl_sweep(m, src) for m in modes}
    path = os.environ.get("SWEEP_OUT") or "sl_sweep.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存（{list(out)}）採用候補: " + json.dumps({m: r["better"] for m, r in out.items()},
                                                                 ensure_ascii=False))
    return out


def run_tp_extend(mode, source=None):
    """TPの手前で伸ばす降り方を5年分で比べる。比べる相手は同じ計算の「OCOのまま」(x_oco)。
       採用の条件は SL検証と同じ（前半・後半・全体ですべて上、95%区間の下限が下がらない）。"""
    F.MODE = mode
    F.P = F.PARAMS[mode]
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: HIST_DAYS for m in F.PARAMS}
    F.STATS_MAX_BARS = {m: HIST_CAP for m in F.PARAMS}
    for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
        c.clear()
    every = []
    F.TP_EXT_SINK = True
    try:
        for sym in F.SYMBOLS:
            F.TRADE_SINK = []
            try:
                F.compute_signal_stats(sym)
                every.extend(F.TRADE_SINK)
            except Exception as e:
                print(f"[WARN] TP延長検証 {mode}/{sym} 失敗: {e}", file=sys.stderr)
            finally:
                F.TRADE_SINK = None
    finally:
        F.TP_EXT_SINK = False
    names = [n for n, _ in F.TP_EXT_VARIANTS] + [n for n, _ in F.TP_EXT_COMBINED]
    res = {n: _compact(summarize_trades(every, n)) for n in names}
    base = res.get("x_oco")
    better = [n for n in names if n.startswith("x_") and n != "x_oco" and base and res.get(n)
              and sl_sweep_better(res[n], base)]
    lock = res.get("x_lock")
    ext_over_lock = [n for n in ("x_ext1", "x_ext2", "x_run") if lock and res.get(n) and sl_sweep_better(res[n], lock)]
    rule = res.get("c_rule")
    combined = [n for n in ("c_ext1", "c_ext2", "c_run", "c_ext2_t80", "c_ext2_t70")
                if rule and res.get(n) and sl_sweep_better(res[n], rule)]
    for n in names:
        a = res.get(n) or {}
        print(f"[TP延長] {mode} {n:7s} n={a.get('n')} 平均{(a.get('avg_r') or 0):+.3f}R "
              f"前半{(a.get('h1') or 0):+.3f} 後半{(a.get('h2') or 0):+.3f} 勝率{a.get('winrate')}%", flush=True)
    return {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "source": "Dukascopy 公開データ（BID 1分足を集約）", "days": HIST_DAYS,
            "trigger": F.TP_EXT_TRIGGER, "after_buf": F.TP_EXT_AFTER_BUF, "tsr": F.P.get("tsr"),
            "rule": "前半・後半・全体の平均Rがすべて上、かつ95%区間の下限が下がらないこと",
            "exit_rule": F.EXIT_RULE.get(mode),
            "variants": res, "better_than_oco": better, "extend_better_than_lock": ext_over_lock,
            "combined_better_than_rule": combined}


def run_limit_entry(mode, source=None):
    """成行と「指値で有利な価格に入る」を5年分で比べる。合図は同じ（入り方だけが違う）。
       合図1回あたり（見送りは0R・コストも0）で比べ、条件は SL検証と同じ。"""
    F.MODE = mode
    F.P = F.PARAMS[mode]
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: HIST_DAYS for m in F.PARAMS}
    F.STATS_MAX_BARS = {m: HIST_CAP for m in F.PARAMS}
    for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
        c.clear()
    every = []
    F.LIMIT_SINK = True
    try:
        for sym in F.SYMBOLS:
            F.TRADE_SINK = []
            try:
                F.compute_signal_stats(sym)
                every.extend(F.TRADE_SINK)
            except Exception as e:
                print(f"[WARN] 指値検証 {mode}/{sym} 失敗: {e}", file=sys.stderr)
            finally:
                F.TRADE_SINK = None
    finally:
        F.LIMIT_SINK = False
    market = _compact(summarize_trades(every, "tp_sl"))
    out = {"market": market}
    better = []
    for k in F.LIMIT_DEPTHS:
        key = f"lim{int(round(k * 100)):02d}"
        # 約定しなかった合図はコストも0（注文が通っていない）
        per_sig = [(t, sd, {key: rs[key]}, (c if (key + "_f") in rs else 0.0)) for t, sd, rs, c in every if key in rs]
        filled = [x for x in every if (key + "_f") in x[2]]
        a = _compact(summarize_trades(per_sig, key))
        f = _compact(summarize_trades(filled, key + "_f"))
        out[key] = {"depth_r": k, "per_signal": a, "filled": f,
                    "fill_rate": round(len(filled) / len(per_sig) * 100, 1) if per_sig else None}
        if a and market and sl_sweep_better(a, market):
            better.append(key)
        print(f"[指値] {mode} {key} 約定率{out[key]['fill_rate']}% 合図1回あたり{(a or {}).get('avg_r', 0):+.3f}R "
              f"(前半{(a or {}).get('h1') or 0:+.3f}/後半{(a or {}).get('h2') or 0:+.3f}) "
              f"約定した取引{(f or {}).get('avg_r', 0):+.3f}R 勝率{(f or {}).get('winrate')}%", flush=True)
    print(f"[指値] {mode} 成行 {market.get('avg_r'):+.3f}R (前半{market.get('h1'):+.3f}/後半{market.get('h2'):+.3f}) "
          f"勝率{market.get('winrate')}%", flush=True)
    return {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "source": "Dukascopy 公開データ（BID 1分足を集約）", "days": HIST_DAYS,
            "valid_bars": F.VALID_BARS, "tsr": F.P.get("tsr"),
            "rule": "合図1回あたりで、前半・後半・全体がすべて成行より上、かつ95%区間の下限が下がらないこと",
            "variants": out, "better_than_market": better}


def run_intervention(source, modes=("mtf", "swing", "day"), crash_pct=0.005):
    """介入警戒ゾーン（ドル円が半年高値から1%以内）の中と外で、
       ① 円の一斉高（4通貨すべてが1時間で crash_pct 以上下げる）の起きやすさ
       ② 円売り（円クロスの買い）の成績
       を比べる。判定は先に決めておく: ①がゾーン内で2倍以上・5回以上なら注意を出す。"""
    today = datetime.datetime.now(F.JST).date()
    first = today - datetime.timedelta(days=HIST_DAYS + 10)
    years = [str(y) for y in range(first.year, today.year + 1)]
    day = lambda ms: datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    rows = {}
    for y in years:
        rows.update(source.klines("USD_JPY", y, "1day"))
    daily = [(day(t), rows[t][0], rows[t][2]) for t in sorted(rows)]
    zone = F.intervention_zone_by_day(daily)
    zone_days = sum(1 for v in zone.values() if v[0])
    # ① 円の一斉高
    hours = {}
    for sym in F.SYMBOLS:
        h = {}
        for y in years:
            h.update(source.klines(sym, y, "1hour"))
        ts = sorted(h)
        hours[sym] = {ts[k]: h[ts[k]][2] / h[ts[k - 1]][2] - 1 for k in range(1, len(ts))
                      if ts[k] - ts[k - 1] <= 3 * 3600000}
    common = set.intersection(*(set(v) for v in hours.values()))
    cnt = {True: [0, 0], False: [0, 0]}          # [時間数, 一斉高の回数]
    events = []
    for t in sorted(common):
        z = zone.get(day(t))
        if z is None:
            continue
        cnt[z[0]][0] += 1
        if all(hours[s][t] <= -crash_pct for s in F.SYMBOLS):
            cnt[z[0]][1] += 1
            events.append({"at": datetime.datetime.fromtimestamp(t / 1000, F.JST).strftime("%Y-%m-%d %H:%M"),
                           "zone": z[0], "usd": round(hours["USD_JPY"][t] * 100, 2),
                           "worst": round(min(hours[s][t] for s in F.SYMBOLS) * 100, 2)})
    rate = {k: (v[1] / v[0] * 1000 if v[0] else None) for k, v in cnt.items()}
    ratio = (rate[True] / rate[False]) if (rate[True] is not None and rate[False]) else None
    # ② 円売り（買い）・円買い（売り）の成績をゾーンの中と外で
    perf = {}
    for mode in modes:
        F.MODE = mode
        F.P = F.PARAMS[mode]
        F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
        F.STATS_DAYS = {m: HIST_DAYS for m in F.PARAMS}
        F.STATS_MAX_BARS = {m: HIST_CAP for m in F.PARAMS}
        for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
            c.clear()
        groups = {}
        for sym in F.SYMBOLS:
            F.TRADE_SINK = []
            try:
                F.compute_signal_stats(sym)
                for tr in F.TRADE_SINK:
                    z = zone.get(day(tr[0]))
                    if z is None:
                        continue
                    groups.setdefault(("in" if z[0] else "out") + ("_buy" if tr[1] == "買い" else "_sell"), []).append(tr)
            except Exception as e:
                print(f"[WARN] 介入検証 {mode}/{sym} 失敗: {e}", file=sys.stderr)
            finally:
                F.TRADE_SINK = None
        perf[mode] = {g: {pol: _compact(summarize_trades(v, pol)) for pol in ("tp_sl", "advice")}
                      for g, v in groups.items()}
        for g in ("in_buy", "out_buy", "in_sell", "out_sell"):
            a = ((perf[mode].get(g) or {}).get("tp_sl") or {})
            print(f"[介入] {mode} {g:8s} n={a.get('n')} 平均{(a.get('avg_r') or 0):+.3f}R "
                  f"前半{(a.get('h1') or 0):+.3f} 後半{(a.get('h2') or 0):+.3f}", flush=True)
    known = {d: (zone.get(d) or (None,))[0] for d in F.INTV_KNOWN}
    show = bool(ratio is not None and ratio >= 2 and cnt[True][1] >= 5)
    print(f"[介入] ゾーンの日 {zone_days}/{len(zone)}  一斉高 ゾーン内 {cnt[True][1]}回/{cnt[True][0]}時間 "
          f"外 {cnt[False][1]}回/{cnt[False][0]}時間  比 {ratio}  実際の介入日がゾーン内: {known}  → 注意を出す: {show}",
          flush=True)
    return {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "source": "Dukascopy 公開データ（BID 1分足を集約）", "days": HIST_DAYS,
            "rule": f"前日のドル円終値が、その前{F.INTV_LOOKBACK_D}営業日の最高値から{F.INTV_GAP * 100:g}%以内",
            "crash": f"4通貨すべてが1時間で{crash_pct * 100:g}%以上下落", "zone_days": zone_days, "days_total": len(zone),
            "hours": {"in": cnt[True][0], "out": cnt[False][0]}, "events": {"in": cnt[True][1], "out": cnt[False][1]},
            "rate_per_1000h": rate, "ratio": round(ratio, 2) if ratio else None, "known_in_zone": known,
            "event_list": events[-40:], "perf": perf, "show_caution": show}


MONTH_PARTS = (("月初", 1, 5), ("月中", 6, 25), ("月末", 26, 31))


def _month_part(day_of_month):
    for name, a, b in MONTH_PARTS:
        if a <= day_of_month <= b:
            return name
    return None


def run_monthday(source, modes=("mtf", "swing", "day"), drop=0.005):
    """急落が月初（JSTの1〜5日）に多いかを5年分で確かめる。
       判定は先に固定: 月初の起きやすさが他の期間の1.5倍以上・前半/後半の両方で・10回以上なら「月初に多い」。"""
    today = datetime.datetime.now(F.JST).date()
    first = today - datetime.timedelta(days=HIST_DAYS + 10)
    years = [str(y) for y in range(first.year, today.year + 1)]
    jst = lambda ms: datetime.datetime.fromtimestamp(ms / 1000, F.JST)
    rets = {}
    for sym in F.SYMBOLS:
        h = {}
        for y in years:
            h.update(source.klines(sym, y, "1hour"))
        ts = sorted(h)
        rets[sym] = {ts[k]: h[ts[k]][2] / h[ts[k - 1]][2] - 1 for k in range(1, len(ts))
                     if ts[k] - ts[k - 1] <= 3 * 3600000}
    common = sorted(set.intersection(*(set(v) for v in rets.values())))
    if not common:
        return None
    mid = (common[0] + common[-1]) / 2

    def tally(event_of):
        """event_of(t) → 真なら急落。部分ごと・前半/後半ごとに [時間数, 回数]。"""
        out = {}
        for t in common:
            part = _month_part(jst(t).day)
            half = "h1" if t < mid else "h2"
            for key in ("all", half):
                c = out.setdefault(part, {}).setdefault(key, [0, 0])
                c[0] += 1
                if event_of(t):
                    c[1] += 1
        res = {}
        for part, d in out.items():
            res[part] = {k: {"hours": v[0], "events": v[1], "per_1000h": round(v[1] / v[0] * 1000, 2) if v[0] else None}
                         for k, v in d.items()}
        return res

    def verdict(r):
        def rate(parts, key):
            h = sum(r[p][key]["hours"] for p in parts if key in r.get(p, {}))
            e = sum(r[p][key]["events"] for p in parts if key in r.get(p, {}))
            return (e / h * 1000 if h else None), e
        out = {}
        for key in ("all", "h1", "h2"):
            a, ea = rate(["月初"], key)
            b, eb = rate(["月中", "月末"], key)
            out[key] = {"start": round(a, 2) if a is not None else None, "rest": round(b, 2) if b is not None else None,
                        "ratio": round(a / b, 2) if (a is not None and b) else None, "events_start": ea, "events_rest": eb}
        many = all((out[k]["ratio"] or 0) >= 1.5 for k in ("all", "h1", "h2")) and out["all"]["events_start"] >= 10
        return out, many

    NIGHT = (21, 22, 23, 0, 1)          # 21時〜翌2時（米国の指標発表が入る時間）

    def night_tally(event_of):
        """時刻ごと（0〜23時）と、月初/他 × 夜/昼 の [時間数, 回数]（全体・前半・後半）。"""
        by_hour, cell = {}, {}
        for t in common:
            d = jst(t)
            half = "h1" if t < mid else "h2"
            ev = event_of(t)
            hb = by_hour.setdefault(d.hour, [0, 0]); hb[0] += 1; hb[1] += int(ev)
            key = ("月初" if _month_part(d.day) == "月初" else "他") + ("・夜" if d.hour in NIGHT else "・昼")
            for k in ("all", half):
                c = cell.setdefault(key, {}).setdefault(k, [0, 0]); c[0] += 1; c[1] += int(ev)
        per = lambda v: round(v[1] / v[0] * 1000, 2) if v[0] else None
        out = {"by_hour": {h: {"hours": v[0], "events": v[1], "per_1000h": per(v)} for h, v in sorted(by_hour.items())},
               "cells": {k: {kk: {"hours": vv[0], "events": vv[1], "per_1000h": per(vv)} for kk, vv in v.items()}
                         for k, v in cell.items()}}
        cmp_ = {}
        for k in ("all", "h1", "h2"):
            a = (cell.get("月初・夜") or {}).get(k, [0, 0]); b = (cell.get("他・夜") or {}).get(k, [0, 0])
            ra, rb = per(a), per(b)
            cmp_[k] = {"start_night": ra, "other_night": rb, "ratio": round(ra / rb, 2) if (ra is not None and rb) else None,
                       "events_start_night": a[1]}
        out["compare"] = cmp_
        out["start_night_riskier"] = (all((cmp_[k]["ratio"] or 0) >= 1.5 for k in ("all", "h1", "h2"))
                                      and cmp_["all"]["events_start_night"] >= 10)
        return out

    res = {}
    yen = tally(lambda t: all(rets[s][t] <= -drop for s in F.SYMBOLS))
    v, many = verdict(yen)
    res["yen_wide"] = {"by_part": yen, "compare": v, "more_at_start": many}
    for sym in F.SYMBOLS:
        r = tally(lambda t, s=sym: rets[s][t] <= -drop)
        v, many = verdict(r)
        res[sym] = {"by_part": r, "compare": v, "more_at_start": many}
    nights = {"yen_wide": night_tally(lambda t: all(rets[s][t] <= -drop for s in F.SYMBOLS))}
    for sym in F.SYMBOLS:
        nights[sym] = night_tally(lambda t, s=sym: rets[s][t] <= -drop)
    for k, r in nights.items():
        c = r["compare"]
        top = sorted(r["by_hour"].items(), key=lambda kv: -(kv[1]["per_1000h"] or 0))[:4]
        print(f"[夜] {k:8s} 月初の夜 {c['all']['start_night']}/千時間({c['all']['events_start_night']}回) "
              f"他の夜 {c['all']['other_night']}  比 {c['all']['ratio']} 前半 {c['h1']['ratio']} 後半 {c['h2']['ratio']} "
              f"→ 月初の夜は特に危ない: {r['start_night_riskier']}  多い時刻: "
              + " ".join(f"{h}時:{v['per_1000h']}" for h, v in top), flush=True)
    for k, r in res.items():
        c = r["compare"]["all"]
        print(f"[月初] {k:8s} 月初 {c['start']}/千時間({c['events_start']}回) 他 {c['rest']}/千時間({c['events_rest']}回) "
              f"比 {c['ratio']}  前半 {r['compare']['h1']['ratio']} 後半 {r['compare']['h2']['ratio']} → 月初に多い: {r['more_at_start']}",
              flush=True)
    # 取引の成績（月初に建てた取引と、それ以外）
    perf = {}
    for mode in modes:
        F.MODE = mode
        F.P = F.PARAMS[mode]
        F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
        F.STATS_DAYS = {m: HIST_DAYS for m in F.PARAMS}
        F.STATS_MAX_BARS = {m: HIST_CAP for m in F.PARAMS}
        for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
            c.clear()
        groups = {}
        for sym in F.SYMBOLS:
            F.TRADE_SINK = []
            try:
                F.compute_signal_stats(sym)
                for tr in F.TRADE_SINK:
                    groups.setdefault(_month_part(jst(tr[0]).day), []).append(tr)
            except Exception as e:
                print(f"[WARN] 月初検証 {mode}/{sym} 失敗: {e}", file=sys.stderr)
            finally:
                F.TRADE_SINK = None
        perf[mode] = {g: {pol: _compact(summarize_trades(v, pol)) for pol in ("tp_sl", "advice")} for g, v in groups.items()}
        for g in ("月初", "月中", "月末"):
            a = ((perf[mode].get(g) or {}).get("tp_sl") or {})
            print(f"[月初] {mode} {g} n={a.get('n')} 平均{(a.get('avg_r') or 0):+.3f}R "
                  f"前半{(a.get('h1') or 0):+.3f} 後半{(a.get('h2') or 0):+.3f}", flush=True)
    return {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "source": "Dukascopy 公開データ（BID 1分足を集約）", "days": HIST_DAYS,
            "parts": {n: [a, b] for n, a, b in MONTH_PARTS}, "drop": f"1時間で{drop * 100:g}%以上下落",
            "rule": "月初の起きやすさが他の期間の1.5倍以上・前半/後半の両方で・10回以上",
            "events": res, "nights": nights, "night_hours": list(NIGHT), "perf": perf}


def main_monthday():
    import dukascopy
    src = dukascopy.install(F)
    out = {"jpy": run_monthday(src)}
    path = os.environ.get("SWEEP_OUT") or "monthday.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存")
    return out


def main_intervention():
    import dukascopy
    src = dukascopy.install(F)
    out = {"jpy": run_intervention(src)}
    path = os.environ.get("SWEEP_OUT") or "intervention.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存")
    return out


def main_limit_entry():
    import dukascopy
    src = dukascopy.install(F)
    modes = [m.strip() for m in os.environ.get("SWEEP_MODES", "mtf,swing,day").split(",") if m.strip()]
    out = {m: run_limit_entry(m, src) for m in modes}
    path = os.environ.get("SWEEP_OUT") or "limit_entry.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存 " + json.dumps({m: r["better_than_market"] for m, r in out.items()}, ensure_ascii=False))
    return out


def main_tp_extend():
    import dukascopy
    src = dukascopy.install(F)
    modes = [m.strip() for m in os.environ.get("SWEEP_MODES", "mtf,swing,day").split(",") if m.strip()]
    out = {m: run_tp_extend(m, src) for m in modes}
    path = os.environ.get("SWEEP_OUT") or "tp_ext.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存 " + json.dumps({m: (r["better_than_oco"], r["extend_better_than_lock"],
                                                   r["combined_better_than_rule"])
                                               for m, r in out.items()}, ensure_ascii=False))
    return out


def merge_sweep(path, target=None, key="sl_sweep"):
    target = target or OUT
    with open(target, encoding="utf-8") as f:
        bt = json.load(f)
    with open(path, encoding="utf-8") as f:
        part = json.load(f)
    bt.setdefault(key, {}).update({m: v for m, v in part.items() if v})
    F.write_json(target, bt)
    print(f"[OK] {key} を更新: {list(part)}")


def merge_hist(paths, target=None):
    """各ジョブの結果を backtest.json の "hist5" にまとめる。取れなかったモードは前回を残す。"""
    target = target or OUT
    try:
        with open(target, encoding="utf-8") as f:
            bt = json.load(f)
    except Exception:
        bt = {"modes": {}}
    h = dict(bt.get("hist5") or {})
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                h.update(json.load(f) or {})
        except Exception as e:
            print(f"[WARN] {p} を読めません: {e}", file=sys.stderr)
    bt["hist5"] = h
    F.write_json(target, bt)
    print(f"[OK] hist5 を更新: {sorted(h)}")
    return bt


def merge_previous(out, path):
    """今回回さなかったモードは、前回の結果をそのまま引き継ぐ（いつの結果かも残す）。"""
    try:
        with open(path, encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        return out
    kept = {}
    for m, v in (prev.get("modes") or {}).items():
        if m not in out.get("modes", {}):
            v = dict(v)
            v.setdefault("generated_at", prev.get("generated_at"))
            out["modes"][m] = v
            kept[m] = v["generated_at"]
    if kept:
        out["kept_from_previous"] = kept
    # 3年検証は週1回なので、毎日の実行では前回の結果をそのまま引き継ぐ
    for m, v in (prev.get("long") or {}).items():
        out.setdefault("long", {}).setdefault(m, v)
    for m, v in (prev.get("hist5") or {}).items():          # 5年検証も週1回
        out.setdefault("hist5", {}).setdefault(m, v)
    for key in ("sl_sweep", "tp_ext", "limit_entry", "intervention", "monthday", "oldtest", "oldtest2", "gotobi", "gotobi_risk", "anomalies", "tsmom9", "gotobi_oco", "gotobi_stress", "fund_zero", "swing_doc", "watch_study", "entry_study", "mtf_exit_study", "swing_study", "filter_study", "scene_study", "scene_study2"):   # 手動で回す5年検証
        for m, v in (prev.get(key) or {}).items():
            out.setdefault(key, {}).setdefault(m, v)
    return out


# 総合判定（🟢/🟡/🔴）を検証するモード。scalp は1分足で重く、運用対象でもない。
MARK_MODES = ("day", "swing", "mtf")


def mark_holdout(mode):
    """総合判定の成績差が、前半と後半の両方で出るかを確かめる。

       画面のマークは一度も検証されていない。🟢が🔴より本当に良いなら、
       前半でも後半でもそうなっているはず。片方だけなら偶然を見ている。
       ADXの配点は backtest.json 自身から来る（同じ1年で採点している）ので、
       それを抜いた mark_noadx も並べる。"""
    if mode not in MARK_MODES:
        return None
    out = {}
    for lab, rng in (("first_half", (0.0, 0.5)), ("second_half", (0.5, 1.0))):
        parts = {}
        for sym in F.SYMBOLS:
            try:
                st = F.compute_signal_stats(sym, entry_range=rng, marks=True)
            except Exception as e:
                print(f"[WARN] {mode}/{sym} 総合判定の検証 失敗: {e}", file=sys.stderr)
                continue
            kinds = [k for k in (((st or {}).get("fast")) or {})
                     if k in ("mark", "mark_noadx", "mark_v2") or k.startswith("mp_")]
            for kind in kinds:
                for band, b in (((st or {}).get("fast") or {}).get(kind) or {}).items():
                    if (b or {}).get("advice"):
                        parts.setdefault(kind, {}).setdefault(band, []).append(b["advice"])
        out[lab] = {k: {band: pool_summary(v) for band, v in per.items()}
                    for k, per in parts.items()}
    return out


def run_mode(mode):
    days, cap = WINDOWS.get(mode, (60, 6000))
    F.MODE = mode
    F.P = F.PARAMS[mode]
    # スタイル別のテク:ファンダ比。fx_signal.main() と同じ値にする。
    F.TECH_W, F.FUND_W = (0.45, 0.55) if mode == "swing" else (0.85, 0.15)
    F.STATS_DAYS = {m: days for m in F.PARAMS}
    F.STATS_MAX_BARS = {m: cap for m in F.PARAMS}
    # klinesの日次キャッシュ(_KLINE_DAY_CACHE)はキーに足の種類が入っているので
    # モードをまたいで使い回せる。捨てると day と mtf のように同じ15分足を使う
    # モードで取り直しになり、1回の実行が30分のタイムアウトを超えていた。
    for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
        c.clear()

    symbols, total_pol, total_band, blocked, n_all = {}, {}, {}, 0, 0
    total_atr = {}; atr_warm = 0
    total_fast = {}; fast_meta = {}
    for sym in F.SYMBOLS:
        try:
            st = F.compute_signal_stats(sym, marks=(mode in MARK_MODES))
        except Exception as e:
            print(f"[WARN] {mode}/{sym} 失敗: {e}", file=sys.stderr)
            continue
        if not st:
            print(f"[INFO] {mode}/{sym} データ不足", file=sys.stderr)
            continue
        symbols[sym] = st
        n_all += st["n"]
        blocked += st.get("mtf_blocked") or 0
        for k, v in (st.get("policies") or {}).items():
            a = total_pol.setdefault(k, {"parts": []})
            a["parts"].append(v)
        for bn, b in (st.get("bands") or {}).items():
            t = total_band.setdefault(bn, {"n": 0})
            t["n"] += b["n"]
            for k in F.EXIT_POLICIES:
                if b.get(k) is not None:
                    t[k] = t.get(k, 0.0) + b[k] * b["n"]
        # レジーム別は信頼区間まで見たいので、通貨ごとの集計をそのまま貯めて後で合成する
        atr_warm += st.get("atr_bands_warmup") or 0
        for bn, b in (st.get("atr_bands") or {}).items():
            slot = total_atr.setdefault(bn, {})
            for k in F.EXIT_POLICIES:
                if b.get(k):
                    slot.setdefault(k, []).append(b[k])
        # 初動は通貨ごとに件数が違うので、件数で重みを付けて合成する。
        # 最終Rは信頼区間まで見たいので pool_summary に渡す（分散も合成される）。
        for kind, per in (st.get("fast") or {}).items():
            if not isinstance(per, dict):
                fast_meta[kind] = per          # bars / bar_min / need_r
                continue
            for bn, b in per.items():
                slot = total_fast.setdefault(kind, {}).setdefault(
                    bn, {"n": 0, "mfe": 0.0, "fast": 0.0, "adv": []})
                slot["n"] += b["n"]
                slot["mfe"] += b["mfe"] * b["n"]
                slot["fast"] += b["fast_rate"] * b["n"]
                if b.get("advice"):
                    slot["adv"].append(b["advice"])
                for k, v in (b.get("early_tp") or {}).items():
                    slot.setdefault("etp", {}).setdefault(k, []).append(v)

    if not symbols:
        return None
    pol = {k: pool_summary(a["parts"]) for k, a in total_pol.items() if a["parts"]}
    band = {}
    for bn, t in total_band.items():
        band[bn] = {"n": t["n"]}
        for k in F.EXIT_POLICIES:
            if k in t:
                band[bn][k] = round(t[k]/t["n"], 3)
    atr_band = {}
    for bn, per in total_atr.items():
        row = {}
        for k, parts in per.items():
            if parts:
                row[k] = pool_summary(parts)
        if row:
            row["n"] = max(v["n"] for v in row.values())
            atr_band[bn] = row
    fast = dict(fast_meta)
    for kind, per in total_fast.items():
        rows = {}
        for bn, sl in per.items():
            if not sl["n"]:
                continue
            row = {"n": sl["n"], "mfe": round(sl["mfe"]/sl["n"], 3),
                   "fast_rate": round(sl["fast"]/sl["n"])}
            if sl["adv"]:
                row["advice"] = pool_summary(sl["adv"])
            etp = {k: pool_summary(v) for k, v in (sl.get("etp") or {}).items() if v}
            if etp:
                row["early_tp"] = etp
            rows[bn] = row
        if rows:
            fast[kind] = rows
    # 実際に何日ぶんのデータが取れたか（取引所の保持期間で足りないことがある）
    covered = len({k[2] for k in F._KLINE_DAY_CACHE
                   if k[1] == F.P["interval"] and F._KLINE_DAY_CACHE[k]})
    return {"days": days, "days_covered": covered, "n": n_all, "mtf_blocked": blocked,
            "current_th": F.PARAMS[mode]["th"],
            "policies": pol, "bands": band, "atr_bands": atr_band,
            "band_by": ("pullback" if F.PARAMS[mode].get("rule") == "mtf_pullback" else "score"),
            "atr_bands_warmup": atr_warm, "fast": fast,
            "filter_holdout": filter_holdout(mode),
            **({"exit_holdout": exit_holdout(mode),
                "session_holdout": session_holdout(mode)} if mode in EXIT_MODES else {}),
            "mark_holdout": mark_holdout(mode),
            "entry_variant": entry_variant_holdout(mode),
            **(({"pullback_sweep": sweep_pullback(mode),
                 "pullback_holdout": holdout_pullback(mode),
                 "pullback": list(F.MTF_PULLBACK_RSI)}
                if F.PARAMS[mode].get("rule") == "mtf_pullback" else
                {"sweep": sweep_thresholds(mode), "holdout": holdout(mode)})),
            "symbols": {s: {"n": v["n"], "policies": v.get("policies"),
                            "bands": v.get("bands"), "atr_bands": v.get("atr_bands"),
                            "mtf_blocked": v.get("mtf_blocked")} for s, v in symbols.items()}}


def main():
    out = {"generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
           "note": "1日1回の長期検証。status.json の統計（直近8日）より母数が多い。",
           "modes": {}}
    for mode in MODES:
        if mode == "review":          # 取引の答え合わせだけ回す時の指定（モードではない）
            continue
        if mode == "long":            # 3年検証（週1回の別ジョブから）
            for lm in LONG_WINDOWS:
                r = run_long(lm)
                if not r:
                    print(f"[WARN] 3年検証 {lm}: 集計できず（前回の結果を残します）", file=sys.stderr)
                    continue
                out.setdefault("long", {})[lm] = r
                a = r.get("all") or {}
                print(f"[OK] 3年検証 {lm}: 実データ{r['days_covered']}日(約{r['years_covered']}年) "
                      f"n={a.get('n')} 平均{a.get('avg_r', 0):+.3f}R "
                      f"[{a.get('ci_lo', 0):+.3f}〜{a.get('ci_hi', 0):+.3f}] "
                      f"前半{(r.get('first_half') or {}).get('avg_r', 0):+.3f} "
                      f"後半{(r.get('second_half') or {}).get('avg_r', 0):+.3f} 判定:{r['verdict']}")
                for sym, row in r["symbols"].items():
                    b = row["all"]
                    print(f"      {sym} n={b['n']} 平均{b['avg_r']:+.3f}R [{b['ci_lo']:+.3f}〜{b['ci_hi']:+.3f}] 判定:{row['verdict']}")
            continue
        if mode not in F.PARAMS:
            print(f"[WARN] 未知のモード: {mode}", file=sys.stderr); continue
        r = run_mode(mode)
        if not r:
            continue
        out["modes"][mode] = r
        print(f"[OK] {mode}: 指定{r['days']}日(実データ{r['days_covered']}日) / "
              f"採用{r['n']}件 / 上位足で見送り{r['mtf_blocked']}件")
        for k in F.EXIT_POLICIES:
            v = r["policies"].get(k)
            if v:
                print(f"      {k:14} 勝率{v['winrate']:3}% 期待R{v['avg_r']:+.3f}")
        eh = r.get("exit_holdout") or {}
        for k in ("tp_sl", "advice") + tuple(F.EXIT_CANDIDATES):
            row = [eh.get(h, {}).get(k) for h in ("all", "first_half", "second_half")]
            if row[0]:
                print(f"      出口{k:8} 全体{row[0]['avg_r']:+.3f}(区間{row[0]['ci_lo']:+.3f}〜{row[0]['ci_hi']:+.3f})"
                      + "".join(f" {h}{x['avg_r']:+.3f}" for h, x in zip(("前半", "後半"), row[1:]) if x))
        if eh:
            print(f"      出口候補で前半・後半とも推奨決済を上回ったもの: {eh.get('passed') or 'なし'}")
            print(f"      前半・後半ともOCOのまま(tp_sl)を上回ったもの: {eh.get('passed_vs_oco') or 'なし'}"
                  f" ／ 使用中のルール: {F.EXIT_RULE.get(mode, 'なし')}")
        sh = r.get("session_holdout") or {}
        for k in F.SESSIONS:
            row = [((sh.get(h) or {}).get("tp_sl") or {}).get(k) for h in ("all", "first_half", "second_half")]
            if row[0]:
                print(f"      時間帯{k:10} n={row[0]['n']:4} 全体{row[0]['avg_r']:+.3f}(区間{row[0]['ci_lo']:+.3f}〜{row[0]['ci_hi']:+.3f})"
                      + "".join(f" {h}{x['avg_r']:+.3f}" for h, x in zip(("前半", "後半"), row[1:]) if x))
        _bl = "戻り/押し目の深さ" if r.get("band_by") == "pullback" else "スコア"
        for bn in sorted(r["bands"], key=lambda x: {"弱": 0, "中": 1, "強": 2}.get(x[0], 9)):
            b = r["bands"][bn]
            print(f"      {_bl}{bn:16} n={b['n']:4} " +
                  "  ".join(f"{k}={b.get(k, 0):+.3f}" for k in F.EXIT_POLICIES))
        _order = {lab: i for i, (_, lab) in enumerate(F.ATR_REGIME_BANDS)}
        for bn in sorted(r.get("atr_bands") or {}, key=lambda x: _order.get(x, 9)):
            b = r["atr_bands"][bn]
            v = b.get("advice") or {}
            if v:
                print(f"      値幅{bn:20} n={v['n']:4} 勝率{v['winrate']:3}% "
                      f"期待R{v['avg_r']:+.3f} [{v['ci_lo']:+.3f}〜{v['ci_hi']:+.3f}]")
        fast = r.get("fast") or {}
        if fast:
            print(f"      ── 初動（建てて{fast['bars']}本={fast['bars']*fast['bar_min']}分の"
                  f"あいだに含み益が{fast['need_r']}Rへ届いた割合）")
            for kind in ("aligned", "side", "adx", "stretch", "rsi"):
                per = fast.get(kind)
                if not per:
                    continue
                for band in sorted(per, key=lambda b: -per[b]["fast_rate"]):
                    b = per[band]; adv = b.get("advice") or {}
                    et = b.get("early_tp") or {}
                    es = "  ".join(
                        f"TP{k}R={et[k]['avg_r']:+.3f}"
                        for k in sorted(et, key=float))
                    print(f"        {kind:8}{band:22} n={b['n']:5} "
                          f"速攻{b['fast_rate']:3}% 平均初動{b['mfe']:+.2f}R "
                          f"最終R{adv.get('avg_r', 0):+.3f} "
                          f"[{adv.get('ci_lo', 0):+.3f}〜{adv.get('ci_hi', 0):+.3f}]  {es}")
        ev = r.get("entry_variant") or {}
        if ev.get("second_half"):
            print("      ── エントリー候補（tech判定 vs 現行・前半→後半）")
            for k in (ev.get("first_half") or {}):
                a = (ev["first_half"] or {}).get(k) or {}
                b = (ev["second_half"] or {}).get(k) or {}
                print(f"        {k:18} 前半 n={a.get('n',0):4} {a.get('avg_r',0):+.3f}"
                      f"  →  後半 n={b.get('n',0):4} {b.get('avg_r',0):+.3f}"
                      f"[{b.get('ci_lo',0):+.3f},{b.get('ci_hi',0):+.3f}]")
        mh = r.get("mark_holdout") or {}
        if mh.get("second_half"):
            for kind, lab in (("mark", "総合判定"), ("mark_noadx", "総合判定(ADX抜き)"),
                              ("mark_v2", "総合判定(候補v2)")):
                print(f"      ── {lab}（前半 → 後半）")
                for band in ("🟢 エントリーOK", "🟡 保留・検討", "🔴 見送り"):
                    a = ((mh.get("first_half") or {}).get(kind) or {}).get(band) or {}
                    b = ((mh.get("second_half") or {}).get(kind) or {}).get(band) or {}
                    print(f"        {band:10} 前半 n={a.get('n',0):4} {a.get('avg_r',0):+.3f}"
                          f"[{a.get('ci_lo',0):+.3f},{a.get('ci_hi',0):+.3f}]"
                          f"  →  後半 n={b.get('n',0):4} {b.get('avg_r',0):+.3f}"
                          f"[{b.get('ci_lo',0):+.3f},{b.get('ci_hi',0):+.3f}]")
        fh = r.get("filter_holdout") or {}
        if fh.get("second_half"):
            print("      ── 絞り込み（前半で測り、後半で当てる）")
            for k in (fh.get("first_half") or {}):
                a = (fh["first_half"] or {}).get(k) or {}
                b = (fh["second_half"] or {}).get(k) or {}
                print(f"        {k:26} 前半 n={a.get('n',0):4} {a.get('avg_r',0):+.3f}"
                      f"[{a.get('ci_lo',0):+.3f},{a.get('ci_hi',0):+.3f}]"
                      f"  →  後半 n={b.get('n',0):4} {b.get('avg_r',0):+.3f}"
                      f"[{b.get('ci_lo',0):+.3f},{b.get('ci_hi',0):+.3f}]")
        for row in r.get("sweep") or []:
            v = row.get("advice") or {}
            if v:
                print(f"      しきい値{row['th']:.2f} n={v['n']:4} "
                      f"期待R{v['avg_r']:+.3f} [{v['ci_lo']:+.3f}〜{v['ci_hi']:+.3f}]")
        for row in r.get("pullback_sweep") or []:
            v = row.get("advice") or {}
            cur = (row["lo"], row["hi"]) == tuple(r.get("pullback") or ())
            if v:
                print(f"      RSI {row['lo']}/{row['hi']}{'（現在）' if cur else '      '} n={v['n']:4} "
                      f"勝率{v['winrate']:3}% 期待R{v['avg_r']:+.3f} "
                      f"[{v['ci_lo']:+.3f}〜{v['ci_hi']:+.3f}]")
        for key, lab in (("holdout", "しきい値"), ("pullback_holdout", "RSI基準")):
            h = r.get(key)
            if h and h.get("second_half"):
                f_, s_ = h["first_half"], h["second_half"]
                best = h.get("best_th") if key == "holdout" else "/".join(map(str, h.get("best") or []))
                print(f"      前半で最良の{lab} {best}: "
                      f"前半{f_['avg_r']:+.3f}(n={f_['n']}) → 後半{s_['avg_r']:+.3f}(n={s_['n']})")
    if not out["modes"] and not out.get("long") and MODES != ["review"]:
        if F.API_MAINTENANCE[0]:
            # GMOのメンテナンス中で足が取れなかっただけ。前回の結果を残して見送り、失敗の通知は出さない
            print("::warning::GMOのAPIがメンテナンス中のため、今回の検証は見送りました（既存の backtest.json は残します）")
            sys.exit(0)
        print("[ERROR] どのモードも集計できませんでした（既存の backtest.json は残します）",
              file=sys.stderr)
        sys.exit(1)
    # 一部のモードだけ回した時に、他のモードの結果を消さない。
    # 以前は丸ごと上書きしていたので、手動で day だけ回すと scalp/swing/mtf の
    # 検証値が翌朝の定期実行まで消え、画面の「検証」欄が「—」になっていた。
    # 実際に建てた取引の答え合わせ（記録簿のTP/SLでOCOを置いたとして1分足で再現）
    try:
        import review_trades
        out["trade_review"] = review_trades.run()
        if F.PRIVATE_STATE == "ok":                 # 実際の取引の結果は非公開の場所へ
            F.write_json(F.data_path("trade_review.json"), out["trade_review"])
        else:
            review_trades.report(out["trade_review"])
        if F.PRIVATE_MODE == "only":
            del out["trade_review"]
    except Exception as e:
        print(f"[WARN] 取引の答え合わせに失敗: {e}", file=sys.stderr)
    out = merge_previous(out, OUT)
    F.write_json(OUT, out)
    print(f"[OK] {OUT} に保存")


# ===== まだ使っていない過去の10年で確かめる（事前登録つき） =====
# 2026-12-04 に、結果を見る前に決めてコミットした。後から変えない。
#   期間: 2011-11-28〜2021-11-27（5年検証 2021-11-29〜 より前。手法づくりにも検証にも一度も使っていない）
#   ルール: 今のアプリと同じ（パラメータ・上位足の条件・コスト＝GMOの公表スプレッド往復）。降り方は advice
#   主仮説（1つだけ）: スイング × USD/JPY は勝てる
#       → 10年で「95%区間の下限 > 0 かつ 前半・後半とも平均 > 0」なら【勝ち確定】
#   副（探索）: 上位足・スイング・デイ × 4通貨 の12マス。1つずつ片側の p 値を出し、Holm法で12回ぶん厳しくして
#       p < 0.05、かつ 直近5年（hist5）でも平均 > 0 なら【勝ち確定（2つの別の期間で確認）】
#   スキャルは対象外（5年で負け確定・50万件。10年ぶんは計算が重すぎる）
OLD_FROM, OLD_TO = datetime.date(2011, 11, 28), datetime.date(2021, 11, 27)
OLD_MODES = ("mtf", "swing", "day")
OLD_PRIMARY = ("swing", "USD_JPY")
OLD_ALPHA = 0.05


def _p_one_sided(s):
    """平均 > 0 の片側 p 値（正規近似）。"""
    import math
    try:
        se = s["sd"] / math.sqrt(s["n"])
        z = s["avg_r"] / se if se else 0.0
    except (KeyError, TypeError, ZeroDivisionError):
        return None
    return 0.5 * math.erfc(z / math.sqrt(2))


def _holm(ps):
    """{名前: p} → {名前: Holm法で補正した p}（単調にそろえる）。"""
    items = sorted((p, k) for k, p in ps.items() if p is not None)
    m, out, run = len(items), {}, 0.0
    for i, (p, k) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def _pool(a, b):
    """2つの期間の要約（n, avg_r, sd）をまとめた平均と95%区間。"""
    import math
    try:
        n1, m1, s1, n2, m2, s2 = a["n"], a["avg_r"], a["sd"], b["n"], b["avg_r"], b["sd"]
    except (KeyError, TypeError):
        return None
    n = n1 + n2
    if n < 3:
        return None
    m = (n1 * m1 + n2 * m2) / n
    var = ((n1 - 1) * s1 ** 2 + (n2 - 1) * s2 ** 2 + n1 * n2 / n * (m1 - m2) ** 2) / (n - 1)
    se = math.sqrt(var / n)
    return {"n": n, "avg_r": round(m, 3), "ci_lo": round(m - 1.96 * se, 3), "ci_hi": round(m + 1.96 * se, 3)}


def judge_old(cells, hist5):
    """cells = {モード: {通貨: 10年の summarize_trades(advice)}}、hist5 = backtest.json の hist5。
       事前登録の決まりで判定した結果を返す（数字を見て決まりを変えないこと）。"""
    rows, ps = {}, {}
    for m, syms in cells.items():
        for sym, sm in (syms or {}).items():
            if not sm or not sm.get("all"):
                continue
            a = sm["all"]
            recent = ((((hist5 or {}).get(m) or {}).get("symbols") or {}).get(sym) or {}).get("advice") or {}
            ra = recent.get("all") or {}
            k = f"{m}/{sym}"
            ps[k] = _p_one_sided(a)
            rows[k] = {"mode": m, "sym": sym, "n": a.get("n"), "avg_r": a.get("avg_r"), "ci_lo": a.get("ci_lo"),
                       "ci_hi": a.get("ci_hi"), "h1": (sm.get("first_half") or {}).get("avg_r"),
                       "h2": (sm.get("second_half") or {}).get("avg_r"), "verdict": sm.get("verdict"),
                       "p": None if ps[k] is None else round(ps[k], 5),
                       "recent_avg_r": ra.get("avg_r"), "recent_n": ra.get("n"),
                       "pooled": _pool(a, ra) if ra else None,
                       "by_side": {sd: {f: (v or {}).get(f) for f in ("n", "avg_r", "ci_lo")}
                                   for sd, v in (sm.get("by_side") or {}).items()},
                       "by_year": {y: {f: (v or {}).get(f) for f in ("n", "avg_r")}
                                   for y, v in (sm.get("by_year") or {}).items()}}
    holm = _holm(ps)
    wins = []
    for k, r in rows.items():
        r["p_holm"] = None if k not in holm else round(holm[k], 5)
        r["confirmed"] = bool(r["p_holm"] is not None and r["p_holm"] < OLD_ALPHA
                              and (r["recent_avg_r"] or 0) > 0)
        if r["confirmed"]:
            wins.append(k)
    pk = f"{OLD_PRIMARY[0]}/{OLD_PRIMARY[1]}"
    pr = rows.get(pk)
    primary = {"key": pk, "found": pr is not None,
               "confirmed": bool(pr and pr["verdict"] == "good"),
               "row": pr}
    return {"period": [OLD_FROM.isoformat(), OLD_TO.isoformat()],
            "rule": "事前登録（2026-12-04）: 主仮説=スイング×USD/JPY が10年で95%区間の下限>0・前半後半とも>0。"
                    "副=12マスをHolm法で補正して p<0.05 かつ 直近5年も平均>0",
            "primary": primary, "confirmed": wins, "cells": rows, "tests": len(ps)}


def main_old():
    """BACKTEST_MODES=old OLD_MODE=swing OLD_SYMBOLS=USD_JPY で1マスずつ回す（並列ジョブ）。結果は OLD_OUT へ。"""
    import dukascopy as D
    global HIST_DAYS
    mode = os.environ.get("OLD_MODE", "swing")
    syms = [x.strip() for x in os.environ.get("OLD_SYMBOLS", "USD_JPY").split(",") if x.strip()]
    HIST_DAYS = (OLD_TO - OLD_FROM).days
    src = D.install(F)
    F.STATS_END = OLD_TO
    keep = []
    try:
        res = run_hist(mode, src, symbols=syms, keep=keep)
    finally:
        F.STATS_END = None
    out = {"mode": mode, "symbols": {s: ((res or {}).get("symbols") or {}).get(s) for s in syms},
           "days_covered": (res or {}).get("days_covered"), "n_trades": len(keep)}
    path = os.environ.get("OLD_OUT") or f"old_{mode}_{'_'.join(syms)}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存（{len(keep)}件）")


def merge_old(paths, target=None):
    """各マスの結果を集めて、事前登録の決まりで判定し、backtest.json の "oldtest" に書く。"""
    target = target or OUT
    with open(target, encoding="utf-8") as f:
        bt = json.load(f)
    cells, covered = {}, {}
    for p in paths:
        with open(p, encoding="utf-8") as f:
            part = json.load(f)
        for sym, v in (part.get("symbols") or {}).items():
            if v and v.get("advice"):
                cells.setdefault(part["mode"], {})[sym] = v["advice"]
        covered.update({k: v for k, v in (part.get("days_covered") or {}).items() if v})
    res = judge_old(cells, bt.get("hist5"))
    res["days_covered"] = covered
    res["generated_at"] = datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST")
    bt["oldtest"] = res
    F.write_json(target, bt)
    pr = res["primary"]["row"] or {}
    print(f"[OK] oldtest: 主仮説 {res['primary']['key']} → {'勝ち確定' if res['primary']['confirmed'] else '確定せず'} "
          f"（平均{pr.get('avg_r')}R [{pr.get('ci_lo')}〜{pr.get('ci_hi')}] 前半{pr.get('h1')} 後半{pr.get('h2')}）"
          f" / 副で確定: {res['confirmed'] or 'なし'}")


# ===== 3つ目の期間（2003-11〜2011-11）で「スイング4通貨まとめて」を確かめる（事前登録つき） =====
# 2026-12-05 に、結果を見る前に決めてコミットした。後から変えない。
#   きっかけ: 2011〜2021年の検証のあとで気づいた「スイングは4通貨ともうっすらプラス」。同じデータでは証明に
#     ならないので、まだ一度も使っていない2003-11-28〜2011-11-27で、この1つの仮説だけを試す
#   ルール: 今のアプリと同じ（パラメータ・上位足の条件・コスト＝今のGMOの公表スプレッド往復）。降り方は advice
#   仮説（1つだけ）: スイング × 4通貨をまとめた1回あたりの平均Rは 0 より大きい
#   判定: 円の4通貨は同時に動くので、同じ週（JST・建てた日）に建てた取引を1つの塊として扱う
#     クラスター頑健な95%区間の下限 > 0 かつ 前半・後半（期間の時刻の中央で分ける）とも平均 > 0 なら【勝ち確定】
OLD2_FROM, OLD2_TO = datetime.date(2003, 11, 28), datetime.date(2011, 11, 27)
OLD2_MODE = "swing"


def _week_key(ms):
    d = _jst(ms).date()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def cluster_summary(rows):
    """rows = [(時刻ms, R(控除後))] → 平均と、週ごとの塊で頑健にした95%区間。"""
    import math
    n = len(rows)
    if n < 3:
        return None
    mean = sum(r for _, r in rows) / n
    groups = {}
    for t, r in rows:
        groups.setdefault(_week_key(t), []).append(r - mean)
    g = len(groups)
    if g < 2:
        return None
    var = sum(sum(v) ** 2 for v in groups.values()) / n ** 2 * g / (g - 1)
    se = math.sqrt(var)
    naive = math.sqrt(sum((r - mean) ** 2 for _, r in rows) / (n - 1) / n)
    return {"n": n, "clusters": g, "avg_r": round(mean, 4), "ci_lo": round(mean - 1.96 * se, 4),
            "ci_hi": round(mean + 1.96 * se, 4), "se": round(se, 5), "se_naive": round(naive, 5)}


def judge_old2(trades):
    """trades = [(通貨, 時刻ms, 売買, R(advice・控除前), コスト)] → 事前登録の決まりで判定（変えないこと）。"""
    rows = sorted((t, r - c) for _, t, _, r, c in trades if r is not None)
    if not rows:
        return {"confirmed": False, "all": None}
    mid = (rows[0][0] + rows[-1][0]) / 2
    a = cluster_summary(rows)
    h1 = cluster_summary([x for x in rows if x[0] < mid])
    h2 = cluster_summary([x for x in rows if x[0] >= mid])
    ok = bool(a and h1 and h2 and a["ci_lo"] > 0 and h1["avg_r"] > 0 and h2["avg_r"] > 0)
    by_sym, by_year = {}, {}
    for sym, t, _, r, c in trades:
        by_sym.setdefault(sym, []).append((t, r - c))
        by_year.setdefault(str(_jst(t).year), []).append((t, r - c))
    sm = lambda xs: {"n": len(xs), "avg_r": round(sum(r for _, r in xs) / len(xs), 4)} if xs else None
    return {"period": [OLD2_FROM.isoformat(), OLD2_TO.isoformat()], "mode": OLD2_MODE,
            "rule": "事前登録（2026-12-05）: スイング4通貨まとめて、週ごとの塊で頑健な95%区間の下限>0 かつ 前半・後半とも平均>0",
            "all": a, "first_half": h1, "second_half": h2, "confirmed": ok,
            "by_sym": {k: sm(v) for k, v in sorted(by_sym.items())},
            "by_year": {k: sm(v) for k, v in sorted(by_year.items())}}


def main_old2():
    """BACKTEST_MODES=old2 OLD_SYMBOLS=USD_JPY で1通貨ずつ回す。取引そのものを OLD_OUT に書く（まとめは merge-old2）。"""
    import dukascopy as D
    global HIST_DAYS
    syms = [x.strip() for x in os.environ.get("OLD_SYMBOLS", "USD_JPY").split(",") if x.strip()]
    HIST_DAYS = (OLD2_TO - OLD2_FROM).days
    src = D.install(F)
    F.STATS_END = OLD2_TO
    keep = []
    try:
        res = run_hist(OLD2_MODE, src, symbols=syms, keep=keep)
    finally:
        F.STATS_END = None
    first = int(datetime.datetime.combine(OLD2_FROM, datetime.time(), F.JST).timestamp() * 1000)
    trades = [(sym, t, side, rs.get("advice"), c) for sym, t, side, rs, c in keep if t >= first]
    out = {"mode": OLD2_MODE, "symbols": syms, "days_covered": (res or {}).get("days_covered"), "trades": trades}
    path = os.environ.get("OLD_OUT") or f"old2_{'_'.join(syms)}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"[OK] {path} に保存（{len(trades)}件）")


def merge_old2(paths, target=None):
    target = target or OUT
    with open(target, encoding="utf-8") as f:
        bt = json.load(f)
    trades, covered = [], {}
    for p in paths:
        with open(p, encoding="utf-8") as f:
            part = json.load(f)
        trades.extend(tuple(x) for x in part.get("trades") or [])
        covered.update({k: v for k, v in (part.get("days_covered") or {}).items() if v})
    res = judge_old2(trades)
    res["days_covered"] = covered
    res["generated_at"] = datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST")
    bt["oldtest2"] = res
    F.write_json(target, bt)
    a = res.get("all") or {}
    print(f"[OK] oldtest2: {'勝ち確定' if res['confirmed'] else '確定せず'} 平均{a.get('avg_r')}R "
          f"[{a.get('ci_lo')}〜{a.get('ci_hi')}] 前半{(res.get('first_half') or {}).get('avg_r')} "
          f"後半{(res.get('second_half') or {}).get('avg_r')} n={a.get('n')} 塊={a.get('clusters')}")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "merge-hist":
        merge_hist(sys.argv[2:])
    elif len(sys.argv) > 2 and sys.argv[1] == "merge-sweep":
        merge_sweep(sys.argv[2], key=(sys.argv[3] if len(sys.argv) > 3 else "sl_sweep"))
    elif os.environ.get("BACKTEST_MODES", "").strip() == "slsweep":
        main_sl_sweep()
    elif os.environ.get("BACKTEST_MODES", "").strip() == "tpext":
        main_tp_extend()
    elif os.environ.get("BACKTEST_MODES", "").strip() == "limit":
        main_limit_entry()
    elif os.environ.get("BACKTEST_MODES", "").strip() == "intervention":
        main_intervention()
    elif os.environ.get("BACKTEST_MODES", "").strip() == "monthday":
        main_monthday()
    elif len(sys.argv) > 2 and sys.argv[1] == "merge-old2":
        merge_old2(sys.argv[2:])
    elif os.environ.get("BACKTEST_MODES", "").strip() == "old2":
        main_old2()
    elif len(sys.argv) > 2 and sys.argv[1] == "merge-old":
        merge_old(sys.argv[2:])
    elif os.environ.get("BACKTEST_MODES", "").strip() == "old":
        main_old()
    elif os.environ.get("BACKTEST_MODES", "").strip() == "hist5":
        main_hist()
    else:
        main()
