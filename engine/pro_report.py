#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""運用レポート（report.html）の数字を作る。機関投資家が道具を審査する時に見る3つ:
     1. 成績の証明   専門の成績指標（シャープ・ソルティノ・カルマー・最大下落・VaR/CVaR）
     2. まぐれの検査  たくさん試した中の一番良い物が、偶然良く見えているだけでないか（割引シャープ DSR・過剰最適化の確率 PBO）
     3. 急変への耐性  23年の急変の日の値動き（画面が、今の建玉に当てはめて損を計算する）

【決まり 2026-12-26。結果を見る前にコミット。後から変えない】
  ■ 成績の日次化: 1回の損切り額を資金の一定%（五十日=2%、ほか=1%）にそろえ、建てた日の損益として平日ごとに足す。取引の無い日は0。
     年率は252日。複利で積み上げる。ロットの刻み・証拠金の上限は考えない（資金の大きさで変わるため）
     取引は filter_study.py と同じ物（アプリの今の合図・降り方・公表スプレッド控除後、6〜8時台とデイのNY時間は除く）
     五十日は 8:00買い→OCO(+50/-30)→9:55（gotobi.py と同じ。12/24〜1/7 も含む＝後から決めた除外を成績に使わない）
  ■ 期間: 全戦略とも 2018-11-28〜2026-11-27 の8年（点数の境目を決めるのに使っていない期間）。五十日だけは23年も出す
  ■ 割引シャープ DSR（Bailey & López de Prado 2014）: 試した数 N=200 とする（このアプリで試した指標・条件・幅の数。多めに数えた）。
     運だけで N 個試した時の一番良いシャープの期待値を超えている確率。95%以上を「まぐれでは説明しにくい」とする
     歪み・尖り（正規分布でない分）も直す。23年の五十日も同じ N で割り引く
  ■ 過剰最適化の確率 PBO（Bailey ほか 2017 の CSCV）: 候補＝モード3×通貨4×時間帯（東京9-15・欧州15-21・NY21-6。取引が200件未満の候補は除く）。
     23年を16に分け、半分で一番良かった候補が、残り半分で真ん中より下になる割合（12,870通りすべて）。
     50%以上なら「過去の成績で選んでも当てにならない」
  ■ 急変の日: 4通貨の下げ（円高）の平均が大きい順に6日、上げ（円安）の大きい順に4日。5日以内に重なる日は大きい方だけ。
     それぞれ、前日の終値からの一番不利な値動きと、1分の間の一番大きな飛び（損切りが滑る幅の目安）
  ■ 検算: シャープ・ソルティノ・最大下落は QuantStats でも計算し、ずれたら止める
"""
import datetime, glob, itertools, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
OUT = os.path.join(HERE, "..", "data", "pro_report.json")
D_ = datetime.date
FROM, CHECK, TO = D_(2003, 11, 28), D_(2018, 11, 28), D_(2026, 11, 27)
RISK = {"gotobi": 2.0}
N_TRIALS, BLOCKS, MIN_CAND, YEAR = 200, 16, 200, 252
JST = datetime.timezone(datetime.timedelta(hours=9))
SYMS = ("USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY")
NAME = {"gotobi": "五十日（8:00買い→9:55）", "mtf_a": "上位足フォロー 80点以上", "mtf": "上位足フォロー 全部", "day_ab": "デイ 50点以上",
        "swing": "スイング 全部"}
EVENTS = {"2008-10-24": "リーマン危機", "2008-10-06": "リーマン危機", "2008-11-12": "リーマン危機", "2008-10-13": "リーマン危機の反発",
          "2008-10-28": "リーマン危機の反発", "2008-11-13": "リーマン危機の反発", "2007-08-16": "サブプライム危機", "2010-05-06": "米国株の瞬間暴落",
          "2011-03-18": "G7の協調介入", "2011-03-17": "東日本大震災後の円急騰", "2016-06-24": "英国のEU離脱決定", "2019-01-03": "正月のフラッシュクラッシュ",
          "2022-10-21": "円買い介入", "2022-12-20": "日銀の政策修正", "2024-08-05": "円キャリーの巻き戻し"}


# ---------- 成績 ----------
def weekdays(a, b):
    n = (b - a).days + 1
    return [d for d in (a + datetime.timedelta(days=i) for i in range(n)) if d.weekday() < 5]


def daily(trades, a, b, risk):
    """trades=[(日付, R)] → 平日ごとの損益率。土曜の早朝に建てた物は金曜に入れる。"""
    import numpy as np
    days = weekdays(a, b); at = {d: i for i, d in enumerate(days)}; r = np.zeros(len(days)); n = 0
    for d, x in trades:
        while d.weekday() > 4:
            d -= datetime.timedelta(days=1)
        if d in at:
            r[at[d]] += x * risk / 100; n += 1
    return days, r


def metrics(r):
    import numpy as np
    eq = np.cumprod(1 + r); peak = np.maximum.accumulate(np.maximum(eq, 1.0)); dd = eq / peak - 1
    sd = r.std(ddof=1); down = math.sqrt((np.minimum(r, 0) ** 2).sum() / len(r)); yrs = len(r) / YEAR
    cagr = eq[-1] ** (1 / yrs) - 1 if eq[-1] > 0 else -1.0; mdd = float(dd.min())
    lo5, lo1 = np.percentile(r, 5), np.percentile(r, 1)
    under = longest = 0
    for v in dd:
        under = under + 1 if v < 0 else 0; longest = max(longest, under)
    return {"sharpe": r.mean() / sd * math.sqrt(YEAR) if sd else 0.0, "sortino": r.mean() / down * math.sqrt(YEAR) if down else 0.0,
            "cagr": cagr * 100, "mdd": mdd * 100, "calmar": cagr / -mdd if mdd < 0 else 0.0, "vol": sd * math.sqrt(YEAR) * 100,
            "var95": -lo5 * 100, "var99": -lo1 * 100, "cvar99": -r[r <= lo1].mean() * 100, "under_days": int(longest)}


def crosscheck(days, r, m):
    """QuantStats の答えと比べる。ずれたら止める（黙って違う数字を出さない）。"""
    import pandas as pd
    import quantstats as qs
    s = pd.Series(r, index=pd.to_datetime(days))
    q = {"sharpe": float(qs.stats.sharpe(s, periods=YEAR)), "sortino": float(qs.stats.sortino(s, periods=YEAR)), "mdd": float(qs.stats.max_drawdown(s)) * 100}
    for k, v in q.items():
        if abs(v - m[k]) > 0.02 * max(1.0, abs(v)):
            raise SystemExit(f"QuantStats と合わない: {k} 自前{m[k]:.4f} QuantStats{v:.4f}")
    return qs.__version__


def phi(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def phi_inv(p):
    from statistics import NormalDist
    return NormalDist().inv_cdf(p)


def deflated(r, n=N_TRIALS):
    """割引シャープ（確率）。n 個を運だけで試した時に出る一番良いシャープの期待値を、本当に超えている確率。"""
    import numpy as np
    T = len(r); z = (r - r.mean()) / r.std(); sr = r.mean() / r.std(ddof=1); g3, g4 = float((z ** 3).mean()), float((z ** 4).mean())
    e = 0.5772156649; best = math.sqrt(1 / (T - 1)) * ((1 - e) * phi_inv(1 - 1 / n) + e * phi_inv(1 - 1 / (n * math.e))) if n > 1 else 0.0
    den = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr * sr))
    return {"dsr": phi((sr - best) * math.sqrt(T - 1) / den) * 100, "psr": phi(sr * math.sqrt(T - 1) / den) * 100,
            "luck_sharpe": best * math.sqrt(YEAR), "n": n, "skew": g3, "kurt": g4}


def pbo(M):
    """M = 時間×候補 の損益。CSCV。"""
    import numpy as np
    M = np.asarray(M, dtype=float); k = M.shape[1]
    bl = np.array_split(np.arange(len(M)), BLOCKS)
    s1 = np.stack([M[b].sum(0) for b in bl]); s2 = np.stack([(M[b] ** 2).sum(0) for b in bl]); n = np.array([len(b) for b in bl], float)
    S = lambda w: (lambda m, v: m / np.sqrt(np.maximum(v - m * m, 1e-18)))(w @ s1 / (w @ n)[:, None], w @ s2 / (w @ n)[:, None])
    W = np.zeros((math.comb(BLOCKS, BLOCKS // 2), BLOCKS))
    for i, c in enumerate(itertools.combinations(range(BLOCKS), BLOCKS // 2)):
        W[i, list(c)] = 1
    a, b = S(W), S(1 - W); pick = a.argmax(1); row = np.arange(len(W)); got = b[row, pick]
    rank = (b < got[:, None]).sum(1) + 1; w = rank / (k + 1)
    return {"pbo": float((w <= 0.5).mean() * 100), "loss": float((got < 0).mean() * 100), "candidates": k, "combos": len(W),
            "is_sharpe": float(np.median(a[row, pick])), "oos_sharpe": float(np.median(got))}


def curve(days, r, every=10):
    """曲線（資金を100とした時）を10営業日おきに。最後の日は必ず入れる。"""
    import numpy as np
    eq = np.cumprod(1 + r) * 100; i = sorted(set(range(0, len(r), every)) | {len(r) - 1})
    return [[days[j].isoformat(), round(float(eq[j]), 2)] for j in i]


def monthly(days, r):
    out = {}
    for d, x in zip(days, r):
        y = out.setdefault(str(d.year), [None] * 12); y[d.month - 1] = (1 + (y[d.month - 1] or 0)) * (1 + x) - 1
    return {y: [None if v is None else round(v * 100, 2) for v in m] for y, m in out.items()}


def rnd(o, n=4):
    return {k: rnd(v, n) if isinstance(v, dict) else round(v, n) if isinstance(v, float) else v for k, v in o.items()}


def strategy(key, trades, a, b, check=True):
    import numpy as np
    sys.path.insert(0, HERE)
    from entry_study import mean_ci
    risk = RISK.get(key, 1.0); t = [(d, x) for d, x in trades if a <= d <= b]
    days, r = daily(t, a, b, risk); m = metrics(r)
    ver = crosscheck(days, r, m) if check else None
    x = np.array([v for _, v in t]); wk = np.array([(d - D_(1970, 1, 5)).days // 7 for d, _ in t])
    c = mean_ci(x, wk); lose = -x[x <= 0].sum()
    return rnd(dict(name=NAME[key], risk=risk, start=a.isoformat(), end=b.isoformat(), trades=len(t), pf=float(x[x > 0].sum() / lose) if lose else 0.0,
                    avg_r=c["avg_r"], ci_lo=c["ci_lo"], ci_hi=c["ci_hi"], winrate=c["winrate"], **m, **deflated(r))), ver, days, r


def load_rows(folder, m):
    """filter_study の結果 [(時刻, R, 評価, 通貨番号)]"""
    import numpy as np
    from entry_study import PERIODS
    out = []
    for p in PERIODS:
        for i, s in enumerate(sorted(SYMS)):
            z = np.load(f"{folder}/fs_{m}_{p}_{s}.npz")["rows"]
            out.append(np.column_stack([z[:, 0], z[:, 1], z[:, 2], np.full(len(z), i)]))
    z = np.concatenate(out)
    return z[z[:, 0].argsort()]


def session(h):
    return 0 if 9 <= h < 15 else 1 if 15 <= h < 21 else 2 if (h >= 21 or h < 6) else None


def candidates(R):
    """PBO の候補。週ごとの損益 → (行列, 名前)"""
    import numpy as np
    w0 = (FROM - D_(1970, 1, 5)).days // 7; W = (TO - D_(1970, 1, 5)).days // 7 - w0 + 1; cols, names = [], []
    for m, z in R.items():
        bar = 1.0 if m == "swing" else 0.25
        h = ((z[:, 0] / 3600000 + bar + 9) % 24).astype(int); wk = ((z[:, 0] // 86400000 - 4) // 7).astype(int) - w0
        ses = np.array([-1 if session(x) is None else session(x) for x in h])
        for i, s in enumerate(sorted(SYMS)):
            for q, qn in enumerate(("東京", "欧州", "NY")):
                k = (z[:, 3] == i) & (ses == q) & (wk >= 0) & (wk < W)
                if k.sum() >= MIN_CAND:
                    cols.append(np.bincount(wk[k], z[k, 1], W)); names.append(f"{m} {s} {qn}")
    return np.stack(cols, 1), names


# ---------- 急変の日 ----------
def day_moves(src, sym, a=FROM, b=TO):
    """{日付: [前日の終値からの一番の下げ, 一番の上げ, 1分の一番の下げ, 1分の一番の上げ]}（率）。日の区切りは世界時21時、週末の窓も含む。"""
    out, prev, base, cur = {}, None, None, None
    d = a
    while d <= b + datetime.timedelta(days=1):
        for t, o, h, l, c, *_ in src.minutes(sym, d):
            k = datetime.datetime.fromtimestamp(t / 1000 + 10800, datetime.timezone.utc).date()
            k += datetime.timedelta(days={5: -1, 6: 1}.get(k.weekday(), 0))
            if k != cur:
                cur, base = k, prev
            if base:
                v = out.setdefault(k, [0.0, 0.0, 0.0, 0.0])
                v[0] = min(v[0], l / base - 1); v[1] = max(v[1], h / base - 1)
                v[2] = min(v[2], l / prev - 1); v[3] = max(v[3], h / prev - 1)
            prev = c
        d += datetime.timedelta(days=1)
    return out


def pick_events(M):
    """M={通貨: day_moves} → 円高6日・円安4日"""
    days = sorted(set.intersection(*[set(v) for v in M.values()])); out = []
    for j, n, kind in ((0, 6, "円高"), (1, 4, "円安")):
        got = []
        for d in sorted(days, key=lambda d: -abs(sum(M[s][d][j] for s in M))):
            if all(abs((d - g).days) > 5 for g in got):
                got.append(d)
            if len(got) == n:
                break
        out += [{"date": d.isoformat(), "kind": kind, "name": EVENTS.get(d.isoformat()),
                 "move": {s: round(M[s][d][j] * 100, 3) for s in M}, "jump": {s: round(M[s][d][j + 2] * 100, 3) for s in M}} for d in got]
    return out


def gotobi_trades(src):
    import gotobi as G
    off = G.jp_bank_holiday_fn(); out = []
    for d in G.gotobi_days(FROM, TO, off):
        r = G.trade_with_oco(src, d, 50, 30)
        if r is not None:
            out.append((d, r / 30))
    return out


# ---------- 直近の値動き（VaR 用・毎週更新） ----------
def recent_moves(F, n=500):
    now = datetime.datetime.now(JST); close = {}
    for s in SYMS:
        rows = {}
        for y in range(now.year - 3, now.year + 1):
            rows.update(F.klines_day(s, str(y), "1day") or {})
        close[s] = {datetime.datetime.fromtimestamp(t / 1000, JST).date(): rows[t][2] for t in F.confirmed_bars(rows, "1day")}
    days = sorted(set.intersection(*[set(v) for v in close.values()]))[-n - 1:]
    if len(days) < n // 2:
        raise SystemExit(f"日足が足りない: {len(days)}")
    return {"start": days[1].isoformat(), "end": days[-1].isoformat(), "days": len(days) - 1,
            "moves": {s: [round((close[s][b] / close[s][a] - 1) * 100, 3) for a, b in zip(days, days[1:])] for s in SYMS}}


def save(**new):
    import fx_signal as F
    d = F.read_json(OUT) or {}
    d.update(new); d["updated_at"] = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    F.write_json(OUT, d)


def main(folder):
    import numpy as np
    R = {m: load_rows(folder, m) for m in ("mtf", "day", "swing")}
    at = lambda z, bar: [(datetime.datetime.fromtimestamp(t / 1000 + bar * 60, JST).date(), x) for t, x in z[:, :2]]
    T = {"mtf_a": at(R["mtf"][R["mtf"][:, 2] == 2], 15), "mtf": at(R["mtf"], 15), "day_ab": at(R["day"][R["day"][:, 2] >= 1], 15), "swing": at(R["swing"], 60)}
    with open(f"{folder}/gotobi.json") as f:
        T["gotobi"] = [(D_.fromisoformat(d), x) for d, x in json.load(f)]
    M = {}
    for s in SYMS:
        with open(f"{folder}/moves_{s}.json") as f:
            M[s] = {D_.fromisoformat(k): v for k, v in json.load(f).items()}
    out, ver = {}, None
    for k in NAME:
        out[k], ver, days, r = strategy(k, T[k], CHECK, TO)
        out[k]["curve"] = curve(days, r); out[k]["monthly"] = monthly(days, r)
    out["gotobi_23"], _, days, r = strategy("gotobi", T["gotobi"], FROM, TO)
    out["gotobi_23"].update(curve=curve(days, r, 25), monthly=monthly(days, r), name=NAME["gotobi"] + "・23年")
    X, names = candidates(R)
    save(strategies=out, pbo=rnd(pbo(X)), events=pick_events(M), quantstats=ver, commit=os.environ.get("GITHUB_SHA", "")[:10],
         made_at=datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"))
    print(json.dumps({"s": {k: {a: b for a, b in v.items() if a not in ("curve", "monthly")} for k, v in out.items()}, "pbo": pbo(X), "events": pick_events(M)}, ensure_ascii=False))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["merge"]:
        main(a[1])
    elif a[:1] == ["recent"]:
        import fx_signal as F
        save(recent=recent_moves(F))
    else:
        import dukascopy
        src = dukascopy.Source()
        if a == ["gotobi"]:
            with open("gotobi.json", "w") as f:
                json.dump([(d.isoformat(), x) for d, x in gotobi_trades(src)], f)
        else:
            with open(f"moves_{a[0]}.json", "w") as f:
                json.dump({d.isoformat(): v for d, v in day_moves(src, a[0]).items()}, f)
        print("[OK]", a)
