/* FX Navi 背景アニメーション（見た目だけ。判定・計算・通知には触れない）
   ・ページ上部の <div class="fxhero"> の位置に、光の粒の世界地図と、主要通貨（$ € £ ¥ A$）をつなぐネットワーク、
     奥へ遠ざかる発光ローソク足を描く（ページと一緒にスクロールする）
   ・画面全体の奥には、3Dの波形メッシュと淡いローソク足（固定）
   軽さのため：30fps上限、画面が隠れている間は停止、「動きを減らす」設定なら止まった絵だけ描く。 */
(function(){
  'use strict';
  if (window.__FXBG) return; window.__FXBG = true;
  // 陸地のビットマップ（2度刻み、経度-180〜180 × 緯度84〜-58。Natural Earth 110m から作成）
  var LAND = { w:180, h:72, lat0:84, step:2,
    b64:'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP4/9/8FAAAAAAAAAAAAAAAAAAAAAAC8f////wEA/AAAAAAPAAAAAAAAAABAKHj+//8PAGACAAAAAAAAAAAAAAAAIJsZAPD//wAAAAAABwD6B4ABAAAAAAAPgAAA/P8PAAAAAAYA/h8AAAAAAAAAuD/jH8D/PwAAAAAwsPv//wMfAADgf1D4z7gP+P8HAAAfAAD7/////z8I/v//////////////A8AGAAAAAAAAABD+/////////////w+AAwAAAAAAAAAAAPz///+fwgE/gAOA7+///////////wf4////f4AD4AEAAH7+/////////38/AP/4//8HeAIAAADgJ/7///////9/GACAAfj//4B/AAAACDD8////////D2AAAAQA//8/8A8AAIBA4f///////38ABwAAAOj//9//AQAAJvz/////////DzAAAAAA/P//+T8AAKD3//////////8DAQAAAED///8fAgAAwP//////////LwAAAAAA4P////EAAAD///////////8AAAAAAAD///+/AAAA4P8fPv7/////BwAAAAAA8P//fwIAAAC+/MD7/////z8GAAAAAAD///8HAAAA/jSPOP////9/EAAAAAAA8P//HwAAAOBDkP/n////vwMBAAAAAAD+//8AAAAAPDD6f/7///8xAAAAAAAA4P//DwAAAAB8APD/////P8YAAAAAAAD4/38AAAAA/AcA//////+DAQAAAAAAAP//AwAAAOD/M/j/////fwgAAAAAAADQ/xkAAAAA/v//v/////8HAAAAAAAAAP4DAgAAAPD///fz////fwAAAAAAAACAHyAAAACA//9/f/j///8DAAAAAAAAAPABAAAAAPz//+9/8P//XwAAAAAAAAAAHkAAAADA/////A/+938AAAAAAAAAAOAjGAAAAPz//99/wB9/AAAAAAAAAAAA+IMQAADA////+QP44AcEAAAAAAAAAAA6AAAAAPz//78PgAP6QAAAAAAAAAAAAA8AAADA////NwA4gB8MAAAAAAAAAACAAAAAAPz///8IAAPoAQEAAAAAAAAAAAh/AACA////fwAwgAQKAAAAAAAAAAAA+g8AAPj///8HAAQIgAEAAAAAAAAAAID/BQAAfv//PwAAAAERAAAAAAAAAAAA+P8AAADA//8DAAA0GAAAAAAAAAAAAID/HwAAAPj/HwAAgMMBAAAAAAAAAAAA/P8BAACA/38AAAAwHgAAAAAAAAAAAMD//wAAAPj/BwAAAOMEDQAAAAAAAAAA/v9/AAAA/z8AAABgCPBDAAAAAAAAAOD//w8AAPD/AQAAAAgA+AkAAAAAAAAA/P//AQAA/j8AAAAABoALAgAAAAAAAID//w8AAOD/AwAAAAAAAAEAAAAAAAAA+P9/AAAA/j8AAAAAABACAAAAAAAAAAD//wcAAPD/QwAAAACgIwAAAAAAAAAA4P9/AAAA/z8GAAAAAH8GAAAAAAAAAAD4/wMAAPD/cAAAAAD4fwAAAAAAAAAAgP8/AAAA/wcDAAAAwP8PAAAAAAAAAAD4/wEAAOD/MAAAAID//wEAAAAAAAAAgP8HAAAA/g8DAAAA+P8/AAAAAAAAAAD4PwAAAOA/AAAAAID//wcAAAAAAAAAwP8DAAAA/AMAAAAA+P9/AAAAAAAAAAD8HwAAAIAfAAAAAAD//wcAAAAAAAAAwP8AAAAA+AEAAAAA8PM/AAAAAAAAAAD8BwAAAIABAAAAAAAD+AMAAAAAAAAAwB8AAAAAAAAAAAAAAAAfAAAAAAAAAAD+AQAAAAAAAAAAAAAAsABgAAAAAAAA4AcAAAAAAAAAAAAAAAAAAAIAAAAAAAA+AAAAAAAAAAAAAAAAgAAQAAAAAAAA4AEAAAAAAAAAAAAAAAAAwAAAAAAAAAAOAAAAAAAAAAAAAAAAAAAGAAAAAAAA8AEAAAAAAAAAAAAAAAAAAAAAAAAAAAAPAAAAAAAAAAAAAAAAAAAAAAAAAAAA8BgAAAAAAAAAAAAAAAAAAAAAAAAAAAAOAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' };

  var cv = document.createElement('canvas');
  cv.id = 'fxbg'; cv.setAttribute('aria-hidden', 'true');
  cv.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:-1;pointer-events:none;display:block';
  var ctx = cv.getContext('2d');
  var W = 0, H = 0, DPR = 1, hero = null, HM = null, mapLayer = null, landPts = [];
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
    DPR = Math.min(window.devicePixelRatio || 1, 1.5);     // 光と粒の絵なので1.5倍で十分。3倍の画面で描くと4倍重い
    W = window.innerWidth; H = window.innerHeight;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    hero = document.querySelector('.fxhero');
    landPts = []; mapLayer = null; HM = null;
    if (!hero) return;
    var hw = hero.clientWidth || W, hh = hero.clientHeight || 160;
    var cell = Math.min((hh * 0.98) / LAND.h, (hw * 1.25) / LAND.w), mw = cell * LAND.w, mh = cell * LAND.h;
    HM = { hw:hw, hh:hh, cell:cell, mw:mw, mh:mh, top:(hh - mh) / 2 };
    mapLayer = document.createElement('canvas');
    mapLayer.width = Math.ceil((hw + 40) * DPR); mapLayer.height = Math.ceil((hh + 40) * DPR);
    var g = mapLayer.getContext('2d'); g.scale(DPR, DPR); g.translate(20, 20);
    for (var r = 0; r < LAND.h; r++) for (var c = 0; c < LAND.w; c++) {
      if (!isLand(c, r)) continue;
      var p = proj(-180 + LAND.step / 2 + c * LAND.step, LAND.lat0 - r * LAND.step);
      if (p.x < -2 || p.x > hw + 2) continue;
      var a = 0.22 + 0.3 * rnd(r * 977 + c);
      g.fillStyle = 'rgba(90,205,255,' + a.toFixed(3) + ')';
      g.beginPath(); g.arc(p.x, p.y, Math.max(0.65, cell * 0.27), 0, 6.283); g.fill();
      landPts.push(p);
    }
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
      ctx.strokeStyle = 'rgba(' + col + ',' + (a * 0.22).toFixed(3) + ')'; ctx.lineWidth = Math.max(3, 4 * s);
      ctx.beginPath(); ctx.moveTo(x, Y(k.h)); ctx.lineTo(x, Y(k.l)); ctx.stroke();
      ctx.strokeStyle = 'rgba(' + col + ',' + a.toFixed(3) + ')'; ctx.lineWidth = Math.max(0.8, 1.2 * s);
      ctx.beginPath(); ctx.moveTo(x, Y(k.h)); ctx.lineTo(x, Y(k.l)); ctx.stroke();
      var yo = Y(k.o), yk = Y(k.c), top = Math.min(yo, yk), bh = Math.max(1.4, Math.abs(yo - yk));
      var gw = 3 * s;
      ctx.fillStyle = 'rgba(' + col + ',' + (a * 0.16).toFixed(3) + ')';
      ctx.fillRect(x - bw / 2 - gw, top - gw, bw + gw * 2, bh + gw * 2);
      ctx.fillStyle = 'rgba(' + col + ',' + (a * (up ? 0.5 : 0.9)).toFixed(3) + ')';
      ctx.fillRect(x - bw / 2, top, bw, bh);
      if (up) ctx.strokeRect(x - bw / 2, top, bw, bh);
      var sm = 0, m = 0; for (var j = Math.max(0, i - 4); j <= i; j++){ sm += src[j].c; m++; }
      ma.push([x, Y(sm / m), u]);
    }
    for (var pass = 0; pass < 2; pass++){
      ctx.lineWidth = pass ? 1.3 : 5;
      for (var i = 1; i < ma.length; i++){
        ctx.strokeStyle = 'rgba(' + (pass ? '170,242,255,' : '56,214,245,') + ((0.04 + 0.5 * ma[i][2]) * box.alpha * (pass ? 1 : 0.22)).toFixed(3) + ')';
        ctx.beginPath(); ctx.moveTo(ma[i - 1][0], ma[i - 1][1]); ctx.lineTo(ma[i][0], ma[i][1]); ctx.stroke();
      }
    }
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
  var GLOW = (function(){ var c = document.createElement('canvas'), n = 64; c.width = c.height = n; var g = c.getContext('2d');
    var r = g.createRadialGradient(n / 2, n / 2, 0, n / 2, n / 2, n / 2);
    r.addColorStop(0, 'rgba(220,252,255,1)'); r.addColorStop(0.18, 'rgba(150,236,255,.9)'); r.addColorStop(0.45, 'rgba(56,214,245,.28)'); r.addColorStop(1, 'rgba(56,214,245,0)');
    g.fillStyle = r; g.fillRect(0, 0, n, n); return c; })();
  function glowDot(x, y, rad, a){ var s = rad * 5; ctx.globalAlpha = a; ctx.drawImage(GLOW, x - s, y - s, s * 2, s * 2); ctx.globalAlpha = 1; }

  // ── 3Dの波形メッシュ（画面下・固定） ──
  function drawWaves(t){
    var hz = H * 0.72, cols = 30, rows = 16, f = Math.min(H, 900) * 0.42, camH = 1.25, pts = [];
    for (var r = 0; r < rows; r++){
      var z = 1 + r * 0.55, row = [];
      for (var c = 0; c <= cols; c++){
        var X = (c / cols - 0.5) * 9 * Math.max(1, W / 700);
        var yv = Math.sin(X * 0.9 + t * 0.9 + z * 0.6) * 0.22 + Math.sin(X * 0.35 - t * 0.6 + z * 1.1) * 0.3;
        row.push([W / 2 + X / z * f * 0.62, hz + (camH - yv) / z * f * 0.55]);
      }
      pts.push(row);
    }
    ctx.save(); ctx.lineWidth = 1;
    for (var r = rows - 1; r >= 0; r--){
      ctx.strokeStyle = 'rgba(' + (r % 3 ? '56,170,255' : '56,214,245') + ',' + (0.05 + 0.32 * (1 - r / rows)).toFixed(3) + ')';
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
      ctx.fillStyle = 'rgba(5,13,28,.92)'; ctx.strokeStyle = jp ? 'rgba(170,244,255,1)' : 'rgba(56,214,245,.8)';
      ctx.lineWidth = jp ? 1.7 : 1.1;
      ctx.beginPath(); ctx.arc(p.x, p.y, R, 0, 6.283); ctx.fill(); ctx.stroke();
      ctx.fillStyle = 'rgba(215,250,255,.98)'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.font = '600 ' + Math.round(R * (n.s.length > 1 ? 0.78 : 1.05)) + 'px "IBM Plex Mono",ui-monospace,monospace';
      ctx.fillText(n.s, p.x, p.y + 0.5);
      ctx.font = '600 ' + Math.max(8, Math.round(R * 0.62)) + 'px "IBM Plex Mono",ui-monospace,monospace';
      ctx.fillStyle = 'rgba(150,222,255,.75)'; ctx.fillText(n.k, p.x, p.y + R + 8);
    });
    ctx.restore();
  }

  function drawHero(t, live){
    if (!hero || !HM) return;
    var r = hero.getBoundingClientRect();
    if (r.bottom <= 0 || r.top >= H) return;
    ctx.save(); ctx.translate(r.left, r.top);
    ctx.drawImage(mapLayer, -20, -20, mapLayer.width / DPR, mapLayer.height / DPR);
    if (landPts.length){
      ctx.fillStyle = 'rgba(180,245,255,.95)';
      for (var i = 0; i < 30; i++){
        var ph = t * 0.7 + i * 0.137, p = landPts[Math.floor(rnd(i * 31.7 + Math.floor(ph)) * landPts.length)];
        ctx.globalAlpha = Math.sin((ph % 1) * Math.PI) * 0.95;
        ctx.beginPath(); ctx.arc(p.x, p.y, HM.cell * 0.42, 0, 6.283); ctx.fill();
      }
      ctx.globalAlpha = 1;
      // 光の帯が地図の上を横切る（点だけが明るくなる）
      var sx = ((t * 0.07) % 1.4 - 0.2) * HM.hw;
      var bw = 40, sxl = Math.max(-20, sx - bw / 2), sw = Math.min(HM.hw + 20, sx + bw / 2) - sxl;
      if (sw > 0){
        ctx.save(); ctx.globalCompositeOperation = 'lighter'; ctx.globalAlpha = 0.5;
        ctx.drawImage(mapLayer, (sxl + 20) * DPR, 0, sw * DPR, mapLayer.height, sxl, -20, sw, mapLayer.height / DPR);
        ctx.restore();
      }
    }
    drawNetwork(t);
    // 地図の下側に、奥へ遠ざかる発光ローソク足
    drawCandles({ n: 20, x0: HM.hw * 0.06, x1: HM.hw * 0.86, yc: HM.hh * 0.74, h: HM.hh * 0.5, rise: HM.hh * 0.16, alpha: 0.95, line: true }, live, t);
    ctx.restore();
  }

  function frame(t, live){
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
    ctx.clearRect(0, 0, W, H);
    // 奥の淡いローソク足（画面中ほど・固定）と、下の波形
    drawCandles({ x0: W * 0.03, x1: W * 0.97, yc: H * 0.5, h: Math.min(H * 0.2, 200), rise: H * 0.05, alpha: 0.28, line: false }, live, t);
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

  function init(){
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
        if (heroVisible) play(); else { stop(); frame(now(), live); }     // 止める時は、地図を描かない絵を1枚残す
      }).observe(hero);
    }
    // 文字の読み込み後に通貨記号を描き直す
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(function(){ frame(now(), live); });
  }
  if (document.body) init(); else document.addEventListener('DOMContentLoaded', init);
})();
