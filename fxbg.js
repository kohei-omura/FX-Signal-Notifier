/* FX Navi 背景アニメーション（見た目だけ。判定・計算・通知には触れない）
   ・ページ上部の <div class="fxhero"> の位置に、光の粒の世界地図と、主要通貨（$ € £ ¥ A$）をつなぐネットワーク、
     奥へ遠ざかる発光ローソク足を描く（ページと一緒にスクロールする）
   ・画面全体の奥には、3Dの波形メッシュと淡いローソク足（固定）
   画質：地図の層（小さい）だけは画面そのままの細かさ（最大3倍）で、画面全体の層は1.5倍で描く。
         2つに分けたので、全画面を3倍で描くより描く点の数がずっと少ない。
   軽さ：24fps上限、画面が隠れている間は停止、「動きを減らす」設定なら止まった絵だけ描く。 */
(function(){
  'use strict';
  if (window.__FXBG) return; window.__FXBG = true;
  // 陸地のビットマップ（2度刻み、経度-180〜180 × 緯度84〜-58。Natural Earth 110m から作成）
  var LAND = { w:180, h:72, lat0:84, step:2,
    b64:'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP4/9/8FAAAAAAAAAAAAAAAAAAAAAAC8f////wEA/AAAAAAPAAAAAAAAAABAKHj+//8PAGACAAAAAAAAAAAAAAAAIJsZAPD//wAAAAAABwD6B4ABAAAAAAAPgAAA/P8PAAAAAAYA/h8AAAAAAAAAuD/jH8D/PwAAAAAwsPv//wMfAADgf1D4z7gP+P8HAAAfAAD7/////z8I/v//////////////A8AGAAAAAAAAABD+/////////////w+AAwAAAAAAAAAAAPz///+fwgE/gAOA7+///////////wf4////f4AD4AEAAH7+/////////38/AP/4//8HeAIAAADgJ/7///////9/GACAAfj//4B/AAAACDD8////////D2AAAAQA//8/8A8AAIBA4f///////38ABwAAAOj//9//AQAAJvz/////////DzAAAAAA/P//+T8AAKD3//////////8DAQAAAED///8fAgAAwP//////////LwAAAAAA4P////EAAAD///////////8AAAAAAAD///+/AAAA4P8fPv7/////BwAAAAAA8P//fwIAAAC+/MD7/////z8GAAAAAAD///8HAAAA/jSPOP////9/EAAAAAAA8P//HwAAAOBDkP/n////vwMBAAAAAAD+//8AAAAAPDD6f/7///8xAAAAAAAA4P//DwAAAAB8APD/////P8YAAAAAAAD4/38AAAAA/AcA//////+DAQAAAAAAAP//AwAAAOD/M/j/////fwgAAAAAAADQ/xkAAAAA/v//v/////8HAAAAAAAAAP4DAgAAAPD///fz////fwAAAAAAAACAHyAAAACA//9/f/j///8DAAAAAAAAAPABAAAAAPz//+9/8P//XwAAAAAAAAAAHkAAAADA/////A/+938AAAAAAAAAAOAjGAAAAPz//99/wB9/AAAAAAAAAAAA+IMQAADA////+QP44AcEAAAAAAAAAAA6AAAAAPz//78PgAP6QAAAAAAAAAAAAA8AAADA////NwA4gB8MAAAAAAAAAACAAAAAAPz///8IAAPoAQEAAAAAAAAAAAh/AACA////fwAwgAQKAAAAAAAAAAAA+g8AAPj///8HAAQIgAEAAAAAAAAAAID/BQAAfv//PwAAAAERAAAAAAAAAAAA+P8AAADA//8DAAA0GAAAAAAAAAAAAID/HwAAAPj/HwAAgMMBAAAAAAAAAAAA/P8BAACA/38AAAAwHgAAAAAAAAAAAMD//wAAAPj/BwAAAOMEDQAAAAAAAAAA/v9/AAAA/z8AAABgCPBDAAAAAAAAAOD//w8AAPD/AQAAAAgA+AkAAAAAAAAA/P//AQAA/j8AAAAABoALAgAAAAAAAID//w8AAOD/AwAAAAAAAAEAAAAAAAAA+P9/AAAA/j8AAAAAABACAAAAAAAAAAD//wcAAPD/QwAAAACgIwAAAAAAAAAA4P9/AAAA/z8GAAAAAH8GAAAAAAAAAAD4/wMAAPD/cAAAAAD4fwAAAAAAAAAAgP8/AAAA/wcDAAAAwP8PAAAAAAAAAAD4/wEAAOD/MAAAAID//wEAAAAAAAAAgP8HAAAA/g8DAAAA+P8/AAAAAAAAAAD4PwAAAOA/AAAAAID//wcAAAAAAAAAwP8DAAAA/AMAAAAA+P9/AAAAAAAAAAD8HwAAAIAfAAAAAAD//wcAAAAAAAAAwP8AAAAA+AEAAAAA8PM/AAAAAAAAAAD8BwAAAIABAAAAAAAD+AMAAAAAAAAAwB8AAAAAAAAAAAAAAAAfAAAAAAAAAAD+AQAAAAAAAAAAAAAAsABgAAAAAAAA4AcAAAAAAAAAAAAAAAAAAAIAAAAAAAA+AAAAAAAAAAAAAAAAgAAQAAAAAAAA4AEAAAAAAAAAAAAAAAAAwAAAAAAAAAAOAAAAAAAAAAAAAAAAAAAGAAAAAAAA8AEAAAAAAAAAAAAAAAAAAAAAAAAAAAAPAAAAAAAAAAAAAAAAAAAAAAAAAAAA8BgAAAAAAAAAAAAAAAAAAAAAAAAAAAAOAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' };

  var cv = document.createElement('canvas');
  cv.id = 'fxbg'; cv.setAttribute('aria-hidden', 'true');
  cv.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:-2;pointer-events:none;display:block';
  var hv = document.createElement('canvas');               // 地図の層。ページと一緒に動く（スクロールで遅れない）
  hv.id = 'fxhero-cv'; hv.setAttribute('aria-hidden', 'true');
  var bctx = cv.getContext('2d'), hctx = hv.getContext('2d'), ctx = bctx;
  var PX = 14, PY = 22;                                      // 光がにじむ分の余白
  var W = 0, H = 0, DPR = 1, HD = 1, waveInk = null, hero = null, HM = null, mapLayer = null, landPts = [];
  var reduce = !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);

  var bits = (function(){ var s = atob(LAND.b64), a = new Uint8Array(s.length); for (var i = 0; i < s.length; i++) a[i] = s.charCodeAt(i); return a; })();
  function isLand(c, r){ var i = r * LAND.w + c; return (bits[i >> 3] >> (i & 7)) & 1; }
  function rnd(seed){ var x = Math.sin(seed * 127.1) * 43758.5453; return x - Math.floor(x); }

  // 通貨の拠点（欧州の2つは重ならないよう少しずらす）。円の4通貨ペアの線を太く
  var NODES = [
    { k:'USD', s:'$',  lon:-74, lat:41 },
    { k:'GBP', s:'£',  lon:-12, lat:58 },
    { k:'EUR', s:'€',  lon:16,  lat:44 },
    { k:'JPY', s:'¥',  lon:140, lat:36 },
    { k:'AUD', s:'A$', lon:148, lat:-30 }
  ];
  var EDGES = [[3,0,1],[3,2,1],[3,1,1],[3,4,1],[0,2,0],[0,1,0],[1,2,0],[0,4,0]];
  var CENTER_LON = 36;

  // ── 配置（画面サイズが変わった時だけ） ──
  function layout(){
    DPR = Math.min(window.devicePixelRatio || 1, 1.5);     // 全画面の淡い層は1.5倍で十分
    HD = Math.min(window.devicePixelRatio || 1, 3);        // 地図の層は画面そのままの細かさ
    W = window.innerWidth; H = window.innerHeight;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    waveInk = null;
    hero = document.querySelector('.fxhero');
    landPts = []; mapLayer = null; HM = null;
    if (!hero) return;
    if (hv.parentNode !== hero) hero.appendChild(hv);
    var hw = hero.clientWidth || W, hh = hero.clientHeight || 160;
    if (HD > 2 && hw * hh > 200000) HD = 2;                 // 大きなタブレットでは抑える
    hv.width = Math.round((hw + PX * 2) * HD); hv.height = Math.round((hh + PY * 2) * HD);
    hv.style.cssText = 'position:absolute;left:' + -PX + 'px;top:' + -PY + 'px;width:' + (hw + PX * 2) + 'px;height:' + (hh + PY * 2) + 'px;z-index:-1;pointer-events:none;display:block';
    var cell = Math.min((hh * 0.98) / LAND.h, (hw * 1.25) / LAND.w), mw = cell * LAND.w, mh = cell * LAND.h;
    HM = { hw:hw, hh:hh, cell:cell, mw:mw, mh:mh, top:(hh - mh) / 2 };
    mapLayer = document.createElement('canvas');
    mapLayer.width = hv.width; mapLayer.height = hv.height;
    var g = mapLayer.getContext('2d'); g.scale(HD, HD); g.translate(PX, PY);
    // 細かい画面では粒を2倍の密度にし、海岸線は4点の補間でなめらかにする
    var sub = cell * HD >= 5.5 ? 2 : 1, hubs = NODES.map(function(n){ return proj(n.lon, n.lat); });
    var rad = sub > 1 ? cell * 0.18 : Math.max(0.65, cell * 0.27);
    for (var r = 0; r < LAND.h * sub; r++) for (var c = 0; c < LAND.w * sub; c++) {
      var cf = (c + 0.5) / sub - 0.5, rf = (r + 0.5) / sub - 0.5;
      if (sub > 1 ? landAt(cf, rf) < 0.5 : !isLand(c, r)) continue;
      var p = proj(-180 + LAND.step / 2 + cf * LAND.step, LAND.lat0 - rf * LAND.step);
      if (p.x < -2 || p.x > hw + 2) continue;
      // 通貨の拠点に近い粒ほど明るい
      var near = 0; for (var q = 0; q < hubs.length; q++) near = Math.max(near, 1 - Math.hypot(p.x - hubs[q].x, p.y - hubs[q].y) / (hh * 0.42));
      var al = 0.26 + 0.34 * Math.pow(rnd(r * 977 + c), 1.6) + 0.4 * near * near;
      g.fillStyle = 'rgba(' + Math.round(84 + 60 * near) + ',' + Math.round(196 + 36 * near) + ',255,' + al.toFixed(3) + ')';
      g.beginPath(); g.arc(p.x, p.y, rad, 0, 6.283); g.fill();
      if (sub === 1 || !((r | c) & 1)) landPts.push(p);
    }
  }
  function landAt(c, r){
    var c0 = Math.floor(c), r0 = Math.floor(r), u = c - c0, v = r - r0;
    var L = function(x, y){ return y < 0 || y >= LAND.h ? 0 : isLand((x + LAND.w) % LAND.w, y); };
    return (L(c0, r0) * (1 - u) + L(c0 + 1, r0) * u) * (1 - v) + (L(c0, r0 + 1) * (1 - u) + L(c0 + 1, r0 + 1) * u) * v;
  }
  function proj(lon, lat){
    var d = lon - CENTER_LON; if (d < -180) d += 360; if (d > 180) d -= 360;
    return { x: HM.hw / 2 + d / 360 * HM.mw, y: HM.top + (LAND.lat0 - lat) / LAND.step * HM.cell };
  }

  // ── ローソク足（乱歩。新しい足が右から入り、古い足は奥へ遠ざかる） ──
  var candles = [], lastPx = 100, NC = 30, seedT = 0;
  function newCandle(){
    var o = lastPx, c = o + (rnd(seedT * 3.1 + 1) - 0.47) * 1.6;
    var hi = Math.max(o, c) + rnd(seedT * 5.7) * 0.8, lo = Math.min(o, c) - rnd(seedT * 9.3) * 0.8;
    seedT++; lastPx = c; return { o:o, c:c, h:hi, l:lo };
  }
  for (var i0 = 0; i0 < NC; i0++) candles.push(newCandle());

  function drawCandles(box, live, t){
    var src = box.n ? candles.slice(-box.n) : candles, n = src.length, lo = Infinity, hi = -Infinity;
    for (var i = 0; i < n; i++){ lo = Math.min(lo, src[i].l); hi = Math.max(hi, src[i].h); }
    var span = Math.max(hi - lo, 1), ma = [];
    ctx.save(); ctx.lineCap = 'round';
    for (var i = 0; i < n; i++){
      var u = Math.max(0, (i + 1 - live) / n);          // 0=奥（古い）→1=手前（新しい）
      var e = Math.pow(u, 1.5), s = 0.4 + 0.6 * u, a = (0.08 + 0.6 * u) * box.alpha;
      var x = box.x0 + (box.x1 - box.x0) * e, yOff = (1 - u) * -box.rise;
      var k = src[i];
      var Y = function(v){ return box.yc + yOff + ((lo + hi) / 2 - v) / span * box.h * s; };
      var up = k.c >= k.o, col = up ? '56,214,245' : '70,120,255';
      var bw = Math.max(1.6, ((box.x1 - box.x0) / n) * 0.55 * s * (0.4 + e));
      var yo = Y(k.o), yk = Y(k.c), top = Math.min(yo, yk), bh = Math.max(1.4, Math.abs(yo - yk));
      // 光は、作っておいた光の玉をローソク足の形に伸ばして貼る（四角い影にならない）
      var gx = bw * 1.5 + 5 * s, gy = bh * 0.5 + 9 * s;
      ctx.globalAlpha = Math.min(1, a * 0.5); ctx.drawImage(up ? HALO : HALOB, x - gx, top + bh / 2 - gy, gx * 2, gy * 2); ctx.globalAlpha = 1;
      ctx.strokeStyle = 'rgba(' + col + ',' + a.toFixed(3) + ')'; ctx.lineWidth = Math.max(0.8, 1.2 * s);
      ctx.beginPath(); ctx.moveTo(x, Y(k.h)); ctx.lineTo(x, Y(k.l)); ctx.stroke();
      var bg = ctx.createLinearGradient(0, top, 0, top + bh);
      bg.addColorStop(0, 'rgba(' + (up ? '150,240,255' : '128,166,255') + ',' + (a * (up ? 0.85 : 1)).toFixed(3) + ')');
      bg.addColorStop(1, 'rgba(' + (up ? '24,140,200' : '44,74,214') + ',' + (a * (up ? 0.55 : 0.9)).toFixed(3) + ')');
      ctx.fillStyle = bg; box4(x - bw / 2, top, bw, bh, Math.min(2.2, bw * 0.22, bh / 2)); ctx.fill();
      ctx.strokeStyle = 'rgba(' + (up ? '170,244,255' : '150,182,255') + ',' + (a * 0.8).toFixed(3) + ')'; ctx.lineWidth = 0.7; ctx.stroke();
      var sm = 0, m = 0; for (var j = Math.max(0, i - 4); j <= i; j++){ sm += src[j].c; m++; }
      ma.push([x, Y(sm / m), u]);
    }
    // 移動平均はひと続きのなめらかな曲線で
    var mg = function(rgb, k){ var g = ctx.createLinearGradient(box.x0, 0, box.x1, 0);
      g.addColorStop(0, 'rgba(' + rgb + ',0)'); g.addColorStop(1, 'rgba(' + rgb + ',' + (k * box.alpha).toFixed(3) + ')'); return g; };
    ctx.lineJoin = 'round'; ctx.beginPath(); ctx.moveTo(ma[0][0], ma[0][1]);
    for (var i = 1; i < ma.length - 1; i++) ctx.quadraticCurveTo(ma[i][0], ma[i][1], (ma[i][0] + ma[i + 1][0]) / 2, (ma[i][1] + ma[i + 1][1]) / 2);
    ctx.lineTo(ma[ma.length - 1][0], ma[ma.length - 1][1]);
    ctx.lineWidth = 6; ctx.strokeStyle = mg('56,214,245', 0.13); ctx.stroke();
    ctx.lineWidth = 1.4; ctx.strokeStyle = mg('190,246,255', 0.72); ctx.stroke();
    var last = ma[ma.length - 1];
    glowDot(last[0], last[1], 2.4 + Math.sin(t * 4) * 0.6, 0.95 * box.alpha);
    if (box.line){
      var gl = ctx.createLinearGradient(box.x0, 0, box.x1, 0);
      gl.addColorStop(0, 'rgba(56,214,245,0)'); gl.addColorStop(1, 'rgba(56,214,245,' + (0.4 * box.alpha).toFixed(3) + ')');
      ctx.strokeStyle = gl; ctx.setLineDash([3, 5]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(box.x0, last[1]); ctx.lineTo(box.x1 + 6, last[1]); ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.restore();
  }

  // 光る点（ぼかし影は重いので、あらかじめ作った光の玉を貼る）
  function sprite(stops){ var c = document.createElement('canvas'), n = 128; c.width = c.height = n; var g = c.getContext('2d');
    var r = g.createRadialGradient(n / 2, n / 2, 0, n / 2, n / 2, n / 2); stops.forEach(function(x){ r.addColorStop(x[0], 'rgba(' + x[1] + ')'); });
    g.fillStyle = r; g.fillRect(0, 0, n, n); return c; }
  var GLOW = sprite([[0, '220,252,255,1'], [0.16, '150,236,255,.9'], [0.4, '56,214,245,.28'], [0.7, '56,214,245,.07'], [1, '56,214,245,0']]);
  var HALO = sprite([[0, '56,214,245,.6'], [0.5, '56,214,245,.22'], [1, '56,214,245,0']]);
  var HALOB = sprite([[0, '80,120,255,.7'], [0.5, '70,110,255,.26'], [1, '70,110,255,0']]);
  function box4(x, y, w, h, r){ ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath(); }
  function glowDot(x, y, rad, a){ var s = rad * 5; ctx.globalAlpha = a; ctx.drawImage(GLOW, x - s, y - s, s * 2, s * 2); ctx.globalAlpha = 1; }

  // ── 3Dの波形メッシュ（画面下・固定） ──
  function drawWaves(t){
    var hz = H * 0.72, cols = 40, rows = 16, f = Math.min(H, 900) * 0.42, camH = 1.25, pts = [];
    for (var r = 0; r < rows; r++){
      var z = 1 + r * 0.55, row = [];
      for (var c = 0; c <= cols; c++){
        var X = (c / cols - 0.5) * 9 * Math.max(1, W / 700);
        var yv = Math.sin(X * 0.9 + t * 0.9 + z * 0.6) * 0.22 + Math.sin(X * 0.35 - t * 0.6 + z * 1.1) * 0.3;
        row.push([W / 2 + X / z * f * 0.62, hz + (camH - yv) / z * f * 0.55]);
      }
      pts.push(row);
    }
    if (!waveInk){                                           // 左右の端へ向けて消える線の色（大きさが変わった時だけ作る）
      var ink = function(rgb, k){ var g = ctx.createLinearGradient(0, 0, W, 0);
        g.addColorStop(0, 'rgba(' + rgb + ',' + (k * 0.25).toFixed(3) + ')'); g.addColorStop(0.5, 'rgba(' + rgb + ',' + k.toFixed(3) + ')');
        g.addColorStop(1, 'rgba(' + rgb + ',' + (k * 0.25).toFixed(3) + ')'); return g; };
      waveInk = []; for (var r = 0; r < rows; r++) waveInk.push(ink(r % 3 ? '56,150,255' : '56,214,245', 0.07 + 0.5 * Math.pow(1 - r / rows, 1.2)));
    }
    ctx.save(); ctx.lineWidth = 1; ctx.lineJoin = 'round';
    for (var r = rows - 1; r >= 0; r--){
      ctx.strokeStyle = waveInk[r];
      ctx.beginPath();
      for (var c = 0; c <= cols; c++){ var p = pts[r][c]; c ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]); }
      ctx.stroke();
    }
    ctx.strokeStyle = 'rgba(56,160,255,.08)';
    for (var c = 0; c <= cols; c += 2){
      ctx.beginPath();
      for (var r = 0; r < rows; r++){ var p = pts[r][c]; r ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]); }
      ctx.stroke();
    }
    [[7, 'rgba(56,214,245,.07)'], [3, 'rgba(56,214,245,.16)'], [1.4, 'rgba(140,234,255,.55)']].forEach(function(st){
      ctx.strokeStyle = st[1]; ctx.lineWidth = st[0];
      ctx.beginPath(); for (var c = 0; c <= cols; c++){ var p = pts[0][c]; c ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]); } ctx.stroke();
    });
    ctx.restore();
  }

  // ── 通貨ネットワーク ──
  function arcPt(a, b, lift, u){
    var cx = (a.x + b.x) / 2, cy = (a.y + b.y) / 2 - lift, v = 1 - u;
    return { x: v * v * a.x + 2 * v * u * cx + u * u * b.x, y: v * v * a.y + 2 * v * u * cy + u * u * b.y };
  }
  function drawNetwork(t){
    var P = NODES.map(function(n){ return proj(n.lon, n.lat); });
    var R = Math.max(9, Math.min(15, HM.hh * 0.07));
    ctx.save();
    EDGES.forEach(function(e, idx){
      var a = P[e[0]], b = P[e[1]], d = Math.hypot(b.x - a.x, b.y - a.y), lift = d * 0.3, major = e[2];
      ctx.strokeStyle = major ? 'rgba(56,214,245,.42)' : 'rgba(90,150,255,.22)'; ctx.lineWidth = major ? 1.2 : 0.8;
      ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.quadraticCurveTo((a.x + b.x) / 2, (a.y + b.y) / 2 - lift, b.x, b.y); ctx.stroke();
      var sp = major ? 0.17 : 0.1, u = (t * sp + idx * 0.37) % 2; if (u > 1) u = 2 - u;
      for (var k = 6; k >= 0; k--){
        var p = arcPt(a, b, lift, Math.max(0, Math.min(1, u - k * 0.012)));
        if (k) { ctx.fillStyle = 'rgba(200,250,255,' + ((major ? 0.8 : 0.5) * (1 - k / 7)).toFixed(3) + ')';
                 ctx.beginPath(); ctx.arc(p.x, p.y, (major ? 2 : 1.4) * (1 - k / 9), 0, 6.283); ctx.fill(); }
        else glowDot(p.x, p.y, major ? 2.1 : 1.5, major ? 1 : 0.65);
      }
    });
    NODES.forEach(function(n, i){
      var p = P[i], pulse = (t * 0.45 + i * 0.21) % 1, jp = n.k === 'JPY';
      ctx.strokeStyle = 'rgba(56,214,245,' + (0.55 * (1 - pulse)).toFixed(3) + ')'; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(p.x, p.y, R + pulse * R * 1.5, 0, 6.283); ctx.stroke();
      ctx.globalAlpha = jp ? 0.55 : 0.38; ctx.drawImage(GLOW, p.x - R * 2.6, p.y - R * 2.6, R * 5.2, R * 5.2); ctx.globalAlpha = 1;
      var ng = ctx.createRadialGradient(p.x - R * 0.3, p.y - R * 0.5, R * 0.1, p.x, p.y, R);      // ガラスの玉
      ng.addColorStop(0, 'rgba(38,86,130,.96)'); ng.addColorStop(0.55, 'rgba(9,24,46,.96)'); ng.addColorStop(1, 'rgba(4,11,24,.98)');
      ctx.fillStyle = ng; ctx.strokeStyle = jp ? 'rgba(170,244,255,1)' : 'rgba(56,214,245,.8)';
      ctx.lineWidth = jp ? 1.7 : 1.1;
      ctx.beginPath(); ctx.arc(p.x, p.y, R, 0, 6.283); ctx.fill(); ctx.stroke();
      ctx.strokeStyle = 'rgba(235,253,255,.5)'; ctx.lineWidth = 0.7;
      ctx.beginPath(); ctx.arc(p.x, p.y, R - 1.8, 3.6, 5.8); ctx.stroke();
      ctx.fillStyle = 'rgba(226,252,255,1)'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.font = '600 ' + Math.round(R * (n.s.length > 1 ? 0.78 : 1.05)) + 'px "IBM Plex Mono",ui-monospace,monospace';
      ctx.fillText(n.s, p.x, p.y + 0.5);
      ctx.font = '600 ' + Math.max(8, Math.round(R * 0.62)) + 'px "IBM Plex Mono",ui-monospace,monospace';
      // 豪ドルへの線と重ならないよう、円の名前だけ上に置く。暗い縁で地図の粒から浮かせる
      var ly = jp ? p.y - R - 8 : p.y + R + 8;
      ctx.strokeStyle = 'rgba(5,9,19,.85)'; ctx.lineWidth = 3; ctx.lineJoin = 'round'; ctx.strokeText(n.k, p.x, ly);
      ctx.fillStyle = jp ? 'rgba(214,248,255,.95)' : 'rgba(164,226,255,.88)'; ctx.fillText(n.k, p.x, ly);
    });
    ctx.restore();
  }

  function drawHero(t, live){
    if (!hero || !HM) return;
    ctx = hctx; ctx.setTransform(HD, 0, 0, HD, 0, 0);
    ctx.clearRect(0, 0, HM.hw + PX * 2, HM.hh + PY * 2);
    ctx.save(); ctx.translate(PX, PY);
    ctx.drawImage(mapLayer, -PX, -PY, mapLayer.width / HD, mapLayer.height / HD);
    if (landPts.length){
      ctx.fillStyle = 'rgba(180,245,255,.95)';
      for (var i = 0; i < 30; i++){
        var ph = t * 0.7 + i * 0.137, p = landPts[Math.floor(rnd(i * 31.7 + Math.floor(ph)) * landPts.length)];
        ctx.globalAlpha = Math.sin((ph % 1) * Math.PI) * 0.95;
        ctx.beginPath(); ctx.arc(p.x, p.y, HM.cell * 0.36, 0, 6.283); ctx.fill();
      }
      ctx.globalAlpha = 1;
      // 光の帯が地図の上を横切る（点だけが明るくなる）
      var sx = ((t * 0.07) % 1.4 - 0.2) * HM.hw;
      var bw = 60, n = 5;                                    // 中心ほど明るい帯
      ctx.save(); ctx.globalCompositeOperation = 'lighter';
      for (var i = 0; i < n; i++){
        var half = bw / 2 * (1 - i / n), xa = Math.max(-PX, sx - half), sw = Math.min(HM.hw + PX, sx + half) - xa;
        if (sw <= 0) continue;
        ctx.globalAlpha = 0.16;
        ctx.drawImage(mapLayer, (xa + PX) * HD, 0, sw * HD, mapLayer.height, xa, -PY, sw, mapLayer.height / HD);
      }
      ctx.restore();
    }
    drawNetwork(t);
    // 地図の下側に、奥へ遠ざかる発光ローソク足
    var ax = proj(148, -30).x - Math.max(9, Math.min(15, HM.hh * 0.07)) - 13;      // 豪ドルの玉に重ならない所まで
    drawCandles({ n: 20, x0: HM.hw * 0.06, x1: Math.min(HM.hw * 0.86, ax), yc: HM.hh * 0.74, h: HM.hh * 0.5, rise: HM.hh * 0.16, alpha: 0.95, line: true }, live, t);
    ctx.restore();
  }

  function frame(t, live){
    ctx = bctx; ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
    ctx.clearRect(0, 0, W, H);
    // 奥の淡いローソク足（画面中ほど・固定）と、下の波形
    drawCandles({ x0: W * 0.03, x1: W * 0.97, yc: H * 0.5, h: Math.min(H * 0.2, 200), rise: H * 0.05, alpha: 0.2, line: false }, live, t);
    drawWaves(t);
    drawHero(t, live);
  }

  var live = 0, last = 0, start = 0, running = false, STEP_SEC = 1.8;
  // 45秒さわらなければ、ゆっくり（8コマ/秒）にして電池を節約。さわればすぐ戻る
  var lastInput = performance.now(), IDLE_MS = 20000;
  ['pointerdown', 'scroll', 'keydown', 'touchstart', 'wheel'].forEach(function(ev){
    window.addEventListener(ev, function(){ lastInput = performance.now(); }, { passive: true });
  });
  function now(){ return (performance.now() - start) / 1000; }
  function loop(ts){
    if (!running) return;
    requestAnimationFrame(loop);
    if (ts - last < (ts - lastInput > IDLE_MS ? 166 : 41)) return;   // 通常24fps、放置中は6fps
    var dt = Math.min(0.1, (ts - last) / 1000); last = ts;
    live += dt / STEP_SEC;
    if (live >= 1){ live -= 1; candles.shift(); candles.push(newCandle()); }
    frame((ts - start) / 1000, live);
  }
  // 世界地図（ヒーロー）が画面に見えている間だけ動かす。下のカードを見ている間は止めた絵のまま（スマホの電池と反応のため）
  var heroVisible = true;
  function play(){ if (running || reduce || !heroVisible || document.hidden) return; running = true; last = performance.now(); requestAnimationFrame(loop); }
  function stop(){ running = false; }

  // 暗い背景の色の段差（しま模様）を消す、ごく淡い粒。1回だけ作って CSS に渡す
  function grain(){
    try { var c = document.createElement('canvas'), n = 192; c.width = c.height = n; var g = c.getContext('2d'), d = g.createImageData(n, n);
      for (var i = 0; i < d.data.length; i += 4){ var v = Math.random() * 255; d.data[i] = v * 0.8; d.data[i + 1] = v * 0.95; d.data[i + 2] = v; d.data[i + 3] = 5; }
      g.putImageData(d, 0, 0); document.documentElement.style.setProperty('--grain', 'url(' + c.toDataURL() + ')'); } catch (e) {}
  }

  function init(){
    grain();
    document.body.appendChild(cv);
    layout(); start = performance.now();
    frame(reduce ? 6 : 0, 0);
    play();
    var rz = 0;
    window.addEventListener('resize', function(){ clearTimeout(rz); rz = setTimeout(function(){ layout(); frame(now(), live); }, 150); });
    // 動きを減らす設定の時は、スクロールに合わせて描き直すだけ
    if (reduce) window.addEventListener('scroll', function(){ frame(6, 0); }, { passive: true });
    document.addEventListener('visibilitychange', function(){ document.hidden ? stop() : play(); });
    if (hero && 'IntersectionObserver' in window){
      new IntersectionObserver(function(es){
        heroVisible = es[0].isIntersecting;
        if (heroVisible) play(); else { stop(); frame(now(), live); }     
      }).observe(hero);
    }
    // 文字の読み込み後に通貨記号を描き直す
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(function(){ frame(now(), live); });
  }
  if (document.body) init(); else document.addEventListener('DOMContentLoaded', init);
})();
