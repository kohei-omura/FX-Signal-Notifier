#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仲値前ドル買いの前向き記録（engine/fix_forward.py）のテスト。ネットワーク不要。

守ること:
  - 08:00 の買値で買い 09:55 の売値で売った pips を記録する（実際のスプレッド込み）
  - 五十日・休日・記録済みの日は記録しない。09:55 の足が無い当日（10:00前）は記録しない
  - 値段が揃わない日は missing に残し、次の回で拾い直す
"""
import datetime, os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
import fix_forward as FF                          # noqa: E402

JST = FF.JST


class FakeAPI:
    def __init__(self, blank=()):
        self.blank = set(blank)

    def api_get(self, path, params, quiet=True):
        d = datetime.datetime.strptime(params["date"], "%Y%m%d").replace(tzinfo=JST)
        out = []
        for m in range(6 * 60, 30 * 60):
            t = d + datetime.timedelta(minutes=m)
            if t.date().isoformat() in self.blank:
                continue
            p = 150 + (0.05 if t.hour >= 9 else 0) + (0.003 if params["priceType"] == "ASK" else 0)
            out.append({"openTime": str(int(t.timestamp() * 1000)), "open": f"{p:.3f}"})
        return {"data": out}


OFF = lambda d: d.weekday() >= 5                                   # noqa: E731
GOTOBI = lambda a, b: [datetime.date(2027, 1, 5)]                  # noqa: E731


class FixForwardTest(unittest.TestCase):
    def test_records_real_spread_and_skips_gotobi(self):
        st = FF.update(FakeAPI(), datetime.datetime(2027, 1, 8, 10, 30, tzinfo=JST), OFF, GOTOBI, {})
        dates = [r["date"] for r in st["rows"]]
        self.assertNotIn("2027-01-05", dates)              # 五十日
        self.assertNotIn("2027-01-02", dates)              # 土曜
        self.assertIn("2027-01-08", dates)                 # 当日は 10:00 を過ぎたので記録
        r = st["rows"][-1]
        self.assertAlmostEqual(r["real"], 4.7)             # 150.050 − 150.003
        self.assertAlmostEqual(r["bid"], 4.8)              # 5.0 − 0.2
        self.assertAlmostEqual(r["spread_in"], 0.3)

    def test_today_before_exit_is_not_recorded(self):
        st = FF.update(FakeAPI(), datetime.datetime(2027, 1, 8, 9, 30, tzinfo=JST), OFF, GOTOBI, {})
        self.assertNotIn("2027-01-08", [r["date"] for r in st["rows"]])

    def test_missing_day_is_retried(self):
        st = FF.update(FakeAPI(blank={"2027-01-07"}), datetime.datetime(2027, 1, 8, 10, 30, tzinfo=JST), OFF, GOTOBI, {})
        self.assertIn("2027-01-07", st["missing"])
        st2 = FF.update(FakeAPI(), datetime.datetime(2027, 1, 8, 11, 0, tzinfo=JST), OFF, GOTOBI, st)
        self.assertIn("2027-01-07", [r["date"] for r in st2["rows"]])
        self.assertNotIn("2027-01-07", st2["missing"])
        self.assertEqual(len({r["date"] for r in st2["rows"]}), len(st2["rows"]))   # 二重に記録しない


if __name__ == "__main__":
    unittest.main()
