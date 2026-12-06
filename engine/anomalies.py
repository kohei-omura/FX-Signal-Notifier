#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""研究で知られた4つの仮説を、23年ぶんの1分足でまとめて1回だけ確かめる（事前登録つき）。

【事前登録 2026-12-06。結果を見る前にコミット。後から変えない】
  仮説はどれも外の研究から持ってきたもの（このデータを見て作っていない）。4つまとめて試すので、Holm法で厳しくする。
  H1 自国の取引時間に通貨は安くなる（Breedon & Ranaldo 2013）→ 円は東京時間に売られやすい
     日本の営業日ごとに 10:00 JST にドル円を買い、15:00 JST に売る（9:55 の仲値は五十日と重なるので外す）
  H2 同じ研究の裏側 → 円は米国時間に買われやすい
     平日ごとに 22:00 JST にドル円を売り、翌 02:00 JST に買い戻す
  H3 時系列モメンタム12か月（Moskowitz, Ooi & Pedersen 2012）
     毎月最初の営業日 08:00 JST に、円の4通貨それぞれ「12か月前より高ければ買い・安ければ売り」、翌月の同じ時刻まで持つ
  H4 時系列モメンタム1か月（同）: H3 と同じで、比べるのは1か月前
  価格: その分の1分足の始値（無ければ5分前までの一番近い足。無ければその回は数えない）。データは売値(BID)
  コスト: 今のGMOの公表スプレッドを1回ぶん（USD 0.2・EUR 0.4・GBP 0.9・AUD 0.5銭）。スワップ（金利差）は入れない
  単位: H1・H2 は pips、H3・H4 は値段に対する%（通貨で値動きの大きさが違うため）
  まとめ方: H3・H4 は円の4通貨が同時に動くので、同じ月の取引を1つの塊にした頑健な区間にする
  期間: 2003-11-28〜2026-11-27（23年）
  【勝ち確定】次の3つが全部そろった仮説だけ:
     1) 平均 > 0 の片側 p 値を、4つぶん Holm法で補正して < 0.05
     2) 前半・後半（期間の時刻の中央で分ける）とも平均 > 0
     3) 直近5年（2021-11-29〜）の平均 > 0
"""
import datetime, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

JST = datetime.timezone(datetime.timedelta(hours=9))
FROM, TO = datetime.date(2003, 11, 28), datetime.date(2026, 11, 27)
RECENT_FROM = datetime.date(2021, 11, 29)
PIP = 0.01
SPREAD = {"USD_JPY": 0.2, "EUR_JPY": 0.4, "GBP_JPY": 0.9, "AUD_JPY": 0.5}
PAIRS = ("USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY")
LOOKBACK_MIN = 5
ALPHA = 0.05
HYPOTHESES = ("H1", "H2", "H3", "H4")


def price_at(src, sym, d, hm):
    """JST の d 日 hm 時刻の1分足の始値（無ければ5分前までの一番近い足）。"""
    t = datetime.datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=JST)
    want = int(t.timestamp() * 1000)
    rows = {r[0]: r[1] for r in src.minutes(sym, t.astimezone(datetime.timezone.utc).date())}
    for k in range(LOOKBACK_MIN + 1):
        p = rows.get(want - k * 60000)
        if p is not None:
            return p
    return None


def h1_trade(src, d):
    a, b = price_at(src, "USD_JPY", d, (10, 0)), price_at(src, "USD_JPY", d, (15, 0))
    return None if a is None or b is None else (b - a) / PIP - SPREAD["USD_JPY"]


def h2_trade(src, d):
    a = price_at(src, "USD_JPY", d, (22, 0))
    b = price_at(src, "USD_JPY", d + datetime.timedelta(days=1), (2, 0))
    return None if a is None or b is None else (a - b) / PIP - SPREAD["USD_JPY"]


def month_anchors(src, sym, off, start=FROM, end=TO):
    """毎月最初の営業日 08:00 JST の値段 [(日付, 値段)]。"""
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        d = datetime.date(y, m, 1)
        while off(d):
            d += datetime.timedelta(days=1)
        if start <= d <= end:
            p = price_at(src, sym, d, (8, 0))
            if p is not None:
                out.append((d, p))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def tsmom_trades(anchors, sym, lookback):
    """[(日付, 損益%)]。過去 lookback か月の向きに1か月持つ。"""
    out = []
    for i in range(lookback, len(anchors) - 1):
        d0, p0 = anchors[i]
        past, nxt = anchors[i - lookback][1], anchors[i + 1][1]
        side = 1 if p0 > past else (-1 if p0 < past else 0)
        if side:
            out.append((d0, side * (nxt - p0) / p0 * 100 - SPREAD[sym] * PIP / p0 * 100))
    return out


def stats(rows, key=None):
    """rows=[(日付, 値)] → 平均・(塊で頑健な)95%区間・片側p。key があれば同じ key の取引を1つの塊にする。"""
    n = len(rows)
    if n < 3:
        return {"n": n}
    m = sum(x for _, x in rows) / n
    groups = {}
    for i, (d, x) in enumerate(rows):
        groups.setdefault(key(d) if key else i, []).append(x - m)
    g = len(groups)
    if g < 2:
        return {"n": n}
    se = math.sqrt(sum(sum(v) ** 2 for v in groups.values()) / n ** 2 * g / (g - 1))
    z = m / se if se else 0.0
    return {"n": n, "clusters": g, "avg": round(m, 4), "ci_lo": round(m - 1.96 * se, 4), "ci_hi": round(m + 1.96 * se, 4),
            "p": 0.5 * math.erfc(z / math.sqrt(2)), "winrate": round(sum(1 for _, x in rows if x > 0) / n * 100)}


def evaluate(rows, key=None):
    rows = sorted(rows)
    if len(rows) < 3:
        return {"all": {"n": len(rows)}}
    mid = rows[0][0] + (rows[-1][0] - rows[0][0]) / 2
    by_year = {}
    for d, x in rows:
        by_year.setdefault(str(d.year), []).append(x)
    return {"all": stats(rows, key), "first_half": stats([r for r in rows if r[0] < mid], key),
            "second_half": stats([r for r in rows if r[0] >= mid], key),
            "recent5": stats([r for r in rows if r[0] >= RECENT_FROM], key),
            "by_year": {y: round(sum(v) / len(v), 4) for y, v in sorted(by_year.items())}}


def holm(ps):
    items = sorted((p, k) for k, p in ps.items() if p is not None)
    out, run = {}, 0.0
    for i, (p, k) in enumerate(items):
        run = max(run, min(1.0, (len(items) - i) * p))
        out[k] = run
    return out


def judge(results):
    """results = {H: evaluate(...)} → 事前登録の決まりで判定（変えないこと）。"""
    adj = holm({h: (r.get("all") or {}).get("p") for h, r in results.items()})
    for h, r in results.items():
        r["p_holm"] = None if h not in adj else round(adj[h], 6)
        r["confirmed"] = bool(h in adj and adj[h] < ALPHA
                              and (r.get("first_half") or {}).get("avg", 0) > 0
                              and (r.get("second_half") or {}).get("avg", 0) > 0
                              and (r.get("recent5") or {}).get("avg", 0) > 0)
        if (r.get("all") or {}).get("p") is not None:
            r["all"]["p"] = round(r["all"]["p"], 6)
    return results


def run(src, off, start=FROM, end=TO):
    h1, h2 = [], []
    d = start
    while d <= end:
        if not off(d):
            x = h1_trade(src, d)
            if x is not None:
                h1.append((d, x))
        if d.weekday() < 5:
            x = h2_trade(src, d)
            if x is not None:
                h2.append((d, x))
        d += datetime.timedelta(days=1)
    h3, h4, per = [], [], {}
    for sym in PAIRS:
        an = month_anchors(src, sym, off, start, end)
        a, b = tsmom_trades(an, sym, 12), tsmom_trades(an, sym, 1)
        h3 += a; h4 += b
        per[sym] = {"H3": stats(a), "H4": stats(b)}
    month = lambda d: f"{d.year}-{d.month:02d}"
    res = judge({"H1": evaluate(h1), "H2": evaluate(h2), "H3": evaluate(h3, month), "H4": evaluate(h4, month)})
    res["H3"]["per_pair"] = {s: v["H3"] for s, v in per.items()}
    res["H4"]["per_pair"] = {s: v["H4"] for s, v in per.items()}
    return res


LABEL = {"H1": "東京時間に円安（10:00買い→15:00売り・ドル円）", "H2": "米国時間に円高（22:00売り→翌2:00買い戻し・ドル円）",
         "H3": "時系列モメンタム12か月（円の4通貨・月1回）", "H4": "時系列モメンタム1か月（円の4通貨・月1回）"}


def main():
    import dukascopy as D, gotobi as G
    res = run(D.Source(), G.jp_bank_holiday_fn())
    out = {"hypotheses": res, "labels": LABEL, "period": [FROM.isoformat(), TO.isoformat()],
           "confirmed": [h for h in HYPOTHESES if res[h].get("confirmed")],
           "rule": "事前登録（2026-12-06）: 研究から4つ。Holm法で補正した片側p<0.05・前半後半とも>0・直近5年>0 で勝ち確定",
           "generated_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")}
    path = os.path.join(HERE, "..", "data", "backtest.json")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["anomalies"] = out
    import fx_signal as F
    F.write_json(path, bt)
    unit = {"H1": "pips", "H2": "pips", "H3": "%", "H4": "%"}
    for h in HYPOTHESES:
        r = res[h]; a = r.get("all") or {}
        print(f"[{h}] {LABEL[h]}: {a.get('n')}回 平均{a.get('avg')}{unit[h]} [{a.get('ci_lo')}〜{a.get('ci_hi')}] "
              f"p={a.get('p')} Holm={r.get('p_holm')} 前半{(r.get('first_half') or {}).get('avg')} "
              f"後半{(r.get('second_half') or {}).get('avg')} 直近5年{(r.get('recent5') or {}).get('avg')} → "
              f"{'勝ち確定' if r.get('confirmed') else '確定せず'}")


# ===== H5（事前登録 2026-12-06。H1〜H4の結果を見た後だが、ここで使う9通貨のデータは一度も見ていない） =====
#   H3（12か月モメンタム）は円の4通貨だけでは、確定まであと67年以上かかる。研究ではモメンタムは多くの通貨で
#   まとめて効くとされるので、まだ使っていない9通貨で「まとめた平均がプラス」を1つだけ試す
#   通貨: EUR/USD GBP/USD AUD/USD NZD/USD USD/CAD USD/CHF NZD/JPY CAD/JPY CHF/JPY
#         （H1〜H4で使ったドル円・ユーロ円・ポンド円・豪ドル円は外す）
#   取引・期間・価格の取り方は H3 と同じ（毎月最初の営業日 08:00 JST。12か月前より高ければ買い・安ければ売り。1か月持つ）
#   コスト: 一律 2pips（GMOで扱いの無い通貨もあるため、多めに見る）。スワップは入れない
#   【勝ち確定】仮説は1つなので補正なし: 同じ月の取引を1つの塊にした95%区間の下限>0・前半後半とも>0・直近5年>0
PAIRS5 = ("EUR_USD", "GBP_USD", "AUD_USD", "NZD_USD", "USD_CAD", "USD_CHF", "NZD_JPY", "CAD_JPY", "CHF_JPY")
COST5_PIPS = 2.0


def pip_of(sym):
    return 0.01 if sym.endswith("_JPY") else 0.0001


def month_first_days(off, start=FROM, end=TO):
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        d = datetime.date(y, m, 1)
        while off(d):
            d += datetime.timedelta(days=1)
        if start <= d <= end:
            out.append(d)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def anchor_utc_days(off, pairs=PAIRS5, start=FROM, end=TO):
    """月初の 08:00 JST（＝前の日の 23:00 UTC）の値段に要る、UTCの日付ファイルの一覧。"""
    days = []
    for d in month_first_days(off, start, end):
        u = datetime.datetime(d.year, d.month, d.day, 8, 0, tzinfo=JST).astimezone(datetime.timezone.utc).date()
        days += [(sym, u) for sym in pairs]
    return days


def tsmom5_trades(anchors, sym, lookback=12):
    out = []
    for i in range(lookback, len(anchors) - 1):
        d0, p0 = anchors[i]
        past, nxt = anchors[i - lookback][1], anchors[i + 1][1]
        side = 1 if p0 > past else (-1 if p0 < past else 0)
        if side:
            out.append((d0, side * (nxt - p0) / p0 * 100 - COST5_PIPS * pip_of(sym) / p0 * 100))
    return out


def run5(src, off, start=FROM, end=TO):
    rows, per = [], {}
    for sym in PAIRS5:
        tr = tsmom5_trades(month_anchors(src, sym, off, start, end), sym)
        rows += tr
        per[sym] = stats(tr)
        if per[sym].get("p") is not None:
            per[sym]["p"] = round(per[sym]["p"], 6)
    r = evaluate(rows, lambda d: f"{d.year}-{d.month:02d}")
    r["confirmed"] = bool((r["all"].get("ci_lo") or 0) > 0 and (r.get("first_half") or {}).get("avg", 0) > 0
                          and (r.get("second_half") or {}).get("avg", 0) > 0 and (r.get("recent5") or {}).get("avg", 0) > 0)
    if r["all"].get("p") is not None:
        r["all"]["p"] = round(r["all"]["p"], 6)
    r["per_pair"] = per
    return r


def main5():
    import dukascopy as D, gotobi as G
    off = G.jp_bank_holiday_fn()
    if os.environ.get("H5_STEP") == "fetch":
        ok, fail, left = D.fetch(days=anchor_utc_days(off), workers=2,
                                 budget_min=float(os.environ.get("DUKAS_BUDGET_MIN", "300")))
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a") as f:
                f.write(f"remaining={left + fail}\n")
        print(f"[H5] 取得 ok={ok} fail={fail} 残り={left + fail}")
        return
    r = run5(D.Source(), off)
    r.update({"label": "時系列モメンタム12か月（まだ使っていない9通貨・月1回）", "pairs": list(PAIRS5),
              "rule": "事前登録（2026-12-06）: 9通貨まとめて、同じ月を塊にした95%区間の下限>0・前半後半とも>0・直近5年>0",
              "generated_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")})
    path = os.path.join(HERE, "..", "data", "backtest.json")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["tsmom9"] = r
    import fx_signal as F
    F.write_json(path, bt)
    a = r["all"]
    print(f"[H5] {a.get('n')}回 平均{a.get('avg')}% [{a.get('ci_lo')}〜{a.get('ci_hi')}] 塊{a.get('clusters')} "
          f"前半{(r.get('first_half') or {}).get('avg')} 後半{(r.get('second_half') or {}).get('avg')} "
          f"直近5年{(r.get('recent5') or {}).get('avg')} → {'勝ち確定' if r['confirmed'] else '確定せず'}")
    print("[H5] 通貨別", {k: (v.get("n"), v.get("avg")) for k, v in r["per_pair"].items()})


if __name__ == "__main__":
    main5() if os.environ.get("H5_STEP") else main()
