#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""五十日でない日の「仲値前ドル買い」を、通知せずに毎朝記録するだけの前向き検証。

23年の過去検証（engine/fix_effects.py の F1）では、事前登録の基準をぎりぎりで満たした
（平均 +0.63pips・0.2銭控除後・Holm補正 p=0.048）。余裕が小さく、実際の朝のスプレッドが
0.2銭より広ければ勝ちは消える。そこで本番の値段（GMOの買値・売値）で毎日の成績を記録して確かめる。

  ルール（過去検証と同じ・変えない）
    日本の銀行営業日のうち五十日でない日、08:00 JST にドル円を買い、09:55 JST に売る
  記録するもの（1日1行）
    real  … 08:00 の足の買値(ASK)始値で買い、09:55 の足の売値(BID)始値で売った pips（実際のスプレッド込み）
    bid   … 売値どうしの差から 0.2銭を引いた pips（過去検証と同じ計算）
    spread_in / spread_out … 08:00 と 09:55 のスプレッド（銭）
  通知はしない。売買もしない。data/fix_forward.json に書くだけ。
"""
import datetime, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

JST = datetime.timezone(datetime.timedelta(hours=9))
SYM, PIP, COST = "USD_JPY", 0.01, 0.2
ENTRY, EXIT = (8, 0), (9, 55)
LOOKBACK_MIN = 5          # その分の足が無ければ5分前までの一番近い足（過去検証と同じ）
BACKFILL_DAYS = 10        # 取り逃した日を拾い直す範囲（GMOの1分足が取れる範囲の内側）
START = datetime.date(2026, 12, 28)   # 記録を始める日（結果を見る前に決めた）
PATH = os.path.join(HERE, "..", "data", "fix_forward.json")
RULE = ("五十日でない日本の営業日、08:00 JST にドル円を買い 09:55 JST に売る（engine/fix_effects.py F1 と同じ）。"
        "real=08:00の買値で買い09:55の売値で売ったpips、bid=売値どうしの差−0.2銭。通知・売買はしない")


def _opens(F, date_str, price_type):
    """GMOの1分足 → {openTime(ms): 始値}。取れなければ {}。"""
    j = F.api_get("/klines", {"symbol": SYM, "priceType": price_type, "interval": "1min", "date": date_str}, quiet=True)
    out = {}
    for k in (j or {}).get("data", []):
        try:
            out[int(k["openTime"])] = float(k["open"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def price_at(opens, d, hm):
    """d 日 hm 時刻（JST）の始値。無ければ5分前までの一番近い足。"""
    t = datetime.datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=JST)
    want = int(t.timestamp() * 1000)
    for k in range(LOOKBACK_MIN + 1):
        p = opens.get(want - k * 60000)
        if p is not None:
            return p
    return None


def record(d, ask, bid):
    """1日ぶんの行。ask/bid は {openTime: 始値}。値段が揃わなければ None。"""
    a_in, b_in = price_at(ask, d, ENTRY), price_at(bid, d, ENTRY)
    a_out, b_out = price_at(ask, d, EXIT), price_at(bid, d, EXIT)
    if None in (a_in, b_in, a_out, b_out):
        return None
    return {"date": d.isoformat(), "ask_in": a_in, "bid_in": b_in, "ask_out": a_out, "bid_out": b_out,
            "real": round((b_out - a_in) / PIP, 2), "bid": round((b_out - b_in) / PIP - COST, 2),
            "spread_in": round((a_in - b_in) / PIP, 2), "spread_out": round((a_out - b_out) / PIP, 2)}


def summarize(rows, key):
    xs = [r[key] for r in rows]
    n = len(xs)
    if n < 2:
        return {"n": n, "avg": round(xs[0], 3) if xs else None}
    m = sum(xs) / n
    se = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1) / n)
    return {"n": n, "avg": round(m, 3), "ci_lo": round(m - 1.96 * se, 3), "ci_hi": round(m + 1.96 * se, 3),
            "winrate": round(sum(1 for x in xs if x > 0) / n * 100), "total": round(sum(xs), 2)}


def target_days(today, off, gotobi, have):
    """記録すべき日（営業日・五十日でない・未記録・START以降・今日の 09:55 を過ぎた日）。"""
    out = []
    for k in range(BACKFILL_DAYS, -1, -1):
        d = today - datetime.timedelta(days=k)
        if d < START or off(d) or d in gotobi or d.isoformat() in have:
            continue
        out.append(d)
    return out


def update(F, now, off, gotobi_fn, state):
    """state を更新して返す。now は JST の現在時刻。"""
    rows = state.get("rows", [])
    have = {r["date"] for r in rows}
    today = now.date()
    cutoff_today = now >= datetime.datetime(today.year, today.month, today.day, 10, 0, tzinfo=JST)
    days = [d for d in target_days(today, off, set(gotobi_fn(today - datetime.timedelta(days=BACKFILL_DAYS), today)), have)
            if d < today or cutoff_today]
    missing = list(state.get("missing", []))
    for d in days:
        ask, bid = {}, {}
        for ds in {d.strftime("%Y%m%d"), (d - datetime.timedelta(days=1)).strftime("%Y%m%d")}:
            ask.update(_opens(F, ds, "ASK")); bid.update(_opens(F, ds, "BID"))
        r = record(d, ask, bid)
        if r:
            rows.append(r)
            missing = [m for m in missing if m != d.isoformat()]
        elif d.isoformat() not in missing:
            missing.append(d.isoformat())
    rows.sort(key=lambda r: r["date"])
    sp = [r["spread_in"] for r in rows]
    return {"rule": RULE, "start": START.isoformat(), "rows": rows, "missing": sorted(missing)[-30:],
            "summary": {"real": summarize(rows, "real"), "bid": summarize(rows, "bid"),
                        "spread_in_avg": round(sum(sp) / len(sp), 3) if sp else None,
                        "backtest_avg": 0.632, "backtest_ci": [0.055, 1.209]},
            "generated_at": now.strftime("%Y-%m-%d %H:%M JST")}


def main():
    import fx_signal as F, gotobi as G
    off = G.jp_bank_holiday_fn()
    state = F.read_json(PATH, {}) or {}
    out = update(F, datetime.datetime.now(JST), off, lambda a, b: G.gotobi_days(a, b, off), state)
    F.write_json(PATH, out)
    s = out["summary"]["real"]
    print(f"記録 {s.get('n')}日 実際の平均 {s.get('avg')}pips / 未取得 {out['missing']}")


if __name__ == "__main__":
    main()
