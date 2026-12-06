/* ===== ⓪ 利益を伸ばす =====
   手取りを増やす方法は3つしかない。
     1) 期待値がマイナスの場所で戦わない（どこで戦うか）
     2) 自分の負けの中から、やめれば済むものをやめる（何をやめるか）
     3) 期待値に見合った大きさで張る（いくら張るか）
   それぞれを、1年検証(backtest.json)とあなたの実績(fxnavi_trades)から出す。
   tools.js の関数（loadTrades, _tradeR, _chron, _tOpen, _tJst, _tHour, escHtml,
   COVERED_PAIRS, MODE_SRC_OK, MODE_LABEL_T, MODE_TRADES_PER_MONTH, BT_CACHE）を使う。 */
var PF_MODES=['mtf','swing','day','scalp'];
var PF_SYMS=['USD_JPY','EUR_JPY','GBP_JPY','AUD_JPY'];
var PF_SHORT={mtf:'上位足',swing:'スイング',day:'デイ',scalp:'スキャル'};
function _pf(v,d){ return (v>=0?'+':'')+(+v).toFixed(d==null?3:d); }
/* 95%区間で3つに分ける。区間が0をまたぐ間は、プラスでもマイナスでも「まだ分からない」。 */
function pfVerdict(a){
  if(!a||!a.n||a.ci_lo==null||a.ci_hi==null) return null;
  if(a.ci_hi<0) return 'bad';
  if(a.ci_lo>0) return 'good';
  return 'und';
}
function _pfAdvice(bt,mode,sym){
  try{ var v=bt.modes[mode]; var p=sym?v.symbols[sym].policies:v.policies; return (p&&p.advice&&p.advice.n)?p.advice:null; }
  catch(e){ return null; }
}
/* 5年検証（backtest.json の hist5。デューカスコピーの1分足で週1回）。
   判定はサーバーで固定したルール（全期間の95%区間が0の片側＋前半・後半とも同じ向き）。 */
function _pfH5Has(bt){ return !!(bt&&bt.hist5&&Object.keys(bt.hist5).length); }
function _pfH5(bt,mode,sym){
  try{
    var m=bt.hist5[mode]; if(!m) return null;
    var adv=sym?((m.symbols||{})[sym]||{}).advice:m.advice;
    if(!adv||!adv.all||!adv.all.n) return null;
    return {a:adv.all,verdict:adv.verdict,h1:adv.first_half,h2:adv.second_half,by_year:adv.by_year,
            by_session:adv.by_session,from:adv.from,to:adv.to,
            years:(m.years_covered||((m.days_covered&&sym?m.days_covered[sym]:0)/PF_TRADING_DAYS)||5)};
  }catch(e){ return null; }
}
/* 「どこで戦うか」の1マス。5年検証があればそれ、無ければ1年検証。 */
function pfCell(bt,mode,sym){
  if(_pfH5Has(bt)) return _pfH5(bt,mode,sym);
  var a=_pfAdvice(bt,mode,sym); return a?{a:a,verdict:pfVerdict(a)}:null;
}
/* 取引のモード。出所が確かなもの（建玉ごとの保存・TP/SL幅からの割り出し）だけを信じる。 */
function _pfMode(x){ return (x&&x.mode&&MODE_SRC_OK[x.modeSrc])?x.mode:''; }

/* 絞り込みの裏付け。前半・後半の両方で、絞らない場合より良く、かつプラスのものだけ。
   片方だけなら偶然の可能性があるので出さない。 */
function pfFilterEvidence(bt,mode){
  var out=[];
  try{
    var fh=bt.modes[mode].filter_holdout, a=fh.first_half, b=fh.second_half;
    var base1=a['絞り込みなし'], base2=b['絞り込みなし'];
    Object.keys(a).forEach(function(k){
      if(k==='絞り込みなし'||!b[k]) return;
      var x=a[k], y=b[k];
      if(x.n<30||y.n<30) return;
      if(x.avg_r>0&&y.avg_r>0&&x.avg_r>base1.avg_r&&y.avg_r>base2.avg_r)
        out.push({name:k, h1:x, h2:y, b1:base1, b2:base2});
    });
  }catch(e){}
  return out;
}

function renderWhereToFight(bt){
  var el=document.getElementById('wherefight'); if(!el) return;
  bt=bt||BT_CACHE;
  if(!bt||!bt.modes){ el.innerHTML='<div class="note">1年検証(backtest.json)を読み込み中です。出ない時は「🧠 記録簿を取込」を押してください。</div>'; return; }
  /* スマホ幅（320px〜）に6列を収める。⛔の絵文字と小数3桁を並べると1列が広がり、
     右端の「全体」が枠の外へはみ出していた。判定は絵文字ではなく枠の色で示し、
     数字は小数2桁にする（詳しい値は下の文章に3桁で出している）。 */
  var h5=_pfH5Has(bt), span='1年';
  try{ var _ttl=document.getElementById('wfsrc'); if(_ttl) _ttl.textContent=h5?'5年検証':'1年検証'; }catch(e){}
  if(h5) span='5年';
  var cell=function(c,bold){
    if(!c) return '<td style="opacity:.5">—</td>';
    var v=c.verdict, a=c.a;
    return '<td class="pfc'+(v==='bad'?' pfbad':(v==='good'?' pfgood':''))+(bold?' pfall':'')+'">'
      +_pf(a.avg_r,2)+'<small>'+a.n+'</small></td>';
  };
  var rows=PF_MODES.map(function(m){
    if(!pfCell(bt,m,null)) return '';
    return '<tr><td class="pfm">'+(PF_SHORT[m]||m)+'</td>'+PF_SYMS.map(function(s){return cell(pfCell(bt,m,s));}).join('')
      +cell(pfCell(bt,m,null),true)+'</tr>';
  }).join('');
  // あなたの取引がどのモードに寄っているか
  var t=loadTrades(), cnt={}, known=0;
  t.forEach(function(x){ var m=_pfMode(x); if(m){ cnt[m]=(cnt[m]||0)+1; known++; } });
  var lines=[];
  PF_MODES.forEach(function(m){
    var c=pfCell(bt,m,null); if(!c) return;
    var a=c.a, v=c.verdict, share=known?Math.round((cnt[m]||0)/known*100):null;
    var you=(share!=null&&cnt[m])?'（あなたの取引の<b>'+share+'%</b>）':'';
    var halves=(c.h1&&c.h2&&c.h1.avg_r!=null&&c.h2.avg_r!=null)?'前半 '+_pf(c.h1.avg_r)+'R／後半 '+_pf(c.h2.avg_r)+'R':'';
    if(v==='bad') lines.push('⛔ <b>'+MODE_LABEL_T[m]+'</b>は'+span+'通して1回あたり<b>'+_pf(a.avg_r)+'R</b>（'+a.n+'件）。'
      +'95%区間('+_pf(a.ci_lo)+'〜'+_pf(a.ci_hi)+')が0未満'+(halves?'で、'+halves+'とも負け':'')+'。負けは偶然ではありません。続けるほど減ります'+you+'。');
    else if(v==='good') lines.push('✅ <b>'+MODE_LABEL_T[m]+'</b>は'+span+'通して'+_pf(a.avg_r)+'R（'+a.n+'件）。95%区間も0より上'
      +(halves?'で、'+halves+'とも勝ち':'')+'です'+you+'。');
    else if(a.ci_lo>0||a.ci_hi<0) lines.push('△ <b>'+MODE_LABEL_T[m]+'</b>は'+span+'で'+_pf(a.avg_r)+'R。区間は0の片側ですが、'
      +halves+'と時期で向きが割れるので、確定とは言えません'+you+'。');
    else lines.push('△ <b>'+MODE_LABEL_T[m]+'</b>は'+span+'で'+_pf(a.avg_r)+'R（'+a.n+'件）。区間('+_pf(a.ci_lo)+'〜'+_pf(a.ci_hi)
      +')が0をまたぐので、プラスともマイナスとも'+(h5?'':'まだ')+'言えません'+(halves?'（'+halves+'）':'')+you+'。');
  });
  PF_MODES.forEach(function(m){
    pfFilterEvidence(bt,m).forEach(function(f){
      lines.push('💡 <b>'+MODE_LABEL_T[m]+'</b>は「<b>'+escHtml(f.name)+'</b>」に絞ると、前半 <b class="good">'+_pf(f.h1.avg_r)
        +'R</b>・後半 <b class="good">'+_pf(f.h2.avg_r)+'R</b>（絞らないと '+_pf(f.b1.avg_r)+'R／'+_pf(f.b2.avg_r)+'R）。'
        +'前半・後半の両方で良くなった絞り込みです（件数 '+f.h1.n+'／'+f.h2.n+'・区間はまだ0をまたぎます）。');
    });
  });
  el.innerHTML='<table class="pft"><thead><tr><th></th>'+PF_SYMS.map(function(s){return '<th>'+s.replace('_JPY','')+'</th>';}).join('')
    +'<th>全体</th></tr></thead><tbody>'+rows+'</tbody></table>'
    +'<div class="note" style="margin-top:4px"><span class="pfkey pfbad"></span>負けが確定的（95%区間が0未満）　'
    +'<span class="pfkey pfgood"></span>勝ちが確定的　枠なし＝まだ分からない。小さい数字は件数。</div>'
    +'<div style="margin-top:10px;padding:9px 12px;border:1px solid var(--line);border-radius:9px;font-size:12.5px;line-height:1.85">'
    +lines.join('<br>')+'</div>'
    +'<div class="note">1回あたりの期待R（🎯推奨で決済・スプレッド控除後）。'
    +(h5?'5年検証＝デューカスコピー公開データ（BID 1分足）で、判定ロジックとコストは本番と同じ。'+escHtml(_pfH5Period(bt))+'。'
         +'確定の条件（先に固定）: 95%区間が0の片側にあり、前半・後半の平均も同じ向き。'
        :escHtml(bt.generated_at||'')+' 時点の1年ぶん。')
    +'通貨ごとの差の多くは偶然の範囲です。<b>良かった通貨だけを選ぶのは過去に合わせるだけ</b>なので、避ける根拠になるのは赤枠だけです。</div>'
    +renderLongCheck(bt);
}

function _pfH5Period(bt){
  var a=null,b=null;
  try{ Object.keys(bt.hist5).forEach(function(m){ var x=bt.hist5[m].advice||{};
    if(x.from&&(!a||x.from<a))a=x.from; if(x.to&&(!b||x.to>b))b=x.to; }); }catch(e){}
  var g=null; try{ g=bt.hist5[Object.keys(bt.hist5)[0]].generated_at; }catch(e){}
  return (a?a+'〜'+b:'')+(g?'（'+g+' 集計）':'');
}
/* 年ごとの平均R（5年検証）。どの年も同じ向きか、ある年だけで稼いでいるかを見る。 */
function renderYearTable(bt){
  if(!_pfH5Has(bt)) return '';
  var years={};
  PF_MODES.forEach(function(m){ var c=_pfH5(bt,m,null); if(c&&c.by_year) Object.keys(c.by_year).forEach(function(y){years[y]=1;}); });
  var ys=Object.keys(years).sort(); if(!ys.length) return '';
  var rows=PF_MODES.map(function(m){
    var c=_pfH5(bt,m,null); if(!c||!c.by_year) return '';
    var plus=0, cnt=0;
    var tds=ys.map(function(y){ var v=c.by_year[y];
      if(!v||!v.n) return '<td style="opacity:.5">—</td>';
      cnt++; if(v.avg_r>0) plus++;
      return '<td class="pfc '+(v.avg_r>0?'pfyup':'pfydn')+'">'+_pf(v.avg_r,2)+'<small>'+v.n+'</small></td>'; }).join('');
    return '<tr><td class="pfm">'+(PF_SHORT[m]||m)+'<small style="display:block;font-weight:400;opacity:.65">'+plus+'/'+cnt+'年プラス</small></td>'+tds+'</tr>';
  }).join('');
  return '<div class="sec" style="font-size:12px;margin:14px 2px 6px">1b. 年ごとの平均R（5年検証）</div>'
    +'<table class="pft pfyr"><thead><tr><th></th>'+ys.map(function(y){return '<th>'+y.slice(2)+'年</th>';}).join('')
    +'</tr></thead><tbody>'+rows+'</tbody></table>'
    +'<div class="note">毎年プラスなら手法の性質、1〜2年だけ大きくプラスならその年の相場に乗っただけの可能性が高い、と読みます。年の始めと終わりは件数が少なめです。</div>';
}

/* 時間帯ごと（5年検証・4通貨合計）。後から分けた数字なので、確定の条件は全体と同じ
   （95%区間が0の片側＋前半・後半とも同じ向き）。早朝は6〜7時のスプレッド拡大（約10倍）込みの控えめな値。 */
var PF_SESS=['早朝(6-9)','東京(9-15)','欧州(15-21)','NY(21-6)'];
function _pfSess(bt,m,k){
  try{ var v=bt.hist5[m].advice.by_session[k]; if(!v||!v.n) return null;
    var e=(v.ex_roll&&v.ex_roll.n)?v.ex_roll:null, r=e||v;
    return {n:r.n,avg:r.avg_r,lo:r.ci_lo,hi:r.ci_hi,h1:r.h1,h2:r.h2,verdict:r.verdict,
            raw:v.avg_r,rollv:v.roll?v.roll.avg_r:null,ex:!!e,yp:e?null:(v.years_plus||null)};
  }catch(e){ return null; }
}
function _pfN(n){ return n>=10000?(Math.round(n/1000)/10)+'万':String(n); }
function renderSessionTable(bt){
  if(!_pfH5Has(bt)) return '';
  var found=[], any=false;
  var rows=PF_MODES.map(function(m){
    if(!bt.hist5[m]) return '';
    var tds=PF_SESS.map(function(k){ var c=_pfSess(bt,m,k);
      if(!c) return '<td style="opacity:.5">—</td>';
      any=true;
      var cls=c.verdict==='good'?'pfgood':(c.verdict==='bad'?'pfbad':'');
      if(c.verdict==='good'||c.verdict==='bad') found.push({m:m,k:k,c:c});
      return '<td class="pfc '+cls+'">'+_pf(c.avg,2)+(c.ex?'<sup>※</sup>':'')
        +'<small>'+_pfN(c.n)+'件'+(c.yp&&c.yp[1]?'<br>'+c.yp[0]+'/'+c.yp[1]+'年＋':'')+'</small></td>'; }).join('');
    return '<tr><td class="pfm">'+(PF_SHORT[m]||m)+'</td>'+tds+'</tr>';
  }).join('');
  if(!any) return '';
  var good=found.filter(function(x){return x.c.verdict==='good';}), bad=found.filter(function(x){return x.c.verdict==='bad';});
  var lab=function(x){ return (PF_SHORT[x.m]||x.m)+'×'+x.k.replace(/\(.*\)/,'')+' '+_pf(x.c.avg,3)+'R（前半'+_pf(x.c.h1,3)+'／後半'+_pf(x.c.h2,3)+'）'; };
  var sum=(good.length?'<div>✅ 時間帯を絞ると勝ちが確定: '+good.map(lab).join('、')+'</div>':'<div>✅ 時間帯を絞っても「勝ち確定」はありません。</div>')
    +(bad.length?'<div>⛔ 負けが確定: '+bad.map(lab).join('、')+'</div>':'');
  var early=PF_MODES.map(function(m){ var c=_pfSess(bt,m,PF_SESS[0]);
    return (c&&c.ex)?(PF_SHORT[m]||m)+' '+_pf(c.raw,2)+(c.rollv!=null?'（10倍でも'+_pf(c.rollv,2)+'）':'')+'→'+_pf(c.avg,2):''; }).filter(Boolean);
  return '<div class="sec" style="font-size:12px;margin:14px 2px 6px">1d. 時間帯ごとの平均R（5年検証・4通貨合計）</div>'
    +'<table class="pft pfyr"><thead><tr><th></th>'+PF_SESS.map(function(k){return '<th>'+k.replace('(','<br><small>').replace(')','時</small>')+'</th>';}).join('')
    +'</tr></thead><tbody>'+rows+'</tbody></table>'
    +'<div style="margin-top:8px;padding:8px 12px;border:1px solid var(--line);border-radius:9px;font-size:12px;line-height:1.8">'+sum+'</div>'
    +'<div class="note">枠の色は全体と同じ条件（95%区間が0の片側＋前半・後半とも同じ向き）。小さい数字は件数と「プラスだった年／年数」（例: 2/5年＋＝5年のうち2年がプラス）。'
    +'※早朝は6〜7時（ロールオーバー）を除いた8時台の値です。6〜7時はスプレッドが普段の約10倍に開き、売値だけのデータでは値が飛ぶため、'
    +'コストを10倍にしても実際には取れない勝ちが残ります（「何をやめるか」も6〜7時は避ける前提）'
    +(early.length?'。6〜7時込み→除いた値: '+early.join('、'):'')+'。'
    +'時間帯は後から分けた数字で、16マスもあれば1つくらいは偶然でも色が付きえます。前半・後半の両方でそろっているかを必ず見てください。</div>';
}

/* ===== 確定までの目安・3年検証・実取引との照合 =====
   1年では平均+0.06R前後の差を95%区間で0と区別できない。
   区間の幅は件数の平方根でしか縮まないので、確定に要る件数は (1.96×SD÷平均)²。
   1年あたりの件数で割れば「何年ぶんの検証が要るか」になる（平均とSDが今のまま続く前提の目安）。 */
var PF_TRADING_DAYS=261;      // 足が取れた日数(平日)を年に直す
var PF_REAL_MIN_N=30;         // 実取引の件数がこれ未満なら「参考」扱い
var PF_YEARS_CAP=30;          // これより長くかかる欄は「実質出ない」（相場の性質が変わる方が先）
function pfYearsToConfirm(a,years){
  if(!a||!a.n||!a.sd||!(years>0)||!(a.avg_r>0)) return null;
  var need=Math.pow(1.96*a.sd/a.avg_r,2), perYear=a.n/years;
  var total=need/perYear;
  return {total:total, more:Math.max(0,total-years), need:Math.ceil(need)};
}
function _pfYears(v){ return v<10?(Math.round(v*10)/10).toFixed(1):String(Math.round(v)); }
function _pfLong(bt,m){ try{ var l=bt.long&&bt.long[m]; return (l&&l.all&&l.all.n)?l:null; }catch(e){ return null; } }
/* 3年検証があればそれを、無ければ1年検証を使う。 */
function pfBestEvidence(bt,m,sym){
  var h=_pfH5(bt,m,sym);
  if(h) return {a:h.a,years:h.years,verdict:h.verdict,h1:h.h1,h2:h.h2,src:'5年'};
  var l=_pfLong(bt,m);
  if(l){
    var row=sym?(l.symbols||{})[sym]:{all:l.all,first_half:l.first_half,second_half:l.second_half,verdict:l.verdict};
    if(row&&row.all&&row.all.n) return {a:row.all,years:(l.years_covered||((l.days_covered||0)/PF_TRADING_DAYS)),
      verdict:row.verdict,h1:row.first_half,h2:row.second_half,src:'3年'};
  }
  var a=_pfAdvice(bt,m,sym); if(!a) return null;
  var v=bt.modes[m]; var yrs=(v&&v.days_covered)?v.days_covered/PF_TRADING_DAYS:1;
  return {a:a,years:yrs,verdict:pfVerdict(a),src:'1年'};
}
function _pfConfirmText(e){
  if(!e) return '—';
  if(e.verdict==='good') return '<b class="good">勝ち確定</b>';
  if(e.verdict==='bad') return '<b class="bad">負け確定</b>';
  if(!(e.a.avg_r>0)) return '<span style="opacity:.8">出ない</span>';
  var y=pfYearsToConfirm(e.a,e.years); if(!y) return '—';
  /* 3年検証で区間は0より上なのに前半・後半の片方がマイナス → 年数ではなく向きの一貫性待ち */
  if(y.more<=0) return '前半後半の<br>一致待ち';
  if(y.total>PF_YEARS_CAP) return '<span style="opacity:.8">実質出ない</span><small>'+PF_YEARS_CAP+'年超</small>';
  return 'あと約<b>'+_pfYears(y.more)+'</b>年';
}
function renderLongCheck(bt){
  if(!bt||!bt.modes) return '';
  var rv=bt.trade_review&&bt.trade_review.by&&bt.trade_review.by.mode||{};
  var rows=PF_MODES.map(function(m){
    var e=pfBestEvidence(bt,m,null); if(!e) return '';
    var r=rv[m], real='—';
    if(r&&r.n){
      /* 向きを比べるのは検証側が確定している時だけ（未確定の±0付近と比べても意味がない） */
      var agree=(r.avg_r>0)===(e.verdict==='good');
      var cmp=(e.verdict==='good'||e.verdict==='bad')?(agree?'・向き一致':'・<b class="bad">向き逆</b>'):'';
      real='<span class="'+(r.avg_r>0?'good':'bad')+'">'+_pf(r.avg_r,2)+'</span><small>'+r.n+'件'
        +(r.n<PF_REAL_MIN_N?'・参考':cmp)+'</small>';
    }
    return '<tr><td class="pfm">'+(PF_SHORT[m]||m)+'</td>'
      +'<td class="pfc">'+_pf(e.a.avg_r,2)+'<small>'+e.src+'・'+e.a.n+'件</small></td>'
      +'<td class="pfc pfy">'+_pfConfirmText(e)+'</td><td class="pfc">'+real+'</td></tr>';
  }).join('');
  // 通貨ごとの「あと何年」（平均がプラスの欄だけ）
  var per=[];
  PF_MODES.forEach(function(m){
    PF_SYMS.forEach(function(s){
      var e=pfBestEvidence(bt,m,s); if(!e||!(e.a.avg_r>0)||e.verdict==='good') return;
      var y=pfYearsToConfirm(e.a,e.years); if(!y||y.total>PF_YEARS_CAP) return;
      per.push({t:y.more,txt:(PF_SHORT[m]||m)+' '+s.replace('_JPY','')+(y.more>0?' あと約'+_pfYears(y.more)+'年'
        :' 件数は足りている（前半・後半の向きの一致待ち）')});
    });
  });
  per.sort(function(a,b){return a.t-b.t;});
  // 3年検証（上位足など LONG_WINDOWS のモード）
  var longHtml='';
  Object.keys(bt.long||{}).forEach(function(m){
    var l=_pfLong(bt,m); if(!l) return;
    var cell=function(row,bold){
      if(!row||!row.all||!row.all.n) return '<td style="opacity:.5">—</td>';
      var v=row.verdict;
      return '<td class="pfc'+(v==='bad'?' pfbad':(v==='good'?' pfgood':''))+(bold?' pfall':'')+'">'
        +_pf(row.all.avg_r,2)+'<small>前'+_pf((row.first_half||{}).avg_r||0,2)+'</small><small>後'+_pf((row.second_half||{}).avg_r||0,2)+'</small></td>';
    };
    longHtml+='<div class="sec" style="font-size:12px;margin:14px 2px 6px">1b. 3年検証（'+escHtml(PF_SHORT[m]||m)+'・週1回更新）</div>'
      +'<table class="pft pfl"><thead><tr><th></th>'+PF_SYMS.map(function(s){return '<th>'+s.replace('_JPY','')+'</th>';}).join('')
      +'<th>全体</th></tr></thead><tbody><tr><td class="pfm">'+(PF_SHORT[m]||m)+'</td>'
      +PF_SYMS.map(function(s){return cell((l.symbols||{})[s]);}).join('')
      +cell({all:l.all,first_half:l.first_half,second_half:l.second_half,verdict:l.verdict},true)+'</tr></tbody></table>'
      +'<div class="note">実データ約'+_pfYears(l.years_covered||0)+'年（'+(l.days_covered||0)+'日・'+escHtml(l.generated_at||'')+'）。'
      +'判定ルール（先に固定）: '+escHtml(l.rule||'')+'。小さい数字は前半／後半の平均R。</div>';
  });
  if(_pfH5Has(bt)) longHtml=renderYearTable(bt)+renderSessionTable(bt);
  else if(!longHtml) longHtml='<div class="note">3年検証はまだありません（毎週日曜の朝に更新されます）。</div>';
  return longHtml
    +'<div class="sec" style="font-size:12px;margin:14px 2px 6px">1c. 確定までの目安と、実際の取引との照合</div>'
    +'<table class="pft pfx"><thead><tr><th></th><th>検証の平均R</th><th>確定まで</th><th>実取引(9月〜)</th></tr></thead><tbody>'+rows+'</tbody></table>'
    +(per.length?'<div style="margin-top:8px;padding:8px 12px;border:1px solid var(--line);border-radius:9px;font-size:12px;line-height:1.8">⏳ '
      +per.slice(0,6).map(function(x){return escHtml(x.txt);}).join('<br>⏳ ')+'</div>':'')
    +'<div class="note">「確定まで」＝95%区間が0を上回るのに要る件数 (1.96×SD÷平均)² を、1年あたりの件数で割った目安。'
    +'平均とばらつきが今のまま続く前提で、届く確率は五分五分です。建玉の重なりで実際はもう少し長くかかります。'
    +'平均が0以下の欄、'+PF_YEARS_CAP+'年を超える欄は、検証を延ばしても「勝ち確定」は出ません。実取引は記録簿のTP/SLでOCOを再現した値で、'+PF_REAL_MIN_N+'件未満は参考です。</div>';
}

/* ===== 何をやめるか（あなたの実績で、ルールを守っていたらどうだったか） =====
   ルールは先に決めた一般的なもの（ここで何通りも試して良かったものを選ぶと、過去に合わせるだけになる）。
   お金の差は【円】で出す（実際に減った・増えたのは円なので）。 */
var PF_ROLLOVER_H=[6,7];     // 早朝のロールオーバー。スプレッドが普段の10倍前後に開く
var PF_TILT_LOSSES=2;        // 同じ日に何連敗したらその日をやめるか
var PF_MAX_PER_DAY=5;        // 1日に何回まで
function _pfDay(d){ return d?new Date(d.getTime()+9*3600e3).toISOString().slice(0,10):''; }
function _pfOpenKnown(x){ return x.openSrc==='gmo'||x.elSrc==='entrylog'||(x.opened_at&&x.closed_at&&x.opened_at!==x.closed_at); }
/* 取引ごとに「その日何回目か」「その日の直前が何連敗だったか」を付ける。
   連敗は、この取引を建てる前に決済が済んでいたものだけで数える（後から知った結果は使わない）。 */
function pfBehaviorFlags(t){
  var rows=t.map(function(x,i){
    var o=_tOpen(x)||_tJst(x.closed_at||''), c=_tJst(x.closed_at||'')||o;
    return {i:i, x:x, o:o?o.getTime():(x.ts||0), c:c?c.getTime():(x.ts||0), day:_pfDay(o||(x.ts?new Date(x.ts):null))};
  }).sort(function(a,b){return a.o-b.o;});
  var byDay={}, flags=t.map(function(){return {nth:0, streak:0};});
  rows.forEach(function(r){
    var prev=byDay[r.day]||(byDay[r.day]=[]);
    flags[r.i].nth=prev.length+1;
    var done=prev.filter(function(p){return p.c<=r.o;}).sort(function(a,b){return a.c-b.c;});
    var s=0; for(var k=done.length-1;k>=0;k--){ if((+done[k].x.yen||0)<0) s++; else break; }
    flags[r.i].streak=s;
    prev.push(r);
  });
  return flags;
}
function pfRules(){
  return [
    {id:'offpair', label:'アプリが計算していないペアをやめる',
     test:function(x){ return !!x.pair&&COVERED_PAIRS.indexOf(x.pair)<0; }, basis:'判定材料が一切無い通貨'},
    {id:'scalp', label:'スキャルをやめる', test:function(x){ return _pfMode(x)==='scalp'; }, bt:'scalp'},
    {id:'daylowadx', label:'デイでADX40未満は見送る',
     test:function(x){ return _pfMode(x)==='day'&&x.adx!=null&&x.adx!==''&&+x.adx<40; }, bt:'dayadx'},
    {id:'counter', label:'上位足と逆行する取引をやめる', test:function(x){ return /逆行/.test(String(x.mtf||'')); }},
    {id:'rollover', label:'早朝6〜8時（ロールオーバー）に建てない',
     test:function(x){ var h=_tHour(_tOpen(x)); return _pfOpenKnown(x)&&h!=null&&PF_ROLLOVER_H.indexOf(h)>=0; },
     basis:'スプレッドが普段の10倍前後に開く時間帯'},
    {id:'news', label:'重要指標の前後に建てない',
     test:function(x){ return x.newsNear===true||x.newsNear===1||x.newsNear==='true'; }},
    {id:'tilt', label:'同じ日に'+PF_TILT_LOSSES+'連敗したら、その日はやめる',
     test:function(x,f){ return f.streak>=PF_TILT_LOSSES; }},
    {id:'over', label:'1日'+(PF_MAX_PER_DAY+1)+'回目以降はやめる',
     test:function(x,f){ return f.nth>PF_MAX_PER_DAY; }}
  ];
}
function _pfMeanCI(vals){
  var n=vals.length; if(!n) return null;
  var m=vals.reduce(function(a,b){return a+b;},0)/n;
  var sd=n>1?Math.sqrt(vals.reduce(function(a,v){return a+(v-m)*(v-m);},0)/(n-1)):0;
  var se=n>1?sd/Math.sqrt(n):Infinity;
  return {n:n, mean:m, lo:m-1.96*se, hi:m+1.96*se};
}
/* 1年検証での裏付け（あれば）。 */
function _pfRuleBacking(r,bt){
  if(!bt||!bt.modes) return null;
  if(r.bt==='scalp'){
    var a=_pfAdvice(bt,'scalp',null); if(!a) return null;
    return {ok:pfVerdict(a)==='bad', text:'1年検証 '+_pf(a.avg_r)+'R（区間 '+_pf(a.ci_lo)+'〜'+_pf(a.ci_hi)+'）'};
  }
  if(r.bt==='dayadx'){
    var ev=pfFilterEvidence(bt,'day').filter(function(f){return f.name==='ADX40以上';})[0];
    if(!ev) return null;
    return {ok:true, text:'1年検証 ADX40以上 前半'+_pf(ev.h1.avg_r)+'R・後半'+_pf(ev.h2.avg_r)
      +'R ⇔ 絞らない '+_pf(ev.b1.avg_r)+'R・'+_pf(ev.b2.avg_r)+'R'};
  }
  return null;
}
function pfRuleWhatIf(t,bt){
  var flags=pfBehaviorFlags(t);
  var total=t.reduce(function(a,x){return a+(+x.yen||0);},0);
  var res=pfRules().map(function(r){
    var hit=[]; t.forEach(function(x,i){ if(r.test(x,flags[i])) hit.push(i); });
    var ys=hit.map(function(i){return +t[i].yen||0;});
    var ci=_pfMeanCI(ys);
    var rs=hit.map(function(i){return _tradeR(t[i]);}).filter(function(v){return v!=null&&isFinite(v);});
    var net=ys.reduce(function(a,b){return a+b;},0);
    var back=_pfRuleBacking(r,bt);
    var verdict=!hit.length?'none':(hit.length<5?'few':(net>=0?'keep':(ci&&ci.hi<0?'stop':'maybe')));
    return {id:r.id, label:r.label, basis:r.basis||'', idx:hit, n:hit.length, net:net, ci:ci,
            wins:ys.filter(function(v){return v>0;}).length,
            avgR:rs.length>=Math.max(5,hit.length*0.6)?rs.reduce(function(a,b){return a+b;},0)/rs.length:null,
            back:back, verdict:verdict,
            // 採用してよいか：あなたの実績でマイナス、かつ（偶然でない or 1年検証の裏付け or 構造的に根拠がある）
            adopt:(net<0&&hit.length>0&&(verdict==='stop'||(back&&back.ok)||r.id==='offpair'))};
  });
  var drop={}; res.forEach(function(r){ if(r.adopt) r.idx.forEach(function(i){drop[i]=1;}); });
  var kept=t.filter(function(x,i){return !drop[i];});
  return {rules:res, total:total, n:t.length,
          after:kept.reduce(function(a,x){return a+(+x.yen||0);},0), dropped:Object.keys(drop).length};
}
function renderRuleWhatIf(){
  var el=document.getElementById('whatif'); if(!el) return;
  var t=loadTrades();
  if(t.length<10){ el.innerHTML='<div class="note">取引が10件以上たまると出ます（現在'+t.length+'件）。GMOの約定履歴CSVを取り込んでください。</div>'; return; }
  var w=pfRuleWhatIf(t,BT_CACHE);
  var yen=function(v){return (v>=0?'+':'')+Math.round(v).toLocaleString()+'円';};
  var vlab={stop:'✅ 負けは偶然ではない', maybe:'△ マイナスだが偶然の範囲', keep:'— やめると勝ち分を捨てる', few:'件数不足', none:'該当なし'};
  var rows=w.rules.slice().sort(function(a,b){return a.net-b.net;}).map(function(r){
    return '<tr'+(r.adopt?' style="background:#141b24"':'')+'><td style="text-align:left">'+(r.adopt?'★ ':'')+escHtml(r.label)
      +(r.basis?'<br><span style="font-size:10px;opacity:.7">'+escHtml(r.basis)+'</span>':'')
      +(r.back?'<br><span style="font-size:10px;opacity:.7">'+r.back.text+'</span>':'')+'</td>'
      +'<td>'+r.n+'</td><td>'+(r.n?Math.round(r.wins/r.n*100)+'%':'—')+'</td>'
      +'<td class="'+(r.net<0?'bad':(r.net>0?'good':''))+'">'+(r.n?yen(r.net):'—')
      +(r.avgR!=null?'<br><span style="font-size:10px;opacity:.75">'+_pf(r.avgR,2)+'R/回</span>':'')+'</td>'
      +'<td style="font-size:11px">'+vlab[r.verdict]+'</td></tr>';
  }).join('');
  var gain=w.after-w.total;
  var head=w.dropped
    ? '<div style="padding:10px 12px;border:1px solid '+(gain>0?'var(--up)':'var(--line)')+';border-radius:9px;font-size:12.5px;line-height:1.85;margin-bottom:8px">'
      +'★のルールだけ守っていたら：純損益 <b>'+yen(w.total)+'</b> → <b class="'+(w.after>=0?'good':'bad')+'">'+yen(w.after)+'</b>'
      +'（<b class="'+(gain>=0?'good':'bad')+'">'+yen(gain)+'</b>・'+w.dropped+'件を見送り）<br>'
      +'<span style="font-size:11px;opacity:.8">★＝あなたの実績でマイナス、かつ「負けが偶然でない」か「1年検証の裏付けがある」か「判定材料が無い通貨」のもの。'
      +'あなたの結果を見て選んだぶん実際より良く見えます。1年検証の裏付けがあるものほど、この先も効きやすいルールです。</span></div>'
    : '<div class="note">いまの実績では、やめて確実に得をするルールは見つかりませんでした。</div>';
  el.innerHTML=head+'<table><thead><tr><th>ルール</th><th>該当</th><th>勝率</th><th>その取引の損益</th><th>読み方</th></tr></thead>'
    +'<tbody>'+rows+'</tbody></table>'
    +'<div class="note">「その取引の損益」がマイナスなら、そのルールを守っていればその分だけ減らずに済んだ、という意味です。'
    +'判定は損益の平均の95%区間で出しています（件数が少ないと区間が広がり、ほとんどが「偶然の範囲」になります）。<br>'
    +'ADX・上位足・指標の3つは記録簿（アプリで建てた取引）にしか残りません。「🧠 記録簿を取込」で埋まります。'
    +'時間帯と連敗・回数は、建てた時刻が分かる取引だけで数えています。</div>';
}

/* ===== いくら張るか（資金シミュレーション） =====
   1回ごとに「資金 × リスク% × その回のR」だけ増減させ、これを何千通りも繰り返す。
   期待値がマイナスなら、リスクを上げるほど早く減る。プラスでも張りすぎると
   途中の落ち込みで退場する。その両方を、同じ土台で数字にする。 */
function pfRng(seed){ var a=seed>>>0; return function(){ a|=0; a=a+0x6D2B79F5|0; var t=Math.imul(a^a>>>15,1|a);
  t=t+Math.imul(t^t>>>7,61|t)^t; return ((t^t>>>14)>>>0)/4294967296; }; }
/* 1年検証の集計（勝率・平均R・コスト）から、平均と勝率が一致する2点分布を作る。
   負けはSL（−1R）＋往復コスト。1回ごとの結果は手元に無いので近似。 */
function pfTwoPoint(a){
  if(!a||!a.n) return null;
  var p=a.winrate/100, loss=-(1+(a.cost_r||0));
  if(!(p>0&&p<1)) return null;
  var win=(a.avg_r-(1-p)*loss)/p;
  return {p:p, win:win, loss:loss, draw:function(u){ return u<p?win:loss; }};
}
function pfOwnSampler(){
  var rs=loadTrades().map(_tradeR).filter(function(v){return v!=null&&isFinite(v);})
    .map(function(v){ return Math.max(-3,Math.min(6,v)); });   // SL幅の代用値による極端な値を丸める
  if(rs.length<30) return {n:rs.length};
  var m=rs.reduce(function(a,b){return a+b;},0)/rs.length;
  var sd=Math.sqrt(rs.reduce(function(a,v){return a+(v-m)*(v-m);},0)/(rs.length-1)), se=sd/Math.sqrt(rs.length);
  return {n:rs.length, mean:m, lo:m-1.96*se, hi:m+1.96*se,
          draw:function(u){ return rs[Math.min(rs.length-1,Math.floor(u*rs.length))]; }};
}
function pfSimulate(draw, riskPct, trades, paths, seed){
  var rnd=pfRng(seed||20260925), fin=[], dd30=0, half=0, loss=0;
  for(var k=0;k<paths;k++){
    var c=1, peak=1, mdd=0;
    for(var i=0;i<trades;i++){
      c*=1+draw(rnd())*riskPct/100; if(c<=0){ c=0; mdd=1; break; }
      if(c>peak) peak=c; else { var d=1-c/peak; if(d>mdd) mdd=d; }
    }
    fin.push(c); if(mdd>=0.3) dd30++; if(c<=0.5) half++; if(c<1) loss++;
  }
  fin.sort(function(a,b){return a-b;});
  var q=function(p){ return fin[Math.min(fin.length-1,Math.floor(p*fin.length))]; };
  return {p10:q(0.1), p50:q(0.5), p90:q(0.9), pLoss:loss/paths, pDD30:dd30/paths, pHalf:half/paths};
}
function pfDefaultFreq(src){
  if(src!=='own') return MODE_TRADES_PER_MONTH[src.slice(3)]||20;
  var t=loadTrades(), now=Date.now(), n=t.filter(function(x){ var d=_tJst(x.closed_at||''); var ms=d?d.getTime():(x.ts||0); return now-ms<=60*86400e3; }).length;
  // 直近60日に取引が無ければ（久しぶりに開いた等）、上位足フォローの実測頻度を仮に置く
  return n?Math.max(1,Math.round(n/2)):(MODE_TRADES_PER_MONTH.mtf||15);
}
function pfSrcChanged(){ var s=document.getElementById('mcsrc'), f=document.getElementById('mcfreq'); if(s&&f) f.value=pfDefaultFreq(s.value); }
function runMonteCarlo(){
  var el=document.getElementById('mcout'); if(!el) return;
  var src=($('#mcsrc')||{}).value||'own', risk=parseFloat(($('#mcrisk')||{}).value)||1;
  var freq=parseInt(($('#mcfreq')||{}).value,10)||pfDefaultFreq(src), mon=parseInt(($('#mcmon')||{}).value,10)||12;
  var cap=parseFloat(($('#cap')||{}).value)||10000;
  var trades=Math.min(5000,freq*mon), draw, desc, und=false, slTyp=null;
  if(src==='own'){
    var o=pfOwnSampler();
    if(!o.draw){ el.innerHTML='<div class="note warn">R（損益÷SL幅）が分かる取引が30件以上必要です（現在'+o.n+'件）。1年検証を選ぶか、記録簿を取り込んでください。</div>'; return; }
    draw=o.draw; desc='あなたの実績 '+o.n+'件（平均 '+_pf(o.mean,3)+'R）から無作為に引き直し';
    und=(o.lo<0&&o.hi>0);
    var sls=loadTrades().map(_slOf).filter(function(v){return v!=null;}).sort(function(a,b){return a-b;});
    if(sls.length) slTyp=sls[Math.floor(sls.length/2)];
  }else{
    var a=_pfAdvice(BT_CACHE,src.slice(3),null), tp=pfTwoPoint(a);
    if(!tp){ el.innerHTML='<div class="note warn">1年検証がまだ読み込まれていません。「🧠 記録簿を取込」を押してください。</div>'; return; }
    draw=tp.draw; desc=(MODE_LABEL_T[src.slice(3)]||src)+'の1年検証（勝率'+Math.round(tp.p*100)+'%・平均 '+_pf(a.avg_r)+'R）を近似';
    und=(pfVerdict(a)==='und');
    var sv=PF_SYMS.map(function(sy){return slFallback(src.slice(3),sy);}).filter(function(v){return v>0;});
    if(sv.length) slTyp=sv.reduce(function(a2,b2){return a2+b2;},0)/sv.length;
  }
  var PATHS=2000, r=pfSimulate(draw,risk,trades,PATHS);
  var yen=function(v){ return Math.round(v*cap).toLocaleString()+'円'; };
  // 1,000通貨（最小単位）で張った時のリスク%。これより小さいリスクは実際には選べない。
  var minRisk=slTyp?LOT_STEP*slTyp*PS/cap*100:0;
  var levels=[0.5,1,2,3,5];
  if(minRisk>0.5&&minRisk<5){ var mr=Math.ceil(minRisk*10)/10; if(levels.indexOf(mr)<0) levels.push(mr); minRisk=mr; }
  levels.sort(function(a,b){return a-b;});
  var scan=levels.map(function(rp){ return {rp:rp, s:pfSimulate(draw,rp,trades,PATHS)}; });
  var ok=scan.filter(function(x){return x.s.pDD30<0.1&&x.rp>=minRisk;});
  var best=ok.length?ok.reduce(function(a,b){return b.s.p50>a.s.p50?b:a;}):null;
  var noEdge=scan.every(function(x){return x.s.p50<1;});
  el.innerHTML='<div class="stat">'
    +'<div class="kpi"><div class="l">'+mon+'か月後（中央値）</div><div class="v '+(r.p50>=1?'up':'dn')+'">'+yen(r.p50)+'</div></div>'
    +'<div class="kpi"><div class="l">悪い方10%</div><div class="v dn">'+yen(r.p10)+'</div></div>'
    +'<div class="kpi"><div class="l">良い方10%</div><div class="v up">'+yen(r.p90)+'</div></div>'
    +'<div class="kpi"><div class="l">元本割れの確率</div><div class="v '+(r.pLoss>0.5?'dn':'')+'">'+Math.round(r.pLoss*100)+'%</div></div>'
    +'<div class="kpi"><div class="l">途中で−30%以上</div><div class="v '+(r.pDD30>0.1?'dn':'')+'">'+Math.round(r.pDD30*100)+'%</div></div>'
    +'<div class="kpi"><div class="l">資金が半分以下</div><div class="v '+(r.pHalf>0.05?'dn':'')+'">'+Math.round(r.pHalf*100)+'%</div></div></div>'
    +'<table style="margin-top:10px"><thead><tr><th>1回のリスク</th><th>中央値</th><th>元本割れ</th><th>−30%以上</th></tr></thead><tbody>'
    +scan.map(function(x){ var no=x.rp<minRisk; return '<tr'+(best&&x.rp===best.rp?' style="font-weight:800"':(no?' style="opacity:.45"':''))+'><td>'+x.rp+'%'+(best&&x.rp===best.rp?' ★':'')+(no?'<br><span style="font-size:10px">1,000通貨では不可</span>':'')+'</td>'
      +'<td class="'+(x.s.p50>=1?'good':'bad')+'">'+yen(x.s.p50)+'</td><td>'+Math.round(x.s.pLoss*100)+'%</td>'
      +'<td class="'+(x.s.pDD30>0.1?'bad':'')+'">'+Math.round(x.s.pDD30*100)+'%</td></tr>'; }).join('')
    +'</tbody></table>'
    +'<div style="margin-top:8px;padding:9px 12px;border:1px solid '+(noEdge?'var(--down)':'var(--line)')+';border-radius:9px;font-size:12.5px;line-height:1.8">'
    +(noEdge?'⛔ <b>どのリスク%でも中央値が元本を下回ります。</b>期待値がマイナスなので、張るほど早く減ります。'
       +'張り方では直りません。上の「どこで戦うか」「何をやめるか」を先に直してください。'
      :(best?'★ 途中で−30%以上になる確率を10%未満に抑えたうえで、中央値が一番大きいのは <b>1回'+best.rp+'%</b> です。'
             +'これより上げても、増え方より途中の落ち込みの方が大きくなります。'
            :(minRisk>0.5?'⚠️ いまの資金では、最小の1,000通貨でも途中で−30%以上になる確率が10%を超えます。資金を増やすか、SL幅の狭いモードでないと安全な大きさで張れません。'
                         :'⚠️ 0.5%でも途中で−30%以上になる確率が10%を超えます。期待値に対して値動きの振れが大きすぎます。')))
    +'</div>'
    +(und&&!noEdge?'<div style="margin-top:8px;padding:9px 12px;border:1px solid var(--down);border-radius:9px;font-size:12.5px;line-height:1.8">'
       +'⚠️ この計算は<b>平均が本当の実力だと仮定</b>しています。元の成績の95%区間は0をまたいでいるので、'
       +'実際の期待値はマイナスの可能性もあります。その場合は上の表の「元本割れ」より悪くなります。</div>':'')
    +(slTyp?(function(){
       return minRisk>risk?'<div style="margin-top:8px;padding:9px 12px;border:1px solid var(--down);border-radius:9px;font-size:12.5px;line-height:1.8">'
         +'⚠️ <b>最小の1,000通貨でも、1回の損失は約'+Math.round(LOT_STEP*slTyp*PS).toLocaleString()+'円</b>（SL幅 約'+slTyp.toFixed(1)+'pips）＝資金の<b>'+minRisk.toFixed(1)+'%</b>です。'
         +'資金'+cap.toLocaleString()+'円では、'+risk+'%で張ることはできません（実際は'+minRisk.toFixed(1)+'%になります）。'
         +'リスクを'+risk+'%に収めるには資金が約'+Math.ceil(LOT_STEP*slTyp*PS/(risk/100)/1000)*1000+'円以上必要です。</div>':'';
     })():'')
    +'<div class="note">'+escHtml(desc)+'・月'+freq+'回×'+mon+'か月＝'+trades+'回を'+PATHS+'通り。資金 '+cap.toLocaleString()+'円（②の値）。'
    +'1回の損益＝資金×リスク%×R で複利計算。1,000通貨単位への丸めとスプレッド拡大時の追加コストは含みません。'
    +'<br>同じ時間帯に同じ方向で複数持つと、実際の振れはこれより大きくなります（4通貨とも対円なので一斉に動く）。</div>';
}
/* ===== 0. 実際の取引の答え合わせ =====
   記録簿（アプリで建てた取引）の建値・TP幅・SL幅でOCOを置いたとして、サーバーが
   1分足でなぞった結果（backtest.json の trade_review）。端末のCSVが無くても月別の成績が出る。
   時間帯は1年検証(session_holdout)と並べ、偶然かどうかを一緒に見られるようにする。 */
var TR_SESS=['欧州(15-21)','NY(21-6)','東京(9-15)','早朝(6-9)'];
function _trRow(lab,v,extra){
  if(!v||!v.n) return '';
  return '<tr><td>'+lab+'</td><td>'+v.n+'</td><td>'+v.winrate+'%</td>'
    +'<td class="'+(v.sum_r>0?'good':(v.sum_r<0?'bad':''))+'"><b>'+_pf(v.sum_r,1)+'R</b></td>'+(extra||'')+'</tr>';
}
function trSessionYear(bt,mode,sess){
  try{ var h=bt.modes[mode].session_holdout;
       return {all:h.all.tp_sl[sess], a:h.first_half.tp_sl[sess], b:h.second_half.tp_sl[sess]}; }catch(e){ return null; }
}
/* 時間帯の成績が、1年検証でも前半・後半の両方で同じ向き（＝偶然ではなさそう）か */
function trSessionVerdict(bt,sess){
  var modes=['day','mtf','swing'], pos=0, neg=0, any=0;
  modes.forEach(function(m){ var y=trSessionYear(bt,m,sess); if(!y||!y.a||!y.b||y.a.n<30||y.b.n<30) return; any++;
    if(y.a.avg_r>0&&y.b.avg_r>0) pos++; else if(y.a.avg_r<0&&y.b.avg_r<0) neg++; });
  return {any:any,pos:pos,neg:neg};
}
function renderTradeReview(bt){
  var el=document.getElementById('tradereview'); if(!el) return;
  bt=bt||BT_CACHE; var rv=bt&&bt.trade_review;
  if(!rv||!rv.all){ el.innerHTML='<div class="note">答え合わせ（毎日05:30に更新）をまだ読み込めていません。「🧠 記録簿を取込」を押してください。</div>'; return; }
  var by=rv.by||{}, months=Object.keys(by.month||{}).sort();
  var mcards=months.map(function(m){ var v=by.month[m]; if(!v.n) return '';
    return '<div class="kpi"><div class="l">'+(+m.slice(5,7))+'月（'+v.n+'件）</div>'
      +'<div class="v '+(v.sum_r>0?'up':'dn')+'">'+_pf(v.sum_r,1)+'R</div>'
      +'<div class="l" style="margin-top:2px">勝率'+v.winrate+'%</div></div>'; }).join('');
  var sessRows=TR_SESS.map(function(k){
    var v=(by.hour||{})[k]; if(!v||!v.n) return '';
    var ys=['day','mtf','swing'].map(function(m){ var y=trSessionYear(bt,m,k); return y&&y.all?((m==='day'?'デ':m==='mtf'?'上':'ス')+_pf(y.all.avg_r,2)):''; }).filter(Boolean).join(' ');
    return _trRow(k,v,'<td style="font-size:10px;opacity:.8">'+(ys||'—')+'</td>');
  }).join('');
  var MODE_JA={day:'デイ',mtf:'上位足',swing:'スイング',scalp:'スキャル',gotobi:'五十日'};
  var mmRows=Object.keys(by.month_mode||{}).sort().map(function(k){ var p=k.split(' ');
    return _trRow((+p[0].slice(5,7))+'月 '+escHtml(MODE_JA[p[1]]||p[1]||''),by.month_mode[k]); }).join('');
  // 降り方の比較（同じ取引・同じ値動き）
  var alt=rv.all.alt_sum_r||{};
  var altTxt='<div style="margin-top:10px;padding:9px 12px;border:1px solid var(--line);border-radius:9px;font-size:12.5px;line-height:1.8">'
    +'<b>損切りのうち '+rv.all.sl_after_run+'件は、一度 +0.5R 以上伸びてから戻っていました。</b><br>'
    +'同じ取引で降り方だけ変えていたら（合計R）：OCOのまま <b>'+_pf(rv.all.sum_r,1)+'R</b>'
    +(alt.be05!=null?' ／ +0.5Rで建値へ <b>'+_pf(alt.be05,1)+'R</b>':'')
    +(alt.be08!=null?' ／ +0.8Rで建値へ <b>'+_pf(alt.be08,1)+'R</b>':'')
    +(alt.trail10!=null?' ／ +1Rから0.5R戻りで利確 <b>'+_pf(alt.trail10,1)+'R</b>':'')
    +'<br><span style="font-size:11px;opacity:.8">件数が少ないので、1年検証（上の「どこで戦うか」の下）と合わせて判断してください。</span></div>';
  var last=(rv.trades||[]).slice(-10).reverse().map(function(x){
    var r=(x.result==='tp'||x.result==='sl')?x.r:x.r_now;
    var tag=x.result==='tp'?'TP':x.result==='sl'?'SL':'保有中';
    return '<tr><td>'+escHtml(String(x.at||'').slice(5))+'</td><td>'+escHtml(String(x.symbol||'').replace('_JPY',''))+' '+escHtml(x.side||'')+'</td>'
      +'<td>'+escHtml(x.mode||'')+'</td><td class="'+(r>0?'good':(r<0?'bad':''))+'">'+tag+' '+(r!=null?_pf(r,2):'')+'</td></tr>';
  }).join('');
  // 9月と10月の差がどこから来たか（時間帯×月）を1行で言う
  var why='';
  try{
    var tm={}; (rv.trades||[]).forEach(function(x){ if(x.result!=='tp'&&x.result!=='sl') return;
      var k=x.month+'|'+x.hour; var a=tm[k]||(tm[k]={n:0,r:0}); a.n++; a.r+=x.r; });
    var line=months.map(function(m){ return (+m.slice(5,7))+'月：'+TR_SESS.map(function(s){ var a=tm[m+'|'+s]; return a?(s.replace(/\(.*/,'')+' '+a.n+'件 '+_pf(a.r,1)+'R'):''; }).filter(Boolean).join('・'); }).join('<br>');
    why='<div style="margin-top:8px;padding:9px 12px;border:1px solid var(--gold);border-radius:9px;font-size:12.5px;line-height:1.8">'
      +'<b>月ごとの時間帯の内訳</b><br>'+line
      +'<br><span style="font-size:11px;opacity:.85">デイのNY時間(21〜6時)は1年検証でも前半・後半とも負けていたので、2026-10-11からこの時間帯のデイの新規合図を止めています。</span></div>';
  }catch(e){}
  el.innerHTML='<div class="stat">'+mcards+'</div>'+why
    +'<div class="sec" style="font-size:11.5px;margin:12px 2px 4px">建てた時間帯（JST）</div>'
    +'<table><thead><tr><th>時間帯</th><th>件数</th><th>勝率</th><th>合計</th><th>1年検証<br><span style="font-weight:400;font-size:9.5px">1回あたりR</span></th></tr></thead><tbody>'+sessRows+'</tbody></table>'
    +'<div class="sec" style="font-size:11.5px;margin:12px 2px 4px">月×モード</div>'
    +'<table><thead><tr><th>月・モード</th><th>件数</th><th>勝率</th><th>合計</th></tr></thead><tbody>'+mmRows+'</tbody></table>'
    +altTxt
    +'<div class="sec" style="font-size:11.5px;margin:12px 2px 4px">直近の取引</div>'
    +'<table><thead><tr><th>日時</th><th>ペア</th><th>モード</th><th>結果R</th></tr></thead><tbody>'+last+'</tbody></table>'
    +'<div class="note">'+escHtml(rv.assumption||'')+'。'+escHtml(rv.generated_at||'')+' 時点。'
    +'1年検証の列は「デ＝デイ／上＝上位足フォロー／ス＝スイング」の、その時間帯に建てた場合の1回あたりR（TPかSLまで持った場合）。</div>';
}
function renderProfitPanels(){
  try{ renderTradeReview(BT_CACHE); }catch(e){ console.warn(e); }
  try{ renderWhereToFight(BT_CACHE); }catch(e){ console.warn(e); }
  try{ renderRuleWhatIf(); }catch(e){ console.warn(e); }
  try{ var f=document.getElementById('mcfreq'); if(f&&!f.value) pfSrcChanged(); }catch(e){}
  try{ var rk=document.getElementById('mcrisk'), r0=document.getElementById('rpct'); if(rk&&!rk.value&&r0) rk.value=r0.value; }catch(e){}
}
try{ renderProfitPanels(); }catch(e){}
