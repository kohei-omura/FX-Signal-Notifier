#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ダマシを減らすためのフィルター案（上位足トレンドの確認・レンジ相場の除外）。検証で不合格のため、本番の判定には使っていない。

設計の出どころ（考え方だけを参考に、コードは自分で書いた）:
  Freqtrade  freqtrade-strategies / TrendRiderStrategy
     ・4時間足で 終値>EMA200 かつ EMA50>EMA200、しかも ADX>20 の時を「4時間足のトレンドと一致」とする
     ・日足の EMA200 より上でだけ買う（悪いエントリーを減らすため）
     ・ADX<20 はレンジ。ボリンジャー幅は、自分の過去の平均との比で見る
  NOFX  grid_regime.go / grid_engine.go / prompt_builder.go
     ・ボリンジャー幅2%未満 かつ ATR1%未満 = 狭いレンジ。幅3%未満 かつ EMA20/50の差1%未満 = レンジ
     ・複数の時間足の向きがそろった時だけ入る（ここは式ではなく、AIへの指示文に書かれている）
為替に合わせて変えた所:
  NOFX の%は仮想通貨の値動き用。円ペアの1時間足はほぼ常に「狭いレンジ」になり使えないので、自分の過去の平均やATRとの比に置き換えた
結果（2026-12-26、23年・filter_study.py）: 6つ×3モードの18通りで合格は0。本番には入れない。
  上位足フォローに "all" を足すと、直近8年は通した取引 -0.053R・見送った取引 +0.006R と逆に悪くなった
使う足: 終値が確定した足だけ（作りかけの足を見ると、判定が数分おきに変わるため）
"""
import bisect

H1, H4 = 3600000, 14400000
ADX_MIN = 20            # これ未満はレンジ（Freqtrade・NOFX 共通の目安）
SQUEEZE = 0.8           # ふだんの何倍より小さければ「縮んでいる」か
BASE = 240              # ふだん = 1時間足240本（10日。NOFX の中期の箱と同じ長さ）
FLAT_ATR = 1.0          # 1時間足のEMA20とEMA50の差がATRの何倍未満なら「横ばい」か
LABEL = {"big4h": "4時間足の大きな流れと一致", "day200": "日足200平均と一致", "adx4h": "4時間足に勢いがある(ADX20以上)",
         "squeeze": "値動きが縮んでいない", "flat": "1時間足の平均線が横ばいでない", "all": "大きな流れ+勢い+縮んでいない"}
FILTERS = tuple(LABEL)


def _mean(v, n):
    """直近 n 本の平均の系列（None を含む間は None）。"""
    out, s, k = [None] * len(v), 0.0, 0
    for i, x in enumerate(v):
        if x is None:
            s, k = 0.0, 0; continue
        s += x; k += 1
        if k > n:
            s -= v[i - n]; k = n
        if k == n:
            out[i] = s / n
    return out


def _day(ms):
    """日足の番号（UTCの日付）。日曜夜の足は月曜に入れる。"""
    k = int(ms // 86400000)
    return k + 1 if k % 7 == 3 else k                   # 1970-01-01 は木曜なので、7で割って3余る日が日曜


class Filter:
    """1通貨ぶん。rows1/rows4 = {開始ms: (高, 安, 終)} の1時間足・4時間足。"""

    def __init__(self, F, rows1, rows4):
        self.t1, self.t4 = sorted(rows1), sorted(rows4)
        o1, o4 = [rows1[t] for t in self.t1], [rows4[t] for t in self.t4]
        c1, c4 = [x[2] for x in o1], [x[2] for x in o4]
        self.c4, self.e50, self.e200 = c4, F.ema_series(c4, 50), F.ema_series(c4, 200)
        self.adx = [a and a[0] for a in F.adx_series(o4, 14)]
        self.atr = F.atr_series(o1, 14)
        self.f, self.s = F.ema_series(c1, 20), F.ema_series(c1, 50)
        self.width = [b and 4 * b[1] / b[0] for b in F.bb_series(c1, 20, 2)]
        self.ratio = [a and a / c for a, c in zip(self.atr, c1)]
        self.width0, self.ratio0 = _mean(self.width, BASE), _mean(self.ratio, BASE)
        days = {}                                       # 日足は4時間足から作る
        for i, t in enumerate(self.t4):
            days[_day(t + H4 - 1)] = i                  # 足の終わりの時刻で分ける（始まりで分けると、作りかけの日が混ざる）
        k = sorted(days); self.dc = [c4[days[d]] for d in k]
        self.d200 = F.ema_series(self.dc, 200)
        self.dkey = k

    def at(self, now, d):
        """now(ms) の時点で確定している足だけを見て、方向 d(1=買い/-1=売り) を通すか。
           {名前: True=通す / False=見送り}。足りなければ None。"""
        i, j = bisect.bisect_right(self.t1, now - H1) - 1, bisect.bisect_right(self.t4, now - H4) - 1
        k = bisect.bisect_left(self.dkey, _day(now)) - 1                  # 今日の日足はまだ作りかけなので昨日まで
        if min(i, j, k) < 0:
            return None
        v = (self.e50[j], self.e200[j], self.adx[j], self.d200[k], self.atr[i], self.f[i], self.s[i], self.width0[i], self.ratio0[i])
        if any(x is None for x in v):
            return None
        out = {"big4h": (self.c4[j] - self.e200[j]) * d > 0 and (self.e50[j] - self.e200[j]) * d > 0,
               "day200": (self.dc[k] - self.d200[k]) * d > 0,
               "adx4h": self.adx[j] >= ADX_MIN,
               "squeeze": not (self.width[i] < SQUEEZE * self.width0[i] and self.ratio[i] < SQUEEZE * self.ratio0[i]),
               "flat": abs(self.f[i] - self.s[i]) >= FLAT_ATR * self.atr[i]}
        out["all"] = out["big4h"] and out["adx4h"] and out["squeeze"]
        return out

    def nofx_narrow(self, now):
        """NOFX の元の値のまま（ボリンジャー幅2%未満 かつ ATR1%未満）だと「狭いレンジ」か。比べるためだけに使う。"""
        i = bisect.bisect_right(self.t1, now - H1) - 1
        return self.width[i] * 100 < 2 and self.ratio[i] * 100 < 1


def load(F, symbol, days, today=None):
    """アプリと同じデータの取り方で Filter を作る。days = さかのぼる日数。"""
    import datetime
    today = today or F._stats_today(); r1, r4 = {}, {}
    for b in range(days + 25):                          # 1時間足は「ふだん」の分を足して取る
        r1.update(F.klines_day(symbol, (today - datetime.timedelta(days=b)).strftime("%Y%m%d"), "1hour"))
    for y in range((today - datetime.timedelta(days=days + 330)).year, today.year + 1):      # 日足200本ぶん
        r4.update(F.klines_day(symbol, str(y), "4hour"))
    return Filter(F, r1, r4)
