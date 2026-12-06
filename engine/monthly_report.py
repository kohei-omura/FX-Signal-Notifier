#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""月次レポート「N月の敗因と(N+1)月の勝ち方」をPDFにする（スキル「FX勝」から使う）。

  python3 engine/monthly_report.py [YYYY-MM] [出力PDF]
    月を省くと、直近の「終わった月」（今日が12月なら11月）。途中の月を見たい時は月を指定する。
    出力を省くと ./FX_{N}月の敗因と{N+1}月の勝ち方.pdf

数字は data/backtest.json だけから作る（自分で数字を書き足さない）。
  - trade_review : 実際に建てた取引を、記録簿の建値・TP/SL幅で1分足になぞって再現した結果
  - hist5        : デューカスコピー5年検証（勝ち/負けの確定判定）
  - data/news_blackout.json : 来月の主な経済指標
前提と限界は最後のページにそのまま書く（再現値であって、手で動かした決済は反映されない）。
"""
import collections, datetime, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
FONTS = ["/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf", "/usr/share/fonts/truetype/ipafont-gothic/ipag.ttf",
         "/usr/share/fonts/ipa-gothic/ipag.ttf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
         "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"]
MODE_JA = {"scalp": "スキャル", "day": "デイ", "swing": "スイング", "mtf": "上位足フォロー", "gotobi": "五十日"}
SYM_JA = {"USD_JPY": "USD/JPY", "EUR_JPY": "EUR/JPY", "GBP_JPY": "GBP/JPY", "AUD_JPY": "AUD/JPY"}
SESSIONS = ["早朝(6-9)", "東京(9-15)", "欧州(15-21)", "NY(21-6)"]
MARK_JA = {"🔴 見送り": "赤（見送り）", "🟡 保留・検討": "黄（保留・検討）", "🟢 エントリーOK": "緑（エントリーOK）"}


def disp(k):
    """PDFのフォントに絵文字は無いので、判定色は文字にして出す。"""
    return MARK_JA.get(k, str(k))
MIN_BUCKET = 8                  # これ未満の件数の欄は「敗因」の候補にしない（偶然の範囲）
MAX_PER_DAY, TILT_LOSSES = 5, 2  # ツール「何をやめるか」と同じ（先に決めた一般的な値。ここで調整しない）
RUN_R = 0.5                     # 「いったん伸びた」の目安（+0.5R）
WEAK_N = 30                     # これ未満は参考扱い


# ───────────────────────────── 集計 ─────────────────────────────
def _agg(ts):
    n = len(ts)
    s = sum(t["r"] for t in ts)
    w = sum(1 for t in ts if t["r"] > 0)
    return {"n": n, "sum": round(s, 2), "wins": w, "wr": round(w / n * 100) if n else 0,
            "avg": round(s / n, 3) if n else 0.0}


def _ci(xs):
    n = len(xs)
    if n < 2:
        return None
    mu = sum(xs) / n
    sd = (sum((x - mu) ** 2 for x in xs) / (n - 1)) ** .5
    return [round(mu - 1.96 * sd / n ** .5, 3), round(mu + 1.96 * sd / n ** .5, 3)]


def _p(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M")


def _by(ts, f):
    d = collections.defaultdict(list)
    for t in ts:
        d[f(t)].append(t)
    return d


def _adx_band(t):
    a = t.get("adx")
    if a is None:
        return None
    return "ADX20未満" if a < 20 else "ADX20-30" if a < 30 else "ADX30-40" if a < 40 else "ADX40以上"


def _rule_filter(ts):
    """1日5件まで・同じ日に2連敗したらその日はやめる。
       ルールを守った世界で数える＝見送った取引は無かったことにする（見送った取引の勝ちで連敗が途切れる、は起きない）。
       判断時点（建てた時刻）で決済済みの取引だけを見る。"""
    out, cnt = [], collections.Counter()
    for t in ts:
        d = t["o"].date()
        closed = sorted((u for u in out if u["o"].date() == d and u["c"] <= t["o"]), key=lambda u: u["c"])
        st = 0
        for u in reversed(closed):
            if u["r"] <= 0:
                st += 1
            else:
                break
        if st < TILT_LOSSES and cnt[d] < MAX_PER_DAY:
            out.append(t)
            cnt[d] += 1
    return out


def compute(bt, month=None, news=None):
    tr = (bt or {}).get("trade_review") or {}
    A = [dict(t) for t in tr.get("trades") or [] if t.get("at") and t.get("r") is not None]
    if not A:
        raise SystemExit("記録簿の取引がありません（data/backtest.json の trade_review が空）")
    for t in A:
        t["o"] = _p(t["at"])
        t["c"] = t["o"] + datetime.timedelta(minutes=int(t.get("mins") or 0))
        t["month"] = t.get("month") or t["at"][:7]
    A.sort(key=lambda t: t["o"])
    month = month or A[-1]["month"]
    y, m = int(month[:4]), int(month[5:7])
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    next_month = f"{ny}-{nm:02d}"
    allm = sorted({t["month"] for t in A})
    months = [x for x in allm if x <= month][-3:]
    T = [t for t in A if t["month"] == month]
    if not T:
        raise SystemExit(f"{month} の取引がありません（記録のある月: {', '.join(allm)}）")
    S = {"month": month, "m": m, "nm": nm, "months": months, "generated": tr.get("generated_at"),
         "assumption": tr.get("assumption"), "all": _agg(T), "ci": _ci([t["r"] for t in T])}
    S["m_agg"] = {x: _agg([t for t in A if t["month"] == x]) for x in months}
    S["m_ci"] = {x: _ci([t["r"] for t in A if t["month"] == x]) for x in months}
    # 累積R（決済時刻順）と月内の振れ
    cum, peak, dd, c = [], 0.0, 0.0, 0.0
    for t in sorted(T, key=lambda t: t["c"]):
        c += t["r"]
        peak = max(peak, c)
        dd = max(dd, peak - c)
        cum.append((t["c"], round(c, 2)))
    st = mx = 0
    for t in sorted(T, key=lambda t: t["c"]):
        st = st + 1 if t["r"] <= 0 else 0
        mx = max(mx, st)
    S["cum"], S["peak"], S["dd"], S["max_streak"] = cum, round(peak, 1), round(dd, 1), mx
    wins = [t["r"] for t in T if t["r"] > 0]
    loss = [t["r"] for t in T if t["r"] <= 0]
    aw, al = (sum(wins) / len(wins) if wins else 0), (abs(sum(loss) / len(loss)) if loss else 1)
    S["breakeven_wr"] = round(100 / (1 + aw / al)) if aw and al else None
    S["thirds"] = [(lab, _agg([t for t in T if lo <= t["o"].day <= hi]))
                   for lab, lo, hi in (("1〜10日", 1, 10), ("11〜20日", 11, 20), ("21日〜", 21, 31))]
    # 切り口別
    dims = [("モード", lambda t: MODE_JA.get(t.get("mode"), t.get("mode"))),
            ("通貨", lambda t: SYM_JA.get(t.get("symbol"), t.get("symbol"))),
            ("売買", lambda t: t.get("side")),
            ("時間帯", lambda t: t.get("hour")),
            ("判定色", lambda t: t.get("conf_mark")),
            ("上位足との向き", lambda t: t.get("mtf_vs_entry")),
            ("ADX", _adx_band)]
    S["dims"] = {}
    cands = []
    for name, f in dims:
        g = _by([t for t in T if f(t) is not None], f)
        S["dims"][name] = {k: _agg(v) for k, v in sorted(g.items(), key=lambda x: str(x[0]))}
        for k, v in g.items():
            a = _agg(v)
            if a["n"] >= MIN_BUCKET and a["sum"] < 0:
                other = {x: _agg([t for t in A if t["month"] == x and f(t) == k]) for x in months}
                cands.append({"dim": name, "key": k, "agg": a, "by_month": other})
    wcands = []
    for name, f in dims:
        g = _by([t for t in T if f(t) is not None], f)
        for k, v in g.items():
            a = _agg(v)
            if a["n"] >= MIN_BUCKET and a["sum"] > 0:
                wcands.append({"dim": name, "key": k, "agg": a})
    wcands.sort(key=lambda c: -c["agg"]["sum"])
    S["winners"], wused = [], set()
    for c_ in wcands:
        if c_["dim"] not in wused:
            S["winners"].append(c_)
            wused.add(c_["dim"])
        if len(S["winners"]) == 3:
            break
    cands.sort(key=lambda c: c["agg"]["sum"])
    pick, used = [], set()
    for c in cands:                         # 同じ切り口から2枚は出さない（同じことの言い換えを避ける）
        if c["dim"] not in used:
            pick.append(c)
            used.add(c["dim"])
        if len(pick) == 3:
            break
    S["causes"] = pick
    # 売買別・判定色別の3か月
    S["tri"] = {}
    for name, f, keys in (("売買", lambda t: t.get("side"), ["売り", "買い"]),
                          ("判定色", lambda t: t.get("conf_mark"), ["🔴 見送り", "🟡 保留・検討", "🟢 エントリーOK"])):
        S["tri"][name] = {k: {x: _agg([t for t in A if t["month"] == x and f(t) == k]) for x in months} for k in keys}
    # 伸びた利益を守れたか
    sl = [t for t in T if t.get("result") == "sl"]
    run = [t for t in sl if (t.get("mfe") or 0) >= RUN_R]
    S["sl"], S["sl_run"] = len(sl), len(run)
    S["alt"] = {x: {"base": round(sum(t["r"] for t in A if t["month"] == x), 1),
                    **{k: round(sum((t.get("alt") or {}).get(k, t["r"]) for t in A if t["month"] == x), 1)
                       for k in ("be05", "be05_trail")}} for x in months}
    # 先に決めた守りルールを当てはめる（調整しない）
    AM = [t for t in A if t["month"] in months]
    K = _rule_filter(AM)
    kept = {id(t) for t in K}
    S["rule"] = {"kept_n": len(K), "cut_n": len(AM) - len(K),
                 "cut_sum": round(sum(t["r"] for t in AM if id(t) not in kept), 1),
                 "cut_wr": (round(sum(1 for t in AM if id(t) not in kept and t["r"] > 0)
                                  / max(1, len(AM) - len(K)) * 100)),
                 "by_month": {x: {"base": round(sum(t["r"] for t in AM if t["month"] == x), 1),
                                  "rule": round(sum(t["r"] for t in K if t["month"] == x), 1),
                                  "rule_be05": round(sum((t.get("alt") or {}).get("be05", t["r"])
                                                         for t in K if t["month"] == x), 1),
                                  "rule_trail": round(sum((t.get("alt") or {}).get("be05_trail", t["r"])
                                                          for t in K if t["month"] == x), 1)} for x in months},
                 "ci_trail": _ci([(t.get("alt") or {}).get("be05_trail", t["r"]) for t in K])}
    # 重ね持ちは原因だったか（同じ通貨・同じ向きの2本目以降）
    opn, over = collections.defaultdict(list), []
    for t in AM:
        k = (t.get("symbol"), t.get("side"))
        opn[k] = [c for c in opn[k] if c > t["o"]]
        if opn[k]:
            over.append(t)
        else:
            opn[k].append(t["c"])
    S["overlap"] = {"all": _agg(over), "month": _agg([t for t in over if t["month"] == month])}
    S["news_near"] = _agg([t for t in T if t.get("news_near")])
    # 5年検証
    h5 = (bt or {}).get("hist5") or {}
    S["hist5"] = {}
    cells = {"good": 0, "bad": 0, "und": 0}
    for mo in ("mtf", "swing", "day", "scalp"):
        r = h5.get(mo) or {}
        adv = r.get("advice") or {}
        a = adv.get("all") or {}
        if a.get("n"):
            S["hist5"][mo] = {"n": a["n"], "avg": a.get("avg_r"), "lo": a.get("ci_lo"), "hi": a.get("ci_hi"),
                              "wr": a.get("winrate"), "h1": (adv.get("first_half") or {}).get("avg_r"),
                              "h2": (adv.get("second_half") or {}).get("avg_r"), "verdict": adv.get("verdict"),
                              "from": adv.get("from"), "to": adv.get("to")}
        for sym, d in (r.get("symbols") or {}).items():
            v = ((d or {}).get("advice") or {}).get("verdict")
            if v in cells:
                cells[v] += 1
    S["hist5_cells"] = cells
    hs = {"good": 0, "bad": 0, "und": 0, "n": 0, "mirage": []}
    for mo in ("mtf", "swing", "day", "scalp"):
        for ses, v in (((h5.get(mo) or {}).get("advice") or {}).get("by_session") or {}).items():
            if not v or not v.get("n"):
                continue
            ex = v.get("ex_roll") if (v.get("ex_roll") or {}).get("n") else None
            verdict = (ex or v).get("verdict") or "und"
            hs[verdict if verdict in ("good", "bad") else "und"] += 1
            hs["n"] += 1
            if ex and v.get("verdict") == "good" and verdict != "good":
                hs["mirage"].append((mo, v.get("avg_r"), ex.get("avg_r")))
    S["hist5_sess"] = hs if hs["n"] else None
    # 来月の主な経済指標
    ev = []
    for e in ((news or {}).get("events") or []):
        try:
            t = _p(e["time"])
        except Exception:
            continue
        if f"{t.year}-{t.month:02d}" == next_month:
            ev.append((t, e.get("country"), e.get("title")))
    S["events"] = sorted(ev)
    S["events_gen"] = (news or {}).get("generated_at")
    return S


# ───────────────────────────── 描画 ─────────────────────────────
def _font():
    for f in FONTS:
        if os.path.exists(f):
            return f
    raise SystemExit("日本語フォントが見つかりません（IPAゴシック: fonts-ipafont-gothic を入れてください）")


def fmt(v, d=1):
    return f"{v:+.{d}f}"


def render(S, out):
    from reportlab.lib.colors import Color, HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph

    pdfmetrics.registerFont(TTFont("JP", _font()))
    pdfmetrics.registerFontFamily("JP", normal="JP", bold="JP", italic="JP", boldItalic="JP")
    W, H = A4
    M = 36
    BG, CARD, CARD2, LINE = HexColor("#0a0c10"), HexColor("#11151c"), HexColor("#161b24"), HexColor("#262e3b")
    INK, MUT, GOLD, UP, DOWN = HexColor("#e9edf3"), HexColor("#8893a4"), HexColor("#cda86a"), HexColor("#4ade9b"), HexColor("#ff7a8a")
    m, nm = S["m"], S["nm"]
    TOTAL = 6
    c = canvas.Canvas(out, pagesize=A4)
    c.setTitle(f"{m}月の敗因と{nm}月の勝ち方")
    c.setAuthor("FX Navigator")
    c.setSubject(f"{S['month']} の取引分析と{nm}月の運用方針")

    def st(size=10, color=INK, lead=None):
        return ParagraphStyle("x", fontName="JP", fontSize=size, leading=lead or size * 1.65, textColor=color, wordWrap="CJK")

    def para(x, y_top, w, text, style):
        p = Paragraph(text, style)
        _, h = p.wrap(w, 10000)
        p.drawOn(c, x, y_top - h)
        return h

    def bold(x, y, text, size, color=INK, right=False):
        c.setFont("JP", size)
        c.setFillColor(color)
        f = c.drawRightString if right else c.drawString
        f(x, y, text)
        f(x + .35, y, text)

    def page_bg(n, title):
        c.setFillColor(BG)
        c.rect(0, 0, W, H, fill=1, stroke=0)
        c.setFillColor(GOLD)
        c.rect(0, H - 4, W, 4, fill=1, stroke=0)
        c.setFont("JP", 8)
        c.setFillColor(GOLD)
        c.drawString(M, H - 24, "FX  NAVIGATOR")
        c.setFillColor(MUT)
        c.drawRightString(W - M, H - 24, title)
        c.setStrokeColor(LINE)
        c.setLineWidth(.6)
        c.line(M, H - 32, W - M, H - 32)
        c.setFont("JP", 7.5)
        c.drawString(M, 20, "取引の数字は、記録簿の建値・TP/SL幅を1分足でなぞった再現値。過去の成績は将来を保証しません。")
        c.drawRightString(W - M, 20, f"{n} / {TOTAL}")

    def card(x, y, w, h, fill=CARD, border=LINE, r=10):
        c.setFillColor(fill)
        c.setStrokeColor(border)
        c.setLineWidth(.7)
        c.roundRect(x, y, w, h, r, fill=1, stroke=1)

    def heading(x, y, text, size=15):
        c.setFillColor(GOLD)
        c.rect(x, y - 3, 3, size + 2, fill=1, stroke=0)
        bold(x + 10, y, text, size)

    def kpi(x, y, w, h, label, value, sub, color):
        card(x, y, w, h, CARD2)
        c.setFont("JP", 8.5)
        c.setFillColor(MUT)
        c.drawString(x + 12, y + h - 18, label)
        bold(x + 12, y + h - 50, value, 25, color)
        c.setFont("JP", 8)
        c.setFillColor(MUT)
        c.drawString(x + 12, y + 11, sub)

    col = lambda v: UP if v >= 0 else DOWN
    A = S["all"]
    mA = S["m_agg"]
    prev = [x for x in S["months"] if x != S["month"]]
    mlab = lambda x: f"{int(x[5:7])}月"

    # ── 1 表紙と結論 ──
    page_bg(1, f"{S['month'][:4]}年{m}月 総括")
    c.setFont("JP", 9)
    c.setFillColor(GOLD)
    c.drawString(M, H - 78, f"{m}月 REVIEW  /  {nm}月 PLAN")
    for dx in (0, .5):
        c.setFont("JP", 34)
        c.setFillColor(INK)
        c.drawString(M + dx, H - 122, f"{m}月の敗因と")
        c.drawString(M + dx, H - 166, f"{nm}月の勝ち方")
    c.setFillColor(GOLD)
    c.rect(M, H - 182, 54, 3, fill=1, stroke=0)
    ptxt = "、".join(f"{mlab(x)}{fmt(mA[x]['sum'])}R" for x in prev)
    para(M, H - 196, W - 2 * M - 40,
         f"アプリに登録した取引のうち{m}月の{A['n']}件を、実際の値動きで再現して調べました。{ptxt}と並べて、"
         f"何で負け、{nm}月に何を守れば勝ちに近づくかをまとめています。", st(10.5, MUT))
    ky, kw = H - 330, (W - 2 * M - 24) / 3
    be = f"（損益分岐{S['breakeven_wr']}%）" if S["breakeven_wr"] else ""
    kpi(M, ky, kw, 92, f"{m}月の取引", f"{A['n']} 件", f"勝率{A['wr']}%{be}", GOLD)
    kpi(M + kw + 12, ky, kw, 92, "合計の損益", f"{fmt(A['sum'])} R", f"1回平均 {fmt(A['avg'], 3)}R", col(A["sum"]))
    kpi(M + 2 * (kw + 12), ky, kw, 92, "月内の最大の戻し", f"-{S['dd']:.1f} R",
        f"最高 {fmt(S['peak'])}R → 月末 {fmt(A['sum'])}R", DOWN)

    items = []
    t3 = S["thirds"]
    items.append((f"{m}月は{fmt(A['sum'])}R。ほぼ横ばいだが、中身は大きく振れた。" if abs(A["sum"]) < 3 else
                  f"{m}月は{fmt(A['sum'])}R。",
                  f"{t3[0][0]}{fmt(t3[0][1]['sum'])}R → {t3[1][0]}{fmt(t3[1][1]['sum'])}R → {t3[2][0]}{fmt(t3[2][1]['sum'])}R。"
                  f"最高{fmt(S['peak'])}Rまで伸ばした後に{S['dd']:.1f}R戻し、最長{S['max_streak']}連敗もあった。"))
    if S["causes"]:
        k = S["causes"][0]
        a = k["agg"]
        items.append((f"負けの最大要因は「{disp(k['key'])}」。", f"{k['dim']}が{disp(k['key'])}の{a['n']}件で{fmt(a['sum'])}R、勝率{a['wr']}%。"
                      + ("件数が少なく偶然の範囲。" if a["n"] < WEAK_N else "")))
    if S["sl"]:
        b, e = S["alt"][S["month"]]["base"], S["alt"][S["month"]]["be05"]
        items.append(("伸びた利益を守れず、損切りまで戻っていた。",
                      f"損切り{S['sl']}件のうち{S['sl_run']}件が、いったん+0.5R以上伸びてから戻った。"
                      f"+0.5Rで建値に動かしていれば {fmt(b)}R → {fmt(e)}R。"))
    mk = S["tri"].get("判定色", {}).get("🔴 見送り")
    if mk and all(mk[x]["n"] for x in S["months"]):
        vals = [mk[x]["sum"] for x in S["months"]]
        flip = min(vals) < 0 < max(vals)
        items.append(("判定の色は、当てにならなかった。",
                      "赤（見送り）で入った取引は " + "→".join(f"{mlab(x)}{fmt(mk[x]['sum'])}R" for x in S["months"])
                      + ("。毎月向きが変わる。色で入る・入らないを決めない。" if flip else "。")))
    y = ky - 34
    heading(M, y, "結論", 15)
    y -= 16
    for i, (h1, h2) in enumerate(items, 1):
        card(M, y - 64, W - 2 * M, 60)
        c.setFillColor(GOLD)
        c.circle(M + 24, y - 34, 12, fill=1, stroke=0)
        c.setFillColor(BG)
        c.setFont("JP", 12)
        c.drawCentredString(M + 24, y - 38.5, str(i))
        bold(M + 48, y - 24, h1, 10.5)
        para(M + 48, y - 31, W - 2 * M - 62, h2, st(9, MUT, 13.2))
        y -= 72
    y -= 6
    card(M, y - 78, W - 2 * M, 74, HexColor("#1a1710"), HexColor("#4a3d1f"))
    c.setFillColor(GOLD)
    c.setFont("JP", 9)
    c.drawString(M + 14, y - 20, f"{nm}月の方針を一言で")
    H5 = S["hist5"]
    lose = [MODE_JA[k] for k in ("scalp", "day") if H5.get(k, {}).get("verdict") == "bad"]
    para(M + 14, y - 28, W - 2 * M - 28,
         "勝ちが確定した手法はまだ無い。だから<font color='#cda86a'>選ぶより守る</font>。"
         + (f"{'・'.join(lose)}は負けが確定しているので入らない。" if lose else "")
         + "入ったら<font color='#cda86a'>伸びた分を建値で守り</font>、1日の回数と連敗でブレーキをかける。",
         st(11, INK, 17))
    c.showPage()

    # ── 2 月の値動きと敗因 ──
    page_bg(2, f"{m}月の敗因")
    heading(M, H - 66, f"{m}月は何が起きたか", 18)
    gx, gy, gw, gh = M, H - 350, W - 2 * M, 240
    card(gx, gy, gw, gh + 30)
    c.setFont("JP", 9.5)
    c.setFillColor(INK)
    c.drawString(gx + 14, gy + gh + 10, f"累積の損益（R）  {m}月1日 → 月末（決済した時刻順）")
    cum = S["cum"]
    y0m, ny0 = int(S["month"][:4]), int(S["month"][5:7])
    t0 = datetime.datetime(y0m, ny0, 1)
    t1 = datetime.datetime(y0m + (ny0 == 12), 1 if ny0 == 12 else ny0 + 1, 1)
    vals = [v for _, v in cum] + [0]
    lo, hi = min(vals) - 2, max(vals) + 2
    px0, px1, py0, py1 = gx + 40, gx + gw - 16, gy + 24, gy + gh - 18
    X = lambda t: px0 + (px1 - px0) * (t - t0).total_seconds() / (t1 - t0).total_seconds()
    Y = lambda v: py0 + (py1 - py0) * (v - lo) / (hi - lo)
    c.setStrokeColor(LINE)
    c.setLineWidth(.4)
    step = 5 if hi - lo > 14 else 2
    g = int(lo // step) * step
    while g <= hi:
        if lo <= g <= hi:
            c.line(px0, Y(g), px1, Y(g))
            c.setFont("JP", 7)
            c.setFillColor(MUT)
            c.drawRightString(px0 - 5, Y(g) - 2.5, f"{g:+d}")
        g += step
    for (lab, ag), d0, d1 in zip(S["thirds"], (1, 11, 21), (11, 21, 32)):
        a0 = max(t0, datetime.datetime(y0m, ny0, d0))
        try:
            a1 = datetime.datetime(y0m, ny0, d1) if d1 < 32 else t1
        except ValueError:
            a1 = t1
        c.setFillColor(Color(1, 1, 1, alpha=.025 if d0 == 11 else 0))
        c.rect(X(a0), py0, X(a1) - X(a0), py1 - py0, fill=1, stroke=0)
        c.setFont("JP", 8)
        c.setFillColor(col(ag["sum"]))
        c.drawCentredString((X(a0) + X(a1)) / 2, py1 + 4, f"{lab}  {fmt(ag['sum'])}R")
        c.setStrokeColor(LINE)
        c.line(X(a0), py0, X(a0), py1)
        c.setFont("JP", 7)
        c.setFillColor(MUT)
        c.drawString(X(a0) + 3, py0 - 11, f"{a0.day}日")
    c.setStrokeColor(MUT)
    c.setLineWidth(.8)
    c.setDash(2, 2)
    c.line(px0, Y(0), px1, Y(0))
    c.setDash()
    pts = [(X(t), Y(v)) for t, v in cum]
    p = c.beginPath()
    p.moveTo(pts[0][0], Y(0))
    for x_, y_ in pts:
        p.lineTo(x_, y_)
    p.lineTo(pts[-1][0], Y(0))
    p.close()
    c.setFillColor(Color(.8, .66, .42, alpha=.10))
    c.drawPath(p, fill=1, stroke=0)
    c.setStrokeColor(GOLD)
    c.setLineWidth(1.8)
    pp = c.beginPath()
    pp.moveTo(*pts[0])
    for x_, y_ in pts[1:]:
        pp.lineTo(x_, y_)
    c.drawPath(pp, fill=0, stroke=1)
    pk = max(range(len(cum)), key=lambda i: cum[i][1])
    c.setFillColor(UP)
    c.circle(pts[pk][0], pts[pk][1], 3.2, fill=1, stroke=0)
    c.setFont("JP", 8)
    c.drawString(pts[pk][0] - 40, pts[pk][1] + 8, f"最高 {fmt(cum[pk][1])}R ({cum[pk][0].month}/{cum[pk][0].day})")
    c.setFillColor(col(cum[-1][1]))
    c.circle(pts[-1][0], pts[-1][1], 3.2, fill=1, stroke=0)
    c.drawRightString(px1, pts[-1][1] - 13, f"月末 {fmt(cum[-1][1])}R")

    cards = []
    for k in S["causes"]:
        a = k["agg"]
        hist = " / ".join(f"{mlab(x)} {fmt(k['by_month'][x]['sum'])}R" for x in S["months"] if k["by_month"][x]["n"])
        body = (f"{a['n']}件で勝率{a['wr']}%（損益分岐{S['breakeven_wr']}%）。" if S["breakeven_wr"] else f"{a['n']}件で勝率{a['wr']}%。")
        body += f"同じ条件の月ごとの結果は {hist}。"
        body += ("件数が少ないので、これだけで決めつけない。" if a["n"] < WEAK_N else
                 "勝っている月もあり、その月の相場の偏りの可能性が高い。" if any(v["sum"] > 0 for v in k["by_month"].values()) else
                 "3か月とも負けている条件。")
        cards.append((f"{k['dim']}: {disp(k['key'])}", f"{a['n']}件 / {fmt(a['sum'])}R", body, DOWN))
    if S["sl"]:
        b, e, tr_ = (S["alt"][S["month"]][z] for z in ("base", "be05", "be05_trail"))
        cards.append(("伸びた利益を守れない", f"損切り{S['sl']}件のうち{S['sl_run']}件",
                      f"いったん+0.5R以上伸びてから、損切りまで戻っている。同じ取引で+0.5Rに届いたら損切りを建値へ動かすと、"
                      f"{m}月は {fmt(b)}R → {fmt(e)}R（通知の降り方なら {fmt(tr_)}R）。", GOLD))
    cy = gy - 14
    cw, chh = (W - 2 * M - 12) / 2, 138
    for i, (t, big, body, cl) in enumerate(cards[:4]):
        x = M + (i % 2) * (cw + 12)
        yy = cy - (i // 2) * (chh + 12) - chh
        card(x, yy, cw, chh)
        c.setFillColor(cl)
        c.rect(x, yy + 14, 3, chh - 28, fill=1, stroke=0)
        bold(x + 16, yy + chh - 22, f"原因{i + 1}  {t}", 10.5)
        c.setFont("JP", 13)
        c.setFillColor(cl)
        c.drawString(x + 16, yy + chh - 46, big)
        para(x + 16, yy + chh - 58, cw - 30, body, st(9.2, MUT, 14.4))
    wy = cy - 2 * (chh + 12) - 4
    card(M, wy - 92, W - 2 * M, 92, CARD2)
    c.setFillColor(UP)
    c.rect(M, wy - 80, 3, 68, fill=1, stroke=0)
    bold(M + 16, wy - 22, f"{m}月に勝てた所（ただし、来月も続く保証はない）", 10.5)
    wins_ = S["winners"]
    if wins_:
        cwid3 = (W - 2 * M - 32) / len(wins_)
        for i, k in enumerate(wins_):
            a = k["agg"]
            x = M + 16 + i * cwid3
            c.setFont("JP", 8.5)
            c.setFillColor(MUT)
            c.drawString(x, wy - 42, f"{k['dim']}: {disp(k['key'])}")
            bold(x, wy - 62, f"{fmt(a['sum'])}R", 15, UP)
            c.setFont("JP", 8)
            c.setFillColor(MUT)
            c.drawString(x, wy - 78, f"{a['n']}件・勝率{a['wr']}%")
    c.showPage()

    # ── 3 内訳 ──
    page_bg(3, f"{m}月の内訳と3か月の比較")
    heading(M, H - 66, "どこで勝ち、どこで負けたか", 18)
    para(M, H - 80, W - 2 * M,
         f"{m}月の{A['n']}件を切り口別に並べました。棒の長さは全パネル共通です。件数が少ない欄は偶然の範囲です。", st(9.5, MUT, 15))
    LAB_W, VAL_ROOM = 92, 40
    hw = (W - 2 * M - 12) / 2

    def rows_of(dim, order=None):
        d = S["dims"].get(dim, {})
        ks = order or sorted(d, key=lambda k: -d[k]["sum"])
        return [(disp(k), d[k]["sum"], f"{d[k]['n']}件・勝率{d[k]['wr']}%") for k in ks if k in d]

    panels = [("モード別", rows_of("モード")), ("通貨別", rows_of("通貨")),
              ("売買別", rows_of("売買")), ("判定色別", rows_of("判定色"))]
    allv = [v for _, rs in panels for _, v, _ in rs]
    neg, pos = max([0] + [-v for v in allv]), max([0] + [v for v in allv])
    unit = (hw - 28 - LAB_W - VAL_ROOM * 2) / max(neg + pos, 1)

    def hbars(x, y, title, rows, rows_n=None):
        bh, gap = 17, 15
        hgt = max(rows_n or len(rows), 1) * (bh + gap) + 50
        card(x, y - hgt, hw, hgt)
        c.setFont("JP", 9.5)
        c.setFillColor(INK)
        c.drawString(x + 14, y - 22, title)
        cx0 = x + 14 + LAB_W + VAL_ROOM + neg * unit
        yy = y - 42
        c.setStrokeColor(LINE)
        c.setLineWidth(.6)
        c.line(cx0, yy + 8, cx0, yy - len(rows) * (bh + gap) + gap + 4)
        for lab, v, note in rows:
            c.setFont("JP", 8.8)
            c.setFillColor(INK)
            c.drawString(x + 14, yy - bh + 8, lab[:10])
            c.setFont("JP", 7.4)
            c.setFillColor(MUT)
            c.drawString(x + 14, yy - bh - 2, note)
            L = abs(v) * unit
            c.setFillColor(col(v))
            c.roundRect(cx0 if v >= 0 else cx0 - L, yy - bh + 2, max(L, 1.6), bh, 2.5, fill=1, stroke=0)
            c.setFont("JP", 8.8)
            if v >= 0:
                c.drawString(cx0 + L + 4, yy - bh + 7, f"{v:+.1f}R")
            else:
                c.drawRightString(cx0 - L - 4, yy - bh + 7, f"{v:+.1f}R")
            yy -= bh + gap
        return hgt

    ya = H - 118
    n1 = max(len(panels[0][1]), len(panels[1][1]))
    h1 = max(hbars(M, ya, *panels[0], rows_n=n1), hbars(M + hw + 12, ya, *panels[1], rows_n=n1))
    yb = ya - h1 - 14
    n2 = max(len(panels[2][1]), len(panels[3][1]))
    h2 = max(hbars(M, yb, *panels[2], rows_n=n2), hbars(M + hw + 12, yb, *panels[3], rows_n=n2))

    # 3か月の比較（色付きの表）
    yt = yb - h2 - 22
    heading(M, yt, "3か月ならべると、毎月ちがう", 13)
    yt -= 12
    lab_w = 128
    cwid = (W - 2 * M - lab_w) / max(len(S["months"]), 1)
    rows = [("売り", "売買", "売り"), ("買い", "売買", "買い"),
            ("判定 赤（見送り）", "判定色", "🔴 見送り"), ("判定 黄（保留）", "判定色", "🟡 保留・検討"),
            ("判定 緑（OK）", "判定色", "🟢 エントリーOK")]
    c.setFont("JP", 8.5)
    c.setFillColor(MUT)
    for j, x_ in enumerate(S["months"]):
        c.drawCentredString(M + lab_w + cwid * (j + .5), yt - 10, mlab(x_))
    yy = yt - 18
    for lab, dim, key in rows:
        rec = S["tri"][dim].get(key, {})
        c.setFont("JP", 9)
        c.setFillColor(INK)
        c.drawString(M + 6, yy - 14, lab)
        for j, x_ in enumerate(S["months"]):
            a = rec.get(x_) or {"n": 0, "sum": 0}
            cx = M + lab_w + cwid * j
            if a["n"]:
                c.setFillColor(Color(.29, .87, .61, alpha=.16) if a["sum"] >= 0 else Color(1, .48, .54, alpha=.16))
                c.roundRect(cx + 3, yy - 20, cwid - 6, 22, 5, fill=1, stroke=0)
                c.setFillColor(col(a["sum"]))
                c.setFont("JP", 9.5)
                c.drawCentredString(cx + cwid / 2, yy - 13, f"{fmt(a['sum'])}R")
                c.setFont("JP", 7)
                c.setFillColor(MUT)
                c.drawRightString(cx + cwid - 8, yy - 13, f"{a['n']}件")
            else:
                c.setFillColor(MUT)
                c.setFont("JP", 8)
                c.drawCentredString(cx + cwid / 2, yy - 13, "—")
        yy -= 26
    yy -= 10
    ov, nn = S["overlap"], S["news_near"]
    card(M, yy - 92, W - 2 * M, 90)
    c.setFillColor(GOLD)
    c.setFont("JP", 10)
    c.drawString(M + 14, yy - 20, "確かめたが、原因ではなかったもの")
    para(M + 14, yy - 28, W - 2 * M - 28,
         f"・同じ通貨・同じ向きを重ねて持った2本目以降（3か月で{ov['all']['n']}件）は {fmt(ov['all']['sum'])}R、"
         f"{m}月は{ov['month']['n']}件で {fmt(ov['month']['sum'])}R。損失を増やしてはいなかった。ただし1回の判断が数倍に膨らむので、合計リスクの上限は守る。<br/>"
         f"・重要な経済指標の前後で入った取引は{m}月に{nn['n']}件だけ（{fmt(nn['sum'])}R）。影響は小さい。",
         st(9, MUT, 14.2))
    c.showPage()

    # ── 4 5年検証 ──
    page_bg(4, "5年検証でわかったこと")
    heading(M, H - 66, "勝てる手法は、まだ見つかっていない", 18)
    para(M, H - 80, W - 2 * M,
         "デューカスコピーの1分足で5年分を再現しました。勝ち・負けの確定は、先に決めたルール"
         "（95%区間が0の片側にあり、前半・後半とも同じ向き）だけで付けています。", st(9.5, MUT, 15))
    y = H - 118
    cols = [("モード", 0), ("判定", 108), ("1回平均R", 186), ("95%区間", 262), ("件数", 354), ("前半 / 後半", 414)]
    card(M, y - 4 - 30 * (max(len(H5), 1)) - 26, W - 2 * M, 30 * max(len(H5), 1) + 28)
    c.setFont("JP", 8)
    c.setFillColor(MUT)
    for lab, dx in cols:
        c.drawString(M + 14 + dx, y - 16, lab)
    yy = y - 38
    for mo in ("mtf", "swing", "day", "scalp"):
        r = H5.get(mo)
        if not r:
            continue
        v = r["verdict"]
        cl = UP if v == "good" else DOWN if v == "bad" else MUT
        c.setFont("JP", 10)
        c.setFillColor(INK)
        c.drawString(M + 14, yy - 8, MODE_JA[mo])
        tag = {"good": "勝ち確定", "bad": "負け確定"}.get(v, "未確定")
        tw = c.stringWidth(tag, "JP", 8.5) + 14
        c.setFillColor(cl)
        c.roundRect(M + 14 + 108, yy - 12, tw, 16, 8, fill=0 if v == "und" else 1, stroke=1)
        c.setFillColor(BG if v != "und" else MUT)
        c.setFont("JP", 8.5)
        c.drawString(M + 14 + 115, yy - 7.5, tag)
        c.setFont("JP", 9.5)
        c.setFillColor(col(r["avg"]))
        c.drawString(M + 14 + 186, yy - 8, f"{fmt(r['avg'], 3)}R")
        c.setFillColor(MUT)
        c.drawString(M + 14 + 262, yy - 8, f"{fmt(r['lo'], 3)}〜{fmt(r['hi'], 3)}")
        c.drawString(M + 14 + 354, yy - 8, f"{r['n']:,}")
        c.drawString(M + 14 + 414, yy - 8, f"{fmt(r['h1'], 3)} / {fmt(r['h2'], 3)}")
        yy -= 30
    yy -= 22
    cells = S["hist5_cells"]
    period = next((f"{r['from']}〜{r['to']}" for r in H5.values() if r.get("from")), "")
    pts_ = []
    if lose:
        pts_.append(f"<font color='#ff7a8a'>{'・'.join(lose)}は負けが確定。</font>"
                    "続けるほど減る手法なので、合図が出ても入らない。")
    flat = [MODE_JA[k] for k in ("mtf", "swing") if H5.get(k, {}).get("verdict") == "und"]
    if flat:
        pts_.append(f"{'・'.join(flat)}は0付近で、勝ちとも負けとも言えない。選び方で稼ぐ段階ではなく、"
                    "降り方・回数・ロットで<font color='#cda86a'>損を小さくする段階</font>。")
    pts_.append(f"モード×通貨の{sum(cells.values())}マスのうち、勝ち確定は{cells['good']}マス、負け確定は{cells['bad']}マス。"
                "通貨ごとの差を狙っても、5年では確かめられていない。")
    for i, tx in enumerate(pts_):
        card(M, yy - 54, W - 2 * M, 50)
        c.setFillColor(GOLD)
        c.rect(M, yy - 40, 3, 30, fill=1, stroke=0)
        para(M + 16, yy - 12, W - 2 * M - 30, tx, st(9.6, INK, 15))
        yy -= 60
    if S["hist5_sess"]:
        hs = S["hist5_sess"]
        txt = (f"時間帯で絞っても、勝ちは確定しない（{hs['n']}マス中、勝ち確定{hs['good']}・負け確定{hs['bad']}）。")
        if hs["mirage"]:
            txt += " 見かけの勝ち：" + "、".join(f"{MODE_JA[mo]}の早朝 {fmt(raw, 2)}R → 6〜7時を除くと {fmt(ex, 2)}R（未確定）"
                                                 for mo, raw, ex in hs["mirage"])
            txt += "。6〜7時はスプレッドが約10倍に開き、売値だけのデータでは値が飛ぶため、実際には取れない勝ちが混ざる。"
        card(M, yy - 74, W - 2 * M, 70)
        c.setFillColor(GOLD)
        c.rect(M, yy - 60, 3, 42, fill=1, stroke=0)
        para(M + 16, yy - 12, W - 2 * M - 30, txt, st(9.2, INK, 14.2))
        yy -= 84
    yy -= 14
    heading(M, yy, "1か月の成績は、偶然の範囲に収まる", 13)
    yy -= 18
    card(M, yy - 150, W - 2 * M, 148)
    ax0, ax1 = M + 150, W - M - 30
    allc = [v for x in S["months"] for v in (S["m_ci"].get(x) or [0, 0])]
    clo, chi = min(allc + [0]) - .05, max(allc + [0]) + .05
    XX = lambda v: ax0 + (ax1 - ax0) * (v - clo) / (chi - clo)
    c.setStrokeColor(MUT)
    c.setDash(2, 2)
    c.line(XX(0), yy - 18, XX(0), yy - 118)
    c.setDash()
    c.setFont("JP", 7.5)
    c.setFillColor(MUT)
    c.drawCentredString(XX(0), yy - 128, "0（損得なし）")
    for i, x_ in enumerate(S["months"]):
        ci_ = S["m_ci"].get(x_)
        if not ci_:
            continue
        ym = yy - 38 - i * 30
        c.setFont("JP", 9.5)
        c.setFillColor(INK)
        c.drawString(M + 14, ym - 3, f"{mlab(x_)}  {fmt(mA[x_]['avg'], 3)}R/回")
        c.setStrokeColor(MUT)
        c.setLineWidth(2)
        c.line(XX(ci_[0]), ym, XX(ci_[1]), ym)
        c.setFillColor(col(mA[x_]["avg"]))
        c.circle(XX(mA[x_]["avg"]), ym, 4, fill=1, stroke=0)
        c.setFont("JP", 7.5)
        c.setFillColor(MUT)
        c.drawString(M + 14, ym - 14, f"95%区間 {ci_[0]:+.2f}〜{ci_[1]:+.2f}")
    para(M + 14, yy - 124 - 6, W - 2 * M - 28,
         "どの月も95%区間が0をまたぐ。勝った月も負けた月も、運と実力は1か月では区別できない。", st(8.6, MUT, 12.5))
    c.showPage()

    # ── 5 勝ち方 ──
    page_bg(5, f"{nm}月の勝ち方")
    heading(M, H - 66, f"{nm}月は「守り」で勝つ", 18)
    para(M, H - 80, W - 2 * M,
         "勝てる手法が見つかっていない以上、増やすより先に減らさない。下の5つは、記録簿の取引で効果を確かめたものと、5年検証で確定したことだけです。",
         st(9.5, MUT, 15))
    R = S["rule"]
    alt = S["alt"]
    tot = lambda key: round(sum(alt[x][key] for x in S["months"]), 1)
    rows5 = []
    gain = lambda key: round(tot(key) - tot("base"), 1)
    dm = S["dims"].get("モード", {}).get("デイ", {"n": 0, "sum": 0})
    bad_modes = [k for k in ("scalp", "day") if H5.get(k, {}).get("verdict") == "bad"]
    if bad_modes:
        worst = min(bad_modes, key=lambda k: H5[k]["avg"])
        rows5.append(("入らない手法を決める", f"{'・'.join(lose)}は新規で入らない", DOWN,
                      "5年検証で " + "・".join(f"{MODE_JA[k]} {fmt(H5[k]['avg'], 3)}R/回（{H5[k]['n']:,}件）" for k in bad_modes)
                      + f"。{m}月の実際もデイ{dm['n']}件で {fmt(dm['sum'])}R。続けるほど減る。",
                      (f"{fmt(H5[worst]['avg'], 3)}R", f"{MODE_JA[worst]}の5年・1回平均")))
    rows5.append(("伸びたら建値で守る", "+0.5Rに届いたら、OCOの損切りを建値へ", GOLD,
                  f"3か月合計で、放置 {fmt(tot('base'))}R → 建値ストップ {fmt(tot('be05'))}R（通知の降り方 {fmt(tot('be05_trail'))}R）。"
                  + "月別の改善は " + " / ".join(f"{mlab(x)} {fmt(alt[x]['be05'] - alt[x]['base'])}R" for x in S["months"])
                  + "。毎月効くわけではないが、損切りへ戻る分を減らせる。「利益を守る」通知が来たら、その価格へ変更する。",
                  (f"{fmt(gain('be05'))}R", "3か月の改善（放置→建値ストップ）")))
    rows5.append(("回数と連敗にブレーキ", f"1日{MAX_PER_DAY}件まで。同じ日に{TILT_LOSSES}連敗したら、その日は終わり", GOLD,
                  f"先に決めたこのルールを3か月の取引に当てはめると、除かれる{R['cut_n']}件は{fmt(R['cut_sum'])}R（勝率{R['cut_wr']}%）。"
                  f"全体は {fmt(tot('base'))}R → {fmt(sum(v['rule'] for v in R['by_month'].values()))}R。"
                  "連敗のあとや、1日に多すぎる日の取引ほど勝ちにくかった。",
                  (f"{fmt(R['cut_sum'])}R", f"ブレーキで除かれる{R['cut_n']}件の合計")))
    sell = S["tri"]["売買"].get("売り", {})
    red = S["tri"]["判定色"].get("🔴 見送り", {})
    rows5.append(("色と向きを決め打ちしない", "判定色や「売りだけ」で入る・入らないを決めない", MUT,
                  "売りは " + "→".join(f"{mlab(x)}{fmt(sell[x]['sum'])}R" for x in S["months"] if sell.get(x, {}).get("n"))
                  + "、赤は " + "→".join(f"{mlab(x)}{fmt(red[x]['sum'])}R" for x in S["months"] if red.get(x, {}).get("n"))
                  + "。毎月変わる偏りは、翌月に引き継げない。向きは上位足に従い、通貨は絞らない。",
                  ("毎月ちがう", "売り・赤の3か月")))
    rows5.append(("ロットは最小のまま", "勝ち確定が出るまで、1,000通貨", MUT,
                  "上位足・スイングの5年は0付近。合計リスクの上限（アプリの表示）を超えない。経済指標の前後は新規を控え、"
                  "持っている建玉は自分で守る。",
                  ("1,000通貨", "最小ロット")))
    y = H - 120
    BADGE = 150
    for i, (t, sub, cl, ev, badge) in enumerate(rows5[:5], 1):
        card(M, y - 112, W - 2 * M, 108)
        c.setFillColor(cl)
        c.rect(M, y - 98, 3, 86, fill=1, stroke=0)
        c.circle(M + 26, y - 30, 12, fill=1, stroke=0)
        c.setFillColor(BG)
        c.setFont("JP", 12)
        c.drawCentredString(M + 26, y - 34.5, str(i))
        bold(M + 48, y - 28, t, 12)
        c.setFont("JP", 9.2)
        c.setFillColor(cl if cl != MUT else INK)
        c.drawString(M + 48, y - 46, sub)
        para(M + 48, y - 54, W - 2 * M - 64 - BADGE, ev, st(8.8, MUT, 13.4))
        bx = W - M - BADGE
        c.setStrokeColor(LINE)
        c.setLineWidth(.6)
        c.line(bx - 6, y - 20, bx - 6, y - 92)
        vsz = 20 if len(badge[0]) <= 8 else 15
        bold(bx + 6, y - 52, badge[0], vsz, cl if cl != MUT else INK)
        c.setFont("JP", 7.8)
        c.setFillColor(MUT)
        c.drawString(bx + 6, y - 70, badge[1])
        y -= 120
    c.showPage()

    # ── 6 もし守っていたら ・カレンダー ──
    page_bg(6, f"もし守っていたら／{nm}月のカレンダー")
    heading(M, H - 66, f"{mlab(S['months'][0])}からこの守りを使っていたら", 18)
    para(M, H - 80, W - 2 * M,
         f"{'・'.join(mlab(x) for x in S['months'])}の取引に、調整せずに当てはめた再現です（実際の損益ではありません）。", st(9.5, MUT, 15))
    series = [("放置（OCOのまま）", "base", MUT), ("ブレーキだけ", "rule", GOLD), ("ブレーキ＋建値ストップ", "rule_be05", UP)]
    bm = R["by_month"]
    get = lambda x, key: (bm[x]["base"] if key == "base" else bm[x][key])
    groups = [(mlab(x), x) for x in S["months"]] + [("3か月合計", None)]
    val = lambda x, key: (sum(get(z, key) for z in S["months"]) if x is None else get(x, key))
    vs = [val(x, k) for _, x in groups for _, k, _ in series]
    vlo, vhi = min(vs + [0]), max(vs + [0])
    gx, gy, gw, gh = M, H - 380, W - 2 * M, 250
    card(gx, gy, gw, gh + 24)
    px0, px1, py0, py1 = gx + 40, gx + gw - 16, gy + 34, gy + gh - 12
    Yv = lambda v: py0 + (py1 - py0) * (v - (vlo - 2)) / ((vhi + 4) - (vlo - 2))
    c.setStrokeColor(LINE)
    c.setLineWidth(.4)
    stp = 5 if vhi - vlo > 20 else 2
    g = int((vlo - 2) // stp) * stp
    while g <= vhi + 4:
        if vlo - 2 <= g <= vhi + 4:
            c.line(px0, Yv(g), px1, Yv(g))
            c.setFont("JP", 7)
            c.setFillColor(MUT)
            c.drawRightString(px0 - 5, Yv(g) - 2.5, f"{g:+d}")
        g += stp
    c.setStrokeColor(MUT)
    c.setLineWidth(.8)
    c.line(px0, Yv(0), px1, Yv(0))
    gwid = (px1 - px0) / len(groups)
    bw = min(34, (gwid - 24) / 3)
    for gi, (lab, x) in enumerate(groups):
        gx0 = px0 + gwid * gi + (gwid - bw * 3 - 8) / 2
        for si, (_, key, cl) in enumerate(series):
            v = val(x, key)
            xb = gx0 + si * (bw + 4)
            c.setFillColor(cl if v >= 0 or cl != MUT else MUT)
            y_a, y_b = sorted((Yv(0), Yv(v)))
            c.roundRect(xb, y_a, bw, max(y_b - y_a, 1.5), 2.5, fill=1, stroke=0)
            c.setFont("JP", 8)
            c.setFillColor(col(v) if cl != MUT else MUT)
            c.drawCentredString(xb + bw / 2, (y_b + 4) if v >= 0 else (y_a - 11), fmt(v))
        c.setFont("JP", 9)
        c.setFillColor(INK)
        c.drawCentredString(px0 + gwid * (gi + .5), py0 - 20, lab)
    lx = gx + 16
    for lab, _, cl in series:
        c.setFillColor(cl)
        c.roundRect(lx, gy + gh + 4, 9, 9, 2, fill=1, stroke=0)
        c.setFont("JP", 8)
        c.setFillColor(INK)
        c.drawString(lx + 13, gy + gh + 5, lab)
        lx += c.stringWidth(lab, "JP", 8) + 34
    ci_t = R["ci_trail"]
    card(M, gy - 76, W - 2 * M, 66, HexColor("#1a1710"), HexColor("#4a3d1f"))
    para(M + 14, gy - 18, W - 2 * M - 28,
         f"<font color='#cda86a'>読み方：</font>守りの効果は月ごとに違い（"
         + "、".join(f"{mlab(x)} {fmt(val(x, 'rule_be05') - val(x, 'base'))}R" for x in S["months"])
         + "）、同じ取引を使った事後の再現なので、勝てると証明したものではありません。"
         + (f"ブレーキ＋通知の降り方の1回平均は95%区間{ci_t[0]:+.3f}〜{ci_t[1]:+.3f}Rで、0をまたいでいます。" if ci_t else "")
         + "「減らす」効果までを見込みます。", st(9, INK, 14))
    y = gy - 100
    heading(M, y, f"{nm}月の主な経済指標（新規は控えめに）", 13)
    y -= 16
    ev = S["events"]
    n_ev = min(len(ev), 8)
    box = max(48, 14 * n_ev + 26)
    card(M, y - box, W - 2 * M, box)
    if ev:
        yy = y - 18
        for t, cty, ttl in ev[:8]:
            wd = "月火水木金土日"[t.weekday()]
            c.setFont("JP", 9)
            c.setFillColor(GOLD)
            c.drawString(M + 14, yy, f"{t.month}/{t.day}({wd}) {t:%H:%M}")
            c.setFillColor(INK)
            c.drawString(M + 120, yy, f"{cty}  {ttl}")
            yy -= 14
        c.setFont("JP", 7.5)
        c.setFillColor(MUT)
        c.drawString(M + 14, y - box + 8, f"データ取得 {S['events_gen']}。以降の週はアプリが毎週更新します（発表の前後15分は自動で見送り）。")
    else:
        para(M + 14, y - 12, W - 2 * M - 28, f"{nm}月の経済指標はまだ取得されていません。アプリが毎週更新します（発表の前後15分は自動で見送り）。", st(9, MUT, 14))
    y -= box + 22
    heading(M, y, "毎日のチェック", 13)
    y -= 14
    chk = [f"今日{MAX_PER_DAY}件目なら、もう入らない／同じ日に{TILT_LOSSES}連敗したら、今日は終わり",
           "入ったら、その場でOCOを入れる。「利益を守る」通知が来たら、通知の価格に損切りを動かす",
           "スキャル・デイの合図は見送る。判定の色や「売りだけ」では決めない"]
    for tx in chk:
        c.setFillColor(GOLD)
        c.setFont("JP", 10)
        c.drawString(M + 4, y - 11, "□")
        c.setFillColor(INK)
        c.setFont("JP", 9.4)
        c.drawString(M + 22, y - 11, tx)
        y -= 20
    y -= 8
    para(M, y, W - 2 * M,
         f"前提と限界：{S['assumption'] or '記録簿の建値・TP/SL幅でOCOを置いたとして1分足で再現'}。"
         f"取引の記録は {S['generated']} 時点。5年検証は{period}（デューカスコピー公開データ・売値）。投資の判断は自己責任で。",
         st(7.6, MUT, 11.2))
    c.showPage()
    c.save()
    return out


def default_month(today=None, have=()):
    """今日の1つ前の月。記録が無ければ、記録のあるいちばん新しい月。"""
    today = today or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date()
    y, m = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    mo = f"{y}-{m:02d}"
    have = sorted(have)
    return mo if (not have or mo in have) else have[-1]


def main(argv):
    month = argv[1] if len(argv) > 1 and len(argv[1]) == 7 else None
    out = argv[2] if len(argv) > 2 else (argv[1] if len(argv) > 1 and len(argv[1]) != 7 else None)
    with open(os.path.join(DATA, "backtest.json"), encoding="utf-8") as f:
        bt = json.load(f)
    try:
        with open(os.path.join(DATA, "news_blackout.json"), encoding="utf-8") as f:
            news = json.load(f)
    except (OSError, ValueError):
        news = {}
    if not month:
        month = default_month(have={t.get("month") or str(t.get("at", ""))[:7]
                                    for t in ((bt.get("trade_review") or {}).get("trades") or [])})
    S = compute(bt, month, news)
    out = out or f"FX_{S['m']}月の敗因と{S['nm']}月の勝ち方.pdf"
    render(S, out)
    print(f"saved {out}")
    return S


if __name__ == "__main__":
    main(sys.argv)
