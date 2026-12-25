/* ペア別シグナルのカードに、直近のローソク足と「建値・利確・損切り・直近の高値/安値」を描く。
   表示だけ。売買の判定・通知・価格の計算には触れない。
   描画: TradingView Lightweight Charts™（Apache License 2.0・https://www.tradingview.com/）。
         図の左下のロゴは出典の表示を兼ねるので消さない。
   足   : liveSignals() が判定のために取った足をそのまま受け取る（通信は増えない・判定と同じ足になる）
   カードは更新のたびに作り直されるが、図の入れ物は使い回して差し込み直す（毎回作るとちらつき、重い）。 */
(function(root){
  'use strict';
  var LIB='https://cdn.jsdelivr.net/npm/lightweight-charts@5.3.0/dist/lightweight-charts.standalone.production.js';
  var SRI='sha384-qGyrXqhWsMe1Lr86L5fJi0yolgjPNWh66KdDZpqJs28GQzwhNfqrIi26VP6NJ0EP';   // 中身がすり替わっていたら読み込まない
  var PIP=0.01, SHOW=60, GAP=15, KEEP=300, JST=9*3600;
  var feeds={}, charts={}, opts={}, pick={}, lib=0, failAt=0;      // lib: 0=まだ 1=読込中 2=使える 3=失敗

  /* どちら向きで線を引くか。合図 → 五十日 → 上位足 → 点数の順。自分で選んだ向きは、合図が変わるまで優先する。 */
  function sideOf(p,o,my){
    var sig=p.signal==='買い'?1:p.signal==='売り'?-1:0;
    if(my&&my.sig===sig) return my.d;
    return sig||o.side||o.lean||((p.score||0)<0?-1:1);
  }
  /* 線を引く価格と、直近高値・安値（形成中の足は除く）との位置関係。 */
  function levels(p,o,rows,d){
    var sig=p.signal==='買い'?1:p.signal==='売り'?-1:0;
    var e=(sig===d&&p.entry_ref!=null)?p.entry_ref:p.bid;
    if(e==null||!o.tp||!o.sl||!rows||rows.length<10) return null;
    var w=rows.slice(-SHOW-1,-1), hi=-Infinity, lo=Infinity;
    w.forEach(function(r){ if(r[0]>hi)hi=r[0]; if(r[1]<lo)lo=r[1]; });
    var tp=e+d*o.tp*PIP, sl=e-d*o.sl*PIP;
    var front=d>0?hi:lo, back=d>0?lo:hi, P=function(v){ return (Math.abs(v)/PIP).toFixed(1)+'pips'; };
    var fn=d>0?'直近高値':'直近安値', bn=d>0?'直近安値':'直近高値', t, s;
    var ahead=(front-e)*d, toTp=(tp-front)*d;                    // 正なら、高値(安値)は建値より先 / 利確はさらにその先
    if(ahead<=0) t={k:'over',x:'建値は'+fn+'をすでに'+P(ahead)+(d>0?'上抜け':'下抜け')+'ています'};
    else if(toTp>0) t={k:'wall',x:'利確の手前（建値から'+P(ahead)+'）に'+fn+'があります'};
    else t={k:'inside',x:'利確は'+fn+'の手前（建値から'+fn+'まで'+P(ahead)+'）'};
    var out=(back-sl)*d;                                          // 正なら、損切りは安値(高値)の外側
    s=out>0?{k:'out',x:'損切りは'+bn+'の外側（'+bn+'の'+P(out)+'先）'}
           :{k:'in',x:'損切りは'+bn+'の内側（'+bn+'はさらに'+P(out)+'先）'};
    var pos=hi>lo?Math.round((e-lo)/(hi-lo)*100):50;
    return {d:d,ref:sig!==d,entry:e,tp:tp,sl:sl,hi:hi,lo:lo,tpNote:t,slNote:s,pos:Math.max(0,Math.min(100,pos))};
  }
  /* 図に渡す形。時刻は日本時間で見せるため9時間ずらす。 */
  function candles(rows){
    var out=[],last=0;
    rows.slice(-KEEP).forEach(function(r){
      var t=Math.floor(r[3]/1000)+JST;
      if(r.length<5||!isFinite(r[4])||!(t>last)) return;
      last=t; out.push({time:t,open:r[4],high:r[0],low:r[1],close:r[2]});
    });
    return out;
  }
  if(typeof module!=='undefined'&&module.exports){ module.exports={levels:levels,sideOf:sideOf,candles:candles}; return; }

  var opened=function(){ try{ return localStorage.getItem('fxnavi_chart')!=='0'; }catch(e){ return true; } };
  var css=function(n,f){ return getComputedStyle(document.documentElement).getPropertyValue(n).trim()||f; };

  function feed(sym,mode,barMin,rows){ feeds[sym]={mode:mode,bar:barMin,rows:rows,n:(feeds[sym]?feeds[sym].n:0)+1}; }

  function html(p,o){
    opts[p.symbol]={p:p,o:o};
    if(!opened()) return '<button class="fxc-tog" onclick="FXC.toggle()">📈 チャートを開く</button>';
    return '<div class="fxc" data-fxc="'+p.symbol+'"><div class="fxc-h"><span class="fxc-t"></span>'
      +'<span class="fxc-b"><button data-d="1" onclick="FXC.side(\''+p.symbol+'\',1)">買いで見る</button>'
      +'<button data-d="-1" onclick="FXC.side(\''+p.symbol+'\',-1)">売りで見る</button>'
      +'<button onclick="FXC.toggle()" aria-label="チャートを閉じる">閉じる</button></span></div>'
      +'<div class="fxc-c"><div class="fxc-w">ローソク足を読み込み中…</div></div><div class="fxc-n"></div></div>';
  }

  function loadLib(){
    if(lib===1||lib===2||(lib===3&&Date.now()-failAt<60000)) return;
    lib=1;
    var s=document.createElement('script'); s.src=LIB; s.integrity=SRI; s.crossOrigin='anonymous'; s.async=true;
    s.onload=function(){ lib=root.LightweightCharts?2:3; failAt=Date.now(); sync(); };
    s.onerror=function(){ lib=3; failAt=Date.now(); s.remove(); sync(); };
    document.head.appendChild(s);
  }

  function make(host){
    var L=root.LightweightCharts, el=document.createElement('div'); el.className='fxc-host'; host.textContent=''; host.appendChild(el);
    var c={el:el,lines:{},key:'',n:0,lv:null};
    c.chart=L.createChart(el,{autoSize:true,width:host.clientWidth,height:host.clientHeight,
      layout:{background:{type:'solid',color:'transparent'},textColor:'#9fb0c8',fontSize:10,fontFamily:"'IBM Plex Mono',monospace",attributionLogo:true},
      grid:{vertLines:{color:'rgba(120,150,190,.07)'},horzLines:{color:'rgba(120,150,190,.07)'}},
      rightPriceScale:{borderVisible:false,scaleMargins:{top:.08,bottom:.08}},
      timeScale:{borderVisible:false,timeVisible:true,secondsVisible:false,rightOffset:GAP},
      crosshair:{mode:0}, localization:{locale:'ja-JP'},
      handleScroll:{vertTouchDrag:false,mouseWheel:false}, handleScale:{mouseWheel:false}});     // 縦になぞった時は、ページの方を動かす
    var up=css('--up','#4ee0a2'), dn=css('--down','#ff7b8c');
    c.s=c.chart.addSeries(L.CandlestickSeries,{upColor:up,downColor:dn,borderVisible:false,wickUpColor:up,wickDownColor:dn,
      priceLineVisible:false,lastValueVisible:false,priceFormat:{type:'price',precision:3,minMove:.001},
      autoscaleInfoProvider:function(base){                       // 線が画面の外に出ないように、5本とも範囲に入れる
        var r=base(), v=c.lv; if(!r||!r.priceRange||!v) return r;
        var a=[v.entry,v.tp,v.sl,v.hi,v.lo];
        r.priceRange={minValue:Math.min.apply(null,a.concat(r.priceRange.minValue)),maxValue:Math.max.apply(null,a.concat(r.priceRange.maxValue))};
        return r; }});
    c.fit=function(){ if(c.len) c.chart.timeScale().setVisibleLogicalRange({from:c.len-SHOW,to:c.len+GAP}); };   // 右の空きは、線の名札が最新の足に重ならないため
    c.chart.timeScale().subscribeSizeChange(function(){ c.fit(); });            // 最初に大きさが決まった時と、画面を回した時
    return c;
  }

  function line(c,k,price,color,title,style,width,axis){
    var o={price:price,color:color,title:title,lineStyle:style,lineWidth:width,axisLabelVisible:axis};
    if(c.lines[k]) c.lines[k].applyOptions(o); else c.lines[k]=c.s.createPriceLine(o);
  }

  function draw(box,sym){
    var f=feeds[sym], q=opts[sym], wait=box.querySelector('.fxc-w'), host=box.querySelector('.fxc-c');
    var MODE=q.o.mode;
    if(!f||f.mode!==MODE||!f.rows.length) return;                 // まだこのスタイルの足が無い
    if(lib!==2){ if(lib===3&&wait) wait.textContent='チャートを読み込めませんでした（価格と判定には影響ありません）'; loadLib(); return; }
    var c=charts[sym]||(charts[sym]=make(host)), d=sideOf(q.p,q.o,pick[sym]);
    if(c.el.parentNode!==host){ host.textContent=''; host.appendChild(c.el); }
    var v=c.lv=levels(q.p,q.o,f.rows,d), data;
    if(c.n!==f.n){ data=candles(f.rows); if(!data.length) return; c.s.setData(data); c.n=f.n; c.last=data[data.length-1]; c.len=data.length; }
    if(c.key!==MODE){ c.key=MODE; c.fit(); }
    var b=c.last, now=Date.now()/1000+JST;                       // 形成中の足は、今の価格で伸び縮みさせる
    if(b&&q.o.open&&q.p.bid!=null&&now>=b.time&&now<b.time+f.bar*60)
      c.s.update({time:b.time,open:b.open,high:Math.max(b.high,q.p.bid),low:Math.min(b.low,q.p.bid),close:q.p.bid});
    if(!v) return;
    line(c,'hi',v.hi,'#7f8ea6','高値',1,1,true);
    line(c,'lo',v.lo,'#7f8ea6','安値',1,1,true);
    line(c,'tp',v.tp,css('--up','#4ee0a2'),'利確',v.ref?2:0,1,true);
    line(c,'sl',v.sl,css('--down','#ff7b8c'),'損切り',v.ref?2:0,1,true);
    line(c,'en',v.entry,css('--gold','#38d6f5'),'建値',v.ref?2:0,2,true);
    c.s.priceScale().applyOptions({autoScale:true});
    var hours=Math.round(SHOW*f.bar/60*10)/10, bar=f.bar<60?f.bar+'分足':(f.bar/60)+'時間足';
    box.querySelector('.fxc-t').textContent=bar+'・直近'+SHOW+'本（'+(hours>=48?'約'+Math.round(hours/24*10)/10+'日':'約'+Math.round(hours*10)/10+'時間')+'）';
    [].forEach.call(box.querySelectorAll('[data-d]'),function(x){ var on=+x.getAttribute('data-d')===d; x.classList.toggle('on',on); x.setAttribute('aria-pressed',on); });
    c.el.setAttribute('role','img');
    c.el.setAttribute('aria-label',sym.replace('_','/')+' '+bar+'のローソク足。建値'+v.entry.toFixed(3)+' 利確'+v.tp.toFixed(3)+' 損切り'+v.sl.toFixed(3));
    box.querySelector('.fxc-n').innerHTML='<div class="fxc-v"><span>建値 <b class="e">'+v.entry.toFixed(3)+'</b></span><span>利確 <b class="up">'+v.tp.toFixed(3)
      +'</b></span><span>損切り <b class="down">'+v.sl.toFixed(3)+'</b></span></div>'
      +'<div>'+(v.tpNote.k==='wall'?'⚠️ ':'・')+v.tpNote.x+'</div><div>'+'・'+v.slNote.x+'</div>'
      +'<div>・建値は直近の安値〜高値の<b>下から'+v.pos+'%</b>の位置</div>'
      +'<div class="fxc-s">'+(v.ref?'この向きの合図は出ていません。今の価格で'+(d>0?'買う':'売る')+'場合の参考線（点線）です。':'')
      +'位置の確認用で、勝ちやすさの根拠ではありません。</div>';
  }

  function sync(){
    [].forEach.call(document.querySelectorAll('[data-fxc]'),function(box){
      try{ draw(box,box.getAttribute('data-fxc')); }catch(e){ console.warn('チャート',e); }
    });
  }
  root.FXC={feed:feed,html:html,sync:sync,
    side:function(sym,d){ var p=opts[sym].p; pick[sym]={d:d,sig:p.signal==='買い'?1:p.signal==='売り'?-1:0}; sync(); },
    toggle:function(){ var on=opened(); try{ localStorage.setItem('fxnavi_chart',on?'0':'1'); }catch(e){} render(); }};
})(typeof window!=='undefined'?window:this);
