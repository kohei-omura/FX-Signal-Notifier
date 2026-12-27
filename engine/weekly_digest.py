#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""毎週日曜の朝に「忘れないこと」と先週の成績をメールで届ける（LINEの枠は使わない）。

中身は data/learnings.json（学びノート）と data/backtest.json（記録簿の再現・検証結果）、
data/news_blackout.json（今週の重要指標）から作る。自分で数字を書き足さない。
"""
import datetime, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
JST = datetime.timezone(datetime.timedelta(hours=9))
RECENT_DAYS = 14          # これ以内に足した学びは「最近の学び」として全部載せる
COUNTRIES = {"JPY", "USD", "EUR", "GBP", "AUD"}   # 円の4通貨ペアに効く国（fx_signal.CRASH_COUNTRIES と同じ）


def _review():
    """実際の取引の再現。非公開の場所を使っている時はそちらから読む。"""
    if os.environ.get("PRIVATE_STATE") != "ok":
        return None
    try:
        with open(os.path.join(os.environ["PRIVATE_DIR"], "trade_review.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _read(name):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


FWD_DAYS = 90            # 前向き検証（実際の合図をサーバーで追った結果）を見る期間
GAP_MODES = ("mtf", "swing", "day")
MODE_LABEL = {"mtf": "上位足", "swing": "スイング", "day": "デイ", "scalp": "スキャル", "gotobi": "五十日"}


def gap_lines(fwd, bt, today):
    """検証（5年）と前向き検証（直近90日）の1回平均Rを並べる（2026-12-27）。
       スイングは5年 +0.01R なのに前向きは -0.18R だった。差が大きいモードは、検証が実際より甘い
       （約定の遅れ・スプレッド・合図の取り方の違い）か、相場が変わったかのどちらかなので、毎週見えるようにする。"""
    closes = ((fwd or {}).get("closes") or {}).values()
    since_ms = datetime.datetime.combine(today - datetime.timedelta(days=FWD_DAYS), datetime.time(),
                                         tzinfo=JST).timestamp() * 1000
    out = []
    for m in GAP_MODES:
        rs = [c.get("R") for c in closes
              if c.get("mode") == m and c.get("R") is not None and (c.get("closed") or 0) >= since_ms]
        h = ((((bt or {}).get("hist5") or {}).get(m) or {}).get("advice") or {}).get("all") or {}
        if not rs or h.get("avg_r") is None:
            continue
        avg = sum(rs) / len(rs)
        out.append(f"  {MODE_LABEL.get(m, m)}: 前向き {len(rs)}回 {avg:+.2f}R ／ 5年検証 {h['avg_r']:+.2f}R"
                   f"（差 {avg - h['avg_r']:+.2f}R）")
    if not out:
        return []
    return ["", f"🔍 検証と実際の差（直近{FWD_DAYS}日の前向き検証 vs 5年検証・1回平均）"] + out + [
        "  差がマイナスに大きいモードは、検証より実際が悪い。運用に使うかを見直す目安です"]


def build_digest(learn, bt, news, today=None, fwd=None):
    """(件名, 本文) を返す。"""
    today = today or datetime.datetime.now(JST).date()
    items = (learn or {}).get("items") or []
    star = [x for x in items if x.get("star")]
    recent = [x for x in items if not x.get("star") and x.get("date")
              and (today - datetime.date.fromisoformat(x["date"])).days <= RECENT_DAYS]
    lines = [f"📘 今週も忘れないこと（{today:%m/%d}）", ""]
    lines.append("★ 大事なこと")
    for x in star:
        lines.append(f"  ・{x['title']}")
        if x.get("body"):
            lines.append(f"    {x['body']}")
    if recent:
        lines += ["", "🆕 最近わかったこと"]
        for x in recent:
            lines.append(f"  ・{x['title']}（{x['date'][5:].replace('-', '/')}）")
            if x.get("body"):
                lines.append(f"    {x['body']}")
    # 先週の成績（記録簿のTP/SLで再現した値）
    tr = ((_review() or (bt or {}).get("trade_review")) or {}).get("trades") or []
    since = today - datetime.timedelta(days=7)
    wk = [t for t in tr if str(t.get("at", ""))[:10] >= since.isoformat() and t.get("r") is not None]
    lines += ["", f"📊 先週の取引（{since:%m/%d}〜・アプリに登録した建玉の再現値）"]
    if wk:
        s = sum(t["r"] for t in wk)
        w = sum(1 for t in wk if t["r"] > 0)
        run = sum(1 for t in wk if t.get("result") == "sl" and (t.get("mfe") or 0) >= 0.5)
        lines.append(f"  {len(wk)}件 ／ 合計 {s:+.1f}R ／ 勝率 {round(w / len(wk) * 100)}%")
        if run:
            lines.append(f"  損切りのうち {run}件は、いったん+0.5R以上伸びてから戻った（🚀・🔒の通知でOCOを動かす）")
        modes = {}
        for t in wk:
            modes.setdefault(t.get("mode") or "不明", []).append(t["r"])
        L = {"mtf": "上位足", "swing": "スイング", "day": "デイ", "scalp": "スキャル", "gotobi": "五十日"}
        lines.append("  " + " ／ ".join(f"{L.get(k, k)} {len(v)}件 {sum(v):+.1f}R" for k, v in modes.items()))
    else:
        lines.append("  記録簿に先週の取引はありません（建てたらアプリの「＋追加」で登録）")
    lines += gap_lines(fwd, bt, today)
    # 今週の注意日（月初・重要指標）
    evs = []
    for e in (news or {}).get("events") or []:
        try:
            t = datetime.datetime.strptime(e["time"], "%Y-%m-%d %H:%M")
        except (KeyError, ValueError):
            continue
        if e.get("country") not in COUNTRIES:
            continue
        if today <= t.date() <= today + datetime.timedelta(days=7):
            evs.append(f"{t:%m/%d}({'月火水木金土日'[t.weekday()]}) {t:%H:%M} {e.get('country')} {e.get('title')}")
    ms = [today + datetime.timedelta(days=k) for k in range(8)]
    ms = [d for d in ms if 1 <= d.day <= 5 and d.weekday() < 5]
    if evs or ms:
        lines += ["", "🚨 今週の急落注意日"]
        if ms:
            lines.append(f"  月初: {ms[0]:%m/%d}〜{ms[-1]:%m/%d}（直近2年半は急落が2〜3倍。夜21時〜翌2時はさらに注意）")
        for e in evs[:8]:
            lines.append(f"  重要指標: {e}")
    lines += ["", "アプリの「FX Navi ツール」→「📘 学びノート」で、根拠の数字つきで見られます。"]
    subject = f"【FX/週のまとめ】忘れないこと＋先週の成績（{today:%m/%d}）"
    return subject, "\n".join(lines)


def main():
    subject, body = build_digest(_read("learnings.json"), _read("backtest.json"), _read("news_blackout.json"),
                                 fwd=_read("forward_close.json"))
    print(subject)
    if os.environ.get("DIGEST_DRY_RUN") or os.environ.get("GITHUB_ACTIONS") != "true":      # 公開の実行ログに取引の成績を出さない
        print(body)
    if os.environ.get("DIGEST_DRY_RUN"):
        return 0
    sys.path.insert(0, HERE)
    import fx_signal as F
    return 0 if F.notify_mail(subject, body) else 1


if __name__ == "__main__":
    sys.exit(main())
