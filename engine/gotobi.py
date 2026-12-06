#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""五十日（ごとび）の仲値（9:55）に向けたドル買いを、23年ぶんの1分足で確かめる（事前登録つき）。

今のアプリ（チャートの形で判断）とは別の考え方。輸入企業のドル買いが五十日の東京仲値に集まり、
朝のドル円が上がりやすいという、研究で知られた現象（例: Ito & Yamada 2017）。仮説は外から持ってきたもので、
このデータで五十日を調べるのは初めて。

【事前登録 2026-12-06。結果を見る前にコミット。後から変えない】
  五十日: 毎月 5・10・15・20・25日と月末日。土日・日本の祝日・銀行の年末年始（12/31〜1/3）なら、前の営業日へずらす
  取引: その日の 08:00 JST の1分足の始値でドル円を買い、09:55 JST の1分足の始値で売る（仲値の時刻）
        その分に足が無ければ、5分前までの一番近い足を使う。無ければその日は数えない
  コスト: 今のGMOの公表スプレッド（USD/JPY 0.2銭）を1回ぶん引く（データは売値なので、買いの時だけ払う）
  期間: 2003-11-28〜2026-11-27（23年）
  【勝ち確定】次の3つが全部そろった時だけ:
     1) 23年の1回あたり損益（pips・コスト後）の95%区間の下限 > 0
     2) 前半・後半（期間の時刻の中央で分ける）とも平均 > 0
     3) 直近5年（2021-11-29〜）の平均 > 0（今も効いているか）
  比べるもの（判定には使わない）: 五十日でない営業日に同じ時刻で買った場合
"""
import calendar, datetime, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

JST = datetime.timezone(datetime.timedelta(hours=9))
SYM = "USD_JPY"
FROM, TO = datetime.date(2003, 11, 28), datetime.date(2026, 11, 27)
RECENT_FROM = datetime.date(2021, 11, 29)
ENTRY, EXIT = (8, 0), (9, 55)
SPREAD_PIPS = 0.2
PIP = 0.01
LOOKBACK_MIN = 5


def jp_bank_holiday_fn():
    """日本の銀行休業日（土日・祝日・12/31〜1/3）を判定する関数。holidays が無ければ止める（判定が狂うため）。"""
    import holidays
    jp = holidays.Japan(years=range(FROM.year, TO.year + 2))

    def off(d):
        return d.weekday() >= 5 or d in jp or (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)
    return off


def gotobi_days(start, end, off):
    """start〜end の五十日（営業日にずらした後）を返す。"""
    out = set()
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        last = calendar.monthrange(y, m)[1]
        for day in (5, 10, 15, 20, 25, last):
            d = datetime.date(y, m, day)
            while off(d):
                d -= datetime.timedelta(days=1)
            if start <= d <= end:
                out.add(d)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return sorted(out)


def _price_at(src, d, hm):
    """JST の d 日 hm 時刻の1分足の始値（無ければ5分前までの一番近い足）。"""
    t = datetime.datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=JST)
    want = int(t.timestamp() * 1000)
    u = t.astimezone(datetime.timezone.utc).date()
    rows = {r[0]: r[1] for r in src.minutes(SYM, u)}
    for k in range(LOOKBACK_MIN + 1):
        p = rows.get(want - k * 60000)
        if p is not None:
            return p
    return None


def trade(src, d):
    a, b = _price_at(src, d, ENTRY), _price_at(src, d, EXIT)
    if a is None or b is None:
        return None
    return (b - a) / PIP - SPREAD_PIPS


def summary(rows):
    """rows = [(日付, pips)] → 件数・平均・95%区間・勝率・年あたり合計。"""
    n = len(rows)
    if n < 3:
        return {"n": n}
    xs = [x for _, x in rows]
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    se = sd / math.sqrt(n)
    yrs = max((rows[-1][0] - rows[0][0]).days / 365.25, 1e-9)
    return {"n": n, "avg_pips": round(m, 3), "sd": round(sd, 3), "ci_lo": round(m - 1.96 * se, 3),
            "ci_hi": round(m + 1.96 * se, 3), "winrate": round(sum(1 for x in xs if x > 0) / n * 100),
            "pips_per_year": round(sum(xs) / yrs, 1)}


def judge(rows):
    """事前登録の3条件で判定する（数字を見て条件を変えないこと）。"""
    rows = sorted(rows)
    if len(rows) < 3:
        return {"confirmed": False, "all": summary(rows)}
    mid = rows[0][0] + (rows[-1][0] - rows[0][0]) / 2
    a = summary(rows)
    h1 = summary([r for r in rows if r[0] < mid])
    h2 = summary([r for r in rows if r[0] >= mid])
    rc = summary([r for r in rows if r[0] >= RECENT_FROM])
    ok = bool(a.get("ci_lo") is not None and a["ci_lo"] > 0 and h1.get("avg_pips", 0) > 0
              and h2.get("avg_pips", 0) > 0 and rc.get("avg_pips", 0) > 0)
    by_year = {}
    for d, x in rows:
        by_year.setdefault(str(d.year), []).append((d, x))
    return {"confirmed": ok, "all": a, "first_half": h1, "second_half": h2, "recent5": rc,
            "by_year": {y: {"n": len(v), "avg_pips": round(sum(x for _, x in v) / len(v), 2)} for y, v in by_year.items()}}


def run(src, off, start=FROM, end=TO):
    gd = set(gotobi_days(start, end, off))
    g, ctrl, missing = [], [], 0
    d = start
    while d <= end:
        if not off(d):
            x = trade(src, d)
            if x is None:
                missing += d in gd
            elif d in gd:
                g.append((d, x))
            else:
                ctrl.append((d, x))
        d += datetime.timedelta(days=1)
    res = judge(g)
    res["control"] = summary(ctrl)
    res["missing_gotobi_days"] = missing
    res["gotobi_days"] = len(gd)
    return res


def main():
    import dukascopy as D
    src = D.Source()
    res = run(src, jp_bank_holiday_fn())
    res.update({"period": [FROM.isoformat(), TO.isoformat()], "symbol": SYM,
                "rule": "事前登録（2026-12-06）: 五十日の 08:00 JST にドル円を買い 09:55 JST に売る。コスト0.2銭。"
                        "23年の95%区間の下限>0・前半後半とも>0・直近5年も>0 で勝ち確定",
                "generated_at": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")})
    path = os.path.join(HERE, "..", "data", "backtest.json")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["gotobi"] = res
    import fx_signal as F
    F.write_json(path, bt)
    a = res["all"]
    print(f"[OK] 五十日: {'勝ち確定' if res['confirmed'] else '確定せず'} {a.get('n')}回 平均{a.get('avg_pips')}pips "
          f"[{a.get('ci_lo')}〜{a.get('ci_hi')}] 前半{res['first_half'].get('avg_pips')} 後半{res['second_half'].get('avg_pips')} "
          f"直近5年{res['recent5'].get('avg_pips')} / 対照 {res['control'].get('avg_pips')} / 足が無い五十日 {res['missing_gotobi_days']}")


if __name__ == "__main__":
    main()
