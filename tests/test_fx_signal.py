#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fx_signal.py のリグレッションテスト（ネットワーク不要）。

    python3 -m unittest discover -s tests -v
    python3 tests/test_fx_signal.py

主に「壊れたら気づけないもの」を守る:
  - 指標の系列版が、バーごとに計算し直した値と一致すること（高速化の前提）
  - 価格が取れない回に画面の表示内容を消さないこと
  - API障害でクラッシュしたり通知が二重に飛んだりしないこと
"""
import collections, datetime, json, os, random, re, shutil, subprocess, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mock_api                                   # noqa: E402
sys.modules["requests"] = mock_api                # fx_signal の import より前に差し込む
os.environ.pop("MODE", None)
import fx_signal as F                             # noqa: E402
F.requests = mock_api
# 合図の再通知の記録（signal_seen.json）は、リポジトリの実データを読まないようにする。
# 読むと、本番が直前に記録した合図のせいでテストの通知が抑えられて結果が揺れる。
F.SEEN_FILE = os.path.join(tempfile.mkdtemp(), "signal_seen.json")


def sample_ohlc(n=600, seed=1234):
    rnd = random.Random(seed)
    out, px = [], 159.0
    for _ in range(n):
        px += rnd.gauss(0, 0.03)
        out.append((px + abs(rnd.gauss(0, 0.02)), px - abs(rnd.gauss(0, 0.02)), px))
    return out


class IndicatorSeriesTest(unittest.TestCase):
    """系列版 == バーごとの計算し直し。ここが崩れると統計が静かに狂う。"""

    def setUp(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        self.oh = sample_ohlc()
        self.closes = [r[2] for r in self.oh]

    def _same(self, a, b, where):
        if a is None or b is None:
            self.assertEqual(a is None, b is None, where)
        else:
            self.assertAlmostEqual(a, b, places=10, msg=where)

    def test_series_match_per_bar_recompute(self):
        P = F.P
        rs = F.rsi_series(self.closes, P["rsi"])
        ats = F.atr_series(self.oh, P["atr"])
        axs = F.adx_series(self.oh, P["adx"])
        mds = F.macd_hist_series(self.closes, *P["macd"])
        bbs = F.bb_series(self.closes, P["bb"][0], P["bb"][1])
        for k in range(20, len(self.oh)):
            self._same(F.rsi(self.closes[:k+1], P["rsi"]), rs[k], f"RSI@{k}")
            self._same(F.atr(self.oh[:k+1], P["atr"]), ats[k], f"ATR@{k}")

            ax = F.adx(self.oh[:k+1], P["adx"])
            self.assertEqual(ax is None, axs[k] is None, f"ADX有無@{k}")
            if ax:
                for i in range(3):
                    self._same(ax[i], axs[k][i], f"ADX[{i}]@{k}")

            md = F.macd(self.closes[:k+1], *P["macd"])
            self.assertEqual(md is None, mds[k] is None, f"MACD有無@{k}")
            if md:
                self._same(md[2], mds[k][0], f"MACDヒスト@{k}")
                self._same(md[3], mds[k][1], f"MACDヒスト(前)@{k}")

            bb = F.bollinger(self.closes[:k+1], P["bb"][0], P["bb"][1])
            self.assertEqual(bb is None, bbs[k] is None, f"BB有無@{k}")
            if bb:
                self._same(bb[0], bbs[k][0], f"BB中心@{k}")
                self._same(bb[3], bbs[k][1], f"BB標準偏差@{k}")


class RunTestCase(unittest.TestCase):
    """main() を一時ディレクトリで走らせる共通土台。"""

    def setUp(self):
        self.addCleanup(setattr, F, "_HELD_RISK", {"long": 0.0, "short": 0.0})      # 前のテストの保有を次へ残さない
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = lambda n: os.path.join(self.dir, n)
        F.STATUS_FILE = p("status.json"); F.POSITIONS_FILE = p("positions.json")
        F.ENTRY_LOG_FILE = p("entry_log.json"); F.NEWS_FILE = p("news_blackout.json")
        F.MODE_FILE = p("mode.json")
        # 前向き検証のファイルもテスト用に逃がす。逃がさないと main() の決着判定が
        # リポジトリの data/ を読み書きしてしまう（テストが実データを壊す）。
        # 差し替える前に元を保存する（後だと差し替えた方を戻してしまう）。
        for _n in ("FWD_LOG_FILE", "FWD_CLOSE_FILE", "SUB_STATE_FILE", "NEAR_FILE",
                   "QUOTE_FILE", "LINE_PENDING_FILE", "HOLD_FILE", "SEEN_FILE", "_SEEN", "LINE_QUOTA_FILE",
                   "GOTOBI_SENT_FILE", "GOTOBI_DAYS_FILE", "MARGIN_SENT_FILE"):
            self.addCleanup(setattr, F, _n, getattr(F, _n))
        F.FWD_LOG_FILE = p("forward_log.json")
        F.FWD_CLOSE_FILE = p("forward_close.json")
        F.SUB_STATE_FILE = p("sub_signals.json")
        F.NEAR_FILE = p("near_miss.json")
        F.QUOTE_FILE = p("quote_hist.json")
        F.LINE_PENDING_FILE = p("line_pending.json")
        F.HOLD_FILE = p("hold_stats.json")
        F.SEEN_FILE = p("signal_seen.json"); F._SEEN = None
        F.LINE_QUOTA_FILE = p("line_quota.json")
        F.GOTOBI_SENT_FILE = p("gotobi_sent.json"); F.GOTOBI_DAYS_FILE = p("gotobi_days.json")
        F.MARGIN_SENT_FILE = p("margin_alert.json")
        for _n in ("PRIVATE_ALERT_FILE", "STATUS_PRIVATE_FILE", "PRIVATE_STATE", "PRIVATE_MODE"):
            self.addCleanup(setattr, F, _n, getattr(F, _n))
        F.PRIVATE_ALERT_FILE = p("private_alert.json"); F.STATUS_PRIVATE_FILE = p("status_private.json")
        F.PRIVATE_STATE, F.PRIVATE_MODE = "", "mirror"
        # 5年検証は実データ(backtest.json)に依存させない。使うテストだけが入れる。
        self.addCleanup(setattr, F, "_HIST5", F._HIST5); F._HIST5 = {}
        self.addCleanup(setattr, F, "_QUOTES", None)
        self.write(F.MODE_FILE, {"mode": "day"})
        self.write(F.POSITIONS_FILE, {"positions": [
            {"id": "t1", "symbol": "USD_JPY", "side": "long",
             "entry": 158.50, "lot": 10000, "auto": True, "status": "open"}]})
        # バックオフの実待ちでテストが遅くなるのを避ける（眠った回数だけ数える）
        self.slept = []
        self._real_time = F.time
        F.time = types.SimpleNamespace(sleep=self.slept.append)
        self.addCleanup(setattr, F, "time", self._real_time)
        # backtest.run_mode などがモジュール全体の設定を書き換えるため、
        # テストごとに必ず元へ戻す（前のテストの設定が次に漏れないように）
        for name in ("STATS_DAYS", "STATS_MAX_BARS", "MODE", "P", "TECH_W", "FUND_W",
                     "ACCOUNT_JPY", "RISK_CAP_PCT"):
            self.addCleanup(setattr, F, name, getattr(F, name))
        # 時間帯で建てない設定(SESSION_BLOCK)は実行時刻で効き方が変わる。既定では外し、
        # 専用のテスト(SessionBlockTest)でだけ有効にする（夜に回すと他のテストが揺れるため）。
        self.addCleanup(setattr, F, "SESSION_BLOCK", F.SESSION_BLOCK)
        F.SESSION_BLOCK = {}
        self.sent = {"line": [], "mail": []}
        # 差し替える前の本物を残す。上書きしっぱなしだと、実際の送信処理を
        # 検証したいテストからは二度と本物に触れなくなる。
        self.real_notify_line, self.real_notify_mail = F.notify_line, F.notify_mail
        self.addCleanup(setattr, F, "notify_line", self.real_notify_line)
        self.addCleanup(setattr, F, "notify_mail", self.real_notify_mail)
        F.notify_line = lambda t: self.sent["line"].append(t)
        F.notify_mail = lambda s, b: self.sent["mail"].append((s, b))
        self.addCleanup(setattr, F, "_carry_json", F._carry_json)
        for _n in ("load_evidence", "_EVI_TAB"):
            self.addCleanup(setattr, F, _n, getattr(F, _n))
        F.load_evidence = lambda: None; F._EVI_TAB = None    # 根拠の表は専用のテストだけが入れる
        F._EVI.clear(); F._PREV_EVI.clear(); F._ENTRY_ST.clear()
        F._carry_json = lambda name: None          # 姉妹アプリのファイルを本当に取りに行かない
        mock_api.fail_mode = None
        self.addCleanup(setattr, mock_api, "fail_mode", None)
        self.reset_caches()

    @staticmethod
    def write(path, obj):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)

    @staticmethod
    def read(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def reset_caches(self):
        for n in ("_OHLC_CACHE", "_KLINE_DAY_CACHE", "_MTF_CACHE", "_SCORE_CACHE",
                  "_SERIES_CACHE", "_kline_locks"):
            getattr(F, n).clear()
        F._WARNINGS.clear(); F._NEWS_CACHE = None; F._fail_streak[0] = 0
        mock_api.reset()

    def status(self):
        return self.read(F.STATUS_FILE)


class PriceOutageTest(RunTestCase):
    def test_status_is_preserved_when_ticker_fails(self):
        """価格が1件も取れない回に status.json を潰さない。
        （潰すと画面から価格も保有ポジションも消え、TP/SL監視も黙って飛ぶ）"""
        F.main()
        before = self.status()
        self.assertTrue(all(p["bid"] for p in before["pairs"]))
        self.assertEqual(len(before["open_positions"]), 1)

        self.reset_caches()
        # del してしまうとモジュール本体の関数ごと消え、後続のテストが壊れる。必ず元に戻す。
        original = F.fetch_ticker
        F.fetch_ticker = lambda *a, **k: (F.warn("ticker失敗", tag="ticker") or {})
        try:
            F.main()
        finally:
            F.fetch_ticker = original
        after = self.status()
        self.assertEqual([p["bid"] for p in after["pairs"]], [p["bid"] for p in before["pairs"]])
        self.assertEqual(after["open_positions"], before["open_positions"])
        # generated_at は更新しない（画面の「更新停止」検知を正しく効かせるため）
        self.assertEqual(after["generated_at"], before["generated_at"])
        self.assertTrue(after.get("degraded"))
        self.assertTrue(after.get("warnings"))


class ApiFailureTest(RunTestCase):
    def _run_under(self, fail):
        mock_api.fail_mode = fail
        self.reset_caches()
        F.main()

    def test_total_outage_does_not_crash(self):
        def dead(url, params):
            raise ConnectionError("network down")
        self._run_under(dead)
        self.assertTrue(F._WARNINGS)

    def test_random_failures_are_retried(self):
        rnd = random.Random(9)
        def flaky(url, params):
            if url.endswith("/klines") and rnd.random() < 0.3:
                raise TimeoutError("read timeout")
            return None
        self._run_under(flaky)
        st = self.status()
        self.assertEqual(len(st["pairs"]), len(F.SYMBOLS))
        self.assertTrue(all(p["bid"] for p in st["pairs"]))

    def test_rate_limit_and_maintenance_do_not_crash(self):
        self._run_under(lambda url, params: mock_api.Resp({}, 429) if url.endswith("/klines") else None)
        self.reset_caches()
        self._run_under(lambda url, params: mock_api.Resp({"status": 5, "messages": []}))
        self.reset_caches()
        self._run_under(lambda url, params: mock_api.Resp(None))

    def test_circuit_breaker_stops_retrying(self):
        """API全断のとき延々リトライして1回の実行が数分に伸びないこと。"""
        def dead(url, params):
            raise ConnectionError("down")
        self._run_under(dead)
        # ブレーカー無しなら失敗1件につき2回眠るので、待ち時間の合計が数分になる
        self.assertLess(sum(self.slept), 30,
                        f"サーキットブレーカーが効いていない（合計{sum(self.slept)}秒待機）")


class WarningSeverityTest(RunTestCase):
    """画面に出す警告は『実際に表示が劣化した時』だけにする。
       内部のフォールバックで埋め合わせが効く失敗まで出すと、正常なのにエラーに見える。"""

    def setUp(self):
        super().setUp()
        import datetime
        self._write_fresh_calendar()
        self.today = datetime.datetime.now(F.JST).date().strftime("%Y%m%d")

    def _write_fresh_calendar(self):
        import datetime
        self.write(F.NEWS_FILE, {
            "generated_at": datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST"),
            "events": [{"country": "USD", "time": "2030-01-01 00:00", "title": "x"}]})

    def test_missing_current_day_does_not_alarm(self):
        """JSTの日付が変わった直後は当日ぶんの足がまだ無く毎日必ず空振りする。
        前日以前で埋まるので、これを画面のエラーとして出してはいけない。"""
        def newday(url, params):
            if url.endswith("/klines") and params.get("date") == self.today:
                return mock_api.Resp({})        # status も messages も無い応答
            return None
        mock_api.fail_mode = newday
        F.main()
        st = self.status()
        self.assertTrue(all(p["bid"] for p in st["pairs"]), "価格が欠けた")
        self.assertTrue(all(p.get("closes") for p in st["pairs"]), "ローソク足が欠けた")
        tags = [w["tag"] for w in st.get("warnings", [])]
        self.assertNotIn("api:/klines", tags, "自動で埋まる失敗を画面に出している")

    def test_total_kline_outage_does_alarm(self):
        """逆に、本当に1本も取れない時はきちんと画面に出すこと。"""
        def dead(url, params):
            return mock_api.Resp({}) if url.endswith("/klines") else None
        mock_api.fail_mode = dead
        F.main()
        tags = [w["tag"] for w in F._WARNINGS]
        self.assertTrue(any(t.startswith("ohlc:") for t in tags), f"足の欠損が出ていない: {tags}")
        self.assertTrue(any(t.startswith("mtf:") for t in tags), f"上位足の欠損が出ていない: {tags}")

    def test_unexpected_body_is_logged_not_swallowed(self):
        """status も messages も無い応答は、中身を残さないと後から原因を追えない。"""
        seen = []
        real_warn = F.warn
        F.warn = lambda m, tag=None, surface=True: (seen.append(m), real_warn(m, tag, False))
        try:
            mock_api.fail_mode = lambda url, params: (
                mock_api.Resp({"foo": "bar"}) if url.endswith("/klines") else None)
            F.klines_day("USD_JPY", self.today)
        finally:
            F.warn = real_warn
        self.assertTrue(any("foo" in m for m in seen),
                        f"応答の中身がログに残っていない: {seen[:2]}")

    def test_surface_false_keeps_it_off_the_dashboard(self):
        F.warn("画面には出さない", tag="quiet-one", surface=False)
        F.warn("画面に出す", tag="loud-one")
        tags = [w["tag"] for w in F._WARNINGS]
        self.assertNotIn("quiet-one", tags)
        self.assertIn("loud-one", tags)


class NewsCalendarTest(RunTestCase):
    def _write_calendar(self, generated_at):
        self.write(F.NEWS_FILE, {"generated_at": generated_at, "events":
                                 [{"country": "USD", "time": "2030-01-01 00:00", "title": "x"}]})

    def test_stale_calendar_warns(self):
        import datetime
        old = (datetime.datetime.now(F.JST) - datetime.timedelta(days=10)).strftime("%Y-%m-%d %H:%M JST")
        self._write_calendar(old)
        F.main()
        self.assertIn("news-stale", [w["tag"] for w in F._WARNINGS])

    def test_fresh_calendar_is_quiet(self):
        import datetime
        now = datetime.datetime.now(F.JST).strftime("%Y-%m-%d %H:%M JST")
        self._write_calendar(now)
        F.main()
        self.assertNotIn("news-stale", [w["tag"] for w in F._WARNINGS])

    def test_missing_calendar_warns(self):
        F.main()
        self.assertIn("news-missing", [w["tag"] for w in F._WARNINGS])


class EntryLogTest(RunTestCase):
    def test_failed_scoring_is_not_recorded_as_zero(self):
        """判定材料が取れない回に score 0.0 / 強さ「弱」を捏造しない。
        （記録簿は成績検証に使うので、架空の弱エントリーが混ざると集計が狂う）"""
        real = F.score_pair
        F.score_pair = lambda *a, **k: None
        try:
            F.stamp_new_entries(self.read(F.POSITIONS_FILE))
        finally:
            F.score_pair = real
        rec = self.read(F.ENTRY_LOG_FILE)["entries"][0]
        self.assertIsNone(rec["score"])
        self.assertIsNone(rec["tech"])
        self.assertEqual(rec["strength"], "不明")


class NotificationTest(RunTestCase):
    def test_subject_summarises_content(self):
        F.MODE = "day"
        s = F.mail_subject([("買い", "USD_JPY"), ("売り", "AUD_JPY")], [("cut", "GBP_JPY")], 2)
        self.assertIn("🛑損切り GBP/JPY", s)
        self.assertIn("🟢買い USD/JPY", s)
        self.assertIn("🔴売り AUD/JPY", s)
        self.assertTrue(s.index("損切り") < s.index("買い"), "緊急度順になっていない")

    def test_subject_has_fallback(self):
        F.MODE = "day"
        self.assertEqual(F.mail_subject([], [], 0), "【FX/day】シグナル通知")

    def test_same_signal_is_not_notified_twice(self):
        F.main()
        first = len(self.sent["line"]) + len(self.sent["mail"])
        self.assertGreater(first, 0, "1回目で通知が出ていない（前提が崩れている）")
        self.reset_caches()
        self.sent["line"].clear(); self.sent["mail"].clear()
        F.main()
        for _, body in self.sent["mail"]:
            self.assertNotIn("エントリー目安", body, "同じシグナルが再通知されている")


    def test_entry_notification_carries_absolute_oco_prices(self):
        """エントリー通知にpips幅だけでなく絶対価格を載せること。
        pipsだけだと受け手が建値から暗算する必要があり、その間に相場が動いて
        発注レベルがずれる（＝画面の目安値と建玉の確定値を取り違える原因）。"""
        # モックの値動き任せだと、シグナルが1本も出ない日があって落ちていた。
        # 検証したいのは通知の文面なので、保有をゼロにしたうえで確実に1本立てる。
        self.write(F.POSITIONS_FILE, {"positions": []})
        self.addCleanup(setattr, F, "entry_side", F.entry_side)
        F.entry_side = lambda sym, total, rv, th, aligned=None, pullback=None: (
            "買い" if sym == "USD_JPY" else None)
        # スプレッド/SL幅の見送りも外す。モックのATRは実行時刻で変わり、SL幅が数pipsまで
        # 縮む時間帯には「スプレッドが広すぎる」で通知そのものが出なくなる（文面の検証にならない）。
        self.addCleanup(setattr, F, "spread_blocks_entry", F.spread_blocks_entry)
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.main()
        bodies = [b for _, b in self.sent["mail"]]
        entry_bodies = [b for b in bodies if "エントリー目安" in b]
        self.assertTrue(entry_bodies, "エントリー通知が出ていない（前提が崩れている）")
        st = self.status()
        checked = 0
        for pair in st["pairs"]:
            if not pair.get("signal") or pair.get("entry_ref") is None:
                continue
            body = next((b for b in entry_bodies if pair["symbol"] in b), None)
            if body is None:
                continue
            d = 1 if pair["signal"] == "買い" else -1
            ref = float(pair["entry_ref"])
            tp = ref + d * pair["tp_pips"] * F.PIP_SIZE
            sl = ref - d * pair["sl_pips"] * F.PIP_SIZE
            self.assertIn(f"TP {tp:.3f} / SL {sl:.3f}", body,
                          f"{pair['symbol']} の通知に絶対価格が無い")
            checked += 1
        self.assertGreater(checked, 0, "シグナル付きのペアが1つも無い")


class MtfTest(RunTestCase):
    def test_year_indexed_timeframe_falls_back_to_previous_year(self):
        """年明け直後、当年のバーが足りない時に前年も取りに行くこと。
        （取りに行かないと常にレンジ扱いになり、上位足フィルタが黙って無効化される）"""
        years = []
        def few_bars_this_year(url, params):
            if params.get("interval") != "4hour":
                return None
            y = params.get("date"); years.append(y)
            n = 5 if y == str(F.datetime.datetime.now(F.JST).year) else 400
            data = [{"openTime": str(i*14400000), "open": "159", "high": "159",
                     "low": "159", "close": f"{159.0 + i*0.01:.4f}"} for i in range(n)]
            return mock_api.Resp({"status": 0, "data": data})
        mock_api.fail_mode = few_bars_this_year
        self.assertNotEqual(F.htf_trend("USD_JPY", "4hour"), 0, "レンジ扱いのまま")
        self.assertEqual(len(years), 2, "前年を取りに行っていない")

    def test_sufficient_data_does_not_fetch_extra_year(self):
        years = []
        def enough(url, params):
            if params.get("interval") != "4hour":
                return None
            years.append(params.get("date"))
            return None
        mock_api.fail_mode = enough
        F.htf_trend("USD_JPY", "4hour")
        self.assertEqual(len(years), 1, "通常時に余計な取得が発生している")


class HtfAccuracyTest(RunTestCase):
    """上位足の表示の正確さ（2026-12-22 の監査で見つかった不具合）。"""

    def _market(self, now, closed=(), fail=lambda iv, key: False, seed=5):
        """now までの1時間足・4時間足を返すGMO役。closed は休場の日(JST)。時計も now に合わせる。"""
        import random
        r = random.Random(seed); H = 3600000; px = 150.0; one = {}
        end = int(now.timestamp() * 1000)
        for t in range(end // H * H - 24 * 90 * H, end // H * H + H, H):
            d = datetime.datetime.fromtimestamp(t / 1000, F.JST)
            if F.fx_closed(d) or (d - datetime.timedelta(hours=6)).date() in closed:
                continue
            px += r.gauss(0, 0.12); one[t] = px
        four = {}
        for t in sorted(one):
            four[t - t % (4 * H)] = one[t]
        self.asked = []

        def day(sym, key, iv=None):
            self.asked.append((iv, key))
            if fail(iv, key):
                return {}
            if iv == "4hour":
                return {t: (c, c, c) for t, c in four.items() if str(datetime.datetime.fromtimestamp(t / 1000, F.JST).year) == key}
            return {t: (c, c, c) for t, c in one.items()
                    if (datetime.datetime.fromtimestamp(t / 1000, F.JST) - datetime.timedelta(hours=6)).strftime("%Y%m%d") == key}

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.replace(tzinfo=None)
        for n in ("klines_day",):
            self.addCleanup(setattr, F, n, F.__dict__[n])
        F.klines_day = day
        p = mock.patch.object(F.datetime, "datetime", Clock); p.start(); self.addCleanup(p.stop)
        F._MTF_CACHE.clear()
        return one, four

    def _truth(self, rows, dur, now):
        ts = [t for t in sorted(rows) if t + dur <= now.timestamp() * 1000]
        c = [rows[t] for t in ts]; a, b = F.ema_series(c, 12), F.ema_series(c, 26)
        o = 1 if a[-1] > b[-1] else -1
        return (o if (a[-1] - a[-2]) * o > 0 else 0), o

    def test_every_hour_matches_a_long_calculation(self):
        """月曜・連休明け・年明けでも、長い期間で計算した向きと同じ。"""
        J = F.JST; D = datetime.date
        for day, closed in ((datetime.datetime(2026, 12, 21, 9, 2, tzinfo=J), ()),
                            (datetime.datetime(2026, 12, 28, 9, 2, tzinfo=J), (D(2026, 12, 25),)),
                            (datetime.datetime(2027, 1, 4, 10, 2, tzinfo=J), (D(2026, 12, 25), D(2027, 1, 1))),
                            (datetime.datetime(2027, 1, 12, 15, 2, tzinfo=J), (D(2027, 1, 1),))):
            for seed in range(5):
                one, four = self._market(day, closed, seed=seed)
                self.assertEqual(F.htf_state("USD_JPY", "1hour"), (*self._truth(one, 3600000, day), True), (day, seed))
                self.assertEqual(F.htf_state("USD_JPY", "4hour"), (*self._truth(four, 14400000, day), True), (day, seed))
                mock.patch.stopall()

    def test_missing_latest_bars_are_not_shown_as_range(self):
        """当年の4時間足だけ取れない → 前年の足で「今の向き」を出していた。前回の判定か「取得できず」にする。"""
        now = datetime.datetime(2026, 12, 22, 20, 3, tzinfo=F.JST)
        self._market(now, fail=lambda iv, key: iv == "4hour" and key == "2026")
        v = F.mtf_view("USD_JPY")
        self.assertTrue(v["na"]); self.assertEqual(v["aligned"], 0); self.assertIn("取得できず", v["label"])
        F._MTF_CACHE.clear()
        self.write(F.STATUS_FILE, {"generated_at": "2026-12-22 19:55 JST", "pairs": [
            {"symbol": "USD_JPY", "mtf": {"1hour": -1, "4hour": -1, "aligned": -1, "label": "1h↓下降 / 4h↓下降"}}]})
        v = F.mtf_view("USD_JPY")
        self.assertEqual((v["aligned"], v["late"]), (-1, True))
        F._MTF_CACHE.clear()
        self.write(F.STATUS_FILE, {"generated_at": "2026-12-22 12:00 JST", "pairs": [{"symbol": "USD_JPY", "mtf": {"aligned": -1}}]})
        self.assertTrue(F.mtf_view("USD_JPY")["na"], "8時間前の判定を今として出している")

    def test_missing_today_is_noticed_within_the_hour(self):
        now = datetime.datetime(2026, 12, 22, 20, 3, tzinfo=F.JST)
        self._market(now, fail=lambda iv, key: iv == "1hour" and key == "20261222")
        self.assertFalse(F.htf_state("USD_JPY", "1hour")[2], "当日の1時間足が無いのに、前日の向きを今として出している")

    def test_pause_is_not_called_range(self):
        self.addCleanup(setattr, F, "htf_state", F.htf_state)
        F.htf_state = lambda s, tf: (0, -1, True) if tf == "1hour" else (-1, -1, True)
        v = F.mtf_view("USD_JPY")
        self.assertEqual((v["label"], v["aligned"], v["order"]["1hour"]), ("1h↘下降の一息 / 4h↓下降", 0, -1))


class ExitPolicyTest(RunTestCase):
    """決済ポリシー比較。同じシグナルに対して出口だけ変えたRを並べる。"""

    def setUp(self):
        super().setUp()
        F.MODE = "day"; F.P = F.PARAMS["day"]

    def test_policies_are_produced_for_each_symbol(self):
        st = F.compute_signal_stats("USD_JPY")
        self.assertIsNotNone(st)
        self.assertIn("policies", st)
        for name in F.EXIT_POLICIES:
            self.assertIn(name, st["policies"], f"{name} が出ていない")
            p = st["policies"][name]
            self.assertGreater(p["n"], 0)
            self.assertIsNotNone(p["avg_r"])

    def test_all_policies_share_the_same_entries(self):
        """出口だけの比較なので、母数（エントリー数）は全ポリシーで一致していること。"""
        st = F.compute_signal_stats("EUR_JPY")
        ns = {st["policies"][k]["n"] for k in F.EXIT_POLICIES if k in st["policies"]}
        self.assertEqual(len(ns), 1, f"母数が揃っていない: {ns}")

    def test_tp_sl_policy_only_yields_designed_r(self):
        """TP/SLだけで回したポリシーは +設計RR か -1R しか取らない。"""
        st = F.compute_signal_stats("GBP_JPY")
        p = st["policies"]["tp_sl"]
        self.assertAlmostEqual(p["payoff"], F.P["tsr"], places=2)

    def test_existing_stats_keys_are_unchanged(self):
        st = F.compute_signal_stats("AUD_JPY")
        for k in ("n", "tp_winrate", "hold_tp_min", "hold_sl_min", "stats_ts", "stats_mode"):
            self.assertIn(k, st)

    def test_policies_reach_status_json(self):
        """画面が読むのは status.json なので、pairs に policies が載ること。"""
        F.main()
        st = self.status()
        self.assertTrue(any("policies" in p for p in st["pairs"]),
                        "status.json の pairs に policies が無い（画面に何も出ない）")

    def test_policies_survive_the_stats_cache(self):
        """統計キャッシュ経由でも policies が消えないこと（消えると1時間表示が空になる）。"""
        F.main()
        self.reset_caches()
        F.main()                       # 2回目はキャッシュを使う経路
        st = self.status()
        self.assertTrue(any("policies" in p for p in st["pairs"]),
                        "キャッシュ経由で policies が落ちている")

    def test_backtest_applies_the_live_mtf_filter(self):
        """本番は上位足と逆行するシグナルを通知しない。
        バックテストが同じ条件でないと、届かないシグナルまで混ざって比較の意味が無くなる。"""
        st = F.compute_signal_stats("USD_JPY")
        self.assertIsNotNone(st)
        # 上位足が常に下降なら「買い」は全部見送られ、採用数が減るはず
        real = F.htf_aligned_series
        F.htf_aligned_series = lambda sym, times, days: [-1] * len(times)
        try:
            self.reset_caches()
            blocked_st = F.compute_signal_stats("USD_JPY")
        finally:
            F.htf_aligned_series = real
        self.assertIsNotNone(blocked_st)
        self.assertGreater(blocked_st.get("mtf_blocked", 0), 0, "見送りが記録されていない")
        self.assertLess(blocked_st["n"], st["n"], "フィルタが採用数に効いていない")

    def test_mtf_series_uses_only_completed_bars(self):
        """過去に当てる時は、終値が確定したバーだけを見ること（未来の終値を覗かない）。"""
        times = [i * 900000 for i in range(200)]        # 15分足200本ぶんの時刻
        got = F.htf_aligned_series("USD_JPY", times, 8)
        self.assertEqual(len(got), len(times))
        self.assertTrue(all(v in (-1, 0, 1) for v in got))
        # 先頭は上位足の履歴が足りないので必ず0（判定不能）になる
        self.assertEqual(got[0], 0)

    def test_score_bands_are_reported(self):
        """スコアの強さ別。ここが右肩上がりでなければ、しきい値を動かしても効かない。"""
        st = F.compute_signal_stats("EUR_JPY")
        self.assertIn("bands", st)
        total = sum(b["n"] for b in st["bands"].values())
        self.assertEqual(total, st["policies"]["tp_sl"]["n"],
                         "スコア帯の合計が採用数と一致しない")
        for b in st["bands"].values():
            for name in F.EXIT_POLICIES:
                if name in b:
                    self.assertIsInstance(b[name], float)

    def test_r_summary_math(self):
        rows = [(1.6, 0.0), (1.6, 0.0), (-1.0, 0.0), (-1.0, 0.0), (-1.0, 0.0)]
        s = F._r_summary(rows)
        self.assertEqual(s["n"], 5)
        self.assertEqual(s["winrate"], 40)
        self.assertAlmostEqual(s["payoff"], 1.6, places=2)
        self.assertAlmostEqual(s["avg_r"], 0.04, places=3)
        self.assertAlmostEqual(s["pf"], 3.2/3.0, places=2)
        self.assertLess(s["ci_lo"], s["avg_r"])
        self.assertGreater(s["ci_hi"], s["avg_r"])

    def test_spread_is_deducted(self):
        """往復スプレッドを引くこと。引かないとSLが狭いほど数字が実態より良く出る。"""
        s = F._r_summary([(1.6, 0.1), (-1.0, 0.1)])
        self.assertAlmostEqual(s["avg_r_gross"], 0.3, places=3)
        self.assertAlmostEqual(s["avg_r"], 0.2, places=3)      # 0.3 - 0.1
        self.assertAlmostEqual(s["cost_r"], 0.1, places=3)

    def test_narrow_stop_costs_more(self):
        """実際の集計でもコストが計上され、控除前より必ず悪くなること。"""
        st = F.compute_signal_stats("GBP_JPY")     # スプレッド0.9pipsで最も重い
        p = st["policies"]["tp_sl"]
        self.assertGreater(p["cost_r"], 0, "コストが計上されていない")
        self.assertLess(p["avg_r"], p["avg_r_gross"])


class SpreadCostTest(RunTestCase):
    """スプレッドが1R(SL幅)に占める割合。実測では scalp が0.347Rで、
       勝率が10pt上がっても取り返せない水準だった。黙って通知を出し続けない。"""

    def test_cost_ratio_is_published_per_pair(self):
        F.main()
        for p in self.status()["pairs"]:
            self.assertIsNotNone(p.get("cost_r"), f"{p['symbol']} にコスト比率が無い")
            self.assertGreater(p["cost_r"], 0)

    def test_narrow_stop_mode_warns(self):
        """SL幅が狭すぎるモードでは警告を出すこと。"""
        self.write(F.MODE_FILE, {"mode": "scalp"})     # 1分足＝SLが最も狭い
        F.main()
        self.assertIn("cost", [w["tag"] for w in F._WARNINGS],
                      "コスト過大なのに警告が出ていない")

    def test_wide_stop_mode_is_quiet(self):
        self.write(F.MODE_FILE, {"mode": "swing"})     # 1時間足＝SLが広い
        F.main()
        self.assertNotIn("cost", [w["tag"] for w in F._WARNINGS])


class LongBacktestTest(RunTestCase):
    """長期バックテスト(backtest.py)。判定に優位性があるかを見るための母数を確保する。"""

    def setUp(self):
        super().setUp()
        import backtest
        self.bt = backtest
        self.out = os.path.join(self.dir, "backtest.json")
        self._orig_out = backtest.OUT
        backtest.OUT = self.out
        self.addCleanup(setattr, backtest, "OUT", self._orig_out)
        # 期間を詰めてテストを速く保つ（仕組みの検証が目的）
        self._orig_win = backtest.WINDOWS
        backtest.WINDOWS = {"scalp": (3, 800), "day": (3, 800), "swing": (3, 800)}
        self.addCleanup(setattr, backtest, "WINDOWS", self._orig_win)

    def test_writes_report_with_policies_and_bands(self):
        self.bt.MODES = ["day"]
        self.bt.main()
        d = self.read(self.out)
        self.assertIn("day", d["modes"])
        m = d["modes"]["day"]
        for k in ("days", "n", "policies", "bands", "symbols"):
            self.assertIn(k, m)
        for name in F.EXIT_POLICIES:
            self.assertIn(name, m["policies"])
        self.assertEqual(sum(b["n"] for b in m["bands"].values()),
                         m["policies"]["tp_sl"]["n"], "スコア帯の合計が採用数と合わない")

    def test_report_carries_pooled_atr_bands(self):
        """ツール画面が読む atr_bands が、通貨をまたいで合成された形で出ること。

        件数だけでなく信頼区間まで無いと「値幅が広い方が勝てる」の判定ができない。"""
        self.bt.MODES = ["day"]
        self.bt.main()
        m = self.read(self.out)["modes"]["day"]
        ab = m.get("atr_bands")
        self.assertTrue(ab, "atr_bands が無い")
        labels = [lab for _, lab in F.ATR_REGIME_BANDS]
        for name, row in ab.items():
            self.assertIn(name, labels)
            for pol in F.EXIT_POLICIES:
                if pol in row:
                    for k in ("n", "avg_r", "ci_lo", "ci_hi", "cost_r"):
                        self.assertIn(k, row[pol], f"{name}/{pol} に {k} が無い")
        self.assertEqual(sum(r["n"] for r in ab.values()) + m["atr_bands_warmup"],
                         m["policies"]["tp_sl"]["n"],
                         "値幅帯の合計＋区分なしが採用数と合わない（黙って消えている）")
        # 通貨別にも残っていること（1通貨だけで出ている差を見抜くために必要）
        per = [v for v in m["symbols"].values() if v.get("atr_bands")]
        self.assertTrue(per, "通貨別の atr_bands が落ちている")

    def test_sample_is_larger_than_the_5min_stats(self):
        """長期検証の母数が、通常統計(直近8日)より多いこと。これが導入の目的。"""
        self.bt.WINDOWS = {"day": (12, 3000)}
        self.bt.MODES = ["day"]
        self.bt.main()
        deep = self.read(self.out)["modes"]["day"]["n"]
        self.reset_caches()
        F.MODE = "day"; F.P = F.PARAMS["day"]
        F.STATS_DAYS = {"day": 8}; F.STATS_MAX_BARS = {"day": 1000}
        short = sum((F.compute_signal_stats(s) or {}).get("n", 0) for s in F.SYMBOLS)
        self.assertGreater(deep, short, f"母数が増えていない（長期{deep} vs 通常{short}）")

    def test_engine_globals_are_restored_per_mode(self):
        """モードごとに TECH_W/FUND_W を本番と同じ値に合わせること。"""
        self.bt.MODES = ["swing"]
        self.bt.run_mode("swing")
        self.assertEqual((F.TECH_W, F.FUND_W), (0.45, 0.55))
        self.bt.run_mode("day")
        self.assertEqual((F.TECH_W, F.FUND_W), (0.85, 0.15))

    def test_pooled_ci_matches_the_raw_data(self):
        """通貨をまたいだ信頼区間が、生データから直接計算したものと一致すること
        （各通貨の区間を平均するだけでは正しくない）。"""
        import random
        rnd = random.Random(5)
        groups, allrows = [], []
        for _ in range(4):
            rows = [(rnd.choice([1.6, -1.0]), 0.05) for _ in range(120)]
            groups.append(F._r_summary(rows)); allrows += rows
        pooled = self.bt.pool_summary(groups)
        direct = F._r_summary(allrows)
        self.assertEqual(pooled["n"], direct["n"])
        self.assertAlmostEqual(pooled["avg_r"], direct["avg_r"], places=3)
        self.assertAlmostEqual(pooled["ci_lo"], direct["ci_lo"], places=2)
        self.assertAlmostEqual(pooled["ci_hi"], direct["ci_hi"], places=2)

    def test_report_carries_cost_and_ci(self):
        self.bt.MODES = ["day"]
        self.bt.main()
        pol = self.read(self.out)["modes"]["day"]["policies"]["tp_sl"]
        for k in ("cost_r", "ci_lo", "ci_hi", "avg_r_gross"):
            self.assertIn(k, pol, f"{k} が集計で落ちている")
        self.assertLessEqual(pol["ci_lo"], pol["avg_r"])
        self.assertGreaterEqual(pol["ci_hi"], pol["avg_r"])

    def test_threshold_sweep_changes_the_entry_set(self):
        """しきい値を上げれば採用数は必ず減る（事後の切り分けではなく運用ルールとして効く）。"""
        F.MODE = "day"; F.P = F.PARAMS["day"]
        low = F.compute_signal_stats("USD_JPY", th_override=0.40)
        self.reset_caches()
        high = F.compute_signal_stats("USD_JPY", th_override=0.70)
        self.assertIsNotNone(low, "基準のしきい値で採用が0だとこの検証が成立しない")
        # 件数が下限(8件)を割ると None が返る。それも「減った」に含める。
        high_n = high["n"] if high else 0
        self.assertLess(high_n, low["n"], "しきい値を上げても採用数が減っていない")
        if high:
            self.assertEqual(high["th"], 0.7)

    def test_entry_range_splits_without_overlap(self):
        """前半・後半で分けた採用数の合計が、全体とおおむね一致すること。"""
        F.MODE = "day"; F.P = F.PARAMS["day"]
        whole = F.compute_signal_stats("EUR_JPY")
        self.reset_caches()
        a = F.compute_signal_stats("EUR_JPY", entry_range=(0.0, 0.5))
        self.reset_caches()
        b = F.compute_signal_stats("EUR_JPY", entry_range=(0.5, 1.0))
        self.assertIsNotNone(whole)
        got = (a["n"] if a else 0) + (b["n"] if b else 0)
        # 境界をまたぐ1トレードぶんのズレは許容する
        self.assertLessEqual(abs(got - whole["n"]), 3, f"分割の合計が合わない {got} vs {whole['n']}")

    def test_holdout_reports_both_halves(self):
        """前半で選んだしきい値を後半で検証した結果が両方載ること。"""
        self.bt.MODES = ["day"]
        h = self.bt.holdout("day")
        if h is None:
            self.skipTest("母数が足りずホールドアウトを作れない")
        self.assertIn("best_th", h)
        self.assertIn("first_half", h)
        self.assertIn("second_half", h)
        self.assertIn(h["best_th"], self.bt.SWEEP_TH)

    def test_report_includes_sweep_and_coverage(self):
        self.bt.MODES = ["day"]
        self.bt.main()
        m = self.read(self.out)["modes"]["day"]
        self.assertIn("sweep", m)
        self.assertIn("days_covered", m)
        self.assertGreater(m["days_covered"], 0)
        ths = [r["th"] for r in m["sweep"]]
        self.assertEqual(ths, sorted(ths), "しきい値の並びが昇順でない")

    def test_same_interval_modes_reuse_klines(self):
        """day と mtf は同じ15分足を使う。モードを変えても取り直さないこと。
        取り直すと1回の実行が30分のタイムアウトを超える（実際に打ち切られた）。"""
        self.bt.WINDOWS = {"day": (3, 800), "mtf": (3, 800)}
        self.bt.run_mode("day")
        after_day = mock_api.CALLS["klines"]
        self.bt.run_mode("mtf")
        after_mtf = mock_api.CALLS["klines"]
        self.assertEqual(after_mtf, after_day,
                         f"同じ足なのに取り直している（+{after_mtf-after_day}回）")

    def test_unfetched_interval_is_fetched(self):
        """まだ取っていない足のモードは、きちんと取りに行くこと。
        （swingの1時間足は day が上位足フィルタ用に既に取っているため、
        ここでは day が触らない1分足のscalpで確かめる）"""
        self.bt.WINDOWS = {"day": (3, 800), "scalp": (3, 800)}
        self.bt.run_mode("day")
        after_day = mock_api.CALLS["klines"]
        self.assertNotIn("1min", {k[1] for k in F._KLINE_DAY_CACHE},
                         "dayが1分足を取っている（前提が崩れている）")
        self.bt.run_mode("scalp")
        self.assertGreater(mock_api.CALLS["klines"], after_day,
                           "未取得の足なのに取得していない")

    def test_cache_separates_intervals(self):
        """足ごとに別のキーで持つこと（混ざると別の足のデータを使ってしまう）。"""
        self.bt.WINDOWS = {"day": (3, 800)}
        self.bt.run_mode("day")
        got = {k[1] for k in F._KLINE_DAY_CACHE}
        self.assertIn("15min", got)      # 本体
        self.assertIn("1hour", got)      # 上位足フィルタ
        self.assertIn("4hour", got)

    def test_series_cache_is_keyed_by_mode(self):
        """足が同じでも、モードが違えば別の系列として扱うこと。"""
        self.reset_caches()
        F.STATS_DAYS = {m: 3 for m in F.PARAMS}
        F.STATS_MAX_BARS = {m: 800 for m in F.PARAMS}
        with F.use_mode("day"):
            F.compute_signal_stats("USD_JPY")
        keys_day = set(F._SERIES_CACHE)
        with F.use_mode("mtf"):
            F.compute_signal_stats("USD_JPY")
        added = set(F._SERIES_CACHE) - keys_day
        self.assertTrue(added, "モードが違うのに同じ系列を使い回している")

    def test_failure_keeps_previous_report(self):
        """集計できない時に既存のレポートを壊さないこと。"""
        self.write(self.out, {"keep": True})
        self.bt.MODES = ["day"]
        mock_api.fail_mode = lambda url, params: mock_api.Resp({}) if url.endswith("/klines") else None
        with self.assertRaises(SystemExit):
            self.bt.main()
        self.assertTrue(self.read(self.out).get("keep"), "既存レポートが壊された")


class StrategyCompareTest(RunTestCase):
    """判定ロジック候補の比較。指標の調整ではなく構造の違う仮説を同じ手順で比べる。"""

    def setUp(self):
        super().setUp()
        import strategies
        self.S = strategies
        self.S.WINDOWS = {"day": (3, 800), "swing": (3, 800)}
        F.MODE = "day"; F.P = F.PARAMS["day"]
        # 模擬データは日付ごとに変わるので、実行した日によって結果が揺れる（12/5 に対照群のテストが落ちた）。
        # 検証装置の確かめなので、使う日付を固定して毎回同じデータで見る
        F.STATS_END = datetime.date(2026, 12, 3)
        self.addCleanup(setattr, F, "STATS_END", None)

    def test_rule_hook_changes_the_entry_set(self):
        """差し替えたルールが実際にエントリーを決めていること。"""
        never = F.compute_signal_stats("USD_JPY", rule=lambda ctx, i: None)
        self.assertIsNone(never, "エントリーしないルールなのに結果が出た")
        always = F.compute_signal_stats("USD_JPY", rule=lambda ctx, i: "買い")
        base = F.compute_signal_stats("USD_JPY")
        self.assertIsNotNone(always)
        self.assertGreater(always["n"], (base or {}).get("n", 0),
                           "毎バー買うルールが現行より少ないのはおかしい")

    def test_inverse_rule_flips_every_side(self):
        seen = []
        def spy(ctx, i):
            s = self.S.rule_current(ctx, i)
            inv = self.S.rule_inverse(ctx, i)
            if s:
                seen.append((s, inv))
            return None
        F.compute_signal_stats("USD_JPY", rule=spy)
        self.assertTrue(seen, "現行ルールが1度も成立していない")
        for a, b in seen:
            self.assertNotEqual(a, b)
            self.assertIn(b, ("買い", "売り"))

    def test_random_control_lands_near_minus_cost(self):
        """対照群（無作為エントリー）が『-スプレッド』付近に出ること。
        ここがズレると検証装置そのものが信用できない。"""
        rule = self.S.make_random_rule(0.05, seed=3)
        parts = []
        for sym in F.SYMBOLS:
            st = F.compute_signal_stats(sym, rule=rule)
            if st and st.get("policies", {}).get("advice"):
                parts.append(st["policies"]["advice"])
        if not parts:
            self.skipTest("母数不足")
        from backtest import pool_summary
        agg = pool_summary(parts)
        cost = sum(p["cost_r"] * p["n"] for p in parts) / sum(p["n"] for p in parts)
        # 無作為なら期待Rは -コスト。信頼区間がそこを含んでいれば装置は妥当。
        # 模擬データは日付で変わるので、95%区間のままだと約5%の日に偶然外れてテストが揺れる
        # （2026-11-04に実際に落ちた）。99%区間（95%区間の2.58/1.96倍）で見る。
        half = (agg["ci_hi"] - agg["ci_lo"]) / 2 * (2.58 / 1.96)
        mean = (agg["ci_hi"] + agg["ci_lo"]) / 2
        self.assertLessEqual(mean - half, -cost)
        self.assertGreaterEqual(mean + half, -cost)

    def test_noise_floor_brackets_the_control(self):
        """ノイズの範囲が、単発の対照群の結果を含むこと。
        候補は0を超えたかではなく、この範囲の上端を超えたかで判断する。"""
        nf = self.S.noise_floor("day", 0.05, seeds=6)
        if nf is None:
            self.skipTest("母数不足")
        self.assertGreaterEqual(nf["max"], nf["median"])
        self.assertGreaterEqual(nf["median"], nf["min"])
        one = self.S.evaluate(self.S.make_random_rule(0.05, 1000), "day")
        if one:
            self.assertGreaterEqual(nf["max"], one["avg_r"])
            self.assertLessEqual(nf["min"], one["avg_r"])

    def test_stop_width_sweep_lowers_cost_ratio(self):
        """SL幅を広げればスプレッドが1Rに占める割合は必ず下がること。
        素の優位性がコストと同程度しかない時に、唯一動かせるのがここ。"""
        rows = self.S.stop_width_sweep("day", self.S.rule_current, mults=(1.0, 3.0))
        if len(rows) < 2:
            self.skipTest("母数不足")
        self.assertLess(rows[-1]["cost_r"], rows[0]["cost_r"],
                        "SLを広げてもコスト比率が下がっていない")
        self.assertEqual(F.P, F.PARAMS["day"], "設定が元に戻っていない")

    def test_all_rules_run_without_error(self):
        for key, (rule, label) in self.S.RULES.items():
            with self.subTest(rule=key):
                F.compute_signal_stats("USD_JPY", rule=rule)   # 例外が出ないこと


class MixedModeTest(RunTestCase):
    """デイとスイングの併用。保有ポジションは『建てたときのモード』で評価すること。
       ここを取り違えると、スイング建玉が15分足のATRで測られ、含み益の評価が
       約2.9倍に膨らんでトレール利確が本来より早く発火する。"""

    def _pos(self, mode, entry=158.0):
        return {"id": "m1", "symbol": "USD_JPY", "side": "long", "entry": entry,
                "lot": 10000, "tp_pips": 200, "sl_pips": 100, "status": "open",
                "mode": mode}

    def test_atr_used_matches_the_position_mode(self):
        """含み益は『その建玉のモードのATR』で割られること。

        どちらのATRが大きいかは相場次第なので大小関係は見ない。
        profit_atr が profit / そのモードのATR に一致するかを直接確かめる。"""
        F.MODE = "day"; F.P = F.PARAMS["day"]
        tk = {"USD_JPY": {"bid": 159.0, "ask": 159.005}}
        entry, cur = 158.0, 159.0
        got = {}
        for mode in ("day", "swing"):
            self.reset_caches()
            with F.use_mode(mode):
                sc = F.score_pair("USD_JPY")
                adv = F.position_advice(self._pos(mode, entry), tk, sc, None)
            self.assertIsNotNone(adv, f"{mode} で判定できない")
            self.assertAlmostEqual(
                adv["profit_atr"], round((cur - entry) / sc["atr"], 2), places=2,
                msg=f"{mode} の建玉が {mode} 以外のATRで測られている")
            got[mode] = adv["profit_atr"]
        self.assertNotEqual(got["day"], got["swing"],
                            "モードが違うのに同じ物差しで測っている")

    def test_check_positions_uses_each_position_mode(self):
        self.write(F.POSITIONS_FILE, {"positions": [self._pos("swing")]})
        F.MODE = "day"; F.P = F.PARAMS["day"]
        F.main()
        op = self.status()["open_positions"]
        self.assertTrue(op, "保有ポジションが出ていない")
        self.assertEqual(op[0].get("mode"), "swing",
                         "評価に使われたモードが記録されていない/取り違えている")

    def test_auto_levels_use_the_position_mode(self):
        """auto指定の建玉は、そのモードの足のATRでTP/SLが決まること。"""
        widths = {}
        for mode in ("day", "swing"):
            self.reset_caches()
            data = {"positions": [{"id": "a1", "symbol": "USD_JPY", "side": "long",
                                   "entry": 158.0, "lot": 10000, "auto": True,
                                   "status": "open", "mode": mode}]}
            F.MODE = "day"; F.P = F.PARAMS["day"]
            msgs, changed = F.auto_set_levels(data)
            self.assertTrue(changed, f"{mode} でレベルが設定されない")
            widths[mode] = data["positions"][0]["sl_pips"]
        self.assertGreater(widths["swing"], widths["day"],
                           "スイングのSLがデイより広くない（足を取り違えている）")

    def test_globals_are_restored_after_use_mode(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        with F.use_mode("swing"):
            self.assertEqual(F.MODE, "swing")
            self.assertEqual(F.P["interval"], "1hour")
        self.assertEqual(F.MODE, "day")
        self.assertEqual(F.P["interval"], "15min")

    def test_unknown_mode_falls_back(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        with F.use_mode("nonexistent"):
            self.assertEqual(F.MODE, "day")
        self.assertEqual(F.pos_mode({"mode": "bogus"}), "day")
        self.assertEqual(F.pos_mode({"entry_mode": "swing"}), "swing")


class MtfModeTest(RunTestCase):
    """上位足で方向を決め、短期の押し目/戻りで入るモード。デイとスイングの併用形。"""

    def setUp(self):
        super().setUp()
        self.write(F.MODE_FILE, {"mode": "mtf"})

    def test_entry_rule_follows_upper_timeframe(self):
        lo, hi = F.MTF_PULLBACK_RSI
        with F.use_mode("mtf"):
            # 上位足が上昇なら、押し目(RSI低)だけ買う
            self.assertEqual(F.entry_side("USD_JPY", 0.0, lo - 1, 0.4, aligned=1), "買い")
            self.assertIsNone(F.entry_side("USD_JPY", 0.0, hi, 0.4, aligned=1))
            # 上位足が下降なら、戻り(RSI高)だけ売る
            self.assertEqual(F.entry_side("USD_JPY", 0.0, hi + 1, 0.4, aligned=-1), "売り")
            self.assertIsNone(F.entry_side("USD_JPY", 0.0, lo, 0.4, aligned=-1))
            # 上位足がレンジなら入らない
            self.assertIsNone(F.entry_side("USD_JPY", 0.0, lo - 1, 0.4, aligned=0))

    def test_score_rule_is_unchanged_for_other_modes(self):
        with F.use_mode("day"):
            self.assertEqual(F.entry_side("USD_JPY", 0.5, 50, 0.4), "買い")
            self.assertEqual(F.entry_side("USD_JPY", -0.5, 50, 0.4), "売り")
            self.assertIsNone(F.entry_side("USD_JPY", 0.1, 50, 0.4))

    def test_stop_is_wider_than_day(self):
        self.assertGreater(F.PARAMS["mtf"]["slm"], F.PARAMS["day"]["slm"],
                           "SL幅がデイより広くない（コスト比率を下げる狙いが効かない）")

    def test_runs_end_to_end(self):
        F.main()
        st = self.status()
        self.assertEqual(st["mode"], "mtf")
        self.assertEqual(len(st["pairs"]), len(F.SYMBOLS))


class StatsModeTest(RunTestCase):
    """統計はモードごとに独立していること。
       混ざると『想定保有4.5時間』のところに別モードの60分が表示される。"""

    def test_every_mode_has_a_stats_window(self):
        """全モードに統計期間の定義があること。無いと既定3日になり、
        シグナル頻度の低いモードは最低件数に届かず統計が作れない。"""
        for m in F.PARAMS:
            self.assertIn(m, F.STATS_DAYS, f"{m} の統計期間が未定義")
            self.assertIn(m, F.STATS_MAX_BARS, f"{m} の上限本数が未定義")

    def test_mtf_window_is_long_enough(self):
        """mtfは1通貨あたり1日0.7件程度。最低8件に届く期間があること。"""
        self.assertGreaterEqual(F.STATS_DAYS["mtf"], 20,
                                "mtfの統計期間が短すぎて統計が作れない")

    def test_other_mode_stats_are_not_reused(self):
        """前のモードの統計を引き継がないこと。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        prev = {"USD_JPY": {"n": 30, "tp_winrate": 20, "hold_tp_min": 60,
                            "hold_sl_min": 82, "stats_ts": 10**12, "stats_mode": "day"}}
        got = F.gather_stats(prev)
        self.assertIsNot(got.get("USD_JPY"), prev["USD_JPY"],
                         "別モード(day)の統計をそのまま使っている")
        if got.get("USD_JPY"):
            self.assertEqual(got["USD_JPY"]["stats_mode"], "mtf")

    def test_same_mode_stats_are_reused(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        import datetime
        now = int(datetime.datetime.now(F.JST).timestamp())
        prev = {s: {"n": 30, "tp_winrate": 40, "hold_tp_min": 60, "hold_sl_min": 80,
                    "stats_ts": now, "stats_mode": "day"} for s in F.SYMBOLS}
        got = F.gather_stats(prev)
        self.assertEqual(got["USD_JPY"], prev["USD_JPY"], "同じモードの新しい統計を捨てている")

    def test_status_never_shows_foreign_mode_stats(self):
        self.write(F.MODE_FILE, {"mode": "mtf"})
        F.main()
        for p in self.status()["pairs"]:
            if p.get("stats_mode") is not None:
                self.assertEqual(p["stats_mode"], "mtf",
                                 f"{p['symbol']} に別モードの統計が出ている")


class HoldAlignmentTest(RunTestCase):
    """保有中の判定は『入った根拠』で見ること。
       mtfは押し目/戻り（RSIが低い/高い）で入るので短期スコアは構造的に低い。
       スコアで判定すると、実測1,688件の100%が入った瞬間に『弱化』、
       79%が『逆シグナル』扱いになっていた。"""

    def test_mtf_uses_upper_timeframe_not_score(self):
        with F.use_mode("mtf"):
            # スコアがどれだけ低くても、上位足が順方向なら「継続」
            self.assertEqual(F.hold_alignment("USD_JPY", {"score": -0.9}, 1, aligned=1), 1)
            # 上位足が逆行したら「逆シグナル」
            self.assertEqual(F.hold_alignment("USD_JPY", {"score": 0.9}, 1, aligned=-1), -1)
            # レンジは中立
            self.assertEqual(F.hold_alignment("USD_JPY", {"score": 0.9}, 1, aligned=0), 0)

    def test_other_modes_still_use_score(self):
        with F.use_mode("day"):
            self.assertAlmostEqual(F.hold_alignment("USD_JPY", {"score": 0.6}, 1), 0.6)
            self.assertAlmostEqual(F.hold_alignment("USD_JPY", {"score": 0.6}, -1), -0.6)

    def test_mtf_entry_is_not_flagged_as_weak(self):
        """mtfのエントリー条件を満たす場面が、そのまま弱化扱いにならないこと。"""
        with F.use_mode("mtf"):
            th = F.P["th"]
            # 上位足が上昇＝入った根拠が生きている
            a = F.hold_alignment("USD_JPY", {"score": -0.4}, 1, aligned=1)
            self.assertGreaterEqual(a, th, "入った直後なのに弱化扱いになっている")
            self.assertGreater(a, -F.ADV_OPP, "入った直後なのに逆シグナル扱いになっている")

    def test_short_side_is_symmetric(self):
        with F.use_mode("mtf"):
            self.assertEqual(F.hold_alignment("USD_JPY", {"score": 0}, -1, aligned=-1), 1)
            self.assertEqual(F.hold_alignment("USD_JPY", {"score": 0}, -1, aligned=1), -1)


class RiskGuardTest(RunTestCase):
    """併用は件数が増えるぶんリスクが積み上がる。重ね持ちと総量を止める。"""

    def _hold(self, sym, side="long"):
        self.write(F.POSITIONS_FILE, {"positions": [
            {"id": "h1", "symbol": sym, "side": side, "entry": 159.0, "lot": 10000,
             "tp_pips": 20, "sl_pips": 10, "status": "open", "mode": "day"}]})

    def test_duplicate_direction_is_blocked(self):
        """同じ通貨・同じ方向を既に持っていたら、その向きのシグナルは出さない。"""
        self._hold("USD_JPY", "long")
        data = F.load_positions()
        held = F.held_directions(data)
        self.assertIn(("USD_JPY", "買い"), held)
        self.assertNotIn(("USD_JPY", "売り"), held)

    def test_open_risk_is_summed(self):
        self._hold("USD_JPY")
        # SL10pips × 10,000通貨 = 0.10円 × 10,000 = 1,000円
        self.assertAlmostEqual(F.open_risk_yen(F.load_positions()), 1000.0, places=1)

    def test_risk_cap_suppresses_new_signals(self):
        self._hold("USD_JPY")
        F.ACCOUNT_JPY = 10000; F.RISK_CAP_PCT = 5      # 上限500円 < 保有1,000円
        try:
            F.main()
            st = self.status()
            self.assertTrue(st["risk"]["full"], "上限到達が記録されていない")
            self.assertTrue(all(p["signal"] is None for p in st["pairs"]),
                            "上限到達なのに新規シグナルが出ている")
            self.assertIn("risk-cap", [w["tag"] for w in F._WARNINGS])
        finally:
            F.ACCOUNT_JPY = 0

    def test_no_cap_when_account_unset(self):
        self._hold("USD_JPY")
        F.ACCOUNT_JPY = 0
        F.main()
        self.assertFalse(self.status()["risk"]["full"])


class MfeTest(RunTestCase):
    def test_peak_includes_current_price_on_first_evaluation(self):
        """初回評価でも現在値を最高益に取り込む（トレール利確の押し戻し量がズレる）。"""
        F._OHLC_CACHE["USD_JPY"] = [(159.0, 159.0, 159.0)] * 5
        adv = F.position_advice(
            {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 158.0,
             "lot": 10000, "tp_pips": 100, "sl_pips": 100},
            {"USD_JPY": {"bid": 159.0, "ask": 159.005}},
            {"atr": 0.5, "score": 0.05, "rsi": 55, "adx": 25}, None)
        self.assertAlmostEqual(adv["mfe"], 159.0, places=3)


class AtrRegimeTest(unittest.TestCase):
    """値幅(ATR)レジームの区分。ここが未来を覗くと『広い時は勝てる』が自明に出てしまう。"""

    def test_percentile_uses_only_past_and_current_bars(self):
        """あるバーのパーセンタイルが、それ以降のATRに一切左右されないこと。"""
        rnd = random.Random(7)
        base = [abs(rnd.gauss(0.1, 0.03)) for _ in range(300)]
        a = F._atr_pct_series(base)
        # 後半を極端な値に差し替えても、前半の値は変わらないはず
        tail = base[:150] + [9.9] * 150
        b = F._atr_pct_series(tail)
        self.assertEqual(a[:150], b[:150], "未来のATRが過去のパーセンタイルを動かしている")

    def test_percentile_matches_a_direct_count(self):
        base = [float(i % 50) + 1 for i in range(260)]
        got = F._atr_pct_series(base, win=100)
        for i in (120, 200, 259):
            w = base[max(0, i - 99):i + 1]
            want = sum(1 for v in w if v <= base[i]) / len(w) * 100
            self.assertAlmostEqual(got[i], want, places=9)

    def test_warmup_bars_have_no_band(self):
        got = F._atr_pct_series([0.1] * 20)
        self.assertTrue(all(v is None for v in got), "本数不足なのに区分を付けている")
        self.assertIsNone(F._atr_band(None))

    def test_bands_cover_the_whole_range_in_order(self):
        self.assertEqual(F._atr_band(0.0), "閑散(〜20%)")
        self.assertEqual(F._atr_band(19.9), "閑散(〜20%)")
        self.assertEqual(F._atr_band(20.0), "適正(20〜80%)")
        self.assertEqual(F._atr_band(79.9), "適正(20〜80%)")
        self.assertEqual(F._atr_band(80.0), "拡大(80〜95%)")
        self.assertEqual(F._atr_band(94.9), "拡大(80〜95%)")
        self.assertEqual(F._atr_band(95.0), "クライマックス(95%〜)")
        self.assertEqual(F._atr_band(100.0), "クライマックス(95%〜)")


class AtrBandStatsTest(RunTestCase):
    def test_stats_report_atr_bands_with_confidence_intervals(self):
        """画面とツールが読む atr_bands が、期待Rと信頼区間まで揃って出ること。"""
        F.MODE = "day"; F.P = F.PARAMS["day"]
        st = F.compute_signal_stats("USD_JPY")
        self.assertIsNotNone(st, "統計が取れない（前提が崩れている）")
        ab = st.get("atr_bands")
        self.assertTrue(ab, "atr_bands が無い＝レジーム別の検証ができない")
        labels = [lab for _, lab in F.ATR_REGIME_BANDS]
        for name, row in ab.items():
            self.assertIn(name, labels, f"未知の区分: {name}")
            self.assertGreater(row["n"], 0)
            for pol in F.EXIT_POLICIES:
                if pol in row:
                    for k in ("n", "winrate", "avg_r", "cost_r", "sd", "ci_lo", "ci_hi"):
                        self.assertIn(k, row[pol], f"{name}/{pol} に {k} が無い")
                    self.assertLessEqual(row[pol]["ci_lo"], row[pol]["avg_r"])
                    self.assertLessEqual(row[pol]["avg_r"], row[pol]["ci_hi"])
        # 件数は全て説明が付くこと（どこかで黙って消えていないこと）
        total = sum(r["n"] for r in ab.values())
        self.assertEqual(total + st["atr_bands_warmup"], st["n"],
                         "レジーム別の件数合計＋区分なしが全体と合わない")


class NotifyFailureVisibilityTest(RunTestCase):
    """通知が送れなかったことを画面から見えるようにする。

    以前は stderr に出すだけで status.json にも画面にも出ず、
    「通知が来ない」の原因を追う手がかりが無かった。
    さらにLINEはHTTPステータスを見ておらず、401でも成功扱いだった。
    """

    def setUp(self):
        super().setUp()
        # 実際の送信処理を検証したいので、基底クラスの差し替えを本物に戻す
        F.notify_line = self.real_notify_line
        os.environ["LINE_CHANNEL_ACCESS_TOKEN"] = "dummy"
        self.addCleanup(os.environ.pop, "LINE_CHANNEL_ACCESS_TOKEN", None)

    def test_line_rejection_is_surfaced(self):
        """LINEが4xxを返したら「送れていない」と分かること。"""
        class Resp:
            status_code = 401
            text = '{"message":"Invalid access token"}'
        F.requests.post = lambda *a, **k: Resp()
        self.addCleanup(lambda: F.requests.__dict__.pop("post", None))
        ok = F.notify_line("test")
        self.assertFalse(ok, "4xxなのに送信成功として扱っている")
        msgs = " ".join(w["msg"] for w in F._WARNINGS)
        self.assertIn("401", msgs, "拒否されたことが警告に残っていない")

    def test_line_exception_is_surfaced(self):
        def boom(*a, **k):
            raise RuntimeError("network down")
        F.requests.post = boom
        self.addCleanup(lambda: F.requests.__dict__.pop("post", None))
        self.assertFalse(F.notify_line("test"))
        self.assertTrue(any(w.get("tag") == "line-send" for w in F._WARNINGS),
                        "送信失敗が警告に残っていない")

    def test_warnings_raised_after_status_is_written_still_reach_the_screen(self):
        """通知の送信は status.json を書いた後。そこで出た警告も画面に届くこと。"""
        F.main()
        before = [w["msg"] for w in (self.status().get("warnings") or [])]
        self.assertFalse(any("メール送信失敗" in m for m in before), "前提が崩れている")
        F.warn("メール送信失敗: テスト", tag="mail-send")
        F.flush_warnings_to_status()
        msgs = [w["msg"] for w in (self.status().get("warnings") or [])]
        self.assertTrue(any("メール送信失敗" in m for m in msgs),
                        "書き込み後に出た警告が status.json に届いていない")

    def test_flush_keeps_the_rest_of_status_intact(self):
        """警告の書き戻しで、画面が読む他の内容を壊さないこと。"""
        F.main()
        before = self.status()
        F.warn("LINE送信が拒否されました (HTTP 429)", tag="line-send")
        F.flush_warnings_to_status()
        after = self.status()
        for k in ("pairs", "open_positions", "generated_at", "mode"):
            self.assertEqual(before.get(k), after.get(k), f"{k} が書き換わっている")


class PullbackSweepTest(RunTestCase):
    """mtfの押し目/戻りRSI基準を検証できること。

    mtfの entry_side は th を見ないため、既存のしきい値スイープでは
    エントリー地点が1つも変わらない（6通りとも同じ結果になる）。
    「60が適切か」を測る手段が無かった。
    """

    def setUp(self):
        super().setUp()
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]

    def test_score_threshold_does_not_move_mtf_entries(self):
        """前提の確認: mtfでは th を振っても判定が変わらない。"""
        for th in (0.40, 0.90):
            self.assertEqual(F.entry_side("USD_JPY", 0.0, 65.0, th, aligned=-1), "売り")
            self.assertEqual(F.entry_side("USD_JPY", 0.99, 50.0, th, aligned=-1), None)

    def test_pullback_override_moves_entries(self):
        """RSI基準を振ると判定が変わること（これが検証の対象）。"""
        # RSI55 は既定(60)では入らないが、(45,55) なら売りになる
        self.assertIsNone(F.entry_side("USD_JPY", 0.0, 55.0, 0.40, aligned=-1))
        self.assertEqual(
            F.entry_side("USD_JPY", 0.0, 55.0, 0.40, aligned=-1, pullback=(45, 55)), "売り")
        # 厳しくすると既定で入る場面が消える
        self.assertEqual(F.entry_side("USD_JPY", 0.0, 61.0, 0.40, aligned=-1), "売り")
        self.assertIsNone(
            F.entry_side("USD_JPY", 0.0, 61.0, 0.40, aligned=-1, pullback=(30, 70)))

    def test_override_does_not_leak_into_live_settings(self):
        """検証用の差し替えが運用値を書き換えないこと。"""
        before = tuple(F.MTF_PULLBACK_RSI)
        F.entry_side("USD_JPY", 0.0, 55.0, 0.40, aligned=-1, pullback=(45, 55))
        self.assertEqual(tuple(F.MTF_PULLBACK_RSI), before)

    def test_stats_record_which_setting_produced_them(self):
        """どの基準で出た数字かが結果に残ること（後から取り違えないため）。"""
        st = F.compute_signal_stats("USD_JPY", pullback_override=(45, 55))
        if st is None:
            self.skipTest("この足では母数が足りない")
        self.assertEqual(st["pullback"], [45, 55])

    def test_loosening_the_band_never_reduces_entries(self):
        """基準を緩めれば件数は増えこそすれ減らないこと（振り方の向きの確認）。"""
        counts = {}
        for pb in ((30, 70), (40, 60), (48, 52)):
            st = F.compute_signal_stats("USD_JPY", pullback_override=pb)
            counts[pb] = st["n"] if st else 0
        self.assertLessEqual(counts[(30, 70)], counts[(40, 60)])
        self.assertLessEqual(counts[(40, 60)], counts[(48, 52)])


class MtfNotificationTest(RunTestCase):
    """mtfの通知文が、方向と矛盾して見えないこと。

    mtfは上位足の方向へ短期の逆行を狙うので、売りシグナルでもスコアは
    プラスになり理由欄に上昇材料が並ぶ。断り書きが無いと受け手には
    「買い材料しかないのに売れと言われた」としか読めない。
    """

    def _force_mtf_signal(self):
        """mtfの売りが必ず1本立つ状態を作る。

        検証したいのは通知の文面であってエントリー条件ではない。
        モックの値動き任せにするとシグナルが出ずテストが素通りするので、
        上位足の向きだけを固定して確実に成立させる。"""
        self.write(F.MODE_FILE, {"mode": "mtf"})
        # 差し替える前に本物を保存する（後で保存すると差し替え後の関数が
        # 「元の値」として残り、この差し替えが他のテストへ漏れる）
        self.addCleanup(setattr, F, "entry_side", F.entry_side)
        self.addCleanup(setattr, F, "mtf_view", F.mtf_view)
        # USD_JPY は基底のテスト建玉（買い）があるので、両建て回避で止まる。
        # 保有していない通貨でシグナルを立てる。
        F.entry_side = lambda sym, total, rv, th, aligned=None, pullback=None: (
            "売り" if sym == "EUR_JPY" else None)
        F.mtf_view = lambda sym: {"1hour": -1, "4hour": -1,
                                  "label": "1h↓下降 / 4h↓下降", "aligned": -1}

    def test_pullback_notice_explains_the_entry_condition(self):
        self._force_mtf_signal()
        F.main()
        self.assertEqual(self.status()["mode"], "mtf", "前提: mtfで動いていること")
        bodies = [b for _, b in self.sent["mail"] if "エントリー目安" in b]
        self.assertTrue(bodies, "エントリー通知が出ていない（前提が崩れている）")
        for b in bodies:
            self.assertTrue("押し目買い" in b or "戻り売り" in b,
                            "何を待って入ったのかが書かれていない")
            self.assertIn("で入る設定", b, "入る条件（RSI基準）が書かれていない")
            self.assertIn("仕様どおり", b, "スコアが逆に見える件の断りが無い")
            self.assertNotIn("強シグナル", b, "mtfで意味を持たないスコア強弱を出している")
            self.assertNotIn("低スコアほど成績が悪い", b,
                             "mtfではスコアが判定に使われていないのに警告している")

    def test_other_modes_keep_the_score_based_wording(self):
        # モックの値動き任せだとシグナルが出ない日があり、skipされて何も
        # 検証していなかった。確実に1本立てる。
        self.write(F.MODE_FILE, {"mode": "day"})
        self.write(F.POSITIONS_FILE, {"positions": []})
        self.addCleanup(setattr, F, "entry_side", F.entry_side)
        F.entry_side = lambda sym, total, rv, th, aligned=None, pullback=None: (
            "買い" if sym == "USD_JPY" else None)
        # スプレッド/SL幅の見送りも外す。モックのATRは実行時刻で変わり、SL幅が数pipsまで
        # 縮む時間帯には「スプレッドが広すぎる」で通知そのものが出なくなる（文面の検証にならない）。
        self.addCleanup(setattr, F, "spread_blocks_entry", F.spread_blocks_entry)
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.main()
        self.assertEqual(self.status()["mode"], "day", "前提: dayで動いていること")
        bodies = [b for _, b in self.sent["mail"] if "エントリー目安" in b]
        self.assertTrue(bodies, "エントリー通知が出ていない（前提が崩れている）")
        for b in bodies:
            self.assertIn("スコア", b)
            self.assertNotIn("で入る設定", b, "day に mtf 用の文面が混ざっている")


class TouchDetectionTest(RunTestCase):
    """足の高安でTP/SLを拾う処理。

    ローソク足は BID で取っている。買い建てはBIDで決済するのでそのままでよいが、
    売り建てはASKで買い戻すため、BIDの高安をそのまま比べるとスプレッドのぶんずれる。
    実際「TP到達」の通知が出たのに建玉が残っている（＝GMOのOCOが約定していない）
    という報告があった。
    """

    ENTRY, TP, SL = 153.883, 153.527, 154.105   # 実際の建玉（売り・mtf）

    def _pos(self, side="short"):
        return {"id": "t9", "symbol": "USD_JPY", "side": side, "entry": self.ENTRY,
                "lot": 3000, "tp_pips": 35.6, "sl_pips": 22.2, "status": "open"}

    def _advice(self, bar_low, bar_high, bid, ask, side="short"):
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F._OHLC_CACHE.clear()
        F._OHLC_CACHE[("USD_JPY", F.P["interval"],
                       max(F.P["ema_s"], F.P["macd"][1], F.P["adx"]*2, F.P["atr"])
                       + F.CHART_POINTS + 30)] = [(bar_high, bar_low, bid)]
        return F.position_advice(self._pos(side), {"USD_JPY": {"bid": bid, "ask": ask}},
                                 {"atr": 0.05, "score": -0.5, "rsi": 45, "adx": 25}, None)

    def test_short_tp_needs_the_ask_to_reach_it(self):
        """売り建ての利確はASKで決まる。BIDだけが届いた足では到達にしない。

        実際に起きた誤報そのもの。GMOの15分足(BID) 2026/09/08 09:30 は
        O153.547 H153.774 L153.527 C153.772 で、安値がTPと1銭も違わなかった。
        BIDで比べると <= が成立してしまうが、売り建てはASKで買い戻すので
        ASKの安値は 153.529〜153.532（スプレッド0.2〜0.5pips）。
        TPには届いておらず、GMOのOCOも約定していなかった。"""
        for spread in (0.002, 0.005):     # チャート表示SP:0.2 / 通知時点の実測0.5
            bid = 153.589
            adv = self._advice(bar_low=self.TP, bar_high=153.774,
                               bid=bid, ask=round(bid + spread, 3))
            self.assertNotIn("TP", adv["reason"],
                             f"スプレッド{spread*100:.1f}pipsでもBIDだけで「TP到達」と判定している")

    def test_short_tp_fires_once_the_ask_reaches_it(self):
        """ASK相当まで届いていれば拾うこと（救済そのものは残す）。"""
        adv = self._advice(bar_low=self.TP - 0.005, bar_high=153.60,
                           bid=153.589, ask=153.594)
        self.assertEqual(adv["level"], "take")
        self.assertIn("TP", adv["reason"])

    def test_short_sl_is_not_missed_by_the_spread(self):
        """売り建ての損切りはASKで決まる。BIDの高値だけで見ると見落とす。"""
        # BIDの高値はSLに0.3pips届かないが、ASKでは超えている → 損切り扱いにする
        adv = self._advice(bar_low=153.90, bar_high=self.SL - 0.003,
                           bid=153.95, ask=153.955)
        self.assertEqual(adv["level"], "cut", "ASKでは刺さっている損切りを見落としている")

    def test_long_side_is_unchanged(self):
        """買い建てはBIDで決済するので、従来どおりそのまま比べること。"""
        pos = {"id": "t9", "symbol": "USD_JPY", "side": "long", "entry": 153.0,
               "lot": 3000, "tp_pips": 20.0, "sl_pips": 12.5, "status": "open"}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        need = max(F.P["ema_s"], F.P["macd"][1], F.P["adx"]*2, F.P["atr"]) + F.CHART_POINTS + 30
        F._OHLC_CACHE.clear()
        F._OHLC_CACHE[("USD_JPY", F.P["interval"], need)] = [(153.20, 153.0, 153.1)]
        adv = F.position_advice(pos, {"USD_JPY": {"bid": 153.1, "ask": 153.105}},
                                {"atr": 0.05, "score": 0.5, "rsi": 55, "adx": 25}, None)
        self.assertEqual(adv["level"], "take", "買い建てのTP判定が変わっている")

    def test_touched_but_retraced_asks_to_verify_instead_of_closing(self):
        """すでに戻している場合は、決済を促さず約定確認を促すこと。

        本当に到達していればGMOのOCOが自動で約定している。
        戻している足を根拠に「利確推奨」と出すと、約定済みか未約定かを
        取り違えたまま手動で決済してしまう。"""
        adv = self._advice(bar_low=self.TP - 0.010, bar_high=153.70,
                           bid=153.589, ask=153.594)
        self.assertTrue(adv["touched"], "足の高安で拾ったことが記録されていない")
        self.assertIn("接触", adv["label"] + adv["reason"])
        self.assertIn("確認", adv["reason"])
        self.assertIn("153.594", adv["reason"], "現在値が書かれていない")

    def test_subject_distinguishes_touch_from_a_real_fill(self):
        """件名でも区別すること。スマホでは件名しか見ないことが多い。"""
        F.MODE = "mtf"
        self.assertIn("🎯利確 USD/JPY", F.mail_subject([], [("take", "USD_JPY")], 0))
        sub = F.mail_subject([], [("touch", "USD_JPY")], 0)
        self.assertIn("要確認", sub)
        self.assertNotIn("🎯利確 USD/JPY", sub, "接触なのに利確済みに見える件名になっている")

    def test_current_price_hit_still_says_reached(self):
        """現在値そのものが到達している場合は従来どおり「到達」と書くこと。"""
        adv = self._advice(bar_low=153.50, bar_high=153.70, bid=153.515, ask=153.520)
        self.assertFalse(adv["touched"])
        self.assertEqual(adv["reason"], "TP到達")


class EntryLogContextTest(RunTestCase):
    """記録簿に残すのは『エントリーした時』の状態であること。

    記録簿は5分ごとの実行時に書くので、そこで指標を取り直すと
    値動きが出た後の値が残る。実際 mtf の売り6件は RSI 8.9〜36.9 で
    記録されており、売りの基準60とは正反対の値が並んでいた。
    """

    def _pos(self, **kw):
        p = {"id": "e1", "symbol": "USD_JPY", "side": "short", "entry": 158.5,
             "lot": 1000, "status": "open"}
        p.update(kw); return p

    def test_prefers_the_values_captured_at_entry(self):
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        data = {"positions": [self._pos(entry_rsi=62.4, entry_tech=-0.30,
                                        entry_fund=0.40, entry_score=58,
                                        entry_mark="🟡 保留・検討")]}
        self.assertEqual(F.stamp_new_entries(data), 1)
        rec = self.read(F.ENTRY_LOG_FILE)["entries"][-1]
        self.assertEqual(rec["rsi"], 62.4, "記録時点のRSIで上書きしている")
        self.assertEqual(rec["ctx_src"], "entry")
        self.assertEqual(rec["conf_pct"], 58)
        self.assertEqual(rec["conf_mark"], "🟡 保留・検討")
        # スコアはその建玉のモードの比率で組み直す。
        # 以前は差し替えられたグローバルの TECH_W をそのまま使っていたため、
        # 直前に別モードを触っていると比率がずれていた（既定0.9/0.1のまま等）。
        self.assertEqual(rec["mode"], "mtf")
        self.assertAlmostEqual(rec["score"], round(F.clamp(
            0.85 * -0.30 + 0.15 * 0.40), 3), places=3)

    def test_the_entry_log_uses_the_position_mode_not_the_operating_mode(self):
        """建玉のモードで記録すること（運用モードではない）。

        実際に起きたこと: 運用mtfのままスイングの参考通知で建てた USD/JPY 2件が、
        記録簿に mode='mtf' として残っていた。tp_pips 73〜76 はスイングの値幅で、
        mtfなら20〜30pips。モードが違えば足も指標もスコアの配分も閾値も違うので、
        ここを取り違えるとモード別の成績がそのまま混ざる。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.TECH_W, F.FUND_W = 0.85, 0.15
        data = {"positions": [self._pos(mode="swing", entry_rsi=62.3,
                                        entry_tech=-0.30, entry_fund=0.40,
                                        tp_pips=75.9, sl_pips=42.2)]}
        self.assertEqual(F.stamp_new_entries(data), 1)
        rec = self.read(F.ENTRY_LOG_FILE)["entries"][-1]
        self.assertEqual(rec["mode"], "swing", "運用モードで記録している")
        # スイングは テク0.45 / ファンダ0.55
        self.assertAlmostEqual(rec["score"], round(F.clamp(
            0.45 * -0.30 + 0.55 * 0.40), 3), places=3)
        # 記録後に運用モードの設定が戻っていること
        self.assertEqual(F.MODE, "mtf")
        self.assertIs(F.P, F.PARAMS["mtf"])
        self.assertEqual((F.TECH_W, F.FUND_W), (0.85, 0.15))

    def test_entry_mode_alone_also_decides_the_log_mode(self):
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        data = {"positions": [self._pos(entry_mode="swing")]}
        self.assertEqual(F.stamp_new_entries(data), 1)
        self.assertEqual(self.read(F.ENTRY_LOG_FILE)["entries"][-1]["mode"], "swing")

    def test_falls_back_to_current_values_without_entry_context(self):
        """アプリ以外から登録された建玉は、従来どおり現在値で記録する。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        self.assertEqual(F.stamp_new_entries({"positions": [self._pos()]}), 1)
        rec = self.read(F.ENTRY_LOG_FILE)["entries"][-1]
        self.assertEqual(rec["ctx_src"], "logged")
        self.assertIsNotNone(rec["rsi"])

    def test_mtf_strength_measures_the_pullback_not_the_score(self):
        """mtfの強弱は押し目/戻りの深さで測ること。

        スコア基準だと RSI8.9 の深い戻り売りが「強」、RSI36.9 が「弱」と、
        押し目の深さと逆の記録になっていた。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        th = F.P["th"]
        # 売り: 基準60を大きく超えるほど深く引きつけている
        self.assertEqual(F._entry_strength(-0.9, 72.0, "short", th), "強")
        self.assertEqual(F._entry_strength(-0.9, 64.0, "short", th), "標準")
        self.assertEqual(F._entry_strength(-0.9, 60.5, "short", th), "弱")
        # 買い: 基準40を大きく下回るほど深い
        self.assertEqual(F._entry_strength(0.9, 28.0, "long", th), "強")
        self.assertEqual(F._entry_strength(0.9, 39.5, "long", th), "弱")
        # スコアが大きくても、浅い戻りなら「弱」であること
        self.assertEqual(F._entry_strength(-0.95, 60.2, "short", th), "弱")

    def test_other_modes_keep_the_score_based_strength(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        th = F.P["th"]
        self.assertEqual(F._entry_strength(-0.75, 20.0, "short", th), "強")
        self.assertEqual(F._entry_strength(-0.45, 20.0, "short", th), "標準")
        self.assertEqual(F._entry_strength(-0.10, 20.0, "short", th), "弱")
        self.assertEqual(F._entry_strength(None, 20.0, "short", th), "不明")


class PairBiasTest(RunTestCase):
    """シグナルが出ていない時の表示。

    mtfは売りの直前に必ず短期スコアがプラスになる（RSIが60まで戻るため）。
    それを「買い優勢」と出していたので、同じ瞬間に売りシグナルが出ていても
    矛盾しているようにしか読めなかった。実際そう見えたという報告があった。
    """

    def test_mtf_says_what_it_is_waiting_for(self):
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        down = F.pair_bias(0.53, 42.2, -1)
        self.assertIn("戻り待ち", down)
        self.assertIn("60", down)
        self.assertNotIn("買い優勢", down, "売りを待っているのに買い優勢と出している")
        up = F.pair_bias(-0.53, 58.0, 1)
        self.assertIn("押し目待ち", up)
        self.assertNotIn("売り優勢", up)
        self.assertIn("上位足", F.pair_bias(0.1, 50.0, 0))

    def test_mtf_never_contradicts_the_signal_direction(self):
        """スコアがプラスでも、下降揃いなら『売りを待っている』と出ること。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        for score in (-0.9, 0.0, 0.53, 0.9):
            self.assertIn("売り", F.pair_bias(score, 55.0, -1))
            self.assertIn("買い", F.pair_bias(score, 45.0, 1))

    def test_other_modes_keep_the_score_based_wording(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        self.assertEqual(F.pair_bias(0.53, 42.2, -1), "買い優勢")
        self.assertEqual(F.pair_bias(-0.20, 42.2, -1), "売り優勢")
        self.assertEqual(F.pair_bias(0.0, None, None), "買い優勢")

    def test_status_json_carries_the_new_wording(self):
        self.write(F.MODE_FILE, {"mode": "mtf"})
        F.main()
        st = self.status()
        self.assertEqual(st["mode"], "mtf")
        for p in st["pairs"]:
            if p.get("signal"):
                continue
            self.assertNotIn("優勢", p.get("bias") or "",
                             "mtfのカードにスコア基準の文言が残っている")


class ModeAwareWordingTest(RunTestCase):
    """モードで意味が変わるのに、表示だけスコア基準のまま残っていた箇所。

    mtfを後から足したため、スコアを根拠にした文言・区分があちこちに
    残っていた。判定は上位足や押し目の深さで行っているのに、
    理由には無関係なスコアが書かれていた。
    """

    def test_hold_reason_cites_what_the_decision_used(self):
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        self.assertEqual(F._hold_basis(-0.31, -1), "上位足は下降のまま")
        self.assertEqual(F._hold_basis(0.53, 1), "上位足は上昇のまま")
        self.assertIn("崩れた", F._hold_basis(0.53, 0))
        self.assertIn("一息", F._hold_basis(0.53, 0, "pause"))
        for b in (F._hold_basis(-0.31, -1), F._hold_basis(0.53, 0)):
            self.assertNotIn("スコア", b, "判定に使っていないスコアを理由にしている")
        F.MODE = "day"; F.P = F.PARAMS["day"]
        self.assertEqual(F._hold_basis(-0.31, None), "スコア-0.31")

    def test_bands_split_by_the_actual_entry_criterion(self):
        """mtfの帯は押し目/戻りの深さで分けること。

        スコアで分けると1年分が 弱693/中18/強6 と96%が1つの帯に落ち、
        何も比較できなかった。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        th = F.P["th"]
        # 売り: 基準60をどれだけ超えたか
        self.assertTrue(F._score_band(0.9, th, 71.0, "売り").startswith("強"))
        self.assertTrue(F._score_band(0.9, th, 64.0, "売り").startswith("中"))
        self.assertTrue(F._score_band(0.9, th, 60.5, "売り").startswith("弱"))
        # 買い: 基準40をどれだけ下回ったか
        self.assertTrue(F._score_band(0.9, th, 29.0, "買い").startswith("強"))
        self.assertTrue(F._score_band(0.9, th, 39.5, "買い").startswith("弱"))
        # スコアが大きくても浅ければ「弱」
        self.assertTrue(F._score_band(0.99, th, 60.1, "売り").startswith("弱"))

    def test_other_modes_keep_the_score_bands(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]
        th = F.P["th"]
        self.assertTrue(F._score_band(th*1.6, th, 20.0, "売り").startswith("強"))
        self.assertTrue(F._score_band(th*1.3, th, 20.0, "売り").startswith("中"))
        self.assertTrue(F._score_band(th*1.0, th, 20.0, "売り").startswith("弱"))

    def test_stats_declare_how_the_bands_were_split(self):
        """画面が説明文を出し分けられるよう、分け方を結果に残すこと。"""
        for mode, want in (("mtf", "pullback"), ("day", "score")):
            self.reset_caches()
            F.MODE = mode; F.P = F.PARAMS[mode]
            st = F.compute_signal_stats("USD_JPY")
            if st is None or not st.get("bands"):
                continue
            self.assertEqual(st["band_by"], want)

    def test_position_messages_never_cite_score_in_mtf(self):
        """保有中の通知文にスコア基準の文言が残っていないこと。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F._OHLC_CACHE.clear()
        # 差し替える前に本物を保存する（保存を後にすると差し替えが他のテストへ漏れる）
        self.addCleanup(setattr, F, "mtf_view", F.mtf_view)
        self.addCleanup(self.reset_caches)
        F.mtf_view = lambda s: {"aligned": -1, "label": "1h↓下降 / 4h↓下降"}
        adv = F.position_advice(
            {"id": "z", "symbol": "USD_JPY", "side": "short", "entry": 153.9,
             "lot": 1000, "tp_pips": 35.6, "sl_pips": 22.2},
            {"USD_JPY": {"bid": 153.80, "ask": 153.805}},
            {"atr": 0.09, "score": -0.31, "rsi": 45, "adx": 30}, None)
        self.assertIsNotNone(adv)
        self.assertNotIn("スコア", adv["reason"],
                         f'判定に使っていないスコアが理由に出ている: {adv["reason"]}')


class DuplicateAndHedgeTest(RunTestCase):
    """同じ通貨を重ねて持たないための見送り。

    同じ方向は同じ値動きへのリスクが倍になる。逆方向は両建てになり、
    建玉が打ち消し合ってスプレッドだけ二重に払う。
    モードを切り替えた直後に「デイの買いを持ったまま mtf の売り」が
    実際に起こりうるため、どちらも止める。
    """

    def _run_with_signal(self, sym, sig, held_side):
        self.write(F.POSITIONS_FILE, {"positions": [
            {"id": "h1", "symbol": "GBP_JPY", "side": held_side, "entry": 208.3,
             "lot": 1000, "tp_pips": 48.9, "sl_pips": 30.5, "status": "open",
             "mode": "day", "auto_set": True}]})
        self.addCleanup(setattr, F, "entry_side", F.entry_side)
        F.entry_side = lambda s_, t_, r_, th_, aligned=None, pullback=None: (
            sig if s_ == sym else None)
        # ここで見たいのは重複/両建ての見送りだけ。上位足フィルタが先に
        # 見送ると skip_reason が「上位足と逆行」になり、日によって
        # 落ちたり通ったりする（モックの上位足が実行日で変わるため）。
        # 差し替える前に元を保存する（後だと差し替えた方を戻してしまう）。
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        # スプレッド/SL幅の見送りも同じ理由で外す。モックのATRは実行時刻で変わり、
        # SL幅が数pipsまで縮む時間帯には「スプレッドが広すぎる」が先に効く。
        self.addCleanup(setattr, F, "spread_blocks_entry", F.spread_blocks_entry)
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.main()
        st = self.status()
        return next(p for p in st["pairs"] if p["symbol"] == sym)

    def test_same_direction_is_skipped(self):
        p = self._run_with_signal("GBP_JPY", "買い", "long")
        self.assertIsNone(p["signal"])
        self.assertIn("同じ方向", p["skip_reason"])

    def test_opposite_direction_is_skipped_as_a_hedge(self):
        p = self._run_with_signal("GBP_JPY", "売り", "long")
        self.assertIsNone(p["signal"], "買いを持ったまま売りシグナルを通している")
        self.assertIn("両建て", p["skip_reason"])

    def test_other_pairs_are_unaffected(self):
        p = self._run_with_signal("AUD_JPY", "売り", "long")
        self.assertEqual(p["signal"], "売り", "保有していない通貨まで止めている")

    def test_can_be_turned_off(self):
        self.addCleanup(setattr, F, "BLOCK_DUPLICATE", F.BLOCK_DUPLICATE)
        F.BLOCK_DUPLICATE = False
        p = self._run_with_signal("GBP_JPY", "売り", "long")
        self.assertEqual(p["signal"], "売り")


class EntryTimeTouchTest(RunTestCase):
    """TP/SL接触の判定に、建てる前の値動きを使わないこと。

    実際に起きた誤報: 2026-09-10 19:42 に EUR/JPY を 179.114 で買った直後、
    「SLに接触（178.955）」の損切り推奨が届いた。178.95台を付けていたのは
    19:30〜19:33 で、建てる9分前。19:30〜19:45の足の安値が使われていた。
    """

    BAR_MIN = 15
    MS = 60000

    def _bars(self, n):
        # (high, low, close) を n 本。安値だけ意味を持たせる
        return [(179.20, 178.93, 179.00)] * n

    def test_bar_that_started_before_entry_is_dropped(self):
        rec = self._bars(1)
        now = 1000 * 3600 * 24 * 20000 + 19 * 3600000 + 42 * 60000   # 足の途中
        bar_ms = self.BAR_MIN * self.MS
        cur_start = (now // bar_ms) * bar_ms
        opened = cur_start + 9 * self.MS          # 足が始まって9分後に建てた
        self.assertEqual(F.bars_after_entry(rec, self.BAR_MIN, opened, now), [],
                         "建てる前に始まった足を判定に使っている")

    def test_bar_that_started_after_entry_is_kept(self):
        rec = self._bars(1)
        now = 1000 * 3600 * 24 * 20000 + 19 * 3600000 + 42 * 60000
        bar_ms = self.BAR_MIN * self.MS
        cur_start = (now // bar_ms) * bar_ms
        opened = cur_start - 5 * self.MS          # 足が始まる5分前に建てた
        self.assertEqual(F.bars_after_entry(rec, self.BAR_MIN, opened, now), rec)

    def test_keeps_only_the_bars_after_entry(self):
        """複数本を見るモード（スキャル等）でも、建玉より後の足だけ残すこと。"""
        rec = [(1.0 + i, 0.0 + i, 0.5 + i) for i in range(5)]   # 古い→新しい
        now = 1000 * 3600 * 24 * 20000
        bar_ms = 1 * self.MS
        cur_start = (now // bar_ms) * bar_ms
        opened = cur_start - 2 * bar_ms          # 直近3本ぶんが建玉より後
        got = F.bars_after_entry(rec, 1, opened, now)
        self.assertEqual(got, rec[-3:], "残す本数がずれている")

    def test_no_open_time_keeps_everything(self):
        """時刻が分からない建玉は従来どおり（絞り込まない）。"""
        rec = self._bars(2)
        self.assertEqual(F.bars_after_entry(rec, self.BAR_MIN, None), rec)

    def test_open_time_is_read_from_either_field(self):
        self.assertEqual(F.pos_opened_ms({"id": "p1789036924237"}), 1789036924237)
        got = F.pos_opened_ms({"id": "t1", "opened_at": "2026-09-10 19:42 JST"})
        self.assertIsNotNone(got)
        import datetime as _dt
        self.assertEqual(
            _dt.datetime.fromtimestamp(got / 1000, F.JST).strftime("%Y-%m-%d %H:%M"),
            "2026-09-10 19:42")
        self.assertIsNone(F.pos_opened_ms({"id": "manual-1"}))

    def test_the_real_false_alarm_no_longer_fires(self):
        """9/10 の誤報そのものを再現し、出なくなったことを確認する。"""
        F.MODE = "day"; F.P = F.PARAMS["day"]
        pos = {"id": "p1", "symbol": "EUR_JPY", "side": "long", "entry": 179.114,
               "lot": 3000, "tp_pips": 25.4, "sl_pips": 15.9,
               "opened_at": "2026-09-10 19:42 JST"}
        need = (max(F.P["ema_s"], F.P["macd"][1], F.P["adx"]*2, F.P["atr"])
                + F.CHART_POINTS + 30)
        F._OHLC_CACHE.clear()
        # 19:30〜19:45 の足。安値178.93 は SL178.955 を割っているが、
        # それを付けたのは建てる9分前。
        F._OHLC_CACHE[("EUR_JPY", F.P["interval"], need)] = [(179.15, 178.93, 179.10)]
        now = int(F.datetime.datetime(2026, 9, 10, 19, 42, tzinfo=F.JST).timestamp() * 1000)
        kept = F.bars_after_entry([(179.15, 178.93, 179.10)], 15,
                                  F.pos_opened_ms(pos), now)
        self.assertEqual(kept, [], "建てる前の安値を今も使っている")


class AdviceInputAuditTest(RunTestCase):
    """保有判定に入る値の点検。

    これまで「判定の対象範囲」で2件の誤報を出している。
      9/08 売り建てのTP/SLをBIDの高安で見ていた（スプレッドのぶんズレ）
      9/10 建てる前の値動きを接触判定に使っていた
    どちらも勝っている建玉に決済を促す向きの誤りだった。
    同じ種類が戻ってこないよう、成立すべき条件を固定する。
    """

    NEED = None

    def _setup_bars(self, mode, bars):
        F.MODE = mode; F.P = F.PARAMS[mode]
        need = (max(F.P["ema_s"], F.P["macd"][1], F.P["adx"]*2, F.P["atr"])
                + F.CHART_POINTS + 30)
        F._OHLC_CACHE.clear()
        F._OHLC_CACHE[("USD_JPY", F.P["interval"], need)] = bars

    def _adv(self, pos, bid, ask, sc=None):
        return F.position_advice(
            pos, {"USD_JPY": {"bid": bid, "ask": ask}},
            sc or {"atr": 0.05, "score": 0.0, "rsi": 50, "adx": 25}, None)

    # --- 買い建ては BID、売り建ては ASK で決済する ---
    def test_long_uses_bid_for_both_targets(self):
        # TP/SLのどちらにも触れない足にする（触れると接触判定が先に効く）
        self._setup_bars("day", [(157.60, 157.45, 157.55)])
        pos = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 157.5,
               "lot": 1000, "tp_pips": 20.0, "sl_pips": 12.5}
        tp, sl = F._tp_sl_prices(pos)
        # BIDがTPちょうど、ASKはその上 → 到達（買いはBIDで決済するので正しい）
        self.assertEqual(self._adv(pos, tp, tp + 0.005)["level"], "take")
        # BIDがSLちょうど → 損切り
        self.assertEqual(self._adv(pos, sl, sl + 0.005)["level"], "cut")

    def test_short_uses_ask_for_both_targets(self):
        self._setup_bars("day", [(157.60, 157.35, 157.50)])
        pos = {"id": "x", "symbol": "USD_JPY", "side": "short", "entry": 157.5,
               "lot": 1000, "tp_pips": 20.0, "sl_pips": 12.5}
        tp, sl = F._tp_sl_prices(pos)
        # ASKがTPに届いていなければ到達にしない（BIDだけ届いていてもダメ）
        a = self._adv(pos, tp - 0.005, tp + 0.001)
        self.assertNotEqual(a["level"], "take", "ASKが届いていないのに利確扱い")
        self.assertEqual(self._adv(pos, tp - 0.005, tp)["level"], "take")
        # 損切りはASKが上抜けたら成立
        self.assertEqual(self._adv(pos, sl - 0.005, sl)["level"], "cut")

    # --- 建てる前の値動きを使わない ---
    def test_no_touch_from_bars_before_entry(self):
        """足の安値がSLを割っていても、建てる前の足なら反応しないこと。"""
        self._setup_bars("day", [(158.5, 157.0, 158.2)])   # 安値157.0
        # 「いま」をそのまま使うと、実行時刻が15分足のちょうど頭（:00/:15/:30/:45）に
        # 当たった1分間だけ、足の開始＝建玉時刻になって足が残り、テストが落ちていた。
        # 建てたのは足が始まった1分後、と固定する（足は必ず建玉より前に始まっている）。
        bar_ms = 15 * 60000
        now_ms = int(F.datetime.datetime.now(F.JST).timestamp() * 1000)
        opened = (now_ms // bar_ms) * bar_ms + 60000
        pos = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 158.2,
               "lot": 1000, "tp_pips": 20.0, "sl_pips": 12.5,
               "opened_at": F.datetime.datetime.fromtimestamp(
                   opened / 1000, F.JST).strftime("%Y-%m-%d %H:%M")}
        _, sl = F._tp_sl_prices(pos)
        self.assertLess(157.0, sl, "前提: 足の安値はSLを割っている")
        a = self._adv(pos, 158.2, 158.205)
        self.assertNotEqual(a["level"], "cut",
                            "建てる前の安値で損切り推奨を出している")

    # --- 接触で拾った時は決済ではなく確認を促す ---
    def test_touch_asks_to_verify(self):
        self._setup_bars("day", [(158.5, 157.0, 158.2)])
        pos = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 158.2,
               "lot": 1000, "tp_pips": 20.0, "sl_pips": 12.5}   # 時刻なし＝絞り込まない
        a = self._adv(pos, 158.2, 158.205)
        self.assertEqual(a["level"], "cut")
        self.assertTrue(a["touched"])
        self.assertIn("確認", a["reason"])

    # --- MFEは建値より手前に行かない ---
    def test_mfe_never_precedes_entry(self):
        self._setup_bars("day", [(157.60, 157.45, 157.55)])
        pos = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 157.5,
               "lot": 1000, "tp_pips": 20.0, "sl_pips": 12.5}
        a = self._adv(pos, 157.40, 157.405)      # 含み損
        self.assertGreaterEqual(a["mfe"], 157.5, "最高益が建値を下回っている")
        pos["side"] = "short"
        a = self._adv(pos, 157.60, 157.605)
        self.assertLessEqual(a["mfe"], 157.5)

    # --- 建玉は必ず自分のモードで評価される ---
    def test_position_is_measured_in_its_own_mode(self):
        for gm in ("day", "mtf", "swing"):
            F.MODE = gm; F.P = F.PARAMS[gm]
            self.assertEqual(F.pos_mode({"mode": "day"}), "day",
                             f"運用が{gm}の時に建玉のモードが無視された")


class EntryRuleParityTest(unittest.TestCase):
    """画面(index.html)の entrySide() と fx_signal.py の entry_side() が同じ答えを返すこと。

    ここがズレると、サーバーの通知と画面の「⚡ライブ」通知が別のルールで動く。
    実際に mtf モードで画面側だけスコア方式のままになり、ライブ通知が出なくなった。
    """

    RULES = (None, "mtf_pullback")
    ALIGNED = (-1, 0, 1)
    RSI = (0, 20, 39.9, 40, 40.1, 50, 59.9, 60, 60.1, 80, 100)
    TOTAL = (-0.9, -0.41, -0.4, -0.39, 0.0, 0.39, 0.4, 0.41, 0.9)

    def test_same_verdict_for_every_input(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側の判定を実行できない")
        html = os.path.join(ROOT, "index.html")
        with open(html, encoding="utf-8") as f:
            src = f.read()
        start = src.index("const MTF_PULLBACK_RSI=")
        end = src.index("return total>=P.th", start)
        end = src.index("}\n", src.index("\n", end)) + 2
        cases = [(r, a, v, t) for r in self.RULES for a in self.ALIGNED
                 for v in self.RSI for t in self.TOTAL]
        script = src[start:end] + (
            "const cases=" + json.dumps(cases) + ";\n"
            "console.log(JSON.stringify(cases.map(([rule,al,rv,total])=>"
            "entrySide(total,rv,{th:0.40,rule},al))));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        js = json.loads(out.stdout)
        self.assertEqual(len(js), len(cases))

        self.addCleanup(setattr, F, "P", F.P)
        for (rule, aligned, rv, total), got in zip(cases, js):
            F.P = {"th": 0.40} if rule is None else {"th": 0.40, "rule": rule}
            want = F.entry_side("USD_JPY", total, rv, 0.40, aligned=aligned)
            self.assertEqual(
                want, got,
                f"rule={rule} aligned={aligned} rsi={rv} score={total}: "
                f"python={want} / 画面={got}")


class ForwardResolveTest(RunTestCase):
    """前向き検証の決着判定（サーバ側）。

    直したのは4点。どれも「勝ち側に甘く出る」向きの誤りだった。
      1) 買いの建値を bid で記録していた（実際の約定は ask）
      2) 売りの TP/SL を bid で見ていた（売りの決済は ask）
      3) 判定がブラウザ側にあり、開いている間しか見ていなかったので、
         SLに触れてから戻ってTPに行った場合に「TP勝ち」と記録できた
      4) 期限が無く、決着しない記録がその銘柄の記録を永久に止めていた
    """

    MS = 60000
    BAR = 15                                     # day/mtf は15分足

    def _rec(self, side="long", entry=150.000, tp_pips=16.0, sl_pips=10.0,
             mode="day", ts=None):
        d = 1 if side == "long" else -1
        return {"sym": "USD_JPY", "side": side, "mode": mode,
                "ts": ts if ts is not None else self.T0,
                "entry": entry,
                "tp": round(entry + d * tp_pips * 0.01, 5),
                "sl": round(entry - d * sl_pips * 0.01, 5),
                "b": tp_pips / sl_pips, "open": True}

    def setUp(self):
        super().setUp()
        self.T0 = int(F.datetime.datetime(2026, 9, 10, 12, 0,
                                          tzinfo=F.JST).timestamp() * 1000)
        self.spread = F.SPREAD_PIPS["USD_JPY"] * F.PIP_SIZE      # 0.002
        # 差し替える前に元を保存する（後で保存すると差し替えた方を戻してしまう）
        self.addCleanup(setattr, F, "get_ohlc_hist_timed",
                        F.__dict__["get_ohlc_hist_timed"])

    def _bars(self, rows, pre=1):
        """rows=[(high,low,close)] を T0 の次の足から並べ、取得関数を差し替える。

           手前に pre 本ぶんの足を置く。建てた時刻を含む足が無いと
           「どこから後ろを見るか」が決まらないため（実データでは必ずある）。"""
        bar_ms = self.BAR * self.MS
        first = ((self.T0 // bar_ms) + 1) * bar_ms
        times = ([first - (pre - k) * bar_ms for k in range(pre)]
                 + [first + i * bar_ms for i in range(len(rows))])
        oh = [(150.0, 150.0, 150.0)] * pre + list(rows)   # 手前の足は判定に使わない
        F.get_ohlc_hist_timed = lambda sym, days, cap: (times, list(oh))
        return times[-1] + 2 * bar_ms            # この時刻を now にすれば全部確定済み

    # ---- 売り: 決済は ask ----
    def test_short_tp_needs_the_ask_to_reach_it(self):
        """売りのTPは bid が tp に触れただけでは足りない（決済は ask）。"""
        r = self._rec("short")
        tp = r["tp"]
        now = self._bars([(150.05, tp, 150.02)])          # 安値がちょうど tp
        self.assertIsNone(F.resolve_forward_record(r, now),
                          "売りのTPを bid で判定している（ask で決済するので早すぎる）")
        now = self._bars([(150.05, tp - self.spread, 150.02)])
        got = F.resolve_forward_record(r, now)
        self.assertEqual(got["result"], "tp")

    def test_short_sl_fires_when_the_ask_reaches_it(self):
        """売りのSLは bid が sl に届く前（spread ぶん手前）で当たる。"""
        r = self._rec("short")
        sl = r["sl"]
        now = self._bars([(sl - self.spread, 149.95, 150.02)])
        got = F.resolve_forward_record(r, now)
        self.assertIsNotNone(got, "売りのSLを bid で判定している（当たるのが遅すぎる）")
        self.assertEqual(got["result"], "sl")

    def test_short_r_has_no_entry_cost(self):
        """売りは bid で約定するので建値は正しい。Rは設計どおり ±b。"""
        r = self._rec("short")
        now = self._bars([(150.05, r["tp"] - self.spread, 150.0)])
        self.assertAlmostEqual(F.resolve_forward_record(r, now)["R"], 1.6, places=3)
        now = self._bars([(r["sl"] - self.spread, 149.9, 150.0)])
        self.assertAlmostEqual(F.resolve_forward_record(r, now)["R"], -1.0, places=3)

    # ---- 買い: 建値は ask ----
    def test_long_pays_the_spread_at_entry(self):
        """買いの約定は ask。勝ちは b より小さく、負けは 1 より大きくなる。"""
        r = self._rec("long")
        cost = self.spread / (r["entry"] - r["sl"])           # = spread / 1R
        now = self._bars([(r["tp"], 150.0, 150.1)])
        win = F.resolve_forward_record(r, now)
        self.assertEqual(win["result"], "tp")
        self.assertAlmostEqual(win["R"], 1.6 - cost, places=4)
        self.assertAlmostEqual(win["fill"], round(r["entry"] + self.spread, 3), places=4)
        now = self._bars([(150.0, r["sl"], 149.95)])
        lose = F.resolve_forward_record(r, now)
        self.assertAlmostEqual(lose["R"], -1.0 - cost, places=4)

    def test_long_touch_levels_stay_on_the_bid(self):
        """買いの決済(売り)は bid で約定するので、水準は動かさない。"""
        self.assertEqual(F.fwd_touch_levels("long", 1.5, 1.0, 0.002), (1.5, 1.0))
        self.assertEqual(F.fwd_touch_levels("short", 1.5, 1.0, 0.002), (1.498, 0.998))
        self.assertAlmostEqual(F.fwd_fill("long", 150.0, 0.002), 150.002)
        self.assertEqual(F.fwd_fill("short", 150.0, 0.002), 150.0)

    # ---- 順序 ----
    def test_sl_first_then_tp_is_a_loss(self):
        """SLに触れてから戻ってTPに行った場合は負け。

        ブラウザ判定はここを「TP勝ち」にできた。開いていない間の値動きを
        見ておらず、次に見た時の現在値だけで決めていたため。"""
        r = self._rec("long")
        now = self._bars([(150.0, r["sl"], 149.95),        # 先にSL
                          (r["tp"] + 0.1, 150.0, 150.3)])   # 後からTP
        got = F.resolve_forward_record(r, now)
        self.assertEqual(got["result"], "sl", "SLが先なのに勝ちにしている")
        self.assertEqual(got["bars"], 1)

    def test_same_bar_touching_both_counts_as_a_loss(self):
        """同じ足で両方に触れたら、どちらが先かは分からない。負けに倒す。"""
        r = self._rec("long")
        now = self._bars([(r["tp"] + 0.1, r["sl"] - 0.1, 150.0)])
        self.assertEqual(F.resolve_forward_record(r, now)["result"], "sl")

    def test_stays_open_when_neither_level_is_reached(self):
        """どちらにも届いていない記録は決着させない。"""
        r = self._rec("long")
        now = self._bars([(r["tp"] - 0.02, r["sl"] + 0.02, 150.0)] * 3)
        self.assertIsNone(F.resolve_forward_record(r, now))

    def test_the_forming_bar_is_not_used(self):
        """形成中の足の高安は使わない（まだ確定していない）。"""
        r = self._rec("long")
        bar_ms = self.BAR * self.MS
        first = ((self.T0 // bar_ms) + 1) * bar_ms
        F.get_ohlc_hist_timed = lambda s, d, c: (
            [first - bar_ms, first], [(150.0, 150.0, 150.0), (r["tp"] + 0.1, 150.0, 150.2)])
        self.assertIsNone(F.resolve_forward_record(r, first + 5 * self.MS),
                          "形成中の足で決着させている")

    # ---- 期限 ----
    def test_expires_after_the_mode_limit(self):
        """期限を過ぎたら、その足の終値で手仕舞う。

        期限が無いと、決着しない記録が1件あるだけでその銘柄は二度と
        記録されなくなる（fwdRecord は銘柄ごとにopenを1件しか持たない）。"""
        r = self._rec("long")
        n = F.FWD_MAX_BARS["day"]
        flat = (r["tp"] - 0.02, r["sl"] + 0.02, 150.05)
        now = self._bars([flat] * (n + 5))
        got = F.resolve_forward_record(r, now)
        self.assertEqual(got["result"], "time")
        self.assertEqual(got["bars"], n)
        cost = self.spread / (r["entry"] - r["sl"])
        self.assertAlmostEqual(got["R"], (150.05 - 150.0) / 0.10 - cost, places=4)

    def test_short_time_exit_buys_at_the_ask(self):
        r = self._rec("short")
        n = F.FWD_MAX_BARS["day"]
        now = self._bars([(r["sl"] - self.spread - 0.02, r["tp"] + 0.02, 149.95)] * (n + 2))
        got = F.resolve_forward_record(r, now)
        self.assertEqual(got["result"], "time")
        # 売りの手仕舞いは ask（= 終値 + spread）で買い戻す
        self.assertAlmostEqual(got["R"], (150.0 - (149.95 + self.spread)) / 0.10, places=4)

    def test_each_mode_uses_its_own_limit(self):
        self.assertEqual(set(F.FWD_MAX_BARS), set(F.PARAMS))

    # ---- ファイルの受け渡し ----
    # ---- 実運用の出口（利確推奨）でのR ----
    def test_advice_policy_is_recorded_alongside(self):
        """TP/SL到達だけでなく、利確推奨で降りた場合のRも残すこと。

        実運用は利確推奨で決済している。バックテスト実測では mtf で
        tp_sl +0.034R に対し advice +0.069R と出口の違いが期待値の半分を
        占めるので、TP/SLだけだと運用していない戦略の成績になる。"""
        self.addCleanup(setattr, F, "htf_aligned_series",
                        F.__dict__["htf_aligned_series"])
        F.htf_aligned_series = lambda sym, times, days: [0] * len(times)
        r = self._rec("long")
        # 指標の助走ぶんを手前に置き、その後じわじわ上げてTPに届かせる
        warm = [(150.0 + i * 0.001, 149.99 + i * 0.001, 150.0 + i * 0.001)
                for i in range(150)]
        after = [(150.15 + i * 0.02, 150.10 + i * 0.02, 150.14 + i * 0.02)
                 for i in range(12)]
        bar_ms = self.BAR * self.MS
        first = ((self.T0 // bar_ms) + 1) * bar_ms
        times = ([first - (len(warm) - k) * bar_ms for k in range(len(warm))]
                 + [first + i * bar_ms for i in range(len(after))])
        F.get_ohlc_hist_timed = lambda sym, days, cap: (times, warm + after)
        got = F.resolve_forward_record(r, times[-1] + 2 * bar_ms)
        self.assertIsNotNone(got)
        self.assertIn("policies", got, "決済ポリシー別のRが残っていない")
        self.assertIn("advice", got["policies"])
        for v in got["policies"].values():
            self.assertIsInstance(v, float)

    def test_policy_failure_does_not_block_the_verdict(self):
        """ポリシー再現が落ちても、本体の決着判定は止めないこと。"""
        self.addCleanup(setattr, F, "fwd_policy_r", F.__dict__["fwd_policy_r"])
        def boom(*a, **k):
            raise RuntimeError("わざと")
        F.fwd_policy_r = boom
        r = self._rec("long")
        now = self._bars([(r["tp"], 150.0, 150.1)])
        got = F.resolve_forward_record(r, now)
        self.assertEqual(got["result"], "tp")
        self.assertNotIn("policies", got)

    def test_no_policy_without_enough_warmup(self):
        """指標の助走が足りない記録では、無理に数字を作らないこと。"""
        r = self._rec("long")
        now = self._bars([(r["tp"], 150.0, 150.1)])
        self.assertNotIn("policies", F.resolve_forward_record(r, now))

    def test_key_matches_the_dashboard(self):
        """Python の fwd_key() と画面の fwdCloseKey() が同じ形であること。

        ここがズレると、サーバが判定しても画面が結果を拾えない。"""
        rec = {"ts": 1789000000000, "sym": "USD_JPY", "side": "long", "entry": 154.115}
        self.assertEqual(F.fwd_key(rec), "1789000000000|USD_JPY|long")
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function fwdCloseKey(")
        js = src[i:src.index("\n", i)]
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(js.split("//")[0] + "\nconsole.log(fwdCloseKey("
                    + json.dumps(rec) + "));\n")
            path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), F.fwd_key(rec))

    def test_resolve_forward_only_writes_the_close_file(self):
        """forward_log.json（アプリが書く）には触らないこと。

        同じファイルを両方から書くと、5分ごとのコミットが rebase -X ours で
        アプリ側を優先し、サーバの判定が毎回捨てられる。"""
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        log_p = os.path.join(d, "forward_log.json")
        close_p = os.path.join(d, "forward_close.json")
        r = self._rec("long")
        body = {"updated": "x", "entries": [r]}
        with open(log_p, "w", encoding="utf-8") as f:
            json.dump(body, f)
        with open(log_p, encoding="utf-8") as f:
            before = f.read()
        self.addCleanup(setattr, F, "FWD_LOG_FILE", F.FWD_LOG_FILE)
        self.addCleanup(setattr, F, "FWD_CLOSE_FILE", F.FWD_CLOSE_FILE)
        F.FWD_LOG_FILE, F.FWD_CLOSE_FILE = log_p, close_p
        self.assertEqual(F.resolve_forward(self._bars([(r["tp"], 150.0, 150.1)])), 1)
        with open(log_p, encoding="utf-8") as f:
            self.assertEqual(f.read(), before, "アプリが書くファイルを書き換えている")
        with open(close_p, encoding="utf-8") as f:
            got = json.load(f)["closes"]
        self.assertEqual(list(got), [F.fwd_key(r)])
        self.assertEqual(got[F.fwd_key(r)]["result"], "tp")
        # 判定済みは作り直さない（古い足を毎回取りに行かないため）
        F.get_ohlc_hist_timed = lambda *a: (_ for _ in ()).throw(
            AssertionError("判定済みの記録を取り直している"))
        self.assertEqual(F.resolve_forward(), 0)

    def test_close_entries_for_deleted_records_are_dropped(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        log_p = os.path.join(d, "forward_log.json")
        close_p = os.path.join(d, "forward_close.json")
        with open(log_p, "w", encoding="utf-8") as f:
            json.dump({"entries": [self._rec("long")]}, f)
        with open(close_p, "w", encoding="utf-8") as f:
            json.dump({"closes": {"999|EUR_JPY|short": {"result": "tp", "R": 1.6}}}, f)
        self.addCleanup(setattr, F, "FWD_LOG_FILE", F.FWD_LOG_FILE)
        self.addCleanup(setattr, F, "FWD_CLOSE_FILE", F.FWD_CLOSE_FILE)
        F.FWD_LOG_FILE, F.FWD_CLOSE_FILE = log_p, close_p
        r = self._rec("long")
        F.resolve_forward(self._bars([(r["tp"], 150.0, 150.1)]))
        with open(close_p, encoding="utf-8") as f:
            got = json.load(f)["closes"]
        self.assertNotIn("999|EUR_JPY|short", got, "消した記録の判定が残っている")

    def test_missing_log_file_is_not_an_error(self):
        self.addCleanup(setattr, F, "FWD_LOG_FILE", F.FWD_LOG_FILE)
        F.FWD_LOG_FILE = os.path.join(tempfile.mkdtemp(), "nope.json")
        self.assertEqual(F.resolve_forward(), 0)

    def test_recorded_spread_is_preferred_over_the_default(self):
        """記録時に実測したスプレッドがあればそれを使う。桁が変な値は無視する。"""
        r = self._rec("short"); r["sp"] = 0.010          # 1.0pips（既定は0.2pips）
        now = self._bars([(150.05, r["tp"] - 0.002, 150.02)])
        self.assertIsNone(F.resolve_forward_record(r, now),
                          "記録済みのスプレッドを使っていない")
        now = self._bars([(150.05, r["tp"] - 0.010, 150.02)])
        self.assertEqual(F.resolve_forward_record(r, now)["result"], "tp")
        r["sp"] = 9.9                                    # 明らかに桁がおかしい
        now = self._bars([(150.05, r["tp"] - self.spread, 150.02)])
        self.assertEqual(F.resolve_forward_record(r, now)["result"], "tp",
                         "壊れた値を信用している")

    def test_a_level_the_bars_never_reached_is_not_a_win(self):
        """足が届いていない水準を勝ちにしないこと。

        値は 9/8 の AUD/JPY を5分ごとのbidスナップショットで追った時の
        高値111.259・安値110.912（TPは111.279で、2.0pips届いていない）。
        実際にはこの記録は15分足の高値がTPに届いており勝ちで正しかったが、
        「観測できた範囲で届いていないなら決着させない」ことをここで固定する。"""
        r = {"sym": "AUD_JPY", "side": "long", "mode": "day", "ts": self.T0,
             "entry": 110.996, "tp": 111.279, "sl": 110.819, "b": 1.6, "open": True}
        now = self._bars([(111.259, 110.912, 111.200)] * 6)   # 実測の高値・安値
        self.assertIsNone(F.resolve_forward_record(r, now),
                          "足が届いていない水準で勝ちにしている")


class ForwardClusterTest(unittest.TestCase):
    """相関の補正：同時・同方向の記録を1つの賭けとして数えること。

    4通貨すべてが対円なので、円が動けば同方向の記録は一斉に同じ結果になる。
    実際の最初の5件は 9/8 に3件・9/10 に2件が同時進行で、独立した検証は2回
    しかなかった。件数のまま Wilson に入れると、足りていない段階で
    「エッジ実証」と表示してしまう。
    """

    # 実際の記録（サーバ判定後の ts / closed）。すべて買い。
    REAL = [
        {"sym": "GBP_JPY", "side": "long", "ts": 1788853090277,
         "closed": 1788866100000, "R": 1.5738, "open": False},
        {"sym": "AUD_JPY", "side": "long", "ts": 1788853090279,
         "closed": 1788866100000, "R": 1.5706, "open": False},
        {"sym": "USD_JPY", "side": "long", "ts": 1788856209992,
         "closed": 1788866100000, "R": 1.5913, "open": False},
        {"sym": "USD_JPY", "side": "long", "ts": 1789040076197,
         "closed": 1789043400000, "R": 1.5886, "open": False},
        {"sym": "EUR_JPY", "side": "long", "ts": 1789040977638,
         "closed": 1789043400000, "R": 1.5753, "open": False},
    ]

    def _run(self, rows):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function fwdClusters(")
        end = src.index("\n}", i) + 2
        script = src[i:end] + (
            "\nconsole.log(JSON.stringify(fwdClusters(" + json.dumps(rows) + ")));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_the_real_five_records_are_two_independent_events(self):
        got = self._run(self.REAL)
        self.assertEqual(len(got), 2, f"独立イベント数が違う: {got}")
        self.assertEqual(sorted(c["n"] for c in got), [2, 3])
        self.assertTrue(all(c["win"] for c in got))

    def test_opposite_sides_are_not_merged(self):
        """同じ時間帯でも方向が逆なら別の賭け。"""
        rows = [dict(self.REAL[0]), dict(self.REAL[1])]
        rows[1]["side"] = "short"
        self.assertEqual(len(self._run(rows)), 2)

    def test_non_overlapping_records_stay_separate(self):
        a = {"sym": "USD_JPY", "side": "long", "ts": 1000, "closed": 2000, "R": 1.6}
        b = {"sym": "USD_JPY", "side": "long", "ts": 3000, "closed": 4000, "R": -1.0}
        self.assertEqual(len(self._run([a, b])), 2)

    def test_a_chain_of_overlaps_becomes_one_event(self):
        """A-B-C と数珠つなぎに重なる場合も1つにまとめること。

        AとCは直接は重なっていないが、Bを介して同じ相場を見ている。"""
        rows = [
            {"sym": "USD_JPY", "side": "long", "ts": 1000, "closed": 2000, "R": 1.6},
            {"sym": "EUR_JPY", "side": "long", "ts": 1900, "closed": 3000, "R": 1.6},
            {"sym": "GBP_JPY", "side": "long", "ts": 2900, "closed": 4000, "R": -1.0},
        ]
        got = self._run(rows)
        self.assertEqual(len(got), 1, f"数珠つなぎがまとまっていない: {got}")
        self.assertEqual(got[0]["n"], 3)
        # まとまりのRは平均。2勝1敗なら (1.6+1.6-1.0)/3 = +0.733 で勝ち扱い
        self.assertAlmostEqual(got[0]["R"], (1.6 + 1.6 - 1.0) / 3, places=4)
        self.assertTrue(got[0]["win"])

    def test_a_cluster_that_nets_negative_is_a_loss(self):
        rows = [
            {"sym": "USD_JPY", "side": "long", "ts": 1000, "closed": 2000, "R": 1.6},
            {"sym": "EUR_JPY", "side": "long", "ts": 1000, "closed": 2000, "R": -1.0},
            {"sym": "GBP_JPY", "side": "long", "ts": 1000, "closed": 2000, "R": -1.0},
        ]
        got = self._run(rows)
        self.assertEqual(len(got), 1)
        self.assertFalse(got[0]["win"], "負け越しているまとまりを勝ちにしている")


class FastProfileTest(RunTestCase):
    """初動プロファイル：型の判定と、表示専用であること。

    実測(1年)で「行き過ぎた所ほど初動は速いが、期待値は上がらない」と出た。
    近いTPへ置き換えても改善しなかったので、判定には一切使わず表示だけに使う。
    ここが判定に混ざると、根拠の無いルールで売買することになる。
    """

    PROF = {
        "bars": 4, "bar_min": 15, "need_r": 1.0,
        "stretch": {"追いかけ(1.5ATR〜)": {"n": 1681, "fast_rate": 37, "mfe": 0.979,
                                     "advice": {"avg_r": -0.04, "ci_lo": -0.1, "ci_hi": 0.02}},
                    "初動(-0.3〜0.3ATR)": {"n": 94, "fast_rate": 17, "mfe": 0.575,
                                       "advice": {"avg_r": -0.103, "ci_lo": -0.35, "ci_hi": 0.143}},
                    "逆張り(-0.3ATR〜)": {"n": 200, "fast_rate": 20, "mfe": 0.65,
                                      "advice": {"avg_r": 0.02, "ci_lo": -0.1, "ci_hi": 0.14}}},
        "adx": {"適正(30〜40)": {"n": 986, "fast_rate": 31, "mfe": 0.824,
                              "advice": {"avg_r": -0.139, "ci_lo": -0.215, "ci_hi": -0.063}}},
        "rsi": {"強め(65〜75)": {"n": 2486, "fast_rate": 34, "mfe": 0.894,
                              "advice": {"avg_r": -0.058, "ci_lo": -0.107, "ci_hi": -0.009}}},
    }

    def test_stretch_band_follows_the_distance_from_the_ema(self):
        sc = {"price": 154.30, "ef": 154.10, "atr": 0.10, "rsi": 70.0, "adx": 33.0}
        got = F.fast_profile(sc, "買い", prof=self.PROF)     # 2.0ATR 上
        self.assertEqual(got["stretch"]["band"], "追いかけ(1.5ATR〜)")
        self.assertEqual(got["stretch"]["fast_rate"], 37)
        self.assertEqual(got["stretch"]["avg_r"], -0.04)
        sc2 = {"price": 154.11, "ef": 154.10, "atr": 0.10, "rsi": 70.0, "adx": 33.0}
        self.assertEqual(F.fast_profile(sc2, "買い", prof=self.PROF)["stretch"]["band"],
                         "初動(-0.3〜0.3ATR)")

    def test_the_distance_is_measured_in_the_trade_direction(self):
        """売りは『EMAより下』が行き過ぎ。方向を掛けないと逆に出る。"""
        sc = {"price": 153.90, "ef": 154.10, "atr": 0.10, "rsi": 30.0, "adx": 33.0}
        self.assertEqual(F.fast_profile(sc, "売り", prof=self.PROF)["stretch"]["band"],
                         "追いかけ(1.5ATR〜)")
        # 同じ場面でも買いから見れば「EMAより2ATR下」＝逆張り側になる
        self.assertEqual(F.fast_profile(sc, "買い", prof=self.PROF)["stretch"]["band"],
                         "逆張り(-0.3ATR〜)")

    def test_missing_backtest_gives_nothing_rather_than_a_guess(self):
        self.assertIsNone(F.fast_profile({"price": 1, "ef": 1, "atr": 0.1}, "買い", prof={}))
        self.assertIsNone(F.fast_profile(None, "買い", prof=self.PROF))

    def test_unknown_band_is_skipped_not_faked(self):
        prof = {"bars": 4, "bar_min": 15, "need_r": 1.0, "adx": {"適正(30〜40)": {}}}
        self.assertIsNone(F.fast_profile({"price": 1.0, "ef": 1.0, "atr": 0.1,
                                          "adx": 99.0, "rsi": 50.0}, "買い", prof=prof))

    def test_profile_never_changes_the_verdict(self):
        """判定に混ざっていないこと。backtest.json が無くても signal は同じ。"""
        self.addCleanup(setattr, F, "BT_FILE", F.BT_FILE)
        F._FAST_PROFILE.clear()
        self.addCleanup(F._FAST_PROFILE.clear)
        F.BT_FILE = os.path.join(self.dir, "nope.json")
        F.MODE = "day"; F.P = F.PARAMS["day"]
        sides = [F.entry_side("USD_JPY", v, 55.0, F.P["th"]) for v in (-0.9, 0.0, 0.9)]
        self.assertEqual(sides, ["売り", None, "買い"])
        self.assertIsNone(F.fast_profile({"price": 1, "ef": 1, "atr": 0.1}, "買い"))


class SubNotifyTest(RunTestCase):
    """副通知：運用モード以外からの参考シグナル。

    mtfは「戻りを待つ」ルールなので、戻りの無い一方向相場では通知が
    一度も出ない（9/3〜9/9 は全通貨500pips前後の一方向で、7,088サンプル中
    上位足は全期間4h↓、15分足RSIが60以上は5.8%だけだった）。
    そこで別モードの合図を参考として足せるようにした。ただし
    デイ全体は -0.077R [-0.115,-0.039] で負けが確定しているので、
    前半後半の検証で唯一そのまま通用した ADX40以上 を既定の絞り込みにする。
      絞り込みなし 前半 -0.083 → 後半 -0.071
      ADX40以上   前半 +0.043 → 後半 +0.041
    """

    def _mode_file(self, body):
        self.write(F.MODE_FILE, body)

    def test_no_sub_setting_means_no_sub_notification(self):
        self._mode_file({"mode": "mtf"})
        self.assertEqual(F.sub_modes(), [])
        self.assertEqual(F.sub_mode_signals({"positions": []}), ([], []))

    def test_the_operating_mode_is_never_duplicated(self):
        """運用モードと同じ副モードは落とす（同じ通知が二重に飛ぶため）。"""
        F.MODE = "mtf"
        self._mode_file({"mode": "mtf", "sub": [{"mode": "mtf"}, {"mode": "day"}]})
        self.assertEqual([x["mode"] for x in F.sub_modes()], ["day"])

    def test_day_defaults_to_the_adx_filter(self):
        """デイを指定したら、既定で ADX40以上 に絞る。

        絞り込み無しのデイは1年4,069件で負けが確定しているので、
        既定を「そのまま全部流す」にしてはいけない。"""
        F.MODE = "mtf"
        self._mode_file({"mode": "mtf", "sub": ["day"]})
        self.assertEqual(F.sub_modes(), [{"mode": "day", "filter": "adx40"}])

    def test_unknown_mode_and_filter_are_rejected(self):
        F.MODE = "mtf"
        self._mode_file({"mode": "mtf", "sub": [{"mode": "nope"},
                                                {"mode": "day", "filter": "でたらめ"}]})
        self.assertEqual(F.sub_modes(), [{"mode": "day", "filter": "all"}])

    def test_adx_filter_blocks_weak_trends(self):
        self.assertTrue(F.SUB_FILTERS["adx40"][0]({"adx": 40.0}))
        self.assertTrue(F.SUB_FILTERS["adx40"][0]({"adx": 55.0}))
        self.assertFalse(F.SUB_FILTERS["adx40"][0]({"adx": 39.9}))
        self.assertFalse(F.SUB_FILTERS["adx40"][0]({"adx": None}))

    def _fake_score(self, adx, side="買い"):
        return {"price": 154.0, "adx": adx, "rsi": 60.0, "score": 0.55,
                "tp_pips": 24.0, "sl_pips": 15.0, "side": side,
                "tech": 0.5, "fund": 0.1}

    def test_filtered_out_signals_are_not_notified(self):
        self.addCleanup(setattr, F, "score_pair", F.__dict__["score_pair"])
        self.addCleanup(setattr, F, "in_blackout", F.__dict__["in_blackout"])
        F.in_blackout = lambda sym: False
        # 上位足の向きはモックの値動き（実行日で変わる）から出るので、ここでは中立に固定する。
        # 固定しないと、日によって1通貨が「上位足と逆行」で落ちてテストが揺れる。
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.score_pair = lambda sym, oh: self._fake_score(20.0)
        parts, _ = F.sub_mode_signals({"positions": []},
                                      subs=[{"mode": "day", "filter": "adx40"}])
        self.assertEqual(parts, [], "ADXが足りないのに参考通知を出している")
        F.score_pair = lambda sym, oh: self._fake_score(45.0)
        parts, ev = F.sub_mode_signals({"positions": []},
                                       subs=[{"mode": "day", "filter": "adx40"}])
        self.assertEqual(len(parts), len(F.SYMBOLS))
        self.assertEqual(len(ev), len(F.SYMBOLS))

    def test_the_text_says_it_is_not_the_operating_mode(self):
        """参考であること・実測値・登録時のモードを必ず本文に入れること。

        ここが抜けると、運用モードの合図と同じものだと思って入ってしまう。"""
        self.addCleanup(setattr, F, "score_pair", F.__dict__["score_pair"])
        self.addCleanup(setattr, F, "in_blackout", F.__dict__["in_blackout"])
        F.in_blackout = lambda sym: False
        # 上位足の向きはモックの値動き（実行日で変わる）から出るので、ここでは中立に固定する。
        # 固定しないと、日によって1通貨が「上位足と逆行」で落ちてテストが揺れる。
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.score_pair = lambda sym, oh: self._fake_score(45.0)
        txt = F.sub_mode_signals({"positions": []},
                                 subs=[{"mode": "day", "filter": "adx40"}])[0][0]
        self.assertIn("参考", txt)
        self.assertIn("運用は", txt)
        # 記録されないと書いてはいけない。参考モードの合図も、アプリを開いていれば
        # 前向き検証に残る（subLiveSignals が fwdRecord を呼ぶ）。
        self.assertNotIn("記録されません", txt)
        self.assertIn("前向き検証にも残ります", txt)
        self.assertIn("ADX40以上に限定", txt)
        self.assertIn("+0.04R", txt)
        self.assertIn("-0.077R", txt)
        self.assertIn("デイ", txt)

    def test_held_symbols_are_skipped(self):
        """保有中の通貨は本体と同じ理由で見送る（重複・両建てを避ける）。"""
        self.addCleanup(setattr, F, "score_pair", F.__dict__["score_pair"])
        self.addCleanup(setattr, F, "in_blackout", F.__dict__["in_blackout"])
        F.in_blackout = lambda sym: False
        # 上位足の向きはモックの値動き（実行日で変わる）から出るので、ここでは中立に固定する。
        # 固定しないと、日によって1通貨が「上位足と逆行」で落ちてテストが揺れる。
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.score_pair = lambda sym, oh: self._fake_score(45.0)
        data = {"positions": [{"symbol": F.SYMBOLS[0], "side": "short",
                               "status": "open"}]}
        parts, _ = F.sub_mode_signals(data, subs=[{"mode": "day", "filter": "adx40"}])
        self.assertEqual(len(parts), len(F.SYMBOLS) - 1)
        self.assertNotIn(F.SYMBOLS[0], "".join(parts))

    def test_the_same_signal_is_not_repeated_every_run(self):
        """合図が続いているあいだ、5分ごとに同じ通知を出さないこと。

        本体は status.json の前回値で抑えているが、副通知は status.json に
        載らないので自前の状態ファイルで抑える。"""
        self.addCleanup(setattr, F, "score_pair", F.__dict__["score_pair"])
        self.addCleanup(setattr, F, "in_blackout", F.__dict__["in_blackout"])
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.in_blackout = lambda sym: False
        F.mtf_view = lambda sym: {"aligned": 0}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.score_pair = lambda sym, oh: self._fake_score(45.0)
        subs = [{"mode": "day", "filter": "adx40"}]
        first, _ = F.sub_mode_signals({"positions": []}, subs=subs)
        self.assertEqual(len(first), len(F.SYMBOLS))
        again, _ = F.sub_mode_signals({"positions": []}, subs=subs)
        self.assertEqual(again, [], "同じ合図を毎回送り直している")
        # 向きが変われば新しい合図として送る
        F.score_pair = lambda sym, oh: self._fake_score(45.0, side="売り")
        flipped, _ = F.sub_mode_signals({"positions": []}, subs=subs)
        self.assertEqual(len(flipped), len(F.SYMBOLS))

    def test_the_operating_mode_verdict_is_untouched(self):
        """副通知を出しても、運用モードの設定が書き換わっていないこと。"""
        self.addCleanup(setattr, F, "score_pair", F.__dict__["score_pair"])
        self.addCleanup(setattr, F, "in_blackout", F.__dict__["in_blackout"])
        F.in_blackout = lambda sym: False
        # 上位足の向きはモックの値動き（実行日で変わる）から出るので、ここでは中立に固定する。
        # 固定しないと、日によって1通貨が「上位足と逆行」で落ちてテストが揺れる。
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.score_pair = lambda sym, oh: self._fake_score(45.0)
        F.sub_mode_signals({"positions": []}, subs=[{"mode": "day", "filter": "adx40"}])
        self.assertEqual(F.MODE, "mtf")
        self.assertIs(F.P, F.PARAMS["mtf"])

    def test_at_most_two_sub_modes(self):
        F.MODE = "mtf"
        self._mode_file({"mode": "mtf", "sub": ["day", "swing", "scalp"]})
        self.assertEqual(len(F.sub_modes()), 2)


class SubFilterParityTest(unittest.TestCase):
    """参考通知の絞り込みが、サーバー(Python)と⚡ライブ(画面)で一致すること。

    LINEへの経路は2つある。サーバー通知は api.line.me へ直接送っていて
    Cloudflare Worker を通らず、⚡ライブは Worker 経由。最初はサーバー側
    にしか参考通知を入れていなかった。
    絞り込みがズレると、同じ場面でサーバーからは届くのにライブからは
    届かない（逆も）という状態になる。entrySide で実際に起きた事故なので
    ここで固定する。
    """

    ADX = (None, 0, 19.9, 20, 25, 30, 39.9, 40, 40.1, 55, 70, 99)

    def test_adx_filter_matches_the_dashboard(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function subFilterOK(")
        end = src.index("\n}", i) + 2
        cases = [{"adx": a} for a in self.ADX]
        script = src[i:end] + (
            "\nconsole.log(JSON.stringify(" + json.dumps(cases)
            + ".map(sc=>subFilterOK('adx40',sc))));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        js = json.loads(out.stdout)
        fn = F.SUB_FILTERS["adx40"][0]
        for (a, got) in zip(self.ADX, js):
            self.assertEqual(fn({"adx": a}), got, f"ADX={a}: python={fn({'adx': a})} / 画面={got}")

    def test_the_dashboard_knows_the_same_sub_modes(self):
        """画面の SUB_INFO と Python の既定の絞り込みが食い違わないこと。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("var SUB_INFO=")
        chunk = src[i:src.index("function subLabel", i)]
        for mode, fname in F.SUB_DEFAULT_FILTER.items():
            if mode == "mtf":
                continue                       # mtfは運用モード側なので画面の一覧には無い
            self.assertIn(mode + ":{", chunk, f"画面に {mode} の説明が無い")
            self.assertIn("filter:'" + fname + "'", chunk,
                          f"{mode} の既定の絞り込みが画面とズレている")


class StatsShortfallTest(unittest.TestCase):
    """統計が出せない時に、件数不足なのか取得失敗なのかが分かること。

    「USD/JPYだけ想定保有時間とTP勝率が出ない」という形で分からなくなった。
    原因は件数不足だけで判定には影響しないが、欄がまるごと消えるため
    不具合と区別が付かなかった。実測(1年261日)の1銘柄あたり20日の件数は
      スイング USD/JPY 9.0 / EUR/JPY 5.4 / GBP/JPY 8.8 / AUD/JPY 6.3
    で、表示に必要な8件をまたぐ。出たり出なかったりするのが正常。
    """

    def _run(self, js_tail):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function simStats(sym,oh,P,barMin,sides,out){")
        end = src.index("\n// 拡張v2", i)
        head = ("function median(a){if(!a.length)return null;const s=a.slice()"
                ".sort((x,y)=>x-y),m=s.length>>1;"
                "return s.length%2?s[m]:(s[m-1]+s[m])/2;}\nconst PS_=0.01;\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(head + src[i:end] + js_tail); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def _bars(self, n):
        # 高安終。使うのは sides を外から渡すので中身は単調で良い
        return [[100.0 + i * 0.05, 99.9 + i * 0.05, 100.0 + i * 0.05] for i in range(n)]

    def test_the_count_is_reported_even_when_it_is_too_small(self):
        """8件に満たなくても、件数は out に書き戻すこと。"""
        P = {"ema_s": 5, "macd": [3, 6, 3], "adx": 3, "atr": 5}
        tail = ("\nconst P=" + json.dumps(P) + ";\n"
                "const oh=" + json.dumps(self._bars(120)) + ";\n"
                "const sides=oh.map((_,i)=>(i>=20&&i%20===0)"
                "?{side:'買い',tpp:5,slp:5}:null);\n"
                "const out={};const st=simStats('USD_JPY',oh,P,60,sides,out);\n"
                "console.log(JSON.stringify({n:out.n,st:st===null?null:st.n}));\n")
        got = self._run(tail)
        self.assertIsNotNone(got["n"], "件数が書き戻されていない")
        self.assertLess(got["n"], 8)
        self.assertIsNone(got["st"], "8件未満なのに統計を返している")

    def test_enough_samples_still_return_stats(self):
        """従来どおり、8件以上なら統計を返すこと（しきい値は変えていない）。"""
        P = {"ema_s": 5, "macd": [3, 6, 3], "adx": 3, "atr": 5}
        tail = ("\nconst P=" + json.dumps(P) + ";\n"
                "const oh=" + json.dumps(self._bars(400)) + ";\n"
                "const sides=oh.map((_,i)=>(i>=20&&i%20===0)"
                "?{side:'買い',tpp:5,slp:5}:null);\n"
                "const out={};const st=simStats('USD_JPY',oh,P,60,sides,out);\n"
                "console.log(JSON.stringify({n:out.n,ok:!!st,wr:st&&st.winRate}));\n")
        got = self._run(tail)
        self.assertGreaterEqual(got["n"], 8)
        self.assertTrue(got["ok"], "8件以上あるのに統計が出ていない")


class PositionModeStickyTest(unittest.TestCase):
    """建玉は、画面のモードを切り替えても『建てた時のモードの物差し』で判定すること。

    実際に起きたこと: スイングで建てた USD/JPY を、画面を運用モード(mtf)へ
    戻したとたん「入った根拠が弱まった」に変わった。サーバーは同じ時刻に
    🟢ホールド「入った根拠が続いている（スコア+0.47）」と判定していた。

    原因は computeOpen() が建玉の mode と、サーバーの adv_* を
    落としていたこと。holdAligned/holdBasis/posAdvice はどれも
    p.mode を読む作りだったが、無いので全部【画面のモード】に
    フォールバックしていた。用意してあったサーバー判定の代替も、
    adv_label が落ちているので働いていなかった。
    """

    def _eval(self, tail, extra=""):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function computeOpen(){")
        end = src.index("function posMode(p){")
        end = src.index("\n", end) + 1
        head = ("const PS=0.01;\nfunction tpsl(p){return[null,null];}\n"
                "let PRICE={},S={mode:'mtf',open_positions:[]},POS={positions:[]};\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(head + src[i:end] + extra + tail); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    REAL_POS = {"id": "p1789085633538", "symbol": "USD_JPY", "side": "long",
                "entry": 154.388, "lot": 3000, "status": "open",
                "entry_mode": "swing", "mode": "swing"}
    REAL_SRV = {"id": "p1789085633538", "symbol": "USD_JPY",
                "adv_level": "hold", "adv_label": "🟢 ホールド",
                "adv_reason": "入った根拠が続いている（スコア+0.47）",
                "mode": "swing"}

    def test_the_position_keeps_its_own_mode(self):
        """画面がmtfでも、建玉のモードはスイングのまま読めること。"""
        tail = ("\nPOS={positions:[" + json.dumps(self.REAL_POS) + "]};\n"
                "const o=computeOpen()[0];\n"
                "console.log(JSON.stringify({mode:o.mode,pm:posMode(o)}));\n")
        got = self._eval(tail)
        self.assertEqual(got["mode"], "swing", "建玉のモードが落ちている")
        self.assertEqual(got["pm"], "swing", "画面のモードに引きずられている")

    def test_the_server_verdict_reaches_the_card(self):
        """サーバーが出した判定が建玉に届くこと（代替が働く前提）。"""
        tail = ("\nPOS={positions:[" + json.dumps(self.REAL_POS) + "]};\n"
                "S.open_positions=[" + json.dumps(self.REAL_SRV) + "];\n"
                "const o=computeOpen()[0];\n"
                "console.log(JSON.stringify({lab:o.adv_label,lv:o.adv_level,rs:o.adv_reason}));\n")
        got = self._eval(tail)
        self.assertEqual(got["lab"], "🟢 ホールド", "サーバー判定が届いていない")
        self.assertEqual(got["lv"], "hold")
        self.assertIn("根拠が続いている", got["rs"])

    def test_a_position_without_a_mode_falls_back_to_the_screen(self):
        """モードを持たない古い建玉は従来どおり画面のモードで見る。"""
        old = dict(self.REAL_POS); old.pop("mode"); old.pop("entry_mode")
        tail = ("\nPOS={positions:[" + json.dumps(old) + "]};\n"
                "console.log(JSON.stringify({pm:posMode(computeOpen()[0])}));\n")
        self.assertEqual(self._eval(tail)["pm"], "mtf")

    def test_entry_mode_alone_is_enough(self):
        """mode が無くても entry_mode があればそちらを使う。"""
        only = dict(self.REAL_POS); only.pop("mode")
        tail = ("\nPOS={positions:[" + json.dumps(only) + "]};\n"
                "console.log(JSON.stringify({pm:posMode(computeOpen()[0])}));\n")
        self.assertEqual(self._eval(tail)["pm"], "swing")


class ModeCompareTest(unittest.TestCase):
    """ツール画面のモード別くらべ。混ぜてはいけないものを混ぜないこと。

    4つのモードは1年ぶんの実測で期待値がまるで違う。
      mtf +0.063R / スイング +0.018R / デイ -0.077R / スキャル -0.300R
    これを1つの集計にまとめると、どの数字も意味を失う。
    """

    # modeSrc='position' は「建玉自身のモードを保存した記録」。
    # これが無いものは、当時の画面モードを写しただけかもしれないので数えない。
    TRADES = [
        # 同じ時間帯・同じ方向のmtf 2件（円が動けば一斉に同じ結果＝独立1回）
        {"mode": "mtf", "modeSrc": "position", "side": "買い", "yen": 820,
         "pips": 12.4, "sl_pips": 21.0,
         "opened_at": "2026-09-08 16:38 JST", "closed_at": "2026-09-08 20:10 JST"},
        {"mode": "mtf", "modeSrc": "position", "side": "買い", "yen": -640,
         "pips": -9.8, "sl_pips": 21.0,
         "opened_at": "2026-09-08 16:40 JST", "closed_at": "2026-09-08 20:02 JST"},
        {"mode": "swing", "modeSrc": "position", "side": "買い", "yen": 99,
         "pips": 3.3, "sl_pips": 42.2,
         "opened_at": "2026-09-11 11:15 JST", "closed_at": "2026-09-11 11:22 JST"},
        {"mode": "day", "modeSrc": "position", "side": "売り", "yen": -725,
         "pips": -8.1, "sl_pips": 15.0,
         "opened_at": "2026-09-11 00:37 JST", "closed_at": "2026-09-11 01:10 JST"},
        {"side": "買い", "yen": 300, "pips": 5.0},          # モード不明
    ]
    # 実際の backtest.json と同じ4モード（取引が1件も無いモードも検証値は出す）
    BT = {"modes": {
        "mtf": {"policies": {"advice": {"avg_r": 0.063, "ci_lo": -0.025,
                                        "ci_hi": 0.150, "n": 709}}},
        "swing": {"policies": {"advice": {"avg_r": 0.018, "ci_lo": -0.105,
                                          "ci_hi": 0.141, "n": 386}}},
        "day": {"policies": {"advice": {"avg_r": -0.077, "ci_lo": -0.115,
                                        "ci_hi": -0.039, "n": 4069}}},
        "scalp": {"policies": {"advice": {"avg_r": -0.300, "ci_lo": -0.338,
                                          "ci_hi": -0.262, "n": 4077}}}}}

    def _render(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いのでツール画面を実行できない")
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            src = f.read()
        part1 = src[src.index("function _tJst"):src.index("function _scoreBand")]
        part2 = src[src.index("var SPREAD_PIPS_T"):src.index("function renderCostPanel")]
        script = (
            "let OUT='';\n"
            "global.document={getElementById:()=>({set innerHTML(v){OUT=v;}})};\n"
            + part1 + part2
            + "function loadTrades(){return " + json.dumps(self.TRADES) + ";}\n"
            + "BT_CACHE=" + json.dumps(self.BT) + ";\n"
            "renderModeCompare();\nconsole.log(OUT);\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_every_mode_has_its_own_row(self):
        """取引が1件も無いモードも、検証値だけは並べること。

        スキャルは実測 -0.300R で、触っていなくても「触らない方が良い」
        ことが一覧で分かる必要がある。"""
        html = self._render()
        for lab in ("mtf(上位足押し目)", "スイング(1時間)", "デイ(15分)", "スキャル(1分)"):
            self.assertIn(lab, html, f"{lab} の行が無い")
        self.assertIn("-0.3R", html.replace("-0.300R", "-0.3R"))

    def test_simultaneous_same_direction_trades_count_as_one(self):
        """同時刻・同方向のmtf2件は独立1回として数えること。"""
        html = self._render()
        self.assertIn("2件（独立1）", html)

    def test_the_layout_has_no_fixed_width_that_can_overflow(self):
        """棒を固定幅にしないこと。

        最初は8列の表＋104px固定幅の棒で作ったため、スマホで右端が
        画面外へはみ出し、検証Rの列が見えなくなった。
        棒は残り幅いっぱい(flex)に伸びる .mtrack を使う。"""
        html = self._render()
        self.assertIn('class="mtrack"', html)
        self.assertNotIn("<table", html, "表に戻すと幅が固定されてはみ出す")
        self.assertNotIn("width:104px", html)
        self.assertNotIn("display:inline-block;width:", html)

    def test_unknown_mode_is_excluded_and_reported(self):
        """モード不明は集計に混ぜず、件数を出して気づけるようにすること。"""
        html = self._render()
        self.assertIn("モード不明が1件", html)

    def test_a_mode_without_provenance_is_not_counted(self):
        """出所の無いモード札は数えないこと。

        実際に起きたこと: 画面には mtf 14件と出ていたが、その札は
        「当時の運用モード」を写しただけで、mtfの取引ではなかった。"""
        keep = self.TRADES
        try:
            self.TRADES = [dict(x) for x in keep]
            for x in self.TRADES:
                x.pop("modeSrc", None)
            html = self._render()
        finally:
            self.TRADES = keep
        self.assertIn("モード不明が5件", html)
        self.assertNotIn("2件（独立1）", html, "出所の無い札をモード別に数えている")

    def test_a_small_sample_says_when_and_which_way(self):
        """件数が少ないモードは、期間と売買の内訳を必ず添えること。

        実際に起きたこと: mtf 5件・勝率80%・+0.61R と出たが、
        中身は9/02〜9/03のすべて売りで、実質ひとつの相場だった。
        平均だけ見せると、5回別々に確かめたように読めてしまう。"""
        html = self._render()
        self.assertIn("すべて買い", html, "売買の内訳が出ていない")
        self.assertIn("9/8", html.replace("9月8日", "9/8"), "期間が出ていない")

    def test_a_large_sample_does_not_carry_the_note(self):
        """件数が十分なモードには付けない（意味が無いうえに場所を食う）。"""
        keep = self.TRADES
        try:
            self.TRADES = [dict(keep[3]) for _ in range(25)]
            for i, x in enumerate(self.TRADES):
                x["opened_at"] = "2026-09-%02d 00:37 JST" % (i % 28 + 1)
            html = self._render()
        finally:
            self.TRADES = keep
        self.assertNotIn("すべて売り", html)

    def test_the_unknown_note_does_not_promise_a_link_that_cannot_happen(self):
        """記録簿に無い取引を「押せば紐付く」と書かないこと。"""
        html = self._render()
        self.assertIn("材料そのものがありません", html)

    def test_the_backtest_expectation_is_shown_next_to_it(self):
        """実測のとなりにバックテストの期待値を置くこと。

        件数が少ないうちは実測より検証値の方が当てになるので、
        必ず並べて出す。"""
        html = self._render()
        self.assertIn("+0.063R", html)
        self.assertIn("-0.077R", html)
        self.assertIn("検証", html)

    def test_r_uses_the_trade_own_stop_width(self):
        """1Rはその取引のSL幅。モードの目安で代用しないこと。

        スイングの +3.3pips は SL42.2pips なので +0.08R。
        デイの目安(9pips)で割ると +0.37R になり、4倍以上ずれる。"""
        html = self._render()
        self.assertIn("+0.08R", html)
        self.assertNotIn("+0.37R", html)


class TechFundWeightTest(unittest.TestCase):
    """テク:ファンダの配分が、画面のモードではなく計算対象のモードに従うこと。

    実害が出た例: スイングの建玉を画面mtfで見ると
    「損切り推奨（スコア-0.30）」と出て、画面スイングでは別の判定になった。
    スイングの配分(0.45:0.55)なら買いのスコアの下限は
      0.45×(-1) + 0.55×0.5 = -0.175
    なので -0.30 はスイングでは到達できない。損切りのしきい値は -0.25 なので、
    配分を取り違えると届かないはずの判定が出てしまう。
    """

    def _tfw(self, screen, P):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function tfw(P){")
        line = src[i:src.index("\n", i)]
        script = ("let S=" + json.dumps({"mode": screen}) + ";\n" + line
                  + "\nconsole.log(JSON.stringify(tfw(" + json.dumps(P) + ")));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def _py(self, mode):
        with F.use_mode(mode):
            return {"t": F.TECH_W, "f": F.FUND_W}

    def test_matches_python_for_every_mode(self):
        for mode in F.PARAMS:
            want = self._py(mode)
            got = self._tfw("mtf", {"mode": mode})       # 画面はわざと別モード
            self.assertAlmostEqual(got["t"], want["t"], places=6,
                                   msg=f"{mode}: テク配分が Python と違う")
            self.assertAlmostEqual(got["f"], want["f"], places=6,
                                   msg=f"{mode}: ファンダ配分が Python と違う")

    def test_the_screen_mode_does_not_leak_in(self):
        """画面をどのモードにしても、渡したモードの配分が返ること。"""
        for screen in ("scalp", "day", "swing", "mtf"):
            self.assertEqual(self._tfw(screen, {"mode": "swing"}),
                             {"t": 0.45, "f": 0.55}, f"画面{screen}で漏れている")
            self.assertEqual(self._tfw(screen, {"mode": "mtf"}),
                             {"t": 0.85, "f": 0.15}, f"画面{screen}で漏れている")

    def test_falls_back_to_the_screen_when_no_mode_is_given(self):
        """モードを渡さない古い呼び出しは従来どおり画面のモードで動く。"""
        self.assertEqual(self._tfw("swing", None), {"t": 0.45, "f": 0.55})
        self.assertEqual(self._tfw("day", None), {"t": 0.85, "f": 0.15})

    def test_a_swing_buy_can_never_reach_the_cut_threshold(self):
        """スイングの買いはスコア-0.175より下に行けない＝あの-0.30は別配分だった。

        これは不具合ではなく配分の帰結だが、ここが崩れると
        「スイングで損切り推奨が出た＝配分が壊れている」と判断できなくなる。"""
        w = self._py("swing")
        fund_bias = 0.5                      # index.html の FUND_BIAS[USD_JPY]
        floor = w["t"] * -1 + w["f"] * fund_bias
        self.assertAlmostEqual(floor, -0.175, places=6)
        self.assertGreater(floor, -0.25, "スイング買いが損切りのしきい値に届いている")

    def test_every_mode_entry_carries_its_name(self):
        """JS_PARAMS の各モードが自分の名前を持つこと（tfw の判断材料）。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const JS_PARAMS={")
        chunk = src[i:src.index("function holdTxt", i)]
        for mode in F.PARAMS:
            self.assertIn(mode + ":{mode:'" + mode + "'", chunk,
                          f"{mode} に mode 名が無い")


class ReachableThresholdTest(unittest.TestCase):
    """しきい値が、その値の到達範囲の外に置かれていないこと。

    スコアは total = TECH_W*tech + FUND_W*fund で、tech は [-1,1]、
    fund は FUND_BIAS の固定値。つまり到達範囲は
      [TECH_W*(-1)+FUND_W*fund,  TECH_W*(+1)+FUND_W*fund]
    に限られる。この外にしきい値を置くと、その分岐は一度も通らない。

    実際に2件あった（どちらもスイング・4通貨すべて）。
      売りシグナル  total<=-0.45 が必要だが下限は -0.175〜-0.230
        → 1年386件すべて買い。売りは構造上1件も出せなかった。
      買いの損切り  total<=-0.25 が必要だが下限は同上
        → 「入った根拠が消えた」の損切り推奨が出ない。
    黙って死んだ分岐になるので、ここで数値として固定する。
    """

    ADV_OPP = 0.25          # fx_signal.py / index.html で共有

    def _range(self, mode, sym):
        with F.use_mode(mode):
            t, f = F.TECH_W, F.FUND_W
        fb = F.FUND_BIAS.get(sym, 0.0)
        return (t * -1 + f * fb, t * 1 + f * fb)

    def test_entry_thresholds_are_reachable_in_both_directions(self):
        dead = []
        for mode in F.PARAMS:
            if F.PARAMS[mode].get("rule") == "mtf_pullback":
                continue                      # mtfはRSIで判定するので th を使わない
            th = F.PARAMS[mode]["th"]
            for sym in F.SYMBOLS:
                lo, hi = self._range(mode, sym)
                if hi < th:
                    dead.append(f"{mode}/{sym} 買い(>= {th})")
                if lo > -th:
                    dead.append(f"{mode}/{sym} 売り(<= -{th})")
        # スイングの売りは現状すべて到達不能。直したらこの期待値を更新すること。
        self.assertEqual(
            sorted(dead),
            sorted(f"swing/{s} 売り(<= -0.45)" for s in F.SYMBOLS),
            "到達できないエントリー判定が増減した")

    def test_the_cut_threshold_is_reachable(self):
        dead = []
        for mode in F.PARAMS:
            for sym in F.SYMBOLS:
                lo, hi = self._range(mode, sym)
                if lo > -self.ADV_OPP:
                    dead.append(f"{mode}/{sym} 買いの損切り")
                if -hi > -self.ADV_OPP:
                    dead.append(f"{mode}/{sym} 売りの損切り")
        self.assertEqual(
            sorted(dead),
            sorted(f"swing/{s} 買いの損切り" for s in F.SYMBOLS),
            "到達できない損切り判定が増減した")

    def test_the_measured_swing_trades_include_sells(self):
        """実測で、スイングに売りが出ていること。

        判定を total から tech に直す前は 1年386件すべて買いだった。直した後の検証
        （2026-11-03時点 710件）では売り353・買い357。売りが0に戻ったら不具合の再発。
        まだ直す前の検証結果しか無い間（買いだけ）は、再計算を待つ。

        backtest.json が無い環境では飛ばす。"""
        path = os.path.join(ROOT, "data", "backtest.json")
        if not os.path.exists(path):
            self.skipTest("backtest.json が無い")
        with open(path, encoding="utf-8") as f:
            sw = (json.load(f).get("modes") or {}).get("swing") or {}
        side = ((sw.get("fast") or {}).get("side")) or {}
        if not side:
            self.skipTest("side の集計がまだ無い")
        self.assertIn("売り", side, "スイングが買いしか出していない（判定が total に戻っていないか）")
        self.assertIn("買い", side)


class CanSignalTest(RunTestCase):
    """出せない向きを「優勢」とだけ出さないこと。

    スイングは total（テク0.45＋ファンダ0.55）で判定していた頃、構造上売れなかった
    （下限 -0.175〜-0.230、売りに必要なのは -0.45）。2026-11-01 から向きは tech で決める
    （judge="tech"）ので売れる。ここでは、total判定に戻すと売れなくなる仕組みも固定しておく。
    """

    OLD_SWING = {k: v for k, v in F.PARAMS["swing"].items() if k != "judge"}

    def test_score_range_is_fixed_per_mode(self):
        F.MODE = "swing"; F.P = F.PARAMS["swing"]; F.TECH_W, F.FUND_W = 0.45, 0.55
        self.assertEqual(F.score_range("USD_JPY"), (-1.0, 1.0), "tech判定は対称")
        F.P = self.OLD_SWING
        lo, hi = F.score_range("USD_JPY")
        self.assertAlmostEqual(lo, -0.175, places=6)
        self.assertAlmostEqual(hi, 0.725, places=6)
        F.MODE = "day"; F.P = F.PARAMS["day"]; F.TECH_W, F.FUND_W = 0.85, 0.15
        lo, hi = F.score_range("USD_JPY")
        self.assertAlmostEqual(lo, -0.775, places=6)
        self.assertAlmostEqual(hi, 0.925, places=6)

    def test_swing_can_sell_after_the_tech_fix(self):
        F.MODE = "swing"; F.P = F.PARAMS["swing"]; F.TECH_W, F.FUND_W = 0.45, 0.55
        self.assertTrue(F.can_signal(1))
        self.assertTrue(F.can_signal(-1), "スイングがまた売れなくなっている（1年374件すべて買いだった不具合）")
        F.P = self.OLD_SWING
        self.assertFalse(F.can_signal(-1), "total判定だと売れない、という前提が崩れている")
        for m in ("scalp", "day"):
            F.MODE = m; F.P = F.PARAMS[m]; F.TECH_W, F.FUND_W = 0.85, 0.15
            self.assertTrue(F.can_signal(1), m)
            self.assertTrue(F.can_signal(-1), m)

    def test_mtf_is_always_allowed(self):
        """mtfはRSIで判定するので th を使わない＝範囲の制約を受けない。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]; F.TECH_W, F.FUND_W = 0.85, 0.15
        self.assertTrue(F.can_signal(1))
        self.assertTrue(F.can_signal(-1))

    def test_the_card_says_so_instead_of_just_sell_bias(self):
        F.MODE = "swing"; F.P = self.OLD_SWING; F.TECH_W, F.FUND_W = 0.45, 0.55
        self.assertIn("買いしか出せません", F.pair_bias(-0.10, 40.0, 0))
        self.assertEqual(F.pair_bias(0.30, 60.0, 0), "買い優勢")
        F.P = F.PARAMS["swing"]
        self.assertEqual(F.pair_bias(-0.10, 40.0, 0), "売り優勢", "直したのに『買いしか出せません』と出ている")
        F.MODE = "day"; F.P = F.PARAMS["day"]; F.TECH_W, F.FUND_W = 0.85, 0.15
        self.assertEqual(F.pair_bias(-0.10, 40.0, 0), "売り優勢")

    def test_the_dashboard_agrees(self):
        """画面側 canSignalJs() と Python can_signal() が一致すること。"""
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function scoreRangeJs(")
        end = src.index("\n}", src.index("function canSignalJs(")) + 2
        tfw = src[src.index("function tfw(P){"):src.index("\n", src.index("function tfw(P){"))]
        head = ("const SYMS=" + json.dumps(list(F.SYMBOLS)) + ";\n"
                "const FUND_BIAS=" + json.dumps(F.FUND_BIAS) + ";\nlet S={mode:'day'};\n")
        cases = [{"mode": m, "th": F.PARAMS[m]["th"],
                  **({"rule": "mtf_pullback"} if F.PARAMS[m].get("rule") else {}),
                  **({"judge": F.PARAMS[m]["judge"]} if F.PARAMS[m].get("judge") else {})}
                 for m in F.PARAMS]
        script = (head + tfw + "\n" + src[i:end]
                  + "\nconsole.log(JSON.stringify(" + json.dumps(cases)
                  + ".map(P=>[canSignalJs(1,P),canSignalJs(-1,P)])));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        js = json.loads(out.stdout)
        for mode, (jb, js_) in zip(F.PARAMS, js):
            with F.use_mode(mode):
                self.assertEqual(F.can_signal(1), jb, f"{mode} 買い")
                self.assertEqual(F.can_signal(-1), js_, f"{mode} 売り")


class LiveModeRaceTest(unittest.TestCase):
    """⚡ライブが、途中でモードが変わっても混ざらないこと。

    liveSignals() は足の取得で await する。以前は P（足と係数）だけを先に
    確定させ、判定ブロック・通知文のラベル・総合判定の重み・統計の参照は
    await の【後】に S.mode を読んでいた。その間に S.mode が変わると、
    デイの係数で計算した合図に mtf のラベルが付き、
    「画面と運用が違うなら送らない」ガードも新しい S.mode で評価されて素通りする。

    実際に起きた例: 2026-09-11 20:46 EUR/JPY
      「⚡ライブ EUR_JPY 売り（上位足フォロー）TP+25.5p / SL-15.9p」
      mtfのSLは15分ATR×1.95、デイは×1.3。同じ足・同じATRなので比は必ず
      1.50 になるはずが、同時刻のデイのカード(SL15.5p)との比は 1.026 だった。
    """

    def _src(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            return f.read()

    def _live_body(self):
        """liveSignals() の本体を波括弧の対応で切り出す。"""
        src = self._src()
        i = src.index("async function liveSignals(){")
        j = src.index("{", i)
        depth, k = 0, j
        while k < len(src):
            if src[k] == "{":
                depth += 1
            elif src[k] == "}":
                depth -= 1
                if depth == 0:
                    return src[j:k + 1]
            k += 1
        self.fail("liveSignals の終わりが見つからない")

    def test_the_mode_is_captured_once(self):
        body = self._live_body()
        self.assertIn("const MODE0=S.mode;", body, "モードを1回で確定させていない")

    def test_no_bare_screen_mode_after_the_await(self):
        """await より後で S.mode を直に読まないこと（読み直すと混ざる）。

        許されるのは「変わっていたら捨てる」ガードだけ。"""
        body = self._live_body()
        after = body[body.index("await Promise.all("):]
        reads = [ln.strip() for ln in after.split("\n") if "S.mode" in ln]
        self.assertEqual(reads, ["if(S.mode!==MODE0)return;"],
                         f"await の後で S.mode を読んでいる: {reads}")

    def test_the_cycle_is_dropped_when_the_mode_changed(self):
        body = self._live_body()
        self.assertIn("if(S.mode!==MODE0)return;", body,
                      "モードが変わった回を捨てていない")

    def test_the_label_and_the_block_use_the_captured_mode(self):
        body = self._live_body()
        self.assertIn("MODE_LABEL[MODE0]", body, "ラベルが画面のモードのまま")
        self.assertIn("liveNotifyBlock(MODE0)", body, "ガードが画面のモードのまま")
        self.assertIn("STATS[MODE0+sym]", body, "統計の参照が画面のモードのまま")

    def test_block_uses_the_given_mode(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        src = self._src()
        i = src.index("function liveNotifyBlock(mode){")
        end = src.index("\n}", i) + 2
        head = ("const MODES=" + json.dumps(list(F.PARAMS)) + ";\n"
                "const MODE_LABEL={scalp:'スキャル',day:'デイ',swing:'スイング',mtf:'上位足フォロー'};\n"
                "let S={mode:'mtf'},MODEJSON='mtf';\n")
        script = (head + src[i:end]
                  + "\nconsole.log(JSON.stringify({"
                  "same:liveNotifyBlock('mtf')," 
                  "diff:liveNotifyBlock('day'),"
                  "screen:liveNotifyBlock()}));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        self.assertIsNone(r["same"], "運用と同じモードなのに止めている")
        self.assertIsNotNone(r["diff"], "計算したモードが運用と違うのに素通りした")
        self.assertIn("デイ", r["diff"])
        self.assertIsNone(r["screen"], "モード省略時は従来どおり画面で判定すること")

    def test_mtf_has_explicit_confluence_weights(self):
        """mtf が総合判定の配点を黙って swing に落ちないこと。

        CONFLUENCE_W_BY_MODE に mtf が無く、undefined で swing に
        フォールバックしていた。合計はどちらも12なので画面からは気づけない。"""
        src = self._src()
        self.assertIn("CONFLUENCE_W_FALLBACK={mtf:'swing'}", src,
                      "mtf の配点が暗黙のフォールバックのまま")
        self.assertIn("function confW(mode){", src, "confW がモードを取れない")
        self.assertIn("function confluence(pair,st,mode){", src,
                      "confluence がモードを取れない")


class ForwardRecordModeTest(unittest.TestCase):
    """前向き検証の記録が、計算に使ったモードで残ること。

    fwdRecord は S.mode を読み直していたため、足の取得中にモードが変わった
    回に、デイの係数で作った合図を mtf として記録してしまった。
    実例 2026-09-11 20:46 EUR/JPY 売り: SL幅15.9pips はデイの係数
    （15分ATR×1.3）なのに mode:'mtf' で記録された。mtfなら×1.95で
    約23pipsになるはずで、同じ足・同じATRからは出ない値。
    運用mtf・画面デイの場面なので、本来は記録されない回だった。
    """

    def _src(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            return f.read()

    def test_the_caller_passes_the_computed_mode(self):
        src = self._src()
        self.assertIn("function fwdRecord(pair,mode){", src,
                      "fwdRecord がモードを受け取らない")
        self.assertIn("fwdRecord(pair,MODE0)", src,
                      "計算に使ったモードを渡していない")

    def test_the_record_does_not_reread_the_screen_mode(self):
        """fwdRecord の中で S.mode を直に使わないこと（受け取った m を使う）。"""
        src = self._src()
        i = src.index("function fwdRecord(pair,mode){")
        end = src.index("saveFwd(f);}catch(e){}}", i)
        body = src[i:end]
        # コメント中の記述は数えない（説明文にも S.mode が出てくる）
        code = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        code = re.sub(r"//[^\n]*", "", code)
        # 既定値として一度だけ読むのは可
        self.assertEqual(code.count("S.mode"), 1,
                         f"fwdRecord が画面のモードを読み直している: "
                         f"{[l.strip() for l in code.split(chr(10)) if 'S.mode' in l]}")
        self.assertIn("const m=mode||S.mode;", body)
        self.assertIn("mode:m,", body, "記録するモードが受け取った値でない")

    def test_the_mislabelled_record_is_repaired_on_load(self):
        """取り違えたモードを読み込み時に直すこと（捨てない）。

        中身はデイとして完全に整合していて、総合判定の配点も day と swing で
        同一（合計12）だった。壊れていたのは mode の札だけなので、
        捨てると実際にあった検証が1件失われる。"""
        src = self._src()
        self.assertIn("FWD_FIX={'1789127207637|EUR_JPY|short':'day'}", src,
                      "取り違えた記録の直し方が登録されていない")
        i = src.index("function loadFwd(){")
        self.assertIn("FWD_FIX[", src[i:i + 500], "loadFwd が直していない")
        self.assertNotIn("FWD_DROP", src, "捨てる実装が残っている")

    def test_the_repo_copy_has_it_with_the_right_mode(self):
        path = os.path.join(ROOT, "data", "forward_log.json")
        if not os.path.exists(path):
            self.skipTest("forward_log.json が無い")
        with open(path, encoding="utf-8") as f:
            ent = (json.load(f) or {}).get("entries") or []
        if ent and min(x.get("ts") or 0 for x in ent) > 1789127207637:
            # 画面は直近300件だけを残す（saveFwd の slice(-300)）。古い記録が押し出された後は確かめられない
            self.skipTest("直近300件の上限で、9/11の記録は押し出された")
        got = [x for x in ent if x.get("ts") == 1789127207637]
        self.assertEqual(len(got), 1, "直した記録がリポジトリ側に無い")
        self.assertEqual(got[0]["mode"], "day", "モードが直っていない")
        # SL幅がデイの係数(15分ATR×1.3)と辻褄が合うこと
        sl_pips = abs(got[0]["entry"] - got[0]["sl"]) / 0.01
        self.assertAlmostEqual(sl_pips, 15.9, places=1)

    def test_every_remaining_record_matches_its_mode_stop_width(self):
        """残っている記録のSL幅が、そのモードの係数と辻褄が合うこと。

        同じ通貨・近い時刻の記録どうしでATRは大きく変わらない。
        mtf(×1.95)とデイ(×1.3)ではSL幅が1.5倍違うので、混ざっていれば
        ここで気づける。"""
        path = os.path.join(ROOT, "data", "forward_log.json")
        if not os.path.exists(path):
            self.skipTest("forward_log.json が無い")
        with open(path, encoding="utf-8") as f:
            ent = (json.load(f) or {}).get("entries") or []
        slm = {"scalp": 1.0, "day": 1.3, "swing": 1.8, "mtf": 1.95}
        for x in ent:
            m = x.get("mode")
            if m not in slm or x.get("entry") is None or x.get("sl") is None:
                continue
            atr = abs(x["entry"] - x["sl"]) / slm[m]
            # 円ペアの15分/1時間ATRが取り得るおおよその幅。桁違いを拾うための粗い網。
            self.assertTrue(0.01 <= atr <= 1.0,
                            f"{x['sym']} {m}: SL幅から逆算したATR {atr:.4f} が現実的でない")


class EdgeNeedTest(unittest.TestCase):
    """学習補正が出ない理由を、画面で区別できること。

    「全く反映されない」のが、条件が厳しいからなのか、勝率が基準と
    変わらないからなのかが分からなかった。実データ427件では
    15区分すべてが「偶然の範囲」で、補正は0だった。
    今の勝率のまま件数だけ増えた場合に補正が出るまでの件数を出す。
    """

    def _run(self, cases):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            src = f.read()
        wil = src[src.index("function wilsonCI("):src.index("function _eStat(")]
        i = src.index("  var needFor=function(st){")
        end = src.index("  var out=function(m){", i)
        script = ("var EDGE_MIN=30,EDGE_Z=1.96;\n" + wil
                  + "var baseWr=39.6;\n" + src[i:end]
                  + "console.log(JSON.stringify(" + json.dumps(cases)
                  + ".map(function(c){return needFor(c);})));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_a_rate_equal_to_the_base_never_qualifies(self):
        """基準勝率と同じ区分は、件数を貯めても出ない（差が無いということ）。"""
        got = self._run([{"n": 194, "wr": 39.6}, {"n": 500, "wr": 39.4}])
        self.assertEqual(got, [None, None], "差が無いのに『あと◯件』と出している")

    def test_a_clear_difference_reports_a_reachable_count(self):
        """実データのUSD/JPY(147件46%)は、あと数十件で条件を満たす。"""
        got = self._run([{"n": 147, "wr": 46.0}])
        self.assertIsNotNone(got[0])
        self.assertGreater(got[0], 147, "今の件数で既に出ていることになっている")
        self.assertLess(got[0], 400, "到達が非現実的な件数になっている")

    def test_small_buckets_start_from_the_minimum(self):
        """30件未満の区分は、まず30件から数えること。"""
        got = self._run([{"n": 1, "wr": 0.0}])
        self.assertIsNotNone(got[0])
        self.assertGreaterEqual(got[0], 30)

    def test_the_column_exists(self):
        with open(os.path.join(ROOT, "tools.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("<th>あと</th>", html, "『あと』の列が無い")
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("need:needFor(st)", js, "profile に need を載せていない")
        self.assertIn("colspan=5", js, "列を増やしたのに空表示の colspan が古い")

    def test_the_note_explains_the_multiple_comparison_risk(self):
        """条件を緩めたら何が起きるかを書いておくこと。

        区分15前後×5% ≒ 0.75区分は、差が無くても「差あり」と出る。"""
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("平均0.75区分", js)
        self.assertIn("条件を緩めると", js)


class ForwardSubModeTest(unittest.TestCase):
    """参考通知に設定したモードの合図も前向き検証に記録すること。

    実際に起きたこと: 運用mtf・参考通知にスイングとデイを設定した状態で、
    スイングで🟢OKが3通貨出たのに1件も記録されなかった。
    記録の条件が「運用モードと画面モードが一致」だけだったため。
    参考通知を入れた今は、スイングもデイも実際に合図が飛ぶ＝入る対象なので、
    まさに入ろうとしている合図が検証から漏れていた。
    """

    def _src(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            return f.read()

    def _body(self):
        src = self._src()
        i = src.index("function fwdRecord(pair,mode){")
        return src[i:src.index("saveFwd(f);}catch(e){}}", i)]

    def test_the_operating_mode_is_still_recorded(self):
        body = self._body()
        self.assertIn("if(m!==MODEJSON){", body,
                      "運用モードが素通りする道が無い")

    def test_a_configured_sub_mode_is_recorded(self):
        body = self._body()
        self.assertIn("SUBNOTIFY", body, "参考通知の設定を見ていない")
        self.assertIn("if(!sub)return;", body,
                      "設定していないモードまで記録してしまう")

    def test_a_sub_mode_filter_is_applied(self):
        """参考通知に絞り込みがあれば、記録も同じ条件にそろえること。

        デイは ADX40以上に絞って通知している。そろえないと
        「通知しない場面」まで検証に混ざり、測る母集団がずれる。"""
        body = self._body()
        self.assertIn("subFilterOK(sub.filter,{adx:pair.adx})", body,
                      "参考通知の絞り込みを記録に適用していない")

    def test_open_records_are_limited_per_symbol_and_mode(self):
        """開いている記録は銘柄×モードで1件。モードが違えば塞がないこと。

        以前は銘柄だけで見ていたので、mtfのUSD/JPYが
        スイングのUSD/JPYを締め出していた。"""
        body = self._body()
        self.assertIn("(f[i].mode||m)===m", body,
                      "銘柄だけで締め出している")

    def test_the_record_remembers_where_it_came_from(self):
        src = self._src()
        self.assertIn("src:(sub?'sub':'main')", src, "出所を残していない")
        self.assertIn("subFilter:(sub?sub.filter:null)", src,
                      "どの絞り込みで記録したかを残していない")

    def test_it_still_fails_closed_without_the_operating_mode(self):
        body = self._body()
        self.assertIn("if(!MODEJSON||!MODES.includes(MODEJSON))return;", body,
                      "運用モードが分からない時に記録してしまう")

    def test_it_actually_records_the_right_cases(self):
        """ソースの見た目ではなく、実際に動かして通る/通らないを確かめる。

        運用mtf・参考通知[スイング(絞り込みなし), デイ(ADX40以上)] の設定で、
        どの合図が記録されるか。"""
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        src = self._src()

        def grab(a, b):
            i = src.index(a)
            return src[i:src.index(b, i) + len(b)]

        harness = (
            "let store={};\n"
            "global.localStorage={getItem:k=>store[k]||null,setItem:(k,v)=>{store[k]=v}};\n"
            "global.MODES=['scalp','day','swing','mtf'];global.PS_=0.01;global.PRICE={};\n"
            "global.FWD_SPREAD_PIPS={USD_JPY:0.2,EUR_JPY:0.4,GBP_JPY:0.9,AUD_JPY:0.5};\n"
            "global.FWD_SPREAD_DEF=0.5;global.S={mode:'mtf'};global.STATS={};\n"
            "global.confluence=()=>({pct:71,rawPct:71,edge:0});global.edgeOn=()=>false;\n"
            "global.fwdCloudSaveLater=()=>{};\n"
            + grab("var FWD_FIX=", "}catch(e){return[];}}") + "\n"
            "function saveFwd(a){try{localStorage.setItem('fxnavi_forward_v1',"
            "JSON.stringify(a.slice(-300)));}catch(e){}}\n"
            + grab("function subFilterOK(fname,sc){", "  return true;\n}") + "\n"
            + grab("function fwdRecord(pair,mode){", "saveFwd(f);}catch(e){}}") + "\n"
            "global.MODEJSON='mtf';\n"
            "global.SUBNOTIFY=[{mode:'swing',filter:'all'},{mode:'day',filter:'adx40'}];\n"
            "const P=(sym,adx)=>({symbol:sym,signal:'買い',entry_ref:100.0,"
            "tp_pips:20,sl_pips:12,adx:adx,rsi:60});\n"
            "const cs=[['mtf','USD_JPY',30],['swing','AUD_JPY',25],['day','EUR_JPY',35],"
            "['day','EUR_JPY',45],['scalp','GBP_JPY',50],['swing','USD_JPY',25],"
            "['mtf','USD_JPY',30]];\n"
            "const out=[];\n"
            "for(const [m,sym,adx] of cs){\n"
            "  const b=JSON.parse(localStorage.getItem('fxnavi_forward_v1')||'[]').length;\n"
            "  fwdRecord(P(sym,adx),m);\n"
            "  const a=JSON.parse(localStorage.getItem('fxnavi_forward_v1')||'[]');\n"
            "  out.push(a.length>b?(a[a.length-1].mode+'/'+a[a.length-1].src):null);\n"
            "}\n"
            "console.log(JSON.stringify(out));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(harness); path = f.name
        self.addCleanup(os.unlink, path)
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got, [
            "mtf/main",     # 運用モードは記録する
            "swing/sub",    # 参考通知のスイング（絞り込みなし）
            None,           # デイ ADX35 は参考通知の絞り込みで出ない
            "day/sub",      # デイ ADX45 は条件を満たす
            None,           # スキャルは参考通知に設定していない
            "swing/sub",    # 同じ銘柄でもモードが違えば別枠
            None,           # 同じ銘柄×同じモードは締め出す
        ], "記録される場面が想定と違う")

    def test_the_panel_text_matches_the_new_rule(self):
        src = self._src()
        self.assertNotIn("記録は「運用モードと画面モードが一致」", src,
                         "説明が古いルールのまま")
        self.assertIn("運用モード＋参考通知に設定したモード", src)


class ForwardBackfillTest(unittest.TestCase):
    """後から復元した記録が、正しい形で入っていて、それと分かること。

    2026-09-18 にスイングで🟢OKが3通貨出たが、当時の記録ルールが
    運用モードだけを対象にしていたため1件も残らなかった。
    画面の写しに時刻と建値が写っており、リポジトリには5分ごとの
    スナップショット履歴があるので、両方を突き合わせて復元した。
    生で取れた記録より弱い証拠なので、混ぜたまま黙らないこと。
    """

    EXPECT = {
        "AUD_JPY": {"entry": 112.336, "tp": 113.130, "sl": 111.895},
        "EUR_JPY": {"entry": 181.119, "tp": 182.249, "sl": 180.491},
        "GBP_JPY": {"entry": 210.844, "tp": 212.280, "sl": 210.046},
    }

    def _entries(self):
        path = os.path.join(ROOT, "data", "forward_log.json")
        if not os.path.exists(path):
            self.skipTest("forward_log.json が無い")
        with open(path, encoding="utf-8") as f:
            return (json.load(f) or {}).get("entries") or []

    def _backfilled(self):
        return [x for x in self._entries() if x.get("src") == "backfill"]

    def test_the_three_swing_signals_are_there(self):
        got = self._backfilled()
        # 記録は新しい300件だけ残る。2026-09-18 の3件が上限で押し出された後は、確かめる物が無い
        es = self._entries()
        first = int(datetime.datetime(2026, 9, 19, tzinfo=F.JST).timestamp() * 1000)
        if len(es) >= 300 and min(x["ts"] for x in es) > first:
            self.skipTest("9/18 の記録は上限300件の外へ出た")
        self.assertEqual(len(got), 3, "復元した記録の数が違う")
        self.assertEqual(sorted(x["sym"] for x in got),
                         ["AUD_JPY", "EUR_JPY", "GBP_JPY"])
        for x in got:
            self.assertEqual(x["mode"], "swing")
            self.assertEqual(x["side"], "long")
            # 作った時は未決着。決着させてよいのはサーバーだけ（画面の都合で閉じない）
            self.assertTrue(x["open"] or x.get("resolvedBy") == "server",
                            "サーバー以外が決着させている")

    def test_resolving_does_not_erase_the_origin(self):
        """決着の反映で、記録の出どころ(src)を上書きしないこと。

        以前は決着を反映するたびに src='server' にしていたため、
        「後から復元した」「参考通知の」という印が消えていた（この3件で実際に消えた）。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function fwdApplyCloses(map){")
        body = src[i:src.index("async function fwdCloseLoad(", i)]
        self.assertNotIn("e.src='server'", body, "出どころを上書きしている")
        self.assertIn("e.resolvedBy='server'", body)

    def test_the_levels_match_the_screenshots(self):
        """建値とTP/SLが画面の写しどおりであること。"""
        for x in self._backfilled():
            want = self.EXPECT[x["sym"]]
            self.assertAlmostEqual(x["entry"], want["entry"], places=3, msg=x["sym"])
            self.assertAlmostEqual(x["tp"], want["tp"], places=3, msg=x["sym"])
            self.assertAlmostEqual(x["sl"], want["sl"], places=3, msg=x["sym"])

    def test_the_stop_width_matches_the_swing_multiplier(self):
        """SL幅がスイングの係数(1時間ATR×1.8)と辻褄が合うこと。

        別モードの値を取り違えて復元していないかの検算。"""
        for x in self._backfilled():
            atr = abs(x["entry"] - x["sl"]) / 1.8
            self.assertTrue(0.15 <= atr <= 0.8,
                            f"{x['sym']}: 逆算した1時間足ATR {atr:.4f} が現実的でない")
            self.assertAlmostEqual((x["tp"] - x["entry"]) / (x["entry"] - x["sl"]),
                                   1.8, places=2, msg=f"{x['sym']} のTP:SL比")

    def test_the_buy_fill_pays_the_spread(self):
        """買いの約定はask。建値より不利な側に入っていること。"""
        for x in self._backfilled():
            self.assertGreater(x["fill"], x["entry"], x["sym"])
            self.assertAlmostEqual(x["fill"] - x["entry"], x["sp"], places=5)

    def test_the_timestamps_are_on_the_right_day(self):
        import datetime as _dt
        jst = _dt.timezone(_dt.timedelta(hours=9))
        for x in self._backfilled():
            t = _dt.datetime.fromtimestamp(x["ts"] / 1000, jst)
            self.assertEqual(t.strftime("%Y-%m-%d"), "2026-09-18", x["sym"])

    def test_the_panel_says_how_many_were_backfilled(self):
        """後から復元した件数を必ず画面に出すこと。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("後から復元した記録です", src)
        self.assertIn("x.src==='backfill'", src)
        self.assertIn("'(後追い'", src, "モード別の内訳で区別していない")


class ModeProvenanceTest(unittest.TestCase):
    """記録簿のモードが、建玉自身のものだと言えるかを区別すること。

    2026-09-11 より前は stamp_new_entries が MODE（運用モード）を
    そのまま書いていた。運用mtfのまま画面をデイに切り替えて入った取引も
    「mtf」と記録される。間違ったモードはモード不明より悪い。

    ただしTP/SL幅はモードごとの係数だけで決まり、入った瞬間の値が
    そのまま残っているので、そこからモードを割り出せる
    （engine/recover_modes.py）。割り出せたものは信用してよい。
    """

    def _entries(self):
        path = os.path.join(ROOT, "data", "entry_log.json")
        if not os.path.exists(path):
            self.skipTest("entry_log.json が無い")
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d["entries"] if isinstance(d, dict) else d

    def test_every_record_declares_where_its_mode_came_from(self):
        miss = [x.get("logged_at") for x in self._entries() if not x.get("mode_src")]
        self.assertEqual(miss, [], f"出所の無い記録がある: {miss[:5]}")

    def test_the_source_is_one_of_the_known_kinds(self):
        ok = {"position", "recovered", "operating"}
        bad = [(x.get("logged_at"), x.get("mode_src"))
               for x in self._entries() if x.get("mode_src") not in ok]
        self.assertEqual(bad, [], f"知らない出所がある: {bad[:5]}")

    def test_records_the_engine_stamped_itself_are_never_downgraded(self):
        """建玉ごとにモードを保存し始めた後の記録は position のままにすること。

        割り出しの方が確かなわけではないので、上書きしない。"""
        import datetime as _dt
        fix = _dt.datetime(2026, 9, 11, 12, 0)
        for x in self._entries():
            la = x.get("logged_at")
            if not la:
                continue
            t = _dt.datetime.strptime(la[:16], "%Y-%m-%d %H:%M")
            if t >= fix and x.get("mode_src") == "operating":
                self.fail(f"{la}: 建玉のモードを保存できる時期なのに運用モードのまま")

    def test_no_mtf_record_predates_the_mtf_mode(self):
        """mtfと判定された記録が、mtf実装より前に無いこと。

        mtf は 2026-09-02 14:53 JST が初出。それ以前に mtf の建玉は存在しない。"""
        import datetime as _dt
        born = _dt.datetime(2026, 9, 2, 14, 53)
        for x in self._entries():
            if x.get("mode") != "mtf" or x.get("mode_src") == "operating":
                continue
            t = _dt.datetime.strptime(x["logged_at"][:16], "%Y-%m-%d %H:%M")
            self.assertGreaterEqual(t, born, f"{x['logged_at']}: mtf実装前のmtf記録")

    def test_the_engine_stamps_the_provenance(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"mode_src": "position",', src,
                      "エンジンが出所を残していない")

    def test_the_tools_screen_only_counts_a_known_source(self):
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("MODE_SRC_OK", js,
                      "出所が当てにならない取引をモード別に混ぜている")
        self.assertIn("{position:1, recovered:1, 'gotobi-rule':1}", js)
        m = re.search(r"var MODE_SRC_OK\s*=\s*\{([^}]*)\}", js)
        for bad in ("signal", "operating", "snap"):
            self.assertNotIn(bad, m.group(1), "推定や当時の画面モードを、出所が分かるものとして数えている")
        self.assertIn("x.modeSrc=e.mode_src", js, "出所を取引へ持ち回っていない")


class ModeFromLevelsTest(unittest.TestCase):
    """TP/SL幅からモードを割り出せること（engine/recover_modes.py）。

    sl_pips = slm * ATR(そのモードの足) / pip、tp_pips = sl_pips * tsr。
      scalp slm1.00 tsr1.5 ／ day slm1.30 tsr1.6
      swing slm1.80 tsr1.8 ／ mtf slm1.95 tsr1.6
    TP/SL比だけで scalp と swing は決まる。day と mtf は比が同じなので
    15分ATRとの比（1.30 か 1.95 か）で分ける。
    """

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import recover_modes
        self.rm = recover_modes

    def test_the_ratio_alone_identifies_swing_and_scalp(self):
        self.assertEqual(self.rm.mode_from_levels(89.7, 49.8)[0], "swing")
        self.assertEqual(self.rm.mode_from_levels(9.0, 6.0)[0], "scalp")

    def test_day_and_mtf_need_the_atr(self):
        """比が1.6のものは、ATRが無ければ割り出さない（当てずっぽうにしない）。"""
        import datetime as _dt
        after = _dt.datetime(2026, 9, 8, 8, 30)
        got, why = self.rm.mode_from_levels(35.6, 22.2, after, None)
        self.assertIsNone(got, why)

    def test_the_atr_multiple_separates_day_from_mtf(self):
        import datetime as _dt
        after = _dt.datetime(2026, 9, 8, 8, 30)
        # 15分ATRが11.4pips なら day は14.8、mtf は22.2
        self.assertEqual(self.rm.mode_from_levels(23.7, 14.8, after, 11.4)[0], "day")
        self.assertEqual(self.rm.mode_from_levels(35.6, 22.2, after, 11.4)[0], "mtf")

    def test_nothing_is_mtf_before_the_mtf_mode_existed(self):
        import datetime as _dt
        before = _dt.datetime(2026, 8, 19, 4, 46)
        got, why = self.rm.mode_from_levels(35.6, 22.2, before, 11.4)
        self.assertEqual(got, "day", why)

    def test_a_shape_that_matches_nothing_is_left_alone(self):
        got, why = self.rm.mode_from_levels(30.0, 10.0)
        self.assertIsNone(got, why)

    def test_it_reproduces_every_known_good_label(self):
        """建玉自身のモードが分かっている記録を、幅だけで言い当てられること。

        これが崩れたら割り出しは信用できない。"""
        path = os.path.join(ROOT, "data", "entry_log.json")
        if not os.path.exists(path):
            self.skipTest("entry_log.json が無い")
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)["entries"]
        # 五十日は TP/SL が決まった値（+50/−30）で、ATRの形から割り出す対象ではない
        known = [x for x in rows if x.get("mode_src") == "position" and x.get("mode") != "gotobi"]
        self.assertGreaterEqual(len(known), 10, "検証の材料が足りない")
        import datetime as _dt
        bad = []
        for x in known:
            t = _dt.datetime.strptime(x["logged_at"], "%Y-%m-%d %H:%M:%S")
            # day と mtf を分ける必要があるものは、比だけで判定できる形に限る
            got, why = self.rm.mode_from_levels(x["tp_pips"], x["sl_pips"], t, None)
            if got is None and abs(x["tp_pips"] / x["sl_pips"] - 1.6) < 0.06:
                continue      # ATRが要る＝ここでは判定対象外
            if got != x["mode"]:
                bad.append((x["logged_at"], x["mode"], got, why))
        self.assertEqual(bad, [], f"幅から割り出せない既知の記録がある: {bad[:3]}")


class HoldTimeRegimeTest(unittest.TestCase):
    """想定保有時間を、いまの値幅で読み替えられるようにすること。

    2026-09-18 のスイング3件はすべて発注レベルどおりのOCO約定だったのに、
    想定保有時間よりかなり早く決着した。
      GBP/JPY 11:59→14:14 TP+89.7pips 到達（2h15m）
      EUR/JPY 14:19→15:43 SL-45.4pips 到達（1h24m）
      AUD/JPY 15:48→17:13 TP+72.1pips 到達（1h25m）
    TP/SLは【建てた時点のATR】で決まるが、想定保有時間は直近20日の中央値
    ＝普段の値幅が前提。この日は1時間足ATRが
      GBP/JPY 0.277(11:59) → 0.443(20:10)  約1.6倍
    と広がっており（画面にも レジーム クライマックス96〜99% と出ていた）、
    同じ距離を短い時間で到達した。不具合ではなく前提の違い。
    """

    def _src(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            return f.read()

    def test_the_regime_reports_how_wide_it_is_now(self):
        src = self._src()
        i = src.index("function atrRegime(o,P){")
        body = src[i:src.index("\n// 機能4", i)]
        self.assertIn("var rel=med?cur/med:1;", body,
                      "普段の値幅との比を出していない")
        self.assertIn("rel:Math.round(rel*100)/100", body,
                      "比を返していない")

    def test_the_card_rescales_the_expected_time(self):
        src = self._src()
        self.assertIn("st.tpMin/_rel", src, "利確までの時間を読み替えていない")
        self.assertIn("st.slMin/_rel", src, "損切りまでの時間を読み替えていない")
        self.assertIn("Math.abs(_rel-1)>=0.15", src,
                      "普段と変わらない時まで出している")

    def test_the_rescale_matches_the_real_day(self):
        """実例の倍率で読み替えると、実際の決着時間に近づくこと。

        距離÷速度なので、値幅がr倍なら時間は1/r倍。"""
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        src = self._src()
        i = src.index("function atrRegime(o,P){")
        fn = src[i:src.index("\n// 機能4", i)]
        # 直近200本のうち、最後だけ普段の1.6倍にしたATR系列を作って渡す
        script = ("function atrSeries(){return SER;}\n"
                  "const SER=[];for(let k=0;k<200;k++)SER.push(0.277);"
                  "SER.push(0.443);\n" + fn
                  + "\nconsole.log(JSON.stringify(atrRegime([], {atr:14})));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertAlmostEqual(got["rel"], 1.6, places=1,
                               msg="普段の値幅との比が合わない")
        self.assertEqual(got["lab"], "クライマックス")

    def test_the_september_18_levels_were_oco_hits(self):
        """あの3件が発注レベルどおりの約定だったことを記録に残す。

        私は当初『手前で手動決済された』と述べたが誤りだった。
        記録簿の発注レベルと実約定は一致している。"""
        path = os.path.join(ROOT, "data", "entry_log.json")
        if not os.path.exists(path):
            self.skipTest("entry_log.json が無い")
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        ent = d["entries"] if isinstance(d, dict) else d
        want = {  # 建値: (tp_pips, sl_pips, 実際の決済pips, どちらに当たったか)
            209.318: (89.7, 49.8, 89.7, "tp"),
            180.610: (81.7, 45.4, -45.5, "sl"),
            111.668: (72.1, 40.1, 72.1, "tp"),
        }
        for entry, (tp, sl, real, side) in want.items():
            rec = [x for x in ent if abs((x.get("entry") or 0) - entry) < 0.001]
            self.assertTrue(rec, f"建値{entry}の記録が無い")
            e = rec[0]
            self.assertAlmostEqual(e["tp_pips"], tp, places=1, msg=str(entry))
            self.assertAlmostEqual(e["sl_pips"], sl, places=1, msg=str(entry))
            hit = tp if side == "tp" else -sl
            self.assertAlmostEqual(real, hit, places=0,
                                   msg=f"建値{entry}: 発注レベルと実約定が一致しない")


class ModeSrcRelinkTest(unittest.TestCase):
    """モードの出所を、既に紐付け済みの取引にも付け直すこと。

    実際に起きたこと: 「当時の運用モード」の札をモード不明に回す修正を入れたのに、
    画面のモード別くらべは mtf 14件のまま変わらなかった。
    entryLogAttach が「まだ紐付いていない取引」だけを見ていたため、
    端末に既にある取引には modeSrc が入らず、判定が一度も働かなかった。
    """

    def _node(self, script):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def _src(self):
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            return f.read()

    def _attach(self, trades, log):
        """本物の entryLogAttach を、localStorage を差し替えて動かす。"""
        src = self._src()
        i = src.index("function entryLogAttach(){")
        body = src[i:src.index("\n/* CSV取込だけで", i)]
        script = ("var _S={};var localStorage={getItem:function(k){return _S[k]||null;},"
                  "setItem:function(k,v){_S[k]=String(v);}};\n"
                  "var ENTRYLOG_KEY='fxnavi_entrylog';\n"
                  + src[src.index("function loadTrades(){"):src.index("function saveTrades(t){")]
                  + "function saveTrades(t){localStorage.setItem('fxnavi_trades',JSON.stringify(t));}\n"
                  + "function _elLoad(){return JSON.parse(localStorage.getItem(ENTRYLOG_KEY)||'[]');}\n"
                  # 時刻で照合するための関数と、外す処理（entryLogAttach の外にある）
                  + src[src.index("function _tJst(str)"):src.index("function _tMs(x)")]
                  + src[src.index("function _tOpen(x)"):src.index("\n", src.index("function _tOpen(x)"))] + "\n"
                  + src[src.index("function _elUnlink(x,cands)"):src.index("\n/* ===== アプリに登録していない取引のモードを")]
                  + body
                  + "\nlocalStorage.setItem('fxnavi_trades'," + json.dumps(json.dumps(trades)) + ");\n"
                  + "localStorage.setItem(ENTRYLOG_KEY," + json.dumps(json.dumps(log)) + ");\n"
                  + "entryLogAttach();\n"
                  + "console.log(JSON.stringify(loadTrades()));\n")
        return self._node(script)

    def _classify(self, trades):
        """本物の renderModeCompare の振り分けだけを動かす。"""
        src = self._src()
        i = src.index("  var by={}, unknown=[], stale=0;")
        block = src[i:src.index("  var rows='', any=false;", i)]
        script = ("var MODE_LABEL_T={scalp:'s',day:'d',swing:'w',mtf:'m'};\n"
                  + src[src.index("var MODE_SRC_OK"):src.index("\n", src.index("var MODE_SRC_OK"))] + "\n"
                  "var t=" + json.dumps(trades) + ";\n" + block
                  + "console.log(JSON.stringify({by:Object.keys(by).reduce("
                  "function(a,k){a[k]=by[k].length;return a;},{}),"
                  "unknown:unknown.length,stale:stale}));\n")
        return self._node(script)

    def test_an_already_linked_trade_gets_its_mode_source(self):
        """紐付け済み（elSrc あり・modeSrc なし）でも出所が入ること。"""
        trades = [{"pair": "USD/JPY", "entry": 147.123, "mode": "mtf",
                   "elSrc": "entrylog", "markSrc": "entrylog"}]
        log = [{"symbol": "USD_JPY", "entry": 147.123, "mode": "mtf",
                "mode_src": "operating", "logged_at": "2026-09-05T10:00"}]
        got = self._attach(trades, log)
        self.assertEqual(got[0].get("modeSrc"), "operating",
                         "紐付け済みだからと素通りして、出所が入っていない")

    def test_the_entry_log_overrides_a_snapshot_mode(self):
        """記録簿のモードは、スナップショット由来のモードより確か。"""
        trades = [{"pair": "EUR/JPY", "entry": 180.610, "mode": "day",
                   "modeSrc": "snap-operating", "elSrc": "entrylog"}]
        log = [{"symbol": "EUR_JPY", "entry": 180.610, "mode": "swing",
                "mode_src": "position", "logged_at": "2026-09-18T14:19"}]
        got = self._attach(trades, log)
        self.assertEqual(got[0]["mode"], "swing")
        self.assertEqual(got[0]["modeSrc"], "position")

    def test_attaching_twice_changes_nothing(self):
        """二度押しても結果が変わらないこと（押すたびに増減しては困る）。"""
        trades = [{"pair": "USD/JPY", "entry": 147.123, "mode": "mtf",
                   "elSrc": "entrylog"}]
        log = [{"symbol": "USD_JPY", "entry": 147.123, "mode": "mtf",
                "mode_src": "operating", "logged_at": "2026-09-05T10:00"}]
        one = self._attach(trades, log)
        two = self._attach(one, log)
        self.assertEqual(one, two)

    def test_only_a_confirmed_mode_is_counted(self):
        """出所が確認できたものだけを、モード別に数えること。

        position  = 建玉ごとにモードを保存したもの
        recovered = 記録されたTP/SL幅から割り出したもの
        それ以外（当時の画面モードの写し・出所不明）は数えない。"""
        got = self._classify([
            {"mode": "swing", "modeSrc": "position"},
            {"mode": "mtf", "modeSrc": "recovered"},
            {"mode": "day", "modeSrc": "operating"},
            {"mode": "day", "modeSrc": "snap-operating"},
            {"mode": "day"},                     # 出所不明の古い記録
            {},                                  # モードそのものが無い
        ])
        self.assertEqual(got["by"], {"swing": 1, "mtf": 1},
                         "確認できないモードを数えている")
        self.assertEqual(got["stale"], 3)
        self.assertEqual(got["unknown"], 4)

    def test_the_snapshot_path_records_its_source(self):
        """スナップショットからモードを埋める時も、出所を残すこと。"""
        src = self._src()
        i = src.index("function attachSnapScores(")
        body = src[i:src.index("function _elLoad(", i)]
        self.assertIn("x.modeSrc='snap-operating'", body,
                      "画面モードをそのまま建玉のモードとして残している")


class ConfirmedBarTest(unittest.TestCase):
    """上位足の判定に、形成中の足を混ぜないこと。

    実際に起きたこと: 運用mtfで10日近く合図が1件も出なかった。
    9/10〜9/19 の status.json 3,139サンプル（上位足が揃っていた分）を数えると、
    押し目/戻りのRSI条件を満たしたものは0件。RSIが必要な60に最も近づいた値は
    52.5〜55.5で、毎回あと5〜8足りない。原因はRSIではなく、揃っている状態が
    続かないことだった。
    htf_trend はAPIが返す最後の足＝【いま形成中】の足まで含めてEMAの傾きを
    見ていたため、現在値が少し動くだけで上位足の向きが反転していた。
    バックテスト(htf_aligned_series)は最初から確定足だけで判定しているので、
    ライブだけが検証していない別のルールを動かしていたことになる。
    """

    H = 3600 * 1000

    def test_the_forming_bar_is_dropped(self):
        now = 10 * self.H + 30 * 60000            # 10時半 → 10時台の足は形成中
        rows = {i * self.H: 100.0 for i in range(11)}
        got = F.confirmed_bars(rows, "1hour", now)
        self.assertEqual(got[-1], 9 * self.H, "形成中の足が残っている")
        self.assertEqual(len(got), 10)

    def test_a_just_closed_bar_is_kept(self):
        now = 10 * self.H                          # ちょうど10時＝9時台の足は確定
        rows = {i * self.H: 100.0 for i in range(10)}
        got = F.confirmed_bars(rows, "1hour", now)
        self.assertEqual(got[-1], 9 * self.H, "確定した足まで捨てている")

    def test_at_most_one_bar_is_dropped(self):
        """時計がずれても系列を空にしないこと。

        全部落とすと上位足が判定できず、黙って『レンジ』に倒れる
        ＝上位足フィルタが効かなくなる。"""
        rows = {i * self.H: 100.0 for i in range(10)}
        got = F.confirmed_bars(rows, "1hour", 0)   # 時計が大きく過去にずれた状況
        self.assertEqual(len(got), 9)

    def test_the_four_hour_bar_uses_its_own_length(self):
        dur = 4 * self.H
        rows = {i * dur: 100.0 for i in range(6)}
        now = 5 * dur + 60000                      # 最後の足は始まったばかり
        self.assertEqual(F.confirmed_bars(rows, "4hour", now)[-1], 4 * dur)

    def _trend(self, closes, extra=None):
        """htf_trend を、与えた終値列だけで動かす。

        足の時刻は【いまの時刻】を基準に並べる。過去の適当な時刻にすると
        最後の足まで「確定済み」に見えてしまい、何も確かめられない。
        extra は、いま形成中の足の現在値。"""
        H = self.H
        now = int(time.time() * 1000)
        cur = (now // H) * H                       # いま形成中の足の開始時刻
        n = len(closes)
        rows = {cur - (n - i) * H: c for i, c in enumerate(closes)}
        if extra is not None:
            rows[cur] = extra                      # 形成中の足
        self.addCleanup(setattr, F, "_htf_closes", F.__dict__["_htf_closes"])
        F._htf_closes = lambda sym, interval, keys: dict(rows)
        return F.htf_trend("USD_JPY", "1hour"), cur

    def test_the_forming_bar_cannot_flip_the_trend(self):
        """形成中の足が逆に動いても、上位足の向きが変わらないこと。

        ef[-1]>ef[-2] は現在値ひとつで反転する。ここが反転すると
        『上位足が揃っている』状態が消え、mtfの合図がその場で流れる。"""
        up = [100.0 + i * 0.5 for i in range(60)]        # はっきりした上昇
        base, _ = self._trend(up)
        self.assertEqual(base, 1, "上昇と判定できていない（前提が崩れた）")
        # 最後に、形成中の足として大きく下げた現在値を足す
        drop, _ = self._trend(up, extra=up[-1] - 6.0)
        self.assertEqual(drop, 1,
                         "形成中の足で上位足の向きが反転した（mtfの合図が消える原因）")

    def test_a_confirmed_reversal_still_flips_the_trend(self):
        """確定した足で本当に転換したら、ちゃんと向きは変わること。"""
        up = [100.0 + i * 0.5 for i in range(60)]
        down = up + [up[-1] - 3.0 * i for i in range(1, 12)]
        got, _ = self._trend(down, extra=down[-1])
        self.assertEqual(got, -1, "確定足の転換まで無視している")


class JsPythonParamsTest(unittest.TestCase):
    """画面(JS)とサーバー(Python)のモード設定が一致していること。

    同じ数字を2か所に書いている以上、片方だけ直すといつか必ずズレる。
    ズレると、画面が出したTP/SLとサーバーが出したTP/SLが食い違い、
    どちらの実績なのか誰にも分からなくなる。
    """

    KEYS = ("interval", "ema_f", "ema_s", "rsi", "adx", "atr", "th", "slm", "tsr")

    def _js(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const JS_PARAMS={")
        body = src[i:src.index("};", i) + 2]
        out = {}
        for m in re.finditer(r"(\w+):\{mode:'(\w+)'(.*?)\}(?=,\n|\};)", body, re.S):
            name, fields = m.group(1), m.group(3)
            d = {}
            for k, v in re.findall(r"(\w+):(-?[\d.]+|'[^']*'|\[[^\]]*\])", fields):
                d[k] = v.strip("'")
            out[name] = d
        return out

    def test_every_mode_exists_on_both_sides(self):
        self.assertEqual(set(self._js()), set(F.PARAMS), "モードの顔ぶれが違う")

    def test_the_numbers_match(self):
        js = self._js()
        bad = []
        for mode, py in F.PARAMS.items():
            for k in self.KEYS:
                if k not in py:
                    continue
                want = py[k]
                got = js[mode].get(k)
                if got is None:
                    bad.append(f"{mode}.{k}: JS に無い")
                elif isinstance(want, str):
                    if got != want:
                        bad.append(f"{mode}.{k}: JS={got} / Python={want}")
                elif abs(float(got) - float(want)) > 1e-9:
                    bad.append(f"{mode}.{k}: JS={got} / Python={want}")
        self.assertEqual(bad, [], "画面とサーバーで設定が食い違っている: " + str(bad))

    def test_the_pullback_rule_is_marked_on_both_sides(self):
        js = self._js()
        for mode, py in F.PARAMS.items():
            self.assertEqual(js[mode].get("rule"), py.get("rule"),
                             f"{mode}: ルール名が食い違っている")


class SubNotifyGateTest(unittest.TestCase):
    """参考通知は、画面をどのモードで見ていても出ること。

    実際に起きたこと: 運用mtf・参考通知にスイングとデイを入れていたのに、
    画面をスイングにして確認している間は参考通知が1件も飛ばなかった。
    subLiveSignals が本体と同じ liveNotifyBlock()（画面と運用が一致していないと
    送らない）を通していたため。参考通知は別モードの合図を出す仕組みなので、
    このガードは「いちばん見ている時にいちばん止まる」という形で効いていた。
    """

    def _body(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("async function subLiveSignals(base){")
        return src[i:src.index("\nasync function liveSignals(){", i)]

    def test_it_does_not_gate_on_the_screen_mode(self):
        body = re.sub(r"/\*.*?\*/", "", self._body(), flags=re.S)   # 説明文は除く
        body = re.sub(r"//[^\n]*", "", body)
        self.assertNotIn("liveNotifyBlock", body,
                         "画面と運用の一致を要求している（別モードの合図なのに）")

    def test_it_still_needs_the_operating_mode(self):
        """運用モードが確定していない時は送らないこと（文面に載せるため）。"""
        self.assertIn("if(!MODEJSON||!MODES.includes(MODEJSON)) return;", self._body())

    def test_it_records_into_the_forward_test(self):
        """参考通知の合図も前向き検証に残すこと。実際に入る対象なので。

        以前は🟢だけを記録していたが、1年のバックテストで🟢が3モードとも最も
        成績が悪かったため、マークに関係なく記録する（本体と同じ条件）。"""
        b = self._body()
        self.assertIn("fwdRecord(pair,cfg.mode)", b, "記録していない")
        self.assertNotIn("cf.cls==='ok'", b, "🟢だけに絞っている（いちばん悪い区分だけを検証することになる）")

    def test_the_forward_record_keeps_the_mark(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function fwdRecord(pair,mode){")
        self.assertIn("mark:_cf?_cf.cls:null", src[i:i + 6000], "マークを残していない")
        self.assertNotIn("if(cfNow&&cfNow.cls==='ok')fwdRecord", src,
                         "本体側が🟢だけに絞ったまま")
        self.assertIn("マーク別：", src, "前向き検証をマーク別に出していない")

    def test_the_text_does_not_claim_it_is_unrecorded(self):
        self.assertNotIn("前向き検証には記録されません", self._body(),
                         "記録しているのに『記録されません』と書いている")

    def test_it_builds_the_same_materials_as_the_card(self):
        """総合判定の材料を揃えること。揃えないと参考通知だけ点が低く出る。"""
        b = self._body()
        for fn in ("dowStructure(oh)", "granville(oh,P,cfg.mode)", "LONGENV[sym]"):
            self.assertIn(fn, b, f"{fn} を作っていない")


class SlFallbackTest(unittest.TestCase):
    """SL幅の代用値を、固定値ではなく検証結果から出すこと。

    実際に起きたこと: デイのSL幅を 9.0pips 固定にしていたが、1年の実測は12.3、
    いまの値幅では25前後。SL幅で割るR倍数が2倍以上ずれ、実測の棒が
    検証の棒と比べものにならなくなっていた。
    バックテストは1件ごとに spread/SL幅 を cost_r として残しているので、
    スプレッドを割り戻せば通貨ごとの平均SL幅が出る。
    """

    def _run(self, bt, cases):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            src = f.read()
        part = src[src.index("var SPREAD_PIPS_T"):src.index("function _tradeClusters")]
        script = (part + "BT_CACHE=" + json.dumps(bt) + ";\n"
                  + "console.log(JSON.stringify(" + json.dumps(cases)
                  + ".map(function(c){return slFallback(c[0],c[1]);})));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    BT = {"modes": {"day": {"symbols": {
        "USD_JPY": {"policies": {"advice": {"cost_r": 0.018}}},
        "GBP_JPY": {"policies": {"advice": {"cost_r": 0.058}}}}}}}

    def test_it_inverts_the_cost_per_symbol(self):
        got = self._run(self.BT, [["day", "USD/JPY"], ["day", "GBP/JPY"]])
        self.assertAlmostEqual(got[0], 0.2 / 0.018, places=3)   # 約11.1pips
        self.assertAlmostEqual(got[1], 0.9 / 0.058, places=3)   # 約15.5pips

    def test_symbols_differ_enough_to_matter(self):
        """通貨をまとめて1つの値にしてはいけないこと（1.4倍違う）。"""
        got = self._run(self.BT, [["day", "USD/JPY"], ["day", "GBP/JPY"]])
        self.assertGreater(got[1] / got[0], 1.3)

    def test_it_falls_back_when_the_backtest_is_missing(self):
        got = self._run({}, [["day", "USD/JPY"], ["swing", "EUR/JPY"]])
        self.assertAlmostEqual(got[0], 12.3, places=3)
        self.assertAlmostEqual(got[1], 33.1, places=3)

    def test_the_constants_are_not_the_old_wrong_ones(self):
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn("{scalp:1.5, day:9.0", js, "古い固定値が残っている")


class RiskCapTest(unittest.TestCase):
    """合計リスク上限(riskCap)を、資金設定の保存で消さないこと。"""

    def test_set_risk_carries_it_over(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function setRisk(){")
        body = src[i:src.index("function ", i + 10)]
        self.assertIn("riskCap:", body, "保存のたびに riskCap が消える")


class AdxBandScoreTest(unittest.TestCase):
    """総合判定のADX採点が、実測と逆を向いていないこと。

    もとは全モード共通で「30〜40が満点・25〜30と40〜50が半分・他は0点」。
    1年ぶんの実測ではその満点の帯がどのモードでも一番悪かった。
      デイ  適正(30〜40) -0.132 / 強(40〜50) +0.043 / 極端(50〜) +0.040
      mtf   適正(30〜40) -0.084（唯一のマイナス）/ 弱(20〜25) +0.150
      swing 強(40〜50) -0.127 / 弱め(25〜30) +0.436
    ただし帯ごとの95%区間はほとんど0をまたぐ。6帯×4モード=24通り見ているので
    符号だけで決めると偶然を拾う。区間が0を跨がず、かつ150件以上ある帯だけを
    ✓/✗にし、残りは△(半分)とする。
    """

    def _run(self, cases, table=None):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const ADX_BANDS_JS=")
        body = src[i:src.index("/* backtest.json は大きいので", i)]
        pre = ("var localStorage={getItem:function(){return null;},setItem:function(){}};\n")
        post = ""
        if table is not None:
            post = "ADX_BAND_R=" + json.dumps(table, ensure_ascii=False) + ";\n"
        script = (pre + body + post + "console.log(JSON.stringify("
                  + json.dumps(cases) + ".map(function(c){return adxScore(c[0],c[1]);})));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_a_clearly_losing_band_scores_zero(self):
        """区間がまるごとマイナスなら0点。デイの30〜40がこれ。"""
        self.assertEqual(self._run([[35, "day"]])[0], 0)

    def test_a_clearly_winning_band_scores_full(self):
        t = {"day": {"強(40〜50)": [500, 0.20, 0.05, 0.35]}}
        self.assertEqual(self._run([[45, "day"]], t)[0], 1)

    def test_an_interval_crossing_zero_is_half(self):
        """0をまたぐ＝分からない。断定しないこと。"""
        t = {"day": {"強(40〜50)": [500, 0.20, -0.05, 0.45]}}
        self.assertEqual(self._run([[45, "day"]], t)[0], 0.5)

    def test_too_few_samples_is_half(self):
        """件数が少ない帯は、区間が0を外れていても断定しない（多重比較）。"""
        t = {"swing": {"弱め(25〜30)": [76, 0.436, 0.147, 0.725]}}
        self.assertEqual(self._run([[27, "swing"]], t)[0], 0.5)

    def test_it_no_longer_rewards_the_worst_band(self):
        """実測で一番悪い帯に満点を付けないこと（これが元の壊れ方）。"""
        for mode in ("day", "mtf", "swing"):
            got = self._run([[35, mode]])[0]
            self.assertNotEqual(got, 1, f"{mode}: 適正(30〜40)に満点を付けている")

    def test_mtf_uses_its_own_measurements(self):
        """mtfは配点こそswingを借りるが、ADXの実測は自分のものを使うこと。"""
        t = {"mtf": {"無風(〜20)": [325, 0.30, 0.10, 0.50]},
             "swing": {"無風(〜20)": [325, -0.30, -0.50, -0.10]}}
        self.assertEqual(self._run([[15, "mtf"]], t)[0], 1)

    def test_an_unknown_adx_is_not_scored(self):
        self.assertIsNone(self._run([[None, "day"]])[0])

    def test_the_bands_match_the_engine(self):
        """帯の区切りをサーバーと同じにしておくこと。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            js = f.read()
        i = js.index("const ADX_BANDS_JS=")
        body = js[i:js.index(";", i)]
        for need, label in F.ADX_BANDS:
            self.assertIn(f"[{need},'{label}']", body.replace(" ", "").replace("\n", ""),
                          f"{label} の区切りが食い違っている")

    def test_the_old_hardcoded_rule_is_gone(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn("pair.adx>=30&&pair.adx<=40", js, "決め打ちの採点が残っている")


class SubNotifyNoDuplicateTest(unittest.TestCase):
    """参考通知をアプリからも送らないこと。

    fx_signal.py（5分ごと・サーバー側）が既に参考通知を送っている。
    アプリからも送ると同じ合図が2通届く。しかもサーバー側はアプリを
    開いていなくても動くので、通知はサーバーに任せた方が確実。
    アプリ側の仕事は、参考モードの合図を前向き検証に残すことだけにする。
    """

    def _body(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("async function subLiveSignals(base){")
        return src[i:src.index("\nasync function liveSignals(){", i)]

    def test_the_app_does_not_send_it(self):
        body = re.sub(r"/\*.*?\*/", "", self._body(), flags=re.S)
        body = re.sub(r"//[^\n]*", "", body)
        self.assertNotIn("notifyLive", body, "サーバーと二重に送っている")

    def test_the_server_still_sends_it(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("🔎 参考：", src, "サーバー側の参考通知が消えている")

    def test_the_app_still_records_it(self):
        self.assertIn("fwdRecord(pair,cfg.mode)", self._body(),
                      "通知もしないし記録もしないなら、この処理は何もしていない")

    def test_it_is_shown_on_the_operating_screen(self):
        """参考モードの合図を、運用モードの画面にも出すこと。

        モードを切り替えないと他モードの様子が分からない、という状態をなくす。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('id="subsig"', src, "置き場所が無い")
        self.assertIn("function renderSubSignals()", src, "描画していない")
        i = src.index("function render(){")
        self.assertIn("renderSubSignals()", src[i:i + 400], "render から呼んでいない")

    def test_it_does_not_refetch_every_cycle(self):
        """本体と同じ45秒間隔で足を取り直さないこと。

        参考モードは2モード×4通貨＝8本ぶん取る。通知はサーバーが送っていて
        同じ合図は3分まとめるので、それより短く回しても通信が増えるだけ。"""
        b = self._body()
        self.assertIn("SUB_RUN_AT", b, "間隔の制御が無い")
        self.assertIn("Promise.all", b, "4通貨を直列で取っている")


class NotifyKeySecretTest(unittest.TestCase):
    """公開リポジトリに通知キーを書かないこと。

    このリポジトリは公開されている。ソースに書いた通知キーは誰でも読めるし、
    それがあれば Worker 経由で本人のLINEへ好きな文面を送れる。
    ?action=cron-test で GitHub Actions を叩くこともできる（GH_PATはWorker側）。
    端末ごとに⚙から入力し、localStorage に置く。
    ※過去に書いてあった値はコミット履歴に残り続けるので、
      Worker側の NOTIFY_KEY を作り直すまでは古い値が生きている。
    """

    FILES = ("index.html", "tools.html", "tools.js", "profit.js", "worker.js", "README.md")

    def test_no_literal_key_is_committed(self):
        bad = []
        for f in self.FILES:
            path = os.path.join(ROOT, f)
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            for m in re.finditer(r"NOTIFY_KEY\s*[=:]\s*([\"'])(.*?)\1", src):
                if m.group(2):
                    bad.append(f"{f}: {m.group(2)[:8]}...")
            for m in re.finditer(r"const\s+NOTIFY_KEY\s*=\s*([\"'])(.*?)\1", src):
                if m.group(2):
                    bad.append(f"{f}: {m.group(2)[:8]}...")
        self.assertEqual(bad, [], f"ソースに通知キーが書かれている: {bad}")

    def test_the_key_comes_from_the_device(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("function notifyKey()", src, "端末から読む口が無い")
        self.assertIn('id="s_notifykey"', src, "入力欄が無い")
        self.assertIn("notifyKey:", src, "保存していない")

    def test_it_does_not_send_without_a_key(self):
        """キーが無いまま送ろうとしないこと（Workerに弾かれるだけで理由が残らない）。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("async function notifyLive(text){")
        body = src[i:i + 900]
        self.assertIn("if(!_k)", body, "未設定でも送りに行っている")
        self.assertIn("通知キーが未設定", body, "理由を残していない")

    def test_the_worker_still_checks_it(self):
        with open(os.path.join(ROOT, "worker.js"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("env.NOTIFY_KEY", src, "Worker側の照合が消えている")


class NotifyKeyCheckTest(unittest.TestCase):
    """通知キーが本当に効いているかを、アプリから確かめられること。

    値を入れ替えたつもりで入れ替わっていない、という間違いは静かに起きる。
    - Cloudflare側だけ直して端末に入れ忘れた → ⚡ライブ通知が黙って止まる
    - 端末だけ直してCloudflareを直していない → 同上
    - どちらも「同じ値」のまま保存し直した → 何も変わっていないのに直した気になる
    確認にはWorkerへ実際に投げるが、文面は総合判定40%（50%未満）なので
    LINEには1通も届かない。
    """

    def _run(self, key, responses, old_sha_of=None):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("var WORKER_PROBE =")
        body = src[i:src.index("async function workerCheck(){", i)]
        stub = ("""
var CALLS=[];
var RESP=""" + json.dumps(responses) + """;
function notifyKey(){ return """ + json.dumps(key) + """; }
global.fetch=async function(url,opt){
  var m=String(url).match(/[?&]key=([^&]*)/);
  var k=m?decodeURIComponent(m[1]):'';
  CALLS.push({key:k, body:JSON.parse(opt.body).text});
  var r=RESP[k===''?'nokey':'withkey'];
  return {status:r.status, json:async function(){ return r.body; }};
};
""")
        # 指紋の一致分岐を試す時だけ、比較対象をその場で差し替える
        swap = ""
        if old_sha_of is not None:
            swap = ("OLD_NOTIFY_KEY_SHA=require('crypto').createHash('sha256')"
                    ".update(" + json.dumps(old_sha_of) + ").digest('hex');\n")
        script = (stub + body + swap
                  + "keyCheckLines('https://w.example').then(function(o){"
                  "console.log(JSON.stringify({lines:o,calls:CALLS}));});\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    GOOD = {"nokey": {"status": 401, "body": {"error": "unauthorized"}},
            "withkey": {"status": 200, "body": {"ok": True, "skipped": "live-low-score(40%)"}}}

    def test_a_correct_setup_reports_all_green(self):
        got = self._run("8Kq2vR7xTmP4wZbN9sLdF6yHgJ3cA5eU", self.GOOD)
        self.assertTrue(all(l.startswith("✅") for l in got["lines"]),
                        "正しく設定してあるのに警告が出ている: " + str(got["lines"]))

    def test_it_never_sends_a_deliverable_message(self):
        """確認のたびにLINEへ届いてはいけない。文面は必ず50%未満であること。"""
        got = self._run("newkey", self.GOOD)
        for c in got["calls"]:
            self.assertIn("40%", c["body"], "50%以上の文面で確認している（LINEに届く）")
            self.assertTrue(c["body"].startswith("⚡ライブ"),
                            "ライブ以外の文面はWorkerのフィルタを通過して届いてしまう")

    def test_a_missing_key_on_the_worker_is_reported(self):
        """キー無しで通ってしまう＝誰でも送れる状態を見つけること。"""
        r = {"nokey": {"status": 200, "body": {"ok": True, "skipped": "live-low-score(40%)"}},
             "withkey": {"status": 200, "body": {"ok": True, "skipped": "live-low-score(40%)"}}}
        got = self._run("newkey", r)
        self.assertTrue(any("誰でも" in l for l in got["lines"]), str(got["lines"]))

    def test_a_mismatched_key_is_reported(self):
        r = {"nokey": {"status": 401, "body": {"error": "unauthorized"}},
             "withkey": {"status": 401, "body": {"error": "unauthorized"}}}
        got = self._run("wrong", r)
        self.assertTrue(any("一致していません" in l for l in got["lines"]), str(got["lines"]))

    def test_reusing_the_leaked_key_is_reported(self):
        """作り直したつもりで同じ値のままなら、はっきり言うこと。

        旧キーの平文はここにも書かない（履歴には残っているが、現在のツリーには
        戻さない）。代わりに、指紋が一致した時の分岐そのものを確かめる。"""
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            js = f.read()
        i = js.index("var OLD_NOTIFY_KEY_SHA = '")
        sha = js[i + len("var OLD_NOTIFY_KEY_SHA = '"):].split("'")[0]
        self.assertRegex(sha, r"^[0-9a-f]{64}$", "指紋の形が違う")
        got = self._run("__OLD__", self.GOOD, old_sha_of="__OLD__")
        self.assertTrue(any("公開されていた値のままです" in l for l in got["lines"]),
                        str(got["lines"]))

    def test_an_empty_key_is_reported(self):
        got = self._run("", self.GOOD)
        self.assertTrue(any("未設定" in l for l in got["lines"]), str(got["lines"]))
        self.assertEqual(got["calls"], [], "キーが無いのにWorkerへ投げている")

    def test_a_new_key_is_not_flagged(self):
        """作り直した値を『古いままだ』と言わないこと。"""
        got = self._run("8Kq2vR7xTmP4wZbN9sLdF6yHgJ3cA5eU", self.GOOD)
        self.assertFalse(any("公開されていた値のままです" in l for l in got["lines"]),
                         str(got["lines"]))


class NearMissTest(unittest.TestCase):
    """合図が出ない日に「どこまで近づいたか」を残すこと。

    実際に起きたこと: mtfが10日近く沈黙し、それが不具合なのか相場なのか
    区別が付かなかった。原因は上位足の判定に形成中の足が混ざっていたことで、
    相場のせいではなかったが、判断材料が無いので取り違えた。
    毎日「あと何ポイントだったか」が残っていれば、黙っていることが正常かを
    その場で判断できる。
    """

    def setUp(self):
        self.addCleanup(setattr, F, "MODE", F.MODE)
        self.addCleanup(setattr, F, "P", F.P)
        self._orig_near = F.NEAR_FILE
        self.addCleanup(setattr, F, "NEAR_FILE", self._orig_near)
        self.tmp = tempfile.mkdtemp()
        F.NEAR_FILE = os.path.join(self.tmp, "near_miss.json")

    def _mtf(self):
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]

    def _day(self):
        F.MODE = "day"; F.P = F.PARAMS["day"]

    def test_mtf_buy_counts_down_to_the_pullback(self):
        """上位足が上昇なら、RSIが40に下がるまでの不足分を出すこと。"""
        self._mtf()
        g = F.entry_gap(0.1, 48.6, 1)
        self.assertEqual(g["label"], "RSI")
        self.assertEqual(g["need"], 40)
        self.assertAlmostEqual(g["gap"], 8.6, places=1)

    def test_mtf_sell_counts_up_to_the_bounce(self):
        self._mtf()
        g = F.entry_gap(0.1, 52.5, -1)
        self.assertEqual(g["need"], 60)
        self.assertAlmostEqual(g["gap"], 7.5, places=1)

    def test_a_met_condition_is_not_positive(self):
        """条件を満たしていれば不足分は0以下になること。"""
        self._mtf()
        self.assertLessEqual(F.entry_gap(0.1, 38.0, 1)["gap"], 0)
        self.assertLessEqual(F.entry_gap(0.1, 61.0, -1)["gap"], 0)

    def test_a_range_higher_timeframe_has_no_condition(self):
        """上位足がレンジなら、そもそも合図が出ようがない＝Noneであること。

        ここを0扱いにすると『あと0で出る』と読めてしまう。"""
        self._mtf()
        self.assertIsNone(F.entry_gap(0.1, 50.0, 0))
        self.assertIsNone(F.entry_gap(0.1, 50.0, None))

    def test_score_modes_count_down_to_the_threshold(self):
        self._day()
        g = F.entry_gap(-0.31, 50.0, 0)
        self.assertEqual(g["label"], "スコア")
        self.assertAlmostEqual(g["need"], 0.40, places=2)
        self.assertAlmostEqual(g["gap"], 0.09, places=3)   # 売り方向でも不足分は同じ

    def test_it_keeps_the_closest_of_the_day(self):
        self._mtf()
        F.update_near_miss({"USD_JPY": F.entry_gap(0, 55.0, 1)}, set())
        F.update_near_miss({"USD_JPY": F.entry_gap(0, 40.8, 1)}, set())
        F.update_near_miss({"USD_JPY": F.entry_gap(0, 58.0, 1)}, set())
        d = json.load(open(F.NEAR_FILE, encoding="utf-8"))
        self.assertAlmostEqual(d["pairs"]["USD_JPY"]["best"], 0.8, places=1)
        self.assertAlmostEqual(d["pairs"]["USD_JPY"]["now"], 40.8, places=1)

    def test_it_counts_the_signals_that_did_fire(self):
        self._mtf()
        F.update_near_miss({"USD_JPY": F.entry_gap(0, 38.0, 1)}, {"USD_JPY"})
        F.update_near_miss({"USD_JPY": F.entry_gap(0, 37.0, 1)}, {"USD_JPY"})
        d = json.load(open(F.NEAR_FILE, encoding="utf-8"))
        self.assertEqual(d["pairs"]["USD_JPY"]["fired"], 2)

    def test_it_starts_over_when_the_mode_changes(self):
        """別モードの最接近を混ぜないこと（足も条件も別物）。"""
        self._mtf()
        F.update_near_miss({"USD_JPY": F.entry_gap(0, 40.8, 1)}, set())
        self._day()
        F.update_near_miss({"USD_JPY": F.entry_gap(0.30, 50.0, 0)}, set())
        d = json.load(open(F.NEAR_FILE, encoding="utf-8"))
        self.assertEqual(d["mode"], "day")
        self.assertEqual(d["pairs"]["USD_JPY"]["label"], "スコア")

    def test_the_card_shows_it(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("function nearBox(p)", src, "画面に出していない")
        self.assertIn("${nearBox(p)}", src, "カードに差し込んでいない")

    def test_the_workflow_commits_it(self):
        with open(os.path.join(ROOT, ".github", "workflows", "fx-signal.yml"),
                  encoding="utf-8") as f:
            y = f.read()
        self.assertIn("data/near_miss.json", y, "保存しても push されない")


class StateFilePathTest(unittest.TestCase):
    """エンジンが書き出す状態ファイルを、テストが必ず逃がしていること。

    同じ事故を何度も起こしている。逃がし忘れると、テストを走らせただけで
    リポジトリの data/ に偽のデータが書かれ、そのままコミットされる
    （実際 near_miss.json が mode:"day" の架空データで commit された）。
    新しい状態ファイルを足した時に、ここが落ちて気づけるようにする。
    """

    def test_every_written_state_file_is_sandboxed(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        # data_path(...) で作られ、書き出しにも使われる定数を拾う
        written = set()
        for m in re.finditer(r"^([A-Z][A-Z0-9_]*)\s*=\s*data_path\(", src, re.M):
            name = m.group(1)
            # 読むだけのもの（backtest.json など）は対象外。書き出す形だけを拾う。
            if re.search(r"open\(\s*" + name + r"\s*,\s*[\"']w", src) or \
               re.search(r"\b" + name + r"\s*\+\s*[\"']\.tmp", src) or \
               re.search(r"write_json\(\s*" + name + r"\b", src):
                written.add(name)
        self.assertTrue(written, "書き出す状態ファイルを1つも見つけられていない")
        with open(os.path.join(ROOT, "tests", "test_fx_signal.py"), encoding="utf-8") as f:
            tsrc = f.read()
        i = tsrc.index("class RunTestCase")
        setup = tsrc[i:tsrc.index("\n    def write(", i)]
        missing = [n for n in sorted(written) if n not in setup]
        self.assertEqual(missing, [],
                         f"テストが逃がしていない状態ファイルがある: {missing}")


class NotifyTestSendTest(unittest.TestCase):
    """LINEまで実際に届くかを、1通だけ送って確かめられること。

    疎通確認(WORKER_PROBE)はWorkerの50%フィルタで必ず止まるので、
    「Workerが受け取った」ところまでしか分からない。そこから先、
    WorkerがLINEへ渡す部分は別の鍵(LINE_TOKEN)を使っていて、
    サーバー(GitHub Actions)の通知とは経路が違う。切れていても
    本物の合図が出るまで誰も気づけない。
    """

    def _body(self):
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("async function notifyTestSend(){")
        return src[i:src.index("\nasync function workerCheck(){", i)]

    def test_it_asks_before_sending(self):
        """勝手に送らないこと（人の電話が鳴る）。"""
        self.assertIn("confirm(", self._body(), "確認せずに送っている")

    def test_the_text_is_not_mistaken_for_a_signal(self):
        """本物の合図と見間違える文面にしないこと。"""
        b = self._body()
        self.assertIn("売買の合図ではありません", b)
        self.assertNotIn("'⚡ライブ", b, "ライブ通知の体裁にしている")

    def test_the_text_passes_the_worker_filter(self):
        """Workerの50%フィルタに引っかからないこと（引っかかると届かない）。

        worker.js の allowToLine を実際に動かして確かめる。"""
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "worker.js"), encoding="utf-8") as f:
            w = f.read()
        w = w[:w.index("export default")]
        text = "🧪 FX Navi 送信テスト\nこれは動作確認です。売買の合図ではありません。\n2026-09-21 14:05:00"
        script = (w + "console.log(JSON.stringify(allowToLine(" + json.dumps(text) + ")));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(json.loads(out.stdout).get("ok"),
                        "テスト文面がWorkerに遮断される＝押しても永久に届かない")

    def test_a_worker_error_points_at_the_line_token(self):
        """届かない時に、どこを見ればよいかを書いてあること。"""
        b = self._body()
        self.assertIn("LINE_TOKEN", b)
        self.assertIn("別の鍵", b, "サーバー側の鍵と混同させない説明が無い")

    def test_the_button_exists(self):
        with open(os.path.join(ROOT, "tools.html"), encoding="utf-8") as f:
            h = f.read()
        self.assertIn("notifyTestSend()", h, "押す場所が無い")
        self.assertIn("実際に1通届きます", h, "届くことを書いていない")


class SubSignalStripTest(unittest.TestCase):
    """『参考モードの合図』が、いま出ているものだけを出すこと。

    実際に起きたこと: スイング画面では合図が無いのに、『参考モードの合図』には
    22:56に出たスイングGBP/JPYの買いが残ったままだった。
    合図が出た時に足すだけで、消える側の処理が無かったため。
    スイングの有効時間は3時間あるので、消えた合図が3時間表示され続けていた。
    出ていないものを出ていると見せるのは、出ないことより悪い。
    """

    def _body(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("async function subLiveSignals(base){")
        return src[i:src.index("\nasync function liveSignals(){", i)]

    def test_every_skip_path_removes_the_entry(self):
        """合図が出なくなる道すべてで、表示からも消すこと。

        道が1本でも漏れると、その条件の時だけ幽霊が残る。"""
        body = self._body()
        i = body.index("for(const {sym,oh} of datas){")
        loop = body[i:]
        conts = re.findall(r"(.{0,40})\bcontinue;", loop)
        self.assertTrue(conts, "ループの中に continue が見つからない（前提が変わった）")
        bad = [c.strip() for c in conts if "drop()" not in c]
        self.assertEqual(bad, [], f"消さずに抜けている道がある: {bad}")

    def test_it_records_when_the_signal_started(self):
        """いつから続いている合図かを持つこと（毎周更新すると起点が消える）。"""
        b = self._body()
        self.assertIn("since:", b)
        self.assertIn("was.side===sc.side", b, "向きが変わっても起点を引き継いでいる")

    def test_it_no_longer_throttles_the_refresh(self):
        """3分間まとめる処理を残さないこと。

        通知を送らなくなったので、まとめる理由が無い。残すと最後に確認した
        時刻が更新されず、古い合図と区別が付かなくなる。"""
        b = self._body()
        self.assertNotIn("180000", b, "3分のまとめが残っている")
        self.assertNotIn("saveNotified", b, "送らないのに通知履歴を書いている")

    def test_the_display_hides_unconfirmed_entries(self):
        """確認が途切れたものは出さないこと（裏に回っていた間は不明）。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function renderSubSignals(){")
        r = src[i:src.index("\nfunction render(){", i)]
        self.assertIn("SUB_FRESH_MS", r, "古さで切っていない")
        self.assertNotIn("validMin", r, "合図の有効時間で残している（消えても残る）")

    def test_the_freshness_window_is_declared_before_use(self):
        """使う場所より前で宣言すること（この画面は TDZ で事故った前例がある）。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertLess(src.index("var SUB_FRESH_MS"),
                        src.index("if(now-v.ts>SUB_FRESH_MS)"))

    def test_the_wording_says_it_is_current(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("function renderSubSignals(){")
        r = src[i:src.index("\nfunction render(){", i)]
        self.assertIn("いま出ている", r, "いまの状態だと分かる見出しになっていない")
        self.assertIn("🔴見送りでも合図自体は出ています", r,
                      "マークと合図の有無を取り違える書き方になっている")


class SpreadBlowoutTest(unittest.TestCase):
    """スプレッドが開いただけで「損切り推奨」を出さないこと。

    実際に起きたこと（2026-09-22 05:51 AUD/JPY・SL幅8.2pipsの建玉）:
      05:41 bid 112.052 / ask 112.059（0.7pips）仲値 112.056
      05:51 bid 111.999 / ask 112.073（7.4pips）仲値 112.036  ← SL111.999に「到達」
    仲値は2.0pipsしか下げていないのに売値は5.3pips下げている。
    相場が下げたのではなく、ロールオーバーでスプレッドが10倍に開いただけ。
    買い建てのSLは売値で判定するので、こうなると勝手にSLへ届く。
    GMO側のOCOは約定しておらず、建玉は残ったままだった。

    1週間の実測では 6〜8時台と23時台に毎日起きている
    （AUD/JPY 通常0.7→最大7.4pips ／ GBP/JPY 通常0.9→最大14.8pips）。
    """

    TICK_WIDE = {"AUD_JPY": {"bid": 111.999, "ask": 112.073}}
    TICK_CALM = {"AUD_JPY": {"bid": 111.999, "ask": 112.006}}
    POS = {"id": "x", "symbol": "AUD_JPY", "side": "long", "entry": 112.081,
           "lot": 4000, "status": "open", "tp_pips": 13.1, "sl_pips": 8.2,
           "opened_at": "2026-09-22 04:38 JST"}

    def setUp(self):
        self.addCleanup(setattr, F, "MODE", F.MODE)
        self.addCleanup(setattr, F, "P", F.P)
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        self.addCleanup(setattr, F, "get_ohlc", F.__dict__["get_ohlc"])
        F.get_ohlc = lambda sym: []          # 足の高安による救済は使わない
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda sym: {"aligned": 1, "label": "1h↑ / 4h↑"}
        self.addCleanup(setattr, F, "upcoming_news", F.__dict__["upcoming_news"])
        F.upcoming_news = lambda sym: None

    SC = {"atr": 0.0418, "score": -0.1, "rsi": 45, "adx": 20, "sl_pips": 8.2, "tp_pips": 13.1}

    def test_the_spread_state_is_measured(self):
        sp = F.spread_state("AUD_JPY", self.TICK_WIDE)
        self.assertAlmostEqual(sp["pips"], 7.4, places=1)
        self.assertTrue(sp["wide"], "普段の10倍でも『拡大中』と見ていない")
        sp2 = F.spread_state("AUD_JPY", self.TICK_CALM)
        self.assertFalse(sp2["wide"])

    def test_a_wide_spread_is_not_a_stop_loss(self):
        """仲値がまだSLの手前なら、損切り推奨にしないこと。"""
        adv = F.position_advice(self.POS, self.TICK_WIDE, self.SC)
        self.assertEqual(adv["level"], "watch", adv["reason"])
        self.assertIn("スプレッド", adv["label"])
        self.assertIn("仲値", adv["reason"])

    def test_it_does_not_notify_for_that(self):
        """通知が飛ぶのは take / cut と『利確検討』だけ。ここに混ぜないこと。"""
        adv = F.position_advice(self.POS, self.TICK_WIDE, self.SC)
        actionable = adv["level"] in ("take", "cut") or (
            adv["level"] == "watch" and "利確検討" in adv["label"])
        self.assertFalse(actionable, "スプレッド拡大で損切り通知が飛ぶ")

    def test_a_real_drop_is_still_a_stop_loss(self):
        """本当に相場が下げた時は、今までどおり損切り推奨を出すこと。"""
        adv = F.position_advice(self.POS, self.TICK_CALM, self.SC)
        self.assertEqual(adv["level"], "cut", adv["reason"])
        self.assertIn("損切り", adv["label"])

    def test_a_wide_spread_below_the_stop_is_still_a_stop_loss(self):
        """スプレッドが開いていても、仲値がSLを割っていれば本物の損切り。"""
        tick = {"AUD_JPY": {"bid": 111.950, "ask": 112.024}}   # 仲値111.987 < SL111.999
        adv = F.position_advice(self.POS, tick, self.SC)
        self.assertEqual(adv["level"], "cut", adv["reason"])

    def test_a_wide_spread_blocks_a_new_signal(self):
        """検証していない場面（スプレッドが1Rの15%超）では新規を出さないこと。"""
        sp = F.spread_state("AUD_JPY", self.TICK_WIDE)
        why = F.spread_blocks_entry(sp, 8.2)
        self.assertIsNotNone(why, "SL幅の90%をスプレッドが食うのに通している")
        self.assertIn("スプレッド", why)

    def test_a_normal_spread_does_not_block(self):
        sp = F.spread_state("AUD_JPY", self.TICK_CALM)
        self.assertIsNone(F.spread_blocks_entry(sp, 8.2))

    def test_a_tight_stop_is_blocked_before_a_wide_one(self):
        """同じスプレッドでも、SL幅が広ければ通ること（割合で見ている）。"""
        sp = F.spread_state("AUD_JPY", self.TICK_WIDE)
        self.assertIsNotNone(F.spread_blocks_entry(sp, 8.2))    # 90%
        self.assertIsNone(F.spread_blocks_entry(sp, 60.0))      # 12%

    def test_the_card_warns_when_the_spread_is_wide(self):
        """画面にも、開いていることをはっきり出すこと。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("スプレッド拡大中", src, "画面に出していない")
        self.assertIn("${_sprBox}", src, "カードに差し込んでいない")
        self.assertIn("_spNow.wide", src, "サーバーの判定を使っていない")

    def test_the_card_cost_uses_the_stop_width(self):
        """コスト%の分母をSL幅(=1R)にそろえること。

        以前はTP幅で割っていたため、同じアプリの中でサーバーの cost_r と
        別の数字が並んでいた。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("(_sprPips&&p.sl_pips)?(_sprPips/p.sl_pips*100)", src)
        self.assertNotIn("_spr/p.tp_pips*100", src, "TP幅で割る式が残っている")

    def test_the_cost_uses_the_live_spread(self):
        """カードのコスト表示を固定表で出さないこと。

        固定表(0.5pips)だと、実際7.4pips開いている場面でも2%と出る（実際は90%）。"""
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        i = src.index('"spread": spw,')          # カードに載せている所だけを見る
        card = src[i - 700:i + 100]
        self.assertIn('spw["pips"]', card, "実スプレッドを使っていない")
        self.assertIn('"cost_r_base"', card, "固定表での値も残していない（比較できない）")


class CrossModeAdviceTest(unittest.TestCase):
    """建玉のモードと画面のモードが違っても、判定欄を黙って消さないこと。

    実際に起きたこと（2026-09-22 15:30）: デイで建てた USD/JPY が、
    デイ画面では「🟢 ホールド」と出るのに mtf画面では判定欄ごと消えていた。
    中身は「建玉モードの指標がまだ手元に無い」だけだったが、
    画面上は不具合と区別が付かない。
      ・同じモードの画面 … その場で計算できる（すぐ出る）
      ・違うモードの画面 … posModeLive が取った足か、サーバーの判定(5分ごと)が要る
    posModeLive は liveSignals の末尾でしか動かず、liveSignals には
    「30秒以内は再実行しない」「取得中にモードが変わったら丸ごと捨てる」という
    ガードがあるため、モード切替直後・建玉登録直後はどちらも間に合わなかった。
    """

    def _run(self, screen_mode, server_adv, price=None, pos_over=None, mfe=None):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()

        def cut(a, b):
            i = src.index(a)
            return src[i:src.index(b, i)]

        pos = {"id": "p1", "symbol": "USD_JPY", "side": "long", "entry": 157.6414,
               "lot": 3000, "status": "open", "tp_pips": 13.3, "sl_pips": 8.3,
               "entry_mode": "day", "mode": "day"}
        pos.update(pos_over or {})
        price = price or {"bid": 157.638, "ask": 157.640}
        srv = [{"id": "p1", "adv_level": "hold", "adv_label": "🟢 ホールド",
                "adv_reason": "入った根拠が続いている（スコア+0.45）"}] if server_adv else []
        head = ("""
var S={mode:%s, pairs:[{symbol:'USD_JPY',bid:157.638,ask:157.640,score:0.45,rsi:60,adx:25,atr:0.0637}],
       open_positions:%s};
var POS={positions:[%s]};
var PRICE={USD_JPY:%s};
var PS=0.01, PS_=0.01;
var MODES=['scalp','day','swing','mtf'];
var MODE_LABEL={scalp:'スキャル',day:'デイ',swing:'スイング',mtf:'上位足フォロー'};
var ADV_OPP=0.25, ADV_SUPP=0.15, TRAIL_ATR=1.0, PROFIT_ATR=1.0, ADX_WEAK=20.0;
var POSMODE_SIG={};
var MTF_BY_SYM={};
function loadMfe(){return {};} function saveMfe(){}
function tpsl(p){return [p.entry+p.tp_pips*PS, p.entry-p.sl_pips*PS];}
function pairSig(sym){var p=(S.pairs||[])[0]; return {score:p.score,rsi:p.rsi,adx:p.adx,atr:p.atr};}
""" % (json.dumps(screen_mode), json.dumps(srv), json.dumps(pos), json.dumps(price)))
        if mfe is not None:
            head = head.replace("function loadMfe(){return {};}",
                                "function loadMfe(){return {p1:%s};}" % json.dumps(mfe))
        body = (cut("const SPREAD={", "// 機能2:")
                + cut("const JS_PARAMS={", "function holdTxt")
                + cut("function computeOpen(){", "/* ---------- 保有ポジションの利確")
                + cut("function pairSigFor(p){", "function loadMfe(")
                + cut("function holdAligned(p,ps,dir){", "function posAdvice(p){")
                + cut("function posAdvice(p){", "function checkPosNotify("))
        script = (head + body
                  + "var a=posAdvice(computeOpen()[0]);\n"
                  "console.log(JSON.stringify(a?{label:a.label,src:a.src||'local',"
                  "level:a.level,reason:a.reason}:null));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_the_same_mode_screen_computes_it(self):
        got = self._run("day", server_adv=False)
        self.assertIsNotNone(got, "同じモードの画面なのに出ていない")
        self.assertIn("ホールド", got["label"])

    def test_another_mode_screen_uses_the_server_judgement(self):
        got = self._run("mtf", server_adv=True)
        self.assertIsNotNone(got, "サーバーの判定があるのに出ていない")
        self.assertEqual(got["src"], "server")
        self.assertIn("ホールド", got["label"])

    def test_it_never_goes_silent_right_after_registering(self):
        """サーバーがまだ拾っていない数分間、判定欄を空にしないこと。

        これが「デイでは出るのに mtf では消える」の正体だった。"""
        got = self._run("mtf", server_adv=False)
        self.assertIsNotNone(got, "判定欄が丸ごと消えている（不具合と見分けが付かない）")
        self.assertIn("準備中", got["label"])
        self.assertIn("デイ", got["reason"], "どのモードの玉か書いていない")
        self.assertNotIn(got["level"], ("cut", "take"),
                         "準備中なのに決済を促している")

    def test_the_placeholder_is_not_shown_for_the_same_mode(self):
        """同じモードなら普通に計算できるので、準備中でごまかさないこと。"""
        got = self._run("day", server_adv=False)
        self.assertNotIn("準備中", got["label"])

    def test_the_card_does_not_cut_on_a_spread_blowout(self):
        """同じモードの画面（その場で計算するカード）でも、スプレッドが開いただけで
        損切り推奨を出さないこと。サーバー側だけ直していたので、カードでは
        ロールオーバーのたびに 🛑 が出ていた。"""
        # SL = 157.6414-0.083 = 157.5584。売値は割ったが仲値(157.590)はまだ手前
        got = self._run("day", server_adv=False, price={"bid": 157.555, "ask": 157.625})
        self.assertEqual(got["level"], "watch", got)
        self.assertIn("スプレッド", got["label"])

    def test_the_card_still_cuts_on_a_real_drop(self):
        got = self._run("day", server_adv=False, price={"bid": 157.550, "ask": 157.555})
        self.assertEqual(got["level"], "cut", got)

    def test_the_card_trail_ignores_the_spread(self):
        """含み益の玉で、スプレッドが開いただけでトレール利確を出さないこと。"""
        # ATR 6.37pips。建値157.600・最高値157.760（+16pips＝2.5ATR）。
        # 売値157.690 だけ見ると「含み益1.4ATR・高値から1.1ATR押し戻し」でトレール発火。
        # 実際は買値157.816（スプレッド12.6pips）で、仲値157.753 は高値のほぼ真下。
        got = self._run("day", server_adv=False, price={"bid": 157.690, "ask": 157.816},
                        pos_over={"entry": 157.600, "tp_pips": 30.0}, mfe=157.760)
        self.assertNotEqual(got["level"], "take", got)

    def test_the_card_trail_still_fires_on_a_real_pullback(self):
        """スプレッドが普段どおりなら、今までどおりトレール利確を出すこと。"""
        got = self._run("day", server_adv=False, price={"bid": 157.690, "ask": 157.695},
                        pos_over={"entry": 157.600, "tp_pips": 30.0}, mfe=157.760)
        self.assertEqual(got["level"], "take", got)
        self.assertIn("トレール", got["reason"])

    def test_the_indicators_are_fetched_outside_the_live_loop(self):
        """モード切替と建玉登録の直後に、その場で取りに行くこと。

        liveSignals の中だけだと30秒ガードとモード変更の破棄に当たって動かない。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("async function refreshPosModeSig()", src, "別口の入口が無い")
        i = src.index("async function setMode(m){")
        self.assertIn("refreshPosModeSig()", src[i:i + 500], "モード切替で呼んでいない")
        j = src.index("toast('追加しました'")
        self.assertIn("refreshPosModeSig()", src[j:j + 300], "建玉登録で呼んでいない")


class SpreadTouchHistoryTest(unittest.TestCase):
    """スプレッドが戻った後の回で、開いていた時の足の安値を拾って損切りを出さないこと。

    実際に起きたこと（2026-09-22 AUD/JPY・SL 111.999 の買い建て）:
      08:56 スプレッド3.2pips → 🟡 SL接触（スプレッド拡大中）  ← 前回の修正で抑止
      09:01 スプレッド0.7pips → 🛑 損切り推奨「SLに接触…戻しています」 ← 誤報・通知も飛んだ
      09:06 / 09:11           → 🛑 損切り推奨
    足(BID)には、スプレッドが開いていた間の安値が残る。スプレッドが戻った回では
    「いま開いているか」で判定しても見抜けない。足からは仲値が分からないので、
    自分で5分ごとに見た売値/買値の履歴で確かめる。
    """

    T0 = 1790000000000
    # 9/22 の実測（5分ごと）。仲値は一度も 111.999 を割っていない
    REAL = [(112.052, 112.059), (112.015, 112.089), (111.999, 112.073),
            (112.003, 112.077), (111.980, 112.054), (111.986, 112.029),
            (112.009, 112.041), (112.033, 112.040)]

    def setUp(self):
        self.addCleanup(setattr, F, "QUOTE_FILE", F.QUOTE_FILE)
        self.addCleanup(setattr, F, "_QUOTES", None)
        F.QUOTE_FILE = os.path.join(tempfile.mkdtemp(), "quote_hist.json")
        F._QUOTES = None

    def _feed(self, rows, sym="AUD_JPY"):
        for i, (b, a) in enumerate(rows):
            F.record_quotes({sym: {"bid": b, "ask": a}}, now_ms=self.T0 + i * 300000)

    def test_the_real_case_is_recognised_as_spread(self):
        self._feed(self.REAL)
        self.assertTrue(F.touch_was_spread("AUD_JPY", "long", 111.999, self.T0),
                        "仲値が一度もSLに届いていないのに、相場の下げと見ている")

    def test_a_real_drop_is_not_excused(self):
        """スプレッドが開いていても、仲値がSLを割っていれば本物。"""
        rows = self.REAL[:3] + [(111.950, 112.024)] + self.REAL[4:]   # 仲値111.987
        self._feed(rows)
        self.assertFalse(F.touch_was_spread("AUD_JPY", "long", 111.999, self.T0))

    def test_no_wide_spread_means_a_real_touch(self):
        """スプレッドが一度も開いていなければ、足の安値は相場の動き。"""
        self._feed([(112.010, 112.017), (112.004, 112.011), (112.020, 112.027)])
        self.assertFalse(F.touch_was_spread("AUD_JPY", "long", 111.999, self.T0))

    def test_no_history_means_no_excuse(self):
        """見た記録が無ければ判断しない（黙って損切りを取り消さない）。"""
        self.assertFalse(F.touch_was_spread("AUD_JPY", "long", 111.999, self.T0))

    def test_short_positions_are_mirrored(self):
        rows = [(112.052, 112.059), (111.990, 112.064), (112.040, 112.047)]
        self._feed(rows)
        # 売り建てのSL 112.062：買値は触れたが、仲値(最大112.027)は届いていない
        self.assertTrue(F.touch_was_spread("AUD_JPY", "short", 112.062, self.T0))

    def test_old_quotes_are_pruned(self):
        F.record_quotes({"AUD_JPY": {"bid": 1.0, "ask": 2.0}}, now_ms=self.T0)
        F.record_quotes({"AUD_JPY": {"bid": 112.0, "ask": 112.007}},
                        now_ms=self.T0 + (F.QUOTE_KEEP_MIN + 1) * 60000)
        d = json.load(open(F.QUOTE_FILE, encoding="utf-8"))
        self.assertEqual(len(d["AUD_JPY"]), 1, "古い記録が残り続けている")

    def test_position_advice_asks_the_history(self):
        """足で拾った接触（いまは戻している）の時に、履歴へ問い合わせていること。"""
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("def position_advice(")
        body = src[i:src.index("\ndef ", i + 10)]
        self.assertIn("touch_was_spread(", body, "履歴を見ていない")
        self.assertIn("hit_sl and spread_hist", body, "履歴で分かった時の文面が無い")

    def test_main_records_the_quotes(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("def main():")
        self.assertIn("record_quotes(ticker)", src[i:], "5分ごとの記録を取っていない")
        with open(os.path.join(ROOT, ".github", "workflows", "fx-signal.yml"),
                  encoding="utf-8") as f:
            self.assertIn("data/quote_hist.json", f.read(), "保存しても push されない")


class SpreadTrailAndBaselineTest(unittest.TestCase):
    """スプレッド拡大がトレール利確を誤発火させないこと／『普段』の基準が実測であること。"""

    def setUp(self):
        self.addCleanup(setattr, F, "MODE", F.MODE)
        self.addCleanup(setattr, F, "P", F.P)
        F.MODE = "day"; F.P = F.PARAMS["day"]
        for n in ("get_ohlc", "mtf_view", "upcoming_news"):
            self.addCleanup(setattr, F, n, F.__dict__[n])
        F.get_ohlc = lambda sym: []
        F.mtf_view = lambda sym: {"aligned": 1}
        F.upcoming_news = lambda sym: None

    POS = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 157.600,
           "lot": 3000, "status": "open", "tp_pips": 30.0, "sl_pips": 8.3,
           "opened_at": "2026-09-22 15:30 JST"}
    SC = {"atr": 0.0637, "score": 0.45, "rsi": 60, "adx": 25}

    def test_a_wide_spread_does_not_fire_the_trail(self):
        """売値だけ見れば『含み益1.4ATR・高値から1.1ATR押し戻し』だが、仲値は高値の真下。"""
        tick = {"USD_JPY": {"bid": 157.690, "ask": 157.816}}
        adv = F.position_advice(self.POS, tick, self.SC, prev_mfe=157.760)
        self.assertNotEqual(adv["level"], "take", adv["reason"])

    def test_a_real_pullback_still_fires_the_trail(self):
        tick = {"USD_JPY": {"bid": 157.690, "ask": 157.695}}
        adv = F.position_advice(self.POS, tick, self.SC, prev_mfe=157.760)
        self.assertEqual(adv["level"], "take", adv["reason"])
        self.assertIn("トレール", adv["reason"])

    def test_the_normal_spread_is_not_called_wide(self):
        """USD/JPY の普段(API実測0.5pips)を『拡大中』と呼ばないこと。

        公表値0.2を基準にしていた頃は、普段の0.5でも『2.5倍』になっていた。"""
        sp = F.spread_state("USD_JPY", {"USD_JPY": {"bid": 157.777, "ask": 157.782}})
        self.assertFalse(sp["wide"])
        self.assertAlmostEqual(sp["mult"], 1.0, places=1)

    def test_the_rollover_spread_is_wide_for_every_pair(self):
        """実測の最大値（ロールオーバー）はどの通貨でも『拡大中』になること。"""
        worst = {"USD_JPY": 9.9, "EUR_JPY": 11.6, "GBP_JPY": 14.8, "AUD_JPY": 7.4}
        for sym, pips in worst.items():
            tick = {sym: {"bid": 150.000, "ask": 150.000 + pips * 0.01}}
            self.assertTrue(F.spread_state(sym, tick)["wide"], sym)

    def test_screen_and_server_use_the_same_baseline(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const SPREAD_NORMAL_API=")
        js = src[i:src.index(";", i)]
        for sym, v in F.SPREAD_NORMAL_API.items():
            self.assertIn(f"{sym}:{v}", js, f"{sym} の普段値が画面とサーバーで違う")
        self.assertIn(f"SPREAD_WIDE_MULT_JS={F.SPREAD_WIDE_MULT}", src.replace(" ", ""),
                      "拡大とみなす倍率が画面とサーバーで違う")


class MarkBacktestParityTest(unittest.TestCase):
    """総合判定（🟢/🟡/🔴）のバックテスト移植が、画面の実装と一致していること。

    画面で売買を決める時にいちばん見られている数字なのに、マークはブラウザの中でしか
    計算されておらず、一度も検証されていなかった。バックテストへ移植して1年ぶんで
    確かめるが、移植がずれていたら検証の意味が無い。部品ごとに画面の実装を node で
    動かし、同じ入力で同じ答えになることを確かめる。
    """

    @classmethod
    def setUpClass(cls):
        import confluence_bt as C
        cls.C = C
        rnd = random.Random(7)
        cls.series = []
        for k in range(40):
            px = 150.0; o = []
            for _ in range(rnd.choice([30, 90, 260, 400])):
                px += rnd.gauss(0, 0.05) + (0.01 if k % 3 == 0 else (-0.01 if k % 3 == 1 else 0))
                o.append([round(px + abs(rnd.gauss(0, 0.03)), 3),
                          round(px - abs(rnd.gauss(0, 0.03)), 3), round(px, 3)])
            cls.series.append(o)
        t0 = 1767225600000    # 2026-01-01 UTC。1年を61分刻みで（夏時間の切替を両方含む）
        cls.stamps = [t0 + k * 61 * 60000 for k in range(0, 365 * 24 * 60 // 61)]
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            raise unittest.SkipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()

        def cut(a, b):
            i = src.index(a)
            return src[i:src.index(b, i)]
        js = ("var S={mode:'day'};function r3(x){return x;}\n"
              + cut("function emaSeries(", "\n") + "\n" + cut("function atrC(", "\n") + "\n"
              + cut("function dowStructure(", "// 機能D")
              + cut("function granville(", "function suppressZoneNotify")
              + cut("function _localHour(", "function zoneNow(){") + "\n"
              + "var _NOW=0;var _RD=Date;global.Date=class extends _RD{"
                "constructor(...a){super(...(a.length?a:[_NOW]));}static now(){return _NOW;}};\n"
              + cut("function zoneNow(){", "// エントリー足") + "\n"
              + "var SER=" + json.dumps(cls.series) + ";var ST=" + json.dumps(cls.stamps) + ";\n"
              + "var P={atr:14};console.log(JSON.stringify({"
                "dw:SER.map(o=>dowStructure(o).trend),"
                "gd:SER.map(o=>{var g=granville(o,P,'day');return g?g.no:null;}),"
                "gs:SER.map(o=>{var g=granville(o,P,'swing');return g?g.no:null;}),"
                "zn:ST.map(t=>{_NOW=t;return zoneNow().zone;}),"
                "gb:ST.map(t=>_isGotobi(t))}));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(js); path = f.name
        try:
            out = subprocess.run([node, path], capture_output=True, text=True, timeout=120)
        finally:
            os.unlink(path)
        if out.returncode:
            raise AssertionError(out.stderr[:1500])
        cls.J = json.loads(out.stdout)

    def _diff(self, a, b):
        return [i for i, (x, y) in enumerate(zip(a, b)) if x != y]

    def test_dow_structure_matches(self):
        self.assertEqual(self._diff(self.J["dw"], [self.C.dow_trend(o) for o in self.series]), [])

    def test_granville_matches(self):
        self.assertEqual(self._diff(self.J["gd"],
                                    [self.C.granville_no(o, 14, "day") for o in self.series]), [])
        self.assertEqual(self._diff(self.J["gs"],
                                    [self.C.granville_no(o, 14, "swing") for o in self.series]), [])

    def test_time_zone_matches_across_a_whole_year(self):
        """ロンドン・NYの夏時間の切替をまたいでも一致すること。"""
        got = [self.C.zone_of(t) for t in self.stamps]
        self.assertEqual(self._diff(self.J["zn"], got), [])
        self.assertEqual(self._diff(self.J["gb"], [self.C.is_gotobi(t) for t in self.stamps]), [])

    def test_weights_match_the_screen(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const CONFLUENCE_W_BY_MODE={")
        body = src[i:src.index("};", i)]
        for mode, w in self.C.WEIGHTS.items():
            row = re.search(mode + r":\s*\{([^}]*)\}", body).group(1)
            for k, v in w.items():
                self.assertIn(f"{k}:{v:g}", row.replace(" ", ""), f"{mode}.{k} の配点が違う")
        self.assertIn("mtf:'swing'", src.replace(" ", ""), "mtf の配点の借り先が変わった")

    def test_thresholds_match_the_screen(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("if(pct>=0.70){mark='🟢 エントリーOK'", src)
        self.assertIn("else if(pct>=0.50){mark='🟡 保留・検討'", src)
        self.assertEqual(self.C.mark_of(0.70), self.C.MARK_OK)
        self.assertEqual(self.C.mark_of(0.6999), self.C.MARK_HOLD)
        self.assertEqual(self.C.mark_of(0.4999), self.C.MARK_NO)

    def test_the_score_follows_the_screen_rules(self):
        """✓は満点・数値は配点×値・✗と『—』は0点。どれも分母には入る。"""
        w = {"a": 2, "b": 2, "c": 2, "d": 2}
        self.assertAlmostEqual(self.C.score({"a": True, "b": 0.5, "c": False, "d": None}, w),
                               (2 + 1) / 8)

    def test_marks_do_not_change_the_core_numbers(self):
        """判定を付けても、本体の成績（決済ポリシー別の期待値）は1桁も変わらないこと。"""
        self.addCleanup(setattr, F, "MODE", F.MODE)
        self.addCleanup(setattr, F, "P", F.P)
        self.addCleanup(setattr, F, "STATS_DAYS", F.STATS_DAYS)
        self.addCleanup(setattr, F, "STATS_MAX_BARS", F.STATS_MAX_BARS)
        F.MODE = "day"; F.P = F.PARAMS["day"]
        F.STATS_DAYS = {m: 20 for m in F.PARAMS}; F.STATS_MAX_BARS = {m: 2000 for m in F.PARAMS}
        for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
            c.clear()
        with_m = F.compute_signal_stats("USD_JPY", marks=True)
        without = F.compute_signal_stats("USD_JPY")
        self.assertEqual(json.dumps(with_m["policies"], sort_keys=True),
                         json.dumps(without["policies"], sort_keys=True))
        self.assertIn("mark", with_m.get("fast") or {}, "判定ごとの成績が出ていない")
        self.assertNotIn("mark", without.get("fast") or {})

    def test_the_backtest_reports_both_halves(self):
        with open(os.path.join(ROOT, "engine", "backtest.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"mark_holdout": mark_holdout(mode)', src)
        self.assertIn("marks=(mode in MARK_MODES)", src)


class BacktestPartialRunTest(unittest.TestCase):
    """一部のモードだけ回した時に、他のモードの検証結果を消さないこと。

    以前は backtest.json を丸ごと上書きしていたので、手動で day だけ回すと
    scalp/swing/mtf の検証値が翌朝まで消え、画面の「検証」欄が「—」になっていた。"""

    def test_modes_not_run_are_kept(self):
        import backtest as B
        path = os.path.join(tempfile.mkdtemp(), "backtest.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"generated_at": "2026-09-22 05:30",
                       "modes": {"scalp": {"n": 1}, "day": {"n": 2}}}, f)
        out = B.merge_previous({"generated_at": "2026-09-23 18:00",
                                "modes": {"day": {"n": 99}}}, path)
        self.assertEqual(out["modes"]["day"]["n"], 99, "今回の結果が前回で上書きされた")
        self.assertEqual(out["modes"]["scalp"]["n"], 1, "回さなかったモードが消えた")
        self.assertEqual(out["kept_from_previous"], {"scalp": "2026-09-22 05:30"})

    def test_a_missing_file_is_fine(self):
        import backtest as B
        out = B.merge_previous({"modes": {"day": {}}}, "/nonexistent/backtest.json")
        self.assertEqual(list(out["modes"]), ["day"])


class WriteJsonAtomicTest(unittest.TestCase):
    """状態ファイルは一時ファイル経由で置き換えること（途中で止まっても壊れない）。"""

    def test_a_failed_write_leaves_the_old_file_intact(self):
        path = os.path.join(tempfile.mkdtemp(), "status.json")
        F.write_json(path, {"ok": 1})

        class Boom:
            def __iter__(self):
                raise RuntimeError("途中で止まった")
        with self.assertRaises(Exception):
            F.write_json(path, {"x": Boom()})
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"ok": 1}, "書きかけで元のファイルが壊れた")

    def test_news_that_cannot_be_read_at_all_is_reported(self):
        self.addCleanup(setattr, F, "NEWS_FILE", F.NEWS_FILE)
        self.addCleanup(setattr, F, "_NEWS_CACHE", None)
        path = os.path.join(tempfile.mkdtemp(), "news.json")
        now = datetime.datetime.now(F.JST).strftime("%Y-%m-%dT%H:%M")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"generated_at": now, "events": [{"country": "USD",
                       "time": "2026/09/24 21:30", "title": "CPI"}]}, f)
        F.NEWS_FILE = path; F._NEWS_CACHE = None
        seen = []
        real = F.warn
        self.addCleanup(setattr, F, "warn", real)
        F.warn = lambda msg, **k: seen.append(msg)
        F.load_news_events()
        self.assertTrue(any("1件も読めません" in m for m in seen),
                        "指標の予定が全滅しても黙っている")


class DayAdxEvidenceTest(unittest.TestCase):
    """デイで ADX40未満 の合図に、実測の負け越しを添えること。

    デイ全体は前半・後半とも95%区間が0より下（負けが確定）で、その負けは
    ADX40未満に集まっている（どちらの半分でも約 -0.10R）。画面は ▲買い を
    そのまま出していて、この事実はどこにも書いていなかった。
    確認できるデイの建玉11件のうち6件がこの条件で入っていた。
    """

    def _run(self, calls, bt=None):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("var DAY_ADX_EVID=")
        body = src[i:src.index("async function refreshAdxBands(){", i)]
        script = ("var localStorage={getItem:function(){return null;},setItem:function(){}};\n"
                  + body
                  + "var BT=" + json.dumps(bt) + ";\n"
                  + "console.log(JSON.stringify({boxes:" + json.dumps(calls)
                  + ".map(function(c){return dayAdxBox(c[0],c[1]);}),"
                  "evid:(BT?dayAdxBelow40(BT):null)}));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_a_day_signal_below_40_is_flagged(self):
        got = self._run([[{"signal": "買い", "adx": 34.8}, "day"]])
        self.assertIn("ADX40未満", got["boxes"][0])
        self.assertIn("負け越し", got["boxes"][0])

    def test_others_are_not_flagged(self):
        got = self._run([[{"signal": "買い", "adx": 42.0}, "day"],     # 40以上
                         [{"signal": "買い", "adx": 20.0}, "mtf"],     # 別モード
                         [{"signal": None, "adx": 20.0}, "day"],       # 合図なし
                         [{"signal": "売り", "adx": None}, "day"]])    # ADX不明
        self.assertEqual(got["boxes"], ["", "", "", ""])

    def test_the_numbers_come_from_the_backtest(self):
        """ADX40未満 = 絞り込みなし − ADX40以上（件数で重み付け）。"""
        bt = {"modes": {"day": {"filter_holdout": {
            "first_half": {"絞り込みなし": {"n": 2000, "avg_r": -0.08, "ci_lo": -0.13, "ci_hi": -0.03},
                           "ADX40以上": {"n": 400, "avg_r": 0.04}},
            "second_half": {"絞り込みなし": {"n": 1000, "avg_r": -0.06, "ci_lo": -0.12, "ci_hi": -0.01},
                            "ADX40以上": {"n": 200, "avg_r": 0.02}}}}}}
        got = self._run([], bt)["evid"]
        self.assertEqual(got["first"][0], 1600)
        self.assertAlmostEqual(got["first"][1], (2000 * -0.08 - 400 * 0.04) / 1600, places=3)
        self.assertAlmostEqual(got["second"][1], (1000 * -0.06 - 200 * 0.02) / 800, places=3)

    def test_it_stays_quiet_when_only_one_half_loses(self):
        """片方の半分だけの負けなら言わない（偶然の可能性がある）。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("if(!(e.first[1]<0&&e.second[1]<0))return '';", src)

    def test_the_card_shows_it(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            self.assertIn("${dayAdxBox(p,(S&&S.mode))}", f.read())


class ForwardSpreadTouchTest(unittest.TestCase):
    """前向き検証が、ロールオーバーのスプレッド拡大を勝ち負けとして数えないこと。

    足は売値(BID)なので、スプレッドが開くと安値だけが下に伸びる。
    買い建てなら偽の損切り、売り建てなら偽の利確として決着してしまう。
    前向き検証は実運用の唯一の答え合わせなので、ここが偽の結果で埋まると
    どのモードが効いているのかの判断を誤る。
    """

    T0 = 1790000000000          # 記録した足の開始
    BAR = 15 * 60000

    def setUp(self):
        for n in ("fwd_window", "fwd_policy_r", "QUOTE_FILE", "_QUOTES"):
            self.addCleanup(setattr, F, n, getattr(F, n))
        F.QUOTE_FILE = os.path.join(tempfile.mkdtemp(), "quote_hist.json")
        F._QUOTES = None
        F.fwd_policy_r = lambda *a, **k: None

    def _bars(self, bars):
        times = [self.T0 + i * self.BAR for i in range(len(bars))]
        F.fwd_window = lambda sym, mode, ts, now: (15, times, bars, 0, 8)

    REC_LONG = {"sym": "AUD_JPY", "side": "long", "mode": "day", "ts": 1790000000000,
                "entry": 112.080, "tp": 112.211, "sl": 111.999, "sp": 0.007}

    def _quotes(self, bar_index, rows):
        for k, (b, a) in enumerate(rows):
            F.record_quotes({"AUD_JPY": {"bid": b, "ask": a}},
                            now_ms=self.T0 + bar_index * self.BAR + k * 300000)

    def test_a_blowout_is_not_a_stop_loss(self):
        # 2本目の足：売値の安値111.990（SL割れ）。その間の仲値は112.036〜112.052
        self._bars([(112.09, 112.07, 112.08), (112.06, 111.990, 112.03),
                    (112.10, 112.03, 112.09)])
        self._quotes(1, [(112.015, 112.089), (111.999, 112.073), (112.003, 112.077)])
        exc = set()
        res = F.resolve_forward_record(dict(self.REC_LONG), self.T0 + 3 * self.BAR, exc)
        self.assertIsNone(res, "スプレッド拡大を損切りとして決着させた")
        self.assertIn(self.T0 + self.BAR, exc, "見抜いた足を覚えていない")

    def test_the_excuse_survives_after_the_quotes_expire(self):
        """履歴(90分)が切れた後の回でも、覚えた足は拾わないこと。"""
        self._bars([(112.09, 112.07, 112.08), (112.06, 111.990, 112.03),
                    (112.10, 112.03, 112.09)])
        F._QUOTES = {}                                   # 履歴はもう無い
        res = F.resolve_forward_record(dict(self.REC_LONG), self.T0 + 3 * self.BAR,
                                       {self.T0 + self.BAR})
        self.assertIsNone(res)

    def test_a_real_drop_is_still_a_stop_loss(self):
        self._bars([(112.09, 112.07, 112.08), (112.06, 111.980, 111.99)])
        self._quotes(1, [(111.990, 111.997), (111.980, 111.987)])   # 仲値もSLを割った
        res = F.resolve_forward_record(dict(self.REC_LONG), self.T0 + 2 * self.BAR, set())
        self.assertEqual((res or {}).get("result"), "sl")

    def test_a_short_does_not_get_a_fake_win(self):
        """売り建てのTP（安値で判定）は、スプレッド拡大で偽の利確になる。"""
        rec = {"sym": "AUD_JPY", "side": "short", "mode": "day", "ts": 1790000000000,
               "entry": 112.080, "tp": 112.000, "sl": 112.150, "sp": 0.007}
        self._bars([(112.09, 112.07, 112.08), (112.08, 111.985, 112.04),
                    (112.09, 112.03, 112.06)])
        self._quotes(1, [(112.015, 112.089), (111.990, 112.064)])  # 仲値は112.027以上
        res = F.resolve_forward_record(rec, self.T0 + 3 * self.BAR, set())
        self.assertIsNone(res, "スプレッド拡大を利確として決着させた（偽の勝ち）")

    def test_the_position_advice_checks_short_take_profits_too(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("def position_advice(")
        body = src[i:src.index("\ndef ", i + 10)]
        self.assertIn('touch_was_spread(sym, side, tp_pr, _since, way="down")', body,
                      "売り建ての偽の利確を見抜いていない")


class MarkEvidenceBannerTest(unittest.TestCase):
    """総合判定が成績を当てられていないことを、マークのすぐ上に出すこと。

    1年のバックテストで 🟢エントリーOK は3モードとも最も成績が悪く、🔴見送り の方が
    良かった（前半・後半の6通りすべて同じ向き）。マークを信じて🟢だけで入ると、
    良い方を捨てて悪い方を取ることになる。
    """

    def _run(self, mode, evid):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("var MARK_EVID=")
        body = src[i:src.index("function dayAdxBelow40(", i)] if "function dayAdxBelow40(" in src[i:] else src[i:src.index("async function refreshAdxBands(){", i)]
        j = body.index("function renderMarkEvidence(){")
        body = body[:body.index("\n}\n", j) + 3]
        script = ("var localStorage={getItem:function(){return null;},setItem:function(){}};\n"
                  "var OUT='';var document={getElementById:function(){return {set innerHTML(v){OUT=v;}};}};\n"
                  "var MODE_LABEL={day:'デイ',mtf:'上位足フォロー',swing:'スイング'};\n"
                  "var S={mode:" + json.dumps(mode) + "};\n" + body
                  + "MARK_EVID=" + json.dumps(evid, ensure_ascii=False) + ";\n"
                  "renderMarkEvidence();console.log(JSON.stringify(OUT));\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    INV = {"mtf": {"🟢 エントリーOK": [223, -0.085, -0.069, -0.132],
                   "🟡 保留・検討": [261, 0.127, 0.143, 0.131],
                   "🔴 見送り": [221, 0.120, 0.188, 0.062]}}

    def test_an_inverted_mark_is_disclosed(self):
        html = self._run("mtf", self.INV)
        self.assertIn("当てられていません", html)
        self.assertIn("-0.09R", html.replace("-0.085", "-0.09"))

    def test_it_is_quiet_when_green_wins_in_either_half(self):
        """片方の半分で🟢が勝っているなら言わない（偶然の可能性がある）。"""
        ev = {"mtf": dict(self.INV["mtf"])}
        ev["mtf"]["🟢 エントリーOK"] = [223, 0.0, 0.25, -0.132]
        self.assertEqual(self._run("mtf", ev), "")

    def test_it_is_quiet_without_data(self):
        self.assertEqual(self._run("scalp", self.INV), "")

    def test_the_seed_matches_the_committed_backtest(self):
        """焼き込んだ初期値が、コミットされている backtest.json の読み方と同じであること。"""
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("try{renderMarkEvidence();}catch(e){}", src)
        self.assertIn('<div id="markevid"></div>', src)
        self.assertIn("const me=markEvidence(j);", src, "毎日取り直していない")

    def _seed(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("var MARK_EVID=") + len("var MARK_EVID=")
        return json.loads(src[i:src.index(";\n", i)])

    def test_the_seed_hides_day_after_the_v2_weights(self):
        """デイはv2配点で前半・後半とも🟢>🔴になったので、初期値でも警告を出さない。"""
        self.assertEqual(self._run("day", self._seed()), "")

    def test_the_seed_still_warns_for_mtf_and_swing(self):
        seed = self._seed()
        for m in ("mtf", "swing"):
            with self.subTest(mode=m):
                self.assertIn("当てられていません", self._run(m, seed))


class DayMarkWeightsTest(unittest.TestCase):
    """デイの総合判定の配点(v2)。採用の根拠と、他モードに広げていないことを固定する。

    旧配点のデイは 🟢 が最も悪かった（前半・後半とも）。長期環境・期待値・グランビルは
    「✓の方が✗より悪い」が前半・後半の両方で出たので0点にし、測り直すと前半・後半とも
    🟢>🔴 になったので採用した。mtf・スイングは同じ手順で直しても片方で 🟢<🔴 だった。"""

    def test_day_drops_the_parts_that_pointed_the_wrong_way(self):
        import confluence_bt as C
        w = C.WEIGHTS["day"]
        for k in ("longEnv", "expectancy", "granville"):
            self.assertEqual(w[k], 0, f"day.{k} が残っている")
        for k in ("adxBand", "dow", "zone", "blackout"):
            self.assertGreater(w[k], 0, f"day.{k} まで外している")

    def test_other_modes_are_not_changed_without_evidence(self):
        """前半・後半の片方でしか通らなかったモードは、配点を変えないこと。"""
        import confluence_bt as C
        self.assertEqual(C.WEIGHTS["swing"]["longEnv"], 3)
        self.assertEqual(C.WEIGHTS["swing"]["expectancy"], 2)
        self.assertNotIn("day", C.WEIGHTS_V2, "採用済みのdayが候補に残っている")

    def test_the_screen_explains_why(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const CONFLUENCE_W_BY_MODE={")
        self.assertIn("厳密な事後検証ではない", src[i - 1500:i], "採用の弱さを書いていない")



# ===== ツール画面(tools.js / profit.js)を丸ごとnodeで動かすための足場 =====
TOOLS_STUB = r"""
var __store = {};
var localStorage = {getItem:function(k){return Object.prototype.hasOwnProperty.call(__store,k)?__store[k]:null;},
  setItem:function(k,v){__store[k]=String(v);}, removeItem:function(k){delete __store[k];}};
function __el(){ var e={innerHTML:'', textContent:'', value:'', checked:false, disabled:false, style:{}, dataset:{},
  children:[], classList:{contains:function(){return false;},add:function(){},remove:function(){},toggle:function(){}},
  appendChild:function(){}, setAttribute:function(){}, getAttribute:function(){return null;},
  querySelector:function(){return __el();}, querySelectorAll:function(){return [];}, nextElementSibling:null};
  return e; }
var __els = {};
var document = {
  querySelector:function(sel){ return __els[sel]||(__els[sel]=__el()); },
  getElementById:function(id){ return document.querySelector('#'+id); },
  querySelectorAll:function(){ return []; },
  createElement:function(){ return __el(); }, body:{appendChild:function(){},removeChild:function(){}}
};
var window = {}; var navigator = {};
var alert=function(){}; var confirm=function(){return true;};
var setTimeout=function(){}; var setInterval=function(){return 0;}; var clearInterval=function(){};
var LIVE_PRICE_URL = "https://w.example";
function notifyKey(){ return ""; }
var __fetch = null;
global.fetch = async function(u,o){ if(__fetch) return __fetch(u,o); throw new Error('offline'); };
"""


class ToolsHarness:
    def _node(self, setup, body, seed_trades=None):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            tools = f.read()
        with open(os.path.join(ROOT, "profit.js"), encoding="utf-8") as f:
            profit = f.read()
        seed = ""
        if seed_trades is not None:
            seed = "__store['fxnavi_trades']=" + json.dumps(json.dumps(seed_trades, ensure_ascii=False)) + ";\n"
        with open(os.path.join(ROOT, "priv.js"), encoding="utf-8") as f:          # 本物の priv.js を、画面と同じ形で先に読み込む
            priv = "(function(module){\n" + f.read() + "\n})();var PRIV=window.PRIV;\n"
        script = (TOOLS_STUB + priv + seed + setup + "\n" + tools + "\n" + profit + "\n"
                  + "(async function(){ var OUT=await (async function(){" + body + "})();"
                  + "console.log(JSON.stringify(OUT)); })().catch(function(e){ console.error(e&&e.stack||e); process.exit(1); });\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(script); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-3000:])
        return json.loads(out.stdout.strip().splitlines()[-1])

    @staticmethod
    def trade(i, yen, pair="USD/JPY", **kw):
        """i時間目に建てて30分後に決済した取引（JST）。"""
        base = datetime.datetime(2026, 9, 1, 9, 0) + datetime.timedelta(hours=i)
        close = base + datetime.timedelta(minutes=30)
        d = {"pair": pair, "side": "買い", "yen": yen,
             "ts": int((close - datetime.timedelta(hours=9)).replace(tzinfo=datetime.timezone.utc).timestamp() * 1000),
             "opened_at": base.strftime("%Y-%m-%d %H:%M JST"), "closed_at": close.strftime("%Y-%m-%d %H:%M JST"),
             "openSrc": "gmo"}
        d.update(kw)
        return d


class ToolsChronologyTest(ToolsHarness, unittest.TestCase):
    """成績の数字は時刻順で出すこと。保存順はCSVの並び（GMOは新しい順）で、時刻順ではない。"""

    def test_losing_streak_is_counted_in_time_order(self):
        # 時刻順: 勝 勝 勝 負 負 負 → 最大連敗3。保存順は交互に混ぜる（保存順のままだと1になる）
        chrono = [self.trade(i, 100 if i < 3 else -100) for i in range(6)]
        stored = [chrono[3], chrono[0], chrono[4], chrono[1], chrono[5], chrono[2]]
        got = self._node("", "renderJournal(); return document.querySelector('#kpis').innerHTML;", stored)
        m = re.search(r"最大連敗</div><div class=\"v[^\"]*\">(\d+)<", got)
        self.assertEqual(m.group(1), "3", "保存順のまま連敗を数えている")

    def test_deleting_from_the_sorted_list_removes_the_right_trade(self):
        chrono = [self.trade(i, (i + 1) * 10) for i in range(4)]
        stored = [chrono[2], chrono[0], chrono[3], chrono[1]]
        got = self._node("", "renderJournal(); var h=document.querySelector('#trlist').innerHTML;"
                         "var m=h.match(/delTrade\\((\\d+)\\)/); delTrade(+m[1]);"
                         "return loadTrades().map(function(x){return x.yen;});", stored)
        # 一覧の先頭は最新（40円）。それを消したら40円だけが消えること
        self.assertEqual(sorted(got), [10, 20, 30])

    def test_kelly_uses_the_latest_fifty_by_time(self):
        # 古い50件は全敗、新しい50件は全勝。保存は新しい順。直近50件＝全勝 を見ること
        old = [self.trade(i, -100, sl_pips=10, pips=-10) for i in range(50)]
        new = [self.trade(100 + i, 150, sl_pips=10, pips=15) for i in range(50)]
        got = self._node("", "return _kellyInputs();", list(reversed(old + new)))
        self.assertEqual(got["p"], 1)
        self.assertTrue(got["byR"])

    def test_pair_names_are_escaped(self):
        got = self._node("", "renderJournal(); return document.querySelector('#trlist').innerHTML;",
                         [self.trade(0, 10, pair="<img src=x onerror=alert(1)>")])
        self.assertNotIn("<img", got)


class ToolsMarketHoursTest(ToolsHarness, unittest.TestCase):
    """休場判定はニューヨーク時間で。JST固定だと夏時間でずれ、深夜0時を"24時"と読む環境もあった。"""

    CASES = {"2026-09-25T15:30:00Z": False,   # 土曜0:30 JST（まだ開いている）
             "2026-09-25T21:01:00Z": True,    # 土曜6:01 JST 夏時間の引け後
             "2026-09-27T20:59:00Z": True,    # 月曜5:59 JST
             "2026-09-27T21:01:00Z": False,   # 月曜6:01 JST 夏時間の寄り
             "2026-01-09T21:30:00Z": False,   # 冬時間 土曜6:30 JST はまだ開いている
             "2026-01-09T22:01:00Z": True}

    def test_open_and_closed(self):
        got = self._node("", "var o={};" + "".join(
            "o[%s]=isFxClosed(new Date(%s));" % (json.dumps(k), json.dumps(k)) for k in self.CASES) + "return o;")
        self.assertEqual(got, self.CASES)


class ToolsBackupKeysTest(ToolsHarness, unittest.TestCase):
    def test_keys_exist_and_secrets_are_not_exported(self):
        got = self._node("", "return BACKUP_KEYS;")
        self.assertIn("fxnavi_bt_hist", got)
        self.assertNotIn("fxnavi_bthist", got, "存在しないキー名")
        self.assertIn("fxnavi_entrylog", got)
        self.assertNotIn("fxnavi_gh", got, "トークンと通知キーをファイルに書き出してしまう")


class ToolsAppSyncTest(ToolsHarness, unittest.TestCase):
    """アプリ決済の取込で、設計TP/SL幅とモードの出所を落とさないこと。"""

    def test_fields(self):
        pos = {"id": "p1", "symbol": "GBP_JPY", "side": "long", "entry": 200.0, "close_price": 200.2,
               "close_pips": 20, "close_yen": 200, "closed_at": "2026-09-20 10:00", "opened_at": "2026-09-20 09:00",
               "status": "closed", "tp_pips": 30, "sl_pips": 20, "mode": "mtf", "entry_mode": "day"}
        setup = ("__fetch=async function(u){ return {ok:true, json:async function(){ return "
                 + json.dumps({"positions": [pos]}) + "; }}; };")
        got = self._node(setup, "await appSync(); var t=loadTrades()[0]; return {t:t, r:_tradeR(t)};", [])
        self.assertEqual(got["t"]["sl_pips"], 20)
        self.assertEqual(got["t"]["mode"], "mtf")
        self.assertEqual(got["t"]["modeSrc"], "position", "建玉のモードを当時の画面モードと区別していない")
        self.assertAlmostEqual(got["r"], 1.0)

    def test_screen_mode_only_is_marked_operating(self):
        pos = {"id": "p2", "symbol": "USD_JPY", "side": "short", "close_yen": -50, "status": "closed",
               "closed_at": "2026-09-20 10:00", "entry_mode": "day"}
        setup = ("__fetch=async function(u){ return {ok:true, json:async function(){ return "
                 + json.dumps({"positions": [pos]}) + "; }}; };")
        got = self._node(setup, "await appSync(); return loadTrades()[0];", [])
        self.assertEqual(got["modeSrc"], "operating")


class ToolsEntryLogMatchTest(ToolsHarness, unittest.TestCase):
    """同じ建値の記録が複数ある時は、建てた時刻に一番近いものを採ること（以前は一律で新しい方）。"""

    def test_nearest_in_time(self):
        log = [{"symbol": "USD_JPY", "entry": 150.0, "logged_at": "2026-09-01 09:01:00", "mode": "day",
                "mode_src": "position", "conf_mark": "🟢 エントリーOK"},
               {"symbol": "USD_JPY", "entry": 150.0, "logged_at": "2026-09-20 15:00:00", "mode": "mtf",
                "mode_src": "position", "conf_mark": "🔴 見送り"}]
        tr = self.trade(0, 50, entry=150.0)   # 2026-09-01 09:00 に建てた
        setup = "__store['fxnavi_entrylog']=" + json.dumps(json.dumps(log, ensure_ascii=False)) + ";"
        got = self._node(setup, "entryLogAttach(); return loadTrades()[0];", [tr])
        self.assertEqual(got["mode"], "day")
        self.assertEqual(got["smark"], "🟢 エントリーOK")


class ToolsEntryLogSyncMessageTest(ToolsHarness, unittest.TestCase):
    """記録簿の取込メッセージ。2回目以降の取込で「建値が一致する取引がありません」と赤で出ていた（誤表示）。"""
    LOG = [{"pos_id": "a", "symbol": "USD_JPY", "side": "買", "entry": 150.0, "logged_at": "2026-09-01 09:01:00",
            "mode": "day", "mode_src": "position", "conf_mark": "🟢 エントリーOK"},
           {"pos_id": "b", "symbol": "EUR_JPY", "side": "売", "entry": 170.0, "logged_at": "2026-09-01 12:00:00",
            "mode": "mtf", "mode_src": "position"}]

    def _setup(self):
        return "__store['fxnavi_entrylog']=" + json.dumps(json.dumps(self.LOG, ensure_ascii=False)) + ";"

    def test_second_attach_is_not_reported_as_mismatch(self):
        tr = [self.trade(0, 50, entry=150.0)]
        # ツールは読み込み時にも1回紐付ける。ここで呼ぶのは「2回目以降の取込」にあたる
        got = self._node(self._setup(), "var b=entryLogAttach(); return [loadTrades()[0], b];", tr)
        self.assertEqual(got[0].get("elSrc"), "entrylog")
        self.assertEqual((got[1]["filled"], got[1]["linked"]), (0, 1), "2回目は「紐付け済み1件・新たに0件」になるはず")

    def test_near_price_with_same_time_and_side_is_linked(self):
        tr = [self.trade(3, 50, pair="EUR/JPY", side="売り", entry=170.012),     # 12:00 に建てた・1.2銭ずれ
              self.trade(3, 50, pair="EUR/JPY", side="買い", entry=170.012),     # 売買が違う
              self.trade(8, 50, pair="EUR/JPY", side="売り", entry=170.012)]     # 時刻が5時間違う
        got = self._node(self._setup(), "var r=entryLogAttach(); return {r:r, t:loadTrades()};", tr)
        self.assertEqual(got["t"][0].get("mode"), "mtf", "建値が1.2銭ずれただけで紐付かない")
        self.assertEqual(got["r"]["linked"], 1)
        self.assertIsNone(got["t"][1].get("mode"), "売買が違うのに紐付けている")
        self.assertIsNone(got["t"][2].get("mode"), "時刻が離れているのに紐付けている")

    def test_coverage_splits_before_and_after_the_log(self):
        old = self.trade(0, 10)
        old.update(opened_at="2026-07-20 10:00 JST", closed_at="2026-07-20 11:00 JST")
        tr = [old, self.trade(100, 10, entry=151.5), self.trade(0, 50, entry=150.0)]
        got = self._node(self._setup(), "entryLogAttach(); return coverageNote();", tr)
        self.assertIn("記録簿を始める前（2026-09-01より前）の取引1件", got)
        self.assertIn("アプリに登録していない取引が1件", got)
        self.assertIn("9月 1件", got)
        # 始めた後が全部わかっていれば、赤は出さない
        got = self._node(self._setup(), "entryLogAttach(); return coverageNote();", [old, self.trade(0, 50, entry=150.0)])
        self.assertNotIn("class=\"warn\"", got)


class ToolsTradeDetailTest(ToolsHarness, unittest.TestCase):
    """成績の一覧: モードの目印と、タップした時の振り返り（記録簿・再現・結果）。"""
    LOG = [{"pos_id": "p1", "symbol": "GBP_JPY", "side": "買", "entry": 209.051, "logged_at": "2026-09-01 09:01:00",
            "mode": "mtf", "mode_src": "position", "conf_mark": "🔴 見送り", "conf_pct": 38, "score": 0.41, "tech": 0.5,
            "fund": 0.1, "rsi": 41.2, "adx": 23.5, "strength": "標準", "mtf_label": "1h↑上昇 / 4h↑上昇",
            "mtf_vs_entry": "順張り", "news_near": False, "tp_pips": 30.9, "sl_pips": 19.3, "ctx_src": "entry"}]

    def _setup(self, bt=None):
        s = "__store['fxnavi_entrylog']=" + json.dumps(json.dumps(self.LOG, ensure_ascii=False)) + ";"
        return s

    def test_badges(self):
        got = self._node("", "return [_modeBadge({mode:'mtf'}),_modeBadge({mode:'day'}),_modeBadge({mode:'swing'}),"
                             "_modeBadge({mode:'scalp'}),_modeBadge({})];")
        for want, h in zip(("上位足", "デイ", "スイング", "スキャル", "不明"), got):
            self.assertIn(want, h)

    def test_detail_shows_entry_context_result_and_replay(self):
        tr = [self.trade(0, 3090, pair="GBP/JPY", entry=209.051, exit=209.36, pips=30.9)]
        rv = {"trade_review": {"trades": [{"id": "p1", "result": "tp", "r": 1.6, "mfe": 1.7, "mae": 0.4, "mins": 375,
                                           "alt": {"be05": 1.6, "be05_trail": 1.2}}]}}
        body = ("entryLogAttach(); BT_CACHE=" + json.dumps(rv) + "; var x=loadTrades()[0];"
                "return {x:x, h:tradeDetailHtml(x,_elById(x.elId),_rvById(x.elId)), list:(renderJournal(), "
                "document.querySelector('#trlist').innerHTML)};")
        got = self._node(self._setup(), body, tr)
        self.assertEqual(got["x"]["elId"], "p1", "記録簿の行と結び付けていない")
        h = got["h"]
        for want in ("エントリー時の状況", "上位足フォロー", "🔴 見送り（38%）", "1h↑上昇 / 4h↑上昇", "順張り",
                     "RSI ／ ADX", "41.2 ／ 23.5", "TP 209.360", "SL 208.858", "結果", "+3,090円",
                     "値動きの再現", "TPで利確", "+1.70R", "-0.40R", "建値ストップ +1.60R", "値動き"):
            self.assertIn(want, h)
        self.assertIn("toggleTradeDetail(", got["list"])
        self.assertIn("mb-mtf", got["list"], "一覧にモードの目印が無い")
        self.assertIn("event.stopPropagation();delTrade", got["list"], "×で詳細が開いてしまう")

    def test_detail_without_log_is_honest(self):
        tr = [self.trade(0, -500, pair="USD/JPY", entry=150.0)]
        got = self._node("", "var x=loadTrades()[0]; return tradeDetailHtml(x,null,null);", tr)
        self.assertIn("記録簿に無い取引のため", got)
        self.assertNotIn("値動きの再現", got)


class ToolsWrongLinkTest(ToolsHarness, unittest.TestCase):
    """記録簿の取り違え。2026-11-05 23:36 に建てた AUD/JPY 買い 110.796（アプリ未登録・mtfの合図）が、
    3週間前 10/14 のスイングの記録（たまたま同じ建値）に結び付いていた。"""
    LOG = [{"pos_id": "p1791957888151", "symbol": "AUD_JPY", "side": "買", "entry": 110.796,
            "logged_at": "2026-10-14 15:05:00", "mode": "swing", "mode_src": "position",
            "conf_mark": "🔴 見送り", "conf_pct": 33, "tp_pips": 34.4, "sl_pips": 19.1, "rsi": 66.1}]
    FWD = [{"sym": "AUD_JPY", "mode": "mtf", "side": "long", "entry": 110.785,
            "ts": int(datetime.datetime(2026, 11, 5, 14, 35, tzinfo=datetime.timezone.utc).timestamp() * 1000),
            "src": "main"},
           {"sym": "AUD_JPY", "mode": "swing", "side": "short", "entry": 109.759,
            "ts": int(datetime.datetime(2026, 11, 5, 16, 9, tzinfo=datetime.timezone.utc).timestamp() * 1000),
            "src": "sub"}]

    def _trade(self, **kw):
        d = {"pair": "AUD/JPY", "side": "買い", "yen": -20052, "entry": 110.796, "exit": 109.682, "pips": -111.4,
             "opened_at": "2026-11-05 23:36 JST", "closed_at": "2026-11-06 01:07 JST", "openSrc": "gmo",
             "ts": int(datetime.datetime(2026, 11, 5, 16, 7, tzinfo=datetime.timezone.utc).timestamp() * 1000)}
        d.update(kw); return d

    def _setup(self):
        return "__store['fxnavi_entrylog']=" + json.dumps(json.dumps(self.LOG, ensure_ascii=False)) + ";"

    def test_not_linked_to_a_record_from_weeks_before(self):
        got = self._node(self._setup(), "entryLogAttach(); return loadTrades()[0];", [self._trade()])
        self.assertIsNone(got.get("mode"), "3週間前の別の取引の記録に結び付けている")
        self.assertIsNone(got.get("elSrc"))

    def test_existing_wrong_link_is_removed(self):
        bad = self._trade(mode="swing", modeSrc="position", elSrc="entrylog", elId="p1791957888151",
                          smark="🔴 見送り", markSrc="entrylog", score=33, tp_pips=34.4, sl_pips=19.1, rsi=66.1)
        got = self._node(self._setup(), "var r=entryLogAttach(); return {r:r, x:loadTrades()[0]};", [bad])
        x = got["x"]
        for k in ("mode", "modeSrc", "elSrc", "elId", "smark", "score", "tp_pips", "sl_pips", "rsi"):
            self.assertNotIn(k, x, k + " が残っている")
        self.assertEqual(x["opened_at"], "2026-11-05 23:36 JST", "GMOの建てた時刻まで消している")

    def test_mode_is_inferred_from_the_signal_log(self):
        body = ("entryLogAttach(); var r=signalInfer(" + json.dumps(self.FWD) + "); var x=loadTrades()[0];"
                "return {r:r, x:x, b:_modeBadge(x), h:tradeDetailHtml(x,null,null)};")
        got = self._node(self._setup(), body, [self._trade()])
        self.assertEqual((got["x"]["mode"], got["x"]["modeSrc"]), ("mtf", "signal"))
        self.assertIn("推定", got["b"])
        self.assertIn("23:35 の買いの合図", got["h"])
        # 合図が建てる前すぎる・向きが違う時は推定しない
        far = self._trade(opened_at="2026-11-06 02:30 JST")
        got = self._node(self._setup(), "entryLogAttach(); signalInfer(" + json.dumps(self.FWD) + "); return loadTrades()[0];",
                         [far])
        self.assertIsNone(got.get("mode"))

    def test_registered_mode_is_never_overwritten_by_a_guess(self):
        tr = [self._trade(mode="day", modeSrc="position", elSrc="entrylog")]
        got = self._node("", "signalInfer(" + json.dumps(self.FWD) + "); return loadTrades()[0];", tr)
        self.assertEqual(got["mode"], "day")


class ToolsGotobiTest(ToolsHarness, unittest.TestCase):
    """CSVで取り込んだ五十日の取引を、成績で「五十日」と数える（登録していなくても日付と時刻で分かる）。"""

    def test_gotobi_rule_marks_only_morning_usdjpy_buys_on_gotobi_days(self):
        T = lambda pair, side, op, cl, **kw: dict({"pair": pair, "side": side, "yen": 100, "openSrc": "gmo",
                                                  "opened_at": op + " JST", "closed_at": cl + " JST", "ts": 0}, **kw)
        trades = [T("USD/JPY", "買い", "2026-12-10 08:00", "2026-12-10 09:55"),            # 五十日の取引
                  T("USD/JPY", "買い", "2026-12-09 08:00", "2026-12-09 09:55"),            # 五十日でない日
                  T("USD/JPY", "買い", "2026-12-10 10:30", "2026-12-10 11:00"),            # 時刻が違う
                  T("EUR/JPY", "買い", "2026-12-10 08:00", "2026-12-10 09:55"),            # 通貨が違う
                  T("USD/JPY", "売り", "2026-12-10 08:00", "2026-12-10 09:55"),            # 売り
                  T("USD/JPY", "買い", "2026-12-10 08:00", "2026-12-10 09:30", mode="swing", modeSrc="position")]
        got = self._node("", "var r=gotobiInfer(['2026-12-10','2026-12-15']);"
                             "return [r.inferred, loadTrades().map(function(x){return [x.mode||'',x.modeSrc||''];}),"
                             " _modeBadge(loadTrades()[0])];", trades)
        n, modes, badge = got
        self.assertEqual(n, 1)
        self.assertEqual(modes[0], ["gotobi", "gotobi-rule"])
        self.assertEqual([m[0] for m in modes[1:5]], ["", "", "", ""])
        self.assertEqual(modes[5], ["swing", "position"], "登録で分かっているモードを書き換えている")
        self.assertIn("五十日", badge)

    def test_mode_compare_counts_gotobi(self):
        got = self._node("", "BT_CACHE={gotobi_oco:{pick:{tp:50,sl:30},variants:[{tp:50,judge:{all:{avg_pips:2.567,ci_lo:1.712,ci_hi:3.421,n:1646}}}]}};"
                             "return _btExpect('gotobi');")
        self.assertAlmostEqual(got["r"], 2.567 / 30, places=4)


class CrossLinkTest(ToolsHarness, unittest.TestCase):
    """ナビとツールが互いを補う（下の切り替えバー・ツールの目次・ナビの今・ツールより）。"""

    def _read(self, name):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            return f.read()

    def test_both_pages_share_the_dock_with_the_right_tab_active(self):
        nav, tool = self._read("index.html"), self._read("tools.html")
        self.assertIn('<a href="index.html" class="on" aria-current="page"><span>🧭</span>ナビ</a>', nav)
        self.assertIn('<a href="tools.html" class="on" aria-current="page"><span>📒</span>ツール</a>', tool)
        css = self._read("theme.css")
        for sel in (".dock{", ".jump{", ".navnow{", ".insight{", "white-space:nowrap"):
            self.assertIn(sel, css)

    def test_every_jump_link_points_to_a_real_section(self):
        tool = self._read("tools.html")
        secs = set(re.findall(r'class="sec" data-sec="([\w-]+)"', tool))
        jumps = re.findall(r"gotoSec\('([\w-]+)'\)", tool)
        self.assertTrue(jumps)
        self.assertFalse(set(jumps) - secs, "目次に、存在しない欄へのリンクがある")
        self.assertEqual(set(jumps), secs, "目次から行けない欄がある")
        # ナビからの深いリンク（tools.html#sec-0 など）も、実在する欄を指すこと
        for sid in re.findall(r'tools\.html#sec-([\w-]+)', self._read("index.html")):
            self.assertIn(sid, secs)

    def test_navnow_shows_market_positions_margin_gotobi_and_line(self):
        st = {"generated_at": "2026-12-20 02:06 JST", "market_open": True,
              "open_positions": [{"yen": 1250}, {"yen": -300}],
              "margin": {"pct": 112.4}, "gotobi_next": {"date": "2026-12-25"}, "line": {"used": 185, "limit": 200}}
        html = self._node("", "return navNowHtml(" + json.dumps(st) + ");")
        for want in ("OPEN", "2件 +950円", "112%", "12/25(金)", "15通"):
            self.assertIn(want, html)
        self.assertIn('class="warn">112%', html, "維持率120%未満を赤くしていない")
        self.assertIn('class="warn">15通', html)
        self.assertEqual(self._node("", "return navNowHtml(null);"), "")

    def test_insight_reads_this_months_trades_from_the_shared_record(self):
        nav = self._read("index.html")
        i = nav.index("function monthTrades(){")
        self.assertIn("localStorage.getItem('fxnavi_trades')", nav[i:i + 400], "ツールと同じ記録を読んでいない")
        self.assertIn("./data/learnings.json", nav)


class ToolsLearningsTest(ToolsHarness, unittest.TestCase):
    """📘 学びノート。★の絞り込みと、backtest.json の検証結果を根拠として並べる。"""

    def test_render_with_evidence(self):
        with open(os.path.join(ROOT, "data", "learnings.json"), encoding="utf-8") as f:
            learn = json.load(f)
        bt = {"tp_ext": {"mtf": {"generated_at": "2026-12-02 16:14 JST", "variants": {
                  "c_rule": {"avg_r": 0.007}, "c_ext2_t70": {"avg_r": 0.019}}}},
              "monthday": {"jpy": {"nights": {"USD_JPY": {"cells": {"他・夜": {"all": {"per_1000h": 8.02}},
                                                                   "他・昼": {"all": {"per_1000h": 2.52}}}}}}}}
        body = ("LEARN_CACHE=" + json.dumps(learn, ensure_ascii=False) + "; BT_CACHE=" + json.dumps(bt, ensure_ascii=False) + ";"
                "var d=document.querySelector('#learnings');"
                "renderLearnings(); var a=d.innerHTML; LEARN_CAT='すべて'; renderLearnings(); return [a, d.innerHTML];")
        star, all_ = self._node("", body)
        self.assertIn("建てたらすぐOCO", star)
        self.assertNotIn("介入警戒の注意は不要", star, "★の絞り込みで★でない項目が出ている")
        self.assertIn("介入警戒の注意は不要", all_)
        self.assertIn("+0.007R → +0.019R", star, "TP延長の根拠の数字が出ていない")
        self.assertIn("USD 3.2倍", star, "夜の急落の根拠の数字が出ていない")


class ToolsBacktestParamsTest(ToolsHarness, unittest.TestCase):
    """ツールの簡易バックテストは、サーバーと同じ足・係数で回すこと。
    以前はデイを5分足・SL=ATR×1.0・TP=SL×1.5で回していた（実際は15分足・1.3・1.6）。"""

    def test_same_as_engine(self):
        got = self._node("", "return BP;")
        for mode, js in got.items():
            py = F.PARAMS[mode]
            for k in ("interval", "ema_f", "ema_s", "rsi", "adx", "atr", "th", "slm", "tsr"):
                if isinstance(py[k], str):
                    self.assertEqual(js[k], py[k], "%s.%s" % (mode, k))
                else:
                    self.assertAlmostEqual(float(js[k]), float(py[k]), msg="%s.%s" % (mode, k))
            self.assertEqual(list(js["macd"]), list(py["macd"]), mode)

    def test_the_inverted_green_filter_is_gone(self):
        with open(os.path.join(ROOT, "tools.js"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("_confTools", src, "逆向きと分かった旧🟢定義で絞り込んでいる")


class ToolsRiskLotTest(ToolsHarness, unittest.TestCase):
    """推奨通貨量はGMOの取引単位(1,000通貨)で出すこと。"""

    def _run(self, cap, rpct, slp, pair="USD_JPY"):
        setup = ("__fetch=async function(){ return {ok:true, json:async function(){ return {data:[{symbol:'"
                 + pair + "',bid:'150.0',ask:'150.002'}]}; }}; };")
        return self._node(setup,
            "document.querySelector('#cap').value='%s';document.querySelector('#rpct').value='%s';"
            "document.querySelector('#slp').value='%s';document.querySelector('#units').value='1000';"
            "document.querySelector('#rpair').value='%s';"
            "await calcRisk(); return document.querySelector('#riskout').innerHTML;" % (cap, rpct, slp, pair))

    def test_rounded_down_to_thousands(self):
        html = self._run(100000, 2, 15)      # 2000円 / 0.15円 = 13,333 → 13,000
        self.assertIn(">13,000<", html)

    def test_too_small_account_is_flagged(self):
        html = self._run(10000, 1, 20)       # 100円 / 0.20円 = 500通貨 → 1,000通貨でも超過
        self.assertIn("最小の1,000通貨でも", html)


class ProfitWhereToFightTest(ToolsHarness, unittest.TestCase):
    BT = {"generated_at": "x", "modes": {
        "day": {"policies": {"advice": {"n": 4000, "avg_r": -0.075, "ci_lo": -0.11, "ci_hi": -0.04, "winrate": 38, "cost_r": 0.04}},
                "symbols": {},
                "filter_holdout": {
                    "first_half": {"絞り込みなし": {"n": 2000, "avg_r": -0.085}, "ADX40以上": {"n": 300, "avg_r": 0.047},
                                   "上位足と一致": {"n": 900, "avg_r": -0.054}, "少なすぎ": {"n": 6, "avg_r": 0.7}},
                    "second_half": {"絞り込みなし": {"n": 2000, "avg_r": -0.066}, "ADX40以上": {"n": 400, "avg_r": 0.029},
                                    "上位足と一致": {"n": 900, "avg_r": -0.061}, "少なすぎ": {"n": 6, "avg_r": 0.8}}}},
        "mtf": {"policies": {"advice": {"n": 700, "avg_r": 0.058, "ci_lo": -0.03, "ci_hi": 0.145, "winrate": 47, "cost_r": 0.03}},
                "symbols": {}}}}

    def test_verdicts_and_filter_evidence(self):
        got = self._node("", "BT_CACHE=" + json.dumps(self.BT, ensure_ascii=False) + ";"
                         "renderWhereToFight(BT_CACHE); return {html:document.querySelector('#wherefight').innerHTML,"
                         "ev:pfFilterEvidence(BT_CACHE,'day').map(function(f){return f.name;})};")
        self.assertEqual(got["ev"], ["ADX40以上"], "前半・後半の両方で良くなった絞り込みだけを出す")
        self.assertIn("⛔", got["html"])
        self.assertIn("負けは偶然ではありません", got["html"])
        self.assertIn("まだ言えません", got["html"], "区間が0をまたぐmtfをプラス確定と言っている")
        table = got["html"][:got["html"].index("</table>")]
        self.assertNotIn("⛔", table, "表の中の絵文字で列が広がり、スマホ幅からはみ出す")
        self.assertIn('class="pft"', table)
        self.assertIn("pfbad", table)


class ProfitWhereToFightHist5Test(ToolsHarness, unittest.TestCase):
    """5年検証があれば「どこで戦うか」はそれで判定する（判定はサーバーが固定ルールで付けた verdict）。"""
    H5 = {"mtf": {"years_covered": 5.0, "advice": {
              "all": {"n": 3500, "avg_r": 0.03, "ci_lo": 0.001, "ci_hi": 0.06, "sd": 1.2},
              "first_half": {"avg_r": -0.01}, "second_half": {"avg_r": 0.07}, "verdict": "und",
              "by_year": {"2022": {"n": 700, "avg_r": -0.02}, "2023": {"n": 700, "avg_r": 0.08}},
              "from": "2021-11-25", "to": "2026-11-20"}, "symbols": {}},
          "day": {"years_covered": 5.0, "advice": {
              "all": {"n": 20000, "avg_r": -0.06, "ci_lo": -0.08, "ci_hi": -0.04, "sd": 1.2},
              "first_half": {"avg_r": -0.05}, "second_half": {"avg_r": -0.07}, "verdict": "bad",
              "by_year": {"2022": {"n": 4000, "avg_r": -0.05}, "2023": {"n": 4000, "avg_r": -0.07}}}, "symbols": {}}}

    def test_five_year_table_and_years(self):
        bt = dict(ProfitWhereToFightTest.BT, hist5=self.H5)
        got = self._node("", "BT_CACHE=" + json.dumps(bt, ensure_ascii=False) + ";"
                         "renderWhereToFight(BT_CACHE); return {html:document.querySelector('#wherefight').innerHTML};")
        html = got["html"]
        table = html[:html.index("</table>")]
        self.assertIn("pfbad", table)
        self.assertNotIn("pfgood", table, "前半がマイナスなのに勝ち確定の枠を付けている")
        self.assertIn("5年通して", html)
        self.assertIn("時期で向きが割れる", html, "区間は0より上でも前後半が割れる場合の説明が無い")
        self.assertIn("1b. 年ごとの平均R", html)
        self.assertIn("1/2年プラス", html)
        self.assertIn("5年・", html)

    def test_session_table_marks_only_confirmed_and_rollover(self):
        h5 = json.loads(json.dumps(self.H5))
        h5["mtf"]["advice"]["by_session"] = {
            "早朝(6-9)": {"n": 500, "avg_r": 0.29, "ci_lo": 0.18, "ci_hi": 0.39, "h1": 0.3, "h2": 0.28, "verdict": "good",
                         "years_plus": [5, 5], "roll": {"avg_r": 0.13, "ci_lo": 0.03, "ci_hi": 0.23, "h1": 0.06,
                                                        "h2": 0.19, "verdict": "good", "mult": 10},
                         "ex_roll": {"n": 205, "avg_r": -0.001, "ci_lo": -0.16, "ci_hi": 0.16, "h1": 0.02,
                                     "h2": -0.02, "verdict": "und"}},
            "東京(9-15)": {"n": 1000, "avg_r": 0.12, "ci_lo": 0.05, "ci_hi": 0.19, "h1": 0.1, "h2": 0.14,
                          "verdict": "good", "years_plus": [4, 5]}}
        bt = dict(ProfitWhereToFightTest.BT, hist5=h5)
        html = self._node("", "BT_CACHE=" + json.dumps(bt, ensure_ascii=False) + ";"
                          "renderWhereToFight(BT_CACHE); return {html:document.querySelector('#wherefight').innerHTML};")["html"]
        self.assertIn("1d. 時間帯ごとの平均R", html)
        sec = html[html.index("1d. 時間帯ごと"):]
        self.assertIn("-0.00<sup>※</sup>", sec, "早朝を6〜7時を除いた値で出していない")
        self.assertIn("+0.29（10倍でも+0.13）→-0.00", sec)
        self.assertIn("上位足×東京 +0.120R", sec)
        self.assertNotIn("上位足×早朝", sec, "拡大後は未確定なのに確定扱いしている")


class ProfitRuleWhatIfTest(ToolsHarness, unittest.TestCase):
    def test_off_pairs_are_adopted_and_saving_is_counted(self):
        tr = ([self.trade(i, 100) for i in range(10)]
              + [self.trade(20 + i, -300, pair="TRY/JPY") for i in range(6)])
        got = self._node("", "var w=pfRuleWhatIf(loadTrades(),null); return w;", tr)
        off = [r for r in got["rules"] if r["id"] == "offpair"][0]
        self.assertTrue(off["adopt"])
        self.assertEqual(off["n"], 6)
        self.assertEqual(got["total"], 1000 - 1800)
        self.assertEqual(got["after"], 1000)

    def test_a_rule_that_only_removes_winners_is_not_adopted(self):
        tr = [self.trade(i, 200 if i % 2 else -100, pair="TRY/JPY") for i in range(10)]
        got = self._node("", "return pfRuleWhatIf(loadTrades(),null);", tr)
        off = [r for r in got["rules"] if r["id"] == "offpair"][0]
        self.assertFalse(off["adopt"])
        self.assertEqual(off["verdict"], "keep")

    def test_tilt_uses_only_results_known_before_entry(self):
        # 9:00 と 10:00 に建てて負け（それぞれ30分後に決済）。3回目は 10:15 に建てる＝
        # 2回目はまだ決済していないので「2連敗の後」ではない。3回目は11:10まで持つので、
        # 4回目(11:00)の時点で分かっている結果は2連敗。
        a = self.trade(0, -100); b = self.trade(1, -100)
        c = self.trade(1, 50); c["opened_at"] = "2026-09-01 10:15 JST"; c["closed_at"] = "2026-09-01 11:10 JST"
        d = self.trade(2, 70)
        got = self._node("", "return pfBehaviorFlags(loadTrades());", [a, b, c, d])
        self.assertEqual([f["streak"] for f in got], [0, 1, 1, 2])
        self.assertEqual([f["nth"] for f in got], [1, 2, 3, 4])


class ProfitMonteCarloTest(ToolsHarness, unittest.TestCase):
    def test_two_point_matches_mean_and_winrate(self):
        got = self._node("", "var t=pfTwoPoint({n:100,winrate:38,avg_r:-0.075,cost_r:0.04});"
                         "return {m:t.p*t.win+(1-t.p)*t.loss, p:t.p, loss:t.loss};")
        self.assertAlmostEqual(got["m"], -0.075, places=9)
        self.assertAlmostEqual(got["loss"], -1.04)

    def test_negative_edge_shrinks_and_is_deterministic(self):
        got = self._node("", "var t=pfTwoPoint({n:100,winrate:38,avg_r:-0.075,cost_r:0.04});"
                         "var a=pfSimulate(t.draw,2,500,500), b=pfSimulate(t.draw,2,500,500);"
                         "var p=pfTwoPoint({n:100,winrate:47,avg_r:0.15,cost_r:0.03});"
                         "return {a:a,b:b,pos:pfSimulate(p.draw,1,500,500)};")
        self.assertEqual(got["a"], got["b"], "同じ条件で結果が変わる")
        self.assertLess(got["a"]["p50"], 1)
        self.assertGreater(got["a"]["pLoss"], 0.5)
        self.assertGreater(got["pos"]["p50"], 1)

    def test_infeasible_risk_is_not_recommended(self):
        """資金1万円・SL17pipsなら1,000通貨で1回1.7%。0.5%や1%を★にしてはいけない。"""
        bt = {"modes": {"mtf": {"policies": {"advice": {"n": 700, "avg_r": 0.2, "ci_lo": 0.05, "ci_hi": 0.35,
                                                           "winrate": 50, "cost_r": 0.03}},
                                "symbols": {s: {"policies": {"advice": {"cost_r": {"USD_JPY": 0.2 / 17, "EUR_JPY": 0.4 / 17,
                                    "GBP_JPY": 0.9 / 17, "AUD_JPY": 0.5 / 17}[s]}}} for s in ("USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY")}}}}
        got = self._node("", "BT_CACHE=" + json.dumps(bt) + ";"
                         "document.querySelector('#mcsrc').value='bt:mtf';document.querySelector('#mcrisk').value='1';"
                         "document.querySelector('#mcfreq').value='15';document.querySelector('#mcmon').value='12';"
                         "document.querySelector('#cap').value='10000';"
                         "runMonteCarlo(); return document.querySelector('#mcout').innerHTML;")
        self.assertIn("1,000通貨では不可", got)
        self.assertNotRegex(got, r">(0\.5|1)% ★", "張れないリスク%を推奨している")
        self.assertIn("最小の1,000通貨でも、1回の損失は約170円", got)



class PachiMachineEmbedTest(unittest.TestCase):
    """パチンコ台（iframeに埋め込むHTML）が壊れずに取り出せ、実機寄せの部品を持つこと。"""

    def _machine(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        script = r"""
const fs=require('fs');const s=fs.readFileSync(process.argv[1]+'/index.html','utf8');
const A='window.__MACHINE_HTML=`',i=s.indexOf(A)+A.length,j=s.indexOf('`;\n// オーバーレイ方式',i);
process.stdout.write(eval('`'+s.slice(i,j)+'`'));"""
        out = subprocess.run([node, "-e", script, ROOT], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_real_machine_parts(self):
        html = self._machine()
        for part in ('class="m-lamp"', 'id="mChance"', 'id="mSeg"', 'id="mCount"',
                     "data-th", "setAttribute('data-n'", "function lamp(k)"):
            self.assertIn(part, html)
        self.assertTrue(html.rstrip().endswith("</html>"))

    def test_the_slot_matches_the_machine_height(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("slot.clientWidth", src, "カード幅で高さを出すと台の下に隙間が空く")



class ExitCandidateTest(unittest.TestCase):
    """出口の候補（検証専用）が、想定どおりの値で降りること。"""

    def setUp(self):
        self.addCleanup(setattr, F, "P", F.P)
        F.P = F.PARAMS["mtf"]

    def _run(self, path, aligned=None):
        # 買い: 建値100.00 / SL 99.80 (20pips) / TP 100.32 (1.6R)
        oh = [(100.0, 100.0, 100.0)] + path
        return F._simulate_exit_candidates(oh, 0, "買い", 100.0, 100.32, 99.80, 20.0, aligned_s=aligned)

    def test_breakeven_saves_a_trade_that_fades(self):
        # +0.6R（100.12）まで伸びてから、SLまで落ちる
        got = self._run([(100.12, 100.02, 100.10), (100.05, 99.70, 99.75)])
        self.assertEqual(got["be05"], 0.0, "+0.5Rで建値に上げていない")
        self.assertAlmostEqual(got["be08"], -1.0, msg="+0.8Rに届いていないのに建値になっている")

    def test_stop_moves_from_the_next_bar_only(self):
        # 同じ足で+0.6Rと-1Rの両方に触れたら、建値ストップはまだ効いていない（保守的）
        got = self._run([(100.12, 99.70, 99.75)])
        self.assertAlmostEqual(got["be05"], -1.0)

    def test_trailing_locks_profit(self):
        # +1.2R(100.24)まで伸びて、そこから戻る → 1.2-0.5=+0.7R で決済
        got = self._run([(100.24, 100.10, 100.20), (100.20, 99.90, 99.95)])
        self.assertAlmostEqual(got["trail10"], 0.7, places=6)

    def test_exit_when_the_higher_timeframe_turns(self):
        got = self._run([(100.05, 99.95, 100.04), (100.06, 99.98, 100.02)], aligned=[1, 1, 0])
        self.assertAlmostEqual(got["htf_off"], 0.1, places=6)

    def test_breakeven_then_trail_combined(self):
        # +0.6R → 建値で守る。続けて+1.2Rまで伸びて戻る → トレールで +0.7R
        s_ = [(100.12, 100.02, 100.10), (100.24, 100.10, 100.20), (100.20, 99.90, 99.95)]
        got = self._run(s_)
        self.assertAlmostEqual(got["be05_trail"], 0.7, places=6)
        # +0.6Rで止まって戻る → 建値(0)。trail10単独だと-1のまま
        got2 = self._run([(100.12, 100.02, 100.10), (100.05, 99.70, 99.75)])
        self.assertEqual(got2["be05_trail"], 0.0)
        self.assertAlmostEqual(got2["trail10"], -1.0)

    def test_lock_rule_for_the_combination(self):
        self.assertIsNone(F.lock_stop_r("be05_trail", 0.4))
        self.assertEqual(F.lock_stop_r("be05_trail", 0.6), 0.0)
        self.assertEqual(F.lock_stop_r("be05_trail", 1.4), 0.9)

    def test_time_stop(self):
        path = [(100.02, 99.97, 99.99)] * 16 + [(100.0, 99.0, 99.0)]
        got = self._run(path)
        self.assertAlmostEqual(got["time16"], -0.05, places=6)



class PositionAlertsToLineTest(unittest.TestCase):
    """保有中の利確/損切りはメールだけ（OCOを入れているのでLINEは要らない）。
    mtf の根拠（上位足の向き）の変化だけはLINEにも送る。"""

    def setUp(self):
        for name in ("score_pair", "position_advice", "position_pl", "mtf_view"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.score_pair = lambda sym, oh=None: {"score": 0.5, "atr": 0.1}
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "watch", "label": "🟡 様子見",
                                                        "reason": "明確なサインなし", "mfe": None}
        F.position_pl = lambda p, t: {"symbol": p["symbol"], "side": p["side"], "entry": 208.9,
                                      "current": 209.1, "pips": -20.0, "yen": -200}
        self.view = {"1hour": -1, "4hour": -1}
        F.mtf_view = lambda sym: dict(self.view, label="1h? / 4h?",
                                      aligned=(self.view["1hour"] if self.view["1hour"] == self.view["4hour"] else 0))

    def _run(self, prev=None, mode="mtf"):
        data = {"positions": [{"id": "p1", "symbol": "GBP_JPY", "side": "short", "entry": 208.9,
                               "status": "open", "mode": mode}]}
        ticker = {"GBP_JPY": {"bid": 209.1, "ask": 209.12}}
        return F.check_positions(data, ticker, {"p1": prev or {}})

    def test_settings(self):
        self.assertFalse(F.NOTIFY_POSITION_TO_LINE, "OCO運用なので利確/損切りはLINEに送らない")
        self.assertTrue(F.NOTIFY_BASIS_TO_LINE)

    def test_weakened(self):
        self.view = {"1hour": 0, "4hour": -1}
        mail, line, adv, ev = self._run({"basis": "full"})
        self.assertEqual(len(line), 1)
        self.assertEqual(line[0][0], "basis")
        self.assertIn("根拠が弱まった", line[0][1])
        self.assertEqual(adv["p1"]["basis"], "weak")
        self.assertIn(("basis_weak", "GBP_JPY"), ev)

    def test_not_repeated_while_unchanged(self):
        self.view = {"1hour": 0, "4hour": -1}
        mail, line, adv, ev = self._run({"basis": "weak"})
        self.assertEqual(line, [])
        self.assertEqual(mail, [])

    def test_gone_when_a_timeframe_turns_against(self):
        self.view = {"1hour": 1, "4hour": -1}
        mail, line, adv, ev = self._run({"basis": "weak"})
        self.assertIn("根拠がなくなった", line[0][1])

    def test_back(self):
        mail, line, adv, ev = self._run({"basis": "gone"})
        self.assertIn("根拠が戻った", line[0][1])
        mail, line, adv, ev = self._run({"basis": "full"})
        self.assertEqual(line, [], "揃ったままなら何も送らない")

    def test_only_mtf_positions(self):
        self.view = {"1hour": 1, "4hour": 1}
        mail, line, adv, ev = self._run({"basis": "full"}, mode="day")
        self.assertEqual(line, [])

    def test_the_state_survives_to_the_next_run(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"basis": op.get("basis")', src, "前回の状態を読まないと毎回送ってしまう")
        self.assertIn('"basis":adv.get("basis")', src, "状態をstatus.jsonに残していない")



class BasisAlertRunTest(RunTestCase):
    """5分ごとの本番処理(main)を通して、根拠の変化がLINEに届き、次の回には繰り返さないこと。"""

    def test_main_sends_once_then_stays_quiet(self):
        self.write(F.POSITIONS_FILE, {"positions": [
            {"id": "m1", "symbol": "GBP_JPY", "side": "short", "entry": 208.9, "lot": 1000,
             "tp_pips": 49.1, "sl_pips": 30.7, "status": "open", "mode": "mtf", "auto_set": True}]})
        self.write(F.MODE_FILE, {"mode": "mtf"})
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda sym: {"1hour": 0, "4hour": -1, "aligned": 0, "label": "1h→レンジ / 4h↓下降"}
        # 前回は「揃っていた」状態だったとする
        self.write(F.STATUS_FILE, {"open_positions": [{"id": "m1", "basis": "full"}]})
        F.main()
        hits = [t for t in self.sent["line"] if "根拠が弱まった" in t]
        self.assertEqual(len(hits), 1, self.sent["line"])
        self.assertIn("GBP_JPY", hits[0])
        op = [x for x in self.status()["open_positions"] if x["id"] == "m1"][0]
        self.assertEqual(op["basis"], "weak")
        # 次の回：状態が同じなら送らない
        self.sent["line"].clear(); self.reset_caches()
        F.main()
        self.assertFalse([t for t in self.sent["line"] if "根拠" in t], self.sent["line"])



class TradeReviewTest(unittest.TestCase):
    """記録簿の取引を、OCO(記録されたTP/SL)で1分足に当てて答え合わせすること。"""

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import review_trades
        self.R = review_trades
        t0 = self.R._ts_jst("2026-10-01 10:00:30")
        self.s = (int(t0.timestamp()) // 60 + 1) * 60000
        self.e = {"symbol": "USD_JPY", "side": "買", "entry": 150.0, "tp_pips": 20, "sl_pips": 10,
                  "logged_at": "2026-10-01 10:00:30", "mode": "mtf"}

    def _r(self, e, bars):
        return self.R.replay(e, bars_fn=lambda *a: bars)

    def test_run_then_stop_is_counted_as_a_loss_that_had_run(self):
        s = self.s
        got = self._r(self.e, [(s, 150.07, 149.99, 150.05), (s + 60000, 150.06, 149.89, 149.9)])
        self.assertEqual(got["result"], "sl")
        self.assertEqual(got["mfe"], 0.7)

    def test_both_in_one_bar_counts_as_stop(self):
        got = self._r(self.e, [(self.s, 150.25, 149.85, 150.0)])
        self.assertEqual(got["result"], "sl")

    def test_ignores_moves_before_the_entry(self):
        got = self._r(self.e, [(self.s - 60000, 150.30, 149.80, 150.0), (self.s, 150.21, 149.95, 150.2)])
        self.assertEqual(got["result"], "tp")
        self.assertEqual(got["r"], 2.0)

    def test_short_uses_the_ask(self):
        e = dict(self.e, side="売")
        # 売りのSLは150.10。BIDの高値150.099でもASK(＋0.2pips)では届いている
        got = self._r(e, [(self.s, 150.099, 149.95, 150.0)])
        self.assertEqual(got["result"], "sl")

    def test_alt_exits_on_the_same_path(self):
        s = self.s
        # +0.6R まで伸びてからSL → 建値ストップなら0、+0.8Rは届いていないので-1
        got = self._r(self.e, [(s, 150.06, 149.99, 150.05), (s + 60000, 150.05, 149.89, 149.9)])
        self.assertEqual(got["alt"]["be05"], 0.0)
        self.assertEqual(got["alt"]["be08"], -1.0)

    def test_sessions_match_the_backtest(self):
        self.assertEqual(F.session_of_hour(16), "欧州(15-21)")
        self.assertEqual(F.session_of_hour(23), "NY(21-6)")
        self.assertEqual(F.session_of_hour(3), "NY(21-6)")
        self.assertEqual(F.session_of_hour(10), "東京(9-15)")
        self.assertEqual(F.session_of_hour(7), "早朝(6-9)")

    def test_summary_by_month(self):
        s = self.s
        bars = [(s, 150.21, 149.95, 150.2)]
        rv = self.R.run([self.e, dict(self.e, logged_at="2026-08-01 10:00:30")], bars_fn=lambda *a: bars)
        self.assertEqual(list(rv["by"]["month"]), ["2026-10"], "9月より前の記録を混ぜている")
        self.assertEqual(rv["all"]["sum_r"], 2.0)



class SessionBlockTest(RunTestCase):
    """デイのNY時間(21〜6時)は新規の合図を出さない。サーバーと画面で同じ判定にする。"""

    def setUp(self):
        super().setUp()
        F.SESSION_BLOCK = {"day": {"NY(21-6)": "NY時間(21〜6時)のデイは見送り"}}
        self.addCleanup(setattr, F, "session_of_hour", F.__dict__["session_of_hour"])

    def _force(self, sess):
        F.session_of_hour = lambda h: sess

    def test_day_signal_is_skipped_in_ny_hours(self):
        self._force("NY(21-6)")
        self.write(F.POSITIONS_FILE, {"positions": []})
        self.addCleanup(setattr, F, "entry_side", F.entry_side)
        F.entry_side = lambda sym, total, rv, th, aligned=None, pullback=None: "買い" if sym == "USD_JPY" else None
        self.addCleanup(setattr, F, "spread_blocks_entry", F.spread_blocks_entry)
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.main()
        p = [x for x in self.status()["pairs"] if x["symbol"] == "USD_JPY"][0]
        self.assertIsNone(p["signal"])
        self.assertIn("NY時間", p["skip_reason"])
        self.assertFalse([t for t in self.sent["line"] if "エントリー目安" in t])

    def test_other_sessions_and_modes_are_untouched(self):
        self._force("欧州(15-21)")
        self.assertIsNone(F.session_block_reason("day"))
        self._force("NY(21-6)")
        self.assertIsNone(F.session_block_reason("mtf"))
        self.assertIsNone(F.session_block_reason("swing"))

    def test_sub_mode_day_is_skipped_too(self):
        self._force("NY(21-6)")
        self.addCleanup(setattr, F, "score_pair", F.__dict__["score_pair"])
        F.score_pair = lambda sym, oh: {"price": 154.0, "adx": 45.0, "rsi": 60.0, "score": 0.55,
                                        "tp_pips": 24.0, "sl_pips": 15.0, "side": "買い", "tech": 0.5, "fund": 0.1}
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        parts, _ = F.sub_mode_signals({"positions": []}, subs=[{"mode": "day", "filter": "adx40"}])
        self.assertEqual(parts, [])

    def test_dashboard_matches_the_server(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("const SESSION_BLOCK_JS=")
        j = src.index("function renderSessionBlock(){", i)
        k = src.index("function sessionBlockReason(mode,ms){", j)
        body = src[i:j] + src[k:src.index("|null; }", k) + len("|null; }")]
        script = body + "\nvar o={};for(var h=0;h<24;h++){o[h]=[!!sessionBlockReason('day',Date.UTC(2026,9,12,h-9,30)),!!sessionBlockReason('mtf',Date.UTC(2026,9,12,h-9,30))];}console.log(JSON.stringify(o));"
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        js = json.loads(out.stdout)
        F.session_of_hour = F.__dict__["session_of_hour"]
        for h in range(24):
            t = datetime.datetime(2026, 10, 12, h, 30, tzinfo=F.JST)
            py_day = bool(F.SESSION_BLOCK.get("day", {}).get(F.session_of_hour(h)))
            self.assertEqual(js[str(h)][0], py_day, f"{h}時 デイの判定が画面とサーバーで違う")
            self.assertFalse(js[str(h)][1])
        self.assertIn('"day": {"NY(21-6)"', open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8").read())



class SwingTechJudgeTest(unittest.TestCase):
    """スイングの向きは tech で決める。サーバー・1年検証・画面が同じ点数を見ること。"""

    def test_params_match(self):
        self.assertEqual(F.PARAMS["swing"].get("judge"), "tech")
        for m in ("day", "mtf", "scalp"):
            self.assertIsNone(F.PARAMS[m].get("judge"), f"{m} まで変えている（検証で良くならなかった）")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("th:0.45,slm:1.8,tsr:1.8,days:20,cap:1000,judge:'tech'}", src)

    def test_a_negative_tech_sells_in_swing(self):
        with F.use_mode("swing"):
            self.assertEqual(F.judge_value({"tech": -0.6, "total": 0.005}), -0.6)
            self.assertEqual(F.entry_side("USD_JPY", F.judge_value({"tech": -0.6, "total": 0.005}), 40.0, F.P["th"]), "売り")
        with F.use_mode("day"):
            self.assertEqual(F.judge_value({"tech": -0.6, "total": 0.005}), 0.005)

    def test_every_dashboard_side_uses_the_judge(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotRegex(src, r"side=total>=P\.th", "画面のどこかがまだ total で向きを決めている")
        self.assertIn("entrySide(judgeVal(P,tech,total),rv,P,_al)", src)



class ProfitLockTest(unittest.TestCase):
    """保有中の「利益を守る」合図。モードごとに1年検証で選んだルールで、SLを動かす価格を知らせる。"""

    P = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 150.0, "sl_pips": 20.0, "tp_pips": 32.0}

    def _info(self, cur):
        return {"symbol": "USD_JPY", "entry": 150.0, "current": cur, "pips": round((cur - 150) * 100, 1), "yen": 0}

    def test_rules_per_mode(self):
        self.assertEqual(F.EXIT_RULE, {"mtf": "advice", "day": "be05_trail", "swing": "be05_trail"})
        self.assertIsNone(F.lock_stop_r("trail10", 0.9))
        self.assertEqual(F.lock_stop_r("trail10", 1.2), 0.7)
        self.assertEqual(F.lock_stop_r("be05", 0.5), 0.0)
        self.assertIsNone(F.lock_stop_r("be05", 0.4))

    def test_trail_tells_the_price_and_steps_up_only(self):
        # +1.2R(150.24)まで伸びて、今は150.20 → SLを +0.7R = 150.14 へ
        lock, msg = F.lock_message("trail10", None, self.P, self._info(150.20), "long", "day", 150.24)
        self.assertEqual(lock, 0.7)
        self.assertIn("150.14", msg)
        self.assertIn("🔒 利益を守る", msg)
        # 少しだけ伸びた（+1.3R）→ 0.3R上がっていないので送らない
        lock2, msg2 = F.lock_message("trail10", lock, self.P, self._info(150.25), "long", "day", 150.26)
        self.assertIsNone(msg2); self.assertEqual(lock2, 0.7)
        # +1.6R → +1.1R(150.22) へ。0.4R上がったので送る
        lock3, msg3 = F.lock_message("trail10", lock, self.P, self._info(150.30), "long", "day", 150.32)
        self.assertEqual(lock3, 1.1); self.assertIn("150.22", msg3)

    def test_swing_combination_moves_to_breakeven_then_trails(self):
        # +0.6R → 建値へ（プラスマイナスゼロと明記する）
        lock, msg = F.lock_message("be05_trail", None, self.P, self._info(150.11), "long", "swing", 150.12)
        self.assertEqual(lock, 0.0)
        self.assertIn("プラスマイナスゼロ", msg)
        # +1.4R(150.28)まで伸びた → +0.9R(150.18) へ。前回(建値)より0.9R上がるので送る
        lock2, msg2 = F.lock_message("be05_trail", lock, self.P, self._info(150.26), "long", "swing", 150.28)
        self.assertEqual(lock2, 0.9)
        self.assertIn("150.18", msg2)
        # 少し伸びただけ(+1.5R)なら、まだ0.3R上がっていないので送らない
        lock3, msg3 = F.lock_message("be05_trail", lock2, self.P, self._info(150.29), "long", "swing", 150.30)
        self.assertIsNone(msg3)

    def test_short_side_and_breakeven(self):
        p = dict(self.P, side="short")
        lock, msg = F.lock_message("be05", None, p, self._info(149.88), "short", "swing", 149.88)
        self.assertEqual(lock, 0.0)
        self.assertIn("150.0", msg)
        self.assertIn("建値", msg)

    def test_silent_when_price_already_fell_back(self):
        # +0.6Rまで伸びたが、今は建値より下 → 今さら建値ストップを勧めても即決済になる
        lock, msg = F.lock_message("be05", None, self.P, self._info(149.98), "long", "swing", 150.12)
        self.assertIsNone(msg)
        self.assertIsNone(lock, "送っていないのに送った扱いにすると、戻った時に二度と送らない")


class ProfitLockRoutingTest(PositionAlertsToLineTest):
    """check_positions を通して、day は🔒、mtf は早めの🎯/🛑だけがLINEに乗ること。"""

    def test_day_lock_goes_to_line_once(self):
        F.position_pl = lambda p, t: {"symbol": p["symbol"], "side": p["side"], "entry": 150.0,
                                      "current": 150.22, "pips": 22.0, "yen": 220}
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "watch", "label": "🟡 様子見",
                                                        "reason": "明確なサインなし", "mfe": 150.24}
        data = {"positions": [{"id": "d1", "symbol": "USD_JPY", "side": "long", "entry": 150.0,
                               "sl_pips": 20.0, "status": "open", "mode": "day"}]}
        ticker = {"USD_JPY": {"bid": 150.22, "ask": 150.222}}
        mail, line, adv, ev = F.check_positions(data, ticker, {"d1": {}})
        self.assertEqual([k for k, _ in line], ["exit"])
        self.assertEqual(adv["d1"]["lock_r"], 0.7)
        mail, line, adv, ev = F.check_positions(data, ticker, {"d1": {"lock_r": 0.7}})
        self.assertEqual(line, [], "同じ位置で二度送っている")

    def test_mtf_early_take_goes_to_line_but_tp_touch_does_not(self):
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "take", "label": "🎯 利確推奨",
                                                        "reason": "上位足が逆向き", "mfe": None}
        mail, line, adv, ev = self._run({"basis": "full", "adv_level": "watch"})
        self.assertIn("exit", [k for k, _ in line])
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "take", "label": "🎯 利確推奨",
                                                        "reason": "TP接触", "mfe": None, "touched": True}
        mail, line, adv, ev = self._run({"basis": "full", "adv_level": "watch"})
        self.assertNotIn("exit", [k for k, _ in line], "OCOで済むTP接触をLINEに送っている")



class ProfitLockRunTest(RunTestCase):
    def test_main_sends_lock_to_line(self):
        self.write(F.MODE_FILE, {"mode": "mtf"})
        self.write(F.POSITIONS_FILE, {"positions": [
            {"id": "d9", "symbol": "USD_JPY", "side": "long", "entry": 100.0, "lot": 1000,
             "tp_pips": 32.0, "sl_pips": 20.0, "status": "open", "mode": "day", "auto_set": True}]})
        # 建値はモックの現在値よりずっと下（=大きな含み益）。最高値は今の値段にしておく
        self.addCleanup(setattr, F, "position_advice", F.__dict__["position_advice"])
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "watch", "label": "🟡 様子見",
                                                        "reason": "明確なサインなし",
                                                        "mfe": t[p["symbol"]]["bid"]}
        F.main()
        locks = [t for t in self.sent["line"] if "🔒 利益を守る" in t]
        self.assertEqual(len(locks), 1, self.sent["line"])
        op = [x for x in self.status()["open_positions"] if x["id"] == "d9"][0]
        self.assertIsNotNone(op.get("lock_r"))



class LinePendingTest(RunTestCase):
    """LINEに送れなかった🔒・根拠の変化は控えておき、次の回に送り直すこと。"""

    def setUp(self):
        super().setUp()
        for name in ("position_advice", "position_pl", "mtf_view", "score_pair"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        self.addCleanup(setattr, F, "LINE_ENABLED", F.LINE_ENABLED)
        self.real_quota = F.check_line_quota
        self.addCleanup(setattr, F, "check_line_quota", F.check_line_quota)
        F.check_line_quota = lambda token=None: None
        os.environ["LINE_CHANNEL_ACCESS_TOKEN"] = "x"
        self.addCleanup(os.environ.pop, "LINE_CHANNEL_ACCESS_TOKEN", None)
        self.write(F.MODE_FILE, {"mode": "mtf"})
        self.write(F.POSITIONS_FILE, {"positions": [
            {"id": "s1", "symbol": "USD_JPY", "side": "long", "entry": 100.0, "lot": 1000,
             "tp_pips": 36.0, "sl_pips": 20.0, "status": "open", "mode": "swing", "auto_set": True}]})
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "watch", "label": "🟡 様子見",
                                                        "reason": "明確なサインなし",
                                                        "mfe": t[p["symbol"]]["bid"]}

    def test_failed_send_is_kept_and_resent(self):
        sent = []
        def send(text):
            sent.append(text); return len(sent) > 1          # 1回目は拒否(429)、2回目から成功
        F.notify_line = send
        F.main()
        self.assertEqual(len(sent), 1)
        self.assertIn("🔒 利益を守る", sent[0])
        kept = F.load_line_pending()
        self.assertEqual(len(kept), 1, "送れなかった🔒を控えていない")
        # 次の回：状態は進んでいるので新しい🔒は出ないが、控えを送り直す
        self.reset_caches()
        F.main()
        self.assertEqual(len(sent), 2)
        self.assertIn("再送", sent[1])
        self.assertIn("🔒 利益を守る", sent[1])
        self.assertEqual(F.load_line_pending(), [], "送れたのに控えが残っている")
        # さらに次の回：もう何も送らない
        self.reset_caches()
        F.main()
        self.assertEqual(len(sent), 2)

    def test_deleted_position_is_not_resent_and_file_is_kept(self):
        """2026-12-01: 建玉を消した後も同じ🔒の再送が5分ごとに届いた。控えは建玉が無ければ捨てる。
           送り終えても控えのファイルは消さない（消すと Actions が状態を保存できなくなった）。"""
        sent = []
        F.notify_line = lambda text: (sent.append(text), len(sent) > 1)[1]
        F.main()
        self.assertEqual(len(F.load_line_pending()), 1)
        self.write(F.POSITIONS_FILE, {"positions": []})          # 建玉を削除
        self.reset_caches()
        F.main()
        self.assertFalse(any("再送" in t for t in sent[1:]), "削除した建玉の🔒を再送している")
        self.reset_caches()
        F.save_line_pending([])
        self.assertTrue(os.path.exists(F.LINE_PENDING_FILE), "控えのファイルを消している")
        self.assertEqual(F.load_line_pending(), [])

    def test_pending_matches_long_short(self):
        pos = [{"symbol": "AUD_JPY", "side": "short", "status": "open"}]
        self.assertTrue(F.pending_still_held("🔒 利益を守る [swing] AUD_JPY (売り)", pos))
        self.assertFalse(F.pending_still_held("🔒 利益を守る [swing] AUD_JPY (買い)", pos))
        self.assertFalse(F.pending_still_held("🔒 利益を守る [swing] AUD_JPY (売り)",
                                              [dict(pos[0], status="closed")]))

    def test_old_items_are_dropped(self):
        old = int(datetime.datetime.now(F.JST).timestamp()) - (F.LINE_PENDING_TTL_MIN + 5) * 60
        F.save_line_pending([{"text": "古い🔒", "at": old}])
        self.assertEqual(F.load_line_pending(), [])

    def test_quota_warning(self):
        class R:
            def __init__(self, j): self._j = j
            def json(self): return self._j
        real = F.requests.get
        self.addCleanup(setattr, F.requests, "get", real)
        F.requests.get = lambda url, **k: R({"type": "limited", "value": 200} if url.endswith("/quota")
                                            else {"totalUsage": 170})
        self.real_quota("tok")
        self.assertTrue([w for w in F._WARNINGS if w.get("tag") == "line-quota"])
        F._WARNINGS.clear()
        F.requests.get = lambda url, **k: R({"type": "limited", "value": 200} if url.endswith("/quota")
                                            else {"totalUsage": 50})
        self.real_quota("tok")
        self.assertFalse([w for w in F._WARNINGS if w.get("tag") == "line-quota"])



class AppPolishTest(unittest.TestCase):
    """見た目の仕上げ層が、画面側の目印（クラス・属性）と対になっていること。"""

    def setUp(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            self.src = f.read()

    def test_hooks_exist_in_the_markup(self):
        self.assertIn('<span class="bt">FX ナビゲーター</span>', self.src)
        self.assertIn("data-sig=\"${p.signal==='買い'?'buy':(p.signal==='売り'?'sell':'none')}\"", self.src)
        self.assertIn('<nav class="dock" aria-label="画面の切り替え">', self.src)

    def test_polish_css_uses_them(self):
        css = self.src[self.src.index("仕上げ層"):self.src.index("</style>", self.src.index("仕上げ層"))]
        for sel in (".card[data-sig=buy]", ".card[data-sig=sell]", ".brand .bt", ".fab{", "#modesw"):
            self.assertIn(sel, css)
        self.assertIn("prefers-reduced-motion", css, "動きを減らす設定に対応していない")

    def test_pair_card_signal_attribute_matches_the_badge(self):
        # 買い→buy / 売り→sell / それ以外→none。バッジ表示と同じ条件で決めている
        self.assertEqual(self.src.count("data-sig=\"${p.signal"), 1)



class ToolsPolishTest(unittest.TestCase):
    """ツール画面にも、ダッシュボードと同じ仕上げ層があること。"""

    def test_polish_layer_present(self):
        with open(os.path.join(ROOT, "tools.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("仕上げ層")
        css = src[i:src.index("</style>", i)]
        for sel in ("a.back", ".sec::before", ".kpi", ".bgo", "body::before", "prefers-reduced-motion"):
            self.assertIn(sel, css)
        self.assertIn("--gold:#38d6f5", css, "ダッシュボードと色がずれている")


class OldPeriodTest(unittest.TestCase):
    """まだ使っていない過去の10年で確かめる検証（事前登録の判定・過去の期間の取得・未来を見ないこと）。"""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import backtest as B, dukascopy as D
        cls.B, cls.D = B, D

    @staticmethod
    def _sm(n, avg, sd, h1, h2):
        se = sd / n ** 0.5
        a = {"n": n, "avg_r": avg, "sd": sd, "ci_lo": round(avg - 1.96 * se, 3), "ci_hi": round(avg + 1.96 * se, 3)}
        from backtest import long_verdict
        out = {"all": a, "first_half": {"avg_r": h1}, "second_half": {"avg_r": h2}, "by_side": {}, "by_year": {}}
        out["verdict"] = long_verdict(a, out["first_half"], out["second_half"])
        return out

    def _hist5(self, recent):
        return {m: {"symbols": {s: {"advice": {"all": {"n": 1000, "avg_r": v, "sd": 1.2}}}
                                for s, v in syms.items()}} for m, syms in recent.items()}

    def test_primary_needs_ci_above_zero_and_both_halves(self):
        J = self.B.judge_old
        good = {"swing": {"USD_JPY": self._sm(2000, 0.09, 1.2, 0.08, 0.10)}}
        self.assertTrue(J(good, {})["primary"]["confirmed"])
        half = {"swing": {"USD_JPY": self._sm(2000, 0.09, 1.2, 0.20, -0.02)}}
        self.assertFalse(J(half, {})["primary"]["confirmed"], "後半がマイナスでも確定にしている")
        weak = {"swing": {"USD_JPY": self._sm(2000, 0.03, 1.2, 0.03, 0.03)}}
        self.assertFalse(J(weak, {})["primary"]["confirmed"], "95%区間が0をまたいでいるのに確定にしている")

    def test_secondary_uses_holm_and_needs_recent_plus(self):
        J = self.B.judge_old
        cells = {"day": {"USD_JPY": self._sm(8000, 0.06, 1.2, 0.05, 0.07),       # 強い（z≈4.5）
                         "EUR_JPY": self._sm(2000, 0.055, 1.2, 0.05, 0.06)},      # 単独なら p≈0.02、12回ぶんでは届かない
                "mtf": {"GBP_JPY": self._sm(8000, 0.06, 1.2, 0.05, 0.07)}}        # 強いが直近5年はマイナス
        for m in ("day", "mtf", "swing"):
            for s in ("AUD_JPY", "USD_JPY"):
                cells.setdefault(m, {}).setdefault(s, self._sm(2000, 0.0, 1.2, 0.0, 0.0))
        r = J(cells, self._hist5({"day": {"USD_JPY": 0.02, "EUR_JPY": 0.02}, "mtf": {"GBP_JPY": -0.01}}))
        self.assertEqual(r["confirmed"], ["day/USD_JPY"])
        self.assertLess(r["cells"]["day/EUR_JPY"]["p"], 0.05)
        self.assertGreater(r["cells"]["day/EUR_JPY"]["p_holm"], 0.05, "試した数のぶん厳しくしていない")
        self.assertFalse(r["cells"]["mtf/GBP_JPY"]["confirmed"], "直近5年がマイナスでも確定にしている")
        self.assertEqual(r["tests"], len(r["cells"]))

    def test_holm_is_monotone(self):
        h = self.B._holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertAlmostEqual(h["a"], 0.03); self.assertAlmostEqual(h["c"], 0.06); self.assertAlmostEqual(h["b"], 0.06)

    def test_pool_two_periods(self):
        p = self.B._pool({"n": 100, "avg_r": 0.1, "sd": 1.0}, {"n": 100, "avg_r": 0.1, "sd": 1.0})
        self.assertAlmostEqual(p["avg_r"], 0.1); self.assertEqual(p["n"], 200)

    def test_preregistered_period_is_before_the_5_year_window(self):
        self.assertLess(self.B.OLD_TO, datetime.date(2021, 11, 29))
        self.assertGreaterEqual((self.B.OLD_TO - self.B.OLD_FROM).days, 3650)

    def test_fetching_a_past_range_does_not_refetch(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        jobs, a, b = self.D.missing_jobs(symbols=["USD_JPY"], start=datetime.date(2012, 1, 2), end=datetime.date(2012, 1, 8))
        self.assertEqual((a, b), (datetime.date(2012, 1, 2), datetime.date(2012, 1, 8)))
        days = sorted(d for _, d in jobs)
        self.assertEqual(days[0], datetime.date(2012, 1, 2)); self.assertEqual(days[-1], datetime.date(2012, 1, 8))
        self.assertNotIn(datetime.date(2012, 1, 7), days, "土曜（休場）まで取りに行っている")

    def _ms(self, d, h=10):
        return int(datetime.datetime(d.year, d.month, d.day, h, tzinfo=F.JST).timestamp() * 1000)

    def test_cluster_ci_is_wider_when_pairs_move_together(self):
        import random
        rnd = random.Random(1)
        rows = []
        d = datetime.date(2005, 1, 3)
        for w in range(300):
            shock = rnd.gauss(0.0, 1.0)
            for k in range(4):                                  # 同じ週に4通貨が同じ向きに動く
                rows.append((self._ms(d + datetime.timedelta(days=7 * w), 10 + k), 0.02 + shock + rnd.gauss(0, 0.2)))
        c = self.B.cluster_summary(rows)
        self.assertEqual(c["clusters"], 300)
        self.assertGreater(c["se"], 1.6 * c["se_naive"], "同時に動く取引を別々の証拠として数えている")

    def test_old2_needs_cluster_ci_and_both_halves(self):
        d0 = datetime.date(2004, 1, 5)
        mk = lambda w, r: ("USD_JPY", self._ms(d0 + datetime.timedelta(days=7 * w)), "買い", r, 0.03)
        good = [mk(w, 1.53 if w % 2 else -0.87) for w in range(400)]           # 控除後 平均 +0.30
        self.assertTrue(self.B.judge_old2(good)["confirmed"])
        late_bad = [mk(w, (1.53 if w % 2 else -0.87) if w < 200 else (0.8 if w % 2 else -1.0)) for w in range(400)]
        r = self.B.judge_old2(late_bad)
        self.assertLess(r["second_half"]["avg_r"], 0)
        self.assertFalse(r["confirmed"], "後半がマイナスでも確定にしている")
        self.assertFalse(self.B.judge_old2([])["confirmed"])

    def test_merge_old2_writes_result_and_keeps_other_keys(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        tgt = os.path.join(d, "bt.json")
        with open(tgt, "w", encoding="utf-8") as f:
            json.dump({"hist5": {"x": 1}}, f)
        d0 = datetime.date(2004, 1, 5); parts = []
        for k, sym in enumerate(("USD_JPY", "EUR_JPY")):
            tr = [[sym, self._ms(d0 + datetime.timedelta(days=7 * w)), "買い", 1.0 if (w + k) % 2 else -0.6, 0.03] for w in range(50)]
            pth = os.path.join(d, f"p{k}.json")
            with open(pth, "w", encoding="utf-8") as f:
                json.dump({"mode": "swing", "symbols": [sym], "days_covered": {sym: 400}, "trades": tr}, f)
            parts.append(pth)
        self.B.merge_old2(parts, tgt)
        with open(tgt, encoding="utf-8") as f:
            bt = json.load(f)
        self.assertEqual(bt["hist5"], {"x": 1})
        self.assertEqual(bt["oldtest2"]["all"]["n"], 100)
        self.assertEqual(set(bt["oldtest2"]["by_sym"]), {"USD_JPY", "EUR_JPY"})

    def test_old2_period_is_before_the_first_old_period(self):
        self.assertLessEqual(self.B.OLD2_TO, self.B.OLD_FROM)
        self.assertEqual(self.B.OLD2_MODE, "swing")

    def test_stats_end_moves_the_window_and_sees_no_future(self):
        asked = []
        saved = F.klines_day
        self.addCleanup(setattr, F, "klines_day", saved)
        self.addCleanup(setattr, F, "STATS_END", None)
        F.klines_day = lambda sym, d, interval=None: (asked.append(d), {})[1]
        F.STATS_END = datetime.date(2015, 6, 30)
        F.get_ohlc_hist_timed("USD_JPY", 10, 10 ** 8)
        self.assertEqual(max(asked), "20150630")
        self.assertTrue(all(d <= "20150630" for d in asked), "終わりの日より後の足を取りに行っている")
        asked.clear(); F.STATS_END = None
        F.get_ohlc_hist_timed("USD_JPY", 2, 10 ** 8)
        self.assertEqual(max(asked), datetime.datetime.now(F.JST).strftime("%Y%m%d"))


class GotobiTest(unittest.TestCase):
    """五十日（ごとび）の仲値に向けたドル買いの検証（事前登録の判定・日付のずらし方・価格の取り方）。"""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import gotobi as G
        cls.G = G

    @staticmethod
    def off_with(*hol):
        hs = set(hol)
        return lambda d: d.weekday() >= 5 or d in hs or (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)

    def test_gotobi_days_shift_back_over_weekends_and_holidays(self):
        D = datetime.date
        off = self.off_with(D(2024, 2, 23))                      # 天皇誕生日（金）
        g = self.G.gotobi_days(D(2024, 2, 1), D(2024, 3, 31), off)
        self.assertIn(D(2024, 2, 5), g)
        self.assertIn(D(2024, 2, 22), g, "25日(日)→23日(祝)→22日(木) にずらしていない")
        self.assertNotIn(D(2024, 2, 23), g)
        self.assertIn(D(2024, 2, 29), g, "月末日を入れていない")
        self.assertIn(D(2024, 3, 29), g, "31日(日)→29日(金) にずらしていない")
        self.assertEqual(len(g), len(set(g)))
        g2 = self.G.gotobi_days(D(2024, 12, 1), D(2025, 1, 10), off)
        self.assertIn(D(2024, 12, 30), g2, "月末(12/31 銀行休業)を30日にずらしていない")
        self.assertIn(D(2024, 12, 13), g2, "15日(日)→13日(金) にずらしていない")
        self.assertIn(D(2024, 12, 25), g2)
        self.assertNotIn(D(2025, 1, 3), g2)

    def test_stress_break_even_premium_and_year_end(self):
        """事前登録（2026-12-20）のコスト耐性・上乗せ・年末年始が、決めた式どおりに出るか。"""
        D, G = datetime.date, self.G
        self.assertTrue(G.in_year_end(D(2024, 12, 24)) and G.in_year_end(D(2025, 1, 7)))
        self.assertFalse(G.in_year_end(D(2024, 12, 23)) or G.in_year_end(D(2025, 1, 8)))
        self.assertTrue(G.in_year_end(D(2024, 12, 30), wide=False))
        self.assertFalse(G.in_year_end(D(2024, 12, 25), wide=False))
        j = {"all": {"avg_pips": 2.9, "ci_lo": 1.9}, "first_half": {"avg_pips": 2.7},
             "second_half": {"avg_pips": 3.1}, "recent5": {"avg_pips": 3.6}}
        self.assertEqual(G.break_even(j), {"zero_avg": 2.9, "lose_confirm": 1.9})
        rows = [(D(2010, 1, 5), 3.0), (D(2020, 1, 5), 1.0)]
        self.assertEqual(G._shift(rows, 0.5), [(D(2010, 1, 5), 2.5), (D(2020, 1, 5), 0.5)])
        g = [(D(2004 + i, 1, 5), 3.0 + (i % 3)) for i in range(20)]
        c = [(D(2004 + i, 1, 6), 0.5 + (i % 3)) for i in range(20)]
        pr = G.premium(g, c)
        self.assertAlmostEqual(pr["all"]["diff"], 2.5, places=3)
        self.assertTrue(pr["confirmed"])
        self.assertFalse(G.premium(c, g)["confirmed"])

    class Src:
        def __init__(self, px):
            self.px = px                                          # {(date, (h, m)): 価格}

        def minutes(self, sym, u):
            out = []
            for (d, hm), p in self.px.items():
                t = datetime.datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
                if t.astimezone(datetime.timezone.utc).date() == u:
                    out.append((int(t.timestamp() * 1000), p, p, p, p, 1.0))
            return out

    def test_trade_buys_at_8_and_sells_at_955_after_cost(self):
        d = datetime.date(2024, 2, 5)
        src = self.Src({(d, (8, 0)): 150.00, (d, (9, 55)): 150.10})
        self.assertAlmostEqual(self.G.trade(src, d), 10 - 0.2)
        src2 = self.Src({(d, (7, 57)): 150.00, (d, (9, 52)): 149.95})   # その分が無い → 5分前までの足
        self.assertAlmostEqual(self.G.trade(src2, d), -5 - 0.2)
        self.assertIsNone(self.G.trade(self.Src({(d, (7, 50)): 150.0, (d, (9, 55)): 150.1}), d))

    def test_judge_needs_all_three_conditions(self):
        D = datetime.date
        mk = lambda start, n, f: [(start + datetime.timedelta(days=7 * k), f(k)) for k in range(n)]
        good = mk(D(2004, 1, 5), 1200, lambda k: 3.0 if k % 2 else -1.0)            # 平均 +1
        self.assertTrue(self.G.judge(good)["confirmed"])
        dead_now = [(d, x if d < self.G.RECENT_FROM else -1.5) for d, x in good]
        self.assertFalse(self.G.judge(dead_now)["confirmed"], "直近5年がマイナスでも確定にしている")
        noisy = mk(D(2004, 1, 5), 1200, lambda k: 20.3 if k % 2 else -20.0)
        self.assertFalse(self.G.judge(noisy)["confirmed"], "95%区間が0をまたいでいるのに確定にしている")

    def test_run_counts_gotobi_and_control_separately(self):
        D = datetime.date
        px = {}
        d = D(2024, 3, 1)
        while d <= D(2024, 3, 31):
            px[(d, (8, 0))] = 150.0; px[(d, (9, 55))] = 150.05
            d += datetime.timedelta(days=1)
        off = self.off_with()
        r = self.G.run(self.Src(px), off, D(2024, 3, 1), D(2024, 3, 31))
        self.assertEqual(r["gotobi_days"], 6)                      # 5, 8(10日は日曜), 15, 20, 25, 29(31日は日曜)
        self.assertEqual(r["all"]["n"], 6)
        self.assertEqual(r["control"]["n"], 21 - 6)
        self.assertAlmostEqual(r["all"]["avg_pips"], 5 - 0.2)

    def _src_path(self, d, path):
        """path = [(h, m, 始値, 安値)] の1分足"""
        J = datetime.timezone(datetime.timedelta(hours=9))
        class S:
            def minutes(_, sym, u):
                out = []
                for h, m, o, lo in path:
                    t = datetime.datetime(d.year, d.month, d.day, h, m, tzinfo=J)
                    if t.astimezone(datetime.timezone.utc).date() == u:
                        out.append((int(t.timestamp() * 1000), o, max(o, lo), lo, o, 1.0))
                return out
        return S()

    def test_stop_fills_at_stop_or_at_a_gapped_open(self):
        d = datetime.date(2024, 3, 5)
        src = self._src_path(d, [(8, 0, 150.00, 150.00), (8, 30, 149.90, 149.60), (9, 55, 150.20, 150.20)])
        x, mae = self.G.trade_with_stop(src, d, 30)
        self.assertAlmostEqual(x, -30 - 0.2); self.assertAlmostEqual(mae, 40)
        x2, _ = self.G.trade_with_stop(src, d, None)
        self.assertAlmostEqual(x2, 20 - 0.2, msg="損切りなしなら 9:55 まで持つ")
        gap = self._src_path(d, [(8, 0, 150.00, 150.00), (8, 30, 149.50, 149.40), (9, 55, 150.2, 150.2)])
        x3, _ = self.G.trade_with_stop(gap, d, 30)
        self.assertAlmostEqual(x3, -50 - 0.2, msg="窓を開けて下に始まった足を、損切り価格で約定させている")

    def test_oco_takes_profit_or_stops_or_exits_at_955(self):
        d = datetime.date(2024, 3, 5)
        G = self.G
        up = self._src_path(d, [(8, 0, 150.00, 150.00), (8, 20, 150.10, 150.05), (9, 55, 150.05, 150.05)])
        # 8:20 の足は高値が始値と同じ扱い（_src_path は high=max(o, low)）→ 150.10。TP10 は 150.00+0.002+0.10=150.102 に届かない
        self.assertAlmostEqual(G.trade_with_oco(up, d, 10, 30), 5 - 0.2, msg="TPに届いていないのに利確にしている")
        self.assertAlmostEqual(G.trade_with_oco(up, d, 5, 30), (150.10 - 150.00) / 0.01 - 0.2,
                               msg="TPを越えて始まった足は始値で（指値の売りは有利な側で約定）")
        down = self._src_path(d, [(8, 0, 150.00, 150.00), (8, 30, 149.90, 149.60), (9, 55, 150.2, 150.2)])
        self.assertAlmostEqual(G.trade_with_oco(down, d, 20, 30), -30 - 0.2)
        self.assertAlmostEqual(G.trade_with_oco(down, d, None, None), 20 - 0.2)

    def test_oco_preregistered(self):
        self.assertEqual((self.G.OCO_TPS, self.G.OCO_SL), ((10, 15, 20, 30, 50), 30))

    def test_lot_is_capped_by_5pct_and_by_25x(self):
        G = self.G
        self.assertEqual(G.lot_for(30, 90143, 155.0), 14000)      # 5%=4,507円 → 15,000通貨だが25倍の上限 14,000
        self.assertEqual(G.lot_for(50, 90143, 155.0), 9000)       # 4,507円 ÷ (50pips×0.01) = 9,014 → 9,000
        self.assertEqual(G.lot_for(120, 90143, 155.0), 3000)

    def test_choose_picks_the_most_yen_among_confirmed(self):
        ok = {"confirmed": True, "all": {"avg_pips": 2.0}}
        ng = {"confirmed": False, "all": {"avg_pips": 3.0}}
        vs = [{"stop": 30, "judge": ng, "worst_loss": 30}, {"stop": 50, "judge": ok, "worst_loss": 50},
              {"stop": 120, "judge": {"confirmed": True, "all": {"avg_pips": 2.9}}, "worst_loss": 120},
              {"stop": None, "judge": ok, "worst_loss": 400}]
        p = self.G.choose(vs, 90143, 155.0)
        self.assertEqual(p["stop"], 50, "勝ち確定でない候補を選んでいる、または円の期待値で比べていない")
        self.assertEqual(p["units"], 9000); self.assertAlmostEqual(p["yen_per_trade"], 180.0)

    def test_preregistered_settings(self):
        G = self.G
        self.assertEqual((G.ENTRY, G.EXIT, G.SPREAD_PIPS, G.SYM), ((8, 0), (9, 55), 0.2, "USD_JPY"))
        self.assertEqual((G.FROM, G.TO), (datetime.date(2003, 11, 28), datetime.date(2026, 11, 27)))


class AnomaliesTest(unittest.TestCase):
    """研究から持ってきた4つの仮説の検証（取引の向き・コスト・モメンタムの作り方・Holm法の判定）。"""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import anomalies as A
        cls.A = A

    class Src:
        J = datetime.timezone(datetime.timedelta(hours=9))

        def __init__(self, px):
            self.px = px                       # {(sym, date, (h, m)): 価格}

        def minutes(self, sym, u):
            out = []
            for (s, d, hm), p in self.px.items():
                t = datetime.datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=self.J)
                if s == sym and t.astimezone(datetime.timezone.utc).date() == u:
                    out.append((int(t.timestamp() * 1000), p, p, p, p, 1.0))
            return out

    def test_h1_buys_tokyo_and_h2_sells_new_york(self):
        d = datetime.date(2024, 3, 5)
        src = self.Src({("USD_JPY", d, (10, 0)): 150.00, ("USD_JPY", d, (15, 0)): 150.10,
                        ("USD_JPY", d, (22, 0)): 150.20, ("USD_JPY", d + datetime.timedelta(days=1), (2, 0)): 150.05})
        self.assertAlmostEqual(self.A.h1_trade(src, d), 10 - 0.2)
        self.assertAlmostEqual(self.A.h2_trade(src, d), 15 - 0.2, msg="米国時間は売りなので、下がれば勝ち")

    def test_tsmom_follows_the_past_direction_for_one_month(self):
        D = datetime.date
        an = [(D(2020, m, 1), p) for m, p in zip(range(1, 6), (100.0, 102.0, 101.0, 103.0, 102.0))]
        tr = self.A.tsmom_trades(an, "USD_JPY", 1)
        cost = 0.2 * 0.01
        self.assertEqual(len(tr), 3)                                   # 2月・3月・4月に建てる（5月は翌月が無い）
        self.assertAlmostEqual(tr[0][1], (101 - 102) / 102 * 100 - cost / 102 * 100)    # 2月は上がった→買い→3月に下げて負け
        self.assertAlmostEqual(tr[1][1], -(103 - 101) / 101 * 100 - cost / 101 * 100)   # 3月は下がった→売り→負け
        self.assertEqual(len(self.A.tsmom_trades(an, "USD_JPY", 12)), 0)

    def test_month_anchor_is_the_first_business_day(self):
        D = datetime.date
        off = lambda d: d.weekday() >= 5 or (d.month == 1 and d.day <= 3)
        src = self.Src({("EUR_JPY", D(2022, 1, 4), (8, 0)): 130.0, ("EUR_JPY", D(2022, 2, 1), (8, 0)): 131.0,
                        ("EUR_JPY", D(2022, 1, 1), (8, 0)): 999.0})
        an = self.A.month_anchors(src, "EUR_JPY", off, D(2022, 1, 1), D(2022, 2, 28))
        self.assertEqual(an, [(D(2022, 1, 4), 130.0), (D(2022, 2, 1), 131.0)])

    def test_judge_uses_holm_and_needs_halves_and_recent(self):
        D = datetime.date
        def rows(mu, n=1200, flip_recent=False):
            out = []
            for k in range(n):
                d = D(2004, 1, 5) + datetime.timedelta(days=7 * k)
                x = mu + (3.0 if k % 2 else -3.0)
                if flip_recent and d >= self.A.RECENT_FROM:
                    x = -abs(x)
                out.append((d, x))
            return out
        res = self.A.judge({"H1": self.A.evaluate(rows(0.5)), "H2": self.A.evaluate(rows(0.0)),
                            "H3": self.A.evaluate(rows(0.5, flip_recent=True)), "H4": self.A.evaluate(rows(0.16))})
        self.assertTrue(res["H1"]["confirmed"])
        self.assertFalse(res["H2"]["confirmed"])
        self.assertFalse(res["H3"]["confirmed"], "直近5年がマイナスでも確定にしている")
        self.assertLess(res["H4"]["all"]["p"], 0.05)
        self.assertGreater(res["H4"]["p_holm"], res["H4"]["all"]["p"], "4つ試したぶん厳しくしていない")

    def test_h5_uses_only_unseen_pairs_and_fetches_one_day_per_month(self):
        A = self.A
        self.assertFalse(set(A.PAIRS5) & set(A.PAIRS), "H1〜H4で見た通貨を混ぜている")
        off = lambda d: d.weekday() >= 5 or (d.month == 1 and d.day <= 3)
        days = A.anchor_utc_days(off, ("EUR_USD",), datetime.date(2022, 1, 1), datetime.date(2022, 3, 31))
        # 1/4(火)・2/1(火)・3/1(火) の 08:00 JST は前の日の 23:00 UTC
        self.assertEqual(days, [("EUR_USD", datetime.date(2022, 1, 3)), ("EUR_USD", datetime.date(2022, 1, 31)),
                                ("EUR_USD", datetime.date(2022, 2, 28))])

    def test_h5_cost_is_2_pips_in_each_pairs_pip(self):
        D = datetime.date
        an = [(D(2020, 1, 1) + datetime.timedelta(days=31 * k), p) for k, p in enumerate([1.10] * 12 + [1.12, 1.14])]
        tr = self.A.tsmom5_trades(an, "EUR_USD", 12)
        self.assertEqual(len(tr), 1)
        self.assertAlmostEqual(tr[0][1], (1.14 - 1.12) / 1.12 * 100 - 0.0002 / 1.12 * 100)

    def test_extra_pairs_decode_with_five_digit_points(self):
        import dukascopy as D, lzma, struct
        raw = struct.pack(">5if", 0, 110000, 110020, 109990, 110030, 1.0)
        rows = D.decode(lzma.compress(raw, format=lzma.FORMAT_ALONE), "EUR_USD", datetime.date(2020, 1, 2))
        self.assertAlmostEqual(rows[0][1], 1.10000); self.assertAlmostEqual(rows[0][2], 1.10030)
        self.assertIn("EUR_USD", D.ALL_SYMBOLS); self.assertNotIn("EUR_USD", D.SYMBOLS, "毎週の5年検証まで取りに行く")

    def test_fetch_given_days_skips_saturdays_and_cached_files(self):
        import dukascopy as D
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self.addCleanup(setattr, D, "CACHE_DIR", D.CACHE_DIR); D.CACHE_DIR = root
        have = D._path("EUR_USD", datetime.date(2020, 1, 6))
        os.makedirs(os.path.dirname(have)); open(have, "wb").close()
        asked = []
        class Sess:
            def get(self, url, timeout=None):
                asked.append(url)
                class R: status_code = 404; content = b""; headers = {}
                return R()
        D.fetch(days=[("EUR_USD", datetime.date(2020, 1, 4)), ("EUR_USD", datetime.date(2020, 1, 6)),
                      ("EUR_USD", datetime.date(2020, 1, 7))], session=Sess(), gate=D._Gate(gap=0))
        self.assertEqual(len(asked), 1); self.assertIn("EURUSD/2020/00/07", asked[0])

    def test_preregistered_settings(self):
        A = self.A
        self.assertEqual(A.HYPOTHESES, ("H1", "H2", "H3", "H4"))
        self.assertEqual((A.FROM, A.TO, A.ALPHA), (datetime.date(2003, 11, 28), datetime.date(2026, 11, 27), 0.05))


class MoveCodeTest(unittest.TestCase):
    """アプリの入れ直し用の引き継ぎコード。fxnavi_ の全項目（トークン・通知キー・記録）を丸ごと運び、他は運ばない。"""

    def _run(self, body):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            s = f.read()
        js = s[s.index("/* MOVE-BEGIN"):s.index("/* MOVE-END */")]
        stub = ("function LS(){const m=new Map();return{get length(){return m.size},key:i=>[...m.keys()][i]??null,"
                "getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),clear:()=>m.clear()};}\n"
                "var localStorage=LS();\n")
        script = stub + js + "\nconsole.log(JSON.stringify((function(){" + body + "})()));"
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_round_trip_to_an_empty_app(self):
        got = self._run(
            "localStorage.setItem('fxnavi_gh', JSON.stringify({token:'github_pat_x', notifyKey:'キー🔑'}));"
            "localStorage.setItem('fxnavi_trades', '[{\"reason\":\"夜の急落\"}]');"
            "localStorage.setItem('other_app', 'x');"
            "var code = moveCode();"
            "localStorage.clear();"                                   # 入れ直した新しいアプリは空
            "var n = applyMoveCode('ここに貼り付け: ' + code + '\\n');"  # 前後に余計な文字があっても読む
            "return {n:n, gh:localStorage.getItem('fxnavi_gh'), tr:localStorage.getItem('fxnavi_trades'),"
            "        other:localStorage.getItem('other_app'), prefix:code.slice(0, 13)};")
        self.assertEqual(got["n"], 2)
        self.assertIn("github_pat_x", got["gh"])
        self.assertIn("キー🔑", got["gh"])
        self.assertIn("夜の急落", got["tr"])
        self.assertIsNone(got["other"], "fxnavi_ 以外の項目まで運んでいる")
        self.assertEqual(got["prefix"], "FXNAVI-MOVE1:")

    def test_garbage_and_foreign_keys_are_ignored(self):
        got = self._run(
            "var bad = MOVE_PREFIX + btoa(JSON.stringify({store:{evil:'1', fxnavi_mode:'day', fxnavi_x:{a:1}}}));"
            "return [applyMoveCode(''), applyMoveCode('ただの文章'), applyMoveCode(MOVE_PREFIX + '壊れた'),"
            "        applyMoveCode(bad), localStorage.getItem('evil'), localStorage.getItem('fxnavi_mode')];")
        self.assertEqual(got, [0, 0, 0, 1, None, "day"])


class FuturisticThemeTest(unittest.TestCase):
    """ネイビー×ネオンシアンのテーマ。両方の画面で、共通の theme.css と背景(fxbg.js)を最後に読み込むこと。"""

    def _read(self, name):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            return f.read()

    def test_both_pages_load_theme_after_their_own_styles(self):
        for name in ("index.html", "tools.html"):
            src = self._read(name)
            head = src[:src.index("<body")]
            self.assertIn('href="theme.css', head, name)
            self.assertIn('src="fxbg.js', head, name)
            self.assertGreater(head.index('href="theme.css'), head.rindex("</style>"), name + ": theme.css が上書きされる位置にある")
            self.assertEqual(src.count('class="fxhero'), 1, name + ": 世界地図を描く場所が無い")

    def test_gold_is_gone_but_buy_sell_colors_stay(self):
        css = self._read("theme.css")
        self.assertIn("--gold:#38d6f5", css)
        self.assertIn("--up:#4ee0a2", css, "買いの緑を変えている")
        self.assertIn("--down:#ff7b8c", css, "売りの赤を変えている")
        dash = self._read("index.html")
        dash = dash[:dash.index("window.__MACHINE_HTML")]          # パチンコ演出は別の世界観なので対象外
        for gold in ("#cda86a", "#d4b077", "212,176,119", "205,168,106"):
            self.assertNotIn(gold, dash)
            self.assertNotIn(gold, self._read("tools.html"))

    def test_background_is_light(self):
        js = self._read("fxbg.js")
        self.assertNotIn("shadowBlur", js, "ぼかし影は毎フレームだと重い")
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn("visibilitychange", js, "画面が隠れている間も動いている")
        self.assertIn("IDLE_MS", js)
        self.assertIn("IntersectionObserver", js, "地図が見えていない間も動き続けている（スマホの電池・反応）")
        self.assertIn("DPR = Math.min(window.devicePixelRatio || 1, 1.5)", js, "全画面の層を高解像度で描きすぎている")
        self.assertIn("HD = Math.min(window.devicePixelRatio || 1, 3)", js, "地図の層が画面の細かさより粗い（ぼやける）")
        self.assertIn("hero.appendChild(hv)", js, "地図の層が分かれていない（全画面を3倍で描くと重い）")
        self.assertNotIn("__LAND__", js, "世界地図のデータが入っていない")



class OverstayTest(RunTestCase):
    """想定保有時間(利確までの中央値)の2倍を超えた建玉は、メールだけに1回知らせる。"""

    NOW = datetime.datetime(2026, 11, 4, 12, 0, tzinfo=F.JST)        # 水曜の昼（市場は開いている）

    def setUp(self):
        super().setUp()
        for name in ("_now_jst", "expected_hold_min"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F._now_jst = lambda: self.NOW
        self.hold = 60
        F.expected_hold_min = lambda mode, sym, stats=None, now_ts=None: self.hold

    def _pos(self, hours_ago, mode="day", pid=None):
        ms = int((self.NOW - datetime.timedelta(hours=hours_ago)).timestamp() * 1000)
        return {"id": pid or f"p{ms}", "symbol": "USD_JPY", "side": "long", "entry": 100.0, "lot": 1000,
                "tp_pips": 36.0, "sl_pips": 20.0, "status": "open", "mode": mode, "auto_set": True}

    def _check(self, pos, prev=None, market_open=True):
        for name in ("position_advice", "score_pair"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.score_pair = lambda sym, oh=None: {"score": 0.5, "atr": 0.1}
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "watch", "label": "\U0001F7E1 \u69d8\u5b50\u898b",
                                                        "reason": "x", "mfe": None}
        ticker = {"USD_JPY": {"bid": 100.05, "ask": 100.052}}
        return F.check_positions({"positions": [pos]}, ticker, {pos["id"]: prev or {}}, market_open=market_open)

    def test_trading_minutes_skip_the_weekend(self):
        a = datetime.datetime(2026, 11, 6, 20, 0, tzinfo=F.JST)      # 金曜20時(JST)
        b = datetime.datetime(2026, 11, 9, 8, 0, tzinfo=F.JST)       # 月曜8時(JST)
        # 金20時→土7時(NY金17時で閉場)=11時間 + 月7時(NY日17時で開場)→8時=1時間
        self.assertEqual(F.trading_minutes(a, b), 12 * 60)
        self.assertTrue(F.fx_closed(datetime.datetime(2026, 11, 7, 12, 0, tzinfo=F.JST)))
        self.assertFalse(F.fx_closed(datetime.datetime(2026, 11, 4, 12, 0, tzinfo=F.JST)))

    def test_mail_only_after_twice_the_expected_hold(self):
        mail, line, adv, ev = self._check(self._pos(3))               # 3時間 > 2x60分
        self.assertTrue([m for m in mail if "想定の2倍を超えて保有中" in m])
        self.assertIn(("overstay", "USD_JPY"), ev)
        self.assertEqual([k for k, _ in line if k != "exit"], [], "LINEに出ている")
        self.assertTrue(adv[list(adv)[0]]["overstay"])
        msg = [m for m in mail if "想定の2倍" in m][0]
        self.assertIn("約60分", msg); self.assertIn("約3時間", msg)

    def test_not_before_and_not_twice(self):
        mail, *_ = self._check(self._pos(1.5))                         # 1.5時間 < 2時間
        self.assertFalse([m for m in mail if "想定の2倍" in m])
        pos = self._pos(3)
        mail, *_ = self._check(pos, prev={"overstay": True})           # もう知らせた
        self.assertFalse([m for m in mail if "想定の2倍" in m])

    def test_quiet_when_market_closed_or_no_estimate(self):
        mail, *_ = self._check(self._pos(3), market_open=False)
        self.assertFalse([m for m in mail if "想定の2倍" in m])
        self.hold = None
        mail, *_ = self._check(self._pos(3))
        self.assertFalse([m for m in mail if "想定の2倍" in m])

    def test_main_sends_once_and_retries_when_the_mail_fails(self):
        pos = self._pos(5, mode="day")
        self.write(F.POSITIONS_FILE, {"positions": [pos]})
        self.write(F.MODE_FILE, {"mode": "mtf"})
        results = []
        def mail(subject, body):
            self.sent["mail"].append((subject, body)); results.append(len(results) > 0); return results[-1]
        F.notify_mail = mail
        F.main()                                                         # 1回目: 送信失敗
        self.assertIn("⏱保有2倍超", self.sent["mail"][0][0])
        op = [x for x in self.status()["open_positions"] if x["id"] == pos["id"]][0]
        self.assertFalse(op["overstay"], "送れなかったのに「知らせた」ことになっている")
        self.reset_caches(); self.sent["mail"].clear()
        F.main()                                                         # 2回目: 再送して成功
        self.assertTrue([1 for _, b in self.sent["mail"] if "想定の2倍を超えて保有中" in b])
        op = [x for x in self.status()["open_positions"] if x["id"] == pos["id"]][0]
        self.assertTrue(op["overstay"])
        self.reset_caches(); self.sent["mail"].clear()
        F.main()                                                         # 3回目: もう送らない
        self.assertFalse([1 for _, b in self.sent["mail"] if "想定の2倍を超えて保有中" in b])
        self.assertFalse([t for t in self.sent["line"] if "想定の2倍" in t])


class ExpectedHoldCacheTest(RunTestCase):
    def test_other_mode_is_computed_once_then_cached(self):
        self.addCleanup(setattr, F, "compute_signal_stats", F.compute_signal_stats)
        calls = []
        F.compute_signal_stats = lambda sym, **k: (calls.append(F.MODE) or {"hold_tp_min": 240, "n": 20})
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        self.assertEqual(F.expected_hold_min("swing", "USD_JPY", {}, now_ts=1000), 240)
        self.assertEqual(F.expected_hold_min("swing", "USD_JPY", {}, now_ts=1000 + 3600), 240)
        self.assertEqual(calls, ["swing"], "毎回その場で計算している（5分ごとの通知が重くなる）")
        self.assertEqual(F.expected_hold_min("swing", "USD_JPY", {}, now_ts=1000 + F.HOLD_TTL_SEC + 5), 240)
        self.assertEqual(len(calls), 2)

    def test_operating_mode_uses_this_runs_stats(self):
        F.MODE = "mtf"
        self.assertEqual(F.expected_hold_min("mtf", "USD_JPY", {"USD_JPY": {"hold_tp_min": 75}}), 75)



class ThreeYearBacktestTest(unittest.TestCase):
    """3年検証（上位足・週1回）。1年では平均+0.06R前後を95%区間で0と区別できないため。"""

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import backtest as B
        self.B = B
        self._saved = (F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                       F.compute_signal_stats)

    def tearDown(self):
        (F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, F.compute_signal_stats) = self._saved
        F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd)
        F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)

    @staticmethod
    def _a(avg, lo, hi, n=300):
        return {"n": n, "avg_r": avg, "ci_lo": lo, "ci_hi": hi, "sd": 1.2, "winrate": 47}

    def test_verdict_needs_both_halves_in_the_same_direction(self):
        v = self.B.long_verdict
        self.assertEqual(v(self._a(.08, .01, .15), self._a(.05, -.1, .2), self._a(.1, -.1, .3)), "good")
        self.assertEqual(v(self._a(.08, .01, .15), self._a(-.01, -.2, .2), self._a(.17, 0, .3)), "und",
                         "前半がマイナスなのに確定にしている")
        self.assertEqual(v(self._a(-.2, -.3, -.1), self._a(-.1, -.3, 0), self._a(-.3, -.5, -.1)), "bad")
        self.assertEqual(v(self._a(.05, -.03, .13), self._a(.05, 0, 0), self._a(.05, 0, 0)), "und")
        self.assertIsNone(v(None, None, None))

    def test_run_long_uses_three_years_and_reports_halves(self):
        calls = []
        def stats(sym, entry_range=None, **k):
            calls.append((F.MODE, F.STATS_DAYS["mtf"], entry_range))
            avg = {None: .08, (0.0, 0.5): .06, (0.5, 1.0): .1}[entry_range]
            return {"n": 500, "policies": {"advice": self._a(avg, avg - .1 if entry_range else .01, avg + .1)}}
        F.compute_signal_stats = stats
        r = self.B.run_long("mtf")
        self.assertEqual(r["days"], 1095)
        self.assertTrue(all(m == "mtf" and d == 1095 for m, d, _ in calls))
        self.assertEqual(len(calls), 3 * len(F.SYMBOLS))
        self.assertEqual(r["verdict"], "good")
        self.assertEqual(r["all"]["n"], 300 * len(F.SYMBOLS))
        self.assertIn("first_half", r); self.assertIn("second_half", r)
        self.assertEqual(r["symbols"]["USD_JPY"]["verdict"], "good")
        self.assertIn("前半・後半", r["rule"])

    def test_daily_run_keeps_the_weekly_result(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"modes": {}, "long": {"mtf": {"all": {"n": 1}}}}, f); path = f.name
        self.addCleanup(os.unlink, path)
        out = self.B.merge_previous({"modes": {"day": {}}}, path)
        self.assertEqual(out["long"]["mtf"]["all"]["n"], 1, "毎日の1年検証で3年検証が消える")
        out = self.B.merge_previous({"modes": {}, "long": {"mtf": {"all": {"n": 2}}}}, path)
        self.assertEqual(out["long"]["mtf"]["all"]["n"], 2, "新しい3年検証が古いもので上書きされた")

    def test_higher_timeframes_cover_every_year_of_the_window(self):
        seen = []
        orig = F._htf_closes
        self.addCleanup(setattr, F, "_htf_closes", orig)
        F._htf_closes = lambda sym, iv, keys: seen.append(keys) or {}
        F._htf_window_closes("USD_JPY", "4hour", 1095)
        years = sorted(int(k["date"]) for k in seen[-1])
        this = datetime.datetime.now(F.JST).year
        self.assertEqual(years[-1], this)
        self.assertLessEqual(years[0], this - 3, "3年前の上位足が取れていない（上位足フィルタが効かなくなる）")
        F._htf_window_closes("USD_JPY", "4hour", 365)
        self.assertEqual(len(seen[-1]), 2, "1年検証の取得量が変わった")

    def test_weekly_workflow(self):
        with open(os.path.join(ROOT, ".github/workflows/backtest-long.yml"), encoding="utf-8") as f:
            y = f.read()
        self.assertIn("BACKTEST_MODES: long", y)
        self.assertIn("group: backtest", y, "毎日の検証と同時に backtest.json を書いてしまう")
        self.assertIn("git add data/backtest.json", y)


class LongCheckPanelTest(unittest.TestCase):
    """ツール⓪「どこで戦うか」の、確定までの目安・3年検証・実取引の照合。"""

    def _run(self, tail):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node が無いので画面側を実行できない")
        with open(os.path.join(ROOT, "profit.js"), encoding="utf-8") as f:
            src = f.read()
        head = ("var escHtml=function(s){return String(s);};var MODE_LABEL_T={mtf:'上位足フォロー',swing:'スイング',"
                "day:'デイ',scalp:'スキャル'};var BT_CACHE=null;function loadTrades(){return [];}\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(head + src + "\n" + tail); path = f.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_years_formula(self):
        out = json.loads(self._run(
            "console.log(JSON.stringify([pfYearsToConfirm({n:706,avg_r:0.056,sd:1.1859},1),"
            "pfYearsToConfirm({n:4101,avg_r:-0.07,sd:1.24},1)]));"))
        self.assertAlmostEqual(out[0]["total"], 2.4, delta=0.1)
        self.assertAlmostEqual(out[0]["more"], 1.4, delta=0.1)
        self.assertIsNone(out[1], "平均がマイナスなのに年数を出している")

    def test_panel_uses_three_year_data_and_real_trades(self):
        bt = {"modes": {
                "mtf": {"days_covered": 261, "policies": {"advice": {"n": 706, "avg_r": .056, "sd": 1.19, "ci_lo": -.03, "ci_hi": .14}},
                        "symbols": {"GBP_JPY": {"policies": {"advice": {"n": 168, "avg_r": .118, "sd": 1.19, "ci_lo": -.06, "ci_hi": .3}}}}},
                "day": {"days_covered": 261, "policies": {"advice": {"n": 4101, "avg_r": -.07, "sd": 1.24, "ci_lo": -.11, "ci_hi": -.03}},
                        "symbols": {}},
                "swing": {"days_covered": 261, "policies": {"advice": {"n": 707, "avg_r": -.01, "sd": 1.23, "ci_lo": -.1, "ci_hi": .08}},
                        "symbols": {}}},
              "long": {"mtf": {"years_covered": 2.9, "days_covered": 757, "rule": "R", "verdict": "good",
                               "all": {"n": 2100, "avg_r": .06, "sd": 1.19, "ci_lo": .01, "ci_hi": .11},
                               "first_half": {"avg_r": .05}, "second_half": {"avg_r": .07},
                               "symbols": {"GBP_JPY": {"verdict": "und", "all": {"n": 500, "avg_r": .15, "sd": 1.2, "ci_lo": -.01, "ci_hi": .2},
                                                       "first_half": {"avg_r": .12}, "second_half": {"avg_r": -.01}}}}},
              "trade_review": {"by": {"mode": {"mtf": {"n": 35, "avg_r": -.034}, "day": {"n": 10, "avg_r": -.1}}}}}
        html = self._run("console.log(renderLongCheck(" + json.dumps(bt) + "));")
        self.assertIn("3年検証", html)
        self.assertIn("勝ち確定", html)                     # 3年の全体
        self.assertIn("向き逆", html)                       # 上位足: 検証+ / 実取引-（35件）
        self.assertIn("参考", html)                         # デイ: 10件
        self.assertIn("負け確定", html)                     # デイ
        self.assertIn("出ない", html)                       # スイング: 平均マイナスで区間は0をまたぐ
        self.assertIn("一致待ち", html)                     # GBP: 区間は届く件数だが後半がマイナス
        self.assertIn("pfgood", html)



class SignalRearmTest(RunTestCase):
    """出たり消えたりする合図を、そのたびにLINEへ送らない。

    2026-11-13 はスイングの参考通知「AUD/JPY 売り」が1日に約10回出直し、本体の上位足も
    01:10〜01:55 に同じ組み合わせで出直して、そのたびにLINEを1通ずつ使っていた。
    11/14 には今月200通のうち190通に達し、残り半月は🔒の通知も届かない状態だった。"""

    T0 = datetime.datetime(2026, 11, 11, 10, 0, tzinfo=F.JST).timestamp()

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, F, "_now_ts", F.__dict__["_now_ts"])
        self.t = self.T0
        F._now_ts = lambda: self.t
        self.addCleanup(setattr, F, "mtf_view", F.__dict__["mtf_view"])
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        self.addCleanup(setattr, F, "spread_blocks_entry", F.spread_blocks_entry)
        F.spread_blocks_entry = lambda sp, sl_pips: None

    def test_rearm_window(self):
        F.mark_seen("mtf", "AUD_JPY", "売り", now_ts=self.T0)
        self.assertFalse(F.signal_rearmed("mtf", "AUD_JPY", "売り", now_ts=self.T0 + 59 * 60))
        self.assertTrue(F.signal_rearmed("mtf", "AUD_JPY", "売り", now_ts=self.T0 + 60 * 60))
        self.assertTrue(F.signal_rearmed("mtf", "AUD_JPY", "買い", now_ts=self.T0 + 60), "逆向きは別の合図")
        self.assertFalse(F.signal_rearmed("swing", "AUD_JPY", "売り", now_ts=self.T0)
                         if F.mark_seen("swing", "AUD_JPY", "売り", now_ts=self.T0) is None else True)
        self.assertFalse(F.signal_rearmed("swing", "AUD_JPY", "売り", now_ts=self.T0 + 3 * 3600))
        F.save_seen(now_ts=self.T0)
        F._SEEN = None
        self.assertFalse(F.signal_rearmed("mtf", "AUD_JPY", "売り", now_ts=self.T0 + 60),
                         "実行をまたぐと記録が消えている（5分ごとの実行で毎回送ってしまう）")

    def _main_with(self, sig):
        self.addCleanup(setattr, F, "entry_side", F.entry_side)
        F.entry_side = lambda s_, t_, r_, th_, aligned=None, pullback=None: (sig if s_ == "USD_JPY" else None)
        self.write(F.POSITIONS_FILE, {"positions": []})
        self.reset_caches(); self.sent["line"].clear()
        F._SEEN = None
        F.main()
        return [t for t in self.sent["line"] if "USD_JPY" in t and "買い" in t]

    def test_main_signal_flicker_is_sent_once(self):
        self.assertTrue(self._main_with("買い"), "最初の合図が送られていない")
        self.t += 5 * 60
        self._main_with(None)                                   # 消えた
        self.t += 10 * 60
        self.assertEqual(self._main_with("買い"), [], "15分前と同じ合図をまた送っている")
        self.t += 2 * 3600
        self._main_with(None)
        self.t += 2 * 3600
        self.assertTrue(self._main_with("買い"), "しばらく消えていた後の合図は新しい合図として送る")

    def _fake_score(self, side="売り"):
        return {"price": 108.0, "adx": 45.0, "rsi": 40.0, "score": -0.55,
                "tp_pips": 24.0, "sl_pips": 15.0, "side": side, "tech": -0.5, "fund": 0.0}

    def test_sub_signal_flicker_is_sent_once(self):
        for name in ("score_pair", "in_blackout"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.in_blackout = lambda sym: False
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        subs = [{"mode": "day", "filter": "adx40"}]
        F.score_pair = lambda sym, oh=None: self._fake_score()
        parts, _ = F.sub_mode_signals({"positions": []}, subs=subs)
        self.assertEqual(len(parts), len(F.SYMBOLS))
        self.t += 5 * 60
        F.score_pair = lambda sym, oh=None: dict(self._fake_score(), side=None)
        self.assertEqual(F.sub_mode_signals({"positions": []}, subs=subs)[0], [])
        self.t += 20 * 60
        F.score_pair = lambda sym, oh=None: self._fake_score()
        self.assertEqual(F.sub_mode_signals({"positions": []}, subs=subs)[0], [],
                         "消えて20分で出直した参考通知をまた送っている")
        self.t += 5 * 60
        F.score_pair = lambda sym, oh=None: dict(self._fake_score(), side=None)
        F.sub_mode_signals({"positions": []}, subs=subs)
        self.t += 61 * 60
        F.score_pair = lambda sym, oh=None: self._fake_score()
        self.assertEqual(len(F.sub_mode_signals({"positions": []}, subs=subs)[0]), len(F.SYMBOLS))

    def test_dashboard_uses_the_same_rearm_minutes(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"SIGNAL_REARM_MIN=(\{[^}]*\})", src)
        self.assertIsNotNone(m, "画面のライブ通知に再通知の間隔が無い")
        js = json.loads(re.sub(r"(\w+):", r'"\1":', m.group(1)))
        self.assertEqual(js, F.SIGNAL_REARM_MIN)



class CostWarningTest(RunTestCase):
    """「SL幅が狭すぎます」は、ふだんのスプレッドで判断する。

    いまのスプレッドで見ていたため、早朝のロールオーバーや休場中に開いたスプレッドで
    11/9〜11/15 の毎日「mtfモードはSL幅が狭すぎます（84%）」と出ていた（ふだんは3%前後）。"""

    def _warns(self):
        F.main()
        return [w["msg"] for w in self.status().get("warnings") or [] if "1リスクの" in w["msg"]]

    def test_a_temporarily_wide_spread_is_not_a_narrow_stop(self):
        self.addCleanup(setattr, F, "spread_state", F.__dict__["spread_state"])
        # ふだんのスプレッドは固定する（モックのATRが実行時刻で変わるため、実際の比率だと揺れる）
        self.addCleanup(setattr, F, "SPREAD_PIPS", F.SPREAD_PIPS)
        F.SPREAD_PIPS = {k: 0.01 for k in F.SPREAD_PIPS}
        F.spread_state = lambda sym, ticker: {"pips": 40.0, "base": 0.5, "mult": 80.0, "wide": True}
        self.addCleanup(setattr, F, "market_is_open", F.__dict__["market_is_open"])
        F.market_is_open = lambda: True
        self.assertEqual(self._warns(), [])

    def test_a_structurally_narrow_stop_is_still_warned(self):
        self.addCleanup(setattr, F, "SPREAD_PIPS", F.SPREAD_PIPS)
        F.SPREAD_PIPS = {k: 30.0 for k in F.SPREAD_PIPS}
        self.addCleanup(setattr, F, "market_is_open", F.__dict__["market_is_open"])
        F.market_is_open = lambda: True
        self.assertTrue(self._warns())



class LineReserveTest(RunTestCase):
    """LINEの残りが少なくなったら、🔒・根拠の変化のために枠を残す（エントリーはメールだけ）。"""

    def test_filter_keeps_only_important_when_low(self):
        parts = ["entry", "🔒lock", "（再送・前回はLINEに届きませんでした）\n🔒old"]
        self.assertEqual(F.line_reserve_filter(parts, ["🔒lock"], (189, 200), reserve=10), (parts, 0))
        self.assertEqual(F.line_reserve_filter(parts, ["🔒lock"], (190, 200), reserve=10), (parts[1:], 1))
        self.assertEqual(F.line_reserve_filter(parts, ["🔒lock"], None), (parts, 0), "数が分からない時は止めない")

    def _run(self, quota):
        os.environ["LINE_CHANNEL_ACCESS_TOKEN"] = "x"
        self.addCleanup(os.environ.pop, "LINE_CHANNEL_ACCESS_TOKEN", None)
        self.addCleanup(setattr, F, "check_line_quota", F.check_line_quota)
        F.check_line_quota = lambda token=None: quota
        for name in ("entry_side", "mtf_view", "spread_blocks_entry"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.entry_side = lambda s_, t_, r_, th_, aligned=None, pullback=None: ("買い" if s_ == "USD_JPY" else None)
        F.mtf_view = lambda symbol: {"aligned": 0, "label": "1h→レンジ / 4h→レンジ"}
        F.spread_blocks_entry = lambda sp, sl_pips: None
        self.addCleanup(setattr, F, "market_is_open", F.__dict__["market_is_open"])
        F.market_is_open = lambda: True
        self.write(F.POSITIONS_FILE, {"positions": []})
        F.main()

    def test_entries_go_to_mail_only_when_line_is_nearly_full(self):
        self._run((195, 200))
        self.assertFalse([t for t in self.sent["line"] if "USD_JPY" in t], "残り5通なのにエントリーをLINEへ送った")
        self.assertTrue([b for _, b in self.sent["mail"] if "USD_JPY" in b], "メールにも届いていない")
        self.assertTrue([w for w in self.status().get("warnings") or [] if w["tag"] == "line-reserve"])

    def test_normal_when_plenty_left(self):
        self._run((100, 200))
        self.assertTrue([t for t in self.sent["line"] if "USD_JPY" in t])

    def test_quota_is_remembered_for_the_dashboard(self):
        F.save_line_quota(185, 200)
        q = F.load_line_quota()
        self.assertEqual((q["used"], q["limit"]), (185, 200))
        F.main()
        st = self.status()
        self.assertEqual(st["line"]["used"], 185)
        self.assertTrue([w for w in st.get("warnings") or [] if w["tag"] == "line-quota"],
                        "送らない回に残りの警告が消える")



class SwingHoldJudgeTest(RunTestCase):
    """スイングの保有判定も、エントリーと同じ tech で見る。

    total で見ていたため、テク-0.54で売った直後でもファンダの固定加点で total=+0.03 になり、
    入った瞬間に「様子見／シグナル弱化」が出ていた（2026-11-17 GBP/JPY）。"""

    def _adv(self, mode, tech, total):
        F.MODE = mode; F.P = F.PARAMS[mode]
        sc = {"score": total, "tech": tech, "rsi": 45.0, "adx": 30.0, "atr": 0.2, "price": 210.1}
        return F.hold_alignment("GBP_JPY", sc, -1), F._hold_score(sc)

    def test_swing_uses_tech(self):
        al, v = self._adv("swing", -0.54, 0.03)
        self.assertAlmostEqual(v, -0.54)
        self.assertGreaterEqual(al, F.ADV_SUPP, "売り建てでテクが売り方向なのに根拠が弱い扱いになっている")

    def test_other_modes_still_use_total(self):
        al, v = self._adv("day", -0.54, 0.03)
        self.assertAlmostEqual(v, 0.03)

    def test_wording_and_dashboard_match(self):
        F.MODE = "swing"; F.P = F.PARAMS["swing"]
        self.assertIn("テクニカル", F._hold_basis(-0.54, None))
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("function holdScore(PP,ps)", src)



class DukascopyTest(unittest.TestCase):
    """5年検証の足（デューカスコピーの公開1分足）。中身の並び・集約・検証の通し。"""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import dukascopy as D, backtest as B, lzma, struct
        cls.D, cls.B, cls.lzma, cls.struct = D, B, lzma, struct

    def _bi5(self, rows):
        raw = b"".join(self.struct.pack(">5if", *r) for r in rows)
        return self.lzma.compress(raw, format=self.lzma.FORMAT_ALONE)

    def test_decode_order_and_flat_bars(self):
        day = datetime.date(2024, 1, 3)
        raw = self._bi5([(0, 141000, 141050, 140990, 141060, 3.0),      # open, close, low, high
                         (60, 141050, 141050, 141050, 141050, 0.0)])    # 出来高0＝休場の横ばい足
        rows = self.D.decode(raw, "USD_JPY", day)
        self.assertEqual(len(rows), 1, "出来高0の足を残している")
        t, o, h, l, c, v = rows[0]
        self.assertEqual((o, h, l, c), (141.0, 141.06, 140.99, 141.05))
        self.assertEqual(t, int(datetime.datetime(2024, 1, 3, tzinfo=datetime.timezone.utc).timestamp()) * 1000)
        bad = self._bi5([(0, 141000, 141050, 141100, 140900, 3.0)])     # low > high
        with self.assertRaises(ValueError):
            self.D.decode(bad, "USD_JPY", day)
        self.assertEqual(self.D.decode(b"", "USD_JPY", day), [])

    class _Resp:
        def __init__(self, code, body=b"", headers=None):
            self.status_code, self.content, self.headers = code, body, headers or {}

    def _fetch_env(self):
        d = tempfile.mkdtemp(); old = self.D.CACHE_DIR; self.D.CACHE_DIR = d
        self.addCleanup(setattr, self.D, "CACHE_DIR", old)
        return d

    def test_fetch_waits_on_429_instead_of_failing(self):
        """取りすぎ(429)は失敗に数えず、待ってから取り直す（前回は429で全部失敗扱いになった）"""
        self._fetch_env()
        body = self._bi5([(0, 141000, 141050, 140990, 141060, 3.0)])
        calls = collections.Counter()

        class S:
            def get(s2, url, timeout=None):
                calls[url] += 1
                return self._Resp(429, headers={"Retry-After": "0"}) if calls[url] <= 2 else self._Resp(200, body)
        end = datetime.date(2024, 1, 10)
        jobs = self.D.missing_jobs(0.02, ["USD_JPY"], end)[0]
        ok, fail, left = self.D.fetch(years=0.02, workers=2, symbols=["USD_JPY"], end=end, session=S(),
                                      sleep=lambda x: None, gate=self.D._Gate(gap=0, min_pause=0))
        self.assertEqual(fail, 0); self.assertEqual(left, 0)
        self.assertEqual(ok, len(jobs))
        self.assertTrue(all(v == 3 for v in calls.values()))

    def test_fetch_stops_at_budget_and_reports_rest(self):
        self._fetch_env()

        class S:
            def get(s2, url, timeout=None):
                raise AssertionError("時間切れの後に取りに行っている")
        ok, fail, left = self.D.fetch(years=0.02, symbols=["USD_JPY"], end=datetime.date(2024, 1, 10),
                                      session=S(), budget_min=-1, gate=self.D._Gate(gap=0, min_pause=0))
        self.assertEqual((ok, fail), (0, 0)); self.assertGreater(left, 0)

    def test_gate_backoff_grows_and_honours_retry_after(self):
        g = self.D._Gate(gap=0.25, min_pause=20)
        self.assertEqual(g.throttled(), 20); self.assertEqual(g.throttled(), 40)
        self.assertEqual(g.throttled(7.0), 7.0)
        self.assertLessEqual(g.throttled(), 300)

    def _write_days(self, root, days=110, seed=3):
        rnd = random.Random(seed)
        end = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)
        for sym in self.D.SYMBOLS:
            px = {"USD_JPY": 150.0, "EUR_JPY": 160.0, "GBP_JPY": 190.0, "AUD_JPY": 100.0}[sym]
            for k in range(days, -1, -1):
                d = end - datetime.timedelta(days=k)
                rows = []
                if d.weekday() != 5:
                    for m in range(0, 1440):
                        o = px; px += rnd.gauss(0.0003, 0.012)
                        c = px; hi = max(o, c) + abs(rnd.gauss(0, 0.004)); lo = min(o, c) - abs(rnd.gauss(0, 0.004))
                        rows.append((m * 60, round(o * 1000), round(c * 1000), round(lo * 1000), round(hi * 1000), 1.0))
                p = os.path.join(root, self.D.SYMBOLS[sym], f"{d:%Y}", f"{d:%m}", f"{d:%d}.bi5")
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "wb") as f:
                    f.write(self._bi5(rows) if rows else b"")

    def test_aggregation_matches_jst_days(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=3)
        src = self.D.Source(root)
        d = (datetime.datetime.now(F.JST) - datetime.timedelta(days=2)).strftime("%Y%m%d")
        q = src.klines("USD_JPY", d, "15min")
        ts = sorted(q)
        self.assertTrue(ts)
        self.assertTrue(all(t % (15 * 60000) == 0 for t in ts))
        a = datetime.datetime.strptime(d, "%Y%m%d").replace(tzinfo=F.JST).timestamp() * 1000
        self.assertTrue(all(a <= t < a + 86400000 for t in ts), "JSTの1日の外の足が混ざっている")
        h, l, c = q[ts[0]]
        self.assertGreaterEqual(h, l)

    def test_five_year_runner_end_to_end(self):
        """検証の通し（合成データ110日・上位足）。年別・前後半・時間帯別と判定が出ること。"""
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=110)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear()
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        self.B.HIST_DAYS = 100
        src = self.D.install(F, self.D.Source(root))
        r = self.B.run_hist("mtf", src)
        self.assertIsNotNone(r, "合成データで1件も集計できない")
        adv = r["advice"]
        for k in ("all", "first_half", "second_half", "by_year", "by_session", "by_side", "verdict"):
            self.assertIn(k, adv)
        self.assertEqual(adv["all"]["n"], adv["first_half"]["n"] + adv["second_half"]["n"])
        self.assertEqual(adv["all"]["n"], sum(v["n"] for v in adv["by_year"].values()))
        self.assertIsNone(F.TRADE_SINK, "検証後に取引の記録口が開きっぱなし")
        self.assertGreater(r["days_covered"]["USD_JPY"], 80)

    def test_sl_sweep_end_to_end(self):
        """損切り幅の5年検証（合成データ）。候補の数・TPの扱い・今の設定の復元・採用の条件。"""
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=60)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear()
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        self.B.HIST_DAYS = 50
        src = self.D.install(F, self.D.Source(root))
        r = self.B.run_sl_sweep("mtf", src, slms=(1.6, 1.95))
        vs = r["variants"]
        self.assertEqual(len(vs), 3, "1.6×2通り＋今の1.95×1通り")
        cur = [v for v in vs if v["current"]]
        self.assertEqual(len(cur), 1)
        self.assertEqual((cur[0]["slm"], cur[0]["tsr"]), (1.95, 1.6))
        keep_tp = next(v for v in vs if v["keep"] == "tp")
        self.assertAlmostEqual(keep_tp["tp_atr"], 1.95 * 1.6, places=2, msg="TPを今の位置に保てていない")
        self.assertIs(F.P, F.PARAMS["mtf"], "検証の後に設定が戻っていない")
        self.assertIsNone(F.TRADE_SINK)
        for v in vs:
            self.assertIn("tp_sl", v); self.assertIn("advice", v)
        B = self.B
        c = {"avg_r": 0.0, "h1": 0.0, "h2": 0.0, "ci_lo": -0.1}
        self.assertTrue(B.sl_sweep_better({"avg_r": .02, "h1": .01, "h2": .03, "ci_lo": -0.09}, c))
        self.assertFalse(B.sl_sweep_better({"avg_r": .05, "h1": -.01, "h2": .1, "ci_lo": 0}, c), "片方の半分が悪いのに採用")
        self.assertFalse(B.sl_sweep_better({"avg_r": .02, "h1": .01, "h2": .03, "ci_lo": -0.2}, c), "下振れが大きくなるのに採用")
        # 毎日の1年検証で消えない
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        tgt = os.path.join(d, "backtest.json"); part = os.path.join(d, "s.json")
        with open(tgt, "w", encoding="utf-8") as f:
            json.dump({"modes": {}}, f)
        with open(part, "w", encoding="utf-8") as f:
            json.dump({"mtf": r}, f, ensure_ascii=False)
        B.merge_sweep(part, tgt)
        out = B.merge_previous({"modes": {}}, tgt)
        self.assertIn("mtf", out["sl_sweep"])

    def test_tp_extend_runner_end_to_end(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=60)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear()
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        self.B.HIST_DAYS = 50
        src = self.D.install(F, self.D.Source(root))
        F.TP_EXT_CHECK = []
        self.addCleanup(setattr, F, "TP_EXT_CHECK", None)
        r = self.B.run_tp_extend("mtf", src)
        self.assertEqual(sorted(r["variants"]),
                         sorted([n for n, _ in F.TP_EXT_VARIANTS] + [n for n, _ in F.TP_EXT_COMBINED]))
        self.assertTrue(F.TP_EXT_CHECK)
        for rs, sim, cand in F.TP_EXT_CHECK:          # 組み合わせの「今の降り方だけ」は、既存の計算と一致すること
            self.assertAlmostEqual(rs["c_rule"], sim["advice"], places=9)
            self.assertAlmostEqual(rs["x_oco"], sim["tp_sl"], places=9)
        F.TP_EXT_CHECK = []
        self.B.run_tp_extend("day", src)
        self.assertTrue(F.TP_EXT_CHECK)
        for rs, sim, cand in F.TP_EXT_CHECK:
            if "be05_trail" in cand:
                self.assertAlmostEqual(rs["c_rule"], cand["be05_trail"], places=9)
        self.assertFalse(F.TP_EXT_SINK, "検証の後に記録の切り替えが戻っていない")
        self.assertIsNone(F.TRADE_SINK)
        n = {k: (v or {}).get("n") for k, v in r["variants"].items()}
        self.assertEqual(len(set(n.values())), 1, "同じ入り方で比べていない（件数が違う）")

    def test_old_period_runner_sees_no_future(self):
        """過去の期間で回す時（STATS_END）、取引はすべて終わりの日まで。1マスだけ回して判定まで通す。"""
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=60)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear(); F.STATS_END = None
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        end = datetime.datetime.now(F.JST).date() - datetime.timedelta(days=15)
        self.B.HIST_DAYS = 40
        src = self.D.install(F, self.D.Source(root))
        F.STATS_END = end
        keep = []
        r = self.B.run_hist("day", src, symbols=["USD_JPY"], keep=keep)
        self.assertTrue(keep, "取引が1件も出ない")
        last = datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time(), F.JST).timestamp() * 1000
        self.assertTrue(all(x[1] < last for x in keep), "終わりの日より後の取引が混ざっている")
        self.assertEqual(list(r["symbols"]), ["USD_JPY"])
        res = self.B.judge_old({"day": {"USD_JPY": r["symbols"]["USD_JPY"]["advice"]}}, {})
        self.assertIn("day/USD_JPY", res["cells"])

    def test_limit_entry_runner_end_to_end(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=60)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear()
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        self.B.HIST_DAYS = 50
        src = self.D.install(F, self.D.Source(root))
        r = self.B.run_limit_entry("mtf", src)
        self.assertFalse(F.LIMIT_SINK)
        self.assertIsNone(F.TRADE_SINK)
        v = r["variants"]
        self.assertIn("market", v)
        for k in ("lim10", "lim20", "lim30", "lim50"):
            self.assertLessEqual(v[k]["filled"]["n"] if v[k]["filled"] else 0, v[k]["per_signal"]["n"])
            self.assertLessEqual(v[k]["per_signal"]["n"], v["market"]["n"])
        self.assertGreaterEqual(v["lim10"]["fill_rate"], v["lim50"]["fill_rate"], "浅い指値ほど約定しやすいはず")

    def test_intervention_runner_end_to_end(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=60)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear()
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        self.B.HIST_DAYS = 50
        src = self.D.install(F, self.D.Source(root))
        r = self.B.run_intervention(src, modes=("mtf",))
        self.assertGreater(r["hours"]["in"] + r["hours"]["out"], 500)
        self.assertIn("mtf", r["perf"])
        self.assertIn(r["show_caution"], (True, False))
        self.assertIsNone(F.TRADE_SINK)

    def test_monthday_runner_end_to_end(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        self._write_days(root, days=60)
        saved = (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, dict(F.STATS_DAYS), dict(F.STATS_MAX_BARS),
                 self.B.HIST_DAYS)
        def restore():
            (F.klines_day, F.MODE, F.P, F.TECH_W, F.FUND_W, sd, sm, self.B.HIST_DAYS) = saved
            F.STATS_DAYS.clear(); F.STATS_DAYS.update(sd); F.STATS_MAX_BARS.clear(); F.STATS_MAX_BARS.update(sm)
            F._KLINE_DAY_CACHE.clear()
            for c in (F._OHLC_CACHE, F._MTF_CACHE, F._SCORE_CACHE, F._SERIES_CACHE):
                c.clear()
        self.addCleanup(restore)
        self.B.HIST_DAYS = 50
        src = self.D.install(F, self.D.Source(root))
        r = self.B.run_monthday(src, modes=("mtf",))
        self.assertIn("yen_wide", r["events"])
        n = r["nights"]["USD_JPY"]
        self.assertEqual(len(n["by_hour"]), 24, "時刻ごとの集計が24時間そろっていない")
        self.assertEqual(sum(v["hours"] for v in n["by_hour"].values()),
                         sum(c["all"]["hours"] for c in n["cells"].values()), "時刻ごとと月初/夜の時間数が合わない")
        hrs = sum(v["all"]["hours"] for v in r["events"]["USD_JPY"]["by_part"].values())
        self.assertGreater(hrs, 500)
        self.assertEqual(self.B._month_part(1), "月初"); self.assertEqual(self.B._month_part(5), "月初")
        self.assertEqual(self.B._month_part(6), "月中"); self.assertEqual(self.B._month_part(26), "月末")
        self.assertIsNone(F.TRADE_SINK)

    def test_merge_keeps_other_modes_and_daily_run_keeps_hist5(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        tgt = os.path.join(d, "backtest.json"); part = os.path.join(d, "p.json")
        for path, body in ((tgt, {"modes": {}, "hist5": {"day": {"x": 1}}}), (part, {"mtf": {"y": 2}})):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(body, f)
        bt = self.B.merge_hist([part], tgt)
        self.assertEqual(sorted(bt["hist5"]), ["day", "mtf"])
        out = self.B.merge_previous({"modes": {"day": {}}}, tgt)
        self.assertEqual(sorted(out["hist5"]), ["day", "mtf"], "毎日の1年検証で5年検証が消える")



class Hist5ReflectTest(RunTestCase):
    """5年検証の結果を、通知・status.json（FXナビゲーターの画面）に正確に出す。"""

    H = {"mtf": {"advice": {"all": {"n": 2000, "avg_r": 0.004, "ci_lo": -0.046, "ci_hi": 0.054, "winrate": 46},
                            "first_half": {"avg_r": -0.03}, "second_half": {"avg_r": 0.04}, "verdict": "und",
                            "from": "2021-11-25", "to": "2026-11-20"},
                 "symbols": {"USD_JPY": {"advice": {"all": {"n": 500, "avg_r": -0.09, "ci_lo": -0.17, "ci_hi": -0.01},
                                                    "first_half": {"avg_r": -0.1}, "second_half": {"avg_r": -0.08},
                                                    "verdict": "bad"}}}}}

    def test_cells_and_lines(self):
        F._HIST5 = self.H
        c = F.hist5_cell("mtf", "USD_JPY")
        self.assertEqual((c["n"], c["verdict"], c["h1"], c["h2"]), (500, "bad", -0.1, -0.08))
        self.assertIn("⛔負け確定", F.hist5_line("mtf", "USD_JPY"))
        self.assertEqual(F.hist5_cell("mtf")["n"], 2000, "全通貨の行が読めていない")
        self.assertEqual(F.hist5_line("swing", "USD_JPY"), "", "検証の無い組み合わせに数字を作っている")
        t = F.hist5_table()
        self.assertEqual(sorted(t["mtf"]), ["ALL", "USD_JPY"])

    def test_signal_text_carries_the_five_year_result(self):
        F._HIST5 = self.H
        self.write(F.MODE_FILE, {"mode": "mtf"})
        self.write(F.POSITIONS_FILE, {"positions": []})
        for name in ("entry_side", "mtf_view", "spread_blocks_entry", "market_is_open"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.entry_side = lambda s_, t_, r_, th_, aligned=None, pullback=None: ("買い" if s_ == "USD_JPY" else None)
        F.mtf_view = lambda symbol: {"aligned": 1, "label": "1h↑ / 4h↑"}
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.market_is_open = lambda: True
        F.main()
        txt = "\n".join(b for _, b in self.sent["mail"])
        self.assertIn("📚5年検証(上位足フォロー×USD_JPY)", txt)
        self.assertIn("⛔負け確定", txt)
        self.assertEqual(self.status()["hist5"]["mtf"]["USD_JPY"]["verdict"], "bad")


class Hist5SessionTest(RunTestCase):
    """時間帯ごとの5年成績。後から分けた数字なので全体と同じ確定条件、早朝はスプレッド拡大込み。"""

    def _trades(self):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import backtest as B
        JST_ = datetime.timezone(datetime.timedelta(hours=9))
        tr = []
        for d in range(0, 1400, 2):                 # 約4年、2日おき
            day = datetime.datetime(2022, 1, 3, tzinfo=JST_) + datetime.timedelta(days=d)
            for h, r in ((6, 0.30 if d % 4 else 0.10), (8, 0.4 if d % 4 else -0.4), (10, 0.5 if d % 4 else -0.5)):
                t = int((day + datetime.timedelta(hours=h)).timestamp() * 1000)
                tr.append((t, "買い", {"advice": r}, 0.03))
        return B, tr

    def test_session_halves_verdict_and_rollover_cost(self):
        B, tr = self._trades()
        out = B.summarize_trades(tr, "advice")
        early, tokyo = out["by_session"]["早朝(6-9)"], out["by_session"]["東京(9-15)"]
        self.assertIn(early["verdict"], ("good", "und"))
        self.assertEqual(tokyo["verdict"], "und")
        self.assertIn("h1", early); self.assertEqual(early["years_plus"][0], early["years_plus"][1])
        self.assertEqual(early["roll"]["mult"], 10)
        self.assertLess(early["roll"]["avg_r"], early["avg_r"] - 0.1, "6〜7時のスプレッド拡大を入れていない")
        self.assertNotIn("roll", tokyo, "6〜7時が無い時間帯までコストを上げている")
        self.assertEqual(early["ex_roll"]["n"], 700, "6〜7時を除いた取引数が違う")
        self.assertEqual(early["ex_roll"]["verdict"], "und", "8時台だけなら勝ち負けは割れる")
        self.assertEqual(sorted(out["by_hour"]), ["06", "08", "10"])

    def test_status_and_notify_use_the_conservative_value(self):
        B, tr = self._trades()
        F._HIST5 = {"mtf": {"advice": B.summarize_trades(tr, "advice"), "symbols": {}}}
        ss = F.hist5_sessions("mtf")
        e = ss["早朝(6-9)"]
        self.assertTrue(e["ex_roll"]); self.assertEqual(e["n"], 700, "早朝を6〜7時込みの件数で出している")
        self.assertIsNotNone(e["roll_avg_r"])
        self.assertNotIn("years_plus", e, "6〜7時込みの年数を混ぜている")
        self.assertEqual(F.hist5_session_line("mtf", "東京(9-15)"), "", "未確定の時間帯まで通知に載せている")
        F._HIST5["mtf"]["advice"]["by_session"]["東京(9-15)"].update(verdict="bad", ci_hi=-0.01, avg_r=-0.05)
        line = F.hist5_session_line("mtf", "東京(9-15)")
        self.assertIn("🕒今の時間帯 東京(9-15)", line); self.assertIn("⛔負け確定", line)
        self.addCleanup(setattr, F, "_now_ts", F._now_ts)
        F._now_ts = lambda: datetime.datetime(2026, 11, 25, 6, 30, tzinfo=F.JST).timestamp()
        self.assertEqual(F.hist5_session_line("mtf"), "", "ロールオーバー中に検証の値を添えている")

class LineBudgetTest(RunTestCase):
    """LINEは月200通。急ぐ通知だけをLINEへ、1日の配分を超えたらエントリーはメールだけ。"""

    def test_weekdays_and_budget(self):
        d = datetime.date(2026, 12, 1)                       # 火曜。12月の平日は残り23日
        self.assertEqual(F._weekdays_left(d), 23)
        self.assertEqual(F._weekdays_left(datetime.date(2026, 12, 26)), 4)   # 土曜→28〜31日
        lq = {"used": 0, "limit": 200, "day": "2026-12-01", "day_start": 0}
        b = F.line_day_budget(lq, d)
        self.assertEqual(b["budget"], (200 - F.line_reserve(d)) // 23)
        self.assertTrue(b["entry_ok"])
        b = F.line_day_budget(dict(lq, used=8), d)
        self.assertEqual((b["today"], b["entry_ok"]), (8, False))
        # 前日の記録しか無い時は、前日までの数を今日の起点にする
        b = F.line_day_budget({"used": 50, "limit": 200, "day": "2026-11-30", "day_start": 40}, d)
        self.assertEqual(b["today"], 0)
        self.assertIsNone(F.line_day_budget(None, d))

    def test_day_start_is_kept_through_the_day_and_resets_monthly(self):
        month = datetime.datetime.now(F.JST).strftime("%Y-%m")
        self.write(F.LINE_QUOTA_FILE, {"month": month, "used": 30, "limit": 200, "day": "2000-01-01"})
        F.save_line_quota(33, 200)                       # 今日の最初の記録＝前日までの30が起点
        F.save_line_quota(35, 200)
        q = F.load_line_quota()
        self.assertEqual((q["used"], q["day_start"]), (35, 30), "その日の起点が動いている")
        self.write(F.LINE_QUOTA_FILE, dict(q, day="2000-01-01"))
        F.save_line_quota(36, 200)
        self.assertEqual(F.load_line_quota()["day_start"], 35, "日付が変わったのに起点を取り直していない")
        self.write(F.LINE_QUOTA_FILE, dict(q, month="2000-01", day="2000-01-31"))
        F.save_line_quota(2, 200)
        self.assertEqual(F.load_line_quota()["day_start"], 0, "月が変わったのに前月の数を起点にしている")

    def test_reference_signals_go_to_mail_only(self):
        self.assertFalse(F.NOTIFY_SUB_TO_LINE)

    def test_entries_held_back_after_budget_but_lock_still_goes(self):
        sent, mails = [], []
        for name in ("notify_line", "notify_mail", "check_line_quota", "line_day_budget"):
            self.addCleanup(setattr, F, name, getattr(F, name))
        os.environ["LINE_CHANNEL_ACCESS_TOKEN"] = "x"
        self.addCleanup(os.environ.pop, "LINE_CHANNEL_ACCESS_TOKEN", None)
        F.notify_line = lambda t: (sent.append(t), True)[1]
        F.notify_mail = lambda sub, body: (mails.append(body), True)[1]
        F.check_line_quota = lambda token=None: (100, 200)
        F.line_day_budget = lambda lq, today=None: {"budget": 8, "today": 8, "entry_ok": False}
        self.write(F.MODE_FILE, {"mode": "mtf"})
        self.write(F.POSITIONS_FILE, {"positions": []})
        for name in ("entry_side", "mtf_view", "spread_blocks_entry", "market_is_open"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.entry_side = lambda s_, t_, r_, th_, aligned=None, pullback=None: ("買い" if s_ == "USD_JPY" else None)
        F.mtf_view = lambda symbol: {"aligned": 1, "label": "1h↑ / 4h↑"}
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.market_is_open = lambda: True
        F.main()
        self.assertEqual(sent, [], "配分を使い切ったのにエントリーをLINEへ送っている")
        self.assertTrue(any("USD_JPY" in m for m in mails), "メールには届けること")

class MonthlyReportTest(unittest.TestCase):
    """スキル「FX勝」の月次レポート。数字は記録簿(trade_review)から計算し、PDFは6ページ。"""

    @classmethod
    def setUpClass(cls):
        import monthly_report as MR
        cls.MR = MR

    def _bt(self):
        rnd = random.Random(5)
        trades = []
        base = datetime.datetime(2026, 9, 1, 9, 0)
        for i in range(330):
            o = base + datetime.timedelta(hours=7 * i)
            r = rnd.choice([-1.0, -1.0, -1.0, 1.6, 1.6])
            mfe = rnd.choice([0.1, 0.6, 1.2])
            trades.append({"id": f"p{i}", "at": o.strftime("%Y-%m-%d %H:%M"), "month": o.strftime("%Y-%m"),
                           "symbol": rnd.choice(["USD_JPY", "EUR_JPY", "AUD_JPY"]), "side": rnd.choice(["買い", "売り"]),
                           "mode": rnd.choice(["swing", "day", "mtf"]), "result": "tp" if r > 0 else "sl", "r": r,
                           "mfe": mfe, "mae": 0.3, "mins": 120, "hour": "東京(9-15)", "adx": 25.0,
                           "mtf_vs_entry": "順張り", "conf_mark": rnd.choice(["🔴 見送り", "🟡 保留・検討", "🟢 エントリーOK"]),
                           "news_near": False, "alt": {"be05": 0.0 if r < 0 and mfe >= 0.5 else r, "be08": r,
                                                       "trail10": r, "be05_trail": r}})
        return {"trade_review": {"generated_at": "2026-11-30 11:19 JST", "assumption": "テスト", "trades": trades},
                "hist5": {"day": {"advice": {"all": {"n": 100, "avg_r": -0.05, "ci_lo": -0.08, "ci_hi": -0.02},
                                             "first_half": {"avg_r": -0.04}, "second_half": {"avg_r": -0.06},
                                             "verdict": "bad", "from": "2021-12-01", "to": "2026-11-27",
                                             "by_session": {"早朝(6-9)": {"n": 10, "avg_r": 0.3, "verdict": "good",
                                                            "ex_roll": {"n": 5, "avg_r": 0.0, "verdict": "und"}}}},
                                   "symbols": {}}}}

    def test_compute_numbers_come_from_the_records(self):
        S = self.MR.compute(self._bt(), "2026-11", {"events": [{"country": "USD", "time": "2026-12-04 22:30",
                                                                "title": "NFP"}]})
        T = [t for t in self._bt()["trade_review"]["trades"] if t["month"] == "2026-11"]
        self.assertEqual(S["all"]["n"], len(T))
        self.assertAlmostEqual(S["all"]["sum"], sum(t["r"] for t in T), places=1)
        self.assertEqual(S["months"], ["2026-09", "2026-10", "2026-11"])
        self.assertEqual((S["m"], S["nm"]), (11, 12))
        self.assertEqual(S["sl_run"], sum(1 for t in T if t["result"] == "sl" and t["mfe"] >= 0.5))
        self.assertEqual(len(S["events"]), 1)
        self.assertLessEqual(len(S["causes"]), 3)
        self.assertTrue(all(c["agg"]["sum"] < 0 and c["agg"]["n"] >= self.MR.MIN_BUCKET for c in S["causes"]))
        self.assertEqual(len({c["dim"] for c in S["causes"]}), len(S["causes"]), "同じ切り口を2枚出している")
        self.assertEqual(S["hist5_sess"]["mirage"], [("day", 0.3, 0.0)], "6〜7時を除くと消える勝ちを拾えていない")

    def test_rule_filter_is_applied_without_peeking(self):
        MR = self.MR
        o = datetime.datetime(2026, 11, 2, 10, 0)
        mk = lambda i, r: {"o": o + datetime.timedelta(hours=i), "c": o + datetime.timedelta(hours=i, minutes=30), "r": r}
        ts = [mk(0, -1), mk(1, -1), mk(2, 1.6), mk(3, 1.6)]
        kept = MR._rule_filter(ts)
        self.assertEqual(len(kept), 2, "同じ日に2連敗した後の取引は入らない（後の勝ちで連敗が戻ってはいけない）")
        six = [mk(i, 1.6) for i in range(7)]
        self.assertEqual(len(MR._rule_filter(six)), MR.MAX_PER_DAY, "1日の上限を超えている")

    def test_default_month_is_the_last_finished_month(self):
        MR = self.MR
        self.assertEqual(MR.default_month(datetime.date(2026, 12, 1), {"2026-11", "2026-12"}), "2026-11")
        self.assertEqual(MR.default_month(datetime.date(2027, 1, 5), {"2026-12"}), "2026-12")
        self.assertEqual(MR.default_month(datetime.date(2026, 12, 1), {"2026-10"}), "2026-10", "記録の無い月を選んでいる")

    def test_missing_month_is_reported(self):
        with self.assertRaises(SystemExit):
            self.MR.compute(self._bt(), "2025-01")

    def test_pdf_has_six_pages_and_no_emoji_boxes(self):
        try:
            import reportlab.pdfgen.canvas  # noqa: F401
            self.MR._font()
        except Exception as e:
            self.skipTest(f"PDFを作る環境が無い: {e}")
        out = os.path.join(tempfile.mkdtemp(), "r.pdf")
        S = self.MR.compute(self._bt(), "2026-11", {})
        self.MR.render(S, out)
        with open(out, "rb") as f:
            raw = f.read()
        self.assertEqual(len(re.findall(rb"/Type\s*/Page(?!s)", raw)), 6, "ページ数が6でない")
        self.assertGreater(len(raw), 20000)
        for k, v in self.MR.MARK_JA.items():
            self.assertEqual(self.MR.disp(k), v)
            self.assertFalse(any(ord(ch) > 0x1F000 for ch in v), "絵文字が残っている（PDFのフォントに無い）")

class TpExtendSimTest(unittest.TestCase):
    """TPの手前で伸ばす降り方のシミュレーション（足は (high, low, close)）。"""

    def setUp(self):
        self._p = F.P
        F.P = dict(F.PARAMS["mtf"])          # tsr 1.6
        self.addCleanup(setattr, F, "P", self._p)

    def _bars(self, path_r, entry=100.0, sl_pips=10.0):
        risk = sl_pips * F.PIP_SIZE
        return [(entry + h * risk, entry + l * risk, entry + c * risk) for h, l, c in path_r], entry, sl_pips

    def test_runs_further_after_trigger(self):
        tsr = F.P["tsr"]
        bars, e, sp = self._bars([(0, 0, 0), (0.95 * tsr, 0.3, 0.9 * tsr), (tsr + 1.2, tsr - 0.1, tsr + 1.0),
                                  (tsr + 1.0, -2.0, -2.0)])
        r = F._simulate_tp_extend(bars, 0, "買い", e, sp)
        self.assertAlmostEqual(r["x_oco"], tsr)
        self.assertAlmostEqual(r["x_lock"], tsr)
        self.assertAlmostEqual(r["x_ext1"], tsr + 1.0)
        self.assertAlmostEqual(r["x_ext2"], tsr - F.TP_EXT_AFTER_BUF, msg="元のTPを越えた後は、元のTPの少し下で守る")
        self.assertAlmostEqual(r["x_run"], tsr + 1.2 - 0.5)

    def test_unresolved_trade_is_dropped_from_every_variant(self):
        # 元のTPには届いたが、伸ばした形はデータの終わりまで決着しない → 取引ごと外す（形ごとの件数をそろえる）
        tsr = F.P["tsr"]
        bars, e, sp = self._bars([(0, 0, 0), (0.95 * tsr, 0.3, 0.9 * tsr), (tsr + 0.3, tsr - 0.1, tsr + 0.2)])
        self.assertEqual(F._simulate_tp_extend(bars, 0, "買い", e, sp), {})

    def test_turn_back_before_tp_keeps_half(self):
        tsr = F.P["tsr"]
        bars, e, sp = self._bars([(0, 0, 0), (0.95 * tsr, 0.3, 0.9 * tsr), (0.9 * tsr, -1.5, -1.2)])
        r = F._simulate_tp_extend(bars, 0, "買い", e, sp)
        self.assertAlmostEqual(r["x_oco"], -1.0)
        for k in ("x_lock", "x_ext1", "x_ext2", "x_run"):
            self.assertAlmostEqual(r[k], tsr * 0.5, msg=k)

    def test_trigger_bar_that_reaches_tp_fills_at_tp(self):
        tsr = F.P["tsr"]
        bars, e, sp = self._bars([(0, 0, 0), (tsr + 0.5, 0.2, tsr)])
        r = F._simulate_tp_extend(bars, 0, "売り" if False else "買い", e, sp)
        self.assertTrue(all(abs(v - tsr) < 1e-9 for v in r.values()), "同じ足でTPに届いたのに伸ばしている")

    def test_sell_side_is_mirrored(self):
        tsr = F.P["tsr"]
        bars, e, sp = self._bars([(0, 0, 0), (-0.3, -0.95 * tsr, -0.9 * tsr), (tsr * -0.9 + 0.1, -(tsr + 1.2), -(tsr + 1.0)),
                                  (2.0, -(tsr + 1.0), 2.0)])
        r = F._simulate_tp_extend(bars, 0, "売り", e, sp)
        self.assertAlmostEqual(r["x_ext1"], tsr + 1.0)
        self.assertAlmostEqual(r["x_run"], tsr + 1.2 - 0.5)

class TpExtendLiveTest(RunTestCase):
    """TPの手前で伸ばす通知（本番）。①70%でTPを+2R先へ・逆指値をTPの半分へ ②元のTPを越えたら逆指値を元のTP−0.2Rへ。"""
    P0 = {"id": "x1", "symbol": "USD_JPY", "side": "long", "entry": 100.0, "lot": 1000,
          "tp_pips": 36.0, "sl_pips": 20.0, "status": "open", "mode": "swing"}     # tsr 1.8, 1R=0.20円

    def info(self, cur):
        return F.position_pl(self.P0, {"USD_JPY": {"bid": cur, "ask": cur + 0.003}})

    def test_stage1_at_90_percent(self):
        cur = 100.0 + 0.95 * 1.8 * 0.2                      # TPまで95%
        st, msg, ext = F.tp_ext_message(0, self.P0, self.info(cur), "long", "swing", cur)
        self.assertEqual(st, 1)
        self.assertIn("🚀 TPを伸ばす [swing] USD_JPY (買い)", msg)
        self.assertAlmostEqual(ext["tp"], round(100.0 + (1.8 + 2.0) * 0.2, 3))
        self.assertAlmostEqual(ext["sl"], round(100.0 + 0.9 * 0.2, 3))
        self.assertIn(str(ext["tp"]), msg); self.assertIn(str(ext["sl"]), msg)

    def test_no_signal_below_trigger_or_after_tp_was_passed(self):
        cur = 100.0 + 0.6 * 1.8 * 0.2
        self.assertEqual(F.tp_ext_message(0, self.P0, self.info(cur), "long", "swing", cur)[:2], (0, None))
        cur = 100.0 + 0.72 * 1.8 * 0.2                      # 70%を越えたら出す（早めて間に合うように）
        self.assertEqual(F.tp_ext_message(0, self.P0, self.info(cur), "long", "swing", cur)[0], 1)
        # 回の合間に元のTPを越えていた＝OCOが約定しているはず
        mfe = 100.0 + 1.9 * 0.2
        self.assertEqual(F.tp_ext_message(0, self.P0, self.info(100.3), "long", "swing", mfe)[:2], (0, None))
        # 対象外のモード
        cur = 100.0 + 0.95 * 1.8 * 0.2
        self.assertEqual(F.tp_ext_message(0, self.P0, self.info(cur), "long", "scalp", cur)[:2], (0, None))

    def test_stage2_after_crossing_and_keeps_higher_lock(self):
        mfe = 100.0 + 1.85 * 0.2; cur = 100.0 + 1.7 * 0.2
        st, msg, ext = F.tp_ext_message(1, self.P0, self.info(cur), "long", "swing", mfe)
        self.assertEqual(st, 2)
        self.assertAlmostEqual(ext["sl"], round(100.0 + 1.6 * 0.2, 3), msg="元のTPの0.2R下")
        # トレールの方が上なら、そちらを下回る位置へは下げない
        st, msg, ext = F.tp_ext_message(1, self.P0, self.info(cur), "long", "swing", mfe, lock_r=1.65)
        self.assertAlmostEqual(ext["lock_r"], 1.65)
        # もう一段上げた後は何も出さない
        self.assertEqual(F.tp_ext_message(2, self.P0, self.info(cur), "long", "swing", mfe)[1], None)

    def test_sell_side(self):
        p = dict(self.P0, side="short")
        cur = 100.0 - 0.95 * 1.8 * 0.2
        info = F.position_pl(p, {"USD_JPY": {"bid": cur - 0.003, "ask": cur}})
        st, msg, ext = F.tp_ext_message(0, p, info, "short", "swing", cur)
        self.assertEqual(st, 1)
        self.assertIn("(売り)", msg)
        self.assertLess(ext["tp"], 100.0 - 1.8 * 0.2, "売りなら伸ばしたTPは元のTPより下")
        self.assertLess(ext["sl"], 100.0)

    def test_check_positions_sends_once_and_uses_extended_tp(self):
        for name in ("position_advice", "score_pair", "mtf_basis"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        seen_tp = []
        def adv(p, t, sc, mfe=None):
            seen_tp.append(F._tp_sl_prices(p)[0])
            cur = t[p["symbol"]]["bid"]
            return {"level": "hold", "label": "🟢 ホールド", "reason": "x", "mfe": max(cur, mfe or cur)}
        F.position_advice = adv
        F.score_pair = lambda s: {}
        F.mtf_basis = lambda s, side: None
        data = {"positions": [dict(self.P0)]}
        cur = 100.0 + 0.95 * 1.8 * 0.2
        tk = {"USD_JPY": {"bid": cur, "ask": cur + 0.003}}
        mail, line, amap, ev = F.check_positions(data, tk, {}, market_open=True)
        self.assertTrue(any("🚀 TPを伸ばす" in m for m in mail))
        self.assertTrue(any(k == "exit" and "🚀" in m for k, m in line), "LINEに乗っていない")
        self.assertIn(("ext", "USD_JPY"), ev)
        a = amap["x1"]; self.assertEqual(a["ext"], 1)
        prev = {"x1": {"mfe": a["mfe"], "lock_r": a["lock_r"], "ext": a["ext"], "ext_tp": a["ext_tp"],
                       "ext_sl": a["ext_sl"], "adv_level": a["level"]}}
        mail, line, amap, ev = F.check_positions(data, tk, prev, market_open=True)
        self.assertFalse(any("🚀" in m for m in mail), "同じ段階で二度送っている")
        self.assertAlmostEqual(seen_tp[-1], a["ext_tp"], msg="伸ばした後も元のTPで判定している")
        self.assertIn("🚀TP延長", F.mail_subject([], [("ext", "USD_JPY")], 0))

    def _cp(self, adv_extra):
        for name in ("position_advice", "score_pair", "mtf_basis"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        def adv(p, t, sc, mfe=None):
            cur = t[p["symbol"]]["bid"]
            return dict({"level": "hold", "label": "🟢 ホールド", "reason": "x", "mfe": cur}, **adv_extra)
        F.position_advice = adv
        F.score_pair = lambda s: {}
        F.mtf_basis = lambda s, side: None
        cur = 100.0 + 0.93 * 1.8 * 0.2
        return F.check_positions({"positions": [dict(self.P0)]}, {"USD_JPY": {"bid": cur, "ask": cur + 0.003}}, {},
                                 market_open=True)

    def test_no_extend_when_tp_was_touched_between_checks(self):
        """2026-12-02 GBP/JPY: 現在値は93%だが、5分の間に高値がTPに触れてOCOが約定していた"""
        mail, line, amap, ev = self._cp({"level": "take", "label": "🎯 TP接触（要確認）", "hit_tp": True,
                                         "touched": True})
        self.assertFalse(any("🚀" in m for m in mail), "約定済みのはずなのに伸ばす合図を出している")
        mail, line, amap, ev = self._cp({"bar_best": 100.0 + 1.85 * 0.2})
        self.assertFalse(any("🚀" in m for m in mail), "足の高値で元のTPを越えていたのに伸ばす合図を出している")
        mail, line, amap, ev = self._cp({"bar_best": 100.0 + 0.95 * 1.8 * 0.2})
        self.assertTrue(any("🚀" in m for m in mail))

class LimitEntrySimTest(unittest.TestCase):
    """指値で有利な価格に入る検証。TP/SLの価格は成行と同じ。結果は成行の1R単位。"""

    def setUp(self):
        self._p = F.P
        F.P = dict(F.PARAMS["mtf"])          # tsr 1.6
        self.addCleanup(setattr, F, "P", self._p)

    def _run(self, path_r, side="買い"):
        risk = 10 * F.PIP_SIZE; e = 100.0; d = 1 if side == "買い" else -1
        oh = [(e + h * risk, e + l * risk, e + c * risk) for h, l, c in path_r]
        tp = e + d * 1.6 * risk; sl = e - d * risk
        return F._simulate_limit_entry(oh, 0, side, e, tp, sl, 10)

    def test_filled_then_tp_gives_bigger_win(self):
        r = self._run([(0, 0, 0), (0.1, -0.25, -0.2), (1.7, -0.1, 1.6)])
        self.assertAlmostEqual(r["lim20"], 1.8)          # TP は 1.6R + 0.2R
        self.assertAlmostEqual(r["lim20_f"], 1.8)
        self.assertAlmostEqual(r["lim10"], 1.7)
        self.assertEqual(r["lim30"], 0.0, "届いていない深さは見送り（0R）")
        self.assertNotIn("lim30_f", r)

    def test_filled_then_sl_gives_smaller_loss(self):
        r = self._run([(0, 0, 0), (0.0, -0.35, -0.3), (0.0, -1.1, -1.0)])
        self.assertAlmostEqual(r["lim30"], -0.7)         # SL は 1R − 0.3R

    def test_sl_in_fill_bar_counts_as_loss(self):
        r = self._run([(0, 0, 0), (2.0, -1.2, 1.8)])     # 同じ足で指値・SL・TPすべてに触れた
        self.assertAlmostEqual(r["lim20"], -0.8)

    def test_only_valid_bars_are_waited(self):
        far = [(0, 0, 0)] + [(0.05, -0.05, 0)] * F.VALID_BARS + [(0, -0.6, -0.5), (1.7, 0, 1.6)]
        r = self._run(far)
        self.assertEqual(r["lim50"], 0.0, "有効時間を過ぎてから約定している")

    def test_sell_is_mirrored(self):
        r = self._run([(0, 0, 0), (0.25, -0.1, 0.2), (0.1, -1.7, -1.6)], side="売り")
        self.assertAlmostEqual(r["lim20"], 1.8)

class MarginRatioTest(RunTestCase):
    """証拠金維持率。2026-12-12 GBP/JPY 売り 11,000通貨（25倍の上限を少し超えた数）を夜またぎで持ち、追証になった。
       GMOの画面: 時価評価総額 90,593円・評価損益 -2,101円・維持率 98.73%。"""
    J = datetime.timezone(datetime.timedelta(hours=9))
    POS = {"id": "g1", "symbol": "GBP_JPY", "side": "short", "entry": 208.336, "lot": 11000, "status": "open",
           "sl_pips": 40, "tp_pips": 60, "mode": "swing"}
    TK = {"GBP_JPY": {"bid": 208.518, "ask": 208.527}, "USD_JPY": {"bid": 160.0, "ask": 160.002}}

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, F, "_MARGIN", F._MARGIN)
        F._MARGIN = None                      # ほかのテストの main() が残した維持率を使わない
        self.addCleanup(setattr, F, "ACCOUNT_JPY", F.ACCOUNT_JPY)
        F.ACCOUNT_JPY = 0
        self.addCleanup(setattr, F, "DATA_DIR", F.DATA_DIR)
        F.DATA_DIR = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, F.DATA_DIR, True)
        self.write(F.data_path("account.json"), {"equity": 92694})
        self.sent = []

    def tick(self, data, wd_hour=(3, 22), market=True):
        now = datetime.datetime(2026, 12, 7 + wd_hour[0], wd_hour[1], 0, tzinfo=self.J)   # 12/7 は月曜
        return F.margin_tick(data, self.TK, market, now=now, line=lambda m: self.sent.append(m),
                             mail=lambda s, b: None)

    def test_reproduces_gmo_ratio(self):
        ms = F.margin_status({"positions": [dict(self.POS)]}, self.TK)
        self.assertAlmostEqual(ms["pct"], 98.7, delta=0.1, msg="GMOの画面の 98.73% と合わない")
        self.assertIn("約4,000通貨 決済すると維持率150%", F.margin_message(ms))

    def test_alerts_once_a_day_below_120(self):
        data = {"positions": [dict(self.POS)]}
        self.tick(data); self.tick(data)
        self.assertEqual(len(self.sent), 1, "同じ日に何度も送っている")
        self.assertIn("証拠金維持率 99%", self.sent[0])
        self.tick(data, wd_hour=(4, 8))                                       # 翌朝。追証の判定は終わった後なので送らない
        self.assertEqual(len(self.sent), 1, "NYクローズの判定が終わった直後の朝に送り直している")

    def test_engine_runs_on_push_only_for_main(self):
        """作業ブランチへの push でも本番の通知が動き、維持率の警告が二重に届いた。"""
        with open(os.path.join(ROOT, ".github", "workflows", "fx-signal.yml"), encoding="utf-8") as f:
            push = f.read().split("  push:", 1)[1].split("workflow_dispatch", 1)[0]
        self.assertIn("branches: [main]", push)
        self.assertIn("data/positions.json", push)

    def test_reminds_in_the_evening_before_the_ny_close(self):
        """2026-12-22 維持率101%の建玉: 2回目の警告が朝7時過ぎ＝判定の直後に届いていた。手を打てる夜20時に送る。"""
        data = {"positions": [dict(self.POS, lot=10500)]}                     # 維持率 約103%
        self.tick(data, wd_hour=(1, 1)); self.assertEqual(len(self.sent), 1)  # 火曜 1時に建てた → すぐ送る
        self.tick(data, wd_hour=(1, 8)); self.tick(data, wd_hour=(1, 19))
        self.assertEqual(len(self.sent), 1)
        self.tick(data, wd_hour=(1, 20)); self.tick(data, wd_hour=(1, 23))
        self.assertEqual(len(self.sent), 2, "夜20時（次のNYクローズの前）に知らせていない")

    def test_falling_below_100_is_sent_again_at_once(self):
        """101%で1回送ったあと100%を割っても、同じ日は何も送っていなかった。"""
        near = {"positions": [dict(self.POS, lot=10500)]}
        self.tick(near); self.assertEqual(len(self.sent), 1)
        self.assertRegex(self.sent[0], r"あと約[\d.]+pips")
        below = {"positions": [dict(self.POS, lot=10500, entry=207.7)]}       # 含み損が増えて100%を割る
        self.assertLess(F.margin_status(below, self.TK)["pct"], 100)
        self.tick(below); self.tick(below)
        self.assertEqual(len(self.sent), 2); self.assertIn("🚨", self.sent[1])
        self.tick(near); self.assertEqual(len(self.sent), 2, "100%をまたいで行き来するたびに送っている")

    def test_pips_to_margin_call_is_exact(self):
        for side, lot in (("short", 10500), ("long", 9000)):
            p = dict(self.POS, side=side, lot=lot)
            d = F.pips_to_margin_call(F.margin_status({"positions": [p]}, self.TK))
            mv = d * 0.01 * (1 if side == "short" else -1)
            tk = {"GBP_JPY": {k: v + mv for k, v in self.TK["GBP_JPY"].items()}}
            self.assertAlmostEqual(F.margin_status({"positions": [p]}, tk)["pct"], 100.0, delta=0.15)

    def test_double_registration_is_pointed_out(self):
        """2026-12-22 同じ建玉を18秒差で2回登録し、「維持率50%」（ロスカット寸前）の誤った警告が届いた。"""
        a, b = dict(self.POS), dict(self.POS, id="g2")
        m = F.margin_message(F.margin_status({"positions": [a, b]}, self.TK))
        self.assertIn("二重登録", m)
        self.assertNotIn("二重登録", F.margin_message(F.margin_status({"positions": [a, dict(b, entry=208.0)]}, self.TK)))

    def test_carry_navi_positions_count_in_the_engine_too(self):
        """資金はCarry Naviと1つの財布。画面だけが合算し、エンジンの維持率とロットには入っていなかった。"""
        self.addCleanup(setattr, F, "_CARRY", F._CARRY)
        pos = {"positions": [dict(self.POS, lot=5000)]}
        base = F.margin_status(pos, self.TK)
        F._CARRY = F.carry_margin({"positions": [{"sym": "MXN_JPY", "lot": 1, "entry": 8.0}]},
                                  {"pairs": [{"symbol": "MXN_JPY", "bid": 8.5, "qjpy": 1.0}]})
        self.assertEqual((F._CARRY["need"], F._CARRY["pnl"], F._CARRY["n"]), (10000 * 8.5 / 25, 5000.0, 1))
        ms = F.margin_status(pos, self.TK)
        self.assertAlmostEqual(ms["need_yen"], base["need_yen"] + 3400, delta=1)
        self.assertAlmostEqual(ms["value_yen"], base["value_yen"] + 5000, delta=1)
        self.assertEqual(F.carry_margin(None, None)["n"], 0, "読めない時は0として続ける")

    def test_gotobi_says_why_there_is_no_lot(self):
        """枠がいっぱいで0通貨なのに「資金の設定が無い」と出ていた。先の日付の五十日は、今の建玉を引かない。"""
        F._MARGIN = F.margin_status({"positions": [dict(self.POS)]}, self.TK)
        pl = F.gotobi_plan(self.TK)
        self.assertEqual(pl["units"], 0)
        m = F.gotobi_open_message(pl)
        self.assertIn("枠がいっぱい", m); self.assertNotIn("資金の設定が無い", m)
        self.assertEqual(F.gotobi_plan(self.TK, alone=True)["units"], 6000)

    def test_quiet_when_safe_or_market_closed(self):
        small = dict(self.POS, lot=5000)                                     # 維持率 約217%
        self.tick({"positions": [small]})
        self.tick({"positions": [dict(self.POS)]}, market=False)
        self.assertEqual(self.sent, [])

    def test_friday_night_uses_the_stricter_line(self):
        mid = dict(self.POS, lot=8000)                                       # 維持率 約136%（120%より上・150%より下）
        self.tick({"positions": [mid]})                                      # 木曜の夜 → 送らない
        self.assertEqual(self.sent, [])
        self.tick({"positions": [mid]}, wd_hour=(4, 21))                     # 金曜 21時 → 週末前なので送る
        self.assertEqual(len(self.sent), 1); self.assertIn("週末", self.sent[0])

    def test_gotobi_only_is_not_a_margin_call_risk(self):
        g = {"id": "go", "symbol": "USD_JPY", "side": "long", "entry": 160.0, "lot": 14000, "status": "open",
             "strategy": "gotobi"}                                           # 維持率 約103%。9:55に決済するので追証をまたがない
        ms = self.tick({"positions": [g]}, wd_hour=(3, 8))
        self.assertTrue(ms["only_gotobi"]); self.assertEqual(self.sent, [])

    def test_gotobi_lot_leaves_room_for_other_positions(self):
        self.addCleanup(setattr, F, "_MARGIN", None)
        self.addCleanup(setattr, F, "BT_FILE", F.BT_FILE)
        F.BT_FILE = F.data_path("backtest.json")
        self.write(F.BT_FILE, {"gotobi_oco": {"pick": {"tp": 50, "sl": 30, "avg_pips": 2.567}}})
        alone = F.gotobi_plan(self.TK)["units"]
        F._MARGIN = F.margin_status({"positions": [dict(self.POS, lot=5000)]}, self.TK)
        withother = F.gotobi_plan(self.TK)["units"]
        self.assertEqual(alone, 6000)                                   # 既定2%。実効15倍の上限(8,000)より小さい
        self.assertLess(withother, alone, "ほかの建玉の名目を足していない")
        ms = F._MARGIN
        self.assertEqual(withother, int((ms["value_yen"] * 15 - ms["need_yen"] * 25) / 160.002 // 1000 * 1000))

    def test_gotobi_risk_pct_follows_the_app_choice(self):
        self.addCleanup(setattr, F, "_MARGIN", None)
        self.write(F.data_path("account.json"), {"equity": 90143, "gotobi_risk_pct": 5})
        self.assertEqual(F.gotobi_risk_pct(), 5.0)
        pl = F.gotobi_plan(self.TK)
        self.assertEqual(pl["units"], 8000, "5%でも実効レバレッジ15倍で止めていない")   # 5%なら15,000だが15倍の上限
        self.write(F.data_path("account.json"), {"equity": 90143, "gotobi_risk_pct": 7})
        self.assertEqual(F.gotobi_risk_pct(), 2.0, "選べない値をそのまま使っている")

    def test_lot_cap_is_the_same_in_engine_and_screen(self):
        """ロットの計算は1つ（engine の lot_cap と画面の lotCap）。同じ入力で同じ数を返すか、node で実際に回して比べる。"""
        import shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        js = src[src.index("// LOTCAP-BEGIN"):src.index("// LOTCAP-END")]
        with open(os.path.join(ROOT, "data", "risk_rules.json"), encoding="utf-8") as f:
            rules = json.load(f)
        for k in ("leverage", "eff_lev_cap", "margin_warn_pct", "gotobi_risk_pct", "lot_step"):
            self.assertIn(f"{k}:{rules[k]}", src, f"画面の既定値 {k} が risk_rules.json とずれている")
        self.assertEqual(rules["margin_warn_pct"], F.MARGIN_SAFE_PCT)
        cases = [(sl, rp, eq, px, used, val) for sl in (0, 12.5, 30, 80) for rp in (1, 2, 5)
                 for eq in (0, 50000, 90481, 1234567) for px in (0.65, 107.3, 157.512, 206.5)
                 for used, val in ((0, None), (20000, 88000), (60000, 70000))]
        code = ("const RISK_RULES=" + json.dumps(rules) + ";\n" + js
                + "\nconst C=" + json.dumps(cases) + ";console.log(JSON.stringify(C.map(c=>lotCap(c[0],c[1],c[2],c[3],c[4],c[5]))));")
        out = json.loads(subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout)
        for c, j in zip(cases, out):
            self.assertEqual(F.lot_cap(*c, rules=rules), j, f"エンジンと画面でロットがずれる: {c}")

    def test_lot_check_and_duplicate_on_screen(self):
        """2026-12-22 の実例: 資金87,121円で AUD/JPY 20,000通貨（実効24倍）。画面の判定を node で実際に回す。"""
        import shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        cut = lambda a: src[src.index(f"// {a}-BEGIN"):src.index(f"// {a}-END")]
        with open(os.path.join(ROOT, "data", "risk_rules.json"), encoding="utf-8") as f:
            rules = f.read()
        code = ("const RISK_RULES=" + rules + ";" + cut("LOTCAP") + cut("LOTCHECK") + """
          const PL={eq:87121,plFx:0,plCa:0,used:0},P={symbol:'AUD_JPY',side:'long',entry:104.95,lot:20000};
          console.log(JSON.stringify([lotCheck(20000,104.95,PL,25),lotCheck(12000,104.95,PL,25),
            lotCheck(1000,104.95,{eq:87121,plFx:0,plCa:0,used:83960},25),lotCheck(0,104.95,PL,25),
            sameOpen([P],P).length,sameOpen([Object.assign({},P,{status:'closed'})],P).length,
            sameOpen([Object.assign({},P,{entry:104.96})],P).length]));""")
        big, ok, full, none, dup, closed, other = json.loads(
            subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout)
        self.assertTrue(big["over"]); self.assertEqual(big["max"], 12000)
        self.assertAlmostEqual(big["rate"], 103.8, delta=0.1); self.assertAlmostEqual(big["eff"], 24.1, delta=0.1)
        self.assertFalse(ok["over"]); self.assertTrue(full["over"]); self.assertEqual(full["max"], 0)
        self.assertIsNone(none); self.assertEqual((dup, closed, other), (1, 0, 0))

    def test_lot_typo_is_blocked_on_screen(self):
        """2026-12-22 の実例: 資金78,546円の時に GBP/JPY を 78,546通貨で登録できてしまい、維持率12%の警告になった。"""
        import shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        cut = lambda a: src[src.index(f"// {a}-BEGIN"):src.index(f"// {a}-END")]
        with open(os.path.join(ROOT, "data", "risk_rules.json"), encoding="utf-8") as f:
            rules = f.read()
        code = ("const RISK_RULES=" + rules + ";" + cut("LOTCAP") + cut("LOTCHECK") + """
          const PL={eq:78546,plFx:0,plCa:0,used:0};
          console.log(JSON.stringify([lotPhysical(78546,206.5,PL,25),lotPhysical(9000,206.5,PL,25),
            lotPhysical(12000,206.5,PL,25),lotPhysical(30000,206.5,PL,25),lotPhysical(1000,206.5,{eq:0},25)]));""")
        typo, ok, over_cap, impossible, none = json.loads(
            subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout)
        self.assertTrue(typo["block"]); self.assertIn("同じ数字", typo["why"])
        self.assertFalse(ok["block"])
        self.assertFalse(over_cap["block"], "上限超えでも建てられる数量は、今までどおり確認で通す")
        self.assertTrue(impossible["block"])
        self.assertIsNone(none)
        j = src.index("async function addPos(")
        body = src[j:j + 7500]
        self.assertLess(body.index("lotPhysical("), body.index("ghGet("), "保存した後に確かめている")

    def test_guards_on_screen(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("let lotBox='';")
        self.assertIn("unverifiedPos()", src[i:i + 200], "SL・数量が未登録の建玉があっても推奨を出している")
        self.assertIn("const LOSING_MODES=['scalp','day'];", src)
        i = src.index("function renderPoolBar(){")
        self.assertIn("P.rate<RISK_RULES.margin_alert_pct?'var(--down)'", src[i:i + 900], "維持率が低いのに棒が緑のまま")
        self.assertIn("callRoom(P)", src[i:i + 2600], "100%まであと何pipsかを画面に出していない")
        self.assertIn("!LOSING_MODES.includes(x)", src, "負け確定のモードを既定で隠していない")
        self.assertIn("gotobi_risk_pct:gotobiRisk()", src, "五十日のリスクの選択をエンジンへ渡していない")

    def test_screen_keeps_150_and_warns(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("const MARGIN_SAFE_PCT=150;", src)
        i = src.index("function recLot(")
        self.assertIn("lotCap(slPips,RISK.risk,RISK.cap,price,PL.used", src[i:i + 1200], "推奨の「最大」が共通の lotCap を通っていない")
        self.assertIn("追証ライン", src)
        j = src.index("async function addPos(")
        body = src[j:j + 6500]
        self.assertIn("lotCheck(", body, "登録の時に数量の上限を確かめていない")
        self.assertIn("if(POS_BUSY)", body, "保存中の二度押しで二重に登録される")
        self.assertIn("sameOpen(", body, "同じ建玉の二重登録を確かめていない")
        self.assertLess(body.index("lotCheck("), body.index("ghGet("), "保存した後に確かめている")


class GotobiNotifyTest(RunTestCase):
    """五十日の通知（7:30〜8:00に「8:00に買い」、9:40〜9:55に「決済」）。1日に1回ずつ・ロットは5%以内の最大。"""
    J = datetime.timezone(datetime.timedelta(hours=9))
    TK = {"USD_JPY": {"bid": 155.000, "ask": 155.002}}

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, F, "_MARGIN", F._MARGIN)
        F._MARGIN = None                      # ほかのテストの main() が残した維持率を使わない
        self.addCleanup(setattr, F, "ACCOUNT_JPY", F.ACCOUNT_JPY)
        F.ACCOUNT_JPY = 0
        self.addCleanup(setattr, F, "DATA_DIR", F.DATA_DIR)
        self.addCleanup(setattr, F, "BT_FILE", F.BT_FILE)
        F.DATA_DIR = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, F.DATA_DIR, True)
        F.BT_FILE = F.data_path("backtest.json")
        self.write(F.data_path("account.json"), {"equity": 90143})
        self.write(F.BT_FILE, {"gotobi": {"all": {"avg_pips": 2.933}},
                               "gotobi_risk": {"pick": {"stop": 30, "units": 13000},
                                               "variants": [{"stop": 30, "judge": {"all": {"avg_pips": 2.742}}}]},
                               "gotobi_oco": {"pick": {"tp": 50, "sl": 30, "avg_pips": 2.567, "winrate": 59}}})
        self.sent = []

    def tick(self, y, m, d, h, mi, market=True):
        now = datetime.datetime(y, m, d, h, mi, tzinfo=self.J)
        return F.gotobi_tick(now, self.TK, market, line=lambda t: self.sent.append(("line", t)),
                             mail=lambda s, b: self.sent.append(("mail", s)))

    def test_sends_open_once_then_close_once(self):
        self.assertIsNotNone(self.tick(2026, 12, 10, 7, 32))
        self.assertEqual([k for k, _ in self.sent], ["line", "mail"])
        msg = self.sent[0][1]
        self.assertIn("8:00に ドル円を【買い】6,000通貨", msg)             # 既定2%=1,803円÷30pips→6,000（実効15倍の上限は8,000）
        self.assertIn("逆指値（損切り）＝買った値段の30pips下（今の値段なら 154.702）", msg)
        self.assertIn("指値（利確）＝買った値段の50pips上（今の値段なら 155.502）", msg)
        self.assertIn("1回平均 +2.6pips・勝率59%", msg)
        self.assertIn("「🗓 五十日」を選ぶ", msg)
        self.assertIn("スプレッドが約2.8pipsより広ければ", msg)
        self.tick(2026, 12, 10, 7, 37); self.tick(2026, 12, 10, 8, 30)
        self.assertEqual(len(self.sent), 2, "同じ日に「買い」を2回送っている／時間外に送っている")
        info = self.tick(2026, 12, 10, 9, 42)
        self.assertEqual(len(self.sent), 4); self.assertIn("9:55に五十日のドル円を決済", self.sent[2][1])
        self.tick(2026, 12, 10, 9, 47)
        self.assertEqual(len(self.sent), 4)
        self.assertTrue(info["opened"] and info["closed"])

    def test_not_gotobi_or_market_closed_sends_nothing(self):
        self.assertIsNone(self.tick(2026, 12, 9, 7, 32))                       # 9日は五十日ではない
        self.assertIsNone(self.tick(2026, 12, 10, 7, 32, market=False))
        self.assertIsNone(self.tick(2026, 12, 10, 10, 5))                      # 10時以降は出さない
        self.assertEqual(self.sent, [])

    def test_weekend_gotobi_moves_to_friday_and_next_month_5th_can_land_in_this_month(self):
        off = lambda d: d.weekday() >= 5 or (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)
        self.assertTrue(F.is_gotobi(datetime.date(2026, 12, 4), off), "5日(土)→4日(金)にずらしていない")
        self.assertFalse(F.is_gotobi(datetime.date(2026, 12, 5), off))
        # 2025-01-05(日) → 1/3・1/2・1/1(休) → 12/31(休) → 2024-12-30
        self.assertTrue(F.is_gotobi(datetime.date(2024, 12, 30), off))

    def test_plan_uses_last_price_when_market_closed(self):
        self.addCleanup(setattr, F, "STATUS_FILE", F.STATUS_FILE)
        F.STATUS_FILE = F.data_path("status.json")              # 一時フォルダの中（本物の status.json を書き換えない）
        self.write(F.STATUS_FILE, {"pairs": [{"symbol": "USD_JPY", "bid": 155.0, "ask": 155.002}]})
        pl = F.gotobi_plan({})
        self.assertEqual(pl["units"], 6000); self.assertAlmostEqual(pl["sl_now"], 154.702)

    def test_year_end_gotobi_is_skipped(self):
        """事前登録（2026-12-20）で年末年始（12/24〜1/7）を外すと決まった。通知も次の五十日も飛ばす。"""
        D = datetime.date
        off = lambda d: d.weekday() >= 5 or (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)
        self.assertFalse(F.gotobi_trade_day(D(2026, 12, 25), off))
        self.assertTrue(F.gotobi_trade_day(D(2026, 12, 18), off))
        self.assertEqual(F.next_gotobi(D(2026, 12, 20), off), D(2027, 1, 8))
        self.assertEqual(F.gotobi_skipped(D(2026, 12, 20), off), [D(2026, 12, 25), D(2026, 12, 30), D(2027, 1, 5)])
        self.assertIsNone(self.tick(2026, 12, 25, 7, 32))
        self.assertEqual(self.sent, [], "年末年始の五十日に通知している")

    def test_next_gotobi(self):
        off = lambda d: d.weekday() >= 5 or (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)
        self.assertEqual(F.next_gotobi(datetime.date(2026, 12, 6), off), datetime.date(2026, 12, 10))
        self.assertEqual(F.next_gotobi(datetime.date(2026, 12, 10), off), datetime.date(2026, 12, 10))
        self.assertTrue(F.is_gotobi(datetime.date(2026, 12, 30), off), "12/31(休)→30日")
        self.assertEqual(F.next_gotobi(datetime.date(2026, 11, 26), off), datetime.date(2026, 11, 30))

    def test_gotobi_position_gets_no_other_mode_advice(self):
        pos = {"id": "g1", "symbol": "USD_JPY", "side": "long", "entry": 155.0, "lot": 14000, "tp_pips": 50,
               "sl_pips": 30, "status": "open", "strategy": "gotobi", "mode": "mtf"}
        res = F.check_positions({"positions": [pos]}, {"USD_JPY": {"bid": 155.40, "ask": 155.402}})
        mail, line, adv = res[0], res[1], res[2]
        self.assertEqual((mail, line), ([], []), "五十日の建玉に、ほかのモードの通知を出している")
        self.assertNotIn("g1", adv)

    def test_auto_registration_in_the_gotobi_morning_becomes_gotobi(self):
        self.addCleanup(setattr, F, "gotobi_window", F.gotobi_window)
        F.gotobi_window = lambda now=None: True
        data = {"positions": [
            {"id": "a", "symbol": "USD_JPY", "side": "long", "entry": 160.70, "lot": 13000, "status": "open", "auto": True},
            {"id": "b", "symbol": "USD_JPY", "side": "short", "entry": 160.70, "lot": 1000, "status": "open", "auto": True,
             "auto_set": True}]}
        msgs, changed = F.auto_set_levels(data)[:2]
        a = data["positions"][0]
        self.assertEqual((a["strategy"], a["tp_pips"], a["sl_pips"], a["auto"]), ("gotobi", 50.0, 30.0, False))
        self.assertTrue(changed); self.assertIn("五十日として登録", msgs[0])
        self.assertNotIn("strategy", data["positions"][1])

    def test_entry_log_records_gotobi_as_its_own_mode(self):
        self.addCleanup(setattr, F, "ENTRY_LOG_FILE", F.ENTRY_LOG_FILE)
        F.ENTRY_LOG_FILE = F.data_path("entry_log.json")
        data = {"positions": [{"id": "g1", "symbol": "USD_JPY", "side": "long", "entry": 160.70, "lot": 13000,
                               "tp_pips": 50, "sl_pips": 30, "status": "open", "strategy": "gotobi"}]}
        self.assertEqual(F.stamp_new_entries(data), 1)
        e = F.load_entry_log()["entries"][-1]
        self.assertEqual((e["mode"], e["mode_src"], e["tp_pips"], e["sl_pips"]), ("gotobi", "position", 50, 30))

    def test_status_carries_gotobi_for_the_screen(self):
        F._GOTOBI = {"today": True, "units": 14000, "stop": 30.0}
        self.addCleanup(setattr, F, "_GOTOBI", None)
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            self.assertIn('**({"gotobi": _GOTOBI} if _GOTOBI else {}),', f.read())


class RiskCapTest(RunTestCase):
    """合計リスクの上限。2026-12-02 AUD/JPY 買い 23,000通貨・SL 31.8pips＝7,314円（資金91,462円の8%）が上限5%を素通りした。"""
    P0 = {"id": "a1", "symbol": "AUD_JPY", "side": "long", "entry": 107.025, "lot": 23000,
          "tp_pips": 57.2, "sl_pips": 31.8, "status": "open", "mode": "swing"}

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, F, "ACCOUNT_JPY", F.ACCOUNT_JPY)
        F.ACCOUNT_JPY = 0
        # 本物の data/account.json を書き換えないよう、置き場所ごと一時フォルダへ
        self.addCleanup(setattr, F, "DATA_DIR", F.DATA_DIR)
        F.DATA_DIR = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, F.DATA_DIR, True)
        self.write(F.data_path("account.json"), {"equity": 91462})

    def test_equity_comes_from_the_app_setting(self):
        self.assertEqual(F.account_jpy(), 91462)
        F.ACCOUNT_JPY = 50000
        self.assertEqual(F.account_jpy(), 50000, "環境変数があればそちらを優先")

    def test_oversize_message(self):
        info = F.position_pl(self.P0, {"AUD_JPY": {"bid": 107.0, "ask": 107.005}})
        m = F.oversize_message(self.P0, info, "long", "swing", 91462)
        self.assertIn("⚠️ ロットが大きすぎます [swing] AUD_JPY (買い)", m)
        self.assertIn("-7,314円", m); self.assertIn("8.0%", m); self.assertIn("4,573円", m)
        self.assertIn("14,000通貨", m, "SL幅から逆算した目安のロットが違う")
        small = dict(self.P0, lot=10000)
        self.assertIsNone(F.oversize_message(small, info, "long", "swing", 91462))
        self.assertIsNone(F.oversize_message(self.P0, info, "long", "swing", 0), "資金が分からない時は出さない")

    def test_check_positions_warns_once_on_line_and_mail(self):
        for name in ("position_advice", "score_pair", "mtf_basis"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.position_advice = lambda p, t, sc, mfe=None: {"level": "hold", "label": "🟢 ホールド", "reason": "x",
                                                        "mfe": t[p["symbol"]]["bid"]}
        F.score_pair = lambda s: {}
        F.mtf_basis = lambda s, side: None
        tk = {"AUD_JPY": {"bid": 107.0, "ask": 107.005}}
        mail, line, amap, ev = F.check_positions({"positions": [dict(self.P0)]}, tk, {}, market_open=True)
        self.assertTrue(any("ロットが大きすぎます" in m for m in mail))
        self.assertTrue(any(k == "exit" and "ロットが大きすぎます" in m for k, m in line))
        self.assertIn(("oversize", "AUD_JPY"), ev)
        prev = {"a1": {"oversize": True, "mfe": 107.0}}
        mail, line, amap, ev = F.check_positions({"positions": [dict(self.P0)]}, tk, prev, market_open=True)
        self.assertFalse(any("ロットが大きすぎます" in m for m in mail), "同じ建玉に何度も送っている")

class InterventionZoneTest(unittest.TestCase):
    def test_zone_uses_only_previous_days(self):
        d = [(f"2024-01-{k + 1:02d}", 150.0 + k * 0.1, 150.0 + k * 0.1) for k in range(25)]   # じり高＝高値更新中
        z = F.intervention_zone_by_day(d)
        self.assertTrue(z["2024-01-25"][0], "高値圏なのにゾーン外")
        d2 = d + [("2024-01-26", 140.0, 140.0), ("2024-01-27", 140.0, 140.0)]
        z2 = F.intervention_zone_by_day(d2)
        self.assertTrue(z2["2024-01-26"][0], "その日の急落を先に見ている（前日終値で判定すること）")
        self.assertFalse(z2["2024-01-27"][0], "高値から7%下なのにゾーン内")

    def test_caution_line_only_for_yen_short_in_zone(self):
        self.addCleanup(setattr, F, "_INTV", F._INTV)
        self.addCleanup(setattr, F, "INTV_SHOW", F.INTV_SHOW)
        F.INTV_SHOW = True
        F._INTV = {"on": True, "usd": 161.45, "high": 161.48, "gap_pct": 0.02}
        self.assertIn("⚠️介入警戒", F.intervention_line("買い"))
        self.assertIn("161.45", F.intervention_line("買い"))
        self.assertEqual(F.intervention_line("売り"), "", "円買い（売り）の合図にまで付けている")
        F._INTV = {"on": False, "usd": 155.0, "high": 161.48, "gap_pct": 4.0}
        self.assertEqual(F.intervention_line("買い"), "")
        F._INTV = {"on": True, "usd": 161.45, "high": 161.48, "gap_pct": 0.02}
        F.INTV_SHOW = False
        self.assertEqual(F.intervention_line("買い"), "", "検証で出さないと決めたのに出している")

class CrashAlertTest(RunTestCase):
    """急落注意日（月初・重要指標の日）。夜は一段強く出す。合図は止めない。"""

    def _at(self, y, m, d, h, mi=0):
        return datetime.datetime(y, m, d, h, mi, tzinfo=F.JST)

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, F, "load_news_events", F.load_news_events)
        F.load_news_events = lambda: [("USD", self._at(2026, 12, 9, 22, 30), "CPI m/m"),
                                      ("CHF", self._at(2026, 12, 10, 16, 30), "SNB")]

    def test_month_start_and_night(self):
        a = F.crash_alert(self._at(2026, 12, 2, 22, 10))
        self.assertTrue(a and a["night"])
        self.assertEqual(a["label"], "月初・夜")
        a = F.crash_alert(self._at(2026, 12, 3, 10, 0))
        self.assertTrue(a and not a["night"])
        self.assertIsNone(F.crash_alert(self._at(2026, 12, 15, 22, 0)), "月中のふつうの日は注意日ではない")

    def test_night_after_midnight_belongs_to_the_previous_day(self):
        a = F.crash_alert(self._at(2026, 12, 6, 0, 30))     # 5日の夜の続き
        self.assertTrue(a and a["night"] and "月初" in a["label"])
        self.assertIsNone(F.crash_alert(self._at(2026, 12, 7, 0, 30)))

    def test_news_day_and_countries(self):
        a = F.crash_alert(self._at(2026, 12, 9, 13, 0))
        self.assertTrue(a and "重要指標" in a["label"])
        self.assertIn("22:30 USD CPI m/m", a["reasons"][-1])
        self.assertIsNone(F.crash_alert(self._at(2026, 12, 10, 13, 0)), "円の通貨ペアに関係ない国の指標まで拾っている")

    def test_banner_is_prominent(self):
        b = F.crash_banner(F.crash_alert(self._at(2026, 12, 2, 22, 10)))
        self.assertTrue(b.startswith("🚨🚨🚨 急落注意日（月初・夜）"))
        self.assertIn("OCO", b)
        self.assertEqual(F.crash_banner(None), "")

    def test_signal_message_gets_banner_and_subject_tag(self):
        self.addCleanup(setattr, F, "crash_alert", F.crash_alert)
        F.crash_alert = lambda now=None: {"on": True, "night": True, "label": "月初・夜",
                                          "reasons": ["月初（2日）: テスト"], "events": []}
        self.write(F.MODE_FILE, {"mode": "mtf"})
        self.write(F.POSITIONS_FILE, {"positions": []})
        for name in ("entry_side", "mtf_view", "spread_blocks_entry", "market_is_open"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.entry_side = lambda s_, t_, r_, th_, aligned=None, pullback=None: ("買い" if s_ == "USD_JPY" else None)
        F.mtf_view = lambda symbol: {"aligned": 1, "label": "1h↑ / 4h↑"}
        F.spread_blocks_entry = lambda sp, sl_pips: None
        F.market_is_open = lambda: True
        F.main()
        subj, body = self.sent["mail"][-1]
        self.assertIn("🚨🚨急落注意日", subj)
        self.assertIn("🚨🚨🚨 急落注意日（月初・夜）", body)
        self.assertEqual(self.status()["crash_alert"]["label"], "月初・夜")

class WeeklyDigestTest(unittest.TestCase):
    """毎週日曜のまとめメール（学びノートの★・最近の学び・先週の成績・今週の急落注意日）。"""

    @classmethod
    def setUpClass(cls):
        import weekly_digest as W
        cls.W = W

    def test_digest_content(self):
        with open(os.path.join(ROOT, "data", "learnings.json"), encoding="utf-8") as f:
            learn = json.load(f)
        bt = {"trade_review": {"trades": [
            {"at": "2026-12-01 10:00", "r": 1.6, "mode": "mtf", "result": "tp", "mfe": 1.7},
            {"at": "2026-12-02 21:41", "r": -1.0, "mode": "swing", "result": "sl", "mfe": 0.6},
            {"at": "2026-11-01 10:00", "r": -1.0, "mode": "day", "result": "sl", "mfe": 0.1}]}}
        news = {"events": [{"country": "USD", "time": "2026-12-04 22:30", "title": "Non-Farm Employment Change"},
                           {"country": "CAD", "time": "2026-12-04 22:30", "title": "Employment Change"}]}
        subj, body = self.W.build_digest(learn, bt, news, today=datetime.date(2026, 12, 2))
        self.assertIn("週のまとめ", subj)
        for x in learn["items"]:
            if x.get("star"):
                self.assertIn(x["title"], body, "★の項目が載っていない")
        self.assertIn("2件 ／ 合計 +0.6R", body, "先週の成績が違う（7日より前の取引を混ぜていないか）")
        self.assertIn("いったん+0.5R以上伸びてから戻った", body)
        self.assertIn("12/04(金) 22:30 USD Non-Farm", body)
        self.assertNotIn("CAD", body, "円の通貨ペアに関係ない国の指標を載せている")
        self.assertIn("月初: 12/02〜12/04", body)

    def test_learnings_file_is_well_formed(self):
        with open(os.path.join(ROOT, "data", "learnings.json"), encoding="utf-8") as f:
            d = json.load(f)
        self.assertTrue(d["items"])
        for x in d["items"]:
            self.assertTrue(x.get("title") and x.get("date") and x.get("cat"), x)
            datetime.date.fromisoformat(x["date"])
            if x.get("ev"):
                self.assertIn(x["ev"], ("tp_ext", "sl_sweep", "limit_entry", "night", "monthday", "intervention", "hist5"))


class SwingDocTest(unittest.TestCase):
    """スイングのエントリー根拠（2026-12-21 事前登録）の約定と判定が、決めたとおりに動くか。"""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "engine"))
        import swing_doc as S
        cls.S = S

    def bars(self, n=200, p=100.0):
        H = self.S.H
        return [(i * H, p, p, p - (0.05 if i <= 150 else 0.02), p) for i in range(n)]   # 151本目からは安値が浅い

    def test_stop_first_and_gap_fill(self):
        S = self.S
        b = self.bars()
        i = 150
        # 直近12本の安値は 99.95 → 入値100.0から5銭。ATRは0.08なので幅は0.5〜3倍の内側
        b[i + 2] = (b[i + 2][0], 100.0, 100.20, 99.90, 100.0)          # 同じ足で利確(100.10)にも損切りにも届く
        t = S.simulate(b, [(i, 1, 0.08)], 0.2)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0][5], "sl", "同じ足で両方に届いたら損切りが先")
        self.assertAlmostEqual(t[0][2], -1.0, places=3)
        b = self.bars()
        b[i + 2] = (b[i + 2][0], 99.80, 99.85, 99.70, 99.80)           # 窓を開けて損切りの下から始まる
        t = S.simulate(b, [(i, 1, 0.08)], 0.2)
        self.assertAlmostEqual(t[0][2], -4.0, places=3, msg="窓の時は始値で決済（損切り幅の4倍の損）")
        self.assertAlmostEqual(t[0][3], 0.2 / 5.0, places=4)

    def test_take_profit_and_wall(self):
        S = self.S
        b = self.bars()
        i = 150
        b[i + 3] = (b[i + 3][0], 100.0, 100.11, 99.99, 100.1)
        t = S.simulate(b, [(i, 1, 0.08)], 0.2)
        self.assertEqual((t[0][5], t[0][2]), ("tp", 2.0))
        b[i - 60] = (b[i - 60][0], 100.0, 100.07, 99.99, 100.0)        # 入値と利確の間に前の高値（壁）
        self.assertEqual(S.simulate(b, [(i, 1, 0.08)], 0.2), [], "壁があるのに入っている")
        self.assertEqual(S.simulate(self.bars(), [(i, 1, 0.5)], 0.2), [], "損切りが ATR の0.5倍より狭いのに入っている")

    def test_judge_and_holm(self):
        S = self.S
        J = S.JST
        def t(y, m, d):
            return int(datetime.datetime(y, m, d, 12, tzinfo=J).timestamp() * 1000)
        tr = [("USD_JPY", t(2004 + k % 22, 1 + k % 12, 1 + k % 27), 1, 0.3 + (k % 5) * 0.1, 0.02, 20.0, "time")
              for k in range(400)]
        j = S.judge(tr)
        self.assertTrue(j["confirmed_wo_holm"])
        self.assertLess(j["all"]["ci_lo"], j["all"]["avg_r"])
        self.assertFalse(S.judge([(a, b, c, -r, e, f, g) for a, b, c, r, e, f, g in tr])["confirmed_wo_holm"])
        self.assertEqual(S.holm({"H1": 0.01, "H2": 0.04}), {"H1": 0.02, "H2": 0.04})
        r = S.report({"H1": tr, "H2": [(a, b, c, -r, e, f, g) for a, b, c, r, e, f, g in tr]})
        self.assertTrue(r["H1"]["confirmed"]); self.assertFalse(r["H2"]["confirmed"])
        self.assertTrue(S.first_friday(t(2026, 12, 4))); self.assertFalse(S.first_friday(t(2026, 12, 11)))

    def test_higher_timeframe_uses_closed_bars_only(self):
        S = self.S
        H = S.H
        ed = [(10 * H, 1), (14 * H, -1)]
        self.assertEqual(S.aligned_at(ed, 13 * H), 1, "まだ終わっていない上の足を使っている")
        self.assertEqual(S.aligned_at(ed, 14 * H), -1)



class WatchStudyTest(RunTestCase):
    """🟡利確検討で売るか持つかの検証（2026-12-22 事前登録）。"""

    def setUp(self):
        super().setUp()
        import watch_study as W
        self.W = W
        self.addCleanup(setattr, F, "WATCH_SINK", None)
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.STATS_DAYS = dict(F.STATS_DAYS, mtf=45); F.STATS_MAX_BARS = dict(F.STATS_MAX_BARS, mtf=10 ** 6)

    def test_matches_the_existing_exit_simulator(self):
        """🟡で売る＝advice_watch、持つ＝advice と、取引ごとにぴったり同じR。"""
        F.WATCH_SINK = []
        for s in F.SYMBOLS:
            F.compute_signal_stats(s)
        got = [x for x in F.WATCH_SINK if x["w"]]
        self.assertGreater(len(got), 5, "🟡の場面が作れていない")
        for x in got:
            self.assertAlmostEqual(x["w"]["sell"], x["sim"]["advice_watch"], places=3)
            self.assertAlmostEqual(x["w"]["hold"], x["sim"]["advice"], places=3)
            self.assertLessEqual(x["w"]["wj"], x["w"]["hj"])

    def _parts(self, f):
        out = []
        for p, (a, _) in self.W.PERIODS.items():
            t0 = datetime.datetime.combine(a, datetime.time(12), F.JST).timestamp() * 1000
            rows = []
            for k in range(300):
                tech = 1 if k % 2 else -1
                rows.append({"t": int(t0 + k * 86400000 * 3), "c": 0.02, "wj": 1, "hj": 9, "end": "tp", "why": ["adx"],
                             "sell": 0.2 + 0.001 * (k % 7), "tech": tech, "macd": 1 if k % 3 else -1, "al": 1 if k % 5 else 0,
                             "hold": 0.2 + f(k, tech)})
            out.append({"period": p, "sym": "x", "trades": 400, "rows": rows})
        return out

    def test_judge(self):
        noise = lambda k: ((k * 37) % 11 - 5) / 5
        r = self.W.judge(self._parts(lambda k, t: 0.5 * t + noise(k)))
        self.assertEqual(r["directive"], {"rule": "S1"})
        r = self.W.judge(self._parts(lambda k, t: noise(k)))
        self.assertEqual(r["directive"], {"rule": None, "always": "持つ"}); self.assertIsNone(r["q1"]["better"])
        r = self.W.judge(self._parts(lambda k, t: -0.6 + noise(k)))
        self.assertEqual(r["directive"], {"rule": None, "always": "売る"})


class EntryStudyTest(RunTestCase):
    """エントリーの根拠の検証（2026-12-22 事前登録）。numpy が無い環境では判定の試験だけ飛ばす。"""

    def setUp(self):
        super().setUp()
        import entry_study as E
        self.E = E
        self.addCleanup(setattr, F, "ENTRY_SINK", None)

    def test_features_use_only_the_past(self):
        """合図の足より後の値動きを書き換えても、指標は1つも変わらない（未来を覗いていない）。"""
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]
        F.STATS_DAYS = dict(F.STATS_DAYS, mtf=60); F.STATS_MAX_BARS = dict(F.STATS_MAX_BARS, mtf=10 ** 6)
        got = []

        def sink(sym, times, oh, closes, i, side, entry, tp, sl, slp, S, sim, cand, cost, days, bar):
            x = self.E.Ctx(F, sym, days); d = 1 if side == "買い" else -1; S = dict(S, sym=sym)
            a = self.E.features(F, x, times[i], oh, closes, i, d, S, cost, bar)
            cut = lambda v: v[:i + 1]
            b = self.E.features(F, x, times[i], cut(oh), cut(closes), i, d, {k: (cut(v) if isinstance(v, list) else v) for k, v in S.items()}, cost, bar)
            al = [x.at(tf, times[i])[1] for tf in F.MTF_TFS]
            got.append((a, b, al, d))
            k = self.E.brk_exit(F, x, sym, times, oh, i, side, entry, tp, sl, slp * F.PIP_SIZE, S)
            if k is not None:
                self.assertTrue(-1.0 <= k <= F.P["tsr"] + 1e-9)
        F.ENTRY_SINK = sink
        for s in F.SYMBOLS:
            F.compute_signal_stats(s)
        full = [g for g in got if g[0]]
        self.assertGreater(len(full), 5)
        for a, b, al, d in got:
            self.assertEqual(a, b)
            self.assertEqual(al, [d, d], "mtf の合図なのに上位足が揃っていない＝検証の切り方が違う")
        for a, *_ in full:
            self.assertEqual(len(a), len(self.E.FEATS)); self.assertEqual(len(self.E.LABEL), len(self.E.FEATS))

    def test_judge_finds_real_signal_and_rejects_noise(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy が無い")
        r = np.random.default_rng(1); n = 9000; k = len(self.E.FEATS)
        t = np.sort(r.integers(0, 15 * 365 * 86400000, n)); X = r.normal(size=(n, k)); noise = r.normal(size=n)
        P = np.arange(n) * 3 // n; h = np.arange(n) * 2 // n
        y = 0.25 * X[:, 1] - 0.2 * X[:, 4] + noise
        good = self.E.fit_mode((t, y, X), P, (t + 10 ** 12, 0.25 * X[:, 1] - 0.2 * X[:, 4] + r.permutation(noise), X), h, ml=False)
        self.assertTrue({"adx", "stretch"} <= set(good["chosen"]))
        self.assertLessEqual(len(good["chosen"]), 3)
        null = self.E.fit_mode((t, noise, X), P, (t, r.permutation(noise), X), h, ml=False)
        fake = self.E.fit_mode((t, y, X), P, (t, r.permutation(noise), X), h, ml=False)      # 選ぶ期間でだけ効いた物
        out = self.E.finish({"a": good, "b": null, "c": fake})
        self.assertTrue(out["a"]["usable"] and out["a"]["winning"])
        self.assertFalse(out["b"]["usable"]); self.assertFalse(out["c"]["usable"])
        g = out["a"]["check"]["grades"]; self.assertGreater(g["A"]["avg_r"], g["B"]["avg_r"]); self.assertGreater(g["B"]["avg_r"], g["C"]["avg_r"])
        per = np.arange(n) * 5 // n; sell = noise * 0.2
        self.assertEqual(self.E.judge_exits(np.stack([t, sell, noise, sell + 0.05 + 0.2 * r.normal(size=n)], 1), per)["rule"], "brk")
        self.assertEqual(self.E.judge_exits(np.stack([t, sell, noise, sell + 0.2 * r.normal(size=n)], 1), per)["rule"], "sell")


class EvidenceTest(RunTestCase):
    """エントリーの根拠（点数・実績）と、上位足フォローの保有/売却の指示。"""

    def setUp(self):
        super().setUp()
        import evidence as V
        self.V = V
        with open(os.path.join(ROOT, "data", "backtest.json"), encoding="utf-8") as f:
            self.tab = V.table(json.load(f))

    def test_state_comes_from_the_check_period(self):
        t = self.tab
        self.assertEqual({g: s["st"] for g, s in t["mtf"]["g"].items()}, {"A": "even", "B": "even", "C": "lose"},
                         "本番で見送る早朝を数えた実績（+0.08R=勝ち）を出している")
        a = self.V.judge(t, "mtf", {"mom24": 60, "pips24": 90}, 1)
        self.assertEqual((a["mark"], a["line"]), ("🟡 有望・未確定", True)); self.assertLess(t["mtf"]["g"]["A"]["n"], 1276)
        self.assertEqual({g: s["st"] for g, s in t["day"]["g"].items()}, {"A": "even", "B": "even", "C": "lose"})
        self.assertFalse(t["swing"]["usable"])
        self.assertEqual(self.V.judge(t, "scalp", {}, 1)["st"], "lose")
        self.assertIsNone(self.V.judge(t, "swing", {}, 1)["pts"], "見分けられないモードに点数を付けている")

    def test_points_match_the_grades(self):
        last = -1
        for z in range(-60, 61):
            e = self.V.judge(self.tab, "mtf", {"mom24": z, "pips24": z}, 1)
            self.assertGreaterEqual(e["pts"], last); last = e["pts"]
            self.assertEqual(e["g"], "A" if e["pts"] >= 80 else "B" if e["pts"] >= 50 else "C")
            self.assertEqual(e["line"], e["g"] == "A")
            self.assertEqual(e, self.V.judge(self.tab, "mtf", {"mom24": -z, "pips24": -z}, -1) | {"why": e["why"]}, "買いと売りで物差しが違う")

    def test_live_value_equals_the_study_value(self):
        """本番の計算が、検証で使った計算と同じ値になる（別の物差しを運用しない）。"""
        import entry_study as E
        import random
        F.MODE = "mtf"; F.P = F.PARAMS["mtf"]; r = random.Random(3); px = 150.0; ts, oh = [], []
        t = datetime.datetime(2026, 11, 2, 7, 0, tzinfo=F.JST)
        while t < datetime.datetime(2026, 12, 4, 23, 0, tzinfo=F.JST):          # 3週間以上・週末をはさむ15分足
            if not F.fx_closed(t):
                px += r.gauss(0, 0.05); ts.append(int(t.timestamp() * 1000)); oh.append((px + 0.03, px - 0.03, px))
            t += datetime.timedelta(minutes=15)
        c = [x[2] for x in oh]
        S_ = {"sym": "USD_JPY", "ef": F.ema_series(c, 9), "es": F.ema_series(c, 21), "rsi": F.rsi_series(c, 14), "md": F.macd_hist_series(c, 12, 26, 9),
              "bb": F.bb_series(c, 20, 2.0), "atr": F.atr_series(oh, 14), "adx": F.adx_series(oh, 14)}
        x4 = types.SimpleNamespace(at=lambda tf, t: (50, 1, 1), e120=[150.0] * 60)
        self.addCleanup(setattr, self.V, "bars", self.V.bars)
        for i in range(700, len(oh), 61):
            sl = S_["atr"][i] * F.P["slm"] / F.PIP_SIZE
            f = E.features(F, x4, ts[i], oh, c, i, 1, S_, F.SPREAD_PIPS["USD_JPY"] / sl, 15)
            self.V.bars = lambda *a, i=i: (ts[i - 399:i + 1], oh[i - 399:i + 1])
            x = self.V.raw(F, "USD_JPY")
            for k in ("mom24", "stretch", "cost", "europe"):
                v = f[E.FEATS.index(k)]
                self.assertAlmostEqual(x[k], v, delta=abs(v) * 0.01 + 1e-6, msg=(k, i))

    def _entry_run(self, st, prev=None):
        """USD_JPY に必ず買いの合図を出し、根拠の判定を st にして main を1回。"""
        F.load_evidence = lambda: self.tab
        self.write(F.POSITIONS_FILE, {"positions": []}); self.write(F.MODE_FILE, {"mode": "mtf"})
        self.addCleanup(setattr, F, "score_pair", F.score_pair); self.addCleanup(setattr, F, "evidence_of", F.evidence_of)
        real = F.__dict__["score_pair"]
        F.score_pair = lambda sym, oh=None: dict(real(sym, oh), side="買い" if sym == "USD_JPY" else None)
        self.addCleanup(setattr, F, "mtf_view", F.mtf_view)
        F.mtf_view = lambda s: {"1hour": 1, "4hour": 1, "aligned": 1, "label": "1h↑上昇 / 4h↑上昇", "order": {"1hour": 1, "4hour": 1}}
        g = {"win": "A", "even": "B", "lose": "C"}[st]
        F.evidence_of = lambda sym, m, side: {"pts": {"A": 88, "B": 60, "C": 20}[g], "g": g, "st": st, "why": ["○24時間で+90pips"]}
        self.sent["line"].clear(); self.sent["mail"].clear(); self.reset_caches()
        F.main()
        has = lambda xs: any("USD_JPY 買い" in str(x) for x in xs)
        return has(self.sent["line"]), has(self.sent["mail"])

    def test_only_proven_entries_reach_line(self):
        self.assertEqual(self._entry_run("win"), (True, True))
        t = next(x for x in self.sent["line"] if "USD_JPY 買い" in x)
        self.assertIn("🟢 根拠あり（88点/100点）", t); self.assertIn("100回なら 勝ち", t); self.assertNotIn("スコア", t)

    def test_even_goes_to_mail_and_lose_is_silent(self):
        self.assertEqual(self._entry_run("even"), (False, True))
        os.remove(F.STATUS_FILE)
        if os.path.exists(F.SEEN_FILE):
            os.remove(F.SEEN_FILE)
        F._SEEN = None
        self.assertEqual(self._entry_run("lose"), (False, False))
        # 合図が続いたまま根拠が🟢に上がったら、そこで知らせる
        self.assertEqual(self._entry_run("win"), (True, True), "🔴の後に🟢へ上がった合図を取りこぼしている")
        self.assertEqual(self._entry_run("win"), (False, False), "同じ合図を繰り返し送っている")

    def _hold(self, grade, confirmed, prev=None, label="🟡 利確検討", reason="ADX低下", level="watch"):
        F._EVI_TAB = self.tab
        self.addCleanup(setattr, F, "watch_confirmed", F.watch_confirmed)
        F.watch_confirmed = lambda p, side: confirmed
        adv = {"level": level, "label": label, "reason": reason}
        p = {"id": "x", "symbol": "USD_JPY", "side": "long", "entry": 150.0, "entry_evi": {"g": grade} if grade else None}
        F.decide_watch(adv, p, {}, "long", prev or {})
        return adv

    def test_hold_or_sell_is_always_decided(self):
        self.assertEqual(self._hold("A", True)["label"], "🟢 保有", "根拠Aは🟡でも持つ")
        a = self._hold("B", True); self.assertEqual((a["label"], a["level"], a["sell"]), ("💰 売却", "take", True))
        self.assertEqual(self._hold("B", False)["label"], "🟢 保有", "足が確定する前に売却を出している")
        self.assertEqual(self._hold(None, True)["label"], "💰 売却", "評価が分からない取引は全体の結論（売却）に従う")
        # 一度出した売却は、表示が戻っても消えない
        for lb, lv in (("🟢 ホールド", "hold"), ("🟡 様子見", "watch"), ("🟡 利確検討", "watch")):
            self.assertEqual(self._hold("C", False, {"sell": True}, lb, "", lv)["label"], "💰 売却")
        self.assertEqual(self._hold("B", True, label="🟡 様子見")["label"], "🟢 保有")
        self.assertEqual(self._hold("B", True, reason="まもなく重要指標（雇用統計/約10分後）")["label"], "🟡 利確検討", "検証していない指標前は変えない")
        self.assertEqual(self._hold("A", True, label="🛑 損切り推奨", level="cut")["label"], "🛑 損切り推奨")

    def test_screen_uses_the_server_evidence(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node が無い")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        js = src[src.index("const EVI_MARK="):src.index("function confluence(pair,st,mode){")]
        tab = {m: {k: v for k, v in t.items() if k != "model"} for m, t in self.tab.items()}
        ev = {"pts": 88, "g": "A", "st": "win", "why": ["○x"]}; lo = {"pts": 12, "g": "C", "st": "lose", "why": []}
        code = ("const escHtml=x=>x;let EVI_TAB=" + json.dumps(tab) + ",EVI_BY_SYM={U:{mtf:" + json.dumps({"buy": ev, "sell": lo}) + "}};" + js
                + "const a=evidenceOf({symbol:'U',signal:'買い'},'mtf'),b=evidenceOf({symbol:'U',signal:'売り'},'mtf'),c=evidenceOf({symbol:'U'},'mtf');"
                "console.log(JSON.stringify([a.mark,a.cls,a.pct,b.mark,b.cls,c.mark,c.cls,eviBox(a),evidenceOf({symbol:'X'},'mtf')]))")
        r = json.loads(subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(r[:7], ["🟢 根拠あり", "ok", 88, "🔴 見送り", "no", "⚪ 合図待ち", "no"])
        self.assertIn("勝ち46・負け54", r[7]); self.assertIn("+6,500円", r[7]); self.assertNotIn("+8,000円", r[7]); self.assertIsNone(r[8])
        self.assertIn("cf.evi?!!(cf.evi.line||cf.evi.st==='win')", src, "画面側のLINE送信が🟢だけになっていない")

    def test_watch_uses_the_confirmed_bar(self):
        self.addCleanup(setattr, self.V, "bars", self.V.bars)
        self.addCleanup(setattr, F, "score_pair", F.score_pair); self.addCleanup(setattr, F, "mtf_view", F.mtf_view)
        F.mtf_view = lambda s: {"aligned": 0}
        F.score_pair = lambda s, oh=None: {"rsi": 50, "adx": 30, "score": 0}
        now = int(time.time() * 1000) // 900000 * 900000
        bars = [(now - (100 - i) * 900000, (150.2, 150.0, 150.1)) for i in range(100)]
        self.V.bars = lambda F_, s: ([t for t, _ in bars], [b for _, b in bars])
        p = {"id": f"p{now - 3600000}", "symbol": "USD_JPY", "side": "long", "entry": 150.05}
        self.assertTrue(F.watch_confirmed(p, "long"))
        self.assertFalse(F.watch_confirmed(dict(p, entry=150.15), "long"), "含み損の足で売却を出している")
        self.assertFalse(F.watch_confirmed(dict(p, id=f"p{now + 900000}"), "long"), "建てる前の足で判定している")


class SwingStudyTest(RunTestCase):
    """スイングの指標探し・2回目（2026-12-22 事前登録）。"""

    def setUp(self):
        super().setUp()
        import swing_study as W
        self.W = W
        F.MODE = "swing"; F.P = F.PARAMS["swing"]

    def test_features_do_not_see_the_future(self):
        r = random.Random(4); n = 1700; H = 3600000; t0 = 1700000000000 // H * H
        ts = [t0 + k * H for k in range(n)]

        def walk(p):
            c = []
            for _ in range(n):
                p += r.gauss(0, 0.1); c.append(p)
            return c
        c = walk(150.0); oh = [(x + 0.05, x - 0.05, x) for x in c]; o = [walk(v) for v in (170.0, 200.0, 100.0)]
        S = lambda oh, c: {"ef": F.ema_series(c, 12), "es": F.ema_series(c, 26), "atr": F.atr_series(oh, 14), "adx": F.adx_series(oh, 14), "bb": F.bb_series(c, 20, 2.0)}
        O = lambda k: [(ts[:k], x[:k], F.ema_series(x[:k], 12), F.ema_series(x[:k], 26)) for x in o]
        for i in (1500, 1555, 1601):
            for d in (1, -1):
                a = self.W.features(F, O(n), "USD_JPY", ts, oh, c, i, d, S(oh, c))
                b = self.W.features(F, O(i + 1), "USD_JPY", ts[:i + 1], oh[:i + 1], c[:i + 1], i, d, S(oh[:i + 1], c[:i + 1]))
                self.assertEqual(len(a), len(self.W.FEATS)); self.assertEqual(a, b)
        self.assertEqual(set(self.W.LABEL), set(self.W.FEATS))

    def test_judge(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy が無い")
        k = len(self.W.FEATS); used = 0
        for seed in range(6):
            r = np.random.default_rng(seed); n = 8000; X = r.normal(size=(n, k)); P = np.arange(n) * 3 // n; h = np.arange(n) * 2 // n
            t = np.sort(r.integers(0, 15 * 365 * 86400000, n))
            X2 = r.normal(size=(n, k))                    # 300回の試行では2回（0.7%）だけ合格した
            used += self.W.judge((t, r.normal(size=n), X), P, (t, r.normal(size=n), X2), h)["use"] is not None
        self.assertLessEqual(used, 1, "ただの乱数で合格しすぎている")
        w = r.normal(size=k) * 0.05                                  # 1つずつは弱いが、合わせると効く
        Y = lambda X: X @ w + r.normal(size=n)
        X2 = r.normal(size=(n, k)); g = self.W.judge((t, Y(X), X), P, (t, Y(X2), X2), h)
        self.assertTrue(g["ridge"]["winning"]); self.assertIsNotNone(g["use"])


class SimpleBacktestTest(RunTestCase):
    """かんたんバックテスト（engine/simple_backtest.py）。"""

    def setUp(self):
        super().setUp()
        import simple_backtest as B
        self.B = B

    def _tr(self, rs, **kw):
        return [dict({"t": i, "R": r, "時間帯": "東京(9-15)", "時刻": "09時台", "曜日": "月曜", "売買": "買い", "通貨": "USD/JPY", "勢い": "ADX20未満",
                      "根拠": "点数なし", "コスト": "コスト軽い"}, **{k: v[i] for k, v in kw.items()}) for i, r in enumerate(rs)]

    def test_numbers_by_hand(self):
        s = self.B.stats(self._tr([1.0, -1.0, 2.0, -1.0, -1.0, -0.5, 1.5]))
        self.assertEqual((s["n"], s["streak"]), (7, 3))
        self.assertAlmostEqual(s["win"], 3 / 7 * 100); self.assertAlmostEqual(s["pf"], 4.5 / 3.5)
        self.assertAlmostEqual(s["total"], 1.0); self.assertAlmostEqual(s["dd"], 2.5)      # 山2.0 → 谷-0.5
        self.assertIsNone(self.B.stats(self._tr([1.0, 0.5]))["pf"], "負けが無い時に割り算で落ちる"); self.assertEqual(self.B.stats([])["n"], 0)

    def test_finds_the_worst_condition(self):
        n = 400; ny = [i % 4 == 0 for i in range(n)]
        rs = [(-0.8 if b else 0.3) + (0.2 if i % 3 else -0.2) for i, b in enumerate(ny)]
        tr = self._tr(rs, 時間帯=["NY(21-6)" if b else "東京(9-15)" for b in ny], 売買=["買い" if (i // 4) % 2 else "売り" for i in range(n)])
        c = self.B.conditions(tr, 30)
        self.assertEqual(c[0]["name"], "NY(21-6)"); self.assertTrue(c[0]["sure"] and c[0]["both"])
        a = types.SimpleNamespace(risk_yen=1000, mode="mtf", symbols=["USD_JPY"], slip=0, min_n=30)
        text = self.B.report(tr, a, "a", "b")
        self.assertIn("→ **NY(21-6)**: 100回", text); self.assertIn("プロフィットファクター", text); self.assertIn("時間帯別の損益", text)
        self.assertIn("取引がありません", self.B.report([], a, "a", "b"))

    def test_noise_is_not_called_a_sure_loss(self):
        """中身の無い乱数でも一番悪い条件は必ずできる。それを「負けが確か」と書かない。"""
        sure = 0
        for seed in range(100, 130):              # 400回の試行では5.5%
            r = random.Random(seed); n = 600; pick = lambda xs: [r.choice(xs) for _ in range(n)]
            tr = self._tr([r.gauss(0, 1) for _ in range(n)], 時間帯=pick("ABCD"), 曜日=pick("月火水木金"), 売買=pick("買売"), 勢い=pick("123"), 根拠=pick("xyz"))
            sure += any(c["sure"] for c in self.B.conditions(tr, 30))
        self.assertLessEqual(sure, 5)

    def test_uses_the_app_rules_and_restores_state(self):
        """合図の時刻と数が、アプリの検証(compute_signal_stats)と同じ。降り方は根拠Aなら保有、ほかは売却。終わったら設定を元に戻す。"""
        r = random.Random(8); now = int(time.time() * 1000) // 900000 * 900000; px = 150.0; days = {}
        for t in range(now - 100 * 86400000, now, 900000):
            d = datetime.datetime.fromtimestamp(t / 1000, F.JST)
            if not F.fx_closed(d):
                px += r.gauss(0, 0.06); days.setdefault(d.strftime("%Y%m%d"), []).append([t, px + 0.04, px - 0.04, px])
        asked = []
        src = self.B.Gmo(cache=os.path.join(self.dir, "c"), get=lambda s, k: asked.append(k) or days.get(k, []), gap=0)
        today = datetime.datetime.now(F.JST).date(); start = today - datetime.timedelta(days=60)
        src.load("USD_JPY", today - datetime.timedelta(days=100), today); first = len(asked)
        src.load("USD_JPY", today - datetime.timedelta(days=100), today)
        self.assertLessEqual(len(asked) - first, 2, "貯めた日を取り直している")
        h1 = src.klines_day("USD_JPY", (today - datetime.timedelta(days=7)).strftime("%Y%m%d"), "1hour")
        self.assertTrue(all(t % 3600000 == 0 and v[0] >= v[2] >= v[1] for t, v in h1.items()))
        with open(os.path.join(ROOT, "data", "backtest.json"), encoding="utf-8") as f:
            import evidence
            tab = evidence.table(json.load(f))
        F.load_evidence = lambda: tab
        before = (F.klines_day, F.MODE, F.P, F.ENTRY_SINK); seen = []
        real = F._simulate_exit_policies
        self.addCleanup(setattr, F, "_simulate_exit_policies", real)
        F._simulate_exit_policies = lambda *a, **k: (seen.append(real(*a, **k)) or seen[-1])
        for mode in ("mtf", "day"):
            seen.clear(); tr = self.B.run(src, ["USD_JPY"], mode, start)
            self.assertGreater(len(tr), 3); self.assertGreaterEqual(tr[0]["t"], datetime.datetime.combine(start, datetime.time(), F.JST).timestamp() * 1000)
            if mode == "mtf":
                seen.clear(); full = self.B.run(src, ["USD_JPY"], mode, start, early=True)
                self.assertEqual([x for x in full if x["時刻"] not in ("06時台", "07時台", "08時台")], tr)
                for x, sim in zip(full[::-1], [q for q in seen if "advice" in q and "advice_watch" in q][::-1]):
                    raw = sim["advice" if x["根拠"] == "点数80以上" else "advice_watch"]
                    self.assertAlmostEqual(x["R"], raw - F.SPREAD_PIPS["USD_JPY"] / x["SL幅"], delta=0.002)
            self.assertFalse({x["時刻"] for x in tr} & {"06時台", "07時台", "08時台"}, "本番で見送る早朝を数えている")
            hi = self.B.run(src, ["USD_JPY"], mode, start, slip=1.0)
            self.assertLess(sum(x["R"] for x in hi), sum(x["R"] for x in tr))
        self.assertEqual((F.klines_day, F.MODE, F.P, F.ENTRY_SINK), before, "実行後に本番の設定が書き換わったまま")


class TrendFilterTest(unittest.TestCase):
    """trend_filter.py: 確定した足だけを見ること、レンジとトレンドを見分けること。"""

    H = 3600000

    def _rows(self, n, f, step):
        t0 = 1700006400000 - 1700006400000 % (4 * self.H)
        return {t0 + i * step: (f(i) + 0.05, f(i) - 0.05, f(i)) for i in range(n)}

    def _make(self, f1, f4):
        import trend_filter as T
        return T.Filter(F, self._rows(6000, f1, self.H), self._rows(1500, f4, 4 * self.H))

    def test_trend_passes_only_its_own_direction(self):
        f = self._make(lambda i: 100 + i * 0.02, lambda i: 100 + i * 0.08)
        now = f.t1[-1] + self.H
        up, dn = f.at(now, 1), f.at(now, -1)
        self.assertTrue(up["big4h"] and up["day200"] and up["adx4h"] and up["flat"] and up["all"])
        self.assertFalse(dn["big4h"] or dn["day200"] or dn["all"])

    def test_range_is_blocked(self):
        import math
        f = self._make(lambda i: 100 + 0.1 * math.sin(i / 3), lambda i: 100 + 0.1 * math.sin(i * 1.3))
        r = f.at(f.t1[-1] + self.H, 1)
        self.assertFalse(r["adx4h"]); self.assertFalse(r["flat"]); self.assertFalse(r["all"])

    def test_squeeze_is_blocked_only_when_smaller_than_usual(self):
        import math
        amp = lambda i: 0.02 if i > 5960 else 0.5
        f = self._make(lambda i: 100 + amp(i) * math.sin(i / 3), lambda i: 100 + i * 0.08)
        f.ratio = [r * (0.5 if k > 5960 else 1) if r else r for k, r in enumerate(f.ratio)]
        self.assertFalse(f.at(f.t1[-1] + self.H, 1)["squeeze"])
        self.assertTrue(f.at(f.t1[5900] + self.H, 1)["squeeze"])

    def test_future_bars_do_not_change_the_answer(self):
        import math, trend_filter as T
        g1 = self._rows(6000, lambda i: 100 + 3 * math.sin(i / 90) + 0.3 * math.sin(i / 5), self.H)
        g4 = self._rows(1500, lambda i: 100 + 3 * math.sin(i * 4 / 90) + 0.3 * math.sin(i * 4 / 5), 4 * self.H)
        full = T.Filter(F, g1, g4)
        for k in range(5000, 5990, 37):
            now = sorted(g1)[k] + self.H // 4 * (k % 4)
            cut = T.Filter(F, {t: v for t, v in g1.items() if t + self.H <= now}, {t: v for t, v in g4.items() if t + 4 * self.H <= now})
            for d in (1, -1):
                self.assertEqual(full.at(now, d), cut.at(now, d))

    def test_not_enough_history_gives_no_answer(self):
        import trend_filter as T
        f = T.Filter(F, self._rows(100, lambda i: 100 + i, self.H), self._rows(50, lambda i: 100 + i, 4 * self.H))
        self.assertIsNone(f.at(f.t1[-1] + self.H, 1))

    def test_judge_finds_a_planted_effect_and_ignores_noise(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy なし")
        import filter_study as S
        r = np.random.default_rng(0); data = {}
        for m in S.MODES:
            data[m] = []
            for q, (a, b) in enumerate(S.PERIODS.values()):
                n = 3000; t = np.sort(r.uniform(0, 1, n)) * 86400000 * (b - a).days + datetime.datetime(a.year, a.month, a.day).timestamp() * 1000
                on = r.random((n, 6)) > 0.4
                y = r.normal(0, 1, n) + (np.where(on[:, 0], 0.2, -0.2) if m == "mtf" else 0)
                data[m].append(np.column_stack([t, y, r.integers(0, 3, n), np.ones(n), on]))
        out = S.judge(data)
        got = [(m, k) for m in out for k, v in out[m]["filters"].items() if v["adopt"]]
        self.assertEqual(got, [("mtf", "big4h")])


class PairChartTest(unittest.TestCase):
    """fxchart.js: カードのローソク足。線の価格がカードの数字と同じで、判定に触れないこと。"""

    def _node(self, js):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node なし")
        r = subprocess.run([node, "-e", "const X=require(%s);%s" % (json.dumps(os.path.join(ROOT, "fxchart.js")), js)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    ROWS = "const R=[];for(let i=0;i<100;i++)R.push([150.10,149.90,150,1.7e12+i*9e5,150]);R[70]=[150.30,149.90,150,R[70][3],150];R[80]=[150.10,149.60,150,R[80][3],150];"

    def test_lines_match_the_card_numbers(self):
        v = self._node(self.ROWS + "const o={tp:20,sl:10};console.log(JSON.stringify([1,-1].map(d=>X.levels({bid:150,signal:null},o,R,d))))")
        self.assertAlmostEqual(v[0]["tp"], 150.2); self.assertAlmostEqual(v[0]["sl"], 149.9)
        self.assertAlmostEqual(v[1]["tp"], 149.8); self.assertAlmostEqual(v[1]["sl"], 150.1)
        self.assertEqual((v[0]["hi"], v[0]["lo"]), (150.3, 149.6))
        self.assertTrue(v[0]["ref"], "合図が無い時は参考線")

    def test_signal_uses_the_notified_price_only_on_its_side(self):
        v = self._node(self.ROWS + "const o={tp:20,sl:10},p={bid:150.05,entry_ref:150,signal:'買い'};console.log(JSON.stringify([1,-1].map(d=>X.levels(p,o,R,d))))")
        self.assertEqual((v[0]["entry"], v[0]["ref"]), (150, False))
        self.assertEqual((v[1]["entry"], v[1]["ref"]), (150.05, True))

    def test_position_against_recent_high_and_low(self):
        v = self._node(self.ROWS + "const f=(b,tp,sl,d)=>{const x=X.levels({bid:b},{tp,sl},R,d);return [x.tpNote.k,x.slNote.k,x.tpNote.x]};"
                       "console.log(JSON.stringify([f(150,20,10,1),f(150,40,50,1),f(150.4,10,10,1),f(150,50,10,-1),f(149.5,10,10,-1)]))")
        self.assertEqual([x[:2] for x in v], [["inside", "in"], ["wall", "out"], ["over", "in"], ["wall", "in"], ["over", "in"]])
        self.assertIn("30.0pips", v[1][2]); self.assertIn("直近高値", v[1][2]); self.assertIn("直近安値", v[3][2])

    def test_forming_bar_is_not_the_recent_high(self):
        v = self._node(self.ROWS + "R[99]=[151,149,150,R[99][3],150];console.log(JSON.stringify(X.levels({bid:150},{tp:20,sl:10},R,1)))")
        self.assertEqual((v["hi"], v["lo"]), (150.3, 149.6))

    def test_side_order(self):
        v = self._node("const s=(p,o,m)=>X.sideOf(p,o,m);console.log(JSON.stringify([s({signal:'売り'},{lean:1}),s({signal:null},{side:1,lean:-1}),"
                       "s({signal:null},{lean:-1}),s({signal:null,score:-0.2},{}),s({signal:null},{lean:1},{d:-1,sig:0}),s({signal:'買い'},{},{d:-1,sig:0})]))")
        self.assertEqual(v, [-1, 1, -1, -1, -1, 1])

    def test_candles_are_ordered_and_in_japan_time(self):
        v = self._node("const r=(t)=>[2,1,1.5,t*1000,1.2];console.log(JSON.stringify(X.candles([r(100),r(200),r(200),r(150),[2,1,1.5,3e5]])))")
        self.assertEqual([c["time"] - 9 * 3600 for c in v], [100, 200])
        self.assertEqual(v[0], {"time": 100 + 9 * 3600, "open": 1.2, "high": 2, "low": 1, "close": 1.5})

    def test_library_is_pinned_and_checked(self):
        with open(os.path.join(ROOT, "fxchart.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertRegex(js, r"lightweight-charts@\d+\.\d+\.\d+/")
        self.assertIn("integrity=SRI", js); self.assertIn("attributionLogo:true", js)
        for word in ("notify", "fetch(", "scorePair", "fwdRecord"):
            self.assertNotIn(word, js, "表示だけのはずのファイルが判定・通信に触れている")

    def test_wired_into_the_page(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        for x in ('<script src="fxchart.js?v=1"></script>', "FXC.feed(sym,MODE0,barMin,oh)", "FXC.sync()", "+k.openTime,+k.open]"):
            self.assertEqual(src.count(x), 1, x)


class YenBiasTest(RunTestCase):
    """同じ向き（円売り同士・円買い同士）の合計リスクの上限。LEAN の業種ごとの上限を円の向きに置き換えた物。"""

    def _data(self, *ps):
        return {"positions": [dict({"id": str(i), "status": "open", "entry": 150.0}, symbol=s, side=d, lot=l, sl_pips=sl, **k)
                              for i, (s, d, l, sl, k) in enumerate(ps)]}

    def test_sides_are_summed_separately(self):
        d = self._data(("USD_JPY", "long", 3000, 20, {}), ("GBP_JPY", "long", 2000, 30, {}), ("AUD_JPY", "short", 1000, 15, {}),
                       ("EUR_JPY", "long", 9000, 50, {"status": "closed"}), ("USD_JPY", "long", 5000, 30, {"strategy": "gotobi"}))
        self.assertEqual({k: round(v) for k, v in F.side_risk_yen(d).items()}, {"long": 2700, "short": 150})
        self.assertEqual(round(F.side_risk_yen(d, skip_gotobi=True)["long"]), 1200)

    def test_room(self):
        self.assertIsNone(F.bias_room(100000, 0, 0, 3, 5), "保有が無ければ制限しない")
        self.assertIsNone(F.bias_room(0, 100, 100, 3, 5))
        self.assertEqual(F.bias_room(100000, 1000, 1000, 3, 5), 2000)
        self.assertEqual(F.bias_room(100000, 0, 1000, 3, 5), 4000, "逆向きだけなら全体の5%だけを見る")
        self.assertEqual(F.bias_room(100000, 1000, 4500, 3, 5), 500, "全体の上限が先に来る")
        self.assertEqual(F.bias_room(100000, 3500, 3500, 3, 5), 0)

    def test_adjusted_lot_never_breaks_the_cap(self):
        """どんな組み合わせでも、調整後のロットを足した合計が上限を超えない。"""
        r = random.Random(3)
        for _ in range(3000):
            eq, same = r.uniform(30000, 500000), r.uniform(1, 9000)
            total, cap, sl = same + r.choice([0, r.uniform(0, 5000)]), r.choice([2, 3, 5]), r.uniform(4, 90)
            u = F.fit_units(r.randrange(0, 60) * 1000, sl, F.bias_room(eq, same, total, cap, 5))
            self.assertEqual(u % 1000, 0)
            if u:
                self.assertLessEqual(same + u * sl * 0.01, eq * cap / 100 + 1e-6)
                self.assertLessEqual(total + u * sl * 0.01, eq * 0.05 + 1e-6)

    def test_engine_and_screen_use_the_same_formula(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node なし")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("yen_cap_pct:3,yen_cap_choices:[2,3,5]", src)
        with open(os.path.join(ROOT, "data", "risk_rules.json"), encoding="utf-8") as f:
            rules = json.load(f)
        self.assertEqual((rules["yen_cap_pct"], rules["yen_cap_choices"]), (3, [2, 3, 5]))
        js = src[src.index("// YENBIAS-BEGIN"):src.index("// YENBIAS-END")]
        r = random.Random(1)
        C = [[r.choice([0, 50000, 73546, 912345]), s, s + r.choice([0, 777.5]), r.choice([2, 3, 5]), r.choice([0, 1000, 8000, 40000]), r.choice([0, 7.9, 16.6, 30])]
             for s in [r.choice([0, 300, 1470.92, 5000]) for _ in range(400)]]
        out = json.loads(subprocess.run([node, "-e", js + "\nconsole.log(JSON.stringify(" + json.dumps(C)
                         + ".map(c=>{const m=biasRoom(c[0],c[1],c[2],c[3],5);return [m,fitUnits(c[4],c[5],m,1000)]})))"], capture_output=True, text=True, check=True).stdout)
        for c, (m, u) in zip(C, out):
            e = F.bias_room(c[0], c[1], c[2], c[3], 5)
            self.assertEqual(e is None, m is None, c)
            if e is not None:
                self.assertAlmostEqual(e, m, places=6)
            self.assertEqual(F.fit_units(c[4], c[5], e), u, c)

    def _bias(self, side, sl, held, eq=100000, price=150.0, risk=2):
        with mock.patch.object(F, "_MARGIN", None), mock.patch.object(F, "_CARRY", {"need": 0.0, "pnl": 0.0, "n": 0}), \
                mock.patch.object(F, "yen_cap_pct", lambda: 3.0):
            return F.yen_bias(side, sl, price, held=held, equity=eq, risk_pct=risk)

    def test_notice_text_shows_the_reduced_lot(self):
        b = self._bias("long", 20, {"long": 1500.0, "short": 0.0})
        self.assertEqual((b["alone"], b["units"], b["full"], b["by"]), (10000, 7000, False, "side"))
        self.assertIn("円売りの合計リスク", F.bias_text(b)); self.assertIn("7,000通貨まで（単独なら10,000通貨）", F.bias_text(b))
        full = self._bias("long", 20, {"long": 2900.0, "short": 0.0})
        self.assertTrue(full["full"]); self.assertIn("円売りの合計リスクが上限のため見送り", F.bias_skip_reason(full))
        other = self._bias("short", 20, {"long": 2900.0, "short": 0.0})
        self.assertFalse(other["full"], "逆向きの合図まで止めない"); self.assertEqual(other["by"], "total")
        self.assertIsNone(self._bias("long", 20, {"long": 0.0, "short": 0.0})); self.assertEqual(F.bias_text(None), "")

    def _run(self, side):
        """GBPを保有中（損切り額2,900円＝資金10万円の2.9%）に、ドル円の合図が出た回。"""
        self.write(F.POSITIONS_FILE, self._data(("GBP_JPY", "long", 10000, 29, {"mode": "mtf"})))
        real = F.score_pair
        def sp(sym, ohlc=None):
            r = real(sym, ohlc)
            return dict(r, side=side if sym == "USD_JPY" else None, sl_pips=20.0, tp_pips=32.0) if r else r
        F.ACCOUNT_JPY = 100000
        try:
            with mock.patch.object(F, "score_pair", sp), mock.patch.object(F, "mtf_view", lambda s: None), \
                    mock.patch.object(F, "in_blackout", lambda s: False), mock.patch.object(F, "session_block_reason", lambda *a: None), \
                    mock.patch.object(F, "spread_blocks_entry", lambda *a: None), mock.patch.object(F, "yen_cap_pct", lambda: 3.0):
                F.main()
        finally:
            F.ACCOUNT_JPY = 0
        return self.status()

    def test_same_side_signal_is_skipped_when_full(self):
        st = self._run("買い"); p = next(x for x in st["pairs"] if x["symbol"] == "USD_JPY")
        self.assertIsNone(p["signal"]); self.assertIn("円売りの合計リスクが上限", p["skip_reason"])
        self.assertEqual((st["risk"]["long_yen"], st["risk"]["short_yen"], st["risk"]["side_cap_yen"]), (2900, 0, 3000))
        self.assertFalse(st["risk"]["full"], "全体の5%にはまだ届いていない")

    def test_opposite_side_signal_still_comes_out(self):
        st = self._run("売り"); p = next(x for x in st["pairs"] if x["symbol"] == "USD_JPY")
        self.assertEqual(p["signal"], "売り")

    def test_gotobi_lot_shrinks_with_other_yen_shorts(self):
        q = {"USD_JPY": {"bid": 150.0, "ask": 150.0}}
        with mock.patch.object(F, "account_jpy", lambda: 100000.0), mock.patch.object(F, "_MARGIN", None), \
                mock.patch.object(F, "gotobi_risk_pct", lambda: 2.0), mock.patch.object(F, "yen_cap_pct", lambda: 3.0):
            with mock.patch.object(F, "_HELD_RISK", {"long": 0.0, "short": 0.0}):
                a = F.gotobi_plan(q)
            with mock.patch.object(F, "_HELD_RISK", {"long": 2000.0, "short": 0.0}):
                b, c = F.gotobi_plan(q), F.gotobi_plan(q, alone=True)
            with mock.patch.object(F, "_HELD_RISK", {"long": 3000.0, "short": 0.0}):
                z = F.gotobi_plan(q)
        self.assertIsNone(a["bias"]); self.assertEqual(c["units"], a["units"], "先の日付の目安は今の建玉で減らさない")
        self.assertLess(b["units"], a["units"]); self.assertLessEqual(b["units"] * b["stop"] * 0.01, 1000)
        self.assertIn("から減らしています", F.gotobi_open_message(b)); self.assertEqual(z["units"], 0)
        self.assertIn("は見送り（ほかの建玉と合わせた", F.gotobi_open_message(z))


class ProReportTest(unittest.TestCase):
    """engine/pro_report.py: 答えの分かっているデータで、統計の計算を確かめる。"""

    def setUp(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy なし")
        import pro_report as P
        self.np, self.P = np, P

    def test_daily_series(self):
        D = datetime.date
        days, r = self.P.daily([(D(2024, 1, 5), 1.0), (D(2024, 1, 6), 1.0), (D(2024, 1, 8), -1.0), (D(2023, 1, 1), 9.0)], D(2024, 1, 1), D(2024, 1, 12), 2)
        self.assertEqual(len(days), 10); got = dict(zip(days, r))
        self.assertAlmostEqual(got[D(2024, 1, 5)], 0.04, msg="土曜の早朝に建てた分は金曜へ"); self.assertAlmostEqual(got[D(2024, 1, 8)], -0.02)
        self.assertAlmostEqual(sum(r), 0.02, msg="期間の外は数えない")

    def test_metrics_by_hand(self):
        m = self.P.metrics(self.np.array([0.1, -0.1, 0.05, -0.2, 0.3]))
        self.assertAlmostEqual(m["mdd"], (0.9 * 1.05 * 0.8 - 1) * 100); self.assertEqual(m["under_days"], 4)

    def test_deflated_sharpe_sees_through_luck(self):
        r = self.np.random.default_rng(1); best = []
        for _ in range(60):
            Z = r.standard_normal((800, 200)); best.append(self.P.deflated(Z[:, (Z.mean(0) / Z.std(0)).argmax()])["dsr"])
        self.assertTrue(35 < self.np.mean(best) < 65, "運だけの一番良い物は50%前後のはず")
        self.assertGreater(self.P.deflated(r.standard_normal(2000) + 0.15)["dsr"], 95)

    def test_pbo(self):
        r = self.np.random.default_rng(2); M = r.standard_normal((800, 20))
        self.assertGreater(self.np.mean([self.P.pbo(r.standard_normal((800, 20)))["pbo"] for _ in range(4)]), 25)
        M[:, 3] += 0.4
        self.assertLess(self.P.pbo(M)["pbo"], 1)

    def test_day_moves_include_the_weekend_gap(self):
        D = datetime.date
        class S:
            def minutes(s, sym, d):
                t0 = int(datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)
                return {D(2024, 1, 5): [(t0 + 72000000, 100, 100, 100, 100, 1)],
                        D(2024, 1, 7): [(t0 + 79200000, 98, 98.2, 97, 98, 1), (t0 + 79260000, 98, 99, 98, 99, 1)]}.get(d, [])
        v = self.P.day_moves(S(), "USD_JPY", D(2024, 1, 5), D(2024, 1, 8))
        self.assertEqual(list(v), [D(2024, 1, 8)]); self.assertAlmostEqual(v[D(2024, 1, 8)][0], -0.03); self.assertAlmostEqual(v[D(2024, 1, 8)][2], -0.03)

    def test_events_do_not_overlap(self):
        D = datetime.date; base = D(2024, 1, 1); r = random.Random(0)
        M = {s: {base + datetime.timedelta(days=i): [-r.random() / 10, r.random() / 10, -0.01, 0.01] for i in range(200)} for s in self.P.SYMS}
        ev = self.P.pick_events(M)
        self.assertEqual([e["kind"] for e in ev], ["円高"] * 6 + ["円安"] * 4)
        a = [D.fromisoformat(e["date"]) for e in ev[:6]]
        self.assertTrue(all(abs((x - y).days) > 5 for i, x in enumerate(a) for y in a[i + 1:]))


class ReportPageTest(unittest.TestCase):
    """report.js: 急変の試算・VaR・判定。"""

    def _node(self, js):
        node = shutil.which("node")
        if not node:
            self.skipTest("node なし")
        r = subprocess.run([node, "-e", "const X=require(%s);const D=require(%s);console.log(JSON.stringify((()=>{%s})()))"
                            % (json.dumps(os.path.join(ROOT, "report.js")), json.dumps(os.path.join(ROOT, "data", "pro_report.json")), js)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_stress_by_hand(self):
        e = "const e={move:{USD_JPY:-5},jump:{USD_JPY:-1}},q=(side,sl)=>X.stress([{symbol:'USD_JPY',side,lot:10000,price:150,sl}],e);"
        v = self._node(e + "return [q(1,null),q(1,20),q(1,700),q(-1,20)]")
        self.assertAlmostEqual(v[0]["open"], -75000); self.assertAlmostEqual(v[0]["stop"], -75000, msg="損切りが無ければ同じ")
        self.assertAlmostEqual(v[1]["stop"], -(0.20 + 1.5) * 10000, msg="損切り幅＋1分の飛び")
        self.assertAlmostEqual(v[2]["stop"], -75000, msg="損切りなしより悪くはしない")
        self.assertAlmostEqual(v[3]["stop"], 75000)

    def test_var_by_hand(self):
        v = self._node("const m={USD_JPY:[...Array(100).keys()].map(i=>i-50)};return X.valueAtRisk([{symbol:'USD_JPY',side:1,lot:100,price:100}],m,.95)")
        self.assertEqual((v["n"], v["worst"], v["var"], v["cvar"]), (100, 5000, 4600, 4800))

    def test_verdict_needs_both_conditions(self):
        v = self._node("return [[.01,99,.1],[.01,92,.1],[-.01,99,.1],[-.1,1,-.02]].map(a=>X.verdict({ci_lo:a[0],dsr:a[1],avg_r:a[2]}).k)")
        self.assertEqual(v, ["ok", "mid", "mid", "ng"])

    def test_saved_report_is_complete(self):
        v = self._node("return [Object.keys(D.strategies).sort(),D.events.length,Object.keys(D.recent.moves).length,Object.entries(D.strategies).filter(([k,s])=>X.verdict(s).k==='ok').map(x=>x[0])]")
        self.assertEqual(v[0], ["day_ab", "gotobi", "gotobi_23", "mtf", "mtf_a", "swing"]); self.assertEqual(v[1:3], [10, 4])

    def test_no_personal_numbers_are_sent_or_saved(self):
        with open(os.path.join(ROOT, "report.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn("setItem", js); self.assertNotIn("POST", js); self.assertNotIn("http", js)
        with open(os.path.join(ROOT, "data", "pro_report.json"), encoding="utf-8") as f:
            self.assertNotIn("equity", f.read())


class PrivateStoreTest(RunTestCase):
    """個人の記録を非公開リポジトリに置く仕組み（private_repo.py・split_status・priv.js）。本物の git で一連の流れを回す。"""

    POS = {"id": "p1", "symbol": "USD_JPY", "side": "long", "entry": 158.5, "lot": 3000, "tp_pips": 20, "sl_pips": 10, "status": "open", "mode": "day"}

    def setUp(self):
        super().setUp()
        import private_repo as R
        self.R = R
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, True)
        self.data, self.store = os.path.join(self.root, "data"), os.path.join(self.root, "private")
        os.makedirs(self.data)
        self.bare = os.path.join(self.root, "remote.git")
        g = lambda *a, cwd=None: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=cwd, check=True, capture_output=True, text=True)
        self.git = g
        g("init", "-q", "--bare", "-b", "main", self.bare); seed = os.path.join(self.root, "seed")
        g("clone", "-q", self.bare, seed); self.write(os.path.join(seed, "README.md"), "x")
        g("checkout", "-q", "-B", "main", cwd=seed); g("add", "-A", cwd=seed); g("commit", "-qm", "init", cwd=seed); g("push", "-q", "origin", "main", cwd=seed)
        self.seed = seed; self.setmode("mirror")

    def setmode(self, m):
        self.write(os.path.join(self.data, "private.json"), {"mode": m})

    def pub(self, n, obj=None):
        p = os.path.join(self.data, n)
        if obj is not None:
            self.write(p, obj)
        return self.R.read(p)

    def prv(self, n):
        return self.R.read(os.path.join(self.store, n))

    def checkout(self):
        shutil.rmtree(self.store, True); self.git("clone", "-q", self.bare, self.store)

    def app_writes(self, name, obj):
        """画面が、非公開リポジトリへ直接保存する。"""
        self.git("pull", "-q", cwd=self.seed); self.write(os.path.join(self.seed, name), obj)
        self.git("add", "-A", cwd=self.seed); self.git("commit", "-qm", "app", cwd=self.seed); self.git("push", "-q", "origin", "main", cwd=self.seed)

    def cycle(self, run=True, state="success"):
        """Actions の1回ぶん: 開く → エンジン → 保存。"""
        shutil.rmtree(self.store, True)
        if state == "success":
            self.checkout()
        st = self.R.open_store(self.root, self.store, state); m = self.R.mode(self.root)
        base = self.store if st == "ok" else self.data
        old = {n: getattr(F, n) for n in ("PRIVATE_STATE", "PRIVATE_MODE", "PRIVATE_DIR", "STATUS_FILE", "STATUS_PRIVATE_FILE", "POSITIONS_FILE",
                                          "ENTRY_LOG_FILE", "MARGIN_SENT_FILE", "LINE_PENDING_FILE", "PRIVATE_ALERT_FILE")}
        j = os.path.join
        F.PRIVATE_STATE, F.PRIVATE_MODE, F.PRIVATE_DIR = st, m, self.store
        F.STATUS_FILE, F.STATUS_PRIVATE_FILE, F.PRIVATE_ALERT_FILE = j(self.data, "status.json"), j(base, "status_private.json"), j(self.data, "private_alert.json")
        F.POSITIONS_FILE, F.ENTRY_LOG_FILE, F.MARGIN_SENT_FILE, F.LINE_PENDING_FILE = (j(base, n) for n in ("positions.json", "entry_log.json", "margin_alert.json", "line_pending.json"))
        F._WARNINGS.clear(); self.reset_caches()
        try:
            if run:
                F.main()
            merged = F.read_status() if run else None
        finally:
            for n, v in old.items():
                setattr(F, n, v)
        if st == "ok":
            if m == "mirror":
                self.R.mirror(self.root, self.store)
            self.assertIsNotNone(self.R.push(self.store))
        return st, merged

    def test_mirror_then_only(self):
        self.pub("positions.json", {"positions": [self.POS]}); self.pub("account.json", {"equity": 100000, "updated_at": "2026-12-27 20:00 JST"})
        st, m = self.cycle()
        self.assertEqual(st, "ok"); self.assertEqual(self.prv("positions.json"), self.pub("positions.json"), "初回は公開側から写す")
        self.assertEqual(self.pub("status.json")["private"], "on"); self.assertEqual(len(self.pub("status.json")["open_positions"]), 1, "mirror の間は公開側も今までどおり")
        self.assertEqual(self.pub("account.json")["equity"], 100000)
        # 画面が非公開側に登録 → 次の回で見張りが始まり、公開側の写しにも入る
        q = dict(self.POS, id="p2", symbol="AUD_JPY", entry=97.1)
        self.app_writes("positions.json", {"positions": [self.POS, q]}); st, m = self.cycle()
        self.assertEqual({p["id"] for p in m["open_positions"]}, {"p1", "p2"}); self.assertEqual(len(self.pub("positions.json")["positions"]), 2)
        # 公開側を空にする段階
        self.setmode("only"); self.pub("positions.json", {"positions": []}); st, m = self.cycle()
        self.assertEqual((st, len(m["open_positions"])), ("ok", 2), "公開側が空でも見張りは続く")
        s = json.dumps(self.pub("status.json"), ensure_ascii=False)
        self.assertEqual(self.pub("status.json")["open_positions"], [])
        for w in ('"risk":', '"margin"', "158.5", '"equity"', '"units"', "保有中", "p1"):
            self.assertNotIn(w, s, f"公開の status.json に {w} が残っている")
        self.app_writes("positions.json", {"positions": [dict(self.POS, status="closed", close_yen=-300)]}); st, m = self.cycle()
        self.assertEqual((len(m["open_positions"]), len(m["closed_positions"])), (0, 1)); self.assertNotIn("close_yen", json.dumps(self.pub("status.json")))

    def test_old_screen_writing_to_the_public_side_is_not_lost(self):
        a, b, c = (dict(self.POS, id=i) for i in "abc")
        self.pub("positions.json", {"positions": [a, b]}); self.cycle(run=False)
        self.app_writes("positions.json", {"positions": [a, b, dict(self.POS, id="d")]})             # 新しい画面が d を登録
        self.pub("positions.json", {"positions": [dict(a, status="closed"), c]})                      # 古い画面が a を決済・b を削除・c を登録
        self.cycle(run=False); got = {p["id"]: p["status"] for p in self.prv("positions.json")["positions"]}
        self.assertEqual(got, {"a": "closed", "d": "open", "c": "open"}); self.assertEqual(self.pub("positions.json"), self.prv("positions.json"))
        self.setmode("only"); self.pub("positions.json", {"positions": [dict(self.POS, id="e")]}); self.cycle(run=False)
        self.assertEqual({p["id"] for p in self.prv("positions.json")["positions"]}, {"a", "c", "d", "e"}); self.assertEqual(self.pub("positions.json"), {"positions": []})

    def test_unreadable_store_is_never_treated_as_no_positions(self):
        self.pub("positions.json", {"positions": [self.POS]}); self.cycle()
        st, m = self.cycle(state="failure")
        self.assertEqual((st, len(m["open_positions"])), ("fail", 1), "mirror の間は公開側の写しで見張る"); self.assertFalse([x for x in self.sent["line"] if "🚨" in x], "1回だけなら知らせない")
        self.setmode("only"); self.pub("positions.json", {"positions": []})
        st, m = self.cycle(state="failure")
        al = [x for x in self.sent["line"] if "🚨 建玉の保管場所" in x]
        self.assertEqual(len(al), 1); self.assertIn("見張り", al[0]); self.assertIn("止まっています", al[0]); self.assertEqual(self.pub("status.json")["private"], "error")
        self.cycle(state="failure"); self.assertEqual(len([x for x in self.sent["line"] if "🚨 建玉の" in x]), 1, "6時間は繰り返さない")
        st, m = self.cycle()
        self.assertEqual(len(m["open_positions"]), 1, "直ったら、消えずに見張りが戻る"); self.assertTrue([x for x in self.sent["line"] if "また読める" in x])

    def test_screen_wins_when_both_write(self):
        self.pub("positions.json", {"positions": [self.POS]}); self.cycle(run=False); self.checkout()
        self.app_writes("positions.json", {"positions": []}); self.write(os.path.join(self.store, "positions.json"), {"positions": [dict(self.POS, tp_pips=99)]})
        self.R.push(self.store); self.checkout(); self.assertEqual(self.prv("positions.json"), {"positions": []})

    FULL = {"generated_at": "x", "market_open": True, "risk": {"open_yen": 1}, "margin": {"pct": 99}, "open_positions": [{"id": 1}], "closed_positions": [{"id": 2}],
            "gotobi_next": {"date": "2027-01-08", "units": 4000, "equity": 5, "stop": 30}, "warnings": [{"tag": "margin", "msg": "維持率"}, {"tag": "cost", "msg": "c"}],
            "pairs": [{"symbol": "USD_JPY", "skip_reason": "円売りの合計リスクが上限のため見送り（保有中2,900円／上限3,000円）"}, {"symbol": "EUR_JPY", "skip_reason": "上位足と逆行"}]}

    def test_split_and_merge_are_inverse_and_same_on_screen(self):
        pub, prv = F.split_status(self.FULL)
        self.assertEqual(F.merge_status(pub, prv), self.FULL)
        self.assertEqual((pub["warnings"], pub["pairs"][0]["skip_reason"], pub["pairs"][1]["skip_reason"], pub["gotobi_next"]), ([{"tag": "cost", "msg": "c"}], None, "上位足と逆行", {"date": "2027-01-08", "stop": 30}))
        node = shutil.which("node")
        if node:
            for a, b in ((pub, prv), (pub, None), (dict(pub, margin={"pct": 1}), {"top": {}})):
                r = subprocess.run([node, "-e", "const X=require(%s);console.log(JSON.stringify(X.mergeStatus(%s,%s)))" % (json.dumps(os.path.join(ROOT, "priv.js")), json.dumps(a), json.dumps(b))], capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(r.stdout), F.merge_status(a, b))

    def test_public_log_has_no_personal_numbers(self):
        import contextlib, io
        self.write(F.POSITIONS_FILE, {"positions": [dict(self.POS, entry=158.512, lot=50000)]}); F.ACCOUNT_JPY = 100000; o, e = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            F.main()
        log = o.getvalue() + e.getvalue()
        self.assertTrue(log); self.assertNotIn("158.512", log); self.assertNotRegex(log, r"[+-][\d,]+円"); self.assertNotIn("維持率が", log)

    def test_carry_stop_loss_is_counted_as_yen_selling(self):
        pos = [{"sym": "MXN_JPY", "lot": 1, "entry": 8.4, "sl": 8.3}, {"sym": "ZAR_JPY", "lot": 2, "entry": 8.0, "sl": None}, {"sym": "AUD_NZD", "lot": 1, "entry": 1.1, "sl": 1.0}, {"sym": "TRY_JPY", "lot": 1, "entry": 3.0, "sl": 3.1}]
        self.assertAlmostEqual(F.carry_risk({"positions": pos}), 1000)
        with mock.patch.object(F, "_CARRY", {"need": 0, "pnl": 0, "n": 1, "risk": 1000.0}):
            self.assertAlmostEqual(F.side_risk_yen({"positions": [self.POS]})["long"], 1300)
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            src = f.read()
        node = shutil.which("node")
        if node:
            js = src[src.index("function carryRisk("):src.index("// CARRYRISK-END")]
            r = json.loads(subprocess.run([node, "-e", js + ";console.log(JSON.stringify(carryRisk(%s)))" % json.dumps(pos)], capture_output=True, text=True, check=True).stdout)
            self.assertAlmostEqual(r["yen"], 1000); self.assertEqual((r["n"], r["noSl"]), (2, 1))

    def test_private_folder_can_never_be_committed(self):
        r = subprocess.run(["git", "check-ignore", "private/positions.json"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)


class SceneStudyTest(unittest.TestCase):
    """engine/scene_study.py: 未来を見ていないこと、結果の数え方、判定。"""

    def setUp(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy なし")
        import scene_study as S
        self.np, self.S = np, S

    def _bars(self, n=2500):
        np, S = self.np, self.S; r = np.random.default_rng(0); t = np.arange(n) * 3600000.0 + S.year_ms(2020); out = {}
        for s in S.SYMS:
            c = 100 * np.exp(np.cumsum(r.standard_normal(n) * .001)); out[s] = (t, c * 1.0005, c * 0.9995, c)
        return out

    def test_future_bars_never_change_a_scene(self):
        np, S = self.np, self.S; b = self._bars(); z = S.scenes(b); cut = 1500
        zz = S.scenes({s: tuple(v[:cut] for v in x) for s, x in b.items()}); T = b["USD_JPY"][0][cut - S.HOLD - 2]
        self.assertTrue(np.allclose(z[z[:, 0] <= T], zz[zz[:, 0] <= T])); self.assertEqual(z.shape[1], 7 + len(S.NAMES))

    def test_outcome_by_hand(self):
        np, S = self.np, self.S; n = 100; c = np.full(n, 100.0); h, l = c + .01, c - .01; a = np.full(n, 1 / S.SL_ATR)      # 損切り幅=1.0
        h[5] = 101.9; l[20] = 98.9; h2 = h.copy(); h2[20] = 98.5; l[20] = 98.0
        r, d = S.outcome(h2, l, c, a, 1, 0.0)
        self.assertAlmostEqual(r[0], S.TP_R); self.assertEqual(d[0], 5)
        self.assertAlmostEqual(r[10], -1.5, msg="窓を開けて飛んだら、飛んだ先の値で損切り"); self.assertEqual(d[10], 10)
        r, d = S.outcome(c + .01, c - .01, c, a, -1, 2.0); self.assertAlmostEqual(r[0], -0.02); self.assertEqual(d[0], S.HOLD); self.assertTrue(np.isnan(r[-1]))

    def test_training_never_touches_the_tested_years(self):
        np, S = self.np, self.S; t = np.array([S.year_ms(y) + d * 86400000.0 for y in range(2004, 2013) for d in range(0, 365, 3)]); seen = []
        def fake(Xa, Ya, Xb):
            seen.append((Xa.max(), Xb.min())); return np.zeros((len(Xb), Ya.shape[1]))
        with mock.patch.object(S, "predict", fake):
            te, p, pc = S.walk(t, t[:, None], t[:, None], 2012)
        self.assertLess(seen[0][0], S.year_ms(2010) - 4 * 86400000); self.assertGreaterEqual(t[te].min(), S.year_ms(2012)); self.assertEqual(len(p), te.sum())

    def test_judge(self):
        np, S = self.np, self.S; r = np.random.default_rng(1); T = {}
        for m, e in (("scene", 0.25), ("swing", 0.0), ("mtf", 0.0), ("day", -0.1)):
            t = np.sort(r.uniform(S.year_ms(2010), S.year_ms(2026), 4000)); T[m] = np.column_stack([t, np.zeros(4000), np.ones(4000), r.normal(e, 1, 4000), np.full(4000, .01), np.zeros(4000)])
        res = S.judge(T, dict.fromkeys(T, 0.0))
        self.assertEqual({m: v["pass"] for m, v in res.items()}, {"scene": True, "swing": False, "mtf": False, "day": False})


class SceneStudy2Test(unittest.TestCase):
    """engine/scene_study2.py: 逆数にした通貨の数え方、同じ取り方、ファイルの読み方。"""

    def setUp(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy なし")
        import scene_study as S, scene_study2 as Z
        self.np, self.S, self.Z = np, S, Z

    def test_cost_is_right_for_every_quote(self):
        np, S, Z = self.np, self.S, self.Z; n = 1500; r = np.random.default_rng(0); t = np.arange(n) * 3600000.0 + S.year_ms(2020); b = {}
        for name in Z.GROUPS["usd"]:
            c = np.exp(np.cumsum(r.standard_normal(n) * .0005)) * 1.3
            b[name] = (t, 1 / (c * .9995), 1 / (c * 1.0005), 1 / c) if name in Z.INVERT else (t, c * 1.0005, c * .9995, c)
        z = Z.make("usd", b); self.assertEqual(S.SYMS[0], "USD_JPY", "差し替えた一覧を元に戻す"); self.assertIsInstance(S.SPREAD["USD_JPY"], float)
        for name in ("EUR_USD", "CAD_USD"):
            i = Z.GROUPS["usd"].index(name); q = z[z[:, 1] == i][0]; k = int(np.searchsorted(t, q[0])); c = b[name][3]; a = S.base(*b[name])[1][k]
            want = 0.5 * 0.0001 * (c[k] ** 2 if name in Z.INVERT else 1) / (a * S.SL_ATR)                 # 0.5pips を、損切り幅で割った物
            self.assertAlmostEqual(q[6], want, places=9)

    def test_same_trades_as_the_first_study(self):
        np, S, Z = self.np, self.S, self.Z; r = np.random.default_rng(1); n = 4000
        z = np.column_stack([np.sort(r.uniform(S.year_ms(2009), S.year_ms(2013), n)), r.integers(0, 4, n), r.normal(size=n), r.normal(size=n), r.integers(1, 72, n), r.integers(1, 72, n), np.full(n, .01), r.normal(size=(n, 3))])
        with mock.patch.object(S, "predict", lambda A, Y, B: B[:, :2]):
            a = S.scene_year(z, 2012); te, p, pc = S.walk(z[:, 0], z[:, 7:], z[:, 2:4], 2012); b = Z.trades(z[te], p, max(0.0, np.percentile(pc.max(1), 90)))
        self.assertGreater(len(a), 10); self.assertTrue(np.array_equal(a, b))

    def test_monthly_file(self):
        import lzma, struct
        raw = lzma.compress(b"".join(struct.pack(">5if", *x) for x in ((0, 130000, 130100, 129900, 130200, 5.0), (3600, 1, 1, 1, 1, 0.0))), format=lzma.FORMAT_ALONE)
        self.assertEqual(self.Z.decode(raw, "EUR_USD", 2024, 3), [(1709251200000, 1.302, 1.299, 1.301)]); self.assertEqual(self.Z.decode(b"", "EUR_USD", 2024, 3), [])
        self.assertEqual(len(self.Z.MONTHS), 276)

    def test_only_months_before_listing_may_be_missing(self):
        import shutil, tempfile
        Z = self.Z; d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        with mock.patch.object(Z, "DIR", d):
            os.makedirs(os.path.join(d, "NZD_JPY")); put = lambda y, m, e="": open(Z.path("NZD_JPY", y, m) + e, "w").close()
            for y, m in Z.MONTHS:
                put(y, m, ".none" if y < 2006 else "")
            self.assertEqual(Z.available("NZD_JPY")[0], (2006, 1)); self.assertEqual(len(Z.available("NZD_JPY")), 276 - 25)
            os.remove(Z.path("NZD_JPY", 2004, 5) + ".none")                       # 404 と確かめていない月は、認めない
            self.assertRaises(SystemExit, Z.available, "NZD_JPY"); put(2004, 5, ".none")
            os.remove(Z.path("NZD_JPY", 2015, 5)); put(2015, 5, ".none")          # 途中の抜けは、404 でも止める
            self.assertRaises(SystemExit, Z.available, "NZD_JPY"); put(2015, 5)
            for m in range(1, 13):
                os.remove(Z.path("NZD_JPY", 2006, m)); put(2006, m, ".none")      # 始まりが遅すぎても止める
            self.assertRaises(SystemExit, Z.available, "NZD_JPY"); self.assertRaises(SystemExit, Z.available, "CAD_JPY")

    def test_group_starts_when_all_pairs_are_listed(self):
        np, S, Z = self.np, self.S, self.Z; n = 3000; r = np.random.default_rng(2); t = np.arange(n) * 3600000.0 + S.year_ms(2020); b = {}
        for i, name in enumerate(Z.GROUPS["yen"]):
            c = np.exp(np.cumsum(r.standard_normal(n) * .0005)) * 90; k = 1200 if i == 0 else 0
            b[name] = (t[k:], (c * 1.0005)[k:], (c * .9995)[k:], c[k:])
        z = Z.make("yen", b); self.assertTrue(np.isfinite(z).all())
        for i in range(3):
            self.assertGreaterEqual(z[z[:, 1] == i, 0].min(), t[1200], "ほかの通貨の動きが無い間は、場面にしない"); self.assertGreater((z[:, 1] == i).sum(), 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RepeatNotifyTest(unittest.TestCase):
    """同じ建玉に同じ通知を繰り返さない（2026-12-23 AUD/JPY の利確検討10通、12/24 USD/JPY のSL到達4通）。"""

    def setUp(self):
        for name in ("score_pair", "position_advice", "position_pl", "mtf_view", "_now_jst"):
            self.addCleanup(setattr, F, name, F.__dict__[name])
        F.score_pair = lambda sym, oh=None: {"score": 0.5, "atr": 0.1}
        self.adv = {"level": "watch", "label": "🟡 利確検討", "reason": "シグナル弱化(テクニカル+0.26/新規基準0.45未満)",
                    "mfe": None}
        F.position_advice = lambda p, t, sc, mfe=None: dict(self.adv)
        F.position_pl = lambda p, t: {"symbol": p["symbol"], "side": p["side"], "entry": 105.113,
                                      "current": 105.119, "pips": 0.6, "yen": 42}
        F.mtf_view = lambda sym: {"na": True}
        self.now = datetime.datetime(2026, 12, 23, 9, 0, tzinfo=F.JST)
        F._now_jst = lambda: self.now

    def _run(self, prev):
        data = {"positions": [{"id": "p1", "symbol": "AUD_JPY", "side": "long", "entry": 105.113,
                               "status": "open", "mode": "swing"}]}
        return F.check_positions(data, {"AUD_JPY": {"bid": 105.119, "ask": 105.13}}, {"p1": prev},
                                 market_open=False)

    def test_watch_once_then_quiet_while_flapping(self):
        mail, line, adv, ev = self._run({"adv_level": "hold"})
        self.assertEqual(len(mail), 1)
        notified = adv["p1"]["notified"]
        self.assertIn("watch", notified)
        # ホールドに戻ってまた利確検討になっても、4時間以内は送らない
        self.now += datetime.timedelta(minutes=30)
        mail, line, adv, ev = self._run({"adv_level": "hold", "notified": notified})
        self.assertEqual(mail, [])
        self.assertEqual(adv["p1"]["level"], "watch", "画面の判定は今までどおり更新する")
        # 4時間たてば、もう一度だけ送る
        self.now += datetime.timedelta(minutes=F.NOTIFY_WATCH_GAP_MIN)
        mail, line, adv, ev = self._run({"adv_level": "hold", "notified": notified})
        self.assertEqual(len(mail), 1)

    def test_sl_hit_only_once(self):
        self.adv = {"level": "cut", "label": "🛑 損切り推奨", "reason": "SL到達", "mfe": None}
        mail, line, adv, ev = self._run({"adv_level": "watch"})
        self.assertEqual(len(mail), 1)
        notified = adv["p1"]["notified"]
        self.now += datetime.timedelta(hours=8)
        mail, line, adv, ev = self._run({"adv_level": "watch", "notified": notified})
        self.assertEqual(mail, [], "SL到達は1つの建玉につき1回")

    def test_news_watch_is_per_event(self):
        self.adv = {"level": "watch", "label": "🟡 利確検討", "reason": "まもなく重要指標（BOJ Gov Ueda Speaks/約4分後）",
                    "mfe": None}
        mail, line, adv, ev = self._run({"adv_level": "hold", "notified": {"watch": 1}})
        self.assertEqual(len(mail), 1, "指標前の利確検討は、ふつうの利確検討とは別に送る")

    def test_keys(self):
        self.assertEqual(F.notify_key({"level": "cut", "label": "🛑 損切り推奨", "reason": "SL到達"}), "cut:hit")
        self.assertEqual(F.notify_key({"level": "take", "label": "🎯 TP接触（要確認）", "reason": "x", "touched": True}),
                         "take:hit")
        self.assertIsNone(F.notify_key({"level": "watch", "label": "🟡 様子見", "reason": "明確なサインなし"}))
        self.assertTrue(F.notify_due("cut:hit", {}, 0))
        self.assertFalse(F.notify_due("cut:hit", {"cut:hit": 0}, 10 ** 12))

    def test_the_state_survives_to_the_next_run(self):
        with open(os.path.join(ROOT, "engine", "fx_signal.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"notified": op.get("notified")', src)
        self.assertIn('"notified":adv.get("notified")', src)


class MaintenanceSkipTest(unittest.TestCase):
    """GMOのメンテナンス中（ERR-5201）は、検証を「失敗」ではなく「見送り」にする（Long Backtest の失敗7回はすべて土曜）。"""

    def tearDown(self):
        mock_api.fail_mode = None
        F.API_MAINTENANCE[0] = False
        F._fail_streak[0] = 0

    def test_api_marks_maintenance(self):
        F.API_MAINTENANCE[0] = False
        mock_api.fail_mode = lambda url, params: mock_api.Resp(
            {"status": 5, "messages": [{"message_code": "ERR-5201", "message_string": "MAINTENANCE. Please wait for a while"}]})
        with mock.patch.object(F.time, "sleep", lambda s: None):
            self.assertIsNone(F.api_get("/v1/klines", {"symbol": "USD_JPY"}, retries=1, quiet=True))
        self.assertTrue(F.API_MAINTENANCE[0])

    def test_backtest_exits_zero_in_maintenance(self):
        with open(os.path.join(ROOT, "engine", "backtest.py"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("どのモードも集計できませんでした")
        self.assertIn("F.API_MAINTENANCE[0]", src[i - 400:i])
        self.assertIn("sys.exit(0)", src[i - 400:i])


class WatchdogTest(unittest.TestCase):
    """通知が止まったら1回だけ知らせる見張り。"""

    def test_age_and_window(self):
        import watchdog as W
        now = datetime.datetime(2026, 12, 18, 20, 40, tzinfo=W.JST)
        self.assertAlmostEqual(W.status_age_min({"generated_at": "2026-12-18 20:00 JST"}, now), 40)
        self.assertIsNone(W.status_age_min({}, now))
        self.assertFalse(W.should_alert(10))
        self.assertTrue(W.should_alert(W.STALE_MIN))
        self.assertTrue(W.should_alert(W.STALE_MIN + W.WINDOW_MIN - 1))
        self.assertFalse(W.should_alert(W.STALE_MIN + W.WINDOW_MIN), "同じ停止で何度も送らない")
        self.assertFalse(W.should_alert(None))

    def test_window_covers_the_schedule(self):
        import watchdog as W
        with open(os.path.join(ROOT, ".github", "workflows", "watchdog.yml"), encoding="utf-8") as f:
            wf = f.read()
        every = int(re.search(r"cron: '\*/(\d+) ", wf).group(1))
        self.assertGreaterEqual(W.WINDOW_MIN, every, "見張りの間隔より窓が狭いと、止まっても知らせが出ないことがある")


class DigestGapTest(unittest.TestCase):
    def test_gap_lines(self):
        import weekly_digest as W
        today = datetime.date(2026, 12, 27)
        ms = datetime.datetime(2026, 12, 20, tzinfo=W.JST).timestamp() * 1000
        old = datetime.datetime(2026, 6, 1, tzinfo=W.JST).timestamp() * 1000
        fwd = {"closes": {"a": {"mode": "swing", "R": -1.0, "closed": ms}, "b": {"mode": "swing", "R": 0.6, "closed": ms},
                          "c": {"mode": "swing", "R": 5.0, "closed": old}}}
        bt = {"hist5": {"swing": {"advice": {"all": {"avg_r": 0.01}}}}}
        lines = W.gap_lines(fwd, bt, today)
        self.assertIn("  スイング: 前向き 2回 -0.20R ／ 5年検証 +0.01R（差 -0.21R）", lines)
        self.assertEqual(W.gap_lines({}, bt, today), [])
        subj, body = W.build_digest({}, bt, {}, today=today, fwd=fwd)
        self.assertIn("検証と実際の差", body)
