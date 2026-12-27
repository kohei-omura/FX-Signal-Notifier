/* 個人の記録（建玉・資金・取引の記録）を、非公開リポジトリ fx-navi-private から読み書きする。
   サーバーが非公開の場所を使い始めると status.json に private が付く。それまでは今までどおり公開側を使う。
   読めない時に「建玉なし」と見せないよう、理由を PRIV.err に残し、画面が知らせる。 */
(function(root){
  'use strict';
  var REPO='fx-navi-private';
  /* 公開の status に、個人の分を合わせる（エンジンの merge_status と同じ形。テストで一致を確かめる） */
  function mergeStatus(pub,prv){
    if(!prv) return pub;
    var st=Object.assign({},pub,prv.top||{});
    if(!(prv.top&&'margin' in prv.top)) delete st.margin;
    ['gotobi','gotobi_next'].forEach(function(g){ if(st[g]&&typeof st[g]==='object') st[g]=Object.assign({},st[g],prv[g]||{}); });
    var sk=prv.skip||{};
    if(st.pairs&&Object.keys(sk).length) st.pairs=st.pairs.map(function(p){ return p.symbol in sk?Object.assign({},p,{skip_reason:sk[p.symbol]}):p; });
    return st;
  }
  if(typeof module!=='undefined'&&module.exports){ module.exports={mergeStatus:mergeStatus}; return; }

  var P={err:'',repo:REPO,mergeStatus:mergeStatus,flag:null};
  function cfg(){ try{ return JSON.parse(localStorage.getItem('fxnavi_gh'))||{}; }catch(e){ return {}; } }
  function fail(kind,msg){ P.err=kind; var e=new Error(msg); e.priv=kind; return e; }
  var WHY={
    notoken:'この端末はGitHub連携をしていないため、建玉と資金は表示されません（⚙で設定できます）',
    denied:'建玉の保管場所（非公開）を開けません。GitHubのトークンに '+REPO+' の権限（Contents: Read and write）があるか、期限が切れていないか確かめてください',
    net:'建玉の保管場所（非公開）に今つながりません。少し待つと自動でやり直します'};
  P.why=function(){ return WHY[P.err]||''; };
  P.on=function(st){ return !!(st&&st.private); };
  function call(name,opt){
    var c=cfg(); if(!c.token||!c.owner) return Promise.reject(fail('notoken',WHY.notoken));
    var u='https://api.github.com/repos/'+encodeURIComponent(c.owner)+'/'+REPO+'/contents/'+name;
    opt=opt||{}; opt.cache='no-store';
    opt.headers={Authorization:'Bearer '+c.token,Accept:'application/vnd.github+json','Content-Type':'application/json'};
    return fetch(opt.method?u:u+'?t='+Date.now(),opt).catch(function(){ throw fail('net',WHY.net); });
  }
  /* {data,sha}。ファイルがまだ無いだけの時は data=null */
  P.read=function(name){
    return call(name).then(function(r){
      if(r.ok) return r.json().then(function(j){ P.err='';
        var b=Uint8Array.from(atob(j.content.replace(/\n/g,'')),function(c){return c.charCodeAt(0);});
        return {data:JSON.parse(new TextDecoder().decode(b)),sha:j.sha}; });
      if(r.status===401||r.status===403) throw fail('denied',WHY.denied);
      if(r.status!==404) throw fail('net',WHY.net);
      // 404 は「権限が無い」と「まだ無い」の両方で返る。必ずある positions.json が読めるかで見分ける
      if(name==='positions.json') throw fail('denied',WHY.denied);
      return P.read('positions.json').then(function(){ return {data:null,sha:undefined}; });
    });
  };
  P.write=function(name,obj,sha,msg){
    var b=new TextEncoder().encode(JSON.stringify(obj,null,2)),s=''; for(var i=0;i<b.length;i++) s+=String.fromCharCode(b[i]);
    return call(name,{method:'PUT',body:JSON.stringify({message:msg,content:btoa(s),sha:sha})}).then(function(r){
      if(r.ok){ P.err=''; return r.json(); }
      if(r.status===409||r.status===422) throw new Error('保存が重なりました。もう一度押してください');
      if(r.status===401||r.status===403||r.status===404) throw fail('denied',WHY.denied);
      throw new Error('保存失敗 '+r.status);
    });
  };
  /* 今の中身に上書き（番号は自分で調べる） */
  P.put=function(name,obj,msg){ return P.read(name).then(function(x){ return P.write(name,obj,x.sha,msg); }); };
  /* 公開の status を受け取り、個人の分を合わせて返す。読めなければ公開の分だけ（理由は P.err） */
  P.status=function(pub){
    P.flag=pub&&pub.private||null;
    if(!P.on(pub)) return Promise.resolve(pub);
    return P.read('status_private.json').then(function(x){ return mergeStatus(pub,x.data); }).catch(function(){ return pub; });
  };
  /* ツール・レポート用。公開/非公開のどちらにあっても、名前だけで読む。読めなければ null */
  var st=null;
  P.publicStatus=function(){ return st||(st=fetch('./data/status.json?t='+Date.now(),{cache:'no-store'}).then(function(r){ return r.ok?r.json():null; }).catch(function(){ return null; }).then(function(j){ setTimeout(function(){st=null;},5000); return j; })); };
  P.file=function(name){
    return P.publicStatus().then(function(s){
      if(name==='status.json') return P.status(s);
      if(P.on(s)) return P.read(name).then(function(x){ return x.data; }).catch(function(){ return null; });
      return fetch('./data/'+name+'?t='+Date.now(),{cache:'no-store'}).then(function(r){ return r.ok?r.json():null; }).catch(function(){ return null; });
    });
  };
  root.PRIV=P;
})(typeof window!=='undefined'?window:this);
