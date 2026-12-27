#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通知の仕組みが止まっていないかの見張り（2026-12-27）。

5分ごとの通知は Cloudflare Worker の Cron が GitHub Actions を起こして動く。
Worker の起動が失敗しても、GitHub 側の接続が切れても（2026-11-12・12-18 の失敗）、
今までは何も知らせが来ず、止まっていることに気づけなかった。
ここでは data/status.json の更新時刻だけを見て、STALE_MIN 分より古くなったら1回だけメールする。
GitHub の定期実行（20分おき）から動かすので、Worker が止まっていても届く。
同じ停止で何度も送らないよう、古さが [STALE_MIN, STALE_MIN + WINDOW_MIN) の間だけ送る。
"""
import datetime, json, os, smtplib, sys
from email.mime.text import MIMEText
from email.utils import formatdate
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUS_FILE = os.path.join(ROOT, "data", "status.json")
STALE_MIN = int(os.environ.get("STALE_MIN", "30"))
WINDOW_MIN = int(os.environ.get("WINDOW_MIN", "25"))


def status_age_min(status, now):
    """status.json の generated_at（"YYYY-MM-DD HH:MM JST"）から何分たったか。読めなければ None。"""
    g = (status or {}).get("generated_at") or ""
    try:
        t = datetime.datetime.strptime(g.replace(" JST", ""), "%Y-%m-%d %H:%M").replace(tzinfo=JST)
    except ValueError:
        return None
    return (now - t).total_seconds() / 60


def should_alert(age):
    return age is not None and STALE_MIN <= age < STALE_MIN + WINDOW_MIN


def alert_text(age, status):
    g = (status or {}).get("generated_at") or "不明"
    return ("⏸ FX通知が止まっているかもしれません",
            f"最後に状態が更新されたのは {g}（約{age:.0f}分前）です。\n"
            "5分ごとの通知が動いていない可能性があります。\n"
            "・GitHub の Actions で「FX Signal Notifier」が失敗・待ちになっていないか\n"
            "・Cloudflare の Worker（fx-navi）の Cron が動いているか\n"
            "を確かめてください。動き出せば、この知らせは止まります。")


def send_mail(subject, body):
    addr, pw, to = os.environ.get("GMAIL_ADDRESS"), os.environ.get("GMAIL_APP_PASSWORD"), os.environ.get("MAIL_TO")
    if not (addr and pw and to):
        print("[WARN] メールの設定が無いため送れません")
        return False
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = "【FX】" + subject, addr, to
    msg["Date"] = formatdate(localtime=True)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
        s.login(addr, pw)
        s.send_message(msg)
    return True


def main(now=None):
    now = now or datetime.datetime.now(JST)
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            status = json.load(f)
    except Exception as e:
        print(f"[WARN] status.json を読めません: {e}")
        return 0
    age = status_age_min(status, now)
    print(f"[INFO] status.json の更新: {status.get('generated_at')}（{age if age is None else round(age)}分前）")
    if should_alert(age):
        subject, body = alert_text(age, status)
        send_mail(subject, body)
        print("::warning::" + subject)
    return 0


if __name__ == "__main__":
    sys.exit(main())
