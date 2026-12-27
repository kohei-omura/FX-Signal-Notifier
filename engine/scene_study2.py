#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「似た場面を探すAI」（scene_study.py）を、まだAIで試していない9つの通貨ペアにそのまま当てる。

【事前登録 2026-12-28。結果を見る前にコミット。後から変えない。1回だけ回す】
  きっかけ: 4つの円ペアでは17年で +0.067R と有望だったが、まぐれの検査(84%)に届かず、直近5年は弱かった。本物の癖なら、別の通貨でも出るはず
  ■ 通貨: 手元の仕組みで取れる9つを全部使う（良さそうな物を選ばない）
     円の組 = NZD/JPY・CAD/JPY・CHF/JPY / ドルの組 = EUR・GBP・AUD・NZD・CAD・CHF の対ドル（USD/CAD と USD/CHF は逆数にして「◯◯/USD」にそろえる）
     「ほかの円ペアの動き」の特徴は、同じ組のほかの通貨の動きで置き換える
  ■ 方法・設定は scene_study.py の scene と1つも変えない（特徴31個・損切りATR×1.8・利確1.8倍・72時間・上位10%・似た500場面・機械学習の設定・1年ずつ前進・6〜8時台を除く）
  ■ 試すのは2通り:
     relearn  = 組ごとに、その組の過去だけで学び直す（同じ手順がほかの通貨でも働くか）
     transfer = 4つの円ペアで学んだAIを、境目ごとそのまま当てる（同じ癖がほかの通貨にもあるか）
  ■ コスト: 下の SPREAD（pips。GMOの公表値の目安より少し広め）。スワップは入れない
  ■ 「再現した」（relearn か transfer のどちらかが全部を満たす）:
     1) 9ペア合わせた17年の平均R > 0 の片側p（週の塊で頑健）を2つで Holm 補正して <0.05、かつ95%区間の下限 > 0
     2) 前半(2010〜2017)・後半(2018〜2026)・直近5年(2022〜2026)の平均がすべてプラス
     3) 1回0.5pipsの滑りを足しても平均がプラス
  ■ 再現した → 裏での記録（これから先の結果で確かめる）へ進む / 再現しない → 4ペアの結果はまぐれの疑いが強いとして、取引には使わない
  ■ データ: デューカスコピーの1時間足（月ごとのファイル）。先に、ドル円で1分足から作った1時間足と同じ値かを確かめ、違えば止める
     【照合の基準の訂正 2026-12-28。検証の結果を見る前】最初の照合は 2005年3月 が合わずに止まった。17か月を調べると、2013年以降は完全に一致、
     2007〜2012年は数%の足が少し違うだけ、2004〜2006年は終値が平均で約1pips違う（先方の元データが違う）。2006年以前は学習だけに使うので、
     基準を「2013年以降の3か月は99.5%以上一致、2004年と2010年は終値の差の平均が2pips以下」に直した。方法・合格の条件は変えていない
     【配信前の月の扱い 2026-12-28。検証の結果を見る前】NZD/JPY は2005年まで、CAD/JPY は2004年9月まで、先方にデータ自体が無い（404）。
     学習だけに使う期間なので、その通貨の配信が始まる前の月だけ飛ばす（円の組の学習は、3つがそろう2006年から始まる）。
     途中の月が抜けている時と、2007年より後に始まる時は、今までどおり止める
"""
import datetime, json, lzma, math, os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np
import dukascopy as D
import scene_study as S

GROUPS = {"yen": ("NZD_JPY", "CAD_JPY", "CHF_JPY"), "usd": ("EUR_USD", "GBP_USD", "AUD_USD", "NZD_USD", "CAD_USD", "CHF_USD")}
INVERT = {"CAD_USD": "USD_CAD", "CHF_USD": "USD_CHF"}
SPREAD = {"NZD_JPY": 1.0, "CAD_JPY": 1.8, "CHF_JPY": 2.0, "EUR_USD": 0.5, "GBP_USD": 1.2, "AUD_USD": 0.8, "NZD_USD": 1.8, "CAD_USD": 1.8, "CHF_USD": 1.8}
MONTHS = [(y, m) for y in range(2003, 2027) for m in range(1, 13) if (2003, 12) <= (y, m) <= (2026, 11)]
DIR = os.environ.get("HOUR_CACHE", os.path.join(HERE, "..", ".dukas", "h1"))


# ---------- 1時間足（月ごと） ----------
def path(sym, y, m):
    return os.path.join(DIR, sym, f"{y}_{m:02d}.bi5")


def available(sym):
    """使える月の一覧。先方に無い月(.none)は、配信が始まる前だけ認める。"""
    have = [os.path.exists(path(sym, y, m)) for y, m in MONTHS]; k = have.index(True) if True in have else len(have)
    if k == len(have) or not all(have[k:]) or MONTHS[k] >= (2007, 1) or not all(os.path.exists(path(sym, y, m) + ".none") for y, m in MONTHS[:k]):
        raise SystemExit(f"{sym}: 1時間足がそろっていない")
    return MONTHS[k:]


def decode(raw, sym, y, m):
    if not raw:
        return []
    d = lzma.decompress(raw); t0 = int(datetime.datetime(y, m, 1, tzinfo=datetime.timezone.utc).timestamp()) * 1000; pt = D.POINT[sym]; out = []
    for k in range(len(d) // D._REC.size):
        t, o, c, lo, hi, v = D._REC.unpack_from(d, k * D._REC.size)
        if v > 0:
            if not (lo <= min(o, c) and hi >= max(o, c)):
                raise ValueError(f"{sym} {y}/{m}: 足の並びが想定と違う")
            out.append((t0 + t * 1000, hi / pt, lo / pt, c / pt))
    return out


def fetch(symbols, budget_min=100):
    """1本ずつ間をあけて取る。429 が来たら言われただけ待つ。戻り値=残り数"""
    import requests, time
    s, gate, end = requests.Session(), D._Gate(gap=0.7), time.monotonic() + budget_min * 60
    jobs = [(x, y, m) for x in symbols for y, m in MONTHS if not (os.path.exists(path(x, y, m)) or os.path.exists(path(x, y, m) + ".none"))]; left = len(jobs); waits = 0
    print("取る数", left, flush=True)
    for n, (x, y, m) in enumerate(jobs):
        for k in range(40):
            if time.monotonic() > end:
                return left
            gate.wait()
            try:
                r = s.get(f"{D.BASE}/{D.ALL_SYMBOLS[x]}/{y}/{m - 1:02d}/BID_candles_hour_1.bi5", timeout=30)
            except requests.RequestException:
                time.sleep(3); continue
            if r.status_code in (429, 503):
                gate.throttled(D._retry_after(r)); waits += 1; continue
            if r.status_code == 404:                                          # 先方に無い月。認めるかどうかは available が決める
                os.makedirs(os.path.dirname(path(x, y, m)), exist_ok=True); open(path(x, y, m) + ".none", "w").close()
                print("先方に無い", x, y, m, flush=True); gate.ok(); left -= 1; break
            if r.status_code != 200:
                print("取れない", x, y, m, r.status_code, flush=True); break
            decode(r.content, x, y, m); os.makedirs(os.path.dirname(path(x, y, m)), exist_ok=True)
            with open(path(x, y, m), "wb") as f:
                f.write(r.content)
            gate.ok(); left -= 1; break
        if n % 200 == 0:
            print(n, "/", len(jobs), "待ち", waits, flush=True)
    return left


def check_source():
    """ドル円で、1分足から作った1時間足と同じか（基準は先頭の説明のとおり）。"""
    src = D.Source()
    for y, m, exact in ((2004, 3, False), (2010, 3, False), (2013, 3, True), (2020, 3, True), (2025, 5, True)):
        with open(path("USD_JPY", y, m), "rb") as f:
            h = {t: v for t, *v in decode(f.read(), "USD_JPY", y, m)}
        g = src._aggregate("USD_JPY", [datetime.date(y, m, d) for d in range(3, 24)], "1hour", lambda t: True); n = len(g)
        same = sum(t in h and all(abs(a - b) < 1e-6 for a, b in zip(v, h[t])) for t, v in g.items())
        gap = float(np.mean([abs(h[t][2] - v[2]) * 100 for t, v in g.items() if t in h] or [99])); miss = sum(t not in h for t in g)
        print(f"[照合] {y}/{m}: {n}本 一致{same} 終値の差{gap:.2f}pips 欠け{miss}")
        if n < 300 or miss > n * 0.01 or (same < n * 0.995 if exact else gap > 2):
            raise SystemExit("1時間足のファイルが、1分足から作った物と合わない")


# ---------- 場面 ----------
def bars_of(name):
    raw = INVERT.get(name, name); rows = []
    for y, m in available(raw):
        with open(path(raw, y, m), "rb") as f:
            rows += decode(f.read(), raw, y, m)
    t, h, l, c = np.array(sorted(set(rows)), float).T
    return (t, 1 / l, 1 / h, 1 / c) if name in INVERT else (t, h, l, c)


def cost_scale(name, c):
    """1pips を、scene_study の単位（0.01）に直す倍率。逆数にした通貨は、値段の2乗も掛かる。"""
    k = 1.0 if name.endswith("_JPY") else 0.01
    return k * c * c if name in INVERT else np.full(len(c), k)


def make(group, bars):
    """scene_study.scenes をそのまま使い、通貨の一覧とコストだけ差し替える。"""
    keep = S.SYMS, S.SPREAD
    try:
        S.SYMS, S.SPREAD = GROUPS[group], {n: SPREAD[n] * cost_scale(n, bars[n][3]) for n in GROUPS[group]}
        z = S.scenes(bars)
    finally:
        S.SYMS, S.SPREAD = keep
    a = S.SLIP * 0.01 / (z[:, 6] * S.SL_ATR); c = a / np.exp(z[:, 7 + S.NAMES.index("atrp")])      # 滑りの列も、その通貨の pips に直す
    for i, n in enumerate(GROUPS[group]):
        k = z[:, 1] == i; z[k, 6] *= cost_scale(n, c[k])
    return z


def trades(q, p, thr):
    """scene_study.scene_year と同じ取り方。"""
    side, best, free, out = p.argmax(1), p.max(1), {}, []
    for i in np.nonzero(best >= thr)[0]:
        t, s, d = q[i, 0], q[i, 1], side[i]
        if t < free.get(s, 0):
            continue
        free[s] = t + q[i, 4 + d] * 3600000; out.append([t, s, 1 - 2 * d, q[i, 2 + d], q[i, 6], best[i]])
    return np.array(out).reshape(-1, 6)


def transfer_year(z4, new, y):
    a, c, e = S.year_ms(y - 2) - S.EMBARGO, S.year_ms(y - 2), S.year_ms(y); t = z4[:, 0]
    tr, ca = t < a, (t >= c) & (t < e - S.EMBARGO); te = [z[(z[:, 0] >= e) & (z[:, 0] < S.year_ms(y + 1))] for z in new]
    p = S.predict(z4[tr, 7:], z4[tr, 2:4], np.concatenate([z4[ca, 7:]] + [q[:, 7:] for q in te])); n = ca.sum()
    thr = max(0.0, np.percentile(p[:n].max(1), 100 - S.TOP["scene"])); out = []
    for g, q in enumerate(te):
        r = trades(q, p[n:n + len(q)], thr); n += len(q); out.append(np.column_stack([r, np.full(len(r), g)]))
    return np.concatenate(out)


def judge(T):
    from entry_study import mean_ci, ols, pval, holm, weeks
    import pro_report as P
    res, ps = {}, {}
    names = [(g, n) for g in GROUPS for n in GROUPS[g]]
    for k, z in T.items():
        y = z[:, 3]; g = weeks(z[:, 0]); yr = np.array([datetime.datetime.fromtimestamp(t / 1000, S.JST).year for t in z[:, 0]]); part = lambda w: mean_ci(y[w], g[w])
        b, s = ols(np.ones((len(y), 1)), y, g); ps[k] = pval(b[0] / s[0]); gi = {x: i for i, x in enumerate(GROUPS)}
        _, r = P.daily([(datetime.datetime.fromtimestamp(t / 1000, S.JST).date(), v) for t, v in z[:, [0, 3]]], datetime.date(2010, 1, 1), datetime.date(2026, 11, 27), 1.0)
        res[k] = {"all": mean_ci(y, g), "p": ps[k], "first": part(yr < 2018), "second": part(yr >= 2018), "recent5": part(yr >= 2022), "slip_avg": round(float((y - z[:, 4]).mean()), 4),
                  "groups": {x: part(z[:, 6] == i) for x, i in gi.items()}, "pairs": {n: part((z[:, 6] == gi[x]) & (z[:, 1] == GROUPS[x].index(n))) for x, n in names},
                  "sides": {"買い": part(z[:, 2] > 0), "売り": part(z[:, 2] < 0)}, "sharpe": round(P.metrics(r)["sharpe"], 3), "psr": round(P.deflated(r, 2)["dsr"], 1),
                  "by_year": {str(v): [int((yr == v).sum()), round(float(y[yr == v].mean()), 3)] for v in np.unique(yr)}}
    adj = holm(ps)
    for k, r in res.items():
        r["p_holm"] = round(adj[k], 5); r["p"] = round(r["p"], 6)
        r["pass"] = bool(adj[k] < 0.05 and (r["all"].get("ci_lo") or -1) > 0 and all((r[x].get("avg_r") or -1) > 0 for x in ("first", "second", "recent5")) and r["slip_avg"] > 0)
    return {"tests": res, "replicated": any(r["pass"] for r in res.values())}


def main(cmd, *a):
    if cmd == "fetch":
        raw = [INVERT.get(n, n) for g in GROUPS.values() for n in g]
        if fetch(["USD_JPY"], 20):
            raise SystemExit("ドル円の1時間足が取れない")
        check_source(); left = fetch(raw)
        print("残り", left)
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"left={left}\n")
    elif cmd == "scenes":
        for g in GROUPS:
            b = {n: bars_of(n) for n in GROUPS[g]}; z = make(g, b)
            for i, n in enumerate(GROUPS[g]):
                first = lambda t: str(datetime.datetime.fromtimestamp(t / 1000, S.JST).date())
                print(n, "足", len(b[n][0]), first(b[n][0][0]), "〜", first(b[n][0][-1]), "場面", int((z[:, 1] == i).sum()), "最初の場面", first(z[z[:, 1] == i, 0][0]))
            np.save(f"new_{g}.npy", z); print(g, "場面", len(z), "コストの中央値(R)", round(float(np.median(z[:, 6]) / S.SLIP), 4), "/pips")
    elif cmd == "year":
        y, new = int(a[1]), [np.load(f"{a[0]}/new_{g}.npy") for g in GROUPS]
        r = [S.scene_year(z, y) for z in new]; np.save(f"r2_relearn_{y}.npy", np.concatenate([np.column_stack([q, np.full(len(q), i)]) for i, q in enumerate(r)]))
        np.save(f"r2_transfer_{y}.npy", transfer_year(np.load(f"{a[0]}/scenes.npy"), new, y)); print(y, [len(q) for q in r])
    elif cmd == "merge":
        import fx_signal as F, backtest as B
        res = judge({k: np.concatenate([np.load(f"{a[0]}/r2_{k}_{y}.npy") for y in S.YEARS]) for k in ("relearn", "transfer")})
        res["generated_at"] = datetime.datetime.now(S.JST).strftime("%Y-%m-%d %H:%M JST")
        with open(B.OUT, encoding="utf-8") as f:
            bt = json.load(f)
        bt["scene_study2"] = res; F.write_json(B.OUT, bt); print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main(*sys.argv[1:])
