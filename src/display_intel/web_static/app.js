// 共用小工具：$、$$、post（送 JSON、帶 X-DI 標頭；回來的 JSON 多一個 _status）。下面各區塊都用這一份（12-29 瘦身：原本複製了 3 份）
var DI=(function(){
function $(s,r){return (r||document).querySelector(s)}
function $$(s,r){return Array.prototype.slice.call((r||document).querySelectorAll(s))}
function post(url,body){return fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-DI':'1'},body:JSON.stringify(body||{})})
  .then(function(r){return r.json().then(function(j){j._status=r.status;return j})})}
return {$:$,$$:$$,post:post}})();

// DI-113（12-29）：我的設定也存在 NAS（web-state/prefs.json），電腦設好、手機打開就一樣；瀏覽器那份當快取。
// 頁面帶一份 NAS 上的設定（#di-prefs），這段要在讀 localStorage 的區塊（自訂選單起）之前跑：下面各區塊開頁時讀 localStorage，讀到的就已經是 NAS 的版本。
// 之後各區塊照舊寫 localStorage，這裡接手把列在 NAS 設定裡的鍵送上去（0.8 秒內合併成一次）。
// 「只用在這台裝置」的鍵（di-local-only）不送、也不拿 NAS 的。di-prefs-at 記每一項上次跟 NAS 對齊的時間。
var DIPREFS=(function(){var box=document.getElementById('di-prefs');if(!box||typeof Storage==='undefined'||!window.localStorage)return null;
  var data;try{data=JSON.parse(box.textContent)}catch(e){return null}
  var KEYS=data.labels||{},srv=data.prefs||{},LO='di-local-only',AT='di-prefs-at',S=Storage.prototype,oset=S.setItem,orem=S.removeItem;
  function jget(k,d){try{var v=JSON.parse(localStorage.getItem(k)||'null');return v==null?d:v}catch(e){return d}}
  var lo=jget(LO,[]);if(!Array.isArray(lo))lo=[];var at=jget(AT,{});if(!at||typeof at!=='object'||Array.isArray(at))at={};
  var pending={},timer=null,failed=false;
  function saveAt(){try{oset.call(localStorage,AT,JSON.stringify(at))}catch(e){}}
  function send(){timer=null;var ks=Object.keys(pending);pending={};
    ks.forEach(function(k){var v=localStorage.getItem(k);
      fetch('/api/prefs',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-DI':'1'},body:JSON.stringify({op:'set',key:k,v:v})})
        .then(function(r){return r.json()}).then(function(j){if(j&&j.ok&&j.at){at[k]=j.at;srv[k]={v:v,at:j.at};saveAt()}else failed=true})
        .catch(function(){failed=true})})}
  function queue(k){if(!Object.prototype.hasOwnProperty.call(KEYS,k)||lo.indexOf(k)>=0)return;pending[k]=1;if(!timer)timer=setTimeout(send,800)}
  Object.keys(KEYS).forEach(function(k){if(lo.indexOf(k)>=0)return;var s=srv[k],loc=localStorage.getItem(k);
    if(s&&s.at&&(!at[k]||s.at>at[k])){try{if(s.v==null)orem.call(localStorage,k);else oset.call(localStorage,k,s.v)}catch(e){}at[k]=s.at}
    else if(!s&&loc!=null)queue(k);                     // 第一次用新版：把這台的設定送上去
    else if(s&&s.at===at[k]&&loc!==s.v)queue(k)});       // 上次改的時候沒送成功（離線）：再送一次
  saveAt();
  S.setItem=function(k,v){oset.call(this,k,v);if(this===localStorage)queue(k)};
  S.removeItem=function(k){orem.call(this,k);if(this===localStorage)queue(k)};
  return {keys:KEYS,server:function(){return srv},localOnly:function(){return lo.slice()},failed:function(){return failed},
    setLocalOnly:function(k,on){lo=lo.filter(function(x){return x!==k});if(on)lo.push(k);
      try{oset.call(localStorage,LO,JSON.stringify(lo))}catch(e){}
      if(!on){var s=srv[k];if(s&&s.at){try{if(s.v==null)orem.call(localStorage,k);else oset.call(localStorage,k,s.v)}catch(e){}at[k]=s.at;saveAt()}else queue(k)}},
    adopt:function(p){Object.keys(p||{}).forEach(function(k){var s=p[k];if(!s||lo.indexOf(k)>=0||!Object.prototype.hasOwnProperty.call(KEYS,k))return;
      try{if(s.v==null)orem.call(localStorage,k);else oset.call(localStorage,k,s.v)}catch(e){}at[k]=s.at;srv[k]=s});saveAt()}}})();

// 自訂選單（12-29）：哪些頁放上方選單、哪些放手機分頁列（最多 5 個）、順序。只記在這台裝置（localStorage di-nav）。
// 沒改過就完全照伺服器排好的預設，不動畫面。要在下面大區塊之前跑，目前頁面的標示（aria-current）才會落在新位置。
var NAVCFG=(function(){var src=document.getElementById('navall');if(!src)return null;var cfg;try{cfg=JSON.parse(src.textContent)}catch(e){return null}
  var K='di-nav',MAXTAB=5,BY={};cfg.items.forEach(function(n){BY[n.href]=n});
  function clean(a){var out=[];(Array.isArray(a)?a:[]).forEach(function(h){if(BY[h]&&out.indexOf(h)<0)out.push(h)});return out}
  function def(){return {order:cfg.items.map(function(n){return n.href}),main:cfg.default.main.slice(),tabs:cfg.default.tabs.slice()}}
  function get(){try{var v=JSON.parse(localStorage.getItem(K)||'null');if(!v||typeof v!=='object')return null;
      var o={order:clean(v.order),main:clean(v.main),tabs:clean(v.tabs).slice(0,MAXTAB)};
      cfg.items.forEach(function(n){if(o.order.indexOf(n.href)<0)o.order.push(n.href)});return o}catch(e){return null}}
  function put(o){try{localStorage.setItem(K,JSON.stringify(o))}catch(e){}}
  function reset(){try{localStorage.removeItem(K)}catch(e){}}
  function tabLink(n){var a=document.createElement('a');a.href=n.href;
    if(n.icon){var i=document.createElement('span');i.className='ic';i.setAttribute('aria-hidden','true');i.textContent=n.icon;a.appendChild(i)}
    var s=document.createElement('span');s.textContent=n.short;a.appendChild(s);
    if(n.href==='/unseen'&&cfg.unseen){var b=document.createElement('span');b.className='badge';b.textContent=String(cfg.unseen);a.appendChild(b)}
    if(n.href==='/'?location.pathname==='/':location.pathname.indexOf(n.href)===0)a.setAttribute('aria-current','page');return a}
  function apply(o){
    var desk=document.querySelector('nav.desk'),dmore=desk&&desk.querySelector('details.more'),dmenu=dmore&&dmore.querySelector('.menu');
    if(desk&&dmenu){var have={};Array.prototype.forEach.call(desk.querySelectorAll('a[href]'),function(a){have[a.getAttribute('href')]=a});
      o.order.forEach(function(h){var a=have[h];if(!a)return;if(o.main.indexOf(h)>=0)desk.insertBefore(a,dmore);else dmenu.appendChild(a)})}
    var bar=document.querySelector('nav.tabbar'),tmore=bar&&bar.querySelector('details.tabmore'),tmenu=tmore&&tmore.querySelector('.menu');
    if(bar&&tmenu){Array.prototype.forEach.call(bar.querySelectorAll(':scope>a'),function(a){a.remove()});while(tmenu.firstChild)tmenu.removeChild(tmenu.firstChild);
      o.order.forEach(function(h){var n=BY[h];if(o.tabs.indexOf(h)>=0)bar.insertBefore(tabLink(n),tmore);
        else{var a=document.createElement('a');a.href=h;a.textContent=n.label;tmenu.appendChild(a)}})}}
  var cur=get();if(cur)apply(cur);
  return {cfg:cfg,get:function(){return get()||def()},put:put,reset:reset,apply:apply,def:def,MAXTAB:MAXTAB,BY:BY}})();

(function(){
'use strict';
var $=DI.$,$$=DI.$$,post=DI.post;
// DI-105（12-29）：el、toast 也放進 DI，給這個大區塊外面的區塊用（我的儀表板原本直接用，在外面看不到，分析頁的程式會停掉）
DI.el=el;DI.toast=toast;
function norm(s){return String(s==null?'':s).toLowerCase()}
// DI-UI-03/04：解析度叫法（HD、FHD、QHD、WQXGA…）要整個詞才算中，HD 不中 FHD／QHD、2K 不中 2.2K；
// 詞的邊界是空白、標點、中文等非英數字（. 與 + 算詞的一部分，因為 2.5K、QHD+ 是一個詞）。其他字照舊子字串比對（1920x1080、zenbook 打一半也行）。
// list＝伺服器給的小寫叫法；多字的（full hd）比對前把空白拿掉，查詢和資料兩邊一起換。
function resMatcher(list){var set={},multi=[];(list||[]).forEach(function(w){w=String(w).toLowerCase();if(w.indexOf(' ')>=0){multi.push(w);w=w.replace(/ +/g,'')}set[w]=1});
  function n(s){s=String(s==null?'':s).toLowerCase();for(var i=0;i<multi.length;i++)s=s.split(multi[i]).join(multi[i].replace(/ +/g,''));return s}
  function hit(s,w){if(!set[w])return s.indexOf(w)>=0;var i=s.indexOf(w);
    while(i>=0){var a=i?s.charAt(i-1):'',b=s.charAt(i+w.length);if(!/[a-z0-9.+]/.test(a)&&!/[a-z0-9.+]/.test(b))return true;i=s.indexOf(w,i+1)}return false}
  return {n:n,hit:hit}}
// 171／I30 一句話查詢：從查找框抽出數字條件（亮度／SDR／nits、刷新率／Hz、尺寸／吋 ＋ 以上／以下／超過…），
// 有抽到數字條件時，句中的面板技術詞（OLED、IPS…）也改成對 r.t 的條件，其餘字照舊當關鍵字（AND）。
// 沒抽到任何數字條件＝看不懂，整句原封不動退回關鍵字查找。純函式、不碰 DOM（測試用 node 直接跑）。
// 欄位詞（放在數字前面的）；hz、nits、吋 只當數字後面的單位，免得「120Hz 16吋」被讀成刷新率 16
var QP_F={sdr:'亮度|sdr',hz:'刷新率|更新率',sz:'螢幕尺寸|尺寸'},
  QP_U={sdr:'nits|nit|尼特|cd/m2',hz:'hz|赫茲',sz:'吋|寸|inch|"'},
  QP_PRE='>=|≥|=>|>|<=|≤|=<|<|不超過|不高於|不少於|不低於|超過|大於|高於|多於|至少|至多|低於|小於|少於|不到|未滿',
  QP_POST='含以上|或以上|以上|含以下|或以下|以下|以內|起',
  QP_TECH=['qd-oled','qdoled','woled','tandem-oled','amoled','oled','mini-led','miniled','micro-led','microled','ips','lcd','va','tn','ltpo','ltps','igzo','e-ink'];
function qpOp(pre,post){pre=pre||'';post=post||'';
  if(/^(>=|≥|=>|至少|不少於|不低於)$/.test(pre))return 'ge';if(/^(>|超過|大於|高於|多於)$/.test(pre))return 'gt';
  if(/^(<=|≤|=<|至多|不超過|不高於)$/.test(pre))return 'le';if(/^(<|低於|小於|少於|不到|未滿)$/.test(pre))return 'lt';
  if(/以上|起/.test(post))return 'ge';if(/以下|以內/.test(post))return 'le';return 'eq'}
function qParse(text,RM){var raw=String(text==null?'':text),s=raw.toLowerCase(),conds=[],tech=[];
  if(s.normalize)s=s.normalize('NFKC');
  var N='(\\d+(?:\\.\\d+)?)',S='\\s*',PRE='('+QP_PRE+')?',POST='('+QP_POST+')?';
  ['sdr','hz','sz'].forEach(function(f){
    // 欄位詞在前：「亮度 500 以上」「SDR>=500」「刷新率 120 以下」「亮度超過 500 nits」
    var a=new RegExp('(?:'+QP_F[f]+')'+S+'(?:要|在|是|為|:)?'+S+PRE+S+N+S+'(?:'+QP_U[f]+')?'+S+POST,'g');
    s=s.replace(a,function(all,pre,v,post){conds.push({f:f,op:qpOp(pre,post),v:parseFloat(v)});return ' '});
    // 單位在後：「超過 120Hz」「120Hz以上」「16吋以上」「16 吋」；亮度、刷新率沒寫以上／以下就不算（照舊當關鍵字）
    var b=new RegExp(PRE+S+N+S+'(?:'+QP_U[f]+')'+S+POST,'g');
    s=s.replace(b,function(all,pre,v,post){if(f!=='sz'&&!pre&&!post)return all;conds.push({f:f,op:qpOp(pre,post),v:parseFloat(v)});return ' '})});
  if(!conds.length){var w0=(RM?RM.n(raw):raw.toLowerCase()).split(/\s+/).filter(Boolean);return {conds:[],tech:[],words:w0}}
  s=s.replace(/[，,、。；;！!？?]|而且|並且|以及|的|且|和|跟|及/g,' ');
  var words=[];(RM?RM.n(s):s).split(/\s+/).filter(Boolean).forEach(function(w){if(QP_TECH.indexOf(w)>=0)tech.push(w.replace(/[-\s]/g,''));else words.push(w)});
  return {conds:conds,tech:tech,words:words}}
function qCond(r,c){var x=r[c.f];if(x==null||x===''||isNaN(+x))return false;x=+x;
  if(c.op==='ge')return x>=c.v;if(c.op==='gt')return x>c.v;if(c.op==='le')return x<=c.v;if(c.op==='lt')return x<c.v;
  // 等於：尺寸整數吋＝同一整數吋（16 吋中 16.0／16.1，不中 15.6）；有小數就差 0.05 以內
  if(c.f==='sz'&&c.v===Math.floor(c.v))return Math.floor(x+1e-9)===c.v;return Math.abs(x-c.v)<0.05}
// I33 料號容錯：先照原本片段比對；比不到、而且查詢詞像料號（去掉 - _ 空白 . 後有英文有數字、至少 6 碼）時，
// 拿去掉分隔符號的料號比：是它的一段，或整個料號編輯距離 ≤1（少一、多一或錯一個字元）。一般短字不會因此亂中。
function pmCompact(s){return String(s==null?'':s).toLowerCase().replace(/[-_\s.]+/g,'')}
function pmLike(w){var c=pmCompact(w);return c.length>=6&&/\d/.test(c)&&/[a-z]/.test(c)}
function lev1(a,b){if(a===b)return 0;var la=a.length,lb=b.length;if(Math.abs(la-lb)>1)return 2;
  var i=0;while(i<la&&i<lb&&a.charAt(i)===b.charAt(i))i++;
  if(la===lb)return a.slice(i+1)===b.slice(i+1)?1:2;if(la>lb)return a.slice(i+1)===b.slice(i)?1:2;return a.slice(i)===b.slice(i+1)?1:2}
function pmFuzzy(pm,w){if(!pm||!pmLike(w))return false;var q=pmCompact(w);
  return String(pm).split(/[\/,;，、|]+/).some(function(p){p=pmCompact(p);return p.length>0&&(p.indexOf(q)>=0||lev1(p,q)<=1)})}
// 查找比對（查找頁 run() 用）：Q＝qParse 的結果。條件全部成立＋每個關鍵字都中（或料號容錯中）才算。
function qMatch(r,Q,RM){var i;for(i=0;i<Q.conds.length;i++)if(!qCond(r,Q.conds[i]))return false;
  if(Q.tech.length){var t=String(r.t||'').toLowerCase().replace(/[-\s]/g,'');for(i=0;i<Q.tech.length;i++)if(t.indexOf(Q.tech[i])<0)return false}
  if(Q.words.length){var s=RM.n(r.x+' '+r.r+' '+(r.sz||'')+' '+(r.hz?r.hz+'hz':''));
    for(i=0;i<Q.words.length;i++)if(!RM.hit(s,Q.words[i])&&!pmFuzzy(r.pm,Q.words[i]))return false}
  return true}
// I31 輸入提示：資料裡既有的品牌與面板料號（去重）。sugHits 用最後一個詞找（不分大小寫、分隔符號），開頭相符的排前面；沒有符合就回空陣列。
function sugList(rows){var seen={},out=[];(rows||[]).forEach(function(r){
    if(r.b&&!seen['b'+r.b.toLowerCase()]){seen['b'+r.b.toLowerCase()]=1;out.push({v:r.b,s:'品牌'})}
    String(r.pm||'').split(/[\/,;，、|]+/).forEach(function(p){p=p.trim();if(p&&!seen['p'+pmCompact(p)]){seen['p'+pmCompact(p)]=1;out.push({v:p,s:'面板料號'})}})});
  return out}
function sugHits(list,q,lim){q=pmCompact(q);if(!q)return [];var a=[],b=[];
  (list||[]).forEach(function(x){var v=pmCompact(x.v),i=v.indexOf(q);if(i===0)a.push(x);else if(i>0)b.push(x)});
  return a.concat(b).slice(0,lim||8)}
// I28 比較表自己的備註（localStorage 'di-cmp-notes'，{機型 key: 文字}）：空白就刪掉那一款；notesAny 看這幾款有沒有任何備註
function noteSet(o,k,v){var n={};for(var x in (o||{}))if(Object.prototype.hasOwnProperty.call(o,x)&&typeof o[x]==='string'&&o[x].trim())n[x]=o[x];
  v=String(v==null?'':v).slice(0,200);if(v.trim())n[k]=v;else delete n[k];return n}
function notesAny(o,keys){o=o||{};return (keys||[]).some(function(k){return typeof o[k]==='string'&&o[k].trim()!==''})}
// I22 我的查詢比兩期：rows＝目前查找列（model_row），im＝/api/issue-models（dates 新到舊、keys{日期:[key]}）；
// 兩期各自符合條件的機型：只在較新一期＝新增、只在較舊一期＝消失、兩期都有＝不變。少於兩期回 ok:false。
function issueCmp(rows,im,qs,RM){var dates=(im&&im.dates)||[];
  if(dates.length<2)return {ok:false,msg:'只有一期，無法比較',add:[],gone:[],same:[]};
  var by={};(rows||[]).forEach(function(r){by[r.k]=r});
  function hit(d){var o={};((im.keys||{})[d]||[]).forEach(function(k){var r=by[k];if(r&&savedMatch(r,qs,RM))o[k]=r});return o}
  var a=hit(dates[0]),b=hit(dates[1]),add=[],gone=[],same=[];
  Object.keys(a).forEach(function(k){(b[k]?same:add).push(a[k])});Object.keys(b).forEach(function(k){if(!a[k])gone.push(b[k])});
  return {ok:true,newer:dates[0],older:dates[1],add:add,gone:gone,same:same}}
// 193 來源權重（localStorage 'di-src-weights'，{來源名稱: 數字}）：只是這台裝置的建議排序，不改可信度與正式規則。
// srcOrder(items,w)：items＝[{s:來源,i:原順序}]，依權重大到小、同分照原順序；沒設任何權重就原樣回傳（順序不變）。
function srcClean(w){var o={};for(var k in (w||{})){var v=parseFloat(w[k]);if(k&&isFinite(v))o[k]=v}return o}
function srcOrder(items,w){w=srcClean(w);if(!Object.keys(w).length)return (items||[]).slice();
  function g(x){return Object.prototype.hasOwnProperty.call(w,x.s)?w[x.s]:0}
  return (items||[]).slice().sort(function(a,b){return g(b)-g(a)||a.i-b.i})}
function srcTop(w){w=srcClean(w);var m=null;for(var k in w)if(w[k]>0&&(m===null||w[k]>m))m=w[k];return m}
function el(tag,text,attrs){var e=document.createElement(tag);if(text!=null)e.textContent=text;for(var k in (attrs||{}))e.setAttribute(k,attrs[k]);return e}
// 目前這頁的選單項目標出來
$$('.top nav a,.tabbar a').forEach(function(a){var p=a.getAttribute('href');if(p==='/'?location.pathname==='/':location.pathname.indexOf(p)===0)a.setAttribute('aria-current','page')});
// 「更多」選單：點外面或按 Esc 收起來
document.addEventListener('click',function(e){$$('details.more[open]').forEach(function(d){if(!d.contains(e.target))d.removeAttribute('open')})});
// DI-098（12-29）：登出改成 POST（同主機別的服務放一張圖片就能讓你登出的那招沒用了）；按一下照樣直接登出，沒 JS 時 /logout 會給一個登出按鈕
document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a.logout');if(!a)return;e.preventDefault();var f=document.createElement('form');f.method='post';f.action='/logout';document.body.appendChild(f);f.submit()});
document.addEventListener('keydown',function(e){if(e.key==='Escape')$$('details.more[open]').forEach(function(d){d.removeAttribute('open')})});

// ---------- 並排比較 ----------
// 選的機型記在這台裝置（localStorage），最多 4 款；比較頁網址帶 k=，可以加書籤。
var CMP_MAX=4;
function cmpGet(){try{var v=JSON.parse(localStorage.getItem('di-cmp')||'[]');return Array.isArray(v)?v.filter(function(x){return typeof x==='string'}).slice(0,CMP_MAX):[]}catch(e){return []}}
function cmpSet(v){try{localStorage.setItem('di-cmp',JSON.stringify(v.slice(0,CMP_MAX)))}catch(e){}cmpShow()}
function cmpUrl(v){return '/compare?'+v.map(function(k){return 'k='+encodeURIComponent(k)}).join('&')}
function cmpShow(){var v=cmpGet(),bar=$('#cmpbar');if(bar){bar.hidden=!v.length||location.pathname==='/compare';$('#cmpn').textContent=v.length;bar.setAttribute('href',cmpUrl(v))}
  $$('button.cmpadd').forEach(function(b){var on=v.indexOf(b.getAttribute('data-k'))>=0;b.setAttribute('aria-pressed',on?'true':'false');b.textContent=on?'已加入比較':'加入比較'})}
function cmpToggle(k){var v=cmpGet(),i=v.indexOf(k);
  if(i>=0){v.splice(i,1);cmpSet(v);return}
  if(v.length>=CMP_MAX){toast('最多比較 '+CMP_MAX+' 款，先移除一款');return}
  v.push(k);cmpSet(v);if(v.length>=2)toast('已選 '+v.length+' 款，按右下角「比較」看對照')}
document.addEventListener('click',function(e){var b=e.target.closest&&e.target.closest('button.cmpadd');if(b){cmpToggle(b.getAttribute('data-k'))}});
var ck=$('#cmpkeys');
if(ck){var keys=JSON.parse(ck.textContent);if(keys.length)cmpSet(keys);
  var cd=$('#cmpdiff');if(cd)cd.addEventListener('change',function(){$('#cmptable').classList.toggle('onlydiff',cd.checked);var mc=$('#mcmp');if(mc)mc.classList.toggle('onlydiff',cd.checked)});
  $$('button.cmpdel').forEach(function(b){b.addEventListener('click',function(){var v=cmpGet().filter(function(k){return k!==b.getAttribute('data-k')});cmpSet(v);location.href=cmpUrl(v)})});
  var cc=$('#cmpclear');if(cc)cc.addEventListener('click',function(){cmpSet([]);location.href='/compare'})
  // I28 自己的備註：重新整理仍在；這幾款全部空白時備註列隱藏（按「加備註」才出現，清空離開輸入框後再隱藏）
  // DI-113（12-29）：備註改存 NAS（機型筆記的「比較表備註」），換裝置也在；以前存在這台瀏覽器的（di-cmp-notes）第一次開時搬上去
  var nt=$('#cmpnotes'),NK='di-cmp-notes';
  function localNotes(){try{var v=JSON.parse(localStorage.getItem(NK)||'{}');return v&&typeof v==='object'&&!Array.isArray(v)?v:{}}catch(e){return {}}}
  if(nt){var nin=$$('input.cmpnote',nt),nks=nin.map(function(x){return x.getAttribute('data-k')}),nv={},ntm={};
    function nlabel(x){return String(x.getAttribute('aria-label')||'').replace(/ 的備註$/,'')}
    function nfill(){nin.forEach(function(x){x.value=nv[x.getAttribute('data-k')]||''});nt.hidden=!notesAny(nv,nks)}
    function nsave(x){var k=x.getAttribute('data-k');clearTimeout(ntm[k]);ntm[k]=setTimeout(function(){
      post('/api/notes',{type:'model',val:k,label:nlabel(x),op:'cmp',text:x.value}).then(function(j){if(!j.ok)toast(j.error||'備註沒存成功')})
        .catch(function(){toast('連不到 NAS，備註沒存成功')})},600)}
    fetch('/api/notes?type=model',{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){
      ((j&&j.items)||[]).forEach(function(e){if(e.cmp)nv[e.val]=e.cmp});
      var old=localNotes(),jobs=[];
      Object.keys(old).forEach(function(k){var v=String(old[k]||'').slice(0,200);if(v.trim()&&!nv[k]){nv[k]=v;
        jobs.push(post('/api/notes',{type:'model',val:k,label:k.split('|').slice(0,2).join(' '),op:'cmp',text:v}))}});
      if(Object.keys(old).length)Promise.all(jobs).then(function(rs){if(rs.every(function(r){return r&&r.ok})){try{localStorage.removeItem(NK)}catch(e){}
        if(jobs.length)toast('比較表的備註已搬到 NAS（'+jobs.length+' 款），換裝置也看得到')}}).catch(function(){});
      nfill()}).catch(function(){nv=localNotes();nfill()});  // 連不到 NAS：先顯示這台以前存的
    nin.forEach(function(x){
      x.addEventListener('input',function(){nv[x.getAttribute('data-k')]=x.value;nsave(x)});
      x.addEventListener('change',function(){if(!notesAny(nv,nks))nt.hidden=true})});
    var na=$('#cmpnoteadd');if(na)na.addEventListener('click',function(){nt.hidden=false;if(nin[0])nin[0].focus()})}
}
cmpShow();

// ---------- Ctrl+K 指令面板 ----------
// 任何一頁按 Ctrl+K／⌘K 或右上角「⌕」：打字找頁面、機型（品牌、機型、尺寸、技術）、期數（日期），Enter 打開。
// DI-116（12-29）：指令面板的頁面清單由選單（navall）產生，選單排的順序就是這裡的順序；底下另外加幾個常用的子頁。
var PAGE_EXTRA=[['市場訊號：近 7 天','/signals?days=7'],['市場訊號：只看 A、B','/signals?conf=AB'],['新增點子','/innovation/new'],['新增面板填報','/submit/new'],['趨勢雷達','/strategy#radar'],['字級、選單、靜音','/settings']];
var PAGES=(function(){var base=[['本週重點（首頁）','/'],['市場訊號','/signals'],['策略分析','/strategy'],['發想室','/innovation'],['面板填報','/submit'],['怎麼用','/howto'],['查找機型','/search'],['歷期週報','/issues'],['分析','/analysis'],['排行榜','/rank'],['並排比較','/compare'],['沒看過的','/unseen'],['更正','/corrections'],['狀態與更新','/status'],['設定','/settings']];
  var ALIAS={'/':'本週重點（首頁）','/search':'查找機型'};
  if(typeof NAVCFG!=='undefined'&&NAVCFG){var o=NAVCFG.get();base=o.order.map(function(h){return [ALIAS[h]||NAVCFG.BY[h].label,h]})}
  return base.concat(PAGE_EXTRA)})();
var pal=null,palData=null,palSel=0,palHits=[];
function palLoad(){if(palData)return Promise.resolve(palData);
  return fetch('/api/palette',{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){palData=j;return j})}
function palRender(){var rm=resMatcher(palData&&palData.rw),q=rm.n(pal.input.value).split(/\s+/).filter(Boolean),out=[];
  function hit(s){s=rm.n(s);return q.every(function(w){return rm.hit(s,w)})}
  PAGES.forEach(function(p){if(!q.length||hit(p[0]+' '+p[1]))out.push({t:p[0],s:'頁面',u:p[1]})});
  if(palData){var lim=q.length?40:0;
    palData.issues.forEach(function(d){if(q.length&&out.length<60&&hit(d+' 週報'))out.push({t:d+' 週報',s:'期數',u:'/issue/'+d})});
    // I31 品牌、面板料號提示（資料來自 /api/palette 的 brands、pms）：品牌帶到查找頁的品牌篩選，料號帶到查找頁搜這個料號
    if(q.length){var pq=pal.input.value.trim();
      sugHits((palData.brands||[]).map(function(b){return {v:b}}),pq,5).forEach(function(x){out.push({t:x.v,s:'品牌',u:'/search?fb='+encodeURIComponent(x.v)})});
      sugHits((palData.pms||[]).map(function(p){return {v:p}}),pq,5).forEach(function(x){out.push({t:x.v,s:'面板料號',u:'/search?q='+encodeURIComponent(x.v)})})}
    for(var i=0;i<palData.models.length&&lim>0;i++){var m=palData.models[i];if(hit(m[1]+' '+m[2]+' '+(m[3]||''))){out.push({t:m[1]||'（無機型名）',s:m[2],u:'/model?k='+encodeURIComponent(m[0])});lim--}}
    if(q.length)out.push({t:'在查找頁搜「'+pal.input.value.trim()+'」',s:'全部欄位',u:'/search?q='+encodeURIComponent(pal.input.value.trim())})}
  palHits=out;palSel=Math.min(palSel,Math.max(out.length-1,0));pal.list.textContent='';
  out.forEach(function(h,i){var li=el('li',null,{role:'option','aria-selected':i===palSel?'true':'false',id:'palo'+i});li.appendChild(el('span',h.t));
    if(h.s)li.appendChild(el('span',h.s,{'class':'muted'}));li.addEventListener('mousedown',function(e){e.preventDefault();location.href=h.u});pal.list.appendChild(li)});
  pal.input.setAttribute('aria-activedescendant',out.length?'palo'+palSel:'');
  var cur=$('#palo'+palSel);if(cur&&cur.scrollIntoView)cur.scrollIntoView({block:'nearest'})}
function palOpen(){if(!pal){var wrap=el('div',null,{'class':'pal',role:'dialog','aria-modal':'true','aria-label':'快速跳轉'});
    var box=el('div',null,{'class':'box'});var input=el('input',null,{type:'search',placeholder:'找機型、品牌、面板料號、期數（2026-12-20）或頁面',
      'aria-label':'快速跳轉','role':'combobox','aria-expanded':'true','aria-controls':'pallist',autocomplete:'off'});
    var list=el('ul',null,{role:'listbox',id:'pallist'});
    box.appendChild(input);box.appendChild(list);box.appendChild(el('div','↑↓ 選擇・Enter 打開・Esc 關閉',{'class':'foot muted'}));wrap.appendChild(box);document.body.appendChild(wrap);
    pal={wrap:wrap,input:input,list:list,back:null};
    wrap.addEventListener('mousedown',function(e){if(e.target===wrap)palClose()});
    input.addEventListener('input',function(){palSel=0;palRender()});
    input.addEventListener('keydown',function(e){
      if(e.key==='ArrowDown'){e.preventDefault();palSel=Math.min(palSel+1,palHits.length-1);palRender()}
      else if(e.key==='ArrowUp'){e.preventDefault();palSel=Math.max(palSel-1,0);palRender()}
      else if(e.key==='Enter'){e.preventDefault();var h=palHits[palSel];if(h)location.href=h.u}
      else if(e.key==='Escape'){e.preventDefault();palClose()}
      else if(e.key==='Tab'){e.preventDefault()}})}
  pal.back=document.activeElement;pal.wrap.hidden=false;pal.input.value='';palSel=0;palRender();pal.input.focus();
  palLoad().then(function(){if(!pal.wrap.hidden)palRender()}).catch(function(){})}
function palClose(){if(!pal)return;pal.wrap.hidden=true;if(pal.back&&pal.back.focus)pal.back.focus()}
document.addEventListener('keydown',function(e){if((e.ctrlKey||e.metaKey)&&!e.altKey&&(e.key==='k'||e.key==='K')){e.preventDefault();if(pal&&!pal.wrap.hidden)palClose();else palOpen()}});
var pb=$('#palbtn');if(pb)pb.addEventListener('click',palOpen);

// ---------- 鍵盤快捷鍵 ----------
// 打字時不觸發；按 g 之後 1.5 秒內按第二個鍵
var GO={h:'/',s:'/search',i:'/issues',a:'/analysis',r:'/rank',c:'/compare',u:'/unseen',e:'/corrections'};
var gAt=0;
// j／k：在這頁的結果（查找表、排行、比較、歷期搜尋、訊號、沒看過的…）一筆一筆移動，焦點放在那一筆的第一個連結，按 Enter 打開
var ROW_SEL=['#ftable tbody tr','#ihits>li','main table.data tr','main .list>li'];
function rowItems(){for(var i=0;i<ROW_SEL.length;i++){var it=$$(ROW_SEL[i]).filter(function(x){return (x.tagName==='LI'||x.querySelector('td'))&&x.querySelector('a[href]')&&x.offsetParent!==null});if(it.length)return it}return []}
function rowMove(it,d){var cur=-1;for(var i=0;i<it.length;i++)if(it[i].classList.contains('kcur')||it[i].contains(document.activeElement)){cur=i;break}
  var n=cur<0?(d>0?0:it.length-1):Math.max(0,Math.min(it.length-1,cur+d));
  $$('.kcur').forEach(function(x){x.classList.remove('kcur')});it[n].classList.add('kcur');
  var a=it[n].querySelector('a[href]');if(a)a.focus({preventScroll:true});if(it[n].scrollIntoView)it[n].scrollIntoView({block:'nearest'})}
function typing(t){return !!t&&(/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)||t.isContentEditable)}
document.addEventListener('keydown',function(e){
  if(e.ctrlKey||e.metaKey||e.altKey||typing(e.target)||(pal&&!pal.wrap.hidden))return;
  if(e.key==='/'){e.preventDefault();var f=$('#fq')||$('#iq');if(f)f.focus();else palOpen();return}
  if(e.key==='?'){e.preventDefault();toast('快捷鍵：/ 搜尋、j／k 下一筆／上一筆（Enter 打開）、Ctrl+K 跳到任何頁或機型、g 再按 h 首頁、s 查找、i 歷期、a 分析、r 排行、c 比較、u 沒看過的、e 更正');return}
  if(e.key==='g'){gAt=Date.now();return}
  if((e.key==='j'||e.key==='k')&&Date.now()-gAt>=1500){var it=rowItems();if(!it.length)return;e.preventDefault();rowMove(it,e.key==='j'?1:-1);return}
  if(Date.now()-gAt<1500&&GO.hasOwnProperty(e.key)){gAt=0;location.href=GO[e.key]}});

var dataEl=$('#data');var DATA=dataEl?JSON.parse(dataEl.textContent):null;

// ---------- 查找機型 ----------
var table=$('#ftable');
if(table&&DATA){
  var sortKey='lu',sortDir=-1;
  function fill(sel,key){var c={};DATA.forEach(function(r){if(r[key])c[r[key]]=(c[r[key]]||0)+1});
    Object.keys(c).sort(function(a,b){return c[b]-c[a]}).forEach(function(v){sel.appendChild(el('option',v+'（'+c[v]+'）',{value:v}))})}
  fill($('#fb'),'b');fill($('#fm'),'mk');fill($('#ft'),'t');fill($('#fcv'),'cv');
  var params=new URLSearchParams(location.search);
  var IDS=['fq','fb','fm','ft','fs1','fs2','fhz','frw','fsdr','fp1','fp2','fcv','ftc','fc','fd1','fd2'];
  IDS.forEach(function(id){if(params.get(id))$('#'+id).value=params.get(id)});
  if(params.get('fman'))$('#fman').checked=true;if(params.get('s')){sortKey=params.get('s');sortDir=params.get('d')==='1'?1:-1}
  var last=[],RM=resMatcher(JSON.parse(($('#reswords')||{}).textContent||'[]'));
  // DI-UI-07 手機：篩選收在底部抽屜（「篩選」按鈕打開；關閉、看結果、點旁邊、Esc 都會關）；結果改卡片
  var fd=$('#fdrawer'),fo=$('#fopen'),fbk=$('#fback');
  function drawer(on){fd.classList.toggle('open',on);fo.setAttribute('aria-expanded',on?'true':'false');fbk.hidden=!on;document.body.classList.toggle('sheet-open',on);
    if(on){$('#fclose').focus({preventScroll:true})}else if(document.activeElement&&fd.contains(document.activeElement))fo.focus()}
  fo.addEventListener('click',function(){drawer(!fd.classList.contains('open'))});
  $('#fclose').addEventListener('click',function(){drawer(false)});$('#fdone').addEventListener('click',function(){drawer(false)});
  fbk.addEventListener('click',function(){drawer(false)});
  document.addEventListener('keydown',function(e){if(e.key==='Escape'&&fd.classList.contains('open'))drawer(false)});
  function card(r){var li=el('li',null,{'class':'fcard'});var h=el('div',null,{'class':'fchead'});
    h.appendChild(el('a',((r.b?r.b+' ':'')+(r.m||'（無機型名）')),{href:'/model?k='+encodeURIComponent(r.k)}));if(r.manual)h.appendChild(el('span',' 更正',{'class':'tag ok'}));li.appendChild(h);
    var dl=el('dl',null,{'class':'fspec'});
    [['尺寸',r.sz?r.sz+'"':''],['技術',r.t],['解析度',r.r],['刷新率',r.hz?r.hz+' Hz':''],['亮度',r.sdr?'SDR '+r.sdr+' nits':''],['色域',r.p3?'DCI-P3 '+r.p3+'%':''],['面板廠',r.mk]].forEach(function(p){
      var d=el('div');d.appendChild(el('dt',p[0]));d.appendChild(el('dd',p[1]===''||p[1]==null?'—':String(p[1])));dl.appendChild(d)});
    li.appendChild(dl);li.appendChild(el('button','加入比較',{type:'button','class':'small cmpadd','data-k':r.k}));return li}
  function num(id){var v=parseFloat($('#'+id).value);return isNaN(v)?null:v}
  function run(){
    var Q=qParse($('#fq').value,RM),b=$('#fb').value,m=$('#fm').value,t=$('#ft').value,
      s1=num('fs1'),s2=num('fs2'),hz=num('fhz'),rw=num('frw'),sdr=num('fsdr'),p1=num('fp1'),p2=num('fp2'),cv=$('#fcv').value,tc=$('#ftc').value,c=$('#fc').value,d1=$('#fd1').value,d2=$('#fd2').value,man=$('#fman').checked;
    var hits=DATA.filter(function(r){
      if(b&&r.b!==b)return false;if(m&&r.mk!==m)return false;if(t&&r.t!==t)return false;
      if(s1!=null&&!(r.sz>=s1))return false;if(s2!=null&&!(r.sz<=s2))return false;
      if(hz!=null&&!(r.hz>=hz))return false;if(rw!=null&&!(r.rw>=rw))return false;if(sdr!=null&&!(r.sdr>=sdr))return false;
      if(p1!=null&&!(r.usd>=p1))return false;if(p2!=null&&!(r.usd<=p2))return false;if(cv&&r.cv!==cv)return false;
      if(tc&&r.tc!==tc)return false;if(c&&c.indexOf(r.c)<0)return false;if(d1&&r.fs<d1)return false;if(d2&&r.fs>d2)return false;
      if(man&&!r.manual)return false;
      return qMatch(r,Q,RM)});
    hits.sort(function(a,x){var p=a[sortKey],q=x[sortKey];if(p==null||p==='')return 1;if(q==null||q==='')return -1;return (p>q?1:p<q?-1:0)*sortDir});
    last=hits;
    var u=new URLSearchParams();IDS.forEach(function(id){var v=$('#'+id).value;if(v)u.set(id==='fq'?'q':id,v)});if(man)u.set('fman','1');
    if(sortKey!=='lu'||sortDir!==-1){u.set('s',sortKey);u.set('d',String(sortDir))}
    history.replaceState(null,'',location.pathname+(u.toString()?'?'+u.toString():''));
    $('#fn').textContent='符合 '+hits.length+' 款';
    var nf=IDS.filter(function(id){return id!=='fq'&&$('#'+id).value}).length+(man?1:0),bd=$('#fbadge');bd.hidden=!nf;bd.textContent=nf||'';
    $('#fdone').textContent='看 '+hits.length+' 款結果';
    vrKey='';vrender(true)}
  function row(r){var tr=document.createElement('tr');
    var a=el('a',r.m||'（無機型名）',{href:'/model?k='+encodeURIComponent(r.k)});
    [r.b,null,r.sz?r.sz+'"':'',r.t,r.r,r.hz||'',r.sdr||'',r.p3||'',r.mk,r.usd?'$'+r.usd:'',r.c,r.fs,r.lu].forEach(function(v,i){
      var td=document.createElement('td');if(i===1){td.appendChild(a);if(r.manual)td.appendChild(el('span',' 更正',{'class':'tag ok'}))}else td.textContent=v;tr.appendChild(td)});
    var tdc=document.createElement('td');tdc.appendChild(el('button','加入比較',{type:'button','class':'small cmpadd','data-k':r.k}));tr.appendChild(tdc);return tr}
  // I82 虛擬捲動：全部符合的（last）都能捲到，只畫看得到的前後幾十列，上下用佔位撐出完整高度。
  // 桌機畫表格、手機畫卡片（看得到哪個就畫哪個，另一個清空）；篩選與排序照舊，CSV 仍用完整 last。
  var VR_BUF=25,vrH={t:37,c:180},vrKey='',vrBusy=false;
  function vpad(tbl,h){var x;if(tbl){x=el('tr',null,{'class':'vpad','aria-hidden':'true'});var td=el('td',null,{colspan:'14'});td.style.height=h+'px';x.appendChild(td)}
    else{x=el('li',null,{'class':'vpad','aria-hidden':'true'});x.style.height=h+'px'}return x}
  function vrender(force){
    var tbl=table.offsetParent!==null,box=tbl?$('tbody',table):$('#fcards'),other=tbl?$('#fcards'):$('tbody',table);
    if(other.firstChild)other.textContent='';
    var n=last.length,h=tbl?vrH.t:vrH.c,top=box.getBoundingClientRect().top,vh=window.innerHeight||document.documentElement.clientHeight||800;
    var s=Math.max(0,Math.min(n,Math.floor(-top/h)-VR_BUF)),e=Math.min(n,Math.max(s+VR_BUF,Math.ceil((vh-top)/h)+VR_BUF));
    var key=(tbl?'t':'c')+s+':'+e+':'+n;if(!force&&key===vrKey)return;vrKey=key;
    box.textContent='';box.appendChild(vpad(tbl,s*h));
    var first=null,lastEl=null;for(var i=s;i<e;i++){var x=tbl?row(last[i]):card(last[i]);box.appendChild(x);if(!first)first=x;lastEl=x}
    box.appendChild(vpad(tbl,(n-e)*h));
    if(first&&!vrBusy){var avg=(lastEl.getBoundingClientRect().bottom-first.getBoundingClientRect().top)/(e-s);
      if(avg>4&&Math.abs(avg-h)>2){if(tbl)vrH.t=avg;else vrH.c=avg;vrBusy=true;vrender(true);vrBusy=false;return}}
    if(typeof cmpShow==='function')cmpShow();colsApply()}
  var vrRaf=0;function vrSoon(){if(vrRaf)return;var f=function(){vrRaf=0;vrender(false)};vrRaf=window.requestAnimationFrame?window.requestAnimationFrame(f):setTimeout(f,16)}
  window.addEventListener('scroll',vrSoon,{passive:true});window.addEventListener('resize',function(){vrKey='';vrSoon()});
  $$('th[data-s]',table).forEach(function(th){th.addEventListener('click',function(){var k=th.getAttribute('data-s');if(sortKey===k)sortDir=-sortDir;else{sortKey=k;sortDir=1}run()})});
  $$('#filters input,#filters select').forEach(function(e){e.addEventListener('input',run);e.addEventListener('change',run)});
  $('#fcsv').addEventListener('click',function(){
    var cols=[['b','品牌'],['m','機型'],['sz','尺寸'],['t','技術'],['r','解析度'],['hz','Hz'],['sdr','SDR'],['p3','P3%'],['mk','面板廠'],['pm','面板型號'],['tc','觸控'],['cpu','處理器'],['gpu','GPU'],['usd','美元起價'],['c','可信度'],['fs','第一次看到'],['lu','更新'],['k','key']];
    function cell(v){v=v==null?'':String(v);if(/^[=+\-@\t\r]/.test(v))v="'"+v;return /[",\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v}
    var lines=[cols.map(function(c){return c[1]}).join(',')];last.forEach(function(r){lines.push(cols.map(function(c){return cell(r[c[0]])}).join(','))});
    var a=el('a',null,{href:URL.createObjectURL(new Blob(['\ufeff'+lines.join('\r\n')],{type:'text/csv'})),download:'顯示器情報-查找-'+new Date().toISOString().slice(0,10)+'.csv'});
    document.body.appendChild(a);a.click();a.remove()});
  // 存下的查找條件（只記在這台裝置）
  function savedGet(){try{var v=JSON.parse(localStorage.getItem('di-saved')||'[]');return Array.isArray(v)?v.filter(function(s){return s&&typeof s.n==='string'&&typeof s.q==='string'&&s.q.charAt(0)==='?'}).slice(0,30):[]}catch(e){return []}}
  function savedSet(v){try{localStorage.setItem('di-saved',JSON.stringify(v.slice(0,30)))}catch(e){}savedShow()}
  function savedShow(){var box=$('#saved'),v=savedGet();box.textContent='';box.hidden=!v.length;if(!v.length)return;
    box.appendChild(el('span','存下的條件：',{'class':'muted'}));
    v.forEach(function(s,i){box.appendChild(el('a',s.n,{href:'/search'+s.q}));
      var x=el('button','×',{type:'button','class':'small','aria-label':'刪除 '+s.n});
      x.addEventListener('click',function(){var w=savedGet();var gone=w.splice(i,1)[0];savedSet(w);toast('已刪除「'+gone.n+'」')});box.appendChild(x);
      var c2=el('button','比兩期',{type:'button','class':'small','aria-label':'用「'+s.n+'」比最近兩期週報'});c2.addEventListener('click',function(){savedCmp(s)});box.appendChild(c2)})}
  // I22 一鍵比最近兩期週報：符合條件的機型分「新增／消失／不變」，結果放在存下的條件下面（只在這台裝置算）
  var imData=null;
  function savedCmp(s){var out=$('#savedcmp');if(!out){out=el('div',null,{id:'savedcmp','class':'card','aria-live':'polite'});var sb=$('#saved');sb.parentNode.insertBefore(out,sb.nextSibling)}
    out.textContent='比對中…';
    (imData?Promise.resolve(imData):fetch('/api/issue-models',{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){imData=j;return j}))
      .then(function(im){var R=issueCmp(DATA,im,s.q,RM);out.textContent='';out.appendChild(el('b','「'+s.n+'」比兩期'));
        if(!R.ok){out.appendChild(el('p',R.msg,{'class':'muted'}));return}
        out.appendChild(el('p',R.newer+'（較新）對 '+R.older+'（較舊）週報裡符合這組條件的機型',{'class':'muted'}));
        [['新增','只在 '+R.newer,R.add],['消失','只在 '+R.older,R.gone],['不變','兩期都有',R.same]].forEach(function(g){
          var p=el('div');p.appendChild(el('span',g[0]+' '+g[2].length,{'class':'tag'+(g[0]==='新增'?' new':g[0]==='不變'?' ok':'')}));
          p.appendChild(el('span',g[1]+'：',{'class':'muted'}));
          if(!g[2].length)p.appendChild(el('span','沒有',{'class':'muted'}));
          g[2].forEach(function(r,j){if(j)p.appendChild(document.createTextNode('、'));p.appendChild(el('a',(r.b?r.b+' ':'')+(r.m||''),{href:'/model?k='+encodeURIComponent(r.k)}))});out.appendChild(p)})})
      .catch(function(){out.textContent='連不到 NAS，沒有比對'})}
  $('#fsave').addEventListener('click',function(){var q=location.search;if(!q){toast('還沒有設條件');return}
    var n=window.prompt('這組條件叫什麼？',($('#fq').value||'我的條件').slice(0,30));if(!n)return;n=n.trim().slice(0,30);if(!n)return;
    var v=savedGet().filter(function(s){return s.n!==n});v.unshift({n:n,q:q});savedSet(v);toast('已存「'+n+'」')});
  savedShow();
  // 最近搜尋（全文框打過的字，只記在這台裝置，最多 10 筆）
  var RECENT_MAX=10;
  function recentGet(){try{var v=JSON.parse(localStorage.getItem('di-recent')||'[]');return Array.isArray(v)?v.filter(function(x){return typeof x==='string'&&x.trim()}).slice(0,RECENT_MAX):[]}catch(e){return []}}
  function recentSet(v){try{if(v.length)localStorage.setItem('di-recent',JSON.stringify(v.slice(0,RECENT_MAX)));else localStorage.removeItem('di-recent')}catch(e){}recentShow()}
  function recentAdd(){var q=$('#fq').value.trim().slice(0,60);if(q.length<2)return;
    var v=recentGet().filter(function(x){return norm(x)!==norm(q)});v.unshift(q);recentSet(v)}
  function recentShow(){var box=$('#recent'),v=recentGet();if(!box)return;box.textContent='';box.hidden=!v.length;if(!v.length)return;
    box.appendChild(el('span','最近搜尋：',{'class':'muted'}));
    v.forEach(function(q){box.appendChild(el('a',q,{href:'/search?q='+encodeURIComponent(q)}))});
    var x=el('button','清除',{type:'button','class':'small','aria-label':'清除最近搜尋'});
    x.addEventListener('click',function(){recentSet([]);toast('已清除最近搜尋')});box.appendChild(x)}
  $('#fq').addEventListener('change',recentAdd);
  $('#fq').addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();recentAdd()}});
  table.addEventListener('click',function(e){if(e.target.closest&&e.target.closest('tbody a'))recentAdd()});
  recentShow();
  // 表格欄位自選（只記在這台裝置；機型欄一定顯示）
  var COLS=$$('thead th',table).map(function(th){return th.textContent});
  function hiddenGet(){try{var v=JSON.parse(localStorage.getItem('di-cols')||'[]');return Array.isArray(v)?v:[]}catch(e){return []}}
  function colsApply(){var h=hiddenGet();$$('tr',table).forEach(function(tr){if(tr.classList.contains('vpad'))return;Array.prototype.forEach.call(tr.children,function(td,i){td.classList.toggle('colhide',i!==1&&h.indexOf(i)>=0)})})}
  $('#fcols').addEventListener('click',function(){var box=$('#colpick'),btn=$('#fcols');if(!box.hidden){box.hidden=true;btn.setAttribute('aria-expanded','false');return}
    box.textContent='';var h=hiddenGet();
    COLS.forEach(function(c,i){if(i===1)return;var lb=el('label');var cb=el('input',null,{type:'checkbox'});cb.checked=h.indexOf(i)<0;
      cb.addEventListener('change',function(){var v=hiddenGet().filter(function(x){return x!==i});if(!cb.checked)v.push(i);try{localStorage.setItem('di-cols',JSON.stringify(v))}catch(e){}colsApply()});
      lb.appendChild(cb);lb.appendChild(document.createTextNode(' '+c));box.appendChild(lb)});
    box.hidden=false;btn.setAttribute('aria-expanded','true')});
  // I31 查找框輸入提示：用最後一個詞找既有品牌與面板料號，選了就帶入（前面打的字保留）；沒有符合就清空，不出現提示
  var SUG=sugList(DATA),fql=$('#fqlist');
  function sugShow(){if(!fql)return;var v=$('#fq').value,m=/(\S*)$/.exec(v),last=m?m[1]:'',head=v.slice(0,v.length-last.length);fql.textContent='';
    if(last.length<1)return;sugHits(SUG,last,8).forEach(function(x){if(norm(x.v)===norm(last))return;fql.appendChild(el('option',x.s,{value:head+x.v}))})}
  $('#fq').addEventListener('input',sugShow);
  // I24 欄寬：拖表頭右緣調整（滑鼠、觸控都行），記在這台裝置（localStorage 'di-colw'，{欄序: px}）；「清除欄寬」回預設。
  // 只設 thead 的 th 寬度，tbody 由虛擬捲動照畫；把手的點擊不會觸發排序。
  function colwGet(){try{var v=JSON.parse(localStorage.getItem('di-colw')||'{}');return v&&typeof v==='object'&&!Array.isArray(v)?v:{}}catch(e){return {}}}
  function colwApply(){var w=colwGet();$$('thead th',table).forEach(function(th,i){var px=parseInt(w[i],10);if(px>=40&&px<=1200){th.style.width=px+'px';th.style.minWidth=px+'px'}else{th.style.width='';th.style.minWidth=''}})}
  $$('thead th',table).forEach(function(th,i){var hd=el('span',null,{'class':'colrs','aria-hidden':'true',title:'拖曳調整欄寬'});th.appendChild(hd);
    hd.addEventListener('click',function(e){e.stopPropagation()});
    hd.addEventListener('pointerdown',function(e){e.preventDefault();e.stopPropagation();var x0=e.clientX,w0=th.getBoundingClientRect().width,px=Math.round(w0);
      if(hd.setPointerCapture)try{hd.setPointerCapture(e.pointerId)}catch(_){}
      table.classList.add('colresizing');
      function mv(ev){px=Math.max(40,Math.min(1200,Math.round(w0+ev.clientX-x0)));th.style.width=px+'px';th.style.minWidth=px+'px'}
      function up(){hd.removeEventListener('pointermove',mv);hd.removeEventListener('pointerup',up);hd.removeEventListener('pointercancel',up);table.classList.remove('colresizing');
        var w=colwGet();w[i]=px;try{localStorage.setItem('di-colw',JSON.stringify(w))}catch(_){}vrKey='';vrSoon()}
      hd.addEventListener('pointermove',mv);hd.addEventListener('pointerup',up);hd.addEventListener('pointercancel',up)})});
  colwApply();
  $('#fcolw').addEventListener('click',function(){try{localStorage.removeItem('di-colw')}catch(e){}colwApply();vrKey='';vrSoon();toast('欄寬已回到預設')});
  $('#freset').addEventListener('click',function(){$$('#filters input').forEach(function(e){if(e.type==='checkbox')e.checked=false;else e.value=''});$$('#filters select').forEach(function(e){e.value=''});run()});
  run();
}

// ---------- 搜尋字標出來 ----------
// 不用 HTML 字串：文字切段後用 textContent＋<mark>，資料裡的 < > 不會變成標籤
function markRanges(text,words){var low=String(text).toLowerCase(),rs=[];if(low.length!==String(text).length)return rs;
  words.forEach(function(w){if(!w)return;var i=low.indexOf(w);while(i>=0){rs.push([i,i+w.length]);i=low.indexOf(w,i+w.length)}});
  rs.sort(function(a,b){return a[0]-b[0]||b[1]-a[1]});var out=[];
  rs.forEach(function(r){var l=out[out.length-1];if(l&&r[0]<=l[1])l[1]=Math.max(l[1],r[1]);else out.push([r[0],r[1]])});return out}
function markWords(node,text,words){text=String(text==null?'':text);var at=0;
  markRanges(text,words).forEach(function(r){if(r[0]>at)node.appendChild(document.createTextNode(text.slice(at,r[0])));
    node.appendChild(el('mark',text.slice(r[0],r[1])));at=r[1]});
  if(at<text.length)node.appendChild(document.createTextNode(text.slice(at)));return node}

// ---------- 歷期週報搜尋 ----------
var iq=$('#iq');
if(iq&&DATA){
  function irun(){var w=norm(iq.value).split(/\s+/).filter(Boolean),out=$('#ihits');out.textContent='';if(!w.length){$('#in').textContent='';return}
    var hits=DATA.filter(function(r){var s=norm(r.t+' '+r.d);return w.every(function(x){return s.indexOf(x)>=0})});
    $('#in').textContent='找到 '+hits.length+' 筆'+(hits.length>300?'（只列前 300）':'');
    hits.slice(0,300).forEach(function(r){var li=document.createElement('li');
      li.appendChild(markWords(el('a',null,{href:r.key?'/model?k='+encodeURIComponent(r.key):'/issue/'+r.d}),r.d+' '+r.k+'：'+r.n,w));
      li.appendChild(document.createTextNode(' '));li.appendChild(el('a','（那一期）',{href:'/issue/'+r.d,'class':'muted'}));
      if(r.s)li.appendChild(markWords(el('div',null,{'class':'muted'}),r.s,w));out.appendChild(li)})}
  iq.addEventListener('input',irun);irun();
}

// ---------- 193 單期週報：來源權重排序（只存這台裝置） ----------
(function(){var box=$('#srcw');if(!box)return;var WK='di-src-weights';
  function wGet(){try{var v=JSON.parse(localStorage.getItem(WK)||'{}');return v&&typeof v==='object'&&!Array.isArray(v)?srcClean(v):{}}catch(e){return {}}}
  var nodes=$$('[data-sec][data-srcw]'),groups={},order=[];
  nodes.forEach(function(n){var g=n.getAttribute('data-sec');if(!groups[g]){groups[g]=[];order.push(g)}groups[g].push(n)});
  function apply(){var w=wGet(),top=srcTop(w),on=Object.keys(w).length>0;
    order.forEach(function(g){var list=groups[g],par=list[0].parentNode,anchor=list[0].previousSibling;
      // 先照原順序（data-i）排回去，再依權重排：清除權重時就回到原本順序
      var items=list.map(function(n){return {s:n.getAttribute('data-srcw'),i:+n.getAttribute('data-i'),n:n}}).sort(function(a,b){return a.i-b.i});
      var sorted=srcOrder(items,w),cur=anchor;
      sorted.forEach(function(x){par.insertBefore(x.n,cur?cur.nextSibling:par.firstChild);cur=x.n});
      groups[g]=sorted.map(function(x){return x.n})});
    $$('.srcwtag').forEach(function(t){t.remove()});
    if(!on)return;
    nodes.forEach(function(n){var s=n.getAttribute('data-srcw');if(!Object.prototype.hasOwnProperty.call(w,s))return;
      var t=el('span','來源權重 '+w[s]+(top!==null&&w[s]===top?'・建議優先看':''),{'class':'tag srcwtag'});
      var at=n.tagName==='TR'?n.lastElementChild:n.querySelector('b');if(at)at.appendChild(t)})}
  var srcs=[];nodes.forEach(function(n){var s=n.getAttribute('data-srcw');if(s&&srcs.indexOf(s)<0)srcs.push(s)});
  var list=$('#srcwlist'),w0=wGet();
  if(!srcs.length)list.appendChild(el('p','這一期沒有標出處名稱的項目。',{'class':'muted'}));
  srcs.forEach(function(s){var lb=el('label');lb.appendChild(document.createTextNode(s+' '));
    var inp=el('input',null,{type:'number',step:'1','class':'srcwin','data-s':s,'aria-label':s+' 的權重',style:'width:5em'});
    if(Object.prototype.hasOwnProperty.call(w0,s))inp.value=w0[s];lb.appendChild(inp);list.appendChild(lb);list.appendChild(document.createTextNode(' '))});
  $('#srcwsave').addEventListener('click',function(){var w=wGet();$$('input.srcwin',list).forEach(function(i){var s=i.getAttribute('data-s'),v=parseFloat(i.value);
      if(i.value.trim()===''||!isFinite(v))delete w[s];else w[s]=v});
    try{if(Object.keys(w).length)localStorage.setItem(WK,JSON.stringify(w));else localStorage.removeItem(WK)}catch(e){}apply();toast('已套用來源權重')});
  $('#srcwclear').addEventListener('click',function(){try{localStorage.removeItem(WK)}catch(e){}$$('input.srcwin',list).forEach(function(i){i.value=''});apply();toast('已清除來源權重，回到原本順序')});
  if(Object.keys(w0).length)apply()})();

// ---------- 復原提示 ----------
// 動作做完，下面出現「已…　復原」；30 分鐘內、網站沒重開都可以復原。要重新整理的動作，提示跨頁留著。
var toastEl=$('#toast'),toastTimer=null;
function toast(msg,undoId){if(!toastEl)return;toastEl.textContent='';toastEl.appendChild(el('span',msg));
  if(undoId){var b=el('button','復原',{type:'button'});b.addEventListener('click',function(){b.disabled=true;
    post('/api/undo',{id:undoId}).then(function(j){sessionStorage.setItem('di-toast',JSON.stringify({m:j.message||j.error}));location.reload()})
      .catch(function(){b.disabled=false;toast('連不到 NAS，沒有復原',undoId)})});toastEl.appendChild(b)}
  toastEl.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(function(){toastEl.hidden=true},undoId?12000:5000)}
function toastLater(msg,undoId){sessionStorage.setItem('di-toast',JSON.stringify({m:msg,u:undoId||''}))}
try{var tl=JSON.parse(sessionStorage.getItem('di-toast')||'null');sessionStorage.removeItem('di-toast');if(tl)toast(tl.m,tl.u)}catch(e){}

// ---------- 已看 ----------
$$('button.seen').forEach(function(b){b.addEventListener('click',function(){var li=b.closest('[data-seen]');
  post('/api/seen',{keys:[li.getAttribute('data-seen')]}).then(function(j){if(j.ok){li.remove();toast('已標為看過',j.undo)}})})});
var all=$('#seeall');if(all)all.addEventListener('click',function(){
  post('/api/seen',{all:true}).then(function(j){toastLater('已把 '+j.marked+' 項標為看過',j.undo);location.reload()})});

// ---------- 關注機型 ----------
$$('button.watch').forEach(function(b){b.addEventListener('click',function(){var on=b.getAttribute('aria-pressed')!=='true';b.disabled=true;
  post('/api/watch',{key:b.getAttribute('data-k'),on:on}).then(function(j){b.disabled=false;if(!j.ok){toast(j.error||'沒有存');return}
    b.setAttribute('aria-pressed',on?'true':'false');b.textContent=on?'取消關注':'關注';toast(on?'已關注，有變動會在首頁出現':'已取消關注',j.undo)})
    .catch(function(){b.disabled=false;toast('連不到 NAS，沒有存')})})});

// ---------- I18 存下的條件 × 近 7 天新機（首頁關注清單的提醒，只在這台裝置比對，不寄信） ----------
// 規則照查找頁 run()：q 全文（含解析度叫法）、fb fm ft fcv ftc 完全相同、fs1 fs2 fhz frw fsdr fp1 fp2 數值範圍、fc 可信度、fd1 fd2 第一次看到、fman。
// 只影響排序的 s、d 和其他不認得的參數忽略。
function savedMatch(r,qs,RM){var p=new URLSearchParams(qs||'');
  function n(k){var v=parseFloat(p.get(k));return isNaN(v)?null:v}
  var words=RM.n(p.get('q')||p.get('fq')||'').split(/\s+/).filter(Boolean),b=p.get('fb'),m=p.get('fm'),t=p.get('ft'),cv=p.get('fcv'),tc=p.get('ftc'),c=p.get('fc'),d1=p.get('fd1'),d2=p.get('fd2');
  var s1=n('fs1'),s2=n('fs2'),hz=n('fhz'),rw=n('frw'),sdr=n('fsdr'),p1=n('fp1'),p2=n('fp2');
  if(b&&r.b!==b)return false;if(m&&r.mk!==m)return false;if(t&&r.t!==t)return false;
  if(s1!=null&&!(r.sz>=s1))return false;if(s2!=null&&!(r.sz<=s2))return false;
  if(hz!=null&&!(r.hz>=hz))return false;if(rw!=null&&!(r.rw>=rw))return false;if(sdr!=null&&!(r.sdr>=sdr))return false;
  if(p1!=null&&!(r.usd>=p1))return false;if(p2!=null&&!(r.usd<=p2))return false;if(cv&&r.cv!==cv)return false;
  if(tc&&r.tc!==tc)return false;if(c&&c.indexOf(r.c)<0)return false;if(d1&&r.fs<d1)return false;if(d2&&r.fs>d2)return false;
  if(p.get('fman')&&!r.manual)return false;
  if(words.length){var x=RM.n(r.x+' '+r.r+' '+(r.sz||'')+' '+(r.hz?r.hz+'hz':''));for(var i=0;i<words.length;i++)if(!RM.hit(x,words[i]))return false}
  return true}
(function(){var nm=$('#newmodels'),box=$('#watch-alerts');if(!nm||!box)return;
  var rows=[],sv=[];try{rows=JSON.parse(nm.textContent)||[]}catch(e){}
  try{sv=JSON.parse(localStorage.getItem('di-saved')||'[]');sv=Array.isArray(sv)?sv.filter(function(s){return s&&typeof s.n==='string'&&typeof s.q==='string'&&s.q.charAt(0)==='?'}).slice(0,30):[]}catch(e){sv=[]}
  if(!rows.length||!sv.length)return;
  var RM=resMatcher(JSON.parse(($('#reswords')||{}).textContent||'[]')),hits=[];
  sv.forEach(function(s){var m=rows.filter(function(r){return savedMatch(r,s.q,RM)});if(m.length)hits.push({s:s,m:m})});
  if(!hits.length)return;
  box.appendChild(el('b','符合你存下條件的新機型（近 7 天）'));var ul=el('ul',null,{'class':'list'});
  hits.forEach(function(h){var li=el('li');li.appendChild(el('span','提醒',{'class':'tag new'}));li.appendChild(el('a','「'+h.s.n+'」',{href:'/search'+h.s.q}));
    li.appendChild(document.createTextNode(' '+h.m.length+' 款：'));
    h.m.slice(0,5).forEach(function(r,i){if(i)li.appendChild(document.createTextNode('、'));li.appendChild(el('a',(r.b?r.b+' ':'')+(r.m||''),{href:'/model?k='+encodeURIComponent(r.k)}))});
    if(h.m.length>5)li.appendChild(document.createTextNode('…'));ul.appendChild(li)});
  box.appendChild(ul);box.hidden=false})();

// ---------- 更正 ----------
var fx=$('#fixform');
if(fx){var act='nas';$$('button[type=submit]',fx).forEach(function(b){b.addEventListener('click',function(){act=b.value})});
  fx.addEventListener('submit',function(ev){ev.preventDefault();var msg=$('#fixmsg'),vals={},n=0;
    $$('.grid input',fx).forEach(function(i){if(i.value.trim()){vals[i.name]=i.value.trim();n++}});
    var ex=fx.querySelector('[name=exclude]').checked;
    if(!n&&!ex){msg.textContent='還沒填要改的欄位';return}
    if(act==='push'&&!confirm('周報 repo 是公開的，這筆更正的數值和來源說明任何人都看得到。確定送到 GitHub？'))return;
    msg.textContent='儲存中…';
    post('/api/correct',{key:fx.getAttribute('data-key'),values:vals,exclude:ex,note:fx.querySelector('[name=note]').value,push:act==='push'})
      .then(function(j){msg.textContent=j.ok?j.message+'。重新整理就會看到新數值。':('沒有存：'+j.error);if(j.ok){$$('.grid input',fx).forEach(function(i){i.value=''});if(j.undo)toast('更正已存在 NAS',j.undo)}})
      .catch(function(){msg.textContent='連不到 NAS，沒有存'})})}
// DI-110（12-29）：更正表單「先預覽影響」：用填的第一格到更正頁試算（只在複本，不存）；不用再抄機型 key
var fxp=$('#fixpreview');
if(fx&&fxp)fxp.addEventListener('click',function(){var msg=$('#fixmsg'),hit=null,n=0;
  $$('.grid input',fx).forEach(function(i){if(i.value.trim()&&i.name!=='source_url'){n++;if(!hit)hit=i}});
  if(!hit){msg.textContent='先填一個要改的欄位，再按預覽';return}
  if(n>1)toastLater('預覽一次看一個欄位，這次看「'+((hit.closest('label')||{}).textContent||hit.name).trim()+'」');
  location.href='/corrections?pk='+encodeURIComponent(fx.getAttribute('data-key'))+'&pf='+encodeURIComponent(hit.name)+'&pv='+encodeURIComponent(hit.value.trim())+'#preview'});
$$('button.push').forEach(function(b){b.addEventListener('click',function(){
  if(!confirm('周報 repo 是公開的，這筆更正的數值和來源說明任何人都看得到。確定送到 GitHub？'))return;
  var tr=b.closest('tr');b.disabled=true;post('/api/push',{csv:tr.getAttribute('data-csv')}).then(function(j){$('#cmsg').textContent=j.ok?j.message:j.error;if(j.ok)location.reload();else b.disabled=false})})});
$$('button.withdraw').forEach(function(b){b.addEventListener('click',function(){
  var tr=b.closest('tr');post('/api/withdraw',{csv:tr.getAttribute('data-csv')}).then(function(j){toastLater('已撤回這筆更正',j.undo);location.reload()})})});
// 1.22.0：更正頁改欄位時，新值建議與單位提示跟著換（不用重新整理）；仍可自由輸入
(function(){function bind(sel,inp){if(!sel||!inp)return;
  function apply(){var f=sel.value;if(f)inp.setAttribute('list','dl-val-'+f);
    var opt=sel.options[sel.selectedIndex],ph=opt&&opt.getAttribute('data-ph');
    if(ph)inp.setAttribute('placeholder',ph);else inp.removeAttribute('placeholder')}
  sel.addEventListener('change',apply);apply()}
  bind(document.getElementById('pf'),document.getElementById('pv'));
  bind(document.getElementById('bf'),document.getElementById('bv'));
  var pf=document.getElementById('pf'),mapEl=document.getElementById('pv-curmap'),curEl=document.getElementById('pv-cur-val');
  if(pf&&mapEl&&curEl){var cur;try{cur=JSON.parse(mapEl.textContent)}catch(e){cur=null}
    if(cur)pf.addEventListener('change',function(){var v=cur[pf.value];curEl.textContent=(v==null||v==='')?'（空白）':String(v)})}})();

// ---------- 圖表下載 SVG（140、178） ----------
// 頁面的顏色寫在 app.css，單獨的 SVG 檔看不到，所以把算好的顏色、字型寫成 SVG 屬性（不用 style 屬性）再存檔；底色用頁面底色
var SVG_PROPS=['fill','fill-opacity','stroke','stroke-width','stroke-opacity','opacity','font-size','font-family','font-weight'];
function svgText(svg){var c=svg.cloneNode(true),src=[svg].concat($$('*',svg)),dst=[c].concat($$('*',c));
  src.forEach(function(n,i){var cs=getComputedStyle(n);SVG_PROPS.forEach(function(p){var v=cs.getPropertyValue(p);if(v)dst[i].setAttribute(p,v)})});
  c.removeAttribute('class');c.setAttribute('xmlns','http://www.w3.org/2000/svg');
  var vb=(svg.getAttribute('viewBox')||'').split(/\s+/),bg=document.createElementNS('http://www.w3.org/2000/svg','rect');
  bg.setAttribute('width',vb[2]||svg.getAttribute('width')||'100%');bg.setAttribute('height',vb[3]||svg.getAttribute('height')||'100%');
  bg.setAttribute('fill',getComputedStyle(document.body).backgroundColor||'#fff');c.insertBefore(bg,c.firstChild);
  return '<?xml version="1.0" encoding="UTF-8"?>\n'+new XMLSerializer().serializeToString(c)}
function svgName(n){var d=new Date();function z(x){return (x<10?'0':'')+x}
  return 'display-intel-'+String(n||'chart').replace(/[^a-z0-9-]/gi,'')+'-'+d.getFullYear()+z(d.getMonth()+1)+z(d.getDate())+'.svg'}
$$('button.svgdl').forEach(function(b){b.addEventListener('click',function(){var svg=document.getElementById(b.getAttribute('data-for'));
  if(!svg){toast('找不到這張圖');return}
  var url=URL.createObjectURL(new Blob([svgText(svg)],{type:'image/svg+xml'})),a=el('a',null,{href:url,download:svgName(b.getAttribute('data-name'))});
  document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(url)},10000);toast('已下載 SVG，可以直接拉進簡報')})});

// ---------- 字級與密度（I79）----------
// 只記在這台裝置（localStorage di-ui）；字級 s／m／l，密度 n（標準）／d（緊湊）
var UI_FS={s:'小',m:'標準',l:'大'},UI_DN={n:'標準',d:'緊湊'};
function uiGet(){try{var v=JSON.parse(localStorage.getItem('di-ui')||'{}');return {fs:UI_FS.hasOwnProperty(v.fs)?v.fs:'m',dn:UI_DN.hasOwnProperty(v.dn)?v.dn:'n'}}catch(e){return {fs:'m',dn:'n'}}}
function uiClasses(o){var c=[];if(o.fs==='s')c.push('fs-s');if(o.fs==='l')c.push('fs-l');if(o.dn==='d')c.push('dense');return c}
function uiApply(){var o=uiGet(),r=document.documentElement;['fs-s','fs-l','dense'].forEach(function(c){r.classList.remove(c)});
  uiClasses(o).forEach(function(c){r.classList.add(c)});
  $$('button.uiset').forEach(function(b){var k=b.getAttribute('data-k'),v=b.getAttribute('data-v');b.setAttribute('aria-pressed',o[k]===v?'true':'false')})}
document.addEventListener('click',function(e){var b=e.target.closest&&e.target.closest('button.uiset');if(!b)return;
  var o=uiGet(),k=b.getAttribute('data-k'),v=b.getAttribute('data-v');if(k!=='fs'&&k!=='dn')return;o[k]=v;
  try{if(o.fs==='m'&&o.dn==='n')localStorage.removeItem('di-ui');else localStorage.setItem('di-ui',JSON.stringify(o))}catch(x){}
  uiApply();toast(k==='fs'?'字級：'+UI_FS[v]:'密度：'+UI_DN[v])});
uiApply();

// ---------- 表格複製成 Excel 格式（I70）----------
// 每張資料表上面一個「複製表格」：複製成 Tab 分隔文字，直接貼到 Excel／Google 試算表就是一格一格；
// 欄位自選藏起來的欄、篩選藏起來的列不複製；按鈕文字（加入比較…）不算內容；= + - @ 開頭的前面加 ' 避免被當公式
function tsvCell(v){v=String(v==null?'':v).replace(/[\t\r\n]+/g,' ').replace(/\s{2,}/g,' ').trim();return /^[=+\-@]/.test(v)?"'"+v:v}
function tsvJoin(rows){return rows.map(function(r){return r.map(tsvCell).join('\t')}).join('\r\n')}
function tableRows(t){var out=[];$$('tr',t).forEach(function(tr){if(tr.hidden||tr.offsetParent===null&&tr.getClientRects&&!tr.getClientRects().length)return;
  var r=[];Array.prototype.forEach.call(tr.children,function(td){if(td.classList.contains('colhide'))return;var c=td.cloneNode(true);
    $$('button,script,.sr-only',c).forEach(function(x){x.remove()});r.push(c.textContent)});
  if(r.some(function(x){return String(x).trim()}))out.push(r)});return out}
function copyText(text){if(navigator.clipboard&&navigator.clipboard.writeText)return navigator.clipboard.writeText(text);
  return new Promise(function(ok,bad){var ta=el('textarea',null,{readonly:'','aria-hidden':'true','class':'offscreen'});ta.value=text;document.body.appendChild(ta);ta.select();
    var done=false;try{done=document.execCommand('copy')}catch(e){}ta.remove();done?ok():bad()})}
$$('main table.data').forEach(function(t,i){if($$('tr',t).length<2)return;var host=t.parentNode&&t.parentNode.classList&&t.parentNode.classList.contains('scroll')?t.parentNode:t;
  var bar=el('div',null,{'class':'tcopy'}),b=el('button','複製表格',{type:'button','class':'small','aria-label':'複製這張表（貼到 Excel）'});
  b.addEventListener('click',function(){var rows=tableRows(t);if(rows.length<2){toast('這張表沒有可以複製的列');return}
    copyText(tsvJoin(rows)).then(function(){toast('已複製 '+(rows.length-1)+' 列，可以直接貼到 Excel')},function(){toast('瀏覽器不讓複製，改用匯出或選取後 Ctrl+C')})});
  bar.appendChild(b);host.parentNode.insertBefore(bar,host)});

// ---------- 回上一頁保留捲動位置（I83）----------
// 離開頁面時記下捲到哪（sessionStorage，只在這個分頁、最多 30 頁）；按上一頁回來時捲回去。查找表是 JS 畫的，瀏覽器自己不一定捲得回來
var SCROLL_MAX=30;
function scrollPut(map,key,y){var m={};Object.keys(map||{}).forEach(function(k){if(k!==key)m[k]=map[k]});
  if(y>0)m[key]={y:Math.round(y),t:Date.now()};var ks=Object.keys(m).map(function(k,i){return [k,i]}).sort(function(a,b){return m[b[0]].t-m[a[0]].t||b[1]-a[1]});
  ks.slice(SCROLL_MAX).forEach(function(x){delete m[x[0]]});return m}
function scrollMap(){try{var v=JSON.parse(sessionStorage.getItem('di-scroll')||'{}');return v&&typeof v==='object'&&!Array.isArray(v)?v:{}}catch(e){return {}}}
function scrollKey(){return location.pathname+location.search}
window.addEventListener('pagehide',function(){try{sessionStorage.setItem('di-scroll',JSON.stringify(scrollPut(scrollMap(),scrollKey(),window.scrollY||0)))}catch(e){}});
(function(){var nav=performance.getEntriesByType&&performance.getEntriesByType('navigation')[0];if(!nav||nav.type!=='back_forward'||location.hash)return;
  var s=scrollMap()[scrollKey()];if(!s||!(s.y>0))return;if('scrollRestoration' in history)history.scrollRestoration='manual';
  var go=function(){if((window.scrollY||0)<5)window.scrollTo(0,s.y)};go();window.addEventListener('load',go)})();

// ---------- 立即更新 ----------
// DI-114（12-29）：立即更新的結果講清楚。message 一行；note（要在 NAS 重 build、已退回上一版、這台沒開同步）另起一行警告樣式；
// 失敗用錯誤樣式。有新程式時每 3 秒看 /version.json（最多 2 分鐘），換了就自動重新整理並說換到哪一版。更新流程本身不變。
var up=$('#update');
function upWait(before,m){var t0=Date.now();m.className='muted';m.textContent='有新程式，等網頁重開…';
  (function tick(){if(Date.now()-t0>120000){m.className='warn';m.textContent='網頁 2 分鐘內沒有重開，看下面「上次同步」或到 NAS 看容器狀態';up.disabled=false;return}
    fetch('/version.json',{credentials:'same-origin',cache:'no-store'}).then(function(r){return r.json()}).then(function(v){
      if(v&&v.commit&&before&&v.commit.indexOf(before)!==0&&before.indexOf(v.commit)!==0){toastLater('已更新到網頁版 '+v.version+'（'+v.commit+'）');location.reload()}
      else setTimeout(tick,3000)}).catch(function(){setTimeout(tick,3000)})})()}
if(up)up.addEventListener('click',function(){var m=$('#umsg'),nt=$('#unote');up.disabled=true;m.className='muted';m.textContent='更新中，最多幾分鐘…';if(nt)nt.hidden=true;
  post('/api/update',{}).then(function(j){m.className=j.ok?'muted':'err';m.textContent=j.message||j.error||'';
    if(nt&&j.note){nt.textContent=j.note;nt.hidden=false}
    if(j.ok&&j.code_changed)upWait(j.before||up.getAttribute('data-commit')||'',m);else up.disabled=false})
    .catch(function(){upWait(up.getAttribute('data-commit')||'',m)})});
// DI-113（12-29）：我的設定。每一項可勾「只用在這台裝置」；匯出成 JSON、匯入前可復原（伺服器留一份原本的值）
var pb=$('#prefsbox');
if(pb&&DIPREFS){var lo=DIPREFS.localOnly(),srvp=DIPREFS.server();
  Object.keys(DIPREFS.keys).forEach(function(k){var row=el('div',null,{'class':'row prefrow'}),lb=el('label'),cb=el('input',null,{type:'checkbox','data-k':k});
    cb.checked=lo.indexOf(k)>=0;lb.appendChild(cb);lb.appendChild(document.createTextNode(' 只用在這台裝置'));
    var has=localStorage.getItem(k)!=null,s=srvp[k];
    row.appendChild(el('b',DIPREFS.keys[k]));row.appendChild(el('span',has?'有自訂':'用預設',{'class':'muted'}));
    if(s&&s.at)row.appendChild(el('span','NAS 上次更新 '+String(s.at).slice(0,16).replace('T',' ')+'（UTC）',{'class':'muted small-note'}));
    row.appendChild(lb);
    cb.addEventListener('change',function(){DIPREFS.setLocalOnly(k,cb.checked);
      toast(cb.checked?'「'+DIPREFS.keys[k]+'」之後只用在這台裝置，不跟 NAS 同步':'「'+DIPREFS.keys[k]+'」改回跟 NAS 同步，重新整理後套用 NAS 上的版本')});
    pb.appendChild(row)});
  var pi=$('#prefsimport');if(pi)pi.addEventListener('change',function(){var f=pi.files&&pi.files[0];if(!f)return;
    var rd=new FileReader();rd.onload=function(){var j;try{j=JSON.parse(rd.result)}catch(e){toast('這個檔案不是設定檔（JSON）');pi.value='';return}
      var p=(j&&j.prefs)||j,n=Object.keys(p||{}).filter(function(k){return DIPREFS.keys.hasOwnProperty(k)}).length;
      if(!n){toast('檔案裡沒有認得的設定');pi.value='';return}
      if(!window.confirm('匯入 '+n+' 項設定，會換掉 NAS 上的這幾項（匯入後 30 分鐘內可以按「復原」）。要匯入嗎？')){pi.value='';return}
      post('/api/prefs',{op:'import',prefs:p}).then(function(r){pi.value='';if(!r.ok){toast(r.error||'匯入失敗');return}
        DIPREFS.adopt(r.prefs);toastLater('已匯入 '+r.n+' 項設定',r.undo);location.reload()}).catch(function(){pi.value='';toast('連不到 NAS，沒有匯入')})};
    rd.readAsText(f)})}
})();

// ---------- 列印／存成 PDF（32）：用瀏覽器自己的列印，app.css 的 @media print 只留內容；列印前把名詞解釋全部展開
(function(){var opened=[];
  window.addEventListener('beforeprint',function(){opened=[];Array.prototype.forEach.call(document.querySelectorAll('details.term:not([open]),details.termsbox:not([open])'),function(d){d.setAttribute('open','');opened.push(d)})});
  window.addEventListener('afterprint',function(){opened.forEach(function(d){d.removeAttribute('open')});opened=[]});
  Array.prototype.forEach.call(document.querySelectorAll('button.printbtn'),function(b){b.addEventListener('click',function(){window.print()})});
})();

// 市場訊號：條件改了就送出；存下的條件只記在這台裝置
(function(){var f=document.getElementById('sigform');if(!f)return;
  Array.prototype.forEach.call(f.querySelectorAll('select'),function(s){s.addEventListener('change',function(){f.submit()})});
  var K='di-sig-saved';
  function get(){try{var v=JSON.parse(localStorage.getItem(K)||'[]');return Array.isArray(v)?v.filter(function(s){return s&&typeof s.n==='string'&&typeof s.q==='string'&&s.q.charAt(0)==='?'}).slice(0,30):[]}catch(e){return []}}
  function set(v){try{localStorage.setItem(K,JSON.stringify(v.slice(0,30)))}catch(e){}show()}
  function show(){var box=document.getElementById('sigsaved'),v=get();box.textContent='';box.hidden=!v.length;if(!v.length)return;
    var lab=document.createElement('span');lab.className='muted';lab.textContent='存下的條件：';box.appendChild(lab);
    v.forEach(function(s,i){var a=document.createElement('a');a.href='/signals'+s.q;a.textContent=s.n;box.appendChild(a);
      var x=document.createElement('button');x.type='button';x.className='small';x.textContent='×';x.setAttribute('aria-label','刪除 '+s.n);
      x.addEventListener('click',function(){var w=get();w.splice(i,1);set(w)});box.appendChild(x)})}
  document.getElementById('sigsave').addEventListener('click',function(){var q=location.search;if(!q){window.alert('先選條件再存');return}
    var n=window.prompt('這組條件叫什麼？','我的訊號');if(!n)return;n=n.trim().slice(0,30);if(!n)return;
    var v=get().filter(function(s){return s.n!==n});v.unshift({n:n,q:q});set(v)});
  show()})();

// Wave 7A：筆記、收藏與報告狀態（36 機型筆記與標籤、I63 料號／技術筆記、37 文章與訊號收藏、I66 已寫進報告、142 只給自己的備註）。
// 全部只存 NAS 的 notes.json，只給自己看。手機：右下「筆記」打開下方抽屜；桌機：右側面板。畫面一律用 DOM 組，不用 HTML 字串。
(function(){
  var $=DI.$,$$=DI.$$;
  function h(tag,attrs,kids){var e=document.createElement(tag);Object.keys(attrs||{}).forEach(function(k){var v=attrs[k];if(v==null||v===false)return;
      if(k==='text')e.textContent=v;else if(k==='cls')e.className=v;else e.setAttribute(k,v===true?'':v)});
    (kids||[]).forEach(function(c){if(c!=null)e.appendChild(typeof c==='string'?document.createTextNode(c):c)});return e}
  function empty(el){while(el.firstChild)el.removeChild(el.firstChild)}
  function asJson(r){var p=r.json();return p}
  function post(body){return fetch('/api/notes',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-DI':'1'},body:JSON.stringify(body||{})})
    .then(asJson).catch(function(){return {ok:false,error:'連不到網站，沒存成功'}})}
  function fmt(iso){var d=new Date(iso);if(isNaN(d))return '';try{return d.toLocaleString('sv-SE',{timeZone:'Asia/Taipei',hour12:false}).slice(0,16)}catch(e){return String(iso).slice(0,16).replace('T',' ')}}
  function okLink(u){return /^(https?:\/\/|\/(?!\/))/i.test(String(u||''))}
  // 機型頁的筆記格（機型、料號、技術各一格）
  $$('.note-box').forEach(function(b){
    var t={type:b.dataset.type,val:b.dataset.val,label:b.dataset.label},msg=$('.note-msg',b);
    function send(op,extra){return post(Object.assign({},t,{op:op},extra||{})).then(function(j){msg.textContent=j.ok?'已存（只在 NAS）':(j.error||'沒存成功');return j})}
    function cmts(e){var ul=$('.note-cl',b);empty(ul);((e&&e.cmts)||[]).forEach(function(c,i){
      ul.appendChild(h('li',{},[h('span',{cls:'muted',text:fmt(c.at)}),' '+c.text+' ',h('button',{type:'button',cls:'small note-cdel','data-i':String(i),'aria-label':'刪除這則備註',text:'刪除'})]))})}
    var f=$('.note-form',b);f.addEventListener('submit',function(ev){ev.preventDefault();send('save',{note:f.note.value,tags:f.tags.value}).then(function(j){if(j.ok&&j.entry)f.tags.value=(j.entry.tags||[]).join(', ')})});
    var bm=$('.note-flag[data-flag="bm"]',b);bm.addEventListener('click',function(){var on=bm.getAttribute('aria-pressed')!=='true';
      send('flag',{flag:'bm',on:on}).then(function(j){if(j.ok){bm.setAttribute('aria-pressed',on?'true':'false');bm.textContent=on?'★ 已收藏':'☆ 收藏'}})});
    var ck=$('.note-flag-ck',b);ck.addEventListener('change',function(){send('flag',{flag:'report',on:ck.checked}).then(function(j){if(!j.ok)ck.checked=!ck.checked})});
    var cf=$('.note-cmt',b);cf.addEventListener('submit',function(ev){ev.preventDefault();var v=cf.text.value.trim();if(!v)return;send('comment',{text:v}).then(function(j){if(j.ok){cf.text.value='';cmts(j.entry)}})});
    $('.note-cl',b).addEventListener('click',function(ev){var x=ev.target.closest('.note-cdel');if(!x)return;send('cdel',{i:+x.dataset.i}).then(function(j){if(j.ok)cmts(j.entry)})});
  });
  // 機型頁「歷次變更」與建立紀錄的文章：收藏文章
  $$('button.bm-art').forEach(function(bt){bt.addEventListener('click',function(){var on=bt.getAttribute('aria-pressed')!=='true';
    post({type:'art',val:bt.dataset.val,label:bt.dataset.label,op:'flag',flag:'bm',on:on}).then(function(j){if(j.ok){bt.setAttribute('aria-pressed',on?'true':'false');bt.textContent=on?'★ 已收藏文章':'☆ 收藏文章'}})})});
  // 全站「筆記」抽屜：清單、篩選、收藏這一頁
  if(!document.body||$('input[type=password]')||!$('main'))return;
  var fab=h('button',{type:'button',cls:'notes-fab','aria-expanded':'false','aria-controls':'notes-drawer',text:'筆記'});
  var sType=h('select',{cls:'nd-type','aria-label':'類型'}),sTag=h('select',{cls:'nd-tag','aria-label':'標籤'}),sFlag=h('select',{cls:'nd-flag','aria-label':'狀態'},
    [['','全部'],['bm','只看收藏'],['todo','收藏但還沒寫進報告'],['report','已寫進報告']].map(function(o){return h('option',{value:o[0],text:o[1]})}));
  var xBtn=h('button',{type:'button',cls:'small nd-x',text:'關閉'}),pBtn=h('button',{type:'button',cls:'small nd-bmpage',text:'☆ 收藏這一頁'}),pMsg=h('span',{cls:'muted small nd-pmsg',role:'status'});
  var stats=h('p',{cls:'muted nd-stats',role:'status'}),list=h('ul',{cls:'list nd-list'});
  var dr=h('aside',{id:'notes-drawer',cls:'notes-drawer','aria-label':'我的筆記與收藏'},[h('div',{cls:'nd-h'},[h('b',{text:'我的筆記與收藏'}),xBtn]),
    h('div',{cls:'row'},[pBtn,pMsg]),h('div',{cls:'row nd-f'},[sType,sTag,sFlag]),stats,list,
    h('p',{cls:'muted small',text:'只存在 NAS、只有你看得到。「收藏後寫進報告」是對答案：收藏的東西後來真的用到的比例。'})]);
  dr.hidden=true;document.body.appendChild(fab);document.body.appendChild(dr);
  var cur=[],sel={type:'',tag:'',flag:''};
  function opts(el,items,v,all){empty(el);el.appendChild(h('option',{value:'',text:all}));items.forEach(function(o){el.appendChild(h('option',{value:o[0],text:o[1],selected:o[0]===v}))})}
  function load(){fetch('/api/notes?type='+encodeURIComponent(sel.type)+'&tag='+encodeURIComponent(sel.tag)+'&flag='+encodeURIComponent(sel.flag),{credentials:'same-origin'})
    .then(asJson).then(render).catch(function(){stats.textContent='讀不到筆記'})}
  function item(e,i){var lk=okLink(e.link)?h('a',/^https?:/i.test(e.link)?{href:e.link,rel:'noopener noreferrer',target:'_blank',text:e.label}:{href:e.link,text:e.label}):document.createTextNode(e.label);
    var last=(e.cmts||[]).slice(-1)[0],kids=[h('span',{cls:'tag',text:e.type_label}),lk];
    (e.tags||[]).forEach(function(g){kids.push(' ',h('span',{cls:'tag',text:'#'+g}))});
    if(e.note)kids.push(h('div',{cls:'small',text:e.note.slice(0,160)}));
    if(e.cmp)kids.push(h('div',{cls:'small muted',text:'比較表備註：'+e.cmp.slice(0,160)}));
    if(last)kids.push(h('div',{cls:'muted small',text:'備註 '+fmt(last.at)+'：'+String(last.text).slice(0,120)}));
    kids.push(h('div',{cls:'row'},[h('button',{type:'button',cls:'small nd-bm','data-i':String(i),'aria-pressed':e.bm?'true':'false',text:e.bm?'★ 已收藏':'☆ 收藏'}),
      h('label',{cls:'note-rep'},[h('input',{type:'checkbox',cls:'nd-rep','data-i':String(i),checked:!!e.report}),' 已寫進報告']),h('span',{cls:'muted small',text:e.at_tw||''})]));
    return h('li',{cls:'nd-it'},kids)}
  function render(j){if(!j||!j.ok)return;cur=j.items||[];var s=j.stats||{};
    opts(sType,Object.keys(j.types||{}).map(function(k){return [k,j.types[k]]}),sel.type,'全部類型');
    opts(sTag,(j.tags||[]).map(function(t){return [t[0],'#'+t[0]+'（'+t[1]+'）']}),sel.tag,'全部標籤');
    stats.textContent='共 '+(s.n||0)+' 筆・收藏 '+(s.bm||0)+'・已寫進報告 '+(s.report||0)+(s.rate!=null?'・收藏後寫進報告 '+s.rate+'%':'');
    empty(list);if(!cur.length){list.appendChild(h('li',{cls:'muted',text:'還沒有符合的筆記或收藏'}));return}
    cur.forEach(function(e,i){list.appendChild(item(e,i))})}
  function setOpen(on){dr.hidden=!on;fab.setAttribute('aria-expanded',on?'true':'false');if(on){load();xBtn.focus()}else fab.focus()}
  fab.addEventListener('click',function(){setOpen(dr.hidden)});
  xBtn.addEventListener('click',function(){setOpen(false)});
  document.addEventListener('keydown',function(ev){if(ev.key==='Escape'&&!dr.hidden)setOpen(false)});
  [[sType,'type'],[sTag,'tag'],[sFlag,'flag']].forEach(function(p){p[0].addEventListener('change',function(){sel[p[1]]=p[0].value;load()})});
  pBtn.addEventListener('click',function(){var p=location.pathname+location.search;
    post({type:p.indexOf('/signals')===0?'sig':'page',val:p,label:(document.title||p).slice(0,150),op:'flag',flag:'bm',on:true}).then(function(j){pMsg.textContent=j.ok?'已收藏這一頁':(j.error||'沒收藏成功');if(j.ok)load()})});
  list.addEventListener('click',function(ev){var b=ev.target.closest('.nd-bm');if(!b)return;var e=cur[+b.dataset.i];if(!e)return;
    post({type:e.type,val:e.val,label:e.label,op:'flag',flag:'bm',on:!e.bm}).then(function(j){if(j.ok)load()})});
  list.addEventListener('change',function(ev){var c=ev.target.closest('.nd-rep');if(!c)return;var e=cur[+c.dataset.i];if(!e)return;
    post({type:e.type,val:e.val,label:e.label,op:'flag',flag:'report',on:c.checked}).then(function(j){if(!j.ok)c.checked=!c.checked;else load()})});
})();

// ---------- Wave 7B（I38／I39／I41）：我的儀表板、點圖表看機型清單 ----------
// 儀表板只存在這台裝置（localStorage di-dash＝圖的代號陣列，最多 12 張）；手機用 ↑ ↓ 調順序，桌機可拖曳（也保留 ↑ ↓ 給鍵盤）。
// 對答案掛勾（資料→猜→對答案）：di-dash-log 記每張圖被點來看機型的次數 c；點到 3 次以上又還沒加的圖，猜你常看、提示加入；
// 按「加入」算猜對 hit、按「不用」算猜錯 miss 並不再提這張（no）。只記在這台裝置，不改任何規則或權重。
var DASH7B={KEY:'di-dash',LOG:'di-dash-log',MAX:12,MIN_CLICKS:3,
  clean:function(a,known){var out=[];(Array.isArray(a)?a:[]).forEach(function(x){if(typeof x==='string'&&known.indexOf(x)>=0&&out.indexOf(x)<0&&out.length<DASH7B.MAX)out.push(x)});return out},
  move:function(a,id,d){var i=a.indexOf(id),j=i+d,b=a.slice();if(i<0||j<0||j>=a.length)return b;b.splice(i,1);b.splice(j,0,id);return b},
  dropBefore:function(a,id,before){var b=a.filter(function(x){return x!==id}),j=before?b.indexOf(before):-1;if(j<0)b.push(id);else b.splice(j,0,id);return b},
  logClean:function(v){var o={c:{},hit:0,miss:0,no:[]};if(!v||typeof v!=='object')return o;
    Object.keys(v.c||{}).forEach(function(k){var n=parseInt(v.c[k],10);if(/^[a-z0-9-]{1,20}$/.test(k)&&n>0)o.c[k]=Math.min(n,9999)});
    o.hit=Math.max(parseInt(v.hit,10)||0,0);o.miss=Math.max(parseInt(v.miss,10)||0,0);o.no=(Array.isArray(v.no)?v.no:[]).filter(function(x){return typeof x==='string'}).slice(0,20);return o},
  guess:function(log,dash,known){var best=null;Object.keys(log.c).forEach(function(k){
    if(known.indexOf(k)>=0&&dash.indexOf(k)<0&&log.no.indexOf(k)<0&&log.c[k]>=DASH7B.MIN_CLICKS&&(!best||log.c[k]>log.c[best]))best=k});return best}};
(function(){
  var $=DI.$,$$=DI.$$,el=DI.el,toast=DI.toast;  // DI-105：這區塊在大區塊外面，共用小工具要從 DI 拿
  function ld(k){try{return JSON.parse(localStorage.getItem(k)||'null')}catch(e){return null}}
  function sv(k,v){try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}}
  function clear(n){while(n.firstChild)n.removeChild(n.firstChild)}
  var log=DASH7B.logClean(ld(DASH7B.LOG));
  // I41：點圖上的組別或長條 → 打開對應的機型清單（儀表板裡複製出來的圖也適用）
  document.addEventListener('click',function(e){var a=e.target&&e.target.closest&&e.target.closest('a.drillink');if(!a)return;
    var d=document.getElementById(a.getAttribute('data-drill')||'');if(!d)return;e.preventDefault();d.open=true;
    var f=a.closest('figure[data-dash]'),id=f&&f.getAttribute('data-dash');if(id){log.c[id]=(log.c[id]||0)+1;sv(DASH7B.LOG,log)}
    d.scrollIntoView({block:'nearest'});var s=d.querySelector('summary');if(s)s.focus({preventScroll:true})});
  var box=document.getElementById('mydash');if(!box)return;
  var figs={};$$('figure.dashable[data-dash]').forEach(function(f){figs[f.getAttribute('data-dash')]=f});var known=Object.keys(figs);
  var dash=DASH7B.clean(ld(DASH7B.KEY),known),list=$('#mydash-list'),empty=$('#mydash-empty'),gbox=$('#mydash-guess'),drag=null;
  var wide=window.matchMedia?window.matchMedia('(min-width: 641px)'):{matches:true};
  function name(id){return figs[id].getAttribute('data-dash-name')||id}
  function btn(t,lab,fn,cls){var b=el('button',t,{type:'button','class':'small'+(cls?' '+cls:''),'aria-label':lab});b.addEventListener('click',fn);return b}
  function save(){sv(DASH7B.KEY,dash);draw()}
  function copyOf(id){var c=figs[id].cloneNode(true);c.classList.remove('dashable');c.classList.add('dashcopy');
    $$('.dashbar,.chartdl',c).forEach(function(x){x.parentNode.removeChild(x)});
    // 複製品不能和原圖同 id：圖與標題的 id 拿掉，機型清單改成 copy- 開頭，連過去的點也一起改
    $$('[id]',c).forEach(function(x){if(x.classList.contains('drill'))x.id='copy-'+x.id;else x.removeAttribute('id')});
    $$('a.drillink',c).forEach(function(a){var v='copy-'+a.getAttribute('data-drill');a.setAttribute('data-drill',v);a.setAttribute('href','#'+v)});
    $$('details.drill',c).forEach(function(d){d.open=false});return c}
  function item(id,i){var li=el('li',null,{'class':'dashitem','data-dash':id}),bar=el('div',null,{'class':'dashctl'});
    bar.appendChild(el('span','⋮⋮',{'class':'draghandle','aria-hidden':'true',title:'拖曳調整順序'}));
    bar.appendChild(el('b',name(id)));
    var up=btn('↑','把「'+name(id)+'」往上移',function(){dash=DASH7B.move(dash,id,-1);save();focusOn(id,'up')},'dashup'),
      dn=btn('↓','把「'+name(id)+'」往下移',function(){dash=DASH7B.move(dash,id,1);save();focusOn(id,'dn')},'dashdn');
    up.disabled=i===0;dn.disabled=i===dash.length-1;bar.appendChild(up);bar.appendChild(dn);
    bar.appendChild(btn('移除','從我的儀表板移除「'+name(id)+'」',function(){dash=dash.filter(function(x){return x!==id});save();toast('已從我的儀表板移除「'+name(id)+'」')},'dashrm'));
    li.appendChild(bar);li.appendChild(copyOf(id));
    if(wide.matches){li.setAttribute('draggable','true');
      li.addEventListener('dragstart',function(e){drag=id;li.classList.add('dragging');try{e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',id)}catch(x){}});
      li.addEventListener('dragend',function(){drag=null;li.classList.remove('dragging');$$('.dashitem.dropto',list).forEach(function(x){x.classList.remove('dropto')})});
      li.addEventListener('dragover',function(e){if(drag&&drag!==id){e.preventDefault();li.classList.add('dropto')}});
      li.addEventListener('dragleave',function(){li.classList.remove('dropto')});
      li.addEventListener('drop',function(e){e.preventDefault();if(drag&&drag!==id){dash=DASH7B.dropBefore(dash,drag,id);drag=null;save()}})}
    return li}
  function focusOn(id,which){var b=$('.dashitem[data-dash="'+id+'"] .dash'+which,list);if(!b||b.disabled)b=$('.dashitem[data-dash="'+id+'"] .dashrm',list);if(b)b.focus()}
  function guessBox(){clear(gbox);var g=DASH7B.guess(log,dash,known);gbox.hidden=!g;if(!g)return;
    gbox.appendChild(document.createTextNode('猜你常看「'+name(g)+'」（點來看機型 '+log.c[g]+' 次），要加到儀表板嗎？ '));
    gbox.appendChild(btn('加入','把「'+name(g)+'」加到我的儀表板',function(){log.hit++;sv(DASH7B.LOG,log);add(g)}));
    gbox.appendChild(btn('不用','不要再提「'+name(g)+'」',function(){log.miss++;log.no.push(g);sv(DASH7B.LOG,log);guessBox()}))}
  function draw(){clear(list);dash.forEach(function(id,i){list.appendChild(item(id,i))});empty.hidden=dash.length>0;
    $$('button.dashadd').forEach(function(b){var on=dash.indexOf(b.getAttribute('data-dash'))>=0;b.setAttribute('aria-pressed',on?'true':'false');b.textContent=on?'✓ 已在我的儀表板（按一下移除）':'＋ 加到我的儀表板'});
    guessBox()}
  function add(id){if(dash.indexOf(id)>=0)return;if(dash.length>=DASH7B.MAX){toast('我的儀表板最多 '+DASH7B.MAX+' 張圖');return}
    dash=dash.concat([id]);save();toast('已加到我的儀表板「'+name(id)+'」')}
  $$('button.dashadd').forEach(function(b){b.addEventListener('click',function(){var id=b.getAttribute('data-dash');
    if(dash.indexOf(id)>=0){dash=dash.filter(function(x){return x!==id});save();toast('已從我的儀表板移除「'+name(id)+'」')}else add(id)})});
  if(wide.addEventListener)wide.addEventListener('change',draw);
  draw()})();

// 發想室：存卡片、封存／還原、匯入（資料只送到這台 NAS）
// 回來的已經是 JSON（DI.post 已經 .json() 過），不要再 .json()
(function(){var f=document.getElementById('innoform');
  var post=DI.post;
  if(f)f.addEventListener('submit',function(e){e.preventDefault();var d={id:f.getAttribute('data-id')||''};
    Array.prototype.forEach.call(f.elements,function(x){if(x.name)d[x.name]=x.value});
    d.tags=(d.tags||'').split(/[,，、]/).map(function(s){return s.trim()}).filter(Boolean);
    post('/api/innovation/save',d).then(function(j){
      if(j.ok)location.href='/innovation#c-'+j.id;else window.alert(j.error||'沒有存成功')}).catch(function(){window.alert('沒有存成功，請再試一次')})});
  Array.prototype.forEach.call(document.querySelectorAll('button.innoarch'),function(b){b.addEventListener('click',function(){
    post('/api/innovation/archive',{id:b.getAttribute('data-id'),on:b.getAttribute('data-on')==='1'}).then(function(j){
      if(j.ok)location.reload();else window.alert(j.error||'沒有成功')}).catch(function(){window.alert('連不到 NAS，沒有成功')})})});
  var imp=document.getElementById('innoimport');
  if(imp)imp.addEventListener('change',function(){var file=imp.files&&imp.files[0];if(!file)return;
    if(file.size>2e6){window.alert('檔案太大（上限 2 MB）');return}
    file.text().then(function(t){var j;try{j=JSON.parse(t)}catch(e){window.alert('不是 JSON 檔');return}
      if(!window.confirm('匯入後同 id 的卡片會被覆蓋（匯入前會先備份），要繼續嗎？'))return;
      post('/api/innovation/import',{cards:j}).then(function(r){
        if(r.ok){window.alert('新增 '+r.added+'、覆蓋 '+r.replaced+'、略過 '+r.skipped);location.reload()}else window.alert(r.error||'匯入失敗')})
        .catch(function(){window.alert('連不到 NAS，沒有匯入')})})});
})();


// 面板填報：表單依 data-f（存放路徑）／data-t（型別）組成巢狀資料；手機分步；審核；預測快照；JSON 匯入預覽。資料只送到這台 NAS
// 沒填的：數字、日期、下拉送 null，文字送 ""（零腦補，伺服器也會再檢查）
(function(){
  var post=DI.post;
  function each(root,sel,fn){Array.prototype.forEach.call(root.querySelectorAll(sel),fn)}
  function setp(o,path,v){var ps=path.split('.'),c=o;for(var i=0;i<ps.length-1;i++){c=c[ps[i]]=c[ps[i]]||{}}c[ps[ps.length-1]]=v}
  function custom(root,path){var c=root.querySelector('input.custom[data-for="'+path+'"]');return c&&c.value.trim()}
  function val(root,el){var t=el.getAttribute('data-t'),path=el.getAttribute('data-f');
    if(t==='multi'){var a=[];each(el,'input[type=checkbox]',function(c){if(c.checked)a.push(c.value)});
      var cu=custom(root,path);if(cu)cu.split(/[,，、]/).forEach(function(s){s=s.trim();if(s&&a.indexOf(s)<0)a.push(s)});return a.length?a:null}
    var v=(el.value||'').trim();
    if(t==='select'){var cs=custom(root,path);return cs||v||null}
    if(t==='number'){if(v==='')return null;var n=Number(v);return isFinite(n)?n:v}
    if(t==='date')return v||null;
    return v}
  function collect(root){var d={};each(root,'[data-f]',function(el){var lab=el.closest('label.sw');
    if(lab&&lab.hidden){setp(d,el.getAttribute('data-f'),el.getAttribute('data-t')==='string'?'':null);return}
    setp(d,el.getAttribute('data-f'),val(root,el))});return d}
  function msg(t){window.alert(t)}
  var f=document.getElementById('subform');
  if(f){
    var sw=function(){each(f,'label.sw',function(l){var src=f.querySelector('[data-f="'+l.getAttribute('data-sw')+'"]');l.hidden=!src||src.value!==l.getAttribute('data-sweq')})};
    each(f,'select[data-f]',function(s){s.addEventListener('change',sw)});sw();
    var go=function(n){each(f,'section.step',function(s){s.classList.toggle('on',s.getAttribute('data-step')===n)});
      each(f,'.stepper li',function(li){li.classList.toggle('on',li.getAttribute('data-go')===n)});
      if(n==='4')summary();window.scrollTo(0,0)};
    each(f,'[data-go]',function(b){b.addEventListener('click',function(){go(b.getAttribute('data-go'))})});
    var summary=function(){var box=document.getElementById('subsum');box.textContent='';var ul=document.createElement('ul');
      each(f,'[data-f]',function(el){var lab=el.closest('label');if(lab&&lab.hidden)return;var v=val(f,el);
        if(v===null||v===''||(v&&v.length===0))return;var li=document.createElement('li');
        li.textContent=(lab?lab.firstChild.textContent.trim():el.getAttribute('data-f'))+'：'+(Array.isArray(v)?v.join('、'):v);ul.appendChild(li)});
      each(f,'#extra .kv',function(p){var k=p.querySelector('.k').value.trim();if(!k)return;var li=document.createElement('li');li.textContent='自訂 '+k+'：'+p.querySelector('.v').value;ul.appendChild(li)});
      box.appendChild(ul.childNodes.length?ul:document.createTextNode('還沒有填任何欄位。'))};
    var ex=document.getElementById('extra'),add=document.getElementById('kvadd');
    var bindDel=function(p){p.querySelector('.kvdel').addEventListener('click',function(){p.remove()})};
    if(ex){each(ex,'.kv',bindDel);add.addEventListener('click',function(){if(ex.children.length>=Number(ex.getAttribute('data-max')||30)){msg('自訂欄位最多 '+ex.getAttribute('data-max')+' 組');return}
      var p=document.createElement('p');p.className='kv';
      [['k',64,'key'],['v',1000,'value']].forEach(function(a){var i=document.createElement('input');i.className=a[0];i.maxLength=a[1];i.setAttribute('aria-label',a[2]);p.appendChild(i)});
      var del=document.createElement('button');del.type='button';del.className='small kvdel';del.textContent='刪掉';p.appendChild(del);ex.appendChild(p);bindDel(p)})}
    f.addEventListener('submit',function(e){e.preventDefault();var d=collect(f);d.record_id=f.getAttribute('data-id')||'';
      if(ex){d.extra_attributes={};each(ex,'.kv',function(p){var k=p.querySelector('.k').value.trim(),v=p.querySelector('.v').value.trim();if(k)d.extra_attributes[k]=v===''?null:v})}
      var er=document.getElementById('suberr');
      post('/api/submit/save',d).then(function(j){if(j.ok){location.href='/submit?view=pending';return}
        er.hidden=false;er.textContent=j.error||'沒有存成功';go('4')}).catch(function(){msg('連不到 NAS，沒有存')})})}
  each(document,'button.subrev',function(b){b.addEventListener('click',function(){
    post('/api/submit/review',{id:b.getAttribute('data-id'),status:b.getAttribute('data-st')}).then(function(j){if(j.ok)location.reload();else msg(j.error||'沒有成功')}).catch(function(){msg('連不到 NAS，沒有成功')})})});
  var box=document.getElementById('evbox');
  if(box)each(box,'form.evform',function(ef){ef.addEventListener('submit',function(e){e.preventDefault();
    post('/api/submit/eval',{id:box.getAttribute('data-id'),data:collect(ef),new_snapshot:ef.getAttribute('data-mode')==='snapshot'})
      .then(function(j){if(j.ok)location.reload();else msg(j.error||'沒有存成功')}).catch(function(){msg('連不到 NAS，沒有存')})})});
  var imp=document.getElementById('subimport'),prev=document.getElementById('subprev');
  if(imp)imp.addEventListener('change',function(){var file=imp.files&&imp.files[0];if(!file)return;
    if(file.size>2e6){msg('檔案太大（上限 2 MB）');return}
    file.text().then(function(t){var j;try{j=JSON.parse(t)}catch(e){msg('不是 JSON 檔');return}
      post('/api/submit/import',{records:j,dry_run:true}).then(function(r){if(!r.ok){msg(r.error||'看不懂這個檔');return}
        prev.hidden=false;prev.textContent='';var line=function(s){var p=document.createElement('p');p.textContent=s;prev.appendChild(p)};
        line('預覽（還沒寫入）：新增 '+r.added+' 筆、跳過 '+r.skipped.length+' 筆、錯誤 '+r.errors.length+' 筆');
        r.skipped.forEach(function(s){line('跳過 '+s.label+'：'+s.reason)});
        r.errors.forEach(function(s){line('錯誤 '+s.label+'：'+s.errors.join('；'))});
        if(r.moved_to_extra.length)line('放進自訂欄位：'+r.moved_to_extra.join('、'));
        if(r.added){var b=document.createElement('button');b.type='button';b.textContent='確認寫入 '+r.added+' 筆（待審核）';prev.appendChild(b);
          b.addEventListener('click',function(){post('/api/submit/import',{records:j,dry_run:false}).then(function(w){
            if(w.ok){msg('已寫入 '+w.added+' 筆，都在待審核');location.href='/submit?view=pending'}else msg(w.error||'匯入失敗')}).catch(function(){msg('連不到 NAS，沒有匯入')})})}})
        .catch(function(){msg('連不到 NAS')})})});
})();

// DI-UI-11：分析頁手機（≤640px）載入時只留圖表兩區展開，其他 details.ansec 收合；桌機維持 HTML 的全部展開。
// 網址帶 #wow 這類錨點、或點上方目錄時，把那一區打開；列印前全部展開。
(function(){var secs=document.querySelectorAll('details.ansec');if(!secs.length)return;
  var each=function(f){Array.prototype.forEach.call(secs,f)};
  var mq=window.matchMedia&&window.matchMedia('(max-width:640px)');
  if(mq&&mq.matches)each(function(d){d.open=false});
  var openId=function(id){var t=id&&document.getElementById(id),d=t&&t.closest&&t.closest('details.ansec');if(d)d.open=true};
  openId(decodeURIComponent(location.hash.slice(1)));
  window.addEventListener('hashchange',function(){openId(decodeURIComponent(location.hash.slice(1)))});
  Array.prototype.forEach.call(document.querySelectorAll('nav.toc a[href^="#"]'),function(a){
    a.addEventListener('click',function(){openId(a.getAttribute('href').slice(1))})});
  window.addEventListener('beforeprint',function(){each(function(d){d.open=true})});
})();

// 自訂選單的設定框（「設定」頁）：勾「上方」「手機分頁」、↑ ↓ 排順序、還原預設
(function(){var box=document.getElementById('navcfgbox');if(!box||!NAVCFG)return;
  function draw(msg){var o=NAVCFG.get();while(box.firstChild)box.removeChild(box.firstChild);
    var p=document.createElement('p');p.className='muted';p.textContent=msg||('上方＝電腦的上方選單；手機分頁＝手機下方那一列（最多 '+NAVCFG.MAXTAB+' 個）。沒勾的都在「更多」裡。');box.appendChild(p);
    var ol=document.createElement('ol');ol.className='navlist';
    o.order.forEach(function(h,i){var n=NAVCFG.BY[h],li=document.createElement('li');
      var nm=document.createElement('span');nm.className='navname';nm.textContent=n.label;li.appendChild(nm);
      [['main','上方'],['tabs','手機分頁']].forEach(function(x){var l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';
        c.checked=o[x[0]].indexOf(h)>=0;c.setAttribute('data-k',x[0]);c.setAttribute('data-h',h);l.appendChild(c);l.appendChild(document.createTextNode(' '+x[1]));li.appendChild(l)});
      [['up','↑','往前'],['dn','↓','往後']].forEach(function(x){var b=document.createElement('button');b.type='button';b.className='small';b.textContent=x[1];
        b.setAttribute('aria-label',n.label+' '+x[2]);b.setAttribute('data-mv',x[0]);b.setAttribute('data-i',String(i));
        if((x[0]==='up'&&i===0)||(x[0]==='dn'&&i===o.order.length-1))b.disabled=true;li.appendChild(b)});
      ol.appendChild(li)});
    box.appendChild(ol);
    var r=document.createElement('button');r.type='button';r.className='small';r.id='navreset';r.textContent='還原預設';box.appendChild(r)}
  function save(o,msg){NAVCFG.put(o);NAVCFG.apply(o);draw(msg)}
  box.addEventListener('change',function(e){var c=e.target;if(!c.getAttribute||!c.getAttribute('data-k'))return;var o=NAVCFG.get(),k=c.getAttribute('data-k'),h=c.getAttribute('data-h');
    var arr=o[k].filter(function(x){return x!==h});if(c.checked)arr.push(h);
    if(k==='tabs'&&arr.length>NAVCFG.MAXTAB){c.checked=false;draw('手機分頁列最多 '+NAVCFG.MAXTAB+' 個，先取消一個再勾。');return}
    o[k]=o.order.filter(function(x){return arr.indexOf(x)>=0});save(o)});
  box.addEventListener('click',function(e){var b=e.target.closest&&e.target.closest('button');if(!b||!box.contains(b))return;
    if(b.id==='navreset'){NAVCFG.reset();NAVCFG.apply(NAVCFG.def());draw('已還原預設。');return}
    var mv=b.getAttribute('data-mv');if(!mv)return;var o=NAVCFG.get(),i=+b.getAttribute('data-i'),j=mv==='up'?i-1:i+1;if(j<0||j>=o.order.length)return;
    var x=o.order[i];o.order[i]=o.order[j];o.order[j]=x;o.main=o.order.filter(function(h){return o.main.indexOf(h)>=0});o.tabs=o.order.filter(function(h){return o.tabs.indexOf(h)>=0});
    save(o);var nb=box.querySelector('button[data-mv="'+mv+'"][data-i="'+j+'"]');if(nb&&!nb.disabled)nb.focus()});
  draw();  // DI-116：自訂選單在「設定」頁，打開就畫好
})();
