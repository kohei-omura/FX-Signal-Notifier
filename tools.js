const $=s=>document.querySelector(s);
const yen=x=>(x>=0?'+':'')+Math.round(x).toLocaleString()+'円';
const PS=0.01;
var CSV_GMO=null;
function _detectGMO(head){
  if(!head||!head.length) return null;
  var idx=function(name){ return head.findIndex(function(h){ return h&&h.indexOf(name)>=0; }); };
  var d=idx('約定日時'), p=idx('銘柄名'), sd=idx('売買区分'), pl=idx('実現損益');
  if(d<0||p<0||sd<0||pl<0) return null;
  return {date:d, pair:p, side:sd, pnl:pl,
          qty:idx('約定数量'), px:idx('約定単価'), entry:idx('建単価'), kind:idx('取引区分')};
}
function _scanDateCol(rows,head){
  if(!rows||!rows.length) return -1;
  var n=Math.min(rows.length,20), best=-1, bestHit=0;
  var cols=(head&&head.length)?head.length:(rows[0]?rows[0].length:0);
  for(var c=0;c<cols;c++){
    var hit=0;
    for(var r=0;r<n;r++){ if(rows[r]&&rows[r][c]&&_parseAnyDate(rows[r][c])) hit++; }
    if(hit>bestHit){ bestHit=hit; best=c; }
  }
  return (bestHit>=Math.max(1,Math.floor(n*0.6)))?best:-1;
}
function _parseAnyDate(v){
  if(v==null) return null;
  var t=String(v).trim(); if(!t) return null;
  var m=t.match(/(\d{4})[\/\-年.](\d{1,2})[\/\-月.](\d{1,2})(?:[日]?)(?:[ T　]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?/);
  if(!m) return null;
  var y=+m[1],mo=+m[2],d=+m[3],hh=(m[4]!=null?+m[4]:0),mi=(m[5]!=null?+m[5]:0);
  if(!(y>1990&&mo>=1&&mo<=12&&d>=1&&d<=31)) return null;
  var ms=Date.UTC(y,mo-1,d,hh-9,mi);   // JST入力として扱う
  var pad=function(n){return (n<10?'0':'')+n;};
  return {ms:ms, jst:y+'-'+pad(mo)+'-'+pad(d)+' '+pad(hh)+':'+pad(mi)+' JST'};
}
/* ===== 日時・時間帯ヘルパー（バックテスト分析用） ===== */
function _tJst(str){ if(!str)return null;
  var m=String(str).match(/(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if(!m)return null; return new Date(Date.UTC(+m[1],+m[2]-1,+m[3],+m[4]-9,+m[5])); }
function _tMs(x){ var d=_tJst(x.closed_at||''); if(d)return d.getTime(); return x.ts||0; }
function _tOpen(x){ return _tJst(x.opened_at||'')||null; }
/* Date → "YYYY-MM-DD HH:MM JST"（_tJstが読み戻せる形式） */
function _fmtJst(d){
  if(!d) return '';
  var j=new Date(d.getTime()+9*3600e3), p=function(n){return (n<10?'0':'')+n;};
  return j.getUTCFullYear()+'-'+p(j.getUTCMonth()+1)+'-'+p(j.getUTCDate())+' '+p(j.getUTCHours())+':'+p(j.getUTCMinutes())+' JST';
}
function _tHour(d){ return d?(new Date(d.getTime()+9*3600e3)).getUTCHours():null; }
function _tWd(d){ return d?['日','月','火','水','木','金','土'][(new Date(d.getTime()+9*3600e3)).getUTCDay()]:''; }
function _tSess(h){ if(h==null)return ''; if(h>=8&&h<15)return '東京'; if(h>=15&&h<21)return 'ロンドン'; if(h>=21||h<6)return 'ニューヨーク'; return 'オセアニア'; }
function _tHold(x){ var o=_tOpen(x),c=_tJst(x.closed_at||''); return (o&&c)?Math.max(0,Math.round((c-o)/60000)):''; }
function _scoreBand(v){ if(v==null||v==='')return ''; v=+v;
  if(v>=80)return '80%以上'; if(v>=65)return '65-79%'; if(v>=50)return '50-64%'; if(v>=35)return '35-49%'; return '35%未満'; }
/* ============ ① トレード記録 ============ */
function loadTrades(){try{return JSON.parse(localStorage.getItem('fxnavi_trades'))||[]}catch(e){return[]}}
function saveTrades(t){localStorage.setItem('fxnavi_trades',JSON.stringify(t));}
function addTrade(){
  const y=parseFloat($('#jy').value); if(isNaN(y)){alert('損益(円)を入力してください');return;}
  const mk=($('#jmark')?$('#jmark').value:'')||'';
  const t=loadTrades(); t.push({pair:$('#jp').value,side:$('#js').value,yen:y,ts:Date.now(),mark:mk}); saveTrades(t); $('#jy').value=''; renderJournal();
}
function importPaste(){
  const lines=$('#jpaste').value.split('\n').map(s=>s.trim()).filter(Boolean);
  const t=loadTrades(); let added=0;
  for(const ln of lines){
    const pm=ln.match(PAIR_RE); const pair=pm?(pm[1].toUpperCase()+'/JPY'):$('#jp').value;
    let side; if(/売り|売/.test(ln))side='売り'; else if(/買い|買/.test(ln))side='買い'; else side=$('#js').value;
    const cleaned=ln.replace(PAIR_RE,' ').replace(/\d{1,4}\.\d+/g,' ');
    const nm=cleaned.match(/-?\d{1,3}(?:,\d{3})+|-?\d+/);
    if(!nm)continue; const y=parseInt(nm[0].replace(/,/g,''),10); if(isNaN(y))continue;
    var _rec={pair:pair,side:side,yen:y,ts:Date.now()};
    var _d=_parseAnyDate(ln);
    if(_d){ _rec.ts=_d.ms; _rec.closed_at=_d.jst; _rec.opened_at=_d.jst; }
    if(_d){
      var _pk=[_rec.closed_at,_rec.pair,_rec.yen,''].join('|');
      if(!window.__pasteSeen){ window.__pasteSeen=new Set(t.map(function(x){return [x.closed_at||x.ts||'',x.pair||'',x.yen,(x.entry!=null?x.entry:'')].join('|');})); }
      if(window.__pasteSeen.has(_pk)){ continue; }
      window.__pasteSeen.add(_pk);
    }
    t.push(_rec); added++;
  }
  if(!added){alert('数字が見つかりません');return;}
  saveTrades(t); $('#jpaste').value=''; $('#pastebox').style.display='none'; renderJournal();
}
function clearTrades(){if(confirm('記録を全削除しますか？')){saveTrades([]);renderJournal();}}
/* ===== 取込方式：CSV / iPhone文字貼付 / アプリ決済 ===== */
const PAIR_RE=/(USD|EUR|GBP|AUD|NZD|CAD|CHF|TRY|ZAR|MXN|HUF|SEK)\/?JPY/i;
function _intTok(t){t=(t||'').replace(/[^\d,+-]/g,'');if(/^[+-]?\d{1,3}(,\d{3})+$/.test(t)||/^[+-]?\d+$/.test(t))return parseInt(t.replace(/,/g,''),10);return NaN;}
function toggleBox(id){const el=document.getElementById(id);el.style.display=(el.style.display==='none'||!el.style.display)?'block':'none';}

/* ---- A. CSV取込（Shift_JIS自動判定・列マッピング） ---- */
let CSV_ROWS=null,CSV_HEAD=null;
function readCSVFile(file){return new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>{const buf=r.result;let txt='';
  try{txt=new TextDecoder('utf-8',{fatal:false}).decode(buf);}catch(e){}
  if(!txt||(txt.match(/\uFFFD/g)||[]).length>3){try{txt=new TextDecoder('shift_jis').decode(buf);}catch(e){}}
  res(txt);};r.onerror=()=>rej(new Error('読込失敗'));r.readAsArrayBuffer(file);});}
function parseCSV(text){
  text=(text||'').replace(/^\uFEFF/,'');
  const rows=[];let i=0,f='',row=[],q=false;
  while(i<text.length){const c=text[i];
    if(q){ if(c==='"'){ if(text[i+1]==='"'){f+='"';i++;} else q=false; } else f+=c; }
    else { if(c==='"')q=true; else if(c===','){row.push(f);f='';} else if(c==='\n'){row.push(f);rows.push(row);row=[];f='';} else if(c!=='\r')f+=c; }
    i++;
  }
  if(f.length||row.length){row.push(f);rows.push(row);}
  return rows.filter(r=>r.some(x=>(x||'').trim()!==''));
}
function guessCol(head,keys){for(const k of keys){const i=head.findIndex(h=>h&&h.indexOf(k)>=0);if(i>=0)return i;}return -1;}
function csvIngest(txt){
  const msg=$('#impmsg');
  const rows=parseCSV(txt);
  if(rows.length<2){msg.innerHTML='<span class="warn">データ行が見つかりません（1行目=見出し、2行目以降=データ）。</span>';return;}
  CSV_HEAD=rows[0].map(s=>(s||'').trim());CSV_ROWS=rows.slice(1);
  const opts=CSV_HEAD.map((h,i)=>`<option value="${i}">${(h||('列'+(i+1))).slice(0,16)}</option>`).join('');
  ['cPnl','cPair','cSide','cDate','cOpen'].forEach(id=>{var e=$('#'+id); if(e) e.innerHTML='<option value="-1">（なし）</option>'+opts;});
  $('#cPnl').value=guessCol(CSV_HEAD,['決済損益','実現損益','約定損益','売買損益','損益']);
  CSV_GMO=_detectGMO(CSV_HEAD);
  if($('#cDate')){
    var di=CSV_GMO?CSV_GMO.date:guessCol(CSV_HEAD,['決済日時','決済約定日時','約定日時','決済時刻','決済日','取引日時','日時','日付','時刻','Date','date']);
    if(di<0) di=_scanDateCol(CSV_ROWS,CSV_HEAD);
    $('#cDate').value=di;
  }
  if(CSV_GMO){
    if($('#cPnl')) $('#cPnl').value=CSV_GMO.pnl;
    if($('#cPair')) $('#cPair').value=CSV_GMO.pair;
    if($('#cSide')) $('#cSide').value=CSV_GMO.side;
    if($('#cInvert')) $('#cInvert').checked=true;   // GMOの決済行は反対売買
  }
  if($('#cOpen')){
    var oi=guessCol(CSV_HEAD,['新規約定日時','建玉日時','新規日時','エントリー日時','建日時']);
    $('#cOpen').value=oi;
  }
  /* ★GMOとして認識済みの場合、ここで上書きしない。
     旧版は下の2行を無条件に実行しており、guessColが-1を返すとGMOの正しい列指定が
     「（なし）」に戻ってしまう危険があった。 */
  if(!CSV_GMO){
    var _pi=guessCol(CSV_HEAD,['通貨ペア','通貨対','銘柄','シンボル','通貨']);
    var _si=guessCol(CSV_HEAD,['売買区分','売買','取引区分','売り買い']);
    $('#cPair').value=_pi;
    $('#cSide').value=_si;
  }
  $('#csvmap').style.display='block';$('#csvpastebox').style.display='none';
  if(CSV_GMO){
    msg.innerHTML='<span class="good">GMOクリック証券（FXネオ 約定履歴）を自動認識しました。'
      +CSV_ROWS.length+'行を読込・列は自動設定済みです。「この設定で取り込む」を押してください。</span>';
  }else{
    /* 列を自動認識できない＝想定と違うCSVの可能性が高い。無言で（なし）を並べると
       そのまま取り込んでデータを壊すので、何が起きているかを明示する。 */
    var _pnlOK=(+$('#cPnl').value>=0);
    msg.innerHTML='<span class="warn">⚠️ GMOの「約定履歴」形式として認識できませんでした（'+CSV_ROWS.length+'行を読込）。</span>'
      +'<br>先頭の列名: '+CSV_HEAD.slice(0,5).map(function(h){return h||'(空)';}).join(' / ')
      +'<br>GMOの<b>約定履歴</b>CSV（「約定日時」「取引区分」「銘柄名」「実現損益（円貨）」などの列を持つもの）をご確認ください。'
      +'注文履歴・入出金履歴など別の種類だと列が合いません。'
      +(_pnlOK?'':'<br><span class="warn">損益の列が特定できていません。このまま取り込むとデータが壊れるため、手動で列を選ぶか、正しいCSVを読み込んでください。</span>');
  }
}
async function csvLoad(file){
  if(!file)return;const msg=$('#impmsg');msg.textContent='CSV読込中…';
  try{ const txt=await readCSVFile(file); csvIngest(txt); }
  catch(e){msg.innerHTML='<span class="warn">CSV読込失敗: '+e.message+'</span>';}
  finally{const f=$('#csvfile');if(f)f.value='';}
}
function csvPaste(){
  const txt=$('#csvpaste').value||'';
  if(!txt.trim()){alert('CSVの中身を貼り付けてください');return;}
  try{ csvIngest(txt); }catch(e){$('#impmsg').innerHTML='<span class="warn">読込失敗: '+e.message+'</span>';}
}
/* 損益セルの正規化。以下をすべて許容する：
   全角数字（－１２３４）／カンマ区切り（-1,234）／会計表記の▲△／全角カンマ読点／
   括弧書きのマイナス（(1,234)＝-1234）／通貨記号・単位（¥1,234円） */
function numFromCell(s){
  if(s==null)return NaN;
  let m=(''+s)
    // 全角英数字・記号を半角へ
    .replace(/[０-９]/g,function(c){return String.fromCharCode(c.charCodeAt(0)-0xFEE0);})
    .replace(/[．－＋（），]/g,function(c){return {'．':'.','－':'-','＋':'+','（':'(','）':')','，':','}[c];})
    .replace(/[‐‑‒–—―ー−]/g,'-')      // 各種ダッシュ・長音をマイナス扱い
    .replace(/[▲△]/g,'-')             // 会計表記のマイナス
    .replace(/[、]/g,',');
  const paren=/^\s*\(.*\)\s*$/.test(m); // 括弧書きはマイナス
  m=m.replace(/[^\d.,+-]/g,'').replace(/,/g,'');
  if(!m||m==='-'||m==='+'||m==='.')return NaN;
  let v=parseFloat(m);
  if(isNaN(v))return NaN;
  if(paren&&v>0)v=-v;
  return Math.round(v);
}
/* ===== GMO CSVから「本当のエントリー時刻」を復元する =====
   GMOの決済行には約定日時（＝決済時刻）しか無く、エントリー時刻の列が無い。
   そのため従来は決済時刻をエントリー時刻の代用にしており、
   「時間帯別（エントリー時刻）」「セッション別」「マーク別」がすべて“決済時点”の集計になっていた。
   （実データでは保有中央値30分・32%が60分超のため、時台が大きくズレる）
   GMOのCSVには新規行も含まれるので、決済行の「建単価」と一致する新規行の「約定単価」を
   時系列で照合すればエントリー時刻を復元できる（実データ376件で100%照合できることを確認済み）。 */
function buildGmoOpenMap(rows, g){
  if(!g || g.kind<0 || g.px<0 || g.entry<0) return null;
  var opens={};   // "pair|price" -> [{t:Date, used:false}]
  rows.forEach(function(r){
    if(!r||!r.length) return;
    var kind=String(r[g.kind]||'');
    if(kind.indexOf('新規')<0) return;
    var pd=_parseAnyDate(r[g.date]); if(!pd) return;
    var d=new Date(pd.ms);
    var key=String(r[g.pair]||'').trim()+'|'+String(r[g.px]||'').trim();
    (opens[key]=opens[key]||[]).push({t:d,used:false});
  });
  Object.keys(opens).forEach(function(k){ opens[k].sort(function(a,b){return a.t-b.t;}); });
  return opens;
}
/* 決済行に対応する新規行の時刻を1つ取り出す（同値建てが複数ある場合は古い方から消費） */
function takeGmoOpen(opens, pair, entryPx, closeDate){
  if(!opens) return null;
  var arr=opens[String(pair||'').trim()+'|'+String(entryPx||'').trim()];
  if(!arr) return null;
  var pick=null;
  for(var i=0;i<arr.length;i++){
    if(arr[i].used) continue;
    if(closeDate && arr[i].t>closeDate) break;   // 決済より後の新規は対象外
    pick=arr[i];
  }
  if(!pick) return null;
  pick.used=true;
  return pick.t;
}
function csvImport(){
  if(!CSV_ROWS){alert('先にCSVを読み込んでください');return;}
  const pi=+$('#cPnl').value,ai=+$('#cPair').value,si=+$('#cSide').value,inv=$('#cInvert').checked;
  if(pi<0){alert('損益の列を選んでください');return;}
  const t=loadTrades();let added=0,dup=0;
  // GMO形式なら新規行を索引化して、決済行のエントリー時刻を復元できるようにする
  var GMO_OPENS=CSV_GMO?buildGmoOpenMap(CSV_ROWS,CSV_GMO):null;
  var _openFixed=0;
  // 重複防止: 決済日時+ペア+損益+建値 を一意キーにする
  const csvKey=function(x){ return [x.closed_at||x.ts||'',x.pair||'',x.yen,(x.entry!=null?x.entry:''),(x.exit!=null?x.exit:''),(x.lot!=null?x.lot:'')].join('|'); };
  const seen=new Set(t.map(csvKey));
  for(const r of CSV_ROWS){
    const y=numFromCell(r[pi]);
    if(isNaN(y)) continue;                    // 数値でない行（見出し・空行）は除外
    /* 損益0の扱い：旧版は「0＝新規行」とみなして一律スキップしていたが、
       GMOのCSVには「建単価＝約定単価」で損益ちょうど0円になる同値決済が実在し（例 8/10 AUD/JPY）、
       正当な決済が1件失われて件数が合わなくなっていた。
       新規行は建単価が空なので、建単価の有無で判別する。判別できない形式のみ従来どおり0をスキップ。 */
    if(y===0){
      var _entryCol=(CSV_GMO&&CSV_GMO.entry>=0)?String(r[CSV_GMO.entry]||'').trim():'';
      if(!_entryCol) continue;                // 建単価が無い＝新規行 → スキップ
    }
    let pair=$('#jp').value; if(ai>=0&&r[ai]){const pm=(''+r[ai]).toUpperCase().match(PAIR_RE);pair=pm?(pm[1]+'/JPY'):(''+r[ai]).trim();}
    let side='-'; if(si>=0&&r[si]){const sv=''+r[si];let s=/売/.test(sv)?'売り':(/買/.test(sv)?'買い':'-');if(inv&&s!=='-')s=(s==='売り'?'買い':'売り');side=s;}
    var rec={pair:pair,side:side,yen:y,ts:Date.now()};
    var di=($('#cDate')? +$('#cDate').value : -1), oi=($('#cOpen')? +$('#cOpen').value : -1);
    if(di>=0&&r[di]){ var cd=_parseAnyDate(r[di]); if(cd){ rec.ts=cd.ms; rec.closed_at=cd.jst; } }
    if(oi>=0&&r[oi]){ var od=_parseAnyDate(r[oi]); if(od){ rec.opened_at=od.jst; } }
    if(CSV_GMO){
      var _q=(CSV_GMO.qty>=0)?numFromCell(r[CSV_GMO.qty]):NaN;
      var _px=(CSV_GMO.px>=0)?parseFloat(String(r[CSV_GMO.px]).replace(/[^0-9.\-]/g,'')):NaN;
      var _en=(CSV_GMO.entry>=0)?parseFloat(String(r[CSV_GMO.entry]).replace(/[^0-9.\-]/g,'')):NaN;
      if(!isNaN(_q)) rec.lot=_q;
      if(!isNaN(_px)) rec.exit=_px;
      if(!isNaN(_en)) rec.entry=_en;
      if(!isNaN(_px)&&!isNaN(_en)){
        var dir=(rec.side==='買い')?1:((rec.side==='売り')?-1:0);
        if(dir) rec.pips=Math.round(((_px-_en)/0.01)*dir*10)/10;
      }
    }
    /* ★エントリー時刻の復元。
       GMOのCSVなら、建単価と一致する新規行を照合して「本当のエントリー時刻」を入れる。
       これが無いと、時間帯別・セッション別・マーク別が“決済時点”の集計になり意味を失う。 */
    if(!rec.opened_at&&CSV_GMO&&GMO_OPENS&&rec.entry!=null){
      var _od=takeGmoOpen(GMO_OPENS,r[CSV_GMO.pair],r[CSV_GMO.entry],(rec.closed_at?_tJst(rec.closed_at):null));
      if(_od){ rec.opened_at=_fmtJst(_od); rec.openSrc='gmo'; _openFixed++; }
    }
    // それでも分からない場合のみ、決済日時を代用する（近似・精度は落ちる）
    if(!rec.opened_at&&rec.closed_at){ rec.opened_at=rec.closed_at; rec.openSrc='approx'; }
    var _k=csvKey(rec);
    if(seen.has(_k)){ dup++; continue; }     // 同じ取引は取り込まない
    seen.add(_k);
    t.push(rec);added++;
  }
  if(!added){
    if(dup){ $('#csvmap').style.display='none'; CSV_ROWS=null;
      $('#impmsg').innerHTML='<span class="good">すべて取込済みでした（重複 '+dup+' 件をスキップ）。二重登録はされていません。</span>';
      renderJournal(); return; }
    alert('損益のある行が見つかりません。列の選択をご確認ください。');return;}
  var withDate=t.filter(function(x){return !!x.opened_at;}).length;
  saveTrades(t);$('#csvmap').style.display='none';CSV_ROWS=null;
  $('#impmsg').innerHTML='<span class="good">'+added+'件を取り込みました。</span>'+
    (dup?('<br><span class="good">重複 '+dup+' 件は自動スキップしました</span>'):'')+
    (withDate?('<br><span class="good">日時あり: '+withDate+'件 → 時間帯別・セッション別を集計しました</span>')
             :'<br><span class="warn">日時が取り込めませんでした。「決済日時の列」を選び直して再取込してください</span>')
    +(_openFixed?('<br><span class="good">エントリー時刻を新規約定から復元: '+_openFixed+'件（時間帯別・セッション別・マーク別が“建てた時点”の集計になります）</span>'):'');
  /* 記録簿(サーバーが全件残している)を先に当てる。スナップショットは
     画面を開いていた時しか無い推測値なので、順番を逆にすると精度が落ちる。 */
  var _el=null; try{ _el=entryLogAttach(); }catch(e){}
  try{attachSnapScores();}catch(e){}
  if(_el&&_el.filled) $('#impmsg').innerHTML+='<br><span class="good">記録簿と突合: '
    +_el.filled+'件にモード・判定・エントリー時点の指標を付与しました</span>';
  try{ $('#impmsg').innerHTML+='<br>'+coverageNote(); }catch(e){}
  try{var _mg=mergeTradeSources(); if(_mg.merged||_mg.dropped){ $('#impmsg').innerHTML+='<br><span class="good">アプリ決済と突合: '+_mg.merged+'件を統合 / '+_mg.dropped+'件の重複を削除</span>'; }}catch(e){}
  renderJournal();
}

/* ---- B. iPhone標準OCRの文字を貼付 → 決済行を解析 ---- */
function iosParse(){
  const text=$('#iospaste').value||'';
  if(!text.trim()){alert('コピーした文字を貼り付けてください');return;}
  const toks=text.split(/\s+/).filter(Boolean);
  const idx=[];toks.forEach((t,i)=>{if(PAIR_RE.test(t))idx.push(i);});
  const lines=[];
  for(let k=0;k<idx.length;k++){
    const a=idx[k],b=(k+1<idx.length?idx[k+1]:toks.length);const cell=toks.slice(a,b);
    if(!cell.some(t=>/決|済/.test(t)))continue;                 // 決済のみ
    const sell=cell.some(t=>/売/.test(t)),buy=cell.some(t=>/買/.test(t));
    const held=sell?'買い':(buy?'売り':'-');
    const ints=cell.filter(t=>!/\d{2}\/\d{2}\/\d{2}/.test(t)&&!/\d{1,2}:\d{2}/.test(t)&&!/\./.test(t)).map(_intTok).filter(v=>!isNaN(v)&&v!==0&&Math.abs(v)<100000);
    if(!ints.length)continue;
    const pm=toks[a].toUpperCase().match(PAIR_RE);
    lines.push(`${pm?pm[1]+'/JPY':'USD/JPY'} ${held} ${ints[0]}`);
  }
  if(!lines.length){$('#impmsg').innerHTML='<span class="warn">決済が見つかりませんでした。コピー範囲に「決済」行が含まれているかご確認ください。</span>';return;}
  $('#pastebox').style.display='block';$('#jpaste').value=lines.join('\n');$('#iosbox').style.display='none';
  $('#impmsg').innerHTML=`<span class="good">${lines.length}件の決済を抽出。</span> サイドと−符号を確認して「取り込む」を押してください。`;
}

/* ---- C. アプリの決済履歴（status.json / positions.json）から自動取込 ---- */
/* ===== 3-1 決済履歴の自動同期（未取込があればバナー表示） ===== */
function _syncSrcId(p){
  var yen=Math.round(+(p.close_yen!=null?p.close_yen:(p.yen!=null?p.yen:NaN)));
  if(isNaN(yen)) return null;
  return String(p.id||(((p.symbol||'')+'|'+(p.closed_at||p.close_at||'')+'|'+yen)));
}
async function _fetchAppClosed(){
  var cp=[];
  for(const u of ['status.json','positions.json']){
    try{
      const j=await PRIV.file(u);          // 非公開の場所を使っている時は、そちらから読む（priv.js）
      if(!j) continue;
      if(Array.isArray(j.closed_positions)) cp=cp.concat(j.closed_positions);
      if(Array.isArray(j.positions)) cp=cp.concat(j.positions.filter(function(p){return p&&p.status==='closed';}));
    }catch(e){}
  }
  return cp;
}
async function autoSyncCheck(){
  var bar=document.getElementById('syncbar');
  if(!bar) return;
  try{
    var cp=await _fetchAppClosed();
    if(!cp.length){ bar.style.display='none'; return; }
    var have=new Set(loadTrades().map(function(x){return x.srcId;}).filter(Boolean));
    var fresh=0;
    cp.forEach(function(p){
      var yen=Math.round(+(p.close_yen!=null?p.close_yen:(p.yen!=null?p.yen:NaN)));
      if(isNaN(yen)||yen===0) return;
      var id=_syncSrcId(p);
      if(id&&!have.has(id)){ have.add(id); fresh++; }   // 同一IDは1件として数える
    });
    if(fresh<=0){ bar.style.display='none'; return; }
    bar.style.display='block';
    bar.innerHTML='<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">'+
      '<span>新しい決済 <b class="good">'+fresh+'件</b> があります。取込みますか？</span>'+
      '<span style="margin-left:auto;display:flex;gap:8px">'+
      '<button class="bgo" style="padding:7px 12px;font-size:12px" onclick="autoSyncRun()">取込む</button>'+
      '<button class="bsub" style="padding:7px 12px;font-size:12px" onclick="autoSyncDismiss()">あとで</button>'+
      '</span></div>';
  }catch(e){ bar.style.display='none'; }
}
function autoSyncRun(){
  var bar=document.getElementById('syncbar');
  if(bar) bar.style.display='none';
  appSync();
}
function autoSyncDismiss(){
  var bar=document.getElementById('syncbar');
  if(bar) bar.style.display='none';
}
async function appSync(){
  const msg=$('#impmsg');msg.textContent='アプリの決済履歴を取得中…';
  try{
    let cp=await _fetchAppClosed();
    if(!cp.length){msg.innerHTML='<span class="warn">アプリ側に決済履歴がありませんでした。ダッシュボードで「決済」を記録すると貯まります。</span>';return;}
    const t=loadTrades();const have=new Set(t.map(x=>x.srcId).filter(Boolean));let added=0;
    for(const p of cp){
      const yen=Math.round(+(p.close_yen!=null?p.close_yen:(p.yen!=null?p.yen:NaN)));if(isNaN(yen)||yen===0)continue;
      const id=_syncSrcId(p);if(!id||have.has(id))continue;
      const pair=(p.symbol||p.pair||'').replace('_','/');
      const side=p.side==='long'?'買い':(p.side==='short'?'売り':(p.side==='買い'||p.side==='売り'?p.side:'-'));
      var _ca=p.closed_at||p.close_at||'';
      var _cd=_tJst(_ca);
      t.push({pair:pair,side:side,yen:yen,ts:(_cd?_cd.getTime():Date.now()),srcId:id,
        opened_at:(p.opened_at||''), closed_at:_ca,
        entry:(p.entry!=null?p.entry:''), exit:(p.close_price!=null?p.close_price:''),
        lot:(p.lot!=null?p.lot:''), pips:(p.close_pips!=null?p.close_pips:''),
        reason:(p.close_reason||''),
        /* p.mode は建玉ごとに保存したモード（自動TP/SL時）。entry_mode は【その時に
           画面で開いていたモード】で、建玉のモードとは限らない。出所を分けて残さないと、
           モード別くらべが当時の画面モードで数えてしまう。 */
        mode:(p.mode||p.entry_mode||''), modeSrc:(p.mode?'position':(p.entry_mode?'operating':'')),
        score:(p.entry_score!=null?p.entry_score:''), smark:(p.entry_mark||''),
        evi:(p.entry_evi||null),
        got:(p.entry_got!=null?p.entry_got:''), signal:(p.entry_signal||''),
        rsi:(p.entry_rsi!=null?p.entry_rsi:''), tech:(p.entry_tech!=null?p.entry_tech:''),
        fund:(p.entry_fund!=null?p.entry_fund:''),
        tp:(p.tp_pips!=null?p.tp_pips:''), sl:(p.sl_pips!=null?p.sl_pips:''),
        // R・決済品質は tp_pips/sl_pips を見る。tp/sl だけだと記録簿の無い取引で1Rが代用値になる
        tp_pips:(p.tp_pips!=null?+p.tp_pips:null), sl_pips:(p.sl_pips!=null?+p.sl_pips:null)});
      have.add(id);added++;
    }
    if(!added){msg.innerHTML='<span class="good">新しい決済はありませんでした（取込済み）。</span>';return;}
    saveTrades(t);msg.innerHTML=`<span class="good">${added}件をアプリから取り込みました。</span>`;renderJournal();
  }catch(e){msg.innerHTML='<span class="warn">取得失敗: '+e.message+'</span>';}
}
function delTrade(i){const t=loadTrades();t.splice(i,1);saveTrades(t);try{attachSnapScores();}catch(e){}try{mergeTradeSources();}catch(e){}renderJournal();}
/* 集計用に時系列へ並べ替えたコピー。保存順は取込順で、GMOのCSVは新しい順に並んでいる。
   保存順のまま損益曲線・最大DD・最大連敗を出すと、時間を逆に辿った数字になる。 */
function _chron(t){ return t.map(function(x,i){return {x:x,i:i};})
  .sort(function(a,b){ return (_tMs(a.x)-_tMs(b.x))||(a.i-b.i); }); }
function renderJournal(){
  const _all=loadTrades(), _ord=_chron(_all), t=_ord.map(function(o){return o.x;});
  const wins=t.filter(x=>x.yen>0),losses=t.filter(x=>x.yen<0);
  const net=t.reduce((a,b)=>a+b.yen,0), n=t.length;
  const wr=n?wins.length/n*100:0;
  const gw=wins.reduce((a,b)=>a+b.yen,0), gl=Math.abs(losses.reduce((a,b)=>a+b.yen,0));
  const pf=gl?gw/gl:(gw>0?Infinity:0);
  const exp=n?net/n:0;
  // ①-2: 最大DD・最大連敗・ペイオフレシオ
  let cum=0,peak=0,dd=0;const curve=[0];
  t.forEach(x=>{cum+=x.yen;curve.push(cum);peak=Math.max(peak,cum);dd=Math.min(dd,cum-peak);});
  let ls=0,maxLS=0;t.forEach(x=>{if(x.yen<0){ls++;maxLS=Math.max(maxLS,ls);}else if(x.yen>0){ls=0;}});
  const avgWin=wins.length?gw/wins.length:0,avgLose=losses.length?gl/losses.length:0;
  const payoff=avgLose?avgWin/avgLose:(avgWin>0?Infinity:0);
  $('#kpis').innerHTML=`
    <div class="kpi"><div class="l">勝率</div><div class="v ${wr>=50?'up':'dn'}">${wr.toFixed(0)}%</div></div>
    <div class="kpi"><div class="l">純損益</div><div class="v ${net>=0?'up':'dn'}">${yen(net)}</div></div>
    <div class="kpi"><div class="l">PF</div><div class="v ${pf>=1?'up':'dn'}">${pf===Infinity?'∞':pf.toFixed(2)}</div></div>
    <div class="kpi"><div class="l">最大DD</div><div class="v dn">${Math.round(dd).toLocaleString()}円</div></div>
    <div class="kpi"><div class="l">最大連敗</div><div class="v ${maxLS>=5?'dn':''}">${maxLS}</div></div>
    <div class="kpi"><div class="l">ペイオフ</div><div class="v ${payoff>=1?'up':'dn'}">${payoff===Infinity?'∞':payoff.toFixed(2)}</div></div>`;
  // ①-4: 損益曲線（0円破線＋DD区間を薄赤網掛け＋最終値ラベル）
  const W=320,H=120,mn=Math.min(...curve),mx=Math.max(...curve),rg=(mx-mn)||1;
  const X=i=>i/(curve.length-1||1)*W,Y=v=>H-((v-mn)/rg*(H-12))-6;
  let d='';curve.forEach((v,i)=>{d+=(i?'L':'M')+X(i).toFixed(1)+' '+Y(v).toFixed(1)+' ';});
  const zeroY=Y(0);
  // ドローダウン区間（直近ピークを下回っている連続区間）を薄赤網掛け
  let pk=curve[0],ddSeg='';let segStart=-1;
  for(let i=0;i<curve.length;i++){if(curve[i]>=pk){if(segStart>=0){ddSeg+=`<rect x="${X(segStart).toFixed(1)}" y="0" width="${(X(i)-X(segStart)).toFixed(1)}" height="${H}" fill="rgba(255,122,138,.10)"/>`;segStart=-1;}pk=curve[i];}else{if(segStart<0)segStart=i;}}
  if(segStart>=0)ddSeg+=`<rect x="${X(segStart).toFixed(1)}" y="0" width="${(W-X(segStart)).toFixed(1)}" height="${H}" fill="rgba(255,122,138,.10)"/>`;
  const lastV=curve[curve.length-1],lx=Math.min(W-2,X(curve.length-1)),ly=Math.max(9,Math.min(H-2,Y(lastV)));
  const lbl=n?`<text x="${(lx-2).toFixed(1)}" y="${(ly-4).toFixed(1)}" text-anchor="end" font-size="10" font-family="monospace" fill="${lastV>=0?'#4ade9b':'#ff7a8a'}">${(lastV>=0?'+':'')+Math.round(lastV).toLocaleString()}</text>`:'';
  $('#eq').innerHTML=`${ddSeg}<line x1="0" y1="${zeroY}" x2="${W}" y2="${zeroY}" stroke="#2a3340" stroke-width="1" stroke-dasharray="3 3"/><path d="${d}" fill="none" stroke="${net>=0?'#4ade9b':'#ff7a8a'}" stroke-width="2"/>${lbl}`;
  // ペア別
  const byp={};t.forEach(x=>{(byp[x.pair]=byp[x.pair]||[]).push(x);});
  $('#bypair').querySelector('tbody').innerHTML=Object.entries(byp).map(([p,arr])=>{
    const nn=arr.length,w=arr.filter(a=>a.yen>0).length,nt=arr.reduce((a,b)=>a+b.yen,0);
    return `<tr><td>${escHtml(p)}</td><td>${nn}</td><td>${(w/nn*100).toFixed(0)}%</td><td class="${nt>=0?'good':'warn'}">${yen(nt)}</td></tr>`;}).join('')||'<tr><td colspan=4 style="text-align:center;color:#566">記録なし</td></tr>';
  // ①-3: 月別サマリー（日時なしは「日時なし」行）
  const bym={};t.forEach(x=>{var k=x.ts?new Date(x.ts).toLocaleDateString('sv-SE',{timeZone:'Asia/Tokyo'}).slice(0,7):'日時なし';(bym[k]=bym[k]||[]).push(x);});
  var mkeys=Object.keys(bym).sort();
  var mtb=document.querySelector('#bymonth tbody');
  if(mtb)mtb.innerHTML=mkeys.map(function(k){var arr=bym[k],nn=arr.length,w=arr.filter(a=>a.yen>0).length,nt=arr.reduce((a,b)=>a+b.yen,0);
    return `<tr><td>${k}</td><td>${nn}</td><td>${(w/nn*100).toFixed(0)}%</td><td class="${nt>=0?'good':'warn'}">${yen(nt)}</td></tr>`;}).join('')||'<tr><td colspan=4 style="text-align:center;color:#566">記録なし</td></tr>';
  // ①-3: マーク別成績（未記録は除外）
  var MK=[['🟢','🟢'],['🟡','🟡'],['🔴','🔴']];
  var ktb=document.querySelector('#bymark tbody');
  var _be=_breakEven(t);
  if(ktb)ktb.innerHTML=MK.map(function(m){var arr=t.filter(function(x){return _markOf(x)===m[0];});if(!arr.length)return'';
    var nn=arr.length,w=arr.filter(a=>a.yen>0).length,nt=arr.reduce((a,b)=>a+b.yen,0);
    var wrp=w/nn*100;
    // 95%信頼区間を併記。n<30は偶然のブレが大きいので「参考値」と明示する。
    var _ci=wilsonCI(w,nn);
    var _ciTxt='<span style="color:#8893a4;font-size:10px"> 95%CI '+(_ci[0]*100).toFixed(0)+'〜'+(_ci[1]*100).toFixed(0)+'%</span>';
    var _ref=nn<30?'<span style="color:#8893a4;font-size:10px"> ※参考値(n&lt;30)</span>':'';
    return `<tr><td>${m[1]}</td><td>${nn}</td><td>${wrp.toFixed(0)}%${_ciTxt}${_ref}</td><td class="${nt>=0?'good':'warn'}">${yen(nt)}</td></tr>`+
      `<tr><td colspan=4 style="padding-top:0;border-top:none">${_markBar(wrp,_be)}</td></tr>`;}).join('')||'<tr><td colspan=4 style="text-align:center;color:#566">マーク記録なし</td></tr>';
  var _bel=document.getElementById('belabel');
  if(_bel) _bel.innerHTML=(_be!=null)
    ? '縦の金線＝損益分岐勝率 '+_be.toFixed(1)+'%（これを超えていれば勝ち越し）'
    : '勝ちと負けの両方が貯まると損益分岐勝率を表示します';
  renderEdgeTables(t);
  try{renderEdgeProfile();}catch(e){}
  try{renderExitQuality();}catch(e){}
  try{renderVerdict();}catch(e){}
  try{renderModeCompare();}catch(e){}
  try{renderCostPanel();}catch(e){}
  $('#trlist').innerHTML=_ord.slice().reverse().map((o)=>{const x=o.x,i=o.i;
    const sd=x.side==='買い'?'<span style="color:var(--up)">買</span>':x.side==='売り'?'<span style="color:var(--down)">売</span>':'<span style="color:var(--mut)">—</span>';
    const dts=x.ts?new Date(x.ts).toLocaleString('ja-JP',{timeZone:'Asia/Tokyo',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'日時なし';
    return `<div class="trow" data-i="${i}" onclick="toggleTradeDetail(${i},this)"><span>${_markOf(x)}${_modeBadge(x)}${escHtml(x.pair)} ${sd} <span style="opacity:.6">${dts}</span></span><span class="${x.yen>=0?'good':'warn'}">${yen(x.yen)} <span class="del" onclick="event.stopPropagation();delTrade(${i})">×</span></span></div>`;}).join('');
  renderTodaySummary();
  try{ if(typeof renderRuleWhatIf==='function') renderRuleWhatIf(); }catch(e){}
}
/* 判定マークの取得。
   mark  = 手入力フォームで選んだマーク（CSV取込では入らない）
   smark = エントリー時スナップショットから自動取得した総合判定（'🟢 エントリーOK' 等）
   CSV中心の運用ではmarkが常に空になり、マーク別成績が永久に「記録なし」になっていたため、
   smarkも対象にし、先頭の絵文字だけを取り出して集計する。 */
function _markOf(x){
  if(!x) return '';
  var s=String(x.mark||x.smark||'');
  if(!s) return '';
  // 絵文字はサロゲートペアのため、uフラグ無しの文字クラスでは正しく一致しない。
  // 環境によってはuフラグ非対応なので、失敗時はindexOfで代替する。
  try{ var m=s.match(/[\u{1F7E2}\u{1F7E1}\u{1F534}]/u); if(m) return m[0]; }catch(e){}
  if(s.indexOf('🟢')>=0) return '🟢';
  if(s.indexOf('🟡')>=0) return '🟡';
  if(s.indexOf('🔴')>=0) return '🔴';
  return '';
}


/* ===== 📘 学びノート =====
   data/learnings.json（確かめたこと・実際の取引から学んだこと）を一覧にする。
   ev がある項目は、backtest.json の最新の検証結果を「根拠」として並べる（回し直すと数字も新しくなる）。 */
var LEARN_CACHE=null, LEARN_CAT='★';
async function loadLearnings(){
  var c=_ghCfg(), urls=[];
  if(c.owner&&c.repo) urls.push('https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')+'/data/learnings.json');
  urls.push('./data/learnings.json');
  for(var i=0;i<urls.length;i++){
    try{ var r=await fetch(urls[i]+'?t='+Date.now(),{cache:'no-store'}); if(r.ok){ LEARN_CACHE=await r.json(); return LEARN_CACHE; } }catch(e){}
  }
  return null;
}
function _lf(v,d){ return v==null?'—':((v>=0?'+':'')+(+v).toFixed(d==null?3:d)); }
function learnEvidence(key,bt){
  bt=bt||{};
  try{
    if(key==='tp_ext'){ var m=bt.tp_ext&&bt.tp_ext.mtf, w=bt.tp_ext&&bt.tp_ext.swing;
      if(!m) return '';
      var g=function(r,k){ return ((r.variants||{})[k]||{}).avg_r; };
      return '5年検証: 上位足 '+_lf(g(m,'c_rule'))+'R → '+_lf(g(m,'c_ext2_t70'))+'R'+(w?' ／ スイング '+_lf(g(w,'c_rule'))+'R → '+_lf(g(w,'c_ext2_t70'))+'R':'')+'（'+escHtml(String(m.generated_at||'').slice(0,10))+'）'; }
    if(key==='sl_sweep'){ var s=bt.sl_sweep&&bt.sl_sweep.mtf; if(!s) return '';
      var cur=(s.variants||[]).filter(function(v){return v.current;})[0], wide=(s.variants||[]).filter(function(v){return v.slm===2.7&&v.keep==='tp';})[0];
      return '5年検証: 今の幅 '+_lf(cur&&cur.tp_sl&&cur.tp_sl.avg_r)+'R（勝率'+(cur&&cur.tp_sl&&cur.tp_sl.winrate)+'%） ／ 広げても '+_lf(wide&&wide.tp_sl&&wide.tp_sl.avg_r)+'R（勝率'+(wide&&wide.tp_sl&&wide.tp_sl.winrate)+'%）'; }
    if(key==='limit_entry'){ var l=bt.limit_entry&&bt.limit_entry.mtf; if(!l) return '';
      var v=l.variants||{}; return '5年検証（上位足）: 成行 '+_lf(v.market&&v.market.avg_r)+'R ／ 0.2R有利な指値 '+_lf(v.lim20&&v.lim20.per_signal&&v.lim20.per_signal.avg_r)+'R（約定'+(v.lim20&&v.lim20.fill_rate)+'%・勝率'+(v.lim20&&v.lim20.filled&&v.lim20.filled.winrate)+'%）'; }
    if(key==='night'){ var n=bt.monthday&&bt.monthday.jpy&&bt.monthday.jpy.nights; if(!n) return '';
      var out=[]; ['USD_JPY','GBP_JPY','AUD_JPY','EUR_JPY'].forEach(function(sym){ var c=(n[sym]||{}).cells||{};
        var a=((c['他・夜']||{}).all||{}).per_1000h, b=((c['他・昼']||{}).all||{}).per_1000h;
        if(a&&b) out.push(sym.replace('_JPY','')+' '+(a/b).toFixed(1)+'倍'); });
      return out.length?'5年検証: 夜は昼の '+out.join('・')+'（1時間で0.5%以上の急落）':''; }
    if(key==='monthday'){ var e=bt.monthday&&bt.monthday.jpy&&bt.monthday.jpy.events; if(!e) return '';
      var u=(e.USD_JPY||{}).compare||{}; return '5年検証（USD/JPY）: 月初は他の '+(u.all&&u.all.ratio)+'倍（前半 '+(u.h1&&u.h1.ratio)+'倍 ／ 後半 '+(u.h2&&u.h2.ratio)+'倍）'; }
    if(key==='intervention'){ var iv=bt.intervention&&bt.intervention.jpy; if(!iv) return '';
      return '5年検証: 円の一斉高はゾーン内 '+(iv.events&&iv.events['in'])+'回 ／ 外 '+(iv.events&&iv.events.out)+'回（ゾーン内は '+iv.ratio+'倍）'; }
    if(key==='hist5'){ var h=bt.hist5||{}, W={good:'勝ち確定',bad:'負け確定',und:'未確定'}, L={mtf:'上位足',swing:'スイング',day:'デイ',scalp:'スキャル'};
      var parts=['mtf','swing','day','scalp'].filter(function(k){return h[k]&&h[k].advice;}).map(function(k){var a=h[k].advice; return L[k]+' '+_lf(a.all&&a.all.avg_r)+'R（'+(W[a.verdict]||'未確定')+'）';});
      return parts.length?'5年検証: '+parts.join(' ／ '):''; }
  }catch(e){}
  return '';
}
function renderLearnings(){
  var el=document.getElementById('learnings'); if(!el) return;
  var d=LEARN_CACHE; if(!d||!d.items){ el.innerHTML='<div class="note">学びノートを読み込めませんでした。</div>'; return; }
  var cats=['★'].concat(d.items.map(function(x){return x.cat;}).filter(function(v,i,a){return v&&a.indexOf(v)===i;})).concat(['すべて']);
  var items=d.items.filter(function(x){ return LEARN_CAT==='すべて'||(LEARN_CAT==='★'?x.star:x.cat===LEARN_CAT); });
  el.innerHTML='<div class="lfilter">'+cats.map(function(c){return '<button class="'+(c===LEARN_CAT?'on':'')+'" onclick="LEARN_CAT=\''+c+'\';renderLearnings()">'+(c==='★'?'★ 大事なもの':escHtml(c))+'</button>';}).join('')+'</div>'
    +items.map(function(x){ var ev=x.ev?learnEvidence(x.ev,BT_CACHE):'';
      return '<div class="ln"><div class="lt">'+(x.star?'<span class="lstar">★</span>':'')+escHtml(x.title)+'</div>'
        +'<div class="lm"><span class="lc">'+escHtml(x.cat||'')+'</span>'+escHtml(x.date||'')+'</div>'
        +'<div class="lb">'+escHtml(x.body||'')+'</div>'+(ev?'<div class="le">📊 '+ev+'</div>':'')+'</div>'; }).join('')
    +'<div class="note" style="margin-top:8px">最終更新 '+escHtml(d.updated||'')+'。毎週日曜の朝に、★の項目と最近の学びをメールでも届けます。</div>';
}
/* ===== モードの目印と、取引ごとの振り返り ===== */
var MODE_BADGE={scalp:['スキャル','mb-scalp'],day:['デイ','mb-day'],swing:['スイング','mb-swing'],mtf:['上位足','mb-mtf'],gotobi:['五十日','mb-gotobi']};
function _modeBadge(x){
  var m=x&&x.mode, b=MODE_BADGE[m];
  if(!b) return '<span class="mb mb-unk" title="アプリに登録していない取引はモードが分かりません">不明</span>';
  if(x.modeSrc==='gotobi-rule') return '<span class="mb '+b[1]+'" title="アプリ未登録。五十日の8時台に買い、10時までに決済したドル円の取引">'+b[0]+'<small>時刻</small></span>';
  if(x.modeSrc==='signal') return '<span class="mb '+b[1]+' mb-est" title="アプリ未登録。同じ時刻の合図の記録から推定">'+b[0]+'<small>推定</small></span>';
  var src=x.modeSrc==='position'?'建玉の記録':(x.modeSrc==='recovered'?'TP/SL幅から割り出し':'当時の運用モード');
  return '<span class="mb '+b[1]+'" title="モードの出所: '+src+'">'+b[0]+'</span>';
}
function _elById(id){ if(!id) return null; var a=_elLoad(); for(var k=a.length-1;k>=0;k--){ if(a[k]&&a[k].pos_id===id) return a[k]; } return null; }
function _rvById(id){
  try{ var tr=(BT_CACHE&&BT_CACHE.trade_review&&BT_CACHE.trade_review.trades)||[];
       for(var k=0;k<tr.length;k++){ if(tr[k].id===id) return tr[k]; } }catch(e){}
  return null;
}
function _fx(v,d){ return (v==null||v==='')?'—':(typeof v==='number'?(+v).toFixed(d==null?1:d):escHtml(String(v))); }
function _sg(v,d){ return v==null?'—':((v>=0?'+':'')+(+v).toFixed(d==null?2:d)); }
var TD_INTERVAL={scalp:'5min',day:'15min',mtf:'15min',swing:'1hour'};
var TD_BARMIN={'5min':5,'15min':15,'1hour':60};
function toggleTradeDetail(i,row){
  var nx=row.nextElementSibling;
  var box=row.parentNode;
  if(nx&&nx.classList.contains('tdet')){ nx.remove(); row.classList.remove('open');
    if(box&&!box.querySelector('.tdet')) box.classList.remove('has-open'); return; }
  if(box) box.classList.add('has-open');     // 詳細を開いている間は一覧の高さ制限を外す（中で切れないように）
  var t=loadTrades(), x=t[i]; if(!x) return;
  var el=_elById(x.elId), rv=_rvById(x.elId);
  var det=document.createElement('div'); det.className='tdet';
  det.innerHTML=tradeDetailHtml(x,el,rv);
  row.classList.add('open'); row.after(det);
  // 1年検証（記録簿の再現）をまだ読んでいなければ、読んでから「値動きの再現」を足す
  if(!BT_CACHE&&x.elId&&typeof loadBacktest==='function'){
    loadBacktest().then(function(){ var rv2=_rvById(x.elId); if(rv2&&det.isConnected){
      var keep=det.querySelector('.tdchart'); det.innerHTML=tradeDetailHtml(x,el,rv2);
      var nc=det.querySelector('.tdchart'); if(keep&&nc) nc.replaceWith(keep); } }).catch(function(){});
  }
  drawTradeChart(det.querySelector('.tdchart'),x,el).catch(function(e){
    var c=det.querySelector('.tdchart'); if(c) c.innerHTML='<div class="tdnote" style="padding:8px">チャートを読めませんでした（'+escHtml(String(e&&e.message||e))+'）</div>'; });
}
function tradeDetailHtml(x,el,rv){
  var mode=x.mode||(el&&el.mode)||'', ML={scalp:'スキャル',day:'デイ',swing:'スイング',mtf:'上位足フォロー',gotobi:'五十日（仲値のドル買い）'};
  var side=x.side||(el&&(el.side==='買'?'買い':el.side==='売'?'売り':'')), d=side==='売り'?-1:1;
  var entry=x.entry!=null?+x.entry:(el&&el.entry!=null?+el.entry:null);
  var tpP=x.tp_pips!=null?+x.tp_pips:(el&&el.tp_pips), slP=x.sl_pips!=null?+x.sl_pips:(el&&el.sl_pips);
  var tpPx=(entry!=null&&tpP!=null)?(entry+d*tpP*0.01).toFixed(3):null, slPx=(entry!=null&&slP!=null)?(entry-d*slP*0.01).toFixed(3):null;
  var hold=_tHold(x), r=(x.pips!=null&&slP)?(+x.pips/+slP):null;
  var rows=function(a){ return '<table>'+a.filter(function(z){return z[1]!=null&&z[1]!=='';}).map(function(z){return '<tr><td>'+z[0]+'</td><td>'+z[1]+'</td></tr>';}).join('')+'</table>'; };
  var h='';
  h+='<div class="tdh">エントリー時の状況'+(el?'':'（記録簿に無い取引のため、分かることだけ）')+'</div>';
  h+=rows([
    ['日時',escHtml((el&&el.logged_at)?el.logged_at.slice(0,16)+' JST':(x.opened_at||''))+(el&&el.ctx_src==='logged'?' <span style="opacity:.6">（記録した時点の値）</span>':'')],
    ['モード',mode?(ML[mode]||mode)+' '+_modeBadge(x)+(x.modeSrc==='signal'&&x.sigTs?'<br><span style="opacity:.7">アプリ未登録。'
      +escHtml(_fmtJst(new Date(+x.sigTs)).slice(5,16))+' の'+escHtml(x.side||'')+'の合図（'+escHtml(String(x.sigEntry||''))+'）から推定</span>':''):'不明'],
    ['売買・建値',escHtml(side)+' '+(entry!=null?entry:'—')],
    ['発注レベル',(tpPx?('TP '+tpPx+'（+'+_fx(tpP)+'p）'):'')+(slPx?(' ／ SL '+slPx+'（-'+_fx(slP)+'p）'):'')||null],
    ['総合判定',el&&el.conf_mark?escHtml(el.conf_mark)+(el.conf_pct!=null?'（'+el.conf_pct+'%）':''):(x.smark?escHtml(x.smark):null)],
    ['スコア',el&&el.score!=null?_sg(el.score)+' <span style="opacity:.6">テクニカル '+_sg(el.tech)+' ／ ファンダ '+_sg(el.fund)+'</span>':null],
    ['RSI ／ ADX',(el&&(el.rsi!=null||el.adx!=null))?_fx(el.rsi)+' ／ '+_fx(el.adx)+(el.strength?'（'+escHtml(el.strength)+'）':''):null],
    ['上位足',el&&(el.mtf_label||el.mtf_vs_entry)?escHtml(el.mtf_label||'')+(el.mtf_vs_entry?' → <b>'+escHtml(el.mtf_vs_entry)+'</b>':''):null],
    ['重要指標',el&&el.news_near!=null?(el.news_near?'⚠️ 発表が近かった':'近くに無し'):null]
  ]);
  h+='<div class="tdh">結果</div>';
  h+=rows([
    ['決済',escHtml(x.closed_at||'')+(x.exit!=null?' @ '+x.exit:'')],
    ['損益','<b class="'+(x.yen>=0?'good':'warn')+'">'+yen(x.yen)+'</b>'+(x.pips!=null?' ／ '+_sg(x.pips,1)+'pips':'')+(r!=null?' ／ '+_sg(r)+'R':'')],
    ['保有時間',hold!==''?holdText(hold):null]
  ]);
  if(rv){
    var RES={tp:'TPで利確',sl:'SLで損切り',open:'未決着'};
    h+='<div class="tdh">値動きの再現（記録簿のTP/SLでOCOを置いたとして1分足でなぞった値）</div>';
    h+=rows([
      ['決着',(RES[rv.result]||escHtml(rv.result||''))+'（'+_sg(rv.r)+'R'+(rv.mins!=null?'・'+holdText(rv.mins):'')+'）'],
      ['最大の含み益',rv.mfe!=null?'+'+(+rv.mfe).toFixed(2)+'R'+(rv.result==='sl'&&rv.mfe>=0.5?' <span class="warn">← 伸びてから損切りまで戻った</span>':''):null],
      ['最大の含み損',rv.mae!=null?'-'+(+rv.mae).toFixed(2)+'R':null],
      ['別の降り方なら',rv.alt?('建値ストップ '+_sg(rv.alt.be05)+'R ／ 通知の降り方 '+_sg(rv.alt.be05_trail)+'R'):null]
    ]);
  }
  h+='<div class="tdh">値動き</div><div class="tdchart"><div class="tdnote" style="padding:8px">読み込み中…</div></div>';
  h+='<div class="tdnote">点線＝建値、緑＝TP、赤＝SL。▲▼が建てた時刻、◆が決済した時刻。'+(mode?(ML[mode]||mode)+'の足（'+(TD_INTERVAL[mode]||'15min')+'）で表示':'15分足で表示')+'。</div>';
  return h;
}
function holdText(m){ m=+m; if(!(m>=0)) return ''; if(m<60) return m+'分'; var h=Math.floor(m/60), mm=m%60; return h<48?(h+'時間'+(mm?mm+'分':'')):(Math.round(h/24*10)/10+'日'); }
async function drawTradeChart(box,x,el){
  if(!box) return;
  if(typeof LIVE_PRICE_URL==='undefined'||!LIVE_PRICE_URL){ box.innerHTML='<div class="tdnote" style="padding:8px">WorkerのURLが未設定のため、チャートは出せません（⚙で設定）</div>'; return; }
  var mode=x.mode||(el&&el.mode)||'', iv=TD_INTERVAL[mode]||'15min', bm=TD_BARMIN[iv];
  var o=_tJst((el&&el.logged_at)||x.opened_at||''), c=_tJst(x.closed_at||'');
  if(!o&&!c){ box.innerHTML='<div class="tdnote" style="padding:8px">日時が分からないため、チャートは出せません</div>'; return; }
  o=o||c; c=c||o;
  var pad=bm*60000*12, t0=o.getTime()-pad, t1=c.getTime()+pad;
  if(t1-t0>bm*60000*400) t1=t0+bm*60000*400;              // 長すぎる保有は先頭400本まで
  var days=[], dd=new Date(t0);
  while(dd.getTime()<=t1+86400000){ days.push(new Date(dd.getTime()+9*3600e3).toISOString().slice(0,10).replace(/-/g,'')); dd=new Date(dd.getTime()+86400000); }
  days=days.filter(function(v,k,a){return a.indexOf(v)===k;}).slice(0,12);
  var base=LIVE_PRICE_URL.split('?')[0].replace(/\/$/,''), sym=String(x.pair||'').replace('/','_'), rows={};
  await Promise.all(days.map(async function(ymd){
    var path='/public/v1/klines?symbol='+sym+'&priceType=BID&interval='+iv+'&date='+ymd;
    try{ var r=await fetch(base+'?path='+encodeURIComponent(path)+'&t='+Date.now(),{cache:'no-store'}); var j=await r.json();
      (j.data||[]).forEach(function(q){ var t=+q.openTime; if(t>=t0&&t<=t1) rows[t]=[t,+q.open,+q.high,+q.low,+q.close]; }); }catch(e){}
  }));
  var b=Object.keys(rows).map(Number).sort(function(a,b){return a-b;}).map(function(t){return rows[t];});
  if(b.length<3){ box.innerHTML='<div class="tdnote" style="padding:8px">この期間の足を取得できませんでした</div>'; return; }
  var side=x.side||(el&&(el.side==='買'?'買い':'売り')), d=side==='売り'?-1:1;
  var entry=x.entry!=null?+x.entry:(el&&el.entry!=null?+el.entry:null);
  var tpP=x.tp_pips!=null?+x.tp_pips:(el&&el.tp_pips), slP=x.sl_pips!=null?+x.sl_pips:(el&&el.sl_pips);
  var lv=[]; if(entry!=null){ lv.push(entry); if(tpP!=null) lv.push(entry+d*tpP*0.01); if(slP!=null) lv.push(entry-d*slP*0.01); }
  if(x.exit!=null) lv.push(+x.exit);
  var hi=Math.max.apply(null,b.map(function(q){return q[2];}).concat(lv)), lo=Math.min.apply(null,b.map(function(q){return q[3];}).concat(lv));
  var W=340,H=170,L=4,R=62,T=8,B=16, cw=(W-L-R)/b.length;
  var X=function(k){return L+cw*(k+.5);}, Y=function(v){return T+(H-T-B)*(hi-v)/((hi-lo)||1);};
  var near=function(ms){ var bi=0,bd=Infinity; b.forEach(function(q,k){ var dd=Math.abs(q[0]-ms); if(dd<bd){bd=dd;bi=k;} }); return bi; };
  var s='';
  b.forEach(function(q,k){ var up=q[4]>=q[1], col=up?'#4ade9b':'#ff7a8a';
    s+='<line x1="'+X(k).toFixed(1)+'" y1="'+Y(q[2]).toFixed(1)+'" x2="'+X(k).toFixed(1)+'" y2="'+Y(q[3]).toFixed(1)+'" stroke="'+col+'" stroke-width="1" opacity=".8"/>';
    var y1=Y(Math.max(q[1],q[4])), y2=Y(Math.min(q[1],q[4]));
    s+='<rect x="'+(X(k)-Math.max(.8,cw*.32)).toFixed(1)+'" y="'+y1.toFixed(1)+'" width="'+Math.max(1.6,cw*.64).toFixed(1)+'" height="'+Math.max(.8,y2-y1).toFixed(1)+'" fill="'+col+'" opacity=".85"/>'; });
  var hl=function(v,col,lab,dash){ if(v==null||isNaN(v)) return ''; var y=Y(v).toFixed(1);
    return '<line x1="'+L+'" y1="'+y+'" x2="'+(W-R)+'" y2="'+y+'" stroke="'+col+'" stroke-width="1" '+(dash?'stroke-dasharray="3 3"':'')+'/>'
      +'<text x="'+(W-R+3)+'" y="'+(+y+3)+'" font-size="8.5" fill="'+col+'" font-family="monospace">'+lab+' '+(+v).toFixed(3)+'</text>'; };
  if(entry!=null){ s+=hl(entry,'#e9edf3','建',true); if(tpP!=null) s+=hl(entry+d*tpP*0.01,'#4ade9b','TP'); if(slP!=null) s+=hl(entry-d*slP*0.01,'#ff7a8a','SL'); }
  var oi=near(o.getTime()), ci=near(c.getTime());
  if(entry!=null){ var ey=Y(entry); s+='<text x="'+X(oi).toFixed(1)+'" y="'+(d>0?ey+11:ey-4).toFixed(1)+'" font-size="10" text-anchor="middle" fill="#38d6f5">'+(d>0?'▲':'▼')+'</text>'; }
  if(x.exit!=null){ s+='<text x="'+X(ci).toFixed(1)+'" y="'+(Y(+x.exit)+3.5).toFixed(1)+'" font-size="10" text-anchor="middle" fill="#38d6f5">◆</text>'; }
  var lab=function(ms){ var j=new Date(ms+9*3600e3); return (j.getUTCMonth()+1)+'/'+j.getUTCDate()+' '+('0'+j.getUTCHours()).slice(-2)+':'+('0'+j.getUTCMinutes()).slice(-2); };
  s+='<text x="'+L+'" y="'+(H-3)+'" font-size="8.5" fill="#8893a4" font-family="monospace">'+lab(b[0][0])+'</text>';
  s+='<text x="'+(W-R)+'" y="'+(H-3)+'" font-size="8.5" text-anchor="end" fill="#8893a4" font-family="monospace">'+lab(b[b.length-1][0])+'</text>';
  box.innerHTML='<svg viewBox="0 0 '+W+' '+H+'" width="100%" style="display:block">'+s+'</svg>';
}
/* ===== CSVとアプリ決済の突合・統合 =====
   証券会社CSV: 正確な約定日時・建値・決済値・pips
   アプリ決済 : エントリー時のスコア・判断根拠
   ★同じ「1つの取引」が2つの出所から入った場合だけを1件に統合する。
     旧版は許容1時間かつ出所を問わなかったため、「同じペア・同じ損益が近い時刻に2回」起きた
     別々の取引（実データで26分差・27分差の2組）まで潰していた。
     対策：(1)許容を5分に短縮 (2)CSV同士・アプリ同士は絶対に統合しない（出所が違う組み合わせのみ） */
function _hasScore(x){ return x&&x.score!=null&&x.score!==''; }
function _hasPx(x){ return x&&x.entry!=null&&x.entry!==''; }
function _tsOf(x){ var d=_tJst(x.closed_at||''); return d?d.getTime():(x.ts||0); }
/* 出所の判定: 'csv'=約定価格を持つ証券会社データ / 'app'=スコアを持つアプリ決済 / 'manual'=手入力 */
function _srcOf(x){
  var px=_hasPx(x), sc=_hasScore(x);
  if(px&&!sc) return 'csv';
  if(sc&&!px) return 'app';
  if(px&&sc)  return 'both';   // 既に統合済み。これ以上まとめない
  return 'manual';
}
var MERGE_TOL_MS=5*60e3;       // 突合の許容時間（5分）
function mergeTradeSources(tol){
  tol=(tol==null?MERGE_TOL_MS:tol);
  var t=loadTrades();
  var hasPx=_hasPx, hasScore=_hasScore;
  var rich=function(x){ var n=0; if(hasPx(x))n+=2; if(x.pips!=null&&x.pips!=='')n+=1; if(hasScore(x))n+=1; return n; };
  var used=new Array(t.length).fill(false), merged=0, out=[];
  var order=t.map(function(x,i){return i;}).sort(function(p,q){return _tsOf(t[p])-_tsOf(t[q]);});
  for(var oi=0;oi<order.length;oi++){
    var i=order[oi]; if(used[i]) continue;
    var group=[i]; used[i]=true;
    var srcA=_srcOf(t[i]);
    for(var oj=oi+1;oj<order.length;oj++){
      var j=order[oj]; if(used[j]) continue;
      var A=t[i], B=t[j];
      if(A.pair!==B.pair) continue;
      if(+A.yen!==+B.yen) continue;
      if(Math.abs(_tsOf(A)-_tsOf(B))>tol) continue;
      // ★出所が同じものは別取引とみなし統合しない（CSVのみのデータが潰れる事故を防ぐ）
      var srcB=_srcOf(B);
      if(srcA===srcB) continue;
      if(srcA==='both'||srcB==='both') continue;
      if(!((srcA==='csv'&&srcB==='app')||(srcA==='app'&&srcB==='csv'))) continue;
      group.push(j); used[j]=true;
      break;   // 1つのCSV取引に対して統合するアプリ決済は1件だけ
    }
    if(group.length===1){ out.push(t[i]); continue; }
    var repIdx=group.slice().sort(function(x,y){ return rich(t[y])-rich(t[x]); })[0];
    var rep=Object.assign({}, t[repIdx]);
    var csvRec=null, scoreRec=null;
    group.forEach(function(k){ var r=t[k];
      if(hasPx(r)&&!csvRec) csvRec=r;
      if(hasScore(r)&&!scoreRec) scoreRec=r; });
    if(csvRec){ ['closed_at','ts','entry','exit','lot','pips'].forEach(function(k){
      if(csvRec[k]!=null&&csvRec[k]!=='') rep[k]=csvRec[k]; }); }
    if(scoreRec){ ['score','smark','got','signal','rsi','tech','fund','mode','modeSrc','reason','tp','sl','tp_pips','sl_pips','srcId'].forEach(function(k){
      if(scoreRec[k]!=null&&scoreRec[k]!=='') rep[k]=scoreRec[k]; });
      if(scoreRec.opened_at&&scoreRec.closed_at&&scoreRec.opened_at!==scoreRec.closed_at) rep.opened_at=scoreRec.opened_at; }
    if(!rep.opened_at&&rep.closed_at) rep.opened_at=rep.closed_at;
    merged+=(group.length-1);
    out.push(rep);
  }
  saveTrades(out);
  return {merged:merged,dropped:0,total:out.length};
}
function mergeTradesUI(){
  var r=mergeTradeSources();
  renderJournal();
  var m=$('#impmsg');
  if(m) m.innerHTML='<span class="good">統合しました：'+r.merged+'件をCSVとアプリで突合、'+r.dropped+'件の重複を削除 → 現在 '+r.total+'件</span>';
}
/* ===== スコア自動紐付け: 約定時刻に最も近いスナップショットを採用 ===== */
function _loadSnap(){ try{ return JSON.parse(localStorage.getItem('fxnavi_snap')||'[]'); }catch(e){ return []; } }
/* スナップショットは「画面を開いていた時」に5分ごとに残る推測値。
   以前は銘柄と時刻(±90分)だけで最も近いものを採用しており、モードを見て
   いなかった。総合判定はモードごとに変わるので、mtfで入った取引に
   デイの画面で撮ったスナップショットのマークが付くことがある。
   実際モードを何度か切り替えた日は、数分違いで別モードのスナップショットが
   並ぶため、マーク別成績がそのまま狂う。
   モードが分かっている取引は同じモードのものだけを使い、
   窓も±30分に狭める（5分ごとに残るので十分）。
   記録簿(サーバー側)から取れる conf_mark の方が確実なので、そちらが
   入っていればここは動かない。 */
function attachSnapScores(tolMin){
  var tol=(tolMin==null?30:tolMin)*60000;
  var snap=_loadSnap(); if(!snap.length) return {filled:0,total:0,noSnap:true};
  var t=loadTrades(), filled=0, skipped=0;
  t.forEach(function(x){
    if(x.markSrc==='entrylog') return;      // 記録簿の値（エントリー時点）を上書きしない
    if(x.score!=null&&x.score!=='') return;
    var od=_tOpen(x)||_tJst(x.closed_at||''); if(!od) return;
    var want=String(x.pair||'').replace('/','_');
    var ms=od.getTime(), best=null, bd=Infinity;
    snap.forEach(function(s){
      if(s.sym!==want) return;
      // モードが分かっているなら、必ず同じモードのスナップショットを使う
      if(x.mode&&s.mode&&s.mode!==x.mode) return;
      var d=Math.abs(s.t-ms); if(d>tol) return;
      if(d<bd){ bd=d; best=s; }
    });
    if(!best){ skipped++; return; }
    { x.score=best.score; x.smark=best.mark; x.got=best.got;
      if(!x.signal) x.signal=best.signal; if(x.rsi==null||x.rsi==='') x.rsi=best.rsi;
      if(x.tech==null||x.tech==='') x.tech=best.tech; if(x.fund==null||x.fund==='') x.fund=best.fund;
      /* スナップショットの mode は【その時に画面で開いていたモード】であって、
         この建玉のモードとは限らない。出所を残しておかないと、モード別の
         比較にそのまま混ざる。 */
      if(!x.mode){ x.mode=best.mode; x.modeSrc='snap-operating'; }
      // モード不明のまま採用した場合は、後から見分けられるようにしておく
      x.scoreSrc=(x.mode&&best.mode&&best.mode===x.mode)?'snap':'snap-modeunknown';
      filled++; }
  });
  if(filled) saveTrades(t);
  return {filled:filled,total:t.length};
}
/* ===== エントリー記録簿(entry_log.json)の取り込みと突合 =====
   fx_signal.py が新規ポジションごとにサーバ側で残している判断材料
   （スコア・強さ・上位足との関係・設計TP/SL幅）を、証券会社CSVの実約定に紐付ける。

   なぜ要るか: 判断材料はこれまでブラウザ側スナップショット(fxnavi_snap)だけが頼りで、
   これはアプリを開いている間の5分おきにしか記録されない。実測でも406件中30件しか
   スコアが付いておらず、「判定に従うと勝てるのか」を9割以上の取引で検証できなかった。
   entry_log.json は Actions 側で常時記録されるので、突合すれば取りこぼしがなくなる。

   突合キー: 通貨ペア ＋ 建値。記録簿側が意図した設計そのもの（fx_signal.py 参照）。 */
var ENTRYLOG_KEY = 'fxnavi_entrylog';
function _elLoad(){ try{ return JSON.parse(localStorage.getItem(ENTRYLOG_KEY)||'[]'); }catch(e){ return []; } }
function _elSave(a){ try{ localStorage.setItem(ENTRYLOG_KEY, JSON.stringify(a)); }catch(e){} }

function _ghCfg(){ try{ return JSON.parse(localStorage.getItem('fxnavi_gh'))||{}; }catch(e){ return {}; } }

/* リポジトリから entry_log.json を取得して端末に貯める（公開リポなのでトークン不要）。*/
async function entryLogFetch(quiet){
  var c=_ghCfg();
  if(!c.owner||!c.repo){
    if(!quiet) alert('先にダッシュボードの⚙でオーナー/リポジトリを設定してください');
    return 0;
  }
  var url='https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')
          +'/data/entry_log.json?t='+Date.now();
  var got=[];
  try{
    var j;
    if(PRIV.on(await PRIV.publicStatus())){ j=(await PRIV.read('entry_log.json')).data; }
    else{ var r=await fetch(url,{cache:'no-store'});
    if(!r.ok) throw new Error('HTTP '+r.status);
    j=await r.json(); }
    got=(j&&j.entries)||[];
  }catch(e){
    if(!quiet) alert('entry_log.json を取得できませんでした: '+e.message);
    return 0;
  }
  /* 端末側と統合（pos_id、無ければ ペア+建値+時刻 で一意化）。
     同じ記録があれば【サーバ側を優先】する。端末側を優先すると、
     サーバで記録を直しても端末には一生届かない（モードの出所がまさにそれだった）。 */
  var cur=_elLoad(), seen={}, out=[];
  got.concat(cur).forEach(function(x){
    if(!x) return;
    var k=x.pos_id||[x.symbol,x.entry,x.logged_at].join('|');
    if(seen[k]) return; seen[k]=1; out.push(x);
  });
  _elSave(out);
  return Math.max(0, out.length-cur.length);
}

/* 別の取引の記録から付けてしまった判断材料を外す（モード・判定・指標）。
   TP/SL幅は、外す記録と同じ値の時だけ外す（アプリで決済した取引などは自分の値を持っている）。 */
function _elUnlink(x,cands){
  var old=null;
  if(x.elId){ old=_elLoad().filter(function(e){return e&&e.pos_id===x.elId;})[0]||null; }
  if(!old&&cands&&cands.length===1) old=cands[0];
  ['mode','modeSrc','rawScore','strength','mtf','adx','newsNear','rsi','tech','fund','ctxSrc','elSrc','elId'].forEach(function(k){ delete x[k]; });
  if(x.markSrc==='entrylog'){ delete x.smark; delete x.markSrc; delete x.score; }
  if(old){
    if(old.tp_pips!=null&&x.tp_pips===old.tp_pips) delete x.tp_pips;
    if(old.sl_pips!=null&&x.sl_pips===old.sl_pips) delete x.sl_pips;
    if(x.openSrc!=='gmo'&&old.logged_at&&x.opened_at===String(old.logged_at).slice(0,16)+' JST') delete x.opened_at;
  }
}

/* ===== アプリに登録していない取引のモードを、合図の記録から推定する =====
   記録簿は「アプリに＋追加した建玉」しか残らない。登録せずに通知を見て建てた取引は
   モード不明になり、デイとmtfを分けて集計できなかった。アプリが残している合図の記録
   (data/forward_log.json) に、同じ通貨・同じ売買の合図が「建てた時刻の60分前〜5分後」に
   あれば、そのモードの取引とみなす（推定）。建てた時刻がGMOのCSVで分かる取引だけ。 */
var SIG_BEFORE_MIN=60, SIG_AFTER_MIN=5;
/* 五十日（data/gotobi_days.json）。アプリに登録しなかったCSVの取引でも、
   五十日の 7:45〜8:30 に買い、同じ日の 10:05 までに決済したドル円は五十日の取引として数える */
var GOTOBI_DAYS=null;
async function loadGotobiDays(){
  if(GOTOBI_DAYS) return GOTOBI_DAYS;
  var c=_ghCfg(), urls=[];
  if(c.owner&&c.repo) urls.push('https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')+'/data/gotobi_days.json');
  urls.push('./data/gotobi_days.json');
  for(var i=0;i<urls.length;i++){
    try{ var r=await fetch(urls[i]+'?t='+Date.now(),{cache:'no-store'}); if(r.ok){ var j=await r.json(); if(j&&j.days){ GOTOBI_DAYS=j.days; return GOTOBI_DAYS; } } }catch(e){}
  }
  return [];
}
function _jstParts(d){ var j=new Date(d.getTime()+9*3600e3); return {ymd:j.toISOString().slice(0,10), hm:j.getUTCHours()*60+j.getUTCMinutes()}; }
function gotobiInfer(days){
  if(!days||!days.length) return {inferred:0};
  var set={}; days.forEach(function(d){ set[d]=1; });
  var t=loadTrades(), n=0;
  t.forEach(function(x){
    if(x.mode&&MODE_SRC_OK[x.modeSrc]&&x.modeSrc!=='gotobi-rule') return;   // 登録で分かっているものは触らない
    if(String(x.pair||'').replace('_','/')!=='USD/JPY'||String(x.side||'').indexOf('買')<0) return;
    var op=_tOpen(x), cl=_tJst(x.closed_at||''); if(!op||!cl) return;
    var a=_jstParts(op), b=_jstParts(cl);
    if(!set[a.ymd]||a.ymd!==b.ymd) return;
    if(a.hm<7*60+45||a.hm>8*60+30||b.hm>10*60+5) return;
    if(x.mode!=='gotobi'||x.modeSrc!=='gotobi-rule'){ x.mode='gotobi'; x.modeSrc='gotobi-rule'; n++; }
  });
  if(n) saveTrades(t);
  return {inferred:n};
}
async function loadFwdLog(){
  var c=_ghCfg(), urls=[];
  if(c.owner&&c.repo) urls.push('https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')+'/data/forward_log.json');
  urls.push('./data/forward_log.json');
  for(var i=0;i<urls.length;i++){
    try{ var r=await fetch(urls[i]+'?t='+Date.now(),{cache:'no-store'}); if(r.ok){ var j=await r.json(); return (j&&j.entries)||[]; } }catch(e){}
  }
  return [];
}
function signalInfer(fwd){
  if(!fwd||!fwd.length) return {inferred:0};
  var t=loadTrades(), n=0;
  t.forEach(function(x){
    if(x.mode&&x.modeSrc!=='signal') return;          // 記録簿で分かっているものは触らない
    if(x.openSrc!=='gmo') return;
    var op=_tOpen(x); if(!op) return;
    var sym=String(x.pair||'').replace('/','_'), sd=x.side==='買い'?'long':(x.side==='売り'?'short':'');
    if(!sd) return;
    var best=null, bd=Infinity;
    fwd.forEach(function(g){
      if(!g||g.sym!==sym||g.side!==sd||!g.ts) return;
      var d=op.getTime()-(+g.ts);
      if(d<-SIG_AFTER_MIN*60000||d>SIG_BEFORE_MIN*60000) return;
      if(Math.abs(d)<bd){ bd=Math.abs(d); best=g; }
    });
    if(best&&(x.mode!==best.mode||x.sigTs!==best.ts)){
      x.mode=best.mode; x.modeSrc='signal'; x.sigTs=best.ts; x.sigEntry=best.entry; x.sigSrc=best.src||''; n++;
    }
  });
  if(n) saveTrades(t);
  return {inferred:n, total:t.filter(function(x){return x.modeSrc==='signal';}).length};
}

/* 記録簿を既存トレードへ紐付ける。ペア＋建値が一致し、まだ判断材料が無いものだけ埋める。 */
function entryLogAttach(){
  var log=_elLoad(); if(!log.length) return {filled:0,total:0,noLog:true};
  var idx={};
  log.forEach(function(e){
    if(!e||e.symbol==null||e.entry==null) return;
    var k=String(e.symbol).replace('_','/')+'@'+(+e.entry).toFixed(3);
    (idx[k]=idx[k]||[]).push(e);
  });
  /* 同じ建値の記録が複数ある時（同じ値で別の日に建てた等）は、以前は一律で
     新しい方を採っていた。古い取引に新しい記録のモード・判定が付いてしまう。
     建てた時刻が分かっていれば、それに一番近い記録を採る。 */
  /* ★候補が1件でも、時刻が合わなければ採らない。
     以前は「通貨＋建値」が一致する記録が1件だけなら日時を見ずに採っていた。
     実例: 11/05 23:36 に建てて 11/06 01:07 に決済した AUD/JPY 買い 110.796（アプリ未登録・mtfの合図）が、
     3週間前 10/14 15:05 のスイングの記録（たまたま同じ建値）に結び付き、モードも判定もすべて別の取引のものになった。
     記録した時刻は「建てた時刻の30分前〜決済まで」に収まっていること。
     建てた時刻が分からない取引は「決済の14日前〜決済まで」。どちらも分からない時だけ従来どおり。 */
  var EL_BEFORE_MIN=30, EL_MAX_HOLD_D=14;
  var timeOk=function(e,x){
    var t=_tJst(String(e.logged_at||'').slice(0,16)); if(!t) return false;
    var op=(x.openSrc==='gmo')?_tOpen(x):null, cl=_tJst(x.closed_at||'');
    if(op&&t.getTime()<op.getTime()-EL_BEFORE_MIN*60000) return false;
    if(cl&&t.getTime()>cl.getTime()+5*60000) return false;          // 決済より後に記録されたものはあり得ない
    if(!op&&cl&&t.getTime()<cl.getTime()-EL_MAX_HOLD_D*86400000) return false;
    return true;
  };
  var pick=function(arr,x){
    var op=(x.openSrc==='gmo')?_tOpen(x):null, cl=_tJst(x.closed_at||'');
    if(!op&&!cl) return arr.slice().sort(function(a,b){return String(b.logged_at||'').localeCompare(String(a.logged_at||''));})[0];
    var ok=arr.filter(function(e){ return timeOk(e,x); });
    if(ok.length<=1) return ok[0]||null;
    var ref=op||cl, best=null, bd=Infinity;
    ok.forEach(function(e){
      var t=_tJst(String(e.logged_at||'').slice(0,16)); var d=Math.abs(t.getTime()-ref.getTime());
      if(d<bd){ bd=d; best=e; }
    });
    return best;
  };
  /* 建値が完全一致しない時の予備。アプリに登録した建値と、GMOで実際に約定した建単価が
     数銭ずれることがある（成行のすべり等）。同じ通貨・同じ売買で、建値の差が2銭以内、
     しかも GMO の建てた時刻と記録した時刻が15分以内のものだけを同じ取引とみなす。
     時刻が分からない取引（建単価・建日時の無いCSV）には使わない（取り違えるより不明の方がよい）。 */
  var EL_NEAR_PRICE=0.02, EL_NEAR_MIN=15;
  var byPair={};
  log.forEach(function(e){
    if(!e||e.symbol==null||e.entry==null) return;
    var k=String(e.symbol).replace('_','/'); (byPair[k]=byPair[k]||[]).push(e);
  });
  var near=function(x){
    if(x.openSrc!=='gmo') return null;
    var od=_tOpen(x); if(!od) return null;
    var side=String(x.side||'').charAt(0), best=null, bd=Infinity;
    (byPair[String(x.pair||'')]||[]).forEach(function(e){
      if(side&&e.side&&String(e.side).charAt(0)!==side) return;
      if(Math.abs((+e.entry)-(+x.entry))>EL_NEAR_PRICE+1e-9) return;
      var t=_tJst(String(e.logged_at||'').slice(0,16)); if(!t) return;
      var d=Math.abs(t.getTime()-od.getTime());
      if(d<=EL_NEAR_MIN*60000&&d<bd){ bd=d; best=e; }
    });
    return best;
  };
  var t=loadTrades(), filled=0, fixed=0, fuzzy=0, linkedIds=0, unlinked=0;
  t.forEach(function(x){
    if(x.entry==null||x.entry==='') return;
    var arr=idx[String(x.pair||'')+'@'+(+x.entry).toFixed(3)];
    var e=arr?pick(arr,x):null;
    if(!e){ e=near(x); if(e&&!x.elSrc) fuzzy++; }
    if(!e){
      // 以前の決め方で結び付いていたが、時刻が合わない＝別の取引の記録。付けた判断材料を外す
      if(x.elSrc==='entrylog'){ _elUnlink(x,arr||[]); unlinked++; }
      return;
    }
    // 振り返り用に、どの記録簿の行と結び付いたかを残す（取引をタップした時の詳細に使う）
    if(e.pos_id&&x.elId!==e.pos_id){ x.elId=e.pos_id; linkedIds++; }
    /* 既に紐付け済みでも、判定マークがスナップショット由来なら付け直す。
       スナップショットは5分ごとのサンプルなので、エントリーした瞬間の値とは
       限らない。実例: 9/10 19:33 の USD/JPY は記録簿では 🟡保留・検討(54%)
       なのに、履歴には 🔴 と出ていた。マーク別成績が狂う。 */
    var needFix=(x.markSrc!=='entrylog'&&e.conf_mark);
    /* モードの出所(modeSrc)は後から足した項目なので、それ以前に紐付けた取引には
       入っていない。入っていないと「当時の運用モードを書いただけ」の札を
       建玉のモードとして数えてしまう(mtf 14件の誤り)ので、出所が記録簿と
       合うまでは紐付け済みでも通す。 */
    var needMode=(e.mode&&x.modeSrc!==(e.mode_src||'operating'));
    if(x.elSrc&&!needFix&&!needMode) return;
    if(x.tp_pips==null&&e.tp_pips!=null) x.tp_pips=e.tp_pips;
    if(x.sl_pips==null&&e.sl_pips!=null) x.sl_pips=e.sl_pips;
    if(x.rawScore==null&&e.score!=null) x.rawScore=e.score;     // -1〜+1 の総合スコア
    if(!x.evi&&e.evi) x.evi=e.evi;                             // 建てた時の根拠 {pts,g,st}
    if(!x.strength&&e.strength) x.strength=e.strength;          // 強／標準／弱
    if(!x.mtf&&e.mtf_vs_entry) x.mtf=e.mtf_vs_entry;            // 順張り／逆行／レンジ
    if(x.adx==null&&e.adx!=null) x.adx=e.adx;
    if(x.newsNear==null&&e.news_near!=null) x.newsNear=e.news_near;
    if(!x.opened_at&&e.logged_at) x.opened_at=e.logged_at.slice(0,16)+' JST';
    /* ★モードは記録簿からしか取れない。GMOのCSVには当然入っていないし、
       ブラウザのスナップショットは画面を開いていた時しか残らない。
       これが欠けると、期待値が確定でマイナスのデイ(-0.079R)と
       mtf(+0.065R)が同じ集計に混ざり、どの数字も意味を失う。 */
    /* ★モードは出所ごと持ち回る。
       2026-09-11 より前の記録は、建玉自身のモードではなく【その時の運用モード】を
       そのまま書いていた。記録簿は 2026-08-10 から、mode.json は 8/26 からなので、
       8月ぶんは運用モードという概念すら無い時期のもの。
       実害の証拠: mtf と書かれた6件は 9/02〜9/08 のものだが、その期間の mtf は
       7,088サンプル中シグナル1件しか出していない＝mtfの取引ではあり得ない。
       間違ったモードは、モード不明より悪い（比較を黙って壊す）。 */
    if(e.mode){ x.mode=e.mode; x.modeSrc=e.mode_src||'operating'; }
    /* 総合判定（マーク別成績の元）。
       記録簿の conf_* はアプリが【エントリーした瞬間】に保存した値なので、
       5分ごとのスナップショットより正確。既に入っていても上書きする。 */
    if(e.conf_mark){
      if(x.smark!==e.conf_mark||x.markSrc!=='entrylog') fixed++;
      x.smark=e.conf_mark; x.markSrc='entrylog';
      if(e.conf_pct!=null) x.score=e.conf_pct;
    }else if((x.score==null||x.score==='')&&e.conf_pct!=null){ x.score=e.conf_pct; }
    if((x.rsi==null||x.rsi==='')&&e.rsi!=null) x.rsi=e.rsi;
    if((x.tech==null||x.tech==='')&&e.tech!=null) x.tech=e.tech;
    if((x.fund==null||x.fund==='')&&e.fund!=null) x.fund=e.fund;
    // entry=エントリー時点の値 / logged=記録した時の値（後者は参考値）
    if(!x.ctxSrc&&e.ctx_src) x.ctxSrc=e.ctx_src;
    x.elSrc='entrylog'; filled++;
  });
  if(filled||linkedIds||unlinked) saveTrades(t);
  var linked=t.filter(function(x){return x.elSrc==='entrylog';}).length;
  var first=log.map(function(e){return String(e&&e.logged_at||'');}).filter(Boolean).sort()[0]||'';
  return {filled:filled,total:t.length,fixed:fixed,linked:linked,fuzzy:fuzzy,unlinked:unlinked,firstLog:first.slice(0,10)};
}

/* CSV取込だけで集計が成立しているかの自己診断。
   決済結果はCSVから、モードや判断材料は記録簿から来る。
   どちらかが欠けると集計は黙って壊れるので、割合を出して見えるようにする。 */
function coverageNote(){
  var t=loadTrades();
  if(!t.length) return '<span class="warn">決済履歴がまだありません。GMOの約定履歴CSVを取り込んでください。</span>';
  var n=t.length;
  var mode=t.filter(function(x){return !!x.mode;}).length;
  var mark=t.filter(function(x){return x.score!=null&&x.score!=='';}).length;
  var open=t.filter(function(x){return x.openSrc==='gmo'||x.elSrc==='entrylog';}).length;
  /* モード不明を「記録簿を始める前」と「始めた後」に分ける。
     始める前（記録簿は 2026-08-10 から）の取引は、後から直す手段が無い。毎回赤で出しても
     やれることが無いので、灰色で件数だけ出す。始めた後の未登録だけを、月ごとの件数つきで警告する。 */
  var first=(_elLoad().map(function(e){return String(e&&e.logged_at||'');}).filter(Boolean).sort()[0]||'').slice(0,10);
  var day=function(x){ var s=String(x.opened_at||x.closed_at||''); return s.slice(0,10); };
  var unk=t.filter(function(x){return !x.mode;});
  var old=first?unk.filter(function(x){var d=day(x); return d&&d<first;}):[];
  var recent=unk.filter(function(x){return old.indexOf(x)<0;});
  var byM={}; recent.forEach(function(x){ var m=day(x).slice(0,7)||'不明'; byM[m]=(byM[m]||0)+1; });
  var months=Object.keys(byM).sort().reverse().map(function(m){
    return (m==='不明'?'日付不明':(+m.slice(5,7))+'月')+' '+byM[m]+'件'; }).join('・');
  var ok=(recent.length===0);
  var est=t.filter(function(x){return x.modeSrc==='signal';}).length;
  return '<b>集計に使える状態</b>：決済 '+n+'件 ／ モード判明 <b class="'+(ok?'good':'warn')+'">'
    +mode+'件</b>'+(est?'（うち合図から推定 '+est+'件）':'')+' ／ 判定あり '+mark+'件 ／ エントリー時刻あり '+open+'件'
    +(old.length?'<br><span style="color:var(--mut)">記録簿を始める前（'+first+'より前）の取引'+old.length
      +'件はモードが分からないため、モード別の集計から外しています（後からは直せません。問題ありません）。</span>':'')
    +(recent.length?'<br><span class="warn">記録簿を始めた後で、アプリに登録していない取引が'+recent.length+'件あります（'+months+'）。'
      +'これらはデイとmtfを分けて集計できません。エントリー時にアプリの「＋追加」で登録してください。</span>'
      :'<br><span class="good">記録簿を始めた後の取引は、すべてモードが判明しています。</span>');
}

async function entryLogSync(){
  var added=await entryLogFetch(false);
  var r=entryLogAttach();
  try{ gotobiInfer(await loadGotobiDays()); }catch(e){}
  var si={inferred:0,total:0}; try{ si=signalInfer(await loadFwdLog()); }catch(e){}
  try{
    var c=_ghCfg();
    if(c.owner&&c.repo){
      var base='https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')+'/';
      var st=null;
      try{ var sr=await fetch(base+'data/status.json?t='+Date.now(),{cache:'no-store'});
           if(sr.ok) st=await sr.json(); }catch(e){}
      // 長期検証(1日1回)があればそちらを使う。直近8日ぶんの status.json より母数が多い。
      var bt=null;
      try{ var br=await fetch(base+'data/backtest.json?t='+Date.now(),{cache:'no-store'});
           if(br.ok) bt=await privReview(await br.json()); }catch(e){}
      if(bt) BT_CACHE=bt;
      renderExitPolicies(st, bt);
      try{ if(typeof renderProfitPanels==='function') renderProfitPanels(); }catch(e){ console.warn(e); }
      try{ renderModeCompare(); }catch(e){ console.warn(e); }
      try{ renderSweep(bt, (st&&st.mode)||'day'); }catch(e){ console.warn(e); }
      try{ renderRegimeBands(bt, (st&&st.mode)||'day'); }catch(e){ console.warn(e); }
    }
  }catch(e){ console.warn('検証データの取得に失敗', e); }
  var el=document.getElementById('impmsg');
  /* 「今回新しく紐付いた数」が0でも、前回までに紐付いていれば正常。
     以前は新しく紐付いた数だけを見て、毎回「建値が一致する取引がありません」と赤で出していた。 */
  if(el) el.innerHTML='<span class="good">記録簿を'+_elLoad().length+'件保持（新規'+added+'件）／ '
    +'紐付け済み '+(r.linked||0)+'件（今回 新たに'+r.filled+'件）</span>'
    +(r.fuzzy?('<br><span class="good">うち'+r.fuzzy+'件は、建値が数銭ずれていたが、建てた時刻が一致したので紐付けました</span>'):'')
    +(r.unlinked?('<br><span class="warn">時刻が合わない記録に結び付いていた'+r.unlinked+'件を外しました（建値がたまたま同じだった別の取引の記録でした）</span>'):'')
    +(si.total?('<br><span class="good">アプリに登録していない取引のうち'+si.total+'件は、合図の記録からモードを推定しました（目印に「推定」）</span>'):'')
    +(r.fixed?('<br><span class="good">うち'+r.fixed+'件は判定マークを記録簿の値（エントリー時点）に直しました</span>'):'')
    +((r.linked||r.noLog)?'':'<br><span class="warn">記録簿と一致する取引が1件もありませんでした。CSVを「建単価つき」で取り込んでいるかご確認ください。</span>')
    +'<br>'+coverageNote();
  try{ renderJournal(); }catch(e){}
}

/* ===== コスト最小化パネル =====
   実績406件の内訳で、判定材料のある4通貨の損失(-8,654円)は
   支払ったスプレッド(約8,770円)とほぼ同額だった。
   期待値がゼロ近辺である以上、損益を動かせるのはコストだけなので、
   どの設定なら1件あたりいくら払うのかを円で並べる。 */
var SPREAD_PIPS_T = {USD_JPY:0.2, EUR_JPY:0.4, GBP_JPY:0.9, AUD_JPY:0.5};
/* 1R(=SL幅)の最終手段の目安。SL幅は ATR×係数 なので相場の値幅で動く。
   ここに固定値を置いていた頃は、デイを 9.0pips としていた（実測は12.3、
   いまの値幅なら25前後）。1件あたりのRが2倍以上ずれて、実測の棒が
   検証の棒と比べものにならなくなる。
   まず backtest.json から通貨ごとに逆算し（下の slFallback）、それも
   無い時だけこの値を使う。値は1年ぶんの実測から出したもの。 */
var MODE_SL_PIPS  = {scalp:2.1, day:12.3, swing:33.1, mtf:16.9, gotobi:30};
var MODE_LABEL_T  = {scalp:'スキャル(1分)', day:'デイ(15分)', swing:'スイング(1時間)', mtf:'mtf(上位足押し目)', gotobi:'🗓 五十日(仲値)'};
var MODE_ORDER_T  = ['gotobi','mtf','swing','day','scalp'];
// モードの出所として信用できるもの（それ以外は当時の画面モードの写し）
//   gotobi-rule = 五十日の8時台に買い・10時までに決済したドル円（日付と時刻で決まるので推定ではない）
var MODE_SRC_OK   = {position:1, recovered:1, 'gotobi-rule':1};
// 1通貨あたり月あたりのシグナル数。backtest.json の実測から算出（営業日21日換算）。
//   scalp 4550件/12日/4通貨 = 94.8件/日 → 約1,990件/月
//   day   4033件/261日/4通貨 = 3.86件/日 → 約81件/月
//   swing  396件/261日/4通貨 = 0.38件/日 → 約8件/月
// コストは1回いくらより「月にいくら払うか」で効く。
var MODE_TRADES_PER_MONTH = {scalp:1990, day:81, swing:8, mtf:15};

/* ===== モード別 実績くらべ =====
   4つのモードは期待値がまるで違う（1年ぶんの実測）。
     mtf +0.063R / スイング +0.018R / デイ -0.077R / スキャル -0.300R
   なのに実績は全部ひとまとめに出ていたので、どのモードで勝って
   どこで負けているのかが見えなかった。
   ここでは実データ(CSV)をモード別に並べ、同じ表にバックテストの期待値も
   置いて「実際が読みどおりか」を比べられるようにする。
   件数が少ないうちは実測よりバックテストの方が当てになるので、
   件数と独立イベント数を必ず一緒に出す。 */
var BT_CACHE=null;
function _tradeYen(x){ return (x.close_yen!=null)?+x.close_yen:(+x.yen||0); }
/* SL幅の代用値。バックテストは1件ごとに spread/SL幅 をコスト(cost_r)として
   残しているので、スプレッドを割り戻せば通貨ごとの平均SL幅が出る。
   固定値と違って、検証をやり直すたびに今の値幅へ追従する。 */
function slFallback(mode,pair){
  try{
    var sym=String(pair||'').replace('/','_');
    var v=((BT_CACHE&&BT_CACHE.modes)||{})[mode];
    var c=v&&v.symbols&&v.symbols[sym]&&v.symbols[sym].policies
          &&v.symbols[sym].policies.advice&&v.symbols[sym].policies.advice.cost_r;
    var sp=SPREAD_PIPS_T[sym];
    if(c>0&&sp>0) return sp/c;
  }catch(e){}
  return MODE_SL_PIPS[mode];
}
/* 設計SL/TP幅。記録簿由来は sl_pips/tp_pips、以前のアプリ決済取込は sl/tp に入れていた。 */
function _slOf(x){ var v=(x.sl_pips!=null&&x.sl_pips!=='')?+x.sl_pips:((x.sl!=null&&x.sl!=='')?+x.sl:NaN); return (v>0&&isFinite(v))?v:null; }
function _tpOf(x){ var v=(x.tp_pips!=null&&x.tp_pips!=='')?+x.tp_pips:((x.tp!=null&&x.tp!=='')?+x.tp:NaN); return (v>0&&isFinite(v))?v:null; }
function _tradeR(x){
  // 1R = その取引のSL幅。記録簿から取れない時だけ、通貨ごとの平均で代用する。
  var p=(x.pips!=null&&x.pips!=='')?+x.pips:null; if(p==null||!isFinite(p)) return null;
  var sl=_slOf(x); if(sl==null) sl=slFallback(x.mode,x.pair);
  return (sl&&isFinite(sl))?p/sl:null;
}
/* 同じ時間帯に同じ方向で持った取引は、4通貨とも対円なので一斉に同じ結果になる。
   件数のまま勝率を見ると、実際より多く検証したように見える。
   ダッシュボードの前向き検証と同じ数え方をここでも使う。 */
function _tradeClusters(rows){
  var xs=rows.map(function(x){
    var o=_tOpen(x), c=_tJst(x.closed_at||'');
    return {side:x.side||'', s:(o?o.getTime():(x.ts||0)), e:(c?c.getTime():(x.ts||0))};
  }).sort(function(a,b){return a.s-b.s;});
  var cl=[];
  xs.forEach(function(x){
    for(var i=0;i<cl.length;i++){var g=cl[i];
      if(g.side===x.side&&x.s<=g.e&&x.e>=g.s){g.s=Math.min(g.s,x.s);g.e=Math.max(g.e,x.e);g.n++;return;}}
    cl.push({side:x.side,s:x.s,e:x.e,n:1});
  });
  return cl.length;
}
function _btExpect(mode){
  if(mode==='gotobi'){
    // 五十日は23年の検証（OCO 利確+50・損切り−30・9:55決済）。1R＝損切り幅
    try{
      var o=BT_CACHE&&BT_CACHE.gotobi_oco, pk=o&&o.pick; if(!pk) return null;
      var v=(o.variants||[]).filter(function(x){return x.tp===pk.tp;})[0], a=v&&v.judge&&v.judge.all, sl=pk.sl||30;
      return a?{r:a.avg_pips/sl, lo:a.ci_lo/sl, hi:a.ci_hi/sl, n:a.n}:null;
    }catch(e){ return null; }
  }
  try{
    var v=((BT_CACHE&&BT_CACHE.modes)||{})[mode];
    var a=v&&v.policies&&v.policies.advice;
    return a?{r:a.avg_r,lo:a.ci_lo,hi:a.ci_hi,n:a.n}:null;
  }catch(e){ return null; }
}
function renderModeCompare(){
  var el=document.getElementById('modecmp'); if(!el) return;
  var t=loadTrades();
  if(!t.length){ el.innerHTML=''; return; }
  var by={}, unknown=[], stale=0;
  t.forEach(function(x){
    /* 信用するのは出所が分かっているものだけ。
         position  = 建玉ごとにモードを保存したもの（9/11以降）
         recovered = 記録されたTP/SL幅からモードを割り出したもの
       operating（当時の運用モードを書いただけ）や snap-operating
       （その時に画面で開いていたモード）は、実際に取引したモードとは
       限らないので、モード不明として扱う。 */
    if(x.mode&&!MODE_SRC_OK[x.modeSrc]){ stale++; unknown.push(x); return; }
    if(x.mode&&MODE_LABEL_T[x.mode]) (by[x.mode]=by[x.mode]||[]).push(x);
    else unknown.push(x);
  });
  var rows='', any=false;
  // 実測とバックテストを同じ倍率で並べるため、先に幅の基準を決める
  var vals=[];
  MODE_ORDER_T.forEach(function(m){
    var g=by[m]||[]; var rs=g.map(_tradeR).filter(function(v){return v!=null;});
    if(rs.length) vals.push(Math.abs(rs.reduce(function(a,b){return a+b;},0)/rs.length));
    var b=_btExpect(m); if(b) vals.push(Math.abs(b.r));
  });
  var scale=Math.max(0.15, Math.max.apply(null, vals.concat([0.1])));
  var f=function(v,d){return (v>=0?'+':'')+v.toFixed(d);};
  var cls=function(v){return v==null?'':(v>0?'good':(v<0?'warn':''));};
  // 棒は中央を0として左右に伸ばす。幅は%なので画面幅に追従する。
  var bar=function(v,col){
    var fill='';
    if(v!=null){
      var w=Math.min(50, Math.abs(v)/scale*50);
      fill='<i style="background:'+col+';'
        +(v<0?('right:50%;width:'+w.toFixed(1)+'%'):('left:50%;width:'+w.toFixed(1)+'%'))+'"></i>';
    }
    return '<span class="mtrack"><span class="z"></span>'+fill+'</span>';
  };
  MODE_ORDER_T.forEach(function(m){
    var g=by[m]||[], b=_btExpect(m);
    if(!g.length&&!b) return;
    any=true;
    var n=g.length;
    var wins=g.filter(function(x){return _tradeYen(x)>0;}).length;
    var net=g.reduce(function(a,x){return a+_tradeYen(x);},0);
    var rs=g.map(_tradeR).filter(function(v){return v!=null;});
    var avgR=rs.length?rs.reduce(function(a,b2){return a+b2;},0)/rs.length:null;
    var ind=n?_tradeClusters(g):0;
    /* 件数が少ないモードは、平均だけ見ても意味が分からない。
       「5件」が別々の5回なのか、同じ日に同じ方向へ並べた1回なのかで
       まるで話が違うので、期間と売買の内訳を必ず添える。 */
    var span='';
    if(n&&n<20){
      var ds=g.map(function(x){var o=_tOpen(x);return o?o.getTime():(x.ts||0);})
              .filter(function(v){return v>0;}).sort(function(a,b2){return a-b2;});
      var buy=g.filter(function(x){return String(x.side||'').indexOf('買')>=0;}).length;
      var sell=g.filter(function(x){return String(x.side||'').indexOf('売')>=0;}).length;
      var md=function(v){return new Date(v).toLocaleString('ja-JP',
        {timeZone:'Asia/Tokyo',month:'numeric',day:'numeric'});};
      var days={}; ds.forEach(function(v){days[md(v)]=1;});
      if(ds.length) span=md(ds[0])+(ds.length>1&&md(ds[0])!==md(ds[ds.length-1])
          ?'〜'+md(ds[ds.length-1]):'')+'の'+Object.keys(days).length+'日'
          +(buy&&sell?('・買'+buy+'/売'+sell):(buy?'・すべて買い':(sell?'・すべて売り':'')));
    }
    rows+='<div class="mrow">'
      +'<div class="mhead"><span class="mname">'+MODE_LABEL_T[m]+'</span>'
      +'<span class="mnet '+(net>0?'good':(net<0?'warn':''))+'">'
      +(n?(net>=0?'+':'')+Math.round(net).toLocaleString()+'円':'取引なし')+'</span></div>'
      +'<div class="mmeta">'+(n?(n+'件'+(ind<n?'（独立'+ind+'）':'')+' ／ 勝率'+Math.round(wins/n*100)+'%'
           +(rs.length<n?' ／ R算出'+rs.length+'件':'')
           +(span?'<br>'+span:'')):'—')+'</div>'
      +'<div class="mbar"><span class="l">実測</span>'
      +'<span class="v '+cls(avgR)+'">'+(avgR!=null?f(avgR,2)+'R':'—')+'</span>'
      +bar(avgR,'var(--gold)')+'</div>'
      +'<div class="mbar"><span class="l">検証</span>'
      +'<span class="v '+cls(b?b.r:null)+'">'+(b?f(b.r,3)+'R':'—')+'</span>'
      +bar(b?b.r:null,'#5b7fa8')+'</div>'
      +'</div>';
  });
  if(!any){ el.innerHTML=''; return; }
  var small=Object.keys(by).filter(function(m){return by[m].length&&by[m].length<20;});
  el.innerHTML='<h2 class="sec">モード別 実績くらべ</h2><div class="card">'+rows
    +'<div class="note">'
    +'<b>実測</b>＝あなたの取引1件あたりの損益をSL幅で割った値（金色）。'
    +'<b>検証</b>＝1年ぶんのバックテスト（青・利確推奨で決済・スプレッド控除後）。'
    +'左右の棒は同じ倍率で、中央が0です。<br>'
    +'<b>独立</b>は、同じ時間帯に同じ方向で持った取引を1回として数えた数です。'
    +'4通貨とも対円なので、円が動けば同方向の取引は一斉に同じ結果になります。'
    +'件数だけ見ると実際より多く検証したように見えます。'
    +(small.length?'<br><span class="warn">件数が少ないモードがあります（'
        +small.map(function(m){return MODE_LABEL_T[m]+' '+by[m].length+'件';}).join('・')
        +'）。この段階では実測より検証値の方が当てになります。</span>':'')
    +(unknown.length?'<br><span class="warn">モード不明が'+unknown.length+'件あります（上の集計に入っていません）。'
        +'うち'+(unknown.length-stale)+'件は、記録簿に該当する記録が無いものです。'
        +'記録を付け始めたのが 2026-08-10 なので、それより前の取引には材料そのものがありません。'
        +'（記録簿をまだ取り込んでいない場合は「🧠 記録簿を取込」で減ります。）</span>':'')
    +(stale?'<br><span class="warn">うち<b>'+stale+'件</b>は、モードらしきものは残っているが、'
        +'それが<b>建玉自身のモードだと確認できない</b>ものです。'
        +'2026-09-11 より前は、記録簿にもスナップショットにも「その時に画面で開いていたモード」を'
        +'そのまま書いていました。間違ったモードは比較を黙って壊すので、モード不明として扱っています。'
        +'記録簿に残っているぶんは、記録されたTP/SL幅からモードを割り出し直してあります'
        +'（TP/SL幅はモードごとの係数だけで決まるため）。ここに残るのは、記録簿そのものが無い取引です。'
        +'</span>':'')
    +(BT_CACHE?'':'<br><span class="warn">検証Rが「—」です。「🧠 記録簿を取込」を押すと読み込まれます。</span>')
    +'</div></div>';
}

function renderCostPanel(){
  var el=document.getElementById('costpanel'); if(!el) return;
  var t=loadTrades();
  var yen=function(x){ return (x.close_yen!=null)?+x.close_yen:(+x.yen||0); };
  // 実際に使っているロットを推定（記録に lot があるものの中央値）
  var lots=t.map(function(x){return +x.lot;}).filter(function(v){return v>=1000;}).sort(function(a,b){return a-b;});
  var lot=lots.length?lots[Math.floor(lots.length/2)]:10000;
  var pipYen=lot*0.01;                       // 円ペアは1pips=0.01円

  var rows='';
  Object.keys(MODE_SL_PIPS).forEach(function(mode){
    Object.keys(SPREAD_PIPS_T).forEach(function(sym){
      var sp=SPREAD_PIPS_T[sym], sl=slFallback(mode,sym);
      var per=sp*pipYen, mon=per*MODE_TRADES_PER_MONTH[mode];
      rows+='<tr data-c="'+mon+'"><td>'+MODE_LABEL_T[mode]+'</td><td>'+sym.replace('_','/')+'</td>'
        +'<td>'+Math.round(per).toLocaleString()+'円</td>'
        +'<td class="'+(sp/sl>=0.15?'bad':'')+'">'+Math.round(sp/sl*100)+'%</td>'
        +'<td class="'+(mon>=5000?'bad':(mon<500?'good':''))+'"><b>'+Math.round(mon).toLocaleString()+'円</b></td></tr>';
    });
  });
  // 安い順に並べ替え
  var tmp=document.createElement('tbody'); tmp.innerHTML=rows;
  var sorted=Array.prototype.slice.call(tmp.children).sort(function(a,b){
    return (+a.dataset.c)-(+b.dataset.c); });

  // 対応外ペアの実績
  var off=t.filter(function(x){ return x.pair && COVERED_PAIRS.indexOf(x.pair)<0; });
  var offYen=off.reduce(function(a,x){return a+yen(x);},0);
  var cov=t.filter(function(x){ return COVERED_PAIRS.indexOf(x.pair)>=0; });
  var covYen=cov.reduce(function(a,x){return a+yen(x);},0);

  var lead='';
  if(off.length && cov.length){
    lead='<div style="padding:9px 12px;border:1px solid var(--down);border-radius:9px;'
      +'font-size:12.5px;line-height:1.8;margin-bottom:10px">'
      +'⛔ <b>判定材料の無いペアが損失の'+Math.round(offYen/(offYen+covYen)*100)+'%を占めています。</b><br>'
      +'該当 '+off.length+'件（'+escHtml(Array.from(new Set(off.map(function(x){return x.pair;}))).join('・'))+'）で '
      +Math.round(offYen).toLocaleString()+'円。1件あたり '+Math.round(offYen/off.length).toLocaleString()+'円で、'
      +'4通貨（1件あたり '+Math.round(covYen/cov.length).toLocaleString()+'円）の'
      +Math.round((offYen/off.length)/(covYen/cov.length))+'倍の損失率です。<br>'
      +'アプリはこれらを一切計算していません。<b>やめるだけで確実に損失が減ります。</b></div>';
  }

  el.innerHTML=lead
    +'<table><thead><tr><th>スタイル</th><th>ペア</th><th>1往復</th><th>1リスク比</th>'
    +'<th>月あたり</th></tr></thead>'
    +'<tbody>'+sorted.map(function(tr){return tr.outerHTML;}).join('')+'</tbody></table>'
    +'<div class="note">記録から推定したロット <b>'+lot.toLocaleString()+'通貨</b> での金額です。'
    +'これは勝っても負けても<b>必ず払う</b>ぶん。<br>'
    +'「月あたり」は、アプリのシグナルに全部乗った場合の支払額（実測したシグナル頻度で計算）。'
    +'1回のコストは同じでも、回数が違うので月額は大きく変わります。<br>'
    +'期待値がゼロ近辺である以上、動かせるのはここだけです。上ほど安い設定です。</div>';
}

/* ===== しきい値スイープ と アウトオブサンプル検証 =====
   「スコアが強い時だけ入れば勝てるのか」を、事後の切り分けではなく
   運用ルールとして回した結果で見る。
   ただし何通りも試せば偶然どれかは良く見えるので、前半だけで選んだしきい値を
   後半（選定に使っていないデータ）で検証した結果を必ず並べて出す。 */
/* mtfは押し目/戻りのRSI基準で入るため、スコアのしきい値を振っても
   エントリー地点が1つも変わらない（全通り同じ結果になる）。
   振るべきなのはRSI基準なので、モードに応じて表を出し分ける。 */
function renderPullbackSweep(el, m){
  var cur=m.pullback||[];
  var rows=(m.pullback_sweep||[]).map(function(r){
    var v=r.advice||r.tp_sl; if(!v) return '';
    var und=(v.ci_lo<0&&v.ci_hi>0);
    var isCur=(r.lo===cur[0]&&r.hi===cur[1]);
    return '<tr'+(isCur?' style="font-weight:800"':'')+'><td>'+r.lo+' / '+r.hi+(isCur?'（現在）':'')+'</td>'
      +'<td>'+v.n+'</td><td>'+v.winrate+'%</td>'
      +'<td class="'+(und?'':(v.avg_r>=0?'good':'bad'))+'">'+(v.avg_r>=0?'+':'')+v.avg_r.toFixed(3)+'</td>'
      +'<td style="font-size:11px;opacity:.8">'+(v.ci_lo>=0?'+':'')+v.ci_lo.toFixed(3)
      +'〜'+(v.ci_hi>=0?'+':'')+v.ci_hi.toFixed(3)+(und?'<br><b>判定不能</b>':'')+'</td></tr>';
  }).join('');
  var h=m.pullback_holdout, hb='';
  if(h&&h.first_half&&h.second_half){
    var f=h.first_half, sec=h.second_half;
    var held=(sec.avg_r>0&&sec.ci_lo>0), kept=(sec.avg_r>0);
    hb='<div style="margin-top:10px;padding:9px 12px;border:1px solid '
      +(held?'var(--up)':'var(--down)')+';border-radius:9px;font-size:12.5px;line-height:1.8">'
      +'<b>過学習チェック（前半で選び、後半で試す）</b><br>'
      +'前半だけを見て最良だったRSI基準: <b>'+(h.best||[]).join(' / ')+'</b>'
      +'（前半 '+(f.avg_r>=0?'+':'')+f.avg_r.toFixed(3)+'R / n='+f.n+'）<br>'
      +'それを後半（選定に使っていないデータ）で試すと: <b class="'+(kept?'good':'bad')+'">'
      +(sec.avg_r>=0?'+':'')+sec.avg_r.toFixed(3)+'R</b>'
      +'（n='+sec.n+' / 95%区間 '+(sec.ci_lo>=0?'+':'')+sec.ci_lo.toFixed(3)
      +'〜'+(sec.ci_hi>=0?'+':'')+sec.ci_hi.toFixed(3)+'）<br>'
      +(held?'✅ 後半でもプラスを保っています。'
            :(kept?'⚠️ 後半もプラスですが区間が0をまたぐため、まだ優位性があるとは言えません。'
                  :'⛔ <b>後半では再現しませんでした。</b>前半の良さは過去に合わせただけの数字です。'))
      +'</div>';
  }
  el.innerHTML='<table><thead><tr><th>RSI基準<br><span style="font-weight:400;opacity:.7">買い/売り</span></th>'
    +'<th>件数</th><th>勝率</th><th>期待R/回</th><th>95%区間</th></tr></thead>'
    +'<tbody>'+rows+'</tbody></table>'
    +'<div class="note">このモードは「上位足の方向へ、RSIがここまで戻ったら入る」で判定します。'
    +'スコアのしきい値は使っていないので、振るべきなのはこちらです。<br>'
    +'数字を小さく（例 45/55）するほど浅い戻りで入るので件数は増えますが、'
    +'その一回一回は上位足の方向へ十分引きつけられていません。<br>'
    +'<b>'+((m.pullback_sweep||[]).length)+'通り試せば、優位性が無くても偶然どれかは良く見えます。</b>'
    +'下の過学習チェックで再現するかを必ず確認してください。</div>'+hb;
}
function renderSweep(backtest, mode){
  var el=document.getElementById('sweep'); if(!el) return;
  var m=backtest&&backtest.modes&&backtest.modes[mode];
  if(m&&m.pullback_sweep&&m.pullback_sweep.length){ renderPullbackSweep(el, m); return; }
  if(!m||!m.sweep||!m.sweep.length){
    el.innerHTML='<div class="note">長期検証(backtest.json)がまだありません。毎日05:30に自動生成されます。</div>';
    return;
  }
  var rows=m.sweep.map(function(r){
    var v=r.advice||r.tp_sl; if(!v) return '';
    var und=(v.ci_lo<0&&v.ci_hi>0);
    var cur=(Math.abs(r.th-(m.current_th||0.40))<1e-9);
    return '<tr'+(cur?' style="font-weight:800"':'')+'><td>'+r.th.toFixed(2)+(cur?'（現在）':'')+'</td>'
      +'<td>'+v.n+'</td><td class="'+(und?'':(v.avg_r>=0?'good':'bad'))+'">'
      +(v.avg_r>=0?'+':'')+v.avg_r.toFixed(3)+'</td>'
      +'<td style="font-size:11px;opacity:.8">'+(v.ci_lo>=0?'+':'')+v.ci_lo.toFixed(3)
      +'〜'+(v.ci_hi>=0?'+':'')+v.ci_hi.toFixed(3)+(und?'<br><b>判定不能</b>':'')+'</td></tr>';
  }).join('');
  var h=m.holdout, hb='';
  if(h&&h.first_half&&h.second_half){
    var f=h.first_half, sec=h.second_half;
    var held=(sec.avg_r>0&&sec.ci_lo>0);
    var kept=(sec.avg_r>0);
    hb='<div style="margin-top:10px;padding:9px 12px;border:1px solid '
      +(held?'var(--up)':'var(--down)')+';border-radius:9px;font-size:12.5px;line-height:1.8">'
      +'<b>過学習チェック（前半で選び、後半で試す）</b><br>'
      +'前半だけを見て最良だったしきい値: <b>'+h.best_th.toFixed(2)+'</b>'
      +'（前半 '+(f.avg_r>=0?'+':'')+f.avg_r.toFixed(3)+'R / n='+f.n+'）<br>'
      +'それを後半（選定に使っていないデータ）で試すと: <b class="'+(kept?'good':'bad')+'">'
      +(sec.avg_r>=0?'+':'')+sec.avg_r.toFixed(3)+'R</b>'
      +'（n='+sec.n+' / 95%区間 '+(sec.ci_lo>=0?'+':'')+sec.ci_lo.toFixed(3)
      +'〜'+(sec.ci_hi>=0?'+':'')+sec.ci_hi.toFixed(3)+'）<br>'
      +(held?'✅ 後半でもプラスを保っています。'
            :(kept?'⚠️ 後半もプラスですが区間が0をまたぐため、まだ優位性があるとは言えません。'
                  :'⛔ <b>後半では再現しませんでした。</b>前半の良さは過去に合わせただけの数字です。'))
      +'</div>';
  }
  el.innerHTML='<table><thead><tr><th>しきい値</th><th>件数</th><th>期待R/回</th><th>95%区間</th></tr></thead>'
    +'<tbody>'+rows+'</tbody></table>'
    +'<div class="note">しきい値を実際の運用ルールとして回した結果です（🎯推奨で降りる場合）。'
    +'上げるほど件数が減るので、期待Rが上がっても区間は広がります。<br>'
    +'<b>'+m.sweep.length+'通り試せば、優位性が無くても偶然どれかは良く見えます。</b>'
    +'下の過学習チェックで再現するかを必ず確認してください。</div>'+hb;
}

/* ===== Workerの疎通確認 =====
   Cloudflare Worker はリポジトリとは別に手で配置する。コードを直しても
   配置し忘れれば古い版が動き続け、しかも画面からは全く見えない。
   実際にライブ通知が誤って遮断されていたのに、数週間気づけなかった。

   確認の仕掛け: 旧版と新版で「読み取る数字が違う」文面を送る。
     文面「総合判定 …（40% 6.5/12）」
       旧版 … 比率だけを読む。小数に対応しておらず "5/12" → 42%
       新版 … ％を優先して読む → 40%
   どちらも50%未満なので【LINEには送られない】。返ってくる理由の数字だけで版が分かる。 */
var WORKER_PROBE = "⚡ライブ 疎通確認（送信されません）\n🎯総合判定 🔴 見送り（40% 6.5/12）";

/* 以前このリポジトリに平文で入っていた通知キーの指紋(SHA-256)。
   値そのものはコミット履歴に残っていて誰でも読めるので、指紋を置いても
   新しく漏れるものは無い。目的は「作り直したつもりで同じ値のままだった」を
   後から何度でも検出できるようにすること。 */
var OLD_NOTIFY_KEY_SHA = 'e28f1da84158acfe48c3414ef8a264d8db3ab5cacb199cab0a1ea0d30971a431';
async function _sha256(s){
  try{
    var b=await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
    return Array.prototype.map.call(new Uint8Array(b),
      function(x){ return ('0'+x.toString(16)).slice(-2); }).join('');
  }catch(e){ return null; }
}
/* 通知キーが本当に効いているかを、Workerに実際に投げて確かめる。
   使う文面は WORKER_PROBE（総合判定40%＝50%未満なのでLINEには出ない）。
   つまり何度押してもLINEには1通も届かない。 */
async function _probe(base,key){
  try{
    var r=await fetch(base+'?action=notify'+(key?('&key='+encodeURIComponent(key)):''),
      {method:'POST',headers:{'Content-Type':'application/json'},
       body:JSON.stringify({text:WORKER_PROBE})});
    var j=null; try{ j=await r.json(); }catch(e){}
    return {status:r.status, j:j,
            unauthorized:(r.status===401||(j&&j.error==='unauthorized')),
            skipped:!!(j&&typeof j.skipped==='string'), ok:!!(j&&j.ok)};
  }catch(e){ return {err:(e&&e.message)||String(e)}; }
}
async function keyCheckLines(base){
  var out=[];
  var k=(typeof notifyKey==='function')?notifyKey():'';
  if(!k){
    out.push('⛔ <b>通知キーが未設定です。</b>ダッシュボードの⚙→「通知キー」に'
      +'Cloudflareと同じ値を入れてください。このままでは⚡ライブ通知は送られません。');
    return out;
  }
  // ① キー無しで送ってみる。通ってしまうなら Worker 側にキーが設定されていない
  var a=await _probe(base,'');
  if(a.err) out.push('⛔ 通知エンドポイントに届きません: '+a.err);
  else if(a.unauthorized) out.push('✅ キー無しの送信は拒否されました（Worker側でキーが効いています）');
  else out.push('⛔ <b>キー無しでも送信できます。</b>CloudflareのNOTIFY_KEYが未設定です。'
      +'この状態では、URLを知っている人なら誰でもあなたのLINEへ送信できます。');
  // ② 端末に入れたキーで送ってみる
  var b=await _probe(base,k);
  if(b.err) out.push('⛔ 通知エンドポイントに届きません: '+b.err);
  else if(b.unauthorized) out.push('⛔ <b>端末のキーがWorkerと一致していません。</b>'
      +'⚙に入れた値と、CloudflareのNOTIFY_KEYを見比べてください'
      +'（前後の空白や、保存後のDeployもれに注意）。');
  else if(b.skipped||b.ok) out.push('✅ <b>端末のキーで通ります。</b>⚡ライブ通知を送信できます。');
  else out.push('❓ 想定外の応答: '+JSON.stringify(b.j).slice(0,120));
  // ③ 以前公開されていた値のままになっていないか
  var h=await _sha256(k);
  if(h==null) out.push('❓ 端末側で指紋を計算できませんでした（古いブラウザ）。');
  else if(h===OLD_NOTIFY_KEY_SHA) out.push('⛔ <b>以前このリポジトリに公開されていた値のままです。</b>'
      +'値を変えないと作り直したことになりません。');
  else out.push('✅ 以前公開されていた値とは別の値です（作り直せています）');
  return out;
}

/* ★ここだけは、LINEに実際に1通届く。
   疎通確認(WORKER_PROBE)はWorkerの50%フィルタで必ず止まるので、
   「Workerが受け取った」ところまでしか確かめられない。
   そこから先、WorkerがLINEへ渡す部分は別の鍵(LINE_TOKEN)を使っていて、
   サーバー(GitHub Actions)の通知とは経路が違う。ここが切れていても、
   本物の合図が出るまで誰も気づけない。
   文面は「⚡ライブ」で始めない。始めるとフィルタに掛かるうえ、
   本物の合図と見間違える。 */
async function notifyTestSend(){
  var el=document.getElementById('workerchk'); if(!el) return;
  if(!confirm('LINEに実際に1通届きます。送信しますか？')) return;
  var k=(typeof notifyKey==='function')?notifyKey():'';
  var say=function(cls,html){
    var d=document.createElement('div');
    d.style.cssText='margin-top:8px;padding:9px 12px;border:1px solid var('+cls+');'
      +'border-radius:9px;font-size:12.5px;line-height:1.8';
    d.innerHTML=html; el.appendChild(d);
  };
  if(!k){ say('--down','⛔ 通知キーが未設定です。ダッシュボードの⚙で入れてください。'); return; }
  var base=LIVE_PRICE_URL.split('?')[0].replace(/\/$/,'');
  var now=new Date().toLocaleString('ja-JP',{timeZone:'Asia/Tokyo',hour12:false});
  var txt='🧪 FX Navi 送信テスト\nこれは動作確認です。売買の合図ではありません。\n'+now;
  try{
    var r=await fetch(base+'?action=notify&key='+encodeURIComponent(k),
      {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:txt})});
    var j=null; try{ j=await r.json(); }catch(e){}
    if(r.status===401||(j&&j.error==='unauthorized'))
      say('--down','⛔ 通知キーが一致していません。');
    else if(j&&j.error)
      say('--down','⛔ Workerがエラーを返しました: '+String(j.error)
        +'<br>LINE_TOKEN が未設定か、期限切れの可能性があります。');
    else if(j&&typeof j.skipped==='string')
      say('--down','⛔ 送られずに止まりました（'+j.skipped+'）。'
        +'テスト文面がフィルタに掛かっています。');
    else if(j&&j.ok)
      say('--up','✅ Workerは送信に成功したと返しました。'
        +'<b>LINEに「🧪 FX Navi 送信テスト」が届いていれば、経路はすべて繋がっています。</b>'
        +'<br>届かない場合は、CloudflareのLINE_TOKENを確認してください'
        +'（サーバーからの通知とは別の鍵です）。');
    else say('--down','❓ 想定外の応答: '+JSON.stringify(j).slice(0,160));
  }catch(e){ say('--down','⛔ 通知エンドポイントに届きません: '+((e&&e.message)||e)); }
}

async function workerCheck(){
  var el=document.getElementById('workerchk'); if(!el) return;
  var box=function(cls,html){ el.innerHTML='<button class="bgo" onclick="workerCheck()">もう一度確認する</button>'
    +'<div style="margin-top:8px;padding:9px 12px;border:1px solid var('+cls+');border-radius:9px;'
    +'font-size:12.5px;line-height:1.8">'+html+'</div>'; };
  if(typeof LIVE_PRICE_URL==='undefined'||!LIVE_PRICE_URL){ box('--down','WorkerのURLが未設定です。'); return; }
  el.innerHTML='<div class="note">確認中…</div>';
  var base=LIVE_PRICE_URL.split('?')[0].replace(/\/$/,''), out=[];

  // 1) 価格中継（これが動かないとライブ計算そのものが止まる）
  var relay=null;
  try{
    var r=await fetch(base+'?t='+Date.now(),{cache:'no-store'});
    var j=await r.json();
    relay=(j&&Array.isArray(j.data)&&j.data.length)?j.data.length:0;
  }catch(e){ relay=null; }
  out.push(relay?('✅ 価格中継: 正常（'+relay+'通貨）')
                :'⛔ <b>価格中継が応答しません。</b>ライブ価格とライブ通知が止まります。');

  // 2) 通知キー（設定できているか・Workerと一致するか・作り直せているか）
  try{ out=out.concat(await keyCheckLines(base)); }
  catch(e){ out.push('❓ 通知キーの確認に失敗: '+((e&&e.message)||e)); }

  // 3) 配置されている版（LINEには送らない文面で判別する）
  var _k=(typeof notifyKey==='function')?notifyKey():'';
  var key=_k?('&key='+encodeURIComponent(_k)):'';
  try{
    var pr=await fetch(base+'?action=notify'+key,{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({text:WORKER_PROBE})});
    var pj=await pr.json();
    if(pj&&pj.error){ out.push('（版の判別は通知キーが通ってからになります）'); }
    else if(pj&&typeof pj.skipped==='string'){
      if(pj.skipped.indexOf('40%')>=0)
        out.push('✅ <b>最新版が配置されています。</b>小数の得点を正しく読めています。');
      else if(pj.skipped.indexOf('42%')>=0)
        out.push('⚠️ <b>古い版が動いています。</b>リポジトリの worker.js を'
          +'Cloudflareに貼り直してください。このままだと総合判定50%以上のライブ通知が'
          +'誤って遮断されることがあります（応答: '+pj.skipped+'）。');
      else out.push('❓ 判別できない応答です（'+pj.skipped+'）。');
    }
    else if(pj&&pj.ok){ out.push('❓ 遮断されるはずの文面が通りました。フィルタが無効かもしれません。'); }
    else out.push('❓ 想定外の応答: '+JSON.stringify(pj).slice(0,120));
  }catch(e){ out.push('⛔ 通知エンドポイントに届きません: '+(e&&e.message||e)); }

  var bad=out.some(function(x){return x.indexOf('⛔')===0||x.indexOf('⚠️')===0;});
  box(bad?'--down':'--up', out.join('<br>'));
}

/* ===== 値幅(ボラティリティ)別の成績 =====
   「TP/SLが普段より広い時の方が勝ちやすい」という体感を確かめるための表。
   backtest.json の atr_bands（毎日05:30に1年ぶんを再集計）をそのまま出す。
   区分は index.html のレジームチップと同じ境界（ATRの直近200本での順位）。 */
var REGIME_ORDER = ['閑散(〜20%)','適正(20〜80%)','拡大(80〜95%)','クライマックス(95%〜)'];

/* 2つの帯の差が偶然で説明できるか。z = 差 / 合成標準誤差。
   信頼区間から標準誤差を逆算する（ci = 平均 ± 1.96×SE）。 */
function bandSE(v){ return (v.ci_hi - v.ci_lo) / (2*1.96); }
function bandDiffZ(a, b){
  var se = Math.sqrt(Math.pow(bandSE(a),2) + Math.pow(bandSE(b),2));
  return se > 0 ? (b.avg_r - a.avg_r) / se : 0;
}

function renderRegimeBands(backtest, mode){
  var el=document.getElementById('regimeband'); if(!el) return;
  var m=backtest&&backtest.modes&&backtest.modes[mode];
  var ab=m&&m.atr_bands;
  if(!ab||!Object.keys(ab).length){
    el.innerHTML='<div class="note">長期検証(backtest.json)に値幅別の集計がまだありません。毎日05:30に自動生成されます。</div>';
    return;
  }
  var base=ab['適正(20〜80%)']&&ab['適正(20〜80%)'].advice;
  var rows=REGIME_ORDER.map(function(k){
    var v=ab[k]&&ab[k].advice; if(!v) return '';
    var und=(v.ci_lo<0&&v.ci_hi>0);
    var cmp='—';
    if(base&&k!=='適正(20〜80%)'){
      var z=bandDiffZ(base,v);
      cmp=(v.avg_r-base.avg_r>=0?'+':'')+(v.avg_r-base.avg_r).toFixed(3)
         +'<br><span style="font-size:10px;opacity:.75">z='+(z>=0?'+':'')+z.toFixed(2)+'</span>';
    }
    /* 7列だとスマホ幅からはみ出したので4列にまとめる。
       勝率・コストは区分名の下、95%区間は期待Rの下に小さく出す。 */
    var sm='<br><span style="font-size:10px;opacity:.7">';
    return '<tr><td>'+k.replace('(','<br><span style="font-size:10px;opacity:.7">(')+'</span>'
      +sm+'勝率'+v.winrate+'%・コスト'+v.cost_r.toFixed(3)+'</span></td><td>'+v.n+'</td>'
      +'<td class="'+(und?'':(v.avg_r>=0?'good':'bad'))+'">'+(v.avg_r>=0?'+':'')+v.avg_r.toFixed(3)
      +sm+(v.ci_lo>=0?'+':'')+v.ci_lo.toFixed(3)+'〜'+(v.ci_hi>=0?'+':'')+v.ci_hi.toFixed(3)
      +(und?'<br><b>判定不能</b>':'')+'</span></td>'
      +'<td>'+cmp+'</td></tr>';
  }).join('');

  // 通貨ごとに同じ向きに出ているか。1つの通貨だけで出ている差は採用できない。
  var syms=(m.symbols)||{}, per='';
  var names=Object.keys(syms);
  if(names.length){
    per='<table style="margin-top:10px"><thead><tr><th>ペア</th>'
      +REGIME_ORDER.map(function(k){return '<th>'+({'クライマックス(95%〜)':'極端'}[k]||k.replace(/\(.*/,''))+'</th>';}).join('')
      +'</tr></thead><tbody>'
      +names.map(function(sy){
        var sb=syms[sy]&&syms[sy].atr_bands;
        return '<tr><td>'+sy.replace('_','/')+'</td>'+REGIME_ORDER.map(function(k){
          var v=sb&&sb[k]&&sb[k].advice;
          if(!v) return '<td style="opacity:.5">—</td>';
          return '<td class="'+(v.avg_r>=0?'good':'bad')+'" style="font-size:11px">'
            +(v.avg_r>=0?'+':'')+v.avg_r.toFixed(3)
            +'<br><span style="opacity:.6">n='+v.n+'</span></td>';
        }).join('')+'</tr>';
      }).join('')+'</tbody></table>';
  }

  // 全体としてどう読むか（帯の順位と期待Rの重み付き回帰の傾き）
  var xs=[],ys=[],ws=[];
  REGIME_ORDER.forEach(function(k,i){
    var v=ab[k]&&ab[k].advice; if(!v) return;
    var se=bandSE(v); if(!(se>0)) return;
    xs.push(i); ys.push(v.avg_r); ws.push(1/(se*se));
  });
  var verdict='';
  if(xs.length>=3){
    var W=0,mx=0,my=0,i;
    for(i=0;i<xs.length;i++){W+=ws[i];mx+=ws[i]*xs[i];my+=ws[i]*ys[i];}
    mx/=W; my/=W;
    var sxx=0,sxy=0;
    for(i=0;i<xs.length;i++){sxx+=ws[i]*Math.pow(xs[i]-mx,2);sxy+=ws[i]*(xs[i]-mx)*(ys[i]-my);}
    var slope=sxy/sxx, zs=slope*Math.sqrt(sxx);
    // 4区分×モード数ぶん比較しているので、5%そのままでは甘い（多重比較）
    var strong=Math.abs(zs)>=2.73, weak=Math.abs(zs)>=1.96;
    verdict='<div style="margin-top:10px;padding:9px 12px;border:1px solid '
      +(strong?'var(--up)':'var(--line,#333)')+';border-radius:9px;font-size:12.5px;line-height:1.8">'
      +'<b>値幅が広いほど成績は良くなるか</b><br>'
      +'1区分あたり <b>'+(slope>=0?'+':'')+slope.toFixed(4)+'R</b>（z='+(zs>=0?'+':'')+zs.toFixed(2)+'）<br>'
      +(strong?'✅ 多重比較を考慮しても差があります。'
        :(weak?'⚠️ 5%では差が出ますが、区分を何通りも比べているぶんを考えると<b>まだ採用できません</b>（|z|≥2.73が必要）。'
              :'⛔ <b>値幅と成績に関係は見られません。</b>広い時に勝てた記憶は、他の要因か偶然です。'))
      +'</div>';
  }

  el.innerHTML='<table><thead><tr><th>値幅</th><th>件数</th><th>期待R/回<br><span style="font-weight:400;font-size:10px">95%区間</span></th>'
    +'<th>適正との差</th></tr></thead>'
    +'<tbody>'+rows+'</tbody></table>'+verdict
    +((m.atr_bands_warmup)?'<div class="note" style="margin-top:6px">※ 期間の頭の '
       +m.atr_bands_warmup+'件は、順位を出すだけの本数が無いため区分なしです（合計 '
       +(m.policies&&m.policies.tp_sl?m.policies.tp_sl.n:'?')+'件）。</div>':'')
    +'<div class="note">🎯推奨で降りた場合の1回あたり期待R（スプレッド控除後）。'
    +'値幅はATRの直近200本での順位で、画面のレジームチップと同じ区分です。<br>'
    +'<b>コスト（区分名の下）は必ず値幅が広いほど小さくなります</b>— 値幅が広い＝SLが広い＝スプレッドが1Rに占める割合が小さい、という算数だからです。'
    +'期待Rの差がコストの差とほぼ同じなら、それは「勝ちやすい」のではなく「取られにくい」だけです。</div>'
    +(per?'<div class="note" style="margin-top:10px"><b>通貨ごとの内訳</b>（1つの通貨だけで出ている差は採用できません）</div>'+per:'');
}

/* ===== 現状診断（このまま続けて勝てるのか） =====
   KPIは出ていたが「で、続けてよいのか」を言っていなかった。
   期待値と、プラスに転じるために必要な水準を数字で突きつける。 */
var COVERED_PAIRS = ['USD/JPY','EUR/JPY','GBP/JPY','AUD/JPY'];   // fx_signal.py の SYMBOLS と対応

function systemVerdict(){
  var t=loadTrades(); if(t.length<20) return null;
  var yen=function(x){ return (x.close_yen!=null)?+x.close_yen:(+x.yen||0); };
  /* ★ペイオフは【R倍数】で出す。円で出すと、数量の違いがそのまま混ざる。
     同じ+20pipsでも1,000通貨なら200円、10,000通貨なら2,000円。数量を変えながら
     取引していると、勝ちの平均÷負けの平均が「どの入り方が良かったか」ではなく
     「どの時に大きく張ったか」を測ってしまう。
     R倍数(= 損益pips ÷ その取引のSL幅)なら数量にも通貨にも依存しない。
     R倍数が取れない取引が多い時だけ、円に落として、その旨を出す。 */
  var rs=t.map(function(x){ var r=_tradeR(x); return (r==null)?null:{x:x,v:r}; })
          .filter(function(v){return v!=null;});
  var byR=(rs.length>=20 && rs.length>=t.length*0.6);
  var val=byR?function(o){return o.v;}:function(o){return yen(o);};
  var rows=byR?rs:t;
  var win=rows.filter(function(o){return val(o)>0;}), lose=rows.filter(function(o){return val(o)<=0;});
  var gp=win.reduce(function(a,o){return a+val(o);},0), gl=-lose.reduce(function(a,o){return a+val(o);},0);
  var wr=win.length/rows.length;
  var payoff=(win.length&&lose.length&&gl>0)?((gp/win.length)/(gl/lose.length)):null;
  var be=payoff?1/(1+payoff):null;                       // 損益分岐勝率
  var expR=payoff?(wr*payoff-(1-wr)):null;               // 1トレードあたりの期待R
  // 判定材料を持たないペア（アプリが計算していない通貨）は別枠にする
  var off=t.filter(function(x){ return x.pair && COVERED_PAIRS.indexOf(x.pair)<0; });
  return {n:rows.length, byR:byR, wr:wr, payoff:payoff, be:be, expR:expR,
          net:t.reduce(function(a,x){return a+yen(x);},0), pf:gl?gp/gl:null,
          needWr:be, needPayoff:wr?((1-wr)/wr):null,
          off:{n:off.length, yen:off.reduce(function(a,x){return a+yen(x);},0),
               pairs:Array.from(new Set(off.map(function(x){return x.pair;})))}};
}

function renderVerdict(){
  var el=document.getElementById('verdict'); if(!el) return;
  var v=systemVerdict();
  if(!v||v.payoff==null){ el.innerHTML=''; return; }
  var ok=v.expR>0;
  var head=ok
    ? '✅ 現在の実績はプラス期待値です（' + v.expR.toFixed(3) + 'R/回）'
    : '⛔ このまま同じ入り方・降り方を続けると負けます（期待値 ' + v.expR.toFixed(3) + 'R/回）';
  var lines=[];
  lines.push('実績: '+v.n+'件 ／ 勝率 <b>'+(v.wr*100).toFixed(1)+'%</b> ／ ペイオフ <b>'+v.payoff.toFixed(2)+'</b>'
    +(v.byR?' <span style="opacity:.7">（R倍数で計算＝数量の違いを含みません）</span>'
           :' <span class="warn">（SL幅が分からない取引が多いため円で計算しています。数量を変えていると歪みます）</span>'));
  lines.push('いまのペイオフ '+v.payoff.toFixed(2)+' でプラスにするには勝率 <b>'
    +(v.needWr*100).toFixed(1)+'% 以上</b> が必要（現在 '+(v.wr*100).toFixed(1)+'%）');
  lines.push('いまの勝率 '+(v.wr*100).toFixed(1)+'% でプラスにするにはペイオフ <b>'
    +v.needPayoff.toFixed(2)+' 以上</b> が必要（現在 '+v.payoff.toFixed(2)+'）');
  lines.push('→ 勝率とペイオフは片方だけ直せばよく、<b>どちらが動かしやすいかは上の「決済品質」で判断</b>してください。');
  if(v.off.n) lines.push('⚠️ 判定材料が無いペアでの取引: <b>'+v.off.n+'件 / '
    +(v.off.yen>=0?'+':'')+Math.round(v.off.yen).toLocaleString()+'円</b>（'+escHtml(v.off.pairs.join('・'))
    +'）。アプリは '+COVERED_PAIRS.join('・')+' しか計算しておらず、これらはシグナルにも統計にも一切含まれません。');
  el.innerHTML='<div style="padding:11px 13px;border:1px solid '+(ok?'var(--up)':'var(--down)')
    +';border-radius:10px;background:rgba(255,255,255,.03);line-height:1.85;font-size:12.5px">'
    +'<div style="font-weight:800;margin-bottom:6px">'+head+'</div>'+lines.join('<br>')+'</div>';
}

/* ===== 決済ポリシーの比較（サーバー側バックテスト結果の表示） =====
   fx_signal.py が status.json に載せた policies を読む。
   同じシグナルに対し「TPまで持つ／推奨で降りる／利確検討でも降りる」の期待Rを並べる。 */
function escHtml(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function renderExitPolicies(status, backtest){
  var el=document.getElementById('policies'); if(!el) return;
  var lab={tp_sl:'TPまで持つ（設計どおり）', advice:'🎯利確推奨/🛑損切り推奨で降りる', advice_watch:'🟡利確検討でも降りる'};
  var mode=(status&&status.mode)||'day';
  var deep=backtest&&backtest.modes&&backtest.modes[mode];
  var src;
  if(deep){
    // 長期検証（1日1回）。母数が多いのでこちらを優先する。
    src={pairs:[{policies:deep.policies, bands:deep.bands, mtf_blocked:deep.mtf_blocked}],
         label:'長期検証 '+deep.days+'日ぶん（'+(backtest.generated_at||'')+' 時点）'};
  }else{
    src={pairs:(status&&status.pairs)||[],
         label:'直近の統計（'+(status&&status.mode||'')+'・約8日ぶん）'};
  }
  var pairs=src.pairs;
  var agg={};
  pairs.forEach(function(p){
    var pol=p.policies||{};
    Object.keys(lab).forEach(function(k){
      var d=pol[k]; if(!d||!d.n) return;
      var a=agg[k]||(agg[k]={n:0,sum:0,win:0,lo:0,hi:0});
      a.n+=d.n; a.sum+=d.avg_r*d.n; a.win+=(d.winrate/100)*d.n;
      if(d.ci_lo!=null){ a.lo+=d.ci_lo*d.n; a.hi+=d.ci_hi*d.n; }
    });
  });
  var keys=Object.keys(lab).filter(function(k){return agg[k];});
  if(!keys.length){ el.innerHTML='<div class="note">サーバー側の統計がまだありません（次回の統計更新後に出ます）。</div>'; return; }
  var best=keys.reduce(function(a,b){ return (agg[a].sum/agg[a].n)>=(agg[b].sum/agg[b].n)?a:b; });
  /* エントリーの「強さ」別。ここが右肩上がりなら、強い場面を選べば直る。
     横ばい・逆なら、出口をどういじっても直らない。
     何を強さとするかはモードで違う（mtfは押し目/戻りの深さ、他はスコア）ので、
     サーバーが band_by で教えてくる。 */
  var bandBy=(deep&&deep.band_by)||'score';
  var bandTitle=(bandBy==='pullback')?'戻り／押し目の深さ別':'スコアの強さ別';
  var bandNote=(bandBy==='pullback')
    ? 'このモードは上位足の方向へRSIが基準(40/60)まで戻ったところで入ります。'
      +'基準をどれだけ超えて引きつけたかで分けています。深いほど良ければ、基準を厳しくする余地があります。'
    : 'しきい値の何倍のスコアだったかで分けています。右肩上がりならスコアに予測力があります。';
  var bagg={};
  pairs.forEach(function(p){
    Object.keys(p.bands||{}).forEach(function(bn){
      var d=p.bands[bn], a=bagg[bn]||(bagg[bn]={n:0});
      a.n+=d.n;
      Object.keys(lab).forEach(function(k){
        if(d[k]==null) return;
        a[k]=(a[k]||0)+d[k]*d.n;
      });
    });
  });
  // 弱→中→強 の順に並べる（右肩上がりかどうかを目で見て判断できるように）
  var BAND_ORDER=['弱','中','強'];
  var bandRows=Object.keys(bagg).sort(function(a,b){
      return BAND_ORDER.indexOf(a.charAt(0))-BAND_ORDER.indexOf(b.charAt(0));
    }).map(function(bn){
    var a=bagg[bn];
    return '<tr><td>'+bn+'</td><td>'+a.n+'</td>'
      +keys.map(function(k){
          var e=(a[k]==null)?null:a[k]/a.n;
          return '<td class="'+(e==null?'':(e>=0?'good':'bad'))+'">'
            +(e==null?'—':((e>=0?'+':'')+e.toFixed(3)))+'</td>';
        }).join('')+'</tr>';
  }).join('');
  var blocked=pairs.reduce(function(a,p){return a+(p.mtf_blocked||0);},0);
  var allNeg=keys.every(function(k){ return agg[k].sum/agg[k].n < 0; });

  el.innerHTML='<table><thead><tr><th>決済のしかた</th><th>件数</th><th>勝率</th>'
    +'<th>期待R/回<br><span style="font-weight:400;font-size:10px">（コスト後・95%区間）</span></th></tr></thead><tbody>'
    +keys.map(function(k){
      var a=agg[k], e=a.sum/a.n;
      // 信頼区間が0をまたぐ間は「まだ分からない」。小さなプラスを優位性と読み違えないため。
      var lo=a.lo?a.lo/a.n:null, hi=a.hi?a.hi/a.n:null;
      var undecided=(lo!=null&&hi!=null&&lo<0&&hi>0);
      return '<tr'+(k===best?' style="font-weight:800"':'')+'><td>'+(k===best?'★ ':'')+lab[k]+'</td><td>'
        +a.n+'</td><td>'+Math.round(a.win/a.n*100)+'%</td>'
        +'<td class="'+(undecided?'':(e>=0?'good':'bad'))+'">'+(e>=0?'+':'')+e.toFixed(3)
        +(lo!=null?'<br><span style="font-size:10px;opacity:.75">'
            +(lo>=0?'+':'')+lo.toFixed(3)+'〜'+(hi>=0?'+':'')+hi.toFixed(3)
            +(undecided?' <b>判定不能</b>':'')+'</span>':'')
        +'</td></tr>';
    }).join('')+'</tbody></table>'
    +'<div class="note">出典: <b>'+escHtml(src.label)+'</b>。同じシグナルに対して<b>出口だけ</b>変えた場合の比較です。'
    +'★が最も期待Rが高い降り方。'
    +(blocked?'上位足と逆行する'+blocked+'件は本番と同じく見送ったうえでの集計です。':'')
    +'<br>期待Rは<b>往復スプレッド控除後</b>です（1Rが狭いほどコストが重く効きます）。'
    +'95%区間が0をまたぐ間は、プラスに見えても優位性があるとは言えません。'
    +(deep?'':'<br>※母数が少ないため参考値です。1日1回の長期検証(backtest.json)が生成されると自動でそちらに切り替わります。')
    +'</div>'
    +(allNeg
      ? '<div class="note" style="border:1px solid var(--down);border-radius:8px;padding:8px 10px;margin-top:6px">'
        +'⛔ <b>どの降り方でも期待値がマイナスです。</b>出口の調整では直りません。'
        +'下のスコア帯別で、強いシグナルだけがプラスになっていないかを確認してください。'
        +'そこも横ばい／マイナスなら、いまの判定そのものに優位性が無いということです。</div>'
      : '')
    +(bandRows
      ? '<div class="sec" style="font-size:12px;margin:12px 2px 6px">'+bandTitle+'（期待R/回）</div>'
        +'<table><thead><tr><th>'+(bandBy==='pullback'?'引きつけ':'スコア帯')+'</th><th>件数</th>'
        +keys.map(function(k){return '<th>'+({tp_sl:'TPまで',advice:'推奨で',advice_watch:'検討でも'}[k]||k)+'</th>';}).join('')
        +'</tr></thead><tbody>'+bandRows+'</tbody></table>'
        +'<div class="note">'+bandNote
        +'<br>強いほど成績が良い（右肩上がり）なら、条件を厳しくすれば改善します。'
        +'横ばい・逆なら、そこを動かしても効きません。</div>'
      : '');
}

/* ===== 決済品質（設計どおりに決済できているか） =====
   実測(406件)で 設計ペイオフ1.6 → 実現1.19 と2割以上目減りしていた。
   勝ちを途中で切っているのか、負けが設計より深いのか、単に届いていないのかを分解する。 */
function exitQuality(){
  var t=loadTrades().map(function(x){
    var sl=_slOf(x), tp=_tpOf(x), p=(x.close_pips!=null&&x.close_pips!=='')?+x.close_pips:((x.pips!=null&&x.pips!=='')?+x.pips:NaN);
    return (sl&&tp&&isFinite(p))?{sl_pips:sl,tp_pips:tp,pips:p,close_yen:x.close_yen,yen:x.yen}:null;
  }).filter(Boolean);
  if(!t.length) return null;
  var g={tp:{n:0,r:0,yen:0}, early_win:{n:0,r:0,yen:0}, early_loss:{n:0,r:0,yen:0}, sl:{n:0,r:0,yen:0}};
  var lostR=0;                       // 途中利確で取り逃したR（設計TPまで持てていたらの差）
  t.forEach(function(x){
    var p=x.pips;
    var r=p/x.sl_pips, designR=x.tp_pips/x.sl_pips, y=(x.close_yen!=null)?+x.close_yen:(+x.yen||0);
    var k;
    if(p>=x.tp_pips*0.95) k='tp';
    else if(p<=-x.sl_pips*0.95) k='sl';
    else if(p>0){ k='early_win'; lostR+=(designR-r); }
    else k='early_loss';
    g[k].n++; g[k].r+=r; g[k].yen+=y;
  });
  var n=t.length, sumR=0; Object.keys(g).forEach(function(k){ sumR+=g[k].r; });
  return {n:n, groups:g, avgR:sumR/n, lostR:lostR,
          designR:t.reduce(function(a,x){return a+x.tp_pips/x.sl_pips;},0)/n};
}

function renderExitQuality(){
  var el=document.getElementById('exitq'); if(!el) return;
  var q=exitQuality();
  if(!q){
    el.innerHTML='<div class="note">設計TP/SL幅が分かる取引がまだありません。'
      +'「🧠 記録簿を取込」を押すと、Actions側に残っている判断材料を建値で突合して埋めます。</div>';
    return;
  }
  var lab={tp:'✅ TP到達（設計どおり）', early_win:'⚠️ 途中で利確', early_loss:'⚠️ 途中で損切り', sl:'🛑 SL到達'};
  var rows=Object.keys(lab).map(function(k){
    var d=q.groups[k]; if(!d.n) return '';
    return '<tr><td>'+lab[k]+'</td><td>'+d.n+'</td><td>'+Math.round(d.n/q.n*100)+'%</td>'
      +'<td>'+(d.r/d.n>=0?'+':'')+(d.r/d.n).toFixed(2)+'R</td>'
      +'<td class="'+(d.yen>=0?'good':'bad')+'">'+(d.yen>=0?'+':'')+Math.round(d.yen).toLocaleString()+'円</td></tr>';
  }).join('');
  var gap=q.designR? (q.avgR/q.designR):0;
  el.innerHTML='<table><thead><tr><th>決済のされ方</th><th>回数</th><th>割合</th><th>平均R</th><th>純損益</th></tr></thead>'
    +'<tbody>'+rows+'</tbody></table>'
    +'<div class="note">対象 '+q.n+'件 ／ 設計の平均RR <b>'+q.designR.toFixed(2)+'</b> に対し、実現の平均R は <b>'
    +(q.avgR>=0?'+':'')+q.avgR.toFixed(2)+'</b>。<br>'
    +'途中利確で取り逃したRの合計は <b>'+q.lostR.toFixed(1)+'R</b>'
    +'（1Rあたりの平均損失額を掛けるとおおよその機会損失になります）。<br>'
    +'「途中で利確」の割合が高いほど、勝ちだけ小さく切って負けは満額払っている状態です。</div>';
}

/* ===== 段階3: 成績から学習する補正プロファイル（統計的に健全化 v7） =====
   旧版の問題と対策：
   (1) 10件/8件から補正が出ていた → 全体n≥100・各バケットn≥30でのみ算出（EDGE_TOTAL_MIN/EDGE_MIN）
   (2) session+hour+pair を単純加算＝同じトレードを三重計上 → 採用は「|補正|が最大の1バケットだけ」
   (3) 24時間×4セッション×4ペア=32区分の多重比較で偶然の優位が必ず出る
       → 時刻は5ゾーンに集約し、Wilson95%信頼区間がベース勝率を跨がない時のみ補正
   (4) 最大±15ptがエントリー判定を動かしていた → EDGE_CAP=5（±5pt）
   区分定義はこのファイルが唯一の実装。index.html は profile 内の対応表を参照するだけにする（二重定義の解消） */
var EDGE_KEY='fxnavi_edge';
var EDGE_MIN=30;          // 各バケットに必要な件数
var EDGE_TOTAL_MIN=100;   // 全体に必要な件数
var EDGE_CAP=5;           // 補正の上限（±pt）
var EDGE_Z=1.96;          // 95%信頼区間

/* 時間帯ゾーン（JST時→5区分）。index.html の時間帯判定と同じ考え方に揃える。
   golden=ロンドン/NY重複帯, eu=欧州序盤, avoid=回避帯, normal=標準 */
var EDGE_ZONE_OF_HOUR=(function(){
  var m={};
  for(var h=0;h<24;h++){
    if(h>=21||h<=0) m[h]='golden';        // 21-24,0時 ロンドン×NY重複
    else if(h>=16&&h<=20) m[h]='eu';      // 16-20時 欧州序盤
    else if((h>=6&&h<8)||(h>=12&&h<15)) m[h]='avoid'; // 6-7,12-14時 回避帯
    else m[h]='normal';
  }
  return m;
})();
var EDGE_ZONE_LABEL={golden:'🟢ゴールデン',eu:'🟡欧州序盤',avoid:'🔴回避帯',normal:'⚪標準'};

/* Wilson score interval（95%）。
   (p + z²/2n ± z√((p(1−p) + z²/4n)/n)) / (1 + z²/n)
   例: 16勝/30回 → 下限 36.1% / 上限 69.6% */
function wilsonCI(wins,n,z){
  z=z||EDGE_Z;
  if(!n) return [0,1];
  var p=wins/n, z2=z*z, d=1+z2/n;
  var c=(p+z2/(2*n))/d;
  var m=(z*Math.sqrt((p*(1-p)+z2/(4*n))/n))/d;
  return [Math.max(0,c-m),Math.min(1,c+m)];
}
function _eStat(arr){
  var n=arr.length,w=arr.filter(function(a){return a.yen>0;}).length,
      net=arr.reduce(function(a,b){return a+b.yen;},0);
  var ci=wilsonCI(w,n);
  return {n:n,w:w,wr:n?w/n*100:0,net:net,lo:ci[0]*100,hi:ci[1]*100};
}
function buildEdgeProfile(){
  var t=loadTrades().filter(function(x){return !!x.opened_at;});
  var baseWr=t.length?t.filter(function(x){return x.yen>0;}).length/t.length*100:0;
  var ready=t.length>=EDGE_TOTAL_MIN;
  var grp=function(fn){var m={};t.forEach(function(x){var k=fn(x);
    if(k===null||k===undefined||k==='')return;(m[k]=m[k]||[]).push(x);});return m;};
  /* 補正の決定：件数条件を満たし、かつWilson区間がベース勝率を跨がない時だけ値を返す。
     跨ぐ（＝偶然の範囲）なら 0。大きさは信頼下限/上限とベースの差を2で割ってpt化し±EDGE_CAPで頭打ち。 */
  var adjOf=function(st){
    if(!ready||st.n<EDGE_MIN) return 0;
    if(st.lo>baseWr) return Math.min(EDGE_CAP,Math.max(1,Math.round((st.lo-baseWr)/2)));
    if(st.hi<baseWr) return Math.max(-EDGE_CAP,Math.min(-1,Math.round((st.hi-baseWr)/2)));
    return 0;
  };
  /* あと何件で補正が有効になるか。今の勝率のまま件数だけ増えたと仮定して、
     Wilson区間が基準勝率を跨がなくなる最小件数を探す。
     「全く反映されない」が、条件が厳しいからなのか、勝率が基準と変わらない
     からなのかを、画面で区別できるようにするための数字。
     勝率が基準とほぼ同じ区分は、件数をいくら増やしても跨いだままなので null。 */
  var needFor=function(st){
    if(!st.n) return null;
    var p=st.wr/100;
    if(Math.abs(st.wr-baseWr)<0.5) return null;     // 基準と同じ＝何件貯めても出ない
    for(var m2=Math.max(st.n,EDGE_MIN); m2<=20000; m2++){
      var ci=wilsonCI(Math.round(p*m2),m2);
      if(ci[0]*100>baseWr||ci[1]*100<baseWr) return m2;
    }
    return null;
  };
  var out=function(m){var o={};Object.keys(m).forEach(function(k){var st=_eStat(m[k]);
    o[k]={n:st.n,wr:Math.round(st.wr),net:Math.round(st.net),
          lo:Math.round(st.lo*10)/10,hi:Math.round(st.hi*10)/10,adj:adjOf(st),
          need:needFor(st)};});return o;};
  var prof={
    v:8, updated:Date.now(), n:t.length, baseWr:Math.round(baseWr*10)/10,
    ready:ready, need:{total:EDGE_TOTAL_MIN,bucket:EDGE_MIN}, cap:EDGE_CAP,
    sessions:out(grp(function(x){return _tSess(_tHour(_tOpen(x)));})),
    zones:out(grp(function(x){var h=_tHour(_tOpen(x));return h==null?null:EDGE_ZONE_OF_HOUR[h];})),
    pairs:out(grp(function(x){return x.pair;})),
    // ★区分定義の唯一の出所。index.html はこの対応表を引くだけ（セッション判定を二重に持たない）
    sessOfHour:(function(){var a=[];for(var h=0;h<24;h++)a.push(_tSess(h));return a;})(),
    zoneOfHour:(function(){var a=[];for(var h=0;h<24;h++)a.push(EDGE_ZONE_OF_HOUR[h]);return a;})(),
    zoneLabel:EDGE_ZONE_LABEL
  };
  try{localStorage.setItem(EDGE_KEY,JSON.stringify(prof));}catch(e){}
  return prof;
}
function renderEdgeProfile(){
  var el=document.querySelector('#edgeprof tbody'); if(!el) return;
  var stEl=document.getElementById('edgestat');
  var prof=buildEdgeProfile();
  var rows=[];
  var ordS={'東京':1,'ロンドン':2,'ニューヨーク':3,'オセアニア':4};
  var ordZ={'golden':1,'eu':2,'normal':3,'avoid':4};
  var add=function(label,map,order,suffix,labeler){
    // ペア名はCSVの文字列がそのまま入るので、HTMLとして解釈させない
    var keys=Object.keys(map||{});
    keys.sort(order?function(a,b){return (order[a]||99)-(order[b]||99);}:function(a,b){return String(a).localeCompare(String(b));});
    keys.forEach(function(k){var v=map[k];
      var nm=escHtml(labeler?(labeler[k]||k):k);
      var short=v.n<EDGE_MIN;
      // 補正が出ていない区分は「あと何件で出るか」を出す。出ない見込みなら「—」。
      var more=v.adj?'':(v.need==null?'<span style="color:#566">—</span>'
        :(short&&v.need<EDGE_MIN?('あと'+(EDGE_MIN-v.n)):('あと'+Math.max(0,v.need-v.n))));
      rows.push('<tr'+(v.adj?' style="background:#141b24"':'')+'><td>'+label+' '+nm+(suffix||'')
        +'</td><td>'+v.n+(short?'<span style="color:#8893a4">/'+EDGE_MIN+'</span>':'')+'</td><td>'+v.wr+'%'
        +'<span style="color:#8893a4;font-size:10px"> ('+v.lo+'〜'+v.hi+')</span></td>'
        +'<td class="'+(v.adj>0?'good':(v.adj<0?'warn':''))+'">'+(v.adj>0?'+':'')+(v.adj||0)+'</td>'
        +'<td style="color:#8893a4;font-size:10.5px">'+more+'</td></tr>');});
  };
  add('市場',prof.sessions,ordS,'',null);
  add('時間',prof.zones,ordZ,'',prof.zoneLabel);
  add('ペア',prof.pairs,null,'',null);
  el.innerHTML=rows.length?rows.join(''):'<tr><td colspan=5 style="text-align:center;color:#566">日時つきの記録がまだありません</td></tr>';
  if(stEl){
    var on=false; try{on=localStorage.getItem('fxnavi_edge_on')==='1';}catch(e){}
    var msg;
    if(!prof.ready){
      msg='<span class="warn">学習には全体'+EDGE_TOTAL_MIN+'件必要（現在'+prof.n+'件）</span>'
         +' ／ 各区分は'+EDGE_MIN+'件以上で有効。条件を満たすまで補正は 0 のままです。';
    }else{
      var live=[].concat(
        Object.keys(prof.sessions).map(function(k){return prof.sessions[k].adj;}),
        Object.keys(prof.zones).map(function(k){return prof.zones[k].adj;}),
        Object.keys(prof.pairs).map(function(k){return prof.pairs[k].adj;})
      ).filter(function(a){return a;}).length;
      msg='学習済み '+prof.n+'件 / 基準勝率 '+prof.baseWr+'% / 有効な補正 '+live+'区分（上限±'+EDGE_CAP+'pt）';
    }
    msg+='<br>括弧内は勝率の95%信頼区間。区間が基準勝率を跨ぐ区分は「偶然の範囲」とみなし補正しません。';
    msg+='<br>「あと」は、<b>今の勝率のまま件数だけ増えた場合</b>に補正が出るまでの件数です。'
       +'「—」は勝率が基準勝率とほぼ同じ区分で、件数を貯めても出ません（差が無いということです）。';
    msg+='<br>区分は15前後あるので、1区分あたり5%の誤りを許すと、'
       +'<b>何も差が無くても平均0.75区分は「差あり」と出ます</b>。'
       +'条件を緩めると、その偶然を拾って判定が動きます。';
    msg+='<br>この補正は現在ダッシュボードで<b class="'+(on?'good':'warn')+'">'+(on?'使用中':'未使用（既定OFF）')+'</b>です。';
    stEl.innerHTML=msg;
  }
}
function clearEdgeProfile(){ try{localStorage.removeItem(EDGE_KEY);}catch(e){} renderEdgeProfile(); alert('学習データを消去しました'); }
/* ===== 勝ちパターン分析（時間帯・セッション・スコア帯） ===== */
function _grpRows(map){
  var keys=Object.keys(map);
  if(!keys.length) return '<tr><td colspan=4 style="text-align:center;color:#566">日時が未取込です。CSV取込で「決済日時の列」を選んで取り込むと集計されます</td></tr>';
  return keys.map(function(k){
    var arr=map[k], n=arr.length, w=arr.filter(function(a){return a.yen>0;}).length;
    var net=arr.reduce(function(a,b){return a+b.yen;},0);
    return '<tr><td>'+escHtml(k)+'</td><td>'+n+'</td><td>'+(n?(w/n*100).toFixed(0):0)+'%</td><td class="'+(net>=0?'good':'warn')+'">'+yen(net)+'</td></tr>';
  }).join('');
}
/* ===== 3-3 マーク別のミニグラフ（損益分岐勝率を基準線に） ===== */
function _breakEven(rows){
  // 損益分岐勝率 = 平均損失 ÷ (平均利益 + 平均損失)
  var w=rows.filter(function(x){return x.yen>0;});
  var l=rows.filter(function(x){return x.yen<0;});
  if(!w.length||!l.length) return null;
  var aw=w.reduce(function(a,b){return a+b.yen;},0)/w.length;
  var al=Math.abs(l.reduce(function(a,b){return a+b.yen;},0)/l.length);
  if(aw+al<=0) return null;
  return al/(aw+al)*100;
}
function _markBar(wr,be){
  var w=Math.max(0,Math.min(100,wr));
  var ok=(be!=null)&&(wr>=be);
  var line=(be!=null)
    ? '<i style="position:absolute;left:'+Math.max(0,Math.min(100,be)).toFixed(1)+'%;top:-2px;bottom:-2px;width:2px;background:var(--gold);box-shadow:0 0 4px var(--gold)"></i>'
    : '';
  return '<div style="position:relative;height:9px;border-radius:5px;background:#0c1118;border:1px solid var(--line);overflow:visible;margin-top:4px">'+
    '<span style="display:block;height:100%;width:'+w.toFixed(1)+'%;border-radius:5px;background:'+(ok?'var(--up)':'var(--down)')+';opacity:.85"></span>'+
    line+'</div>';
}
function renderEdgeTables(t){
  var byh={}, bys={}, bysc={};
  t.forEach(function(x){
    var od=_tOpen(x); var h=_tHour(od);
    if(h!=null){ var hk=(h<10?'0':'')+h+'時台'; (byh[hk]=byh[hk]||[]).push(x);
      var sk=_tSess(h); if(sk)(bys[sk]=bys[sk]||[]).push(x); }
    var sb=x.evi&&(x.evi.g==='A'?'80点以上':x.evi.g==='B'?'50〜79点':x.evi.g==='C'?'50点未満':'点数なし'); if(sb)(bysc[sb]=bysc[sb]||[]).push(x);
  });
  var sorted={}; Object.keys(byh).sort().forEach(function(k){sorted[k]=byh[k];});
  var e1=document.querySelector('#byhour tbody'); if(e1) e1.innerHTML=_grpRows(sorted);
  var ordS={'東京':1,'ロンドン':2,'ニューヨーク':3,'オセアニア':4}, ss={};
  Object.keys(bys).sort(function(a,b){return (ordS[a]||9)-(ordS[b]||9);}).forEach(function(k){ss[k]=bys[k];});
  var e2=document.querySelector('#bysession tbody'); if(e2) e2.innerHTML=_grpRows(ss);
  var ordB={'80点以上':1,'50〜79点':2,'50点未満':3,'点数なし':4}, sb2={};
  Object.keys(bysc).sort(function(a,b){return (ordB[a]||9)-(ordB[b]||9);}).forEach(function(k){sb2[k]=bysc[k];});
  var e3=document.querySelector('#byscore tbody');
  if(e3) e3.innerHTML=Object.keys(bysc).length?_grpRows(sb2)
    :'<tr><td colspan=4 style="text-align:center;color:#566">新しい点数は、2026-12-22以降にナビで登録した取引から集計します</td></tr>';
}
// 共通UX-2: 今日の1行サマリー
function renderTodaySummary(){var el=document.getElementById('todaybar');if(!el)return;
  var today=new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Tokyo'});
  var tt=loadTrades().filter(function(x){return x.ts&&new Date(x.ts).toLocaleDateString('sv-SE',{timeZone:'Asia/Tokyo'})===today;});
  if(!tt.length){el.innerHTML='<span style="color:var(--mut)">今日の記録なし</span>';return;}
  var w=tt.filter(function(x){return x.yen>0;}).length,l=tt.filter(function(x){return x.yen<0;}).length,net=tt.reduce(function(a,b){return a+b.yen;},0);
  el.innerHTML='📅 今日：<b>'+w+'勝'+l+'敗</b> <b class="'+(net>=0?'good':'warn')+'">'+yen(net)+'</b>';
}
// ①-5: 全記録CSV書き出し（BOM付きUTF-8・GOV3の3段同期配布）
function _toolsCsvDist(blob,filename){var file=null;try{file=new File([blob],filename,{type:blob.type});}catch(e){}
  if(file&&navigator.canShare&&navigator.canShare({files:[file]})){navigator.share({files:[file],title:filename}).catch(function(){});return;}
  try{var u=URL.createObjectURL(blob);var a=document.createElement('a');a.href=u;a.download=filename;a.style.display='none';document.body.appendChild(a);a.click();setTimeout(function(){try{document.body.removeChild(a);}catch(_e){}URL.revokeObjectURL(u);},150);return;}catch(e){}
  try{window.open(URL.createObjectURL(blob),'_blank');}catch(e){}}
function exportTradesCSV(){var t=loadTrades().slice().sort(function(a,b){return _tMs(a)-_tMs(b);});
  var rows=[['エントリー日時','決済日時','保有分','曜日(建)','時(建)','セッション(建)','ペア','売買','ロット',
             '建値','決済値','pips','損益円','決済理由','モード',
             'スコア','スコア帯','判定マーク','根拠数','シグナル','RSI','テク','ファンダ',
             'TP幅pips','SL幅pips','R倍率','記録マーク']];
  t.forEach(function(x){
    var od=_tOpen(x), hr=_tHour(od);
    var oa=x.opened_at||'', ca=x.closed_at||(x.ts?new Date(x.ts).toLocaleString('sv-SE',{timeZone:'Asia/Tokyo'}).slice(0,16)+' JST':'');
    var sl=_slOf(x); if(sl==null) sl='';
    var R=(sl!==''&&x.pips!==''&&x.pips!=null)?(Math.round((+x.pips/sl)*100)/100):'';
    rows.push([oa,ca,_tHold(x),_tWd(od),(hr==null?'':hr),_tSess(hr),
      x.pair,x.side||'',(x.lot||''),(x.entry||''),(x.exit||''),(x.pips!=null?x.pips:''),x.yen,
      (x.reason||''),(x.mode||''),(x.score!=null?x.score:''),_scoreBand(x.score),(x.smark||''),
      (x.got!=null?x.got:''),(x.signal||''),(x.rsi!=null?x.rsi:''),(x.tech!=null?x.tech:''),(x.fund!=null?x.fund:''),
      (_tpOf(x)!=null?_tpOf(x):''),(sl===''?'':sl),R,(x.mark||'')]);
  });
  var body='\ufeff'+rows.map(function(r){return r.map(function(c){c=(c==null?'':''+c);return /[",\n]/.test(c)?'"'+c.replace(/"/g,'""')+'"':c;}).join(',');}).join('\r\n');
  _toolsCsvDist(new Blob([body],{type:'text/csv;charset=utf-8'}),'fxnavi-trades.csv');}
/* ===== 3-C: 全データのバックアップ / 復元 =====
   端末のlocalStorageに入っている記録は、Safariのデータ消去やPWA再インストールで消える。
   書き出しは既存CSVと同じ同期3段方式（_toolsCsvDist）を使う（非同期を挟むとiOSでブロックされるため）。 */
var BACKUP_KEYS=['fxnavi_trades','fxnavi_edge','fxnavi_edge_on',
                 'fxnavi_forward_v1',   // ★前向き検証（index.html側のキー。旧名'fxnavi_forward'は誤り）
                 'fxnavi_snap',         // スコアのスナップショット（マーク別成績の元データ）
                 'fxnavi_sec_open','fxnavi_risk','fxnavi_bt_hist',
                 'fxnavi_entrylog',     // 記録簿の写し（モード・判定の出所）。サーバーから取り直せるが、消えた後の再取込までの間も集計を保つ
                 'fxnavi_lossstop','fxnavi_oppsupp','fxnavi_zonesupp','fxnavi_nosort','fxnavi_spr_auto'];
/* fxnavi_gh は入れない。GitHubのトークンと通知キーが入っていて、書き出したファイルは
   共有やクラウド保存で手元を離れる。 */
function exportBackup(){
  var data={_type:'fxnavi-backup',_v:7,_at:new Date().toISOString(),store:{}};
  BACKUP_KEYS.forEach(function(k){ try{ var v=localStorage.getItem(k); if(v!=null) data.store[k]=v; }catch(e){} });
  var n=0; try{ n=(JSON.parse(data.store['fxnavi_trades']||'[]')||[]).length; }catch(e){}
  var name='fxnavi-backup-'+new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Tokyo'})+'.json';
  _toolsCsvDist(new Blob([JSON.stringify(data)],{type:'application/json'}),name);
  var m=document.getElementById('impmsg'); if(m) m.textContent='バックアップを書き出しました（トレード'+n+'件・'+Object.keys(data.store).length+'項目）';
}
/* 復元は「置き換え」ではなく既存データとのマージ。
   トレードは決済ID（無ければ 日時+ペア+損益）で重複排除する。 */
function _tradeKey(x){ return String(x.id||x.deal_id||((x.closed_at||x.ts||'')+'|'+(x.pair||'')+'|'+(x.yen||'')+'|'+(x.entry||''))); }
function importBackup(){
  var ta=document.getElementById('bkpaste'); if(!ta) return;
  var raw=(ta.value||'').trim();
  var m=document.getElementById('impmsg');
  if(!raw){ if(m)m.textContent='復元するJSONを貼り付けてください'; return; }
  var d; try{ d=JSON.parse(raw); }catch(e){ if(m)m.innerHTML='<span class="warn">JSONとして読めませんでした</span>'; return; }
  if(!d||!d.store){ if(m)m.innerHTML='<span class="warn">バックアップ形式ではありません</span>'; return; }
  var added=0, dup=0, keys=0;
  // トレードはマージ（重複排除）
  try{
    var cur=loadTrades()||[], seen={}; cur.forEach(function(x){ seen[_tradeKey(x)]=1; });
    var inc=JSON.parse(d.store['fxnavi_trades']||'[]')||[];
    inc.forEach(function(x){ var k=_tradeKey(x); if(seen[k]){dup++;return;} seen[k]=1; cur.push(x); added++; });
    saveTrades(cur);
  }catch(e){}
  // ★前向き検証・スナップショットは配列なのでマージする（既存があっても復元できるように）
  var fwdAdd=0, snapAdd=0;
  var mergeArr=function(key,keyFn,cap){
    try{
      if(d.store[key]==null) return 0;
      var inc=JSON.parse(d.store[key]||'[]'); if(!Array.isArray(inc)) return 0;
      var cur=[]; try{ cur=JSON.parse(localStorage.getItem(key)||'[]')||[]; }catch(e){}
      var seen={}; cur.forEach(function(x){ seen[keyFn(x)]=1; });
      var add=0;
      inc.forEach(function(x){ var k=keyFn(x); if(seen[k])return; seen[k]=1; cur.push(x); add++; });
      cur.sort(function(a,b){ return (a.ts||a.t||0)-(b.ts||b.t||0); });
      localStorage.setItem(key,JSON.stringify(cap?cur.slice(-cap):cur));
      return add;
    }catch(e){ return 0; }
  };
  fwdAdd =mergeArr('fxnavi_forward_v1',function(x){return [x.ts,x.sym,x.entry,x.side].join('|');},300);
  snapAdd=mergeArr('fxnavi_snap',      function(x){return [x.t,x.sym].join('|');},4000);
  // それ以外の設定値は、現在が空の項目だけ復元（既存設定を壊さない）
  BACKUP_KEYS.forEach(function(k){
    if(k==='fxnavi_trades'||k==='fxnavi_forward_v1'||k==='fxnavi_snap') return;
    try{ if(d.store[k]!=null && localStorage.getItem(k)==null){ localStorage.setItem(k,d.store[k]); keys++; } }catch(e){}
  });
  if(m) m.innerHTML='復元しました：トレード <b>'+added+'件を追加</b>／'+dup+'件は重複でスキップ'
    +'<br>前向き検証 <b>'+fwdAdd+'件</b>／スナップショット '+snapAdd+'件／設定'+keys+'項目';
  try{ renderJournal(); }catch(e){}
  try{ renderEdgeProfile(); }catch(e){}
}
// 共通UX-1: セクションのアコーディオン
/* ⓪(4)は後から足した区画。開閉を一度も触っていない人にも最初は開いて見せる。 */
var SEC_DEFAULT_OPEN={0:true,4:true,learn:true};   // 学びノートは最初から開いておく（忘れないため）
function _secOpen(st,idx){ return (st&&st[idx]!=null)?!!st[idx]:!!SEC_DEFAULT_OPEN[idx]; }
function toggleSection(idx){try{var st=JSON.parse(localStorage.getItem('fxnavi_sec_open')||'null')||{};st[idx]=!_secOpen(st,idx);localStorage.setItem('fxnavi_sec_open',JSON.stringify(st));applySections();}catch(e){}}
function applySections(){var st;try{st=JSON.parse(localStorage.getItem('fxnavi_sec_open')||'null');}catch(e){st=null;}if(!st)st={};
  var secs=document.querySelectorAll('.sec[data-sec]');
  secs.forEach(function(s){var idx=s.getAttribute('data-sec');var open=_secOpen(st,idx);s.setAttribute('data-open',open?'1':'0');
    var card=s.nextElementSibling;if(card&&card.classList.contains('card'))card.style.display=open?'':'none';
    var mk=s.querySelector('.secarrow');if(mk)mk.textContent=open?'▲':'▼';});}
/* ============ ② リスク/ロット計算 ============ */
function loadRisk(){var d={cap:10000,rpct:2,units:1000,pair:'USD_JPY',mode:'mtf'};
  try{return Object.assign(d,JSON.parse(localStorage.getItem('fxnavi_risk'))||{});}catch(e){return d;}}
/* GMOクリック証券(FXネオ)の取引単位は1,000通貨。100通貨単位で出しても発注できない。 */
var LOT_STEP=1000;
// レートが取れない時の目安（証拠金の概算用）。大きく外れても判定の向きは変わりにくい値。
var RATE_APPROX={USD_JPY:150,EUR_JPY:165,GBP_JPY:195,AUD_JPY:100};
/* モードと通貨から、SL幅の目安(pips)。1年検証の平均（slFallback）を使う。 */
function riskSlHint(){
  var m=($('#rmode')||{}).value, sym=($('#rpair')||{}).value, el=document.getElementById('rslhint');
  if(!el||!m||!sym) return;
  var v=slFallback(m,sym);
  el.innerHTML=v?('このモード・通貨のSL幅は1年平均で約<b>'+v.toFixed(1)+'pips</b>'
    +' <span class="del" style="color:var(--gold)" onclick="$(\'#slp\').value='+(Math.round(v*10)/10)+';calcRisk()">← これを使う</span>'):'';
}
async function calcRisk(){
  const cap=parseFloat($('#cap').value),rpct=parseFloat($('#rpct').value),slp=parseFloat($('#slp').value),units=parseFloat($('#units').value);
  if([cap,rpct,slp,units].some(isNaN)||slp<=0||cap<=0){alert('数値を入力してください');return;}
  const pair=($('#rpair')||{}).value||'USD_JPY', mode=($('#rmode')||{}).value||'';
  const allow=cap*rpct/100;
  const rawUnits=allow/(slp*PS);
  const recUnits=Math.floor(rawUnits/LOT_STEP)*LOT_STEP;
  const lossAtUnits=slp*PS*units;
  const maxSL=allow/(PS*units);
  try{localStorage.setItem('fxnavi_risk',JSON.stringify({cap,rpct,units,pair,mode}));}catch(e){}
  const over=(lossAtUnits>allow);
  if($('#bcap'))$('#bcap').value=cap; if($('#brisk'))$('#brisk').value=rpct;
  // 証拠金（レバレッジ25倍）。そのペアのレートで見る。以前はどのペアでもドル円のレートを使っていた。
  var rate=await getWorkerRate(pair),approx=false; if(rate==null||!isFinite(rate)){rate=RATE_APPROX[pair]||150;approx=true;}
  var maxUnitsMargin=Math.floor(cap*25/rate/LOT_STEP)*LOT_STEP;
  var useUnits=Math.min(recUnits,maxUnitsMargin);
  var marginOver=recUnits>maxUnitsMargin;
  var effRisk=cap?(maxUnitsMargin*slp*PS/cap*100):0;
  var minLoss=LOT_STEP*slp*PS;
  var tooSmall=recUnits<LOT_STEP;
  var marginBox=marginOver
    ? `<div class="kpi" style="grid-column:span 3"><div class="l">証拠金チェック（${pair.replace('_','/')} ${approx?'概算 '+rate+'円':'@'+rate.toFixed(3)}）</div><div class="v dn">⚠ 証拠金不足：実際は${maxUnitsMargin.toLocaleString()}通貨が上限（実効リスク${effRisk.toFixed(1)}%）</div></div>`
    : `<div class="kpi" style="grid-column:span 3"><div class="l">証拠金チェック（${pair.replace('_','/')} ${approx?'概算 '+rate+'円':'@'+rate.toFixed(3)}）</div><div class="v up">✅ 証拠金OK（上限${maxUnitsMargin.toLocaleString()}通貨）</div></div>`;
  var kellyBox=_kellyRiskBox();
  $('#riskout').innerHTML=`
    <div class="kpi"><div class="l">許容損失</div><div class="v go">${Math.round(allow).toLocaleString()}円</div></div>
    <div class="kpi"><div class="l">推奨通貨量</div><div class="v ${tooSmall?'dn':''}">${tooSmall?'—':useUnits.toLocaleString()}</div></div>
    <div class="kpi"><div class="l">この量での想定損失</div><div class="v ${over?'dn':'up'}">${Math.round(lossAtUnits).toLocaleString()}円</div></div>
    <div class="kpi"><div class="l">この量での最大SL</div><div class="v">${maxSL.toFixed(1)}pips</div></div>
    <div class="kpi" style="grid-column:span 3"><div class="l">判定</div><div class="v ${(over||tooSmall)?'dn':'up'}">${
      tooSmall?('⚠ 最小の1,000通貨でもSL'+slp+'pipsで'+Math.round(minLoss).toLocaleString()+'円＝資金の'+(minLoss/cap*100).toFixed(1)+'%。このSL幅では許容リスクに収まりません')
      :(over?'⚠ 今のSL/通貨量はリスク過大（許容超過）':'✅ 許容内。資金/リスク%を保存しました')}</div></div>
    ${marginBox}${kellyBox}`;
}
// Worker経由レート取得（③と同じ）。取得不可はnull
async function getWorkerRate(sym){try{if(!LIVE_PRICE_URL)return null;var r=await fetch(LIVE_PRICE_URL.split('?')[0]+'?t='+Date.now(),{cache:'no-store'});var j=await r.json();var d=(j.data||[]).find(function(x){return x.symbol===sym;});if(d&&!isNaN(parseFloat(d.bid)))return parseFloat(d.bid);}catch(e){}return null;}
/* 実績ベースのケリー推奨リスク%。f* = (b·p − (1−p)) / b の1/4、上限2%。
   ★直近50件は【時刻順】で取る（保存順はCSVの並び＝新しい順のことがある）。
   ★勝ち負けの大きさは【R倍数】で測る。円だと数量を変えた取引が混ざり、
     「どの時に大きく張ったか」を測ってしまう。Rが取れない時だけ円で代用する。 */
function _kellyInputs(){
  var t=_chron(loadTrades()).map(function(o){return o.x;}).slice(-50), n=t.length;
  var rs=t.map(_tradeR).filter(function(v){return v!=null&&isFinite(v);});
  var byR=rs.length>=30&&rs.length>=n*0.6;
  var vals=byR?rs:t.map(function(x){return +x.yen||0;});
  var w=vals.filter(function(v){return v>0;}), l=vals.filter(function(v){return v<0;});
  var p=vals.length?w.length/vals.length:0;
  var aw=w.length?w.reduce(function(a,b){return a+b;},0)/w.length:0;
  var al=l.length?Math.abs(l.reduce(function(a,b){return a+b;},0)/l.length):0;
  var b=al?aw/al:(aw>0?2:1);
  return {n:vals.length, p:p, b:b, byR:byR, f:(b>0?(b*p-(1-p))/b:0)};
}
function _kellyRiskBox(){var k=_kellyInputs();
  if(k.n<30)return `<div class="kpi" style="grid-column:span 3"><div class="l">実績ベース推奨リスク</div><div class="v">📊 記録蓄積中（n=${k.n}）</div></div>`;
  var tag=k.byR?'R倍数':'円（SL幅不明が多い）';
  if(k.f<=0)return `<div class="kpi" style="grid-column:span 3"><div class="l">実績ベース推奨リスク</div><div class="v dn">推奨0%＝実績上エッジなし（勝率${(k.p*100).toFixed(0)}%/b${k.b.toFixed(2)}・${tag}）</div></div>`;
  var rec=Math.min(2,k.f/4*100);
  return `<div class="kpi" style="grid-column:span 3"><div class="l">実績ベース推奨リスク（1/4ケリー）</div><div class="v go">${(Math.round(rec*100)/100)}%<span style="font-size:10px;color:var(--mut)"> （勝率${(k.p*100).toFixed(0)}%/b${k.b.toFixed(2)}/n${k.n}・${tag}）</span></div></div>`;
}
/* ============ ③ スプレッド/コスト判定 ============ */
/* FX市場が休場か。市場はニューヨークの金曜17時に閉まり、日曜17時に開く。
   JSTで固定すると米国の夏時間（土曜6時に閉まる）でずれる。
   また hour12:false は環境によって深夜0時を"24"と返し、以前はそれで
   「土曜0時台（まだ開いている）」を休場と判定していた。数値で持つ。 */
function _nyWdHour(d){
  var wd=-1,h=0;
  new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',weekday:'short',hour:'numeric',hourCycle:'h23'})
    .formatToParts(d||new Date()).forEach(function(x){
      if(x.type==='weekday') wd=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'].indexOf(x.value);
      if(x.type==='hour') h=(+x.value)%24; });
  return {wd:wd, h:h};
}
function isFxClosed(d){var x=_nyWdHour(d);
  if(x.wd===6) return true;                 // 土曜（NY）
  if(x.wd===5&&x.h>=17) return true;        // 金曜17時以降
  if(x.wd===0&&x.h<17) return true;         // 日曜17時まで
  return false;}
async function loadSpreads(){
  if(!LIVE_PRICE_URL){$('#sprtbl').querySelector('tbody').innerHTML='<tr><td colspan="4" class="warn" style="text-align:center">WorkerのURLを設定してください</td></tr>';return;}
  if(isFxClosed()){$('#sprtbl').querySelector('tbody').innerHTML='<tr><td colspan="4" style="text-align:center;color:var(--mut)">🛌 週末休場（JST土7時〜月7時）</td></tr>';var st0=document.getElementById('sprtime');if(st0)st0.textContent='';return;}
  const tp=parseFloat($('#ctp').value)||2;
  try{
    const r=await fetch(LIVE_PRICE_URL.split('?')[0]+'?t='+Date.now(),{cache:'no-store'});
    const j=await r.json();const want=['USD_JPY','EUR_JPY','GBP_JPY','AUD_JPY'];
    const rows=(j.data||[]).filter(d=>want.includes(d.symbol)).map(d=>{
      const sp=(+d.ask - +d.bid)/PS, ratio=sp/tp;
      // ③-2: 3段階（15%未満🟢 / 15〜30%🟡 / 30%以上🔴）
      var cls,mk; if(ratio<0.15){cls='good';mk='🟢 良好';}else if(ratio<0.30){cls='warn';mk='🟡 注意';}else{cls='warn';mk='🔴 見送り';}
      return `<tr><td>${d.symbol.replace('_','/')}</td><td>${sp.toFixed(1)}pips</td><td class="${cls}">${(ratio*100).toFixed(0)}%</td><td class="${cls}">${mk}</td></tr>`;
    }).join('');
    $('#sprtbl').querySelector('tbody').innerHTML=rows||'<tr><td colspan="4" style="text-align:center;color:#566">取得失敗</td></tr>';
    var st=document.getElementById('sprtime');if(st)st.textContent='取得 '+new Date().toLocaleTimeString('ja-JP',{timeZone:'Asia/Tokyo',hour12:false});
  }catch(e){$('#sprtbl').querySelector('tbody').innerHTML='<tr><td colspan="4" class="warn" style="text-align:center">取得失敗</td></tr>';}
}
// ③-1: 自動更新トグル（ONで30秒毎・休場は停止）
var _sprTimer=null;
function toggleSprAuto(cb){try{if(cb.checked){localStorage.setItem('fxnavi_spr_auto','1');if(_sprTimer)clearInterval(_sprTimer);loadSpreads();_sprTimer=setInterval(loadSpreads,30000);}else{localStorage.removeItem('fxnavi_spr_auto');if(_sprTimer){clearInterval(_sprTimer);_sprTimer=null;}}}catch(e){}}
/* ============ ④ バックテスト（FX Naviエンジン） ============ */
const W_EMA=.35,W_MACD=.25,W_RSI=.20,W_BB=.20,TECH_W=.9,FUND_W=.1;
const FUND_BIAS={USD_JPY:0.5,EUR_JPY:0.4,GBP_JPY:0.5,AUD_JPY:0.4};
/* engine/fx_signal.py の PARAMS と同じ値にする（JsPythonParamsTest で固定）。
   以前はデイを5分足・SL=ATR×1.0・TP=SL×1.5で回しており、実際のデイ（15分足・
   SL=ATR×1.3・TP=SL×1.6）とは別物を検証していた。
   maxDays は1回で取りに行く日数の上限（1日1リクエスト×4通貨なので、足が長いほど多く要る）。 */
const BP={scalp:{interval:'1min',ema_f:5,ema_s:13,rsi:7,macd:[6,13,5],bb:[20,2],adx:14,atr:14,th:.35,slm:1.0,tsr:1.5,maxDays:5,defDays:3},
          day:{interval:'15min',ema_f:9,ema_s:21,rsi:14,macd:[12,26,9],bb:[20,2],adx:14,atr:14,th:.40,slm:1.3,tsr:1.6,maxDays:45,defDays:20},
          swing:{interval:'1hour',ema_f:12,ema_s:26,rsi:14,macd:[12,26,9],bb:[20,2],adx:14,atr:14,th:.45,slm:1.8,tsr:1.8,maxDays:120,defDays:60}};
const cl=(x,lo=-1,hi=1)=>Math.max(lo,Math.min(hi,x));
function emaS(v,p){if(v.length<p)return[];const k=2/(p+1);let e=v.slice(0,p).reduce((a,b)=>a+b,0)/p;const o=new Array(p-1).fill(null);o.push(e);for(let i=p;i<v.length;i++){e=v[i]*k+e*(1-k);o.push(e);}return o;}
function emaL(v,p){const s=emaS(v,p);return s.length?s[s.length-1]:null;}
function rsiL(v,p){if(v.length<p+1)return null;const d=[];for(let i=1;i<v.length;i++)d.push(v[i]-v[i-1]);const g=d.map(x=>Math.max(x,0)),l=d.map(x=>Math.max(-x,0));let ag=g.slice(0,p).reduce((a,b)=>a+b,0)/p,al=l.slice(0,p).reduce((a,b)=>a+b,0)/p;for(let i=p;i<d.length;i++){ag=(ag*(p-1)+g[i])/p;al=(al*(p-1)+l[i])/p;}return al===0?100:100-100/(1+ag/al);}
function macdL(v,f,s,sig){const ef=emaS(v,f),es=emaS(v,s);const ml=[];for(let i=0;i<v.length;i++)ml.push((ef[i]!=null&&es[i]!=null)?ef[i]-es[i]:null);const vv=ml.filter(m=>m!=null);if(vv.length<sig+1)return null;const ss=emaS(vv,sig);if(ss[ss.length-1]==null||ss[ss.length-2]==null)return null;return[vv[vv.length-1],ss[ss.length-1],vv[vv.length-1]-ss[ss.length-1],vv[vv.length-2]-ss[ss.length-2]];}
function bollL(v,p,k){if(v.length<p)return null;const w=v.slice(-p),mid=w.reduce((a,b)=>a+b,0)/p;const sd=Math.sqrt(w.reduce((a,b)=>a+(b-mid)**2,0)/p);return[mid,sd];}
function atrL(o,p){if(o.length<p+1)return null;const tr=[];for(let i=1;i<o.length;i++){const h=o[i][0],l=o[i][1],pc=o[i-1][2];tr.push(Math.max(h-l,Math.abs(h-pc),Math.abs(l-pc)));}let a=tr.slice(0,p).reduce((x,y)=>x+y,0)/p;for(let i=p;i<tr.length;i++)a=(a*(p-1)+tr[i])/p;return a;}
function adxL(o,p){if(o.length<2*p+1)return null;const pdm=[],mdm=[],tr=[];for(let i=1;i<o.length;i++){const h=o[i][0],l=o[i][1],ph=o[i-1][0],pl=o[i-1][1],pc=o[i-1][2];const up=h-ph,dn=pl-l;pdm.push((up>dn&&up>0)?up:0);mdm.push((dn>up&&dn>0)?dn:0);tr.push(Math.max(h-l,Math.abs(h-pc),Math.abs(l-pc)));}const w=a=>{let s=a.slice(0,p).reduce((x,y)=>x+y,0);const o2=[s];for(let i=p;i<a.length;i++){s=s-s/p+a[i];o2.push(s);}return o2;};const at=w(tr),pd=w(pdm),md=w(mdm);const pdi=at.map((x,i)=>x?100*pd[i]/x:0),mdi=at.map((x,i)=>x?100*md[i]/x:0);const dx=pdi.map((x,i)=>100*Math.abs(x-mdi[i])/((x+mdi[i])||1));let av;if(dx.length<p)av=dx.reduce((x,y)=>x+y,0)/dx.length;else{av=dx.slice(0,p).reduce((x,y)=>x+y,0)/p;for(let i=p;i<dx.length;i++)av=(av*(p-1)+dx[i])/p;}return av;}
function sideAt(o,sym,P){const c=o.map(r=>r[2]);if(c.length<Math.max(P.ema_s,P.macd[1],P.adx*2)+2)return null;
  const price=c[c.length-1],ef=emaL(c,P.ema_f),es=emaL(c,P.ema_s),rv=rsiL(c,P.rsi),md=macdL(c,P.macd[0],P.macd[1],P.macd[2]),bb=bollL(c,P.bb[0],P.bb[1]),a=atrL(o,P.atr),ax=adxL(o,P.adx);
  if([ef,es,rv,a,ax].some(x=>x==null)||!md||!bb)return null;
  const adxf=Math.max(cl(ax/40,0,1),0.25);
  let emaSig=cl((ef-es)/(a||1e-9)),macdSig=cl(md[2]/(0.6*(a||1e-9)));
  if(md[2]>md[3])macdSig=cl(macdSig+0.1);else if(md[2]<md[3])macdSig=cl(macdSig-0.1);
  const rsiSig=cl((rv-50)/50),bbSig=cl((price-bb[0])/(P.bb[1]*(bb[1]||1e-9)));
  const tech=cl(W_EMA*emaSig*adxf+W_MACD*macdSig*adxf+W_RSI*rsiSig+W_BB*bbSig);
  const total=cl(TECH_W*tech+FUND_W*cl(FUND_BIAS[sym]||0));
  return total>=P.th?'買い':(total<=-P.th?'売り':null);
}
function jstYmd(off){return new Date(Date.now()+off*86400000).toLocaleDateString('sv-SE',{timeZone:'Asia/Tokyo'}).replace(/-/g,'');}
/* 1日1リクエスト。以前は1日ずつ順番に待っていたので、60日で60往復ぶん待たされた。
   同時4本までで並べる（API側の回数制限に当てないため、それ以上は増やさない）。 */
async function fetchHist(base,sym,interval,days){
  const rows={}, offs=[]; for(let off=0;off>=-(days+1);off--) offs.push(off);
  let k=0;
  const worker=async()=>{ while(k<offs.length){ const off=offs[k++];
    const path=`/public/v1/klines?symbol=${sym}&priceType=BID&interval=${interval}&date=${jstYmd(off)}`;
    try{const r=await fetch(`${base}?path=${encodeURIComponent(path)}&t=${Date.now()}`,{cache:'no-store'});const j=await r.json();
      (j.data||[]).forEach(q=>{rows[+q.openTime]=[+q.high,+q.low,+q.close,+q.openTime];});}catch(e){} } };
  await Promise.all([worker(),worker(),worker(),worker()]);
  return Object.keys(rows).map(Number).sort((a,b)=>a-b).map(t=>rows[t]);}
/* 成績は【R】（1回の損益 ÷ その回のSL幅）で出す。pipsだと通貨・モードで1Rの大きさが
   違い、合算すると値幅の大きい通貨の結果だけが効いてしまう。 */
function _statsOf(arr){var n=arr.length;if(!n)return null;
  var rs=arr.map(x=>x.slp?x.pips/x.slp:0), wins=rs.filter(v=>v>0);
  var net=arr.reduce((a,b)=>a+b.pips,0), sumR=rs.reduce((a,b)=>a+b,0), avg=sumR/n;
  var sd=n>1?Math.sqrt(rs.reduce((a,v)=>a+(v-avg)*(v-avg),0)/(n-1)):0, se=n>1?sd/Math.sqrt(n):0;
  var gw=rs.filter(v=>v>0).reduce((a,b)=>a+b,0), gl=Math.abs(rs.filter(v=>v<=0).reduce((a,b)=>a+b,0));
  var cum=0,peak=0,dd=0;rs.forEach(v=>{cum+=v;peak=Math.max(peak,cum);dd=Math.min(dd,cum-peak);});
  return {n:n,wr:wins.length/n*100,net:net,avgR:avg,lo:avg-1.96*se,hi:avg+1.96*se,pf:gl?gw/gl:Infinity,exp:avg,dd:dd};}
// ④-2: 資金シミュ（複利・スプレッド控除後。SL到達=リスク%損失として建玉）
function _simOf(arr,cap,risk){if(!arr.length||!cap||!risk)return null;var c=cap,peak=cap,ddp=0;
  arr.forEach(function(x){var r=x.slp?x.pips/x.slp:0;c=c*(1+r*risk/100);if(c<0)c=0;peak=Math.max(peak,c);if(peak>0)ddp=Math.min(ddp,(c-peak)/peak*100);});
  return {finalCap:c,retPct:(c/cap-1)*100,maxDDpct:ddp};}
async function runBacktestCore(sym,mode,days,spr){
  const P=BP[mode],base=LIVE_PRICE_URL.split('?')[0].replace(/\/$/,'');
  let oh=await fetchHist(base,sym,P.interval,days);
  if(oh.length<120)return {error:'データ不足'};
  // 最後の足は形成中のことがあるので使わない（サーバー側 confirmed_bars と同じ考え方）
  const barMs={'1min':60e3,'15min':900e3,'1hour':3600e3}[P.interval]||60e3;
  if(oh.length&&oh[oh.length-1][3]+barMs>Date.now()) oh=oh.slice(0,-1);
  const WIN=400;   // 指標は直近400本で計算（EMA/ADXはそれで十分収束する。全本数だと本数の2乗で重くなる）
  const warm=Math.max(P.ema_s,P.macd[1],P.adx*2)+5;
  const trades=[];let i=warm;
  while(i<oh.length-1){
    const win=oh.slice(Math.max(0,i+1-WIN),i+1);
    const side=sideAt(win,sym,P);
    if(!side){i++;continue;}
    const a=atrL(win,P.atr); if(!a){i++;continue;}
    const slp=a*P.slm/PS, tpp=slp*P.tsr, entry=oh[i][2];
    const ax=adxL(win,P.adx), t0=oh[i][3];
    const tp=side==='買い'?entry+tpp*PS:entry-tpp*PS, sl=side==='買い'?entry-slp*PS:entry+slp*PS;
    let exit=null;
    for(let j=i+1;j<oh.length;j++){const h=oh[j][0],l=oh[j][1];
      // 同じ足でSLとTPの両方に触れたら、SLを先とみなす（保守的）
      if(side==='買い'){if(l<=sl){exit=-slp;break;}if(h>=tp){exit=tpp;break;}}
      else{if(h>=sl){exit=-slp;break;}if(l<=tp){exit=tpp;break;}}
      i=j;}
    if(exit==null)break;
    trades.push({pips:exit-spr,slp:slp,adx:ax,side:side,t:t0}); i++;
  }
  return {trades:trades,ohlen:oh.length};
}
/* 1年検証（サーバー）の同じモード・通貨の成績。短期の結果を並べて読むための物差し。 */
function _btYear(mode,sym){
  try{ var v=BT_CACHE.modes[mode]; var a=sym?v.symbols[sym].policies.tp_sl:v.policies.tp_sl;
       return a&&a.n?a:null; }catch(e){ return null; }
}
function _kpiRow(label,s){if(!s)return `<div class="kpi" style="grid-column:span 3"><div class="l">${label}</div><div class="v">シグナルなし</div></div>`;
  var und=(s.lo<0&&s.hi>0);
  return `<div class="kpi"><div class="l">${label}・回数</div><div class="v">${s.n}</div></div>
    <div class="kpi"><div class="l">勝率</div><div class="v">${s.wr.toFixed(0)}%</div></div>
    <div class="kpi"><div class="l">期待R/回</div><div class="v ${und?'':(s.avgR>=0?'up':'dn')}">${s.avgR>=0?'+':''}${s.avgR.toFixed(3)}</div></div>
    <div class="kpi" style="grid-column:span 3"><div class="l">95%区間</div><div class="v" style="font-size:13px">${s.lo>=0?'+':''}${s.lo.toFixed(3)} 〜 ${s.hi>=0?'+':''}${s.hi.toFixed(3)}R${und?'（0をまたぐ＝この期間だけでは判定不能）':''}</div></div>`;}
/* ===== 3-2 バックテスト履歴（直近5件） ===== */
var BT_HIST_KEY='fxnavi_bt_hist';
function _btHistLoad(){ try{ return JSON.parse(localStorage.getItem(BT_HIST_KEY)||'[]'); }catch(e){ return []; } }
function _btHistPush(rec){
  try{
    var h=_btHistLoad();
    h.unshift(rec);
    h=h.slice(0,5);
    localStorage.setItem(BT_HIST_KEY,JSON.stringify(h));
  }catch(e){}
  _btHistRender(rec);
}
function _btArrow(d,unit,digits){
  if(d===null||d===undefined||isNaN(d)) return '';
  var v=(digits!=null)?(+d).toFixed(digits):Math.round(d);
  if(Math.abs(+v)<1e-9) return '<span style="color:var(--mut)">±0'+(unit||'')+'</span>';
  var up=+v>0;
  return '<span class="'+(up?'good':'warn')+'">'+(up?'▲+':'▼')+v+(unit||'')+'</span>';
}
function _btHistRender(cur){
  var el=document.getElementById('bthist'); if(!el) return;
  var h=_btHistLoad();
  if(!h.length){ el.innerHTML=''; return; }
  var now=cur||h[0];
  // 同じ条件（ペア・モード）の1つ前を探す
  var prev=null;
  for(var i=1;i<h.length;i++){
    if(h[i].sym===now.sym && h[i].mode===now.mode){ prev=h[i]; break; }
  }
  var cmp='';
  if(prev){
    cmp='<div style="margin-top:5px">前回（'+_btWhen(prev.ts)+'）との比較：'+
      '勝率 '+_btArrow(now.wr-prev.wr,'%',1)+'　'+
      ((now.r!=null&&prev.r!=null)?('期待R '+_btArrow(now.r-prev.r,'R',3)):('純pips '+_btArrow(now.pips-prev.pips,'p',1)))+'</div>';
  }else{
    cmp='<div style="margin-top:5px;color:var(--mut)">同じ条件の前回結果がまだありません</div>';
  }
  var list=h.slice(0,5).map(function(x){
    return '<div style="display:flex;gap:8px;padding:2px 0;border-top:1px solid var(--line)">'+
      '<span>'+_btWhen(x.ts)+'</span>'+
      '<span>'+x.sym+' / '+x.mode+'</span>'+
      '<span style="margin-left:auto">勝率'+(+x.wr).toFixed(1)+'% ／ '+(x.r!=null?((x.r>=0?'+':'')+(+x.r).toFixed(3)+'R'):((+x.pips).toFixed(1)+'p'))+'</span></div>';
  }).join('');
  el.innerHTML='<div style="margin-top:8px"><b>バックテスト履歴</b>'+cmp+
    '<div style="margin-top:6px">'+list+'</div></div>';
}
function _btWhen(ts){
  try{ return new Date(ts).toLocaleString('ja-JP',{timeZone:'Asia/Tokyo',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}); }
  catch(e){ return ''; }
}
function btDaysFor(mode){ var P=BP[mode]||BP.day; return Math.min(P.maxDays,Math.max(1,parseInt($('#bdays').value)||P.defDays)); }
function btModeChanged(){ var P=BP[$('#bmode').value]; if(P&&$('#bdays')){ $('#bdays').value=P.defDays; $('#bdays').max=P.maxDays; } }
function _btYearNote(mode,sym){
  var y=_btYear(mode,sym); if(!y) return '';
  return '<br>1年検証（サーバー・TPまで持つ場合）の'+(sym?sym.replace('_','/'):'4通貨')+'：<b>'
    +(y.avg_r>=0?'+':'')+y.avg_r.toFixed(3)+'R</b>（'+y.n+'件・95%区間 '
    +(y.ci_lo>=0?'+':'')+y.ci_lo.toFixed(3)+'〜'+(y.ci_hi>=0?'+':'')+y.ci_hi.toFixed(3)+'）。'
    +'短い期間の結果がこれと大きく違っても、多くは期間の偶然です。';
}
async function runBacktest(){
  if(!LIVE_PRICE_URL){$('#btmsg').innerHTML='<span class="warn">WorkerのURL（LIVE_PRICE_URL）を tools.html に設定してください</span>';return;}
  if(_btBusy)return; _btBusy=true;
  const sym=$('#bsym').value,mode=$('#bmode').value,days=btDaysFor(mode),spr=parseFloat($('#bspr').value)||0;
  const onlyAdx=$('#btAdx')&&$('#btAdx').checked;
  const cap=parseFloat(($('#bcap')||{}).value)||0,risk=parseFloat(($('#brisk')||{}).value)||0;
  $('#btbtn').textContent='計算中…';$('#btbtn').disabled=true;$('#btmsg').textContent='';
  try{
    const R=await runBacktestCore(sym,mode,days,spr);
    if(R.error){$('#btmsg').innerHTML='<span class="warn">データ不足（市場休場や期間不足）。期間を増やすか平日に実行してください</span>';return;}
    if(!R.trades.length){$('#btmsg').innerHTML='<span class="warn">この期間ではシグナル発生なし</span>';return;}
    const sel=R.trades.filter(x=>x.adx!=null&&x.adx>=40);
    const all=_statsOf(R.trades), sa=_statsOf(sel);
    let html=`<div style="grid-column:span 3;font-size:11px;color:var(--mut);font-family:var(--mono)">全シグナル</div>${_kpiRow('全',all)}`;
    if(onlyAdx)html+=`<div style="grid-column:span 3;font-size:11px;color:var(--gold);font-family:var(--mono);margin-top:4px">ADX40以上のみ</div>${_kpiRow('ADX40+',sa)}`;
    const simSet=onlyAdx?sel:R.trades;
    const sim=_simOf(simSet,cap,risk);
    if(sim)html+=`<div class="kpi"><div class="l">最終資金</div><div class="v ${sim.finalCap>=cap?'up':'dn'}">${Math.round(sim.finalCap).toLocaleString()}円</div></div>
      <div class="kpi"><div class="l">収益率</div><div class="v ${sim.retPct>=0?'up':'dn'}">${sim.retPct>=0?'+':''}${sim.retPct.toFixed(1)}%</div></div>
      <div class="kpi"><div class="l">最大DD%</div><div class="v dn">${sim.maxDDpct.toFixed(1)}%</div></div>`;
    $('#btout').innerHTML=html;
    try{
      var _base=onlyAdx?sa:all;
      if(_base&&_base.n) _btHistPush({ts:Date.now(),sym:sym,mode:mode,wr:+_base.wr,pips:+_base.net,r:+_base.avgR,n:_base.n});
    }catch(e){}
    const useN=onlyAdx?(sa?sa.n:0):all.n;
    $('#btmsg').innerHTML=`${sym} ${mode} 直近${days}日（${R.ohlen}本）・スプレッド${spr}pips控除後・TP/SLどちらかに触れるまで保有。サンプル${useN}件${useN<30?'（30件未満は参考値）':''}。`
      +_btYearNote(mode,sym)
      +`<br><span style="color:var(--mut)">上位足フィルタ・指標前後の見送り・スプレッド拡大時の見送りは含みません。過去成績は将来を保証しません。</span>`;
  }finally{$('#btbtn').textContent='バックテスト実行';$('#btbtn').disabled=false;_btBusy=false;}
}
var _btBusy=false;
async function runBacktestAll(){
  if(!LIVE_PRICE_URL){$('#btmsg').innerHTML='<span class="warn">WorkerのURLを設定してください</span>';return;}
  if(_btBusy)return; _btBusy=true;
  const mode=$('#bmode').value,days=btDaysFor(mode),spr=parseFloat($('#bspr').value)||0;
  const onlyAdx=$('#btAdx')&&$('#btAdx').checked;
  const cap=parseFloat(($('#bcap')||{}).value)||0,risk=parseFloat(($('#brisk')||{}).value)||0;
  const syms=['USD_JPY','EUR_JPY','GBP_JPY','AUD_JPY'];
  $('#btbtn').disabled=true;
  try{
    let allTr=[],rows='';
    for(let k=0;k<syms.length;k++){
      $('#btmsg').innerHTML=`⏳ 一括実行中… ${k+1}/${syms.length}（${syms[k].replace('_','/')}）`;
      const R=await runBacktestCore(syms[k],mode,days,spr);
      if(R.error||!R.trades.length){rows+=`<tr><td>${syms[k].replace('_','/')}</td><td colspan="3" style="text-align:center;color:var(--mut)">—</td></tr>`;continue;}
      const set=onlyAdx?R.trades.filter(x=>x.adx!=null&&x.adx>=40):R.trades;const s=_statsOf(set)||{n:0,wr:0,avgR:0};
      allTr=allTr.concat(set.map(x=>Object.assign({sym:syms[k]},x)));
      rows+=`<tr><td>${syms[k].replace('_','/')}</td><td>${s.n}</td><td>${s.wr.toFixed(0)}%</td><td class="${s.avgR>=0?'good':'warn'}">${s.avgR>=0?'+':''}${s.avgR.toFixed(3)}</td></tr>`;
    }
    // 資金の推移は時刻順に積む（通貨ごとに連結すると、同時に持っていた回の重なりが消える）
    allTr.sort((a,b)=>a.t-b.t);
    const tot=_statsOf(allTr),sim=_simOf(allTr,cap,risk);
    const totRow=tot?`<tr style="border-top:2px solid var(--gold)"><td><b>合算</b></td><td><b>${tot.n}</b></td><td><b>${tot.wr.toFixed(0)}%</b></td><td class="${tot.avgR>=0?'good':'warn'}"><b>${tot.avgR>=0?'+':''}${tot.avgR.toFixed(3)}</b></td></tr>`:'';
    $('#btout').innerHTML=`<table style="grid-column:span 3"><thead><tr><th>ペア</th><th>回数</th><th>勝率</th><th>期待R/回</th></tr></thead><tbody>${rows}${totRow}</tbody></table>`
      +(tot?`<div class="note" style="grid-column:span 3">合算の95%区間 ${tot.lo>=0?'+':''}${tot.lo.toFixed(3)}〜${tot.hi>=0?'+':''}${tot.hi.toFixed(3)}R${(tot.lo<0&&tot.hi>0)?'（0をまたぐ＝判定不能）':''}</div>`:'')
      +(sim?`<div class="kpi"><div class="l">合算 最終資金</div><div class="v ${sim.finalCap>=cap?'up':'dn'}">${Math.round(sim.finalCap).toLocaleString()}円</div></div><div class="kpi"><div class="l">収益率</div><div class="v ${sim.retPct>=0?'up':'dn'}">${sim.retPct>=0?'+':''}${sim.retPct.toFixed(1)}%</div></div><div class="kpi"><div class="l">最大DD%</div><div class="v dn">${sim.maxDDpct.toFixed(1)}%</div></div>`:'');
    $('#btmsg').innerHTML=`4ペア一括・${mode}・直近${days}日・スプレッド${spr}pips控除後${onlyAdx?'・ADX40以上のみ':''}。サンプル${tot?tot.n:0}件${(tot&&tot.n<30)?'（30件未満は参考値）':''}。`
      +_btYearNote(mode,null)
      +`<br><span style="color:var(--mut)">過去成績は将来を保証しません。</span>`;
  }finally{$('#btbtn').disabled=false;_btBusy=false;}
}
loadRisk&&(()=>{const r=loadRisk();$('#cap').value=r.cap;$('#rpct').value=r.rpct;$('#units').value=r.units;
  if($('#rpair'))$('#rpair').value=r.pair; if($('#rmode'))$('#rmode').value=r.mode;
  if($('#bcap'))$('#bcap').value=r.cap; if($('#brisk'))$('#brisk').value=r.rpct;})();
try{if(localStorage.getItem('fxnavi_spr_auto')==='1'){var _sa=document.getElementById('sprAuto');if(_sa){_sa.checked=true;toggleSprAuto(_sa);}}}catch(e){}
/* 端末に残っている記録簿を、集計前にもう一度当てておく。
   ボタンを押さないと直らない修正は、直っていないのと同じ。
   通信はせず localStorage のぶんだけ。二度当てても結果は変わらない。 */
try{ entryLogAttach(); }catch(e){}
/* そのうえで、開いた直後に静かに取り直す。記録簿はサーバ側で直ることがある
   （モードの割り出し直しがまさにそれ）ので、端末の写しだけ見ていると古いままになる。 */
/* 1年検証は⚙の設定が無くても読めるようにする（このページと同じ場所に置いてある）。
   以前は⚙でオーナー/リポジトリを入れていないと一切読まず、検証Rやモード別くらべが空のままだった。 */
async function privReview(bt){      // 実際の取引の結果（trade_review）は、非公開の場所にあればそちらを使う
  try{ if(bt&&PRIV.on(await PRIV.publicStatus())){ var v=await PRIV.file('trade_review.json'); if(v) bt.trade_review=v; } }catch(e){}
  return bt;
}
async function loadBacktest(){
  var c=_ghCfg(), urls=[];
  if(c.owner&&c.repo) urls.push('https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')+'/data/backtest.json');
  urls.push('./data/backtest.json');
  for(var i=0;i<urls.length;i++){
    // 1.3MBあるので、変わった時だけ取り直す（同じなら304で手元の写しを使う）
    try{ var r=await fetch(urls[i],{cache:'no-cache'}); if(r.ok){ BT_CACHE=await privReview(await r.json()); return BT_CACHE; } }catch(e){}
  }
  return null;
}
async function bootRefresh(){
  var c=_ghCfg();
  if(c.owner&&c.repo){
    try{ await entryLogFetch(true); }catch(e){}
    try{ entryLogAttach(); }catch(e){}
  }
  try{ gotobiInfer(await loadGotobiDays()); }catch(e){}
  try{ signalInfer(await loadFwdLog()); }catch(e){}
  try{ await loadBacktest(); }catch(e){}
  try{ await loadLearnings(); renderLearnings(); }catch(e){}
  try{ renderJournal(); }catch(e){}
  try{ riskSlHint(); }catch(e){}
  try{ if(typeof renderProfitPanels==='function') renderProfitPanels(); }catch(e){}
}
try{ setTimeout(function(){ bootRefresh(); }, 600); }catch(e){}
renderJournal();
try{applySections();}catch(e){}
try{ setTimeout(function(){ autoSyncCheck(); }, 400); }catch(e){}
try{ _btHistRender(); }catch(e){}

/* ===== 🧭 ナビの今・目次（相互補完）=====
   ナビ（ダッシュボード）がエンジンから受け取る status.json を読み、今の市場・保有・維持率・次の五十日を上に出す。
   目次は、閉じている欄なら開いてから、その欄へ移る（tools.html#sec-0 のようなリンクでも同じ）。 */
function gotoSec(id){
  try{
    var st=JSON.parse(localStorage.getItem('fxnavi_sec_open')||'null')||{};
    if(!_secOpen(st,id)){ st[id]=true; localStorage.setItem('fxnavi_sec_open',JSON.stringify(st)); applySections(); }
    var el=document.querySelector('.sec[data-sec="'+id+'"]');
    if(el){ var y=el.getBoundingClientRect().top+scrollY-62; scrollTo({top:Math.max(0,y),behavior:'smooth'});
      try{ history.replaceState(null,'','#sec-'+id); }catch(e){} }
  }catch(e){}
  return false;
}
async function loadNavNow(){
  var c=_ghCfg(), urls=['./data/status.json'];
  if(c.owner&&c.repo) urls.push('https://raw.githubusercontent.com/'+c.owner+'/'+c.repo+'/'+(c.branch||'main')+'/data/status.json');
  for(var i=0;i<urls.length;i++){
    try{ var r=await fetch(urls[i]+'?t='+Date.now(),{cache:'no-store'}); if(r.ok) return await PRIV.status(await r.json()); }catch(e){}
  }
  return null;
}
function navNowHtml(st){
  if(!st) return '';
  var op=st.open_positions||[], pl=op.reduce(function(a,p){return a+(+p.yen||0);},0);
  var mg=st.margin, g=st.gotobi&&st.gotobi.today?st.gotobi:null, nx=st.gotobi_next, lq=st.line;
  var chip=function(label,val,cls){ return '<span class="nn-c"><small>'+label+'</small><b class="'+(cls||'')+'">'+val+'</b></span>'; };
  var nd='';
  if(g) nd='今日 8:00';
  else if(nx&&nx.date){ var p=String(nx.date).split('-').map(Number); nd=p[1]+'/'+p[2]+'('+'日月火水木金土'[new Date(Date.UTC(p[0],p[1]-1,p[2])).getUTCDay()]+')'; }
  return '<a class="card navnow" href="index.html">'
    +'<div class="nn-h"><span>🧭 ナビの今</span><span class="nn-t">'+escHtml(String(st.generated_at||'').slice(5,16))+' ›</span></div>'
    +'<div class="nn-row">'
    +chip('市場', st.market_open?'OPEN':'CLOSED', st.market_open?'good':'')
    +chip('保有', (PRIV.on(st)&&PRIV.err)?'読めません':op.length?op.length+'件 '+(pl>=0?'+':'')+Math.round(pl).toLocaleString()+'円':'なし', op.length?(pl>=0?'good':'warn'):'')
    +(mg?chip('維持率', Math.round(mg.pct)+'%', mg.pct<120?'warn':(mg.pct<150?'':'good')):'')
    +(nd?chip('🗓 五十日', nd, g?'good':''):'')
    +(lq?chip('LINE残り', (lq.limit-lq.used)+'通', (lq.limit-lq.used)<20?'warn':''):'')
    +'</div></a>';
}
async function renderNavNow(){
  var el=document.getElementById('navnow'); if(!el) return;
  try{ el.innerHTML=navNowHtml(await loadNavNow()); }catch(e){}
}
try{ setTimeout(function(){
  renderNavNow();
  var m=/^#sec-([\w-]+)$/.exec(location.hash||''); if(m) setTimeout(function(){ gotoSec(m[1]); }, 900);
}, 300); }catch(e){}
