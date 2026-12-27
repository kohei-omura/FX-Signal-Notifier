#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""フィキシング（値決め）の前後の値動きを、23年ぶんの1分足で1回だけ確かめる（事前登録つき・五十日は使わない）。

【事前登録 2026-12-27。結果を見る前に書いた。後から変えない】
  根拠の研究: Krohn, Mueller & Whelan (2024, Journal of Finance)「Foreign Exchange Fixings and Returns Around the Clock」
             … ドルは各国のフィキシング（東京9:55・ロンドン16:00など）の前に上がり、後に下がる。
             Ito & Yamada (2017)「Puzzles in the Tokyo fixing in the forex market」… 東京仲値の前のドル高と後の反落。
  F1 五十日でない日の仲値前ドル高: 日本の営業日のうち五十日でない日、8:00 JST にドル円を買い 9:55 JST に売る
     （注: 全体の平均だけは五十日の対照群として一度見ている。前半・後半・直近5年は見ていない）
  F2 五十日でない日の仲値後ドル安: 同じ日に 9:55 JST に売り 12:00 JST に買い戻す
  F3 ロンドン16時の前のドル高: 英国の平日（12/25・12/26・1/1を除く）、ロンドン時間 15:00 に買い 16:00 に売る
  F4 ロンドン16時の後のドル安: 同じ日に、ロンドン時間 16:00 に売り 18:00 に買い戻す
  価格: その分の1分足の始値（無ければ5分前までの一番近い足。無ければ数えない）。データは BID。ドル円のみ（キャッシュ済み）
  コスト: 1回ごとに 0.2銭（GMOの公表スプレッド）。スワップは日をまたがないので無し
  期間: 2003-11-28〜2026-11-27（23年）
  【勝ち確定】4つまとめて Holm 法で補正した片側 p<0.05、かつ前半・後半とも平均>0、かつ直近5年（2021-11-29〜）の平均>0
  参考（判定に使わない）: F3・F4 の月末最終営業日だけの版
"""
import datetime, json, os, sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anomalies as A  # stats / evaluate / holm を同じものにする

JST = datetime.timezone(datetime.timedelta(hours=9))
LON = ZoneInfo("Europe/London")
UTC = datetime.timezone.utc
FROM, TO = datetime.date(2003, 11, 28), datetime.date(2026, 11, 27)
SYM, PIP, COST, LOOKBACK_MIN = "USD_JPY", 0.01, 0.2, 5
HYP = ("F1", "F2", "F3", "F4")
LABEL = {"F1": "五十日でない日の仲値前（8:00買い→9:55売り）", "F2": "五十日でない日の仲値後（9:55売り→12:00買い戻し）",
         "F3": "ロンドン16時の前（15:00買い→16:00売り・ロンドン時間）", "F4": "ロンドン16時の後（16:00売り→18:00買い戻し・ロンドン時間）"}


def price(src, t):
    """時刻 t（aware）の1分足の始値。無ければ5分前までの一番近い足。"""
    want = int(t.timestamp() * 1000)
    rows = {r[0]: r[1] for r in src.minutes(SYM, t.astimezone(UTC).date())}
    for k in range(LOOKBACK_MIN + 1):
        p = rows.get(want - k * 60000)
        if p is not None:
            return p
    return None


def at(d, hm, tz):
    return datetime.datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=tz)


def leg(src, d, a, b, tz, side):
    pa, pb = price(src, at(d, a, tz)), price(src, at(d, b, tz))
    return None if pa is None or pb is None else side * (pb - pa) / PIP - COST


def uk_off(d):
    return d.weekday() >= 5 or (d.month, d.day) in ((12, 25), (12, 26), (1, 1))


def run(src, off, gotobi, start=FROM, end=TO):
    rows = {h: [] for h in HYP}
    ref = {"F3_monthend": [], "F4_monthend": []}
    g = set(gotobi)
    d = start
    while d <= end:
        if not off(d) and d not in g:
            for h, a, b, s in (("F1", (8, 0), (9, 55), 1), ("F2", (9, 55), (12, 0), -1)):
                x = leg(src, d, a, b, JST, s)
                if x is not None:
                    rows[h].append((d, x))
        if not uk_off(d):
            nd = d + datetime.timedelta(days=1)
            while uk_off(nd):
                nd += datetime.timedelta(days=1)
            month_end = nd.month != d.month
            for h, a, b, s in (("F3", (15, 0), (16, 0), 1), ("F4", (16, 0), (18, 0), -1)):
                x = leg(src, d, a, b, LON, s)
                if x is not None:
                    rows[h].append((d, x))
                    if month_end:
                        ref[h + "_monthend"].append((d, x))
        d += datetime.timedelta(days=1)
    res = {h: A.evaluate(rows[h]) for h in HYP}
    adj = A.holm({h: (r.get("all") or {}).get("p") for h, r in res.items()})
    for h, r in res.items():
        r["p_holm"] = None if h not in adj else round(adj[h], 6)
        r["confirmed"] = bool(h in adj and adj[h] < 0.05
                              and (r.get("first_half") or {}).get("avg", 0) > 0
                              and (r.get("second_half") or {}).get("avg", 0) > 0
                              and (r.get("recent5") or {}).get("avg", 0) > 0)
    res["reference"] = {k: A.evaluate(v)["all"] if len(v) >= 3 else {"n": len(v)} for k, v in ref.items()}
    return res


def main():
    import dukascopy as D, gotobi as G
    off = G.jp_bank_holiday_fn()
    res = run(D.Source(), off, G.gotobi_days(FROM, TO, off))
    out = {"hypotheses": res, "labels": LABEL, "period": [FROM.isoformat(), TO.isoformat()],
           "confirmed": [h for h in HYP if res[h].get("confirmed")],
           "rule": "事前登録（2026-12-27）: Holm補正の片側p<0.05・前半後半とも>0・直近5年>0 で勝ち確定（単位 pips・0.2銭控除後）",
           "generated_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")}
    path = os.path.join(HERE, "..", "data", "fix_effects.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    for h in HYP:
        r = res[h]; a = r.get("all") or {}
        print(f"[{h}] {LABEL[h]}: {a.get('n')}回 平均{a.get('avg')}pips [{a.get('ci_lo')}〜{a.get('ci_hi')}] Holm={r.get('p_holm')} "
              f"前半{(r.get('first_half') or {}).get('avg')} 後半{(r.get('second_half') or {}).get('avg')} "
              f"直近5年{(r.get('recent5') or {}).get('avg')} → {'勝ち確定' if r.get('confirmed') else '確定せず'}")


if __name__ == "__main__":
    main()
