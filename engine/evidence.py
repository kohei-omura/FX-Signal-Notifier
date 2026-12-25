# -*- coding: utf-8 -*-
"""エントリーの根拠（点数と過去の実績）。23年ぶんの検証（entry_study.py）で合格した指標だけを使う。

点数  … その場面が、過去の同じモードの合図の中で上から何番目に良いか（100点=一番良い、50点=真ん中）
評価  … A=80点以上 / B=50〜79点 / C=50点未満
判定  … 答え合わせの8年（2018〜2026。指標を選ぶのに使っていない期間）の、同じ評価の実績で決める
        win  🟢 根拠あり   = 1回平均の95%区間がぜんぶプラス
        even 🟡 五分五分   = 0をまたぐ（勝てるとも負けるとも言えない）
        lose 🔴 見送り     = 95%区間がぜんぶマイナス
使える指標が見つからなかったモード（スイング）は点数を出さず、モード全体の実績で判定する。
"""
import datetime

import entry_study as E

MARK = {"win": "🟢 根拠あり", "even": "🟡 五分五分", "lose": "🔴 見送り"}
HOPE = "🟡 有望・未確定"                  # 一番良い評価で平均もプラスだが、95%区間が0をまたぐ
RISK_YEN = 1000                         # 「100回なら合計いくら」を出す時の、1回の損切り額


def _state(s):
    if not s or s.get("ci_lo") is None:
        return "even"
    return "win" if s["ci_lo"] > 0 else "lose" if s["ci_hi"] < 0 else "even"


def table(bt):
    """backtest.json から、画面と通知で使う小さな表を作る。"""
    out = {}
    es = (bt or {}).get("entry_study") or {}
    fix = es.get("without_early") or {}         # 6〜8時台を除いた実績。本番はスプレッドが開いて見送るので、こちらが取れる成績
    for m, r in es.get("modes", {}).items():
        o = {g: v["in"] for g, v in (fix.get(m) or {}).items()}
        slim = lambda s: {k: s.get(k) for k in ("n", "winrate", "avg_r", "ci_lo", "ci_hi", "avg_win", "avg_loss")} | {"st": _state(s)}
        t = {"usable": bool(r.get("usable")), "all": slim(o.get("all") or r["all_check"]), "why": [E.LABEL[f] for f in r.get("chosen") or []]}
        if t["usable"]:
            t["g"] = {g: slim(o.get(g) or s) for g, s in r["check"]["grades"].items()}
            t["model"] = {k: r["model"][k] for k in ("intercept", "coef", "lo", "hi", "mu", "sd", "cut_a", "cut_b", "deciles")}
        out[m] = t
    return out


def points(model, pred):
    """見込みR → 点数（選ぶ期間の分布で下から何%か）。80点=A、50点=B の境目と必ず一致する。"""
    xs = [(p, v) for p, v in zip(range(5, 100, 5), model["deciles"])]
    if pred <= xs[0][1]:
        return 3
    for (p0, v0), (p1, v1) in zip(xs, xs[1:]):
        if pred < v1:
            return int(p0 + (p1 - p0) * (pred - v0) / (v1 - v0)) if v1 > v0 else p0
    return 97


def predict(model, x):
    """指標の値 {名前: 値} → (見込みR, {名前: 平均からの上乗せR})。"""
    parts = {f: c * (min(max(x[f], model["lo"][f]), model["hi"][f]) - model["mu"][f]) / model["sd"][f] for f, c in model["coef"].items()}
    return model["intercept"] + sum(parts.values()), parts


def bars(F, symbol):
    """確定した足だけ [(開始ms, 終値)] と、同じ足の get_ohlc 形式。今のモードの足で。"""
    iv = F.P["interval"]; today = datetime.datetime.now(F.JST).date(); rows = {}
    for back in range(8):
        rows.update(F.klines_day(symbol, (today - datetime.timedelta(days=back)).strftime("%Y%m%d"), iv))
        if len(rows) > 400:
            break
    ts = F.confirmed_bars(rows, iv)
    return ts, [rows[t] for t in ts]


def day_ago(F, ts):
    """最後の足から取引時間で24時間前の足の番号（土日は飛ばす）。無ければ None。"""
    import bisect
    t = datetime.datetime.fromtimestamp(ts[-1] / 1000, F.JST); a = t - datetime.timedelta(hours=24)
    if F.trading_minutes(a, t, 60) < 1380:                 # 間に週末がある
        a -= datetime.timedelta(hours=48)
    i = bisect.bisect_right(ts, a.timestamp() * 1000) - 1
    return i if i >= 0 and ts[-1] - ts[i] < 5 * 86400000 else None


def raw(F, symbol):
    """向きを付ける前の材料。mtf とデイで使う4つだけ（どちらも15分足）。"""
    ts, oh = bars(F, symbol)
    if len(oh) < 120:
        return None
    k = day_ago(F, ts)
    if k is None:
        return None
    c = [r[2] for r in oh]; a = F.atr_series(oh, F.P["atr"])[-1]; ef = F.ema_series(c, F.P["ema_f"])[-1]
    if not a or ef is None:
        return None
    sl = a * F.P["slm"] / F.PIP_SIZE
    h = datetime.datetime.fromtimestamp(ts[-1] / 1000 + F.BARMIN[F.P["interval"]] * 60, F.JST).hour
    return {"mom24": (c[-1] - c[k]) / a, "stretch": (c[-1] - ef) / a, "cost": F.SPREAD_PIPS.get(symbol, F.DEFAULT_SPREAD_PIPS) / sl,
            "europe": 1.0 if 15 <= h < 21 else 0.0, "pips24": round((c[-1] - c[k]) / F.PIP_SIZE, 1)}


SIGNED = ("mom24", "stretch")


def judge(tab, mode, x, d):
    """1方向の評価。x=raw() の結果、d=+1 買い / -1 売り。"""
    t = (tab or {}).get(mode)
    if not t:
        return None
    if not t["usable"] or mode == "scalp":
        # スイング=見分ける指標なし。スキャル=一番良い評価でも負けが確定しているので、点数を出す意味が無い
        return {"pts": None, "g": None, "st": t["all"]["st"]}
    if not x or any(f not in x for f in t["model"]["coef"]):
        return {"pts": None, "g": None, "st": "even", "na": True}
    v = {f: x[f] * (d if f in SIGNED else 1) for f in t["model"]["coef"]}
    pred, parts = predict(t["model"], v)
    g = "A" if pred >= t["model"]["cut_a"] else "B" if pred >= t["model"]["cut_b"] else "C"
    p = points(t["model"], pred)
    p = max(p, 80) if g == "A" else min(max(p, 50), 79) if g == "B" else min(p, 49)
    s = t["g"][g]; hope = g == "A" and s["st"] == "even" and s["avg_r"] > 0
    # line: LINEにも送るか。勝ちが確かな物と、上位足フォローの一番良い評価（未確定だが、ほかの場面との差ははっきりしている）
    return {"pts": p, "g": g, "st": s["st"], "why": why(parts, x, d), "mark": HOPE if hope else MARK[s["st"]],
            "line": s["st"] == "win" or (hope and mode == "mtf")}


def why(parts, x, d):
    """点数の理由。○=プラスに効いている / ×=マイナスに効いている。"""
    side = "買い" if d > 0 else "売り"
    say = {"mom24": lambda ok: f"24時間で{x['pips24']:+.0f}pips（{side}に{'追い風' if ok else '向かい風・弱い'}）",
           "stretch": lambda ok: "直近の勢いが" + ("同じ向き" if ok else "逆・弱い"),
           "cost": lambda ok: "スプレッドが" + ("軽い" if ok else "重い"),
           "europe": lambda ok: "欧州時間(15〜21時)" + ("" if ok else "ではない")}
    return [("○" if v > 0 else "×") + say[f](v > 0) for f, v in sorted(parts.items(), key=lambda kv: -abs(kv[1])) if f in say]


def both(F, tab, symbol, modes=("day", "swing", "mtf")):
    """{モード: {"buy": 評価, "sell": 評価}}。"""
    out = {}
    with F.use_mode("mtf"):
        try:
            x = raw(F, symbol)
        except Exception as e:
            F.warn(f"{symbol} の根拠の計算に失敗: {e}", tag="evidence", surface=False)
            x = None
        slm = F.P["slm"]
    for m in modes:
        if m not in (tab or {}):
            continue
        y = dict(x, cost=x["cost"] * slm / F.PARAMS[m]["slm"]) if x else None      # SL幅はモードで違う
        out[m] = {"buy": judge(tab, m, y, 1), "sell": judge(tab, m, y, -1)}
    return out


def stats_of(tab, mode, ev):
    t = tab[mode]
    return t["g"][ev["g"]] if ev.get("g") else t["all"]


def text(tab, mode, ev):
    """通知に載せる2〜4行。"""
    if not ev:
        return ""
    s = stats_of(tab, mode, ev); w = round(s["winrate"]); y = round(s["avg_r"] * 100 * RISK_YEN / 100) * 100
    head = f"  🎯 {ev.get('mark') or MARK[ev['st']]}" + (f"（{ev['pts']}点/100点）" if ev.get("pts") is not None else "（このモードは点数で見分けられません）")
    body = (f"\n  📚 同じ評価の過去8年 {s['n']:,}回：100回なら 勝ち{w}・負け{100 - w}、"
            f"1回の損切り{RISK_YEN:,}円で合計 {y:+,}円"
            + f"（勝ち平均{s['avg_win'] * RISK_YEN:+,.0f}円・負け平均{s['avg_loss'] * RISK_YEN:+,.0f}円）" + ("（誤差の範囲）" if ev["st"] == "even" else ""))
    return head + body + ("\n  🔑 " + " ／ ".join(ev["why"]) if ev.get("why") else "") + "\n"
