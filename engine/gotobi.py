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
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")              # 1.0 へ上げる時の案内（版は requirements で固定済み）
        import holidays
    today = datetime.date.today()
    jp = holidays.Japan(years=range(FROM.year, max(TO.year, today.year) + 2))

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


# ===== リスクとロット（事前登録 2026-12-06。結果を見る前にコミット。後から変えない） =====
#   損切りの候補: 30・50・80・120 pips と「損切りなし」。売値(BID)の安値が 入値−損切り幅 に届いたら、その価格で決済
#     （その1分足が最初から下に窓を開けていたら、その足の始値で決済＝実際より不利な側で数える）
#   ロット: 候補ごとに「損切りにかかった時の損 ≦ 資金の5%」に収まる最大の数（1,000通貨単位）。
#     上限は レバレッジ25倍の最大ロット。損切りなしは、23年で一番大きかった負けで5%に収める
#   選び方: 勝ち確定の3条件（23年の95%区間の下限>0・前半後半とも>0・直近5年>0）を満たす候補のうち、
#     1回あたりの期待利益（円）が一番大きいもの
STOPS = (30, 50, 80, 120, None)
RISK_PCT = 5.0
LEVERAGE = 25
LOT_STEP = 1000


def _path(src, d):
    """08:00〜09:55 JST の1分足 [(時刻ms, 始値, 高値, 安値)] と、入値・出値。"""
    a = datetime.datetime(d.year, d.month, d.day, ENTRY[0], ENTRY[1], tzinfo=JST)
    b = datetime.datetime(d.year, d.month, d.day, EXIT[0], EXIT[1], tzinfo=JST)
    lo_ms, hi_ms = int(a.timestamp() * 1000), int(b.timestamp() * 1000)
    rows = []
    for u in sorted({a.astimezone(datetime.timezone.utc).date(), b.astimezone(datetime.timezone.utc).date()}):
        rows.extend(r for r in src.minutes(SYM, u) if lo_ms <= r[0] < hi_ms)
    rows.sort()
    return rows


def trade_with_stop(src, d, stop):
    """(損益pips・コスト後, 途中の最大の逆行pips) を返す。stop=None は損切りなし。"""
    e, x = _price_at(src, d, ENTRY), _price_at(src, d, EXIT)
    if e is None or x is None:
        return None
    mae = 0.0
    for t, o, h, l, *_ in _path(src, d):
        mae = max(mae, (e - l) / PIP)
        if stop is not None and (e - l) / PIP >= stop:
            fill = min(o, e - stop * PIP)            # 窓を開けて下に始まった足は始値で
            return (fill - e) / PIP - SPREAD_PIPS, mae
    return (x - e) / PIP - SPREAD_PIPS, mae


def _streak(xs):
    best = cur = 0
    for x in xs:
        cur = cur + 1 if x <= 0 else 0
        best = max(best, cur)
    return best


def _max_dd(xs):
    peak = run = dd = 0.0
    for x in xs:
        run += x; peak = max(peak, run); dd = max(dd, peak - run)
    return dd


def lot_for(stop_pips, equity, price):
    """損切りにかかっても資金の RISK_PCT% 以内に収まる最大ロット（25倍の上限つき）。"""
    cap = int(equity * LEVERAGE / price // LOT_STEP * LOT_STEP)
    if not stop_pips or stop_pips <= 0:
        return cap
    by_risk = int(equity * RISK_PCT / 100 / (stop_pips * PIP) // LOT_STEP * LOT_STEP)
    return max(0, min(cap, by_risk))


def choose(variants, equity, price):
    """事前登録の決まりで、損切りとロットを選ぶ。"""
    best = None
    for v in variants:
        j = v["judge"]
        risk = v["stop"] if v["stop"] is not None else v["worst_loss"]
        v["units"] = lot_for(risk, equity, price)
        v["yen_per_trade"] = round((j["all"].get("avg_pips") or 0) * v["units"] * PIP, 1)
        v["max_loss_yen"] = round(risk * v["units"] * PIP)
        if j["confirmed"] and v["units"] > 0 and (best is None or v["yen_per_trade"] > best["yen_per_trade"]):
            best = v
    return best


def risk_report(src, off, equity, start=FROM, end=TO):
    days = [d for d in gotobi_days(start, end, off)]
    variants, base, price = [], None, None
    for stop in STOPS:
        rows, maes = [], []
        for d in days:
            r = trade_with_stop(src, d, stop)
            if r is None:
                continue
            rows.append((d, r[0])); maes.append(r[1])
            price = _price_at(src, d, ENTRY) if d == days[-1] or price is None else price
        xs = [x for _, x in rows]
        v = {"stop": stop, "judge": judge(rows), "hits": sum(1 for x in xs if stop and x <= -stop - SPREAD_PIPS + 1e-9),
             "worst_loss": round(-min(xs), 1) if xs else None, "max_losing_streak": _streak(xs),
             "max_drawdown_pips": round(_max_dd(xs), 1)}
        if stop is None:
            base = {"mae_p50": round(sorted(maes)[len(maes) // 2], 1), "mae_p95": round(sorted(maes)[int(len(maes) * .95)], 1),
                    "mae_p99": round(sorted(maes)[int(len(maes) * .99)], 1), "mae_max": round(max(maes), 1),
                    "losscut_pips_at_max_lot": round(0.5 * (price or 150) / (LEVERAGE * PIP)),
                    # 最大ロット（25倍）だと、この幅だけ逆行するとGMOのロスカット（維持率50%）にかかる
                    "losscut_moves_at_max_lot": sum(1 for m in maes if m >= 0.5 * (price or 150) / (LEVERAGE * PIP))}
            worst = sorted(rows, key=lambda r: r[1])[:5]
            base["worst_days"] = [[d.isoformat(), round(x, 1)] for d, x in worst]
        variants.append(v)
    pick = choose(variants, equity, price or 150.0)
    return {"equity": equity, "price": round(price or 0, 3), "variants": variants, "mae": base,
            "pick": None if not pick else {k: pick[k] for k in ("stop", "units", "yen_per_trade", "max_loss_yen")},
            "rule": "事前登録（2026-12-06）: 損切り30/50/80/120/なし。損切り時の損が資金の5%以内の最大ロット（上限25倍）。"
                    "勝ち確定の3条件を満たす中で1回あたり期待利益（円）が最大のもの"}


def main_risk():
    import dukascopy as D
    path = os.path.join(HERE, "..", "data", "backtest.json")
    import fx_signal as F
    with open(F.data_path("account.json"), encoding="utf-8") as f:
        equity = float(json.load(f)["equity"])
    res = risk_report(D.Source(), jp_bank_holiday_fn(), equity)
    res["generated_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["gotobi_risk"] = res
    import fx_signal as F
    F.write_json(path, bt)
    for v in res["variants"]:
        a = v["judge"]["all"]
        print(f"[損切り {v['stop'] or 'なし'}] {a.get('avg_pips')}pips [{a.get('ci_lo')}〜{a.get('ci_hi')}] "
              f"確定={v['judge']['confirmed']} 損切り{v['hits']}回 最悪{v['worst_loss']} 連敗{v['max_losing_streak']} "
              f"最大DD{v['max_drawdown_pips']} → {v['units']}通貨 1回{v['yen_per_trade']}円 最大損{v['max_loss_yen']}円")
    print("[逆行]", res["mae"]); print("[選んだもの]", res["pick"])


# ===== OCO の利確（TP）幅（事前登録 2026-12-06。結果を見る前にコミット。後から変えない） =====
#   勝ちが確定したのは「9:55 に時間で決済」。OCO で TP を置くと別のやり方になるので、改めて確かめる
#   損切り(SL): 30pips（gotobi_risk で決定済み）。TP の候補: 10・15・20・30・50 pips
#   TP: 買った値段（売値+スプレッド）から TP だけ上に売値が届いたら、その価格で決済（上に窓を開けて始まった足は始値で）
#   SL: 今までと同じ（売値の安値が 入値−30pips に届いたら。下に窓なら始値）。同じ1分で両方に届いたら SL が先とみなす
#   どちらにも届かなければ 09:55 に決済
#   選び方: 勝ち確定の3条件を満たす候補のうち、1回あたりの平均（pips）が一番大きいもの。比べる相手は TP なし
OCO_TPS = (10, 15, 20, 30, 50)
OCO_SL = 30


def trade_with_oco(src, d, tp, sl):
    """OCO（TP・SL）＋ 9:55 決済の損益 pips（コスト後）。tp=None は TP なし。"""
    e, x = _price_at(src, d, ENTRY), _price_at(src, d, EXIT)
    if e is None or x is None:
        return None
    for t, o, h, l, *_ in _path(src, d):
        if sl is not None and (e - l) / PIP >= sl:
            return (min(o, e - sl * PIP) - e) / PIP - SPREAD_PIPS
        if tp is not None and h >= e + (SPREAD_PIPS + tp) * PIP:
            return (max(o, e + (SPREAD_PIPS + tp) * PIP) - e) / PIP - SPREAD_PIPS
    return (x - e) / PIP - SPREAD_PIPS


def oco_report(src, off, start=FROM, end=TO):
    days = gotobi_days(start, end, off)
    out = []
    for tp in OCO_TPS + (None,):
        rows, hit_tp = [], 0
        for d in days:
            r = trade_with_oco(src, d, tp, OCO_SL)
            if r is None:
                continue
            rows.append((d, r))
            hit_tp += bool(tp is not None and abs(r - tp) < 1e-6)
        j = judge(rows)
        out.append({"tp": tp, "sl": OCO_SL, "judge": j, "tp_hits": hit_tp})
    cands = [v for v in out if v["tp"] is not None and v["judge"]["confirmed"]]
    pick = max(cands, key=lambda v: v["judge"]["all"]["avg_pips"]) if cands else None
    base = next(v for v in out if v["tp"] is None)
    return {"variants": out, "pick": None if not pick else {
                "tp": pick["tp"], "sl": OCO_SL, "avg_pips": pick["judge"]["all"]["avg_pips"],
                "winrate": pick["judge"]["all"].get("winrate"), "tp_hit_rate": round(pick["tp_hits"] / max(1, pick["judge"]["all"]["n"]) * 100),
                "vs_no_tp": round(pick["judge"]["all"]["avg_pips"] - base["judge"]["all"]["avg_pips"], 3)},
            "rule": "事前登録（2026-12-06）: SL30固定、TP 10/15/20/30/50。勝ち確定の3条件を満たす中で平均pipsが最大のTP"}


def main_oco():
    import dukascopy as D
    res = oco_report(D.Source(), jp_bank_holiday_fn())
    res["generated_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    path = os.path.join(HERE, "..", "data", "backtest.json")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["gotobi_oco"] = res
    import fx_signal as F
    F.write_json(path, bt)
    for v in res["variants"]:
        a = v["judge"]["all"]
        print(f"[OCO TP {v['tp'] or 'なし'} / SL {v['sl']}] {a.get('avg_pips')}pips [{a.get('ci_lo')}〜{a.get('ci_hi')}] "
              f"勝率{a.get('winrate')}% TP到達{v['tp_hits']}回 確定={v['judge']['confirmed']} "
              f"前半{v['judge']['first_half'].get('avg_pips')} 後半{v['judge']['second_half'].get('avg_pips')} 直近5年{v['judge']['recent5'].get('avg_pips')}")
    print("[選んだもの]", res["pick"])


# ===== コストの耐性・五十日だけの上乗せ・円安期を除いた確認・年末年始（事前登録 2026-12-20。結果を見る前にコミット。後から変えない） =====
#   第三者レビュー（Gemini）の指摘への答え。新しい手法を探すのではなく、確定した五十日が本物かを厳しく見直すだけ。1回だけ回す
#   A. コスト耐性: 今のコスト（0.2銭）に、往復ぶんの追加コスト 0.0 / 0.5 / 1.0 / 1.5 / 2.0 銭（＝pips）を1回ごとに足して引く
#      （8:00 前後のスプレッドの広がり・約定の滑り・昔の広いスプレッドの代わり）。
#      対象は 時間決済（8:00→9:55）と、今アプリで使う OCO（TP50 / SL30）の2つ。判定は勝ち確定の3条件のまま
#      損益分岐コスト: 「平均が0になる追加コスト」と「3条件のどれかが崩れる追加コスト」（= 区間の下限・前半・後半・直近5年の最小）
#   B. 五十日だけの上乗せ: 五十日の平均 − 五十日でない営業日の平均（同じ時刻・同じコスト）。95%区間は Welch。
#      上乗せが確定 = 区間の下限 > 0 かつ 前半・後半（時刻の中央で分ける）とも差 > 0
#   C. 円安が強かった 2022-01-01〜2024-12-31 を抜いた残りで、勝ち確定の3条件をもう一度（時間決済）
#   D. 年末年始（外の根拠: 参加者が減りスプレッドが広がる時期）。主の窓 = 12/24〜1/7 の五十日、参考の窓 = 12/30〜1/3
#      年末年始を外すと決める条件: 主の窓の平均 ≦ 0（時間決済）かつ 主の窓を外した残りで勝ち確定の3条件を満たす。
#      満たさなければ今のまま（年末年始も取引する）。最大の逆行（MAE）の95%点・最悪の負けも並べる（判定には使わない）
STRESS_COSTS = (0.0, 0.5, 1.0, 1.5, 2.0)
YEN_BULL = (datetime.date(2022, 1, 1), datetime.date(2024, 12, 31))
STRESS_OCO = (50, 30)


def in_year_end(d, wide=True):
    """年末年始か。wide=True は主の窓（12/24〜1/7）、False は参考の窓（12/30〜1/3）。"""
    lo, hi = ((12, 24), (1, 7)) if wide else ((12, 30), (1, 3))
    md = (d.month, d.day)
    return md >= lo or md <= hi


def _shift(rows, c):
    return [(d, x - c) for d, x in rows]


def break_even(j):
    """勝ち確定の3条件が崩れる追加コストと、平均が0になる追加コスト（コストは1回ごとに一定で引くので引き算で出る）。"""
    a = j.get("all") or {}
    parts = [a.get("ci_lo")] + [(j.get(k) or {}).get("avg_pips") for k in ("first_half", "second_half", "recent5")]
    parts = [p for p in parts if p is not None]
    return {"zero_avg": a.get("avg_pips"), "lose_confirm": round(min(parts), 3) if parts else None}


def premium(g, ctrl):
    """五十日 − 五十日でない営業日（Welch の95%区間・前半後半の差）。"""
    def ms(rows):
        xs = [x for _, x in rows]
        n = len(xs)
        if n < 3:
            return None
        m = sum(xs) / n
        return m, sum((x - m) ** 2 for x in xs) / (n - 1), n

    def diff(a, b):
        A, B = ms(a), ms(b)
        if not A or not B:
            return None
        se = math.sqrt(A[1] / A[2] + B[1] / B[2])
        dm = A[0] - B[0]
        return {"diff": round(dm, 3), "ci_lo": round(dm - 1.96 * se, 3), "ci_hi": round(dm + 1.96 * se, 3), "n_g": A[2], "n_c": B[2]}
    allr = sorted(g + ctrl)
    mid = allr[0][0] + (allr[-1][0] - allr[0][0]) / 2
    a = diff(g, ctrl)
    h1 = diff([r for r in g if r[0] < mid], [r for r in ctrl if r[0] < mid])
    h2 = diff([r for r in g if r[0] >= mid], [r for r in ctrl if r[0] >= mid])
    ok = bool(a and h1 and h2 and a["ci_lo"] > 0 and h1["diff"] > 0 and h2["diff"] > 0)
    return {"confirmed": ok, "all": a, "first_half": h1, "second_half": h2}


def _tail(rows, maes):
    xs = [x for _, x in rows]
    if not xs:
        return {"n": 0}
    m = sorted(maes)
    return {"n": len(xs), "avg_pips": round(sum(xs) / len(xs), 3), "worst": round(min(xs), 1),
            "mae_p95": round(m[min(len(m) - 1, int(len(m) * .95))], 1) if m else None, "max_dd_pips": round(_max_dd(xs), 1)}


def stress_report(src, off, start=FROM, end=TO):
    gd = set(gotobi_days(start, end, off))
    g, ctrl, oco, mae = [], [], [], {}
    d = start
    while d <= end:
        if not off(d):
            x = trade(src, d)
            if x is not None:
                (g if d in gd else ctrl).append((d, x))
                if d in gd:
                    y = trade_with_oco(src, d, *STRESS_OCO)
                    if y is not None:
                        oco.append((d, y))
                    w = trade_with_stop(src, d, None)
                    mae[d] = w[1] if w else 0.0
        d += datetime.timedelta(days=1)
    cost = {}
    for name, rows in (("time", g), ("oco", oco)):
        tab = []
        for c in STRESS_COSTS:
            j = judge(_shift(rows, c))
            tab.append({"extra": c, "confirmed": j["confirmed"], "avg_pips": j["all"].get("avg_pips"),
                        "ci_lo": j["all"].get("ci_lo"), "ci_hi": j["all"].get("ci_hi"),
                        "first_half": j["first_half"].get("avg_pips"), "second_half": j["second_half"].get("avg_pips"),
                        "recent5": j["recent5"].get("avg_pips")})
        cost[name] = {"table": tab, "break_even": break_even(judge(rows))}
    ex = [r for r in g if not (YEN_BULL[0] <= r[0] <= YEN_BULL[1])]
    out = {"cost": cost, "premium": premium(g, ctrl), "ex_yen_bull": judge(ex), "ex_yen_bull_n_removed": len(g) - len(ex)}
    ye = {}
    for key, wide in (("main", True), ("ref", False)):
        inn = [r for r in g if in_year_end(r[0], wide)]
        rest = [r for r in g if not in_year_end(r[0], wide)]
        ye[key] = {"window": "12/24〜1/7" if wide else "12/30〜1/3",
                   "in": _tail(inn, [mae[d] for d, _ in inn]), "rest": _tail(rest, [mae[d] for d, _ in rest]),
                   "rest_judge": judge(rest)}
    m = ye["main"]
    ye["exclude"] = bool(m["in"].get("n") and m["in"]["avg_pips"] <= 0 and m["rest_judge"]["confirmed"])
    out["year_end"] = ye
    out["rule"] = ("事前登録（2026-12-20）: 追加コスト0〜2銭で3条件を再判定。五十日−非五十日をWelchで。"
                   "2022〜2024を抜いて再判定。年末年始(12/24〜1/7)の平均≦0かつ残りで確定なら年末年始を外す")
    return out


def main_stress():
    import dukascopy as D
    res = stress_report(D.Source(), jp_bank_holiday_fn())
    res["generated_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    path = os.path.join(HERE, "..", "data", "backtest.json")
    with open(path, encoding="utf-8") as f:
        bt = json.load(f)
    bt["gotobi_stress"] = res
    import fx_signal as F
    F.write_json(path, bt)
    for k, v in res["cost"].items():
        for t in v["table"]:
            print(f"[コスト {k} +{t['extra']}] {t['avg_pips']} [{t['ci_lo']}〜{t['ci_hi']}] 前{t['first_half']} 後{t['second_half']} 直近{t['recent5']} 確定={t['confirmed']}")
        print(f"[損益分岐 {k}]", v["break_even"])
    print("[上乗せ]", res["premium"])
    e = res["ex_yen_bull"]
    print(f"[2022〜2024を除く] 確定={e['confirmed']} {e['all']} 前{e['first_half'].get('avg_pips')} 後{e['second_half'].get('avg_pips')}")
    for k in ("main", "ref"):
        y = res["year_end"][k]
        print(f"[年末年始 {y['window']}] 中{y['in']} 外{y['rest']} 外で確定={y['rest_judge']['confirmed']}")
    print("[年末年始を外す]", res["year_end"]["exclude"])


if __name__ == "__main__":
    {"risk": main_risk, "oco": main_oco, "stress": main_stress}.get(os.environ.get("GOTOBI_TASK"), main)()
