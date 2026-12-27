/* 運用レポート（report.html）。数字は engine/pro_report.py が作る data/pro_report.json。
   急変の試算と VaR だけは、この画面の中で「今の建玉」か「もしもの建玉」に当てはめて計算する（建玉や資金は外へ送らない）。 */
(function(root){
  'use strict';
  var PIP=0.01;
  /* 建玉が急変に遭った時の損益（円）。pos=[{symbol,side(1/-1),lot,price,sl(pips|null)}]。
     SLなし=一番不利な所まで持った場合 / SLあり=損切り幅＋1分の一番大きな飛びの分だけ滑った場合（SLなしより悪くはしない） */
  function stress(pos,ev){
    var open=0,stop=0;
    pos.forEach(function(p){
      var mv=ev.move[p.symbol]||0, jp=ev.jump[p.symbol]||0, against=mv*p.side<0;
      var full=p.lot*p.price*mv/100*p.side;
      open+=full;
      if(!against||p.sl==null){ stop+=full; return; }
      var cut=-p.lot*(p.sl*PIP+p.price*Math.abs(jp)/100);
      stop+=Math.max(full,cut);
    });
    return {open:open,stop:stop};
  }
  /* 過去の日々の値動きをそのまま当てはめた1日の損失（ヒストリカル法）。p=0.99 */
  function valueAtRisk(pos,moves,p){
    var n=(moves[Object.keys(moves)[0]]||[]).length, pl=[];
    for(var i=0;i<n;i++) pl.push(pos.reduce(function(a,q){ return a+q.lot*q.price*((moves[q.symbol]||[])[i]||0)/100*q.side; },0));
    pl.sort(function(a,b){return a-b;});
    var k=Math.max(1,Math.round(n*(1-p))), tail=pl.slice(0,k);
    return {var:Math.max(0,-pl[k-1]),cvar:Math.max(0,-tail.reduce(function(a,b){return a+b;},0)/k),worst:Math.max(0,-pl[0]),n:n};
  }
  /* 判定。確か=95%区間の下限が0より上 かつ 割引シャープ95%以上 / 負け=区間の上限が0未満か平均がマイナス */
  function verdict(s){
    if(s.ci_lo>0&&s.dsr>=95) return {k:'ok',t:'✅ 勝ちの根拠あり'};
    if(s.avg_r<=0) return {k:'ng',t:'🔴 勝てていない'};
    return s.ci_lo>0?{k:'mid',t:'🟡 有望（まぐれの検査に一歩届かず）'}:{k:'mid',t:'🟡 未確定'};
  }
  if(typeof module!=='undefined'&&module.exports){ module.exports={stress:stress,valueAtRisk:valueAtRisk,verdict:verdict}; return; }

  var $=function(id){ return document.getElementById(id); };
  var esc=function(s){ return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];}); };
  var f=function(v,d){ return v==null?'—':Number(v).toFixed(d==null?2:d); }, sg=function(v,d){ return (v>0?'+':'')+f(v,d); };
  var yen=function(v){ return (v<0?'−':'')+Math.abs(Math.round(v)).toLocaleString()+'円'; };
  var PAIR=['USD_JPY','EUR_JPY','GBP_JPY','AUD_JPY'], ja=function(s){ return s.replace('_','/'); };
  var D,PX={},OWN=[],EQ=0,cur='gotobi_23',mode='if';

  function table(){
    var S=D.strategies, order=['gotobi_23','gotobi','mtf_a','day_ab','swing','mtf'];
    $('verdicts').innerHTML=order.map(function(k){ var s=S[k],v=verdict(s);
      return '<button class="vd '+v.k+(k===cur?' on':'')+'" data-k="'+k+'" aria-pressed="'+(k===cur)+'"><span class="vn">'+esc(s.name)+'<small>'+(k==='gotobi_23'?'':'直近8年・')+s.trades.toLocaleString()+'回</small></span>'
        +'<span class="vt">'+v.t+'</span><span class="vm">シャープ '+f(s.sharpe)+'・まぐれの検査 '+f(s.dsr,1)+'%（合格95%）</span></button>'; }).join('');
    [].forEach.call($('verdicts').children,function(b){ b.onclick=function(){ cur=b.getAttribute('data-k'); table(); detail(); $('detail').scrollIntoView({behavior:'smooth',block:'start'}); }; });
  }

  function tile(l,v,n,c){ return '<div class="tile"><div class="l">'+l+'</div><div class="v '+(c||'')+'">'+v+'</div><div class="n">'+n+'</div></div>'; }
  function detail(){
    var s=D.strategies[cur], c=function(v){return v>0?'up':v<0?'dn':'';};
    $('dname').textContent=s.name; $('dsub').textContent=s.start.replace(/-/g,'/')+'〜'+s.end.replace(/-/g,'/')+'・'+s.trades.toLocaleString()+'回・1回の損切り＝資金の'+s.risk+'%';
    $('tiles').innerHTML=
      tile('シャープレシオ',f(s.sharpe),'値動きの荒さに見合う利益か。1以上で優秀',c(s.sharpe))
     +tile('ソルティノ',f(s.sortino),'下げの荒さだけで見たシャープ',c(s.sortino))
     +tile('年あたりの増え方',sg(s.cagr,1)+'%','複利。ロットの刻みは考えない',c(s.cagr))
     +tile('最大の落ち込み',f(s.mdd,1)+'%','一番良い時からの最大の減り','dn')
     +tile('カルマー',f(s.calmar),'年の増え方 ÷ 最大の落ち込み',c(s.calmar))
     +tile('回復までの最長',s.under_days.toLocaleString()+'日','最高額に戻るまでの営業日')
     +tile('プロフィットファクター',f(s.pf),'総利益 ÷ 総損失。1未満は負け',c(s.pf-1))
     +tile('1回の平均',sg(s.avg_r,3)+'R','95%区間 '+sg(s.ci_lo,3)+'〜'+sg(s.ci_hi,3),c(s.ci_lo>0?1:s.ci_hi<0?-1:0))
     +tile('悪い日の損（99%）',f(s.var99,1)+'%','100日に1日はこれ以上の損');
    curve(s); months(s);
  }

  /* 資金の曲線。最初を100とする。なぞると、その日の値が出る */
  function curve(s){
    var C=s.curve,W=640,H=230,L=44,R=58,T=12,B=24,v=C.map(function(x){return x[1];}),t=C.map(function(x){return Date.parse(x[0]);});
    var lo=Math.min.apply(null,v.concat(100)),hi=Math.max.apply(null,v.concat(100)),st=[5,10,20,25,50,100,200,250,500,1000].filter(function(q){return (hi-lo)/q<=5;})[0]||2000;
    lo=Math.floor(lo/st)*st; hi=Math.ceil(hi/st)*st;
    var X=function(q){return L+(q-t[0])/(t[t.length-1]-t[0])*(W-L-R);},Y=function(q){return T+(hi-q)/(hi-lo)*(H-T-B);},g='',y;
    for(y=lo;y<=hi+1e-9;y+=st) g+='<line x1="'+L+'" x2="'+(W-R)+'" y1="'+Y(y)+'" y2="'+Y(y)+'" class="gr'+(y===100?' base':'')+'"/><text x="'+(L-7)+'" y="'+(Y(y)+4)+'" text-anchor="end">'+y+'</text>';
    var y0=+C[0][0].slice(0,4)+1,y1=+C[C.length-1][0].slice(0,4),by=Math.ceil((y1-y0+1)/7);
    for(y=y0;y<=y1;y+=by) g+='<text x="'+X(Date.parse(y+'-01-01'))+'" y="'+(H-6)+'" text-anchor="middle">'+y+'</text>';
    var d=C.map(function(x,i){return (i?'L':'M')+X(t[i]).toFixed(1)+' '+Y(x[1]).toFixed(1);}).join(''),e=C.length-1;
    $('curve').innerHTML='<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="資金の曲線。100から'+f(v[e],0)+'へ">'+g+'<path d="'+d+'" class="ln"/><circle cx="'+X(t[e])+'" cy="'+Y(v[e])+'" r="4.5" class="dot"/>'
      +'<text x="'+(X(t[e])+9)+'" y="'+(Y(v[e])+4)+'" class="end">'+f(v[e],0)+'</text><g class="hv" style="display:none"><line y1="'+T+'" y2="'+(H-B)+'"/><circle r="4.5"/></g></svg><div class="tip" style="display:none"></div>';
    var svg=$('curve').firstChild,hv=svg.querySelector('.hv'),tip=$('curve').lastChild;
    var move=function(ev){ var b=svg.getBoundingClientRect(),x=(ev.clientX-b.left)/b.width*W,k=0,best=1e9; t.forEach(function(q,i){var z=Math.abs(X(q)-x);if(z<best){best=z;k=i;}});
      hv.style.display=''; hv.firstChild.setAttribute('x1',X(t[k])); hv.firstChild.setAttribute('x2',X(t[k])); hv.lastChild.setAttribute('cx',X(t[k])); hv.lastChild.setAttribute('cy',Y(v[k]));
      tip.style.display=''; tip.textContent=C[k][0].replace(/-/g,'/')+'　'+f(v[k],1); tip.style.left=Math.max(0,Math.min(b.width-130,X(t[k])/W*b.width-60))+'px'; };
    svg.onpointermove=move; svg.onpointerdown=move; svg.onpointerleave=function(){ hv.style.display='none'; tip.style.display='none'; };
  }
  function months(s){
    var ys=Object.keys(s.monthly).sort().reverse(),mx=0; ys.forEach(function(y){s.monthly[y].forEach(function(v){if(v!=null)mx=Math.max(mx,Math.abs(v));});});
    var cell=function(v,m){ if(v==null)return '<td class="z">·</td>'; var a=Math.min(.62,Math.abs(v)/(m||1)*.62); return '<td style="background:'+(v>=0?'rgba(56,160,214,':'rgba(230,96,112,')+a.toFixed(2)+')">'+(Math.abs(v)<.05?'0':sg(v,1))+'</td>'; };
    var win=0,n=0;
    $('months').innerHTML='<table><thead><tr><th>年</th>'+[1,2,3,4,5,6,7,8,9,10,11,12].map(function(m){return '<th>'+m+'月</th>';}).join('')+'<th>年計</th></tr></thead><tbody>'
      +ys.map(function(y){ var r=s.monthly[y],t=r.reduce(function(a,v){return v==null?a:a*(1+v/100);},1)-1; r.forEach(function(v){if(v!=null&&Math.abs(v)>1e-9){n++;if(v>0)win++;}});
        return '<tr><th>'+y+'</th>'+r.map(function(v){return cell(v,mx);}).join('')+'<td class="tot">'+sg(t*100,1)+'</td></tr>'; }).join('')+'</tbody></table>';
    $('mnote').textContent='単位は%。取引のあった'+n+'か月のうち、プラスは'+win+'か月（'+Math.round(win/Math.max(1,n)*100)+'%）';
  }

  function luck(){
    var S=D.strategies,p=D.pbo;
    $('luck').innerHTML=['gotobi_23','gotobi','mtf_a','day_ab','swing','mtf'].map(function(k){var s=S[k],ok=s.dsr>=95;
      return '<div class="mt"><span>'+esc(s.name)+(k==='gotobi_23'?'':'<small>・8年</small>')+'</span><i><b style="width:'+Math.max(.5,s.dsr)+'%" class="'+(ok?'ok':'')+'"></b><em></em></i><strong>'+(ok?'✓ ':'')+f(s.dsr,1)+'%</strong></div>';}).join('')
      +'<p class="note">縦の線が合格の95%。'+S.mtf_a.n+'通り試したと数えて、運だけで出る良い成績（8年ならシャープ'+f(S.mtf_a.luck_sharpe)+'）を差し引いた後の確率です。</p>';
    $('pbo').innerHTML='<div class="big">'+f(p.pbo,0)+'%</div><p>過去の成績が一番良い組み合わせ（スタイル×通貨×時間帯の'+p.candidates+'通りから）を選んだ時、その後に<b>真ん中より下になる確率</b>です。50%以上なら、過去の成績で選ぶ意味がありません。</p>'
      +'<p class="note">ただし選んだ後の成績は、選ぶ前の約'+Math.round(p.oos_sharpe/p.is_sharpe*100)+'%まで縮み、'+f(p.loss,0)+'%の場合は損になりました。'+p.combos.toLocaleString()+'通りの分け方で確かめています。</p>';
  }

  function positions(){
    if(mode==='own') return {pos:OWN,eq:EQ};
    var s=$('i_sym').value,lev=+$('i_lev').value,sl=parseFloat($('i_sl').value),eq=EQ||100000,px=PX[s]||150;
    return {pos:[{symbol:s,side:+$('i_side').value,lot:eq*lev/px,price:px,sl:sl>0?sl:null}],eq:eq};
  }
  function shock(){
    [].forEach.call(document.querySelectorAll('[data-m]'),function(b){ var on=b.getAttribute('data-m')===mode; b.classList.toggle('on',on); b.setAttribute('aria-pressed',on); });
    $('ifrow').style.display=mode==='if'?'':'none'; $('own').classList.toggle('mine',mode==='own');
    var q=positions(),pc=function(v){return q.eq?v/q.eq*100:0;};
    if(!q.pos.length){ $('shock').innerHTML='<p class="empty">今の建玉はありません。「もしも」で試せます。</p>'; $('var').innerHTML=''; return; }
    var st=function(v){ var r=pc(v); return r<=-100?'<b class="dn">⛔ 資金を超える損</b>':r<=-50?'<b class="dn">🔴 半分以上を失う</b>':r<=-20?'<b class="wa">🟡 大きな損</b>':r<=-5?'中くらいの損':r<0?'小さな損':'利益の側'; };
    $('shock').innerHTML='<table class="sh"><thead><tr><th>急変の日</th><th>損切りなし</th><th>損切りあり</th><th>損切りありの場合</th></tr></thead><tbody>'
      +D.events.map(function(e){var r=stress(q.pos,e);return '<tr><th><span class="kd">'+e.kind+'</span>'+esc(e.name||'')+'<small>'+e.date.replace(/-/g,'/')+'</small></th><td class="'+(r.open<0?'dn':'')+'">'+sg(pc(r.open),0)+'%</td><td class="'+(r.stop<0?'dn':'')+'">'+sg(pc(r.stop),0)+'%</td><td class="st">'+st(r.stop)+'</td></tr>';}).join('')+'</tbody></table>';
    var v=valueAtRisk(q.pos,D.recent.moves,.99),y=function(x){return f(x/q.eq*100,1)+'%'+(EQ?'<small>'+yen(x)+'</small>':'');};
    $('var').innerHTML='<div class="tiles">'+tile('1日のVaR（99%）',y(v.var),'100日に1日は、これ以上の損')+tile('CVaR（99%）',y(v.cvar),'その悪い日の平均の損')+tile('直近'+v.n+'日の最悪',y(v.worst),'実際にあった一番悪い日')+'</div>';
  }

  function load(u){ return fetch(u+'?t='+Date.now(),{cache:'no-store'}).then(function(r){ if(!r.ok) throw new Error(u+' '+r.status); return r.json(); }); }
  Promise.all([load('./data/pro_report.json'),root.PRIV.file('status.json').then(function(x){return x||{};}),root.PRIV.file('positions.json').then(function(x){return x||{};})]).then(function(a){
    D=a[0]; (a[1].pairs||[]).forEach(function(p){ if(p.bid) PX[p.symbol]=p.bid; });
    try{ EQ=+(JSON.parse(localStorage.getItem('fxnavi_risk'))||{}).cap||0; }catch(e){}
    OWN=(a[2].positions||[]).filter(function(p){return (p.status||'open')==='open';}).map(function(p){return{symbol:p.symbol,side:p.side==='short'?-1:1,lot:+p.lot||0,price:PX[p.symbol]||+p.entry,sl:+p.sl_pips>0?+p.sl_pips:null};});
    if(OWN.length&&EQ) mode='own';
    $('made').textContent='作成 '+D.made_at+'・値動きの更新 '+D.recent.end.replace(/-/g,'/');
    $('ver').textContent='QuantStats '+D.quantstats+' と一致することを確認済み・計算コードの版 '+D.commit;
    $('i_sym').innerHTML=PAIR.map(function(s){return '<option value="'+s+'"'+(s==='GBP_JPY'?' selected':'')+'>'+ja(s)+'</option>';}).join('');
    ['i_sym','i_side','i_lev','i_sl'].forEach(function(i){ $(i).oninput=shock; });
    [].forEach.call(document.querySelectorAll('[data-m]'),function(b){ b.onclick=function(){ mode=b.getAttribute('data-m'); shock(); }; });
    $('print').onclick=function(){ mode='if'; shock(); root.print(); };          // 印刷・PDFには自分の建玉を載せない
    table(); detail(); luck(); shock(); $('body').hidden=false; $('wait').hidden=true;
  }).catch(function(e){ $('wait').textContent='レポートを読み込めませんでした（'+e.message+'）'; });
})(typeof window!=='undefined'?window:this);
