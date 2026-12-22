(function(){
'use strict';
function $(s,r){return (r||document).querySelector(s)}
function $$(s,r){return Array.prototype.slice.call((r||document).querySelectorAll(s))}
function post(url,body){return fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-DI':'1'},body:JSON.stringify(body||{})})
  .then(function(r){return r.json().then(function(j){j._status=r.status;return j})})}
function norm(s){return String(s==null?'':s).toLowerCase()}
function el(tag,text,attrs){var e=document.createElement(tag);if(text!=null)e.textContent=text;for(var k in (attrs||{}))e.setAttribute(k,attrs[k]);return e}
// 目前這頁的選單項目標出來
$$('.top nav a').forEach(function(a){var p=a.getAttribute('href');if(p!=='/'&&location.pathname.indexOf(p)===0)a.setAttribute('aria-current','page')});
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
  var last=[];
  function num(id){var v=parseFloat($('#'+id).value);return isNaN(v)?null:v}
  function run(){
    var words=norm($('#fq').value).split(/\s+/).filter(Boolean),b=$('#fb').value,m=$('#fm').value,t=$('#ft').value,
      s1=num('fs1'),s2=num('fs2'),hz=num('fhz'),rw=num('frw'),sdr=num('fsdr'),p1=num('fp1'),p2=num('fp2'),cv=$('#fcv').value,tc=$('#ftc').value,c=$('#fc').value,d1=$('#fd1').value,d2=$('#fd2').value,man=$('#fman').checked;
    var hits=DATA.filter(function(r){
      if(b&&r.b!==b)return false;if(m&&r.mk!==m)return false;if(t&&r.t!==t)return false;
      if(s1!=null&&!(r.sz>=s1))return false;if(s2!=null&&!(r.sz<=s2))return false;
      if(hz!=null&&!(r.hz>=hz))return false;if(rw!=null&&!(r.rw>=rw))return false;if(sdr!=null&&!(r.sdr>=sdr))return false;
      if(p1!=null&&!(r.usd>=p1))return false;if(p2!=null&&!(r.usd<=p2))return false;if(cv&&r.cv!==cv)return false;
      if(tc&&r.tc!==tc)return false;if(c&&c.indexOf(r.c)<0)return false;if(d1&&r.fs<d1)return false;if(d2&&r.fs>d2)return false;
      if(man&&!r.manual)return false;
      if(words.length){var s=norm(r.x+' '+r.r+' '+(r.sz||'')+' '+(r.hz?r.hz+'hz':''));for(var i=0;i<words.length;i++)if(s.indexOf(words[i])<0)return false}
      return true});
    hits.sort(function(a,x){var p=a[sortKey],q=x[sortKey];if(p==null||p==='')return 1;if(q==null||q==='')return -1;return (p>q?1:p<q?-1:0)*sortDir});
    last=hits;
    var u=new URLSearchParams();IDS.forEach(function(id){var v=$('#'+id).value;if(v)u.set(id==='fq'?'q':id,v)});if(man)u.set('fman','1');
    if(sortKey!=='lu'||sortDir!==-1){u.set('s',sortKey);u.set('d',String(sortDir))}
    history.replaceState(null,'',location.pathname+(u.toString()?'?'+u.toString():''));
    $('#fn').textContent='符合 '+hits.length+' 款'+(hits.length>500?'（只列前 500）':'');
    var tb=$('tbody',table);tb.textContent='';
    hits.slice(0,500).forEach(function(r){var tr=document.createElement('tr');
      var a=el('a',r.m||'（無機型名）',{href:'/model?k='+encodeURIComponent(r.k)});
      [r.b,null,r.sz?r.sz+'"':'',r.t,r.r,r.hz||'',r.sdr||'',r.p3||'',r.mk,r.usd?'$'+r.usd:'',r.c,r.fs,r.lu].forEach(function(v,i){
        var td=document.createElement('td');if(i===1){td.appendChild(a);if(r.manual)td.appendChild(el('span',' 更正',{'class':'tag ok'}))}else td.textContent=v;tr.appendChild(td)});
      tb.appendChild(tr)})}
  $$('th[data-s]',table).forEach(function(th){th.addEventListener('click',function(){var k=th.getAttribute('data-s');if(sortKey===k)sortDir=-sortDir;else{sortKey=k;sortDir=1}run()})});
  $$('#filters input,#filters select').forEach(function(e){e.addEventListener('input',run);e.addEventListener('change',run)});
  $('#fcsv').addEventListener('click',function(){
    var cols=[['b','品牌'],['m','機型'],['sz','尺寸'],['t','技術'],['r','解析度'],['hz','Hz'],['sdr','SDR'],['p3','P3%'],['mk','面板廠'],['pm','面板型號'],['tc','觸控'],['cpu','處理器'],['gpu','GPU'],['usd','美元起價'],['c','可信度'],['fs','第一次看到'],['lu','更新'],['k','key']];
    function cell(v){v=v==null?'':String(v);if(/^[=+\-@\t\r]/.test(v))v="'"+v;return /[",\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v}
    var lines=[cols.map(function(c){return c[1]}).join(',')];last.forEach(function(r){lines.push(cols.map(function(c){return cell(r[c[0]])}).join(','))});
    var a=el('a',null,{href:URL.createObjectURL(new Blob(['\ufeff'+lines.join('\r\n')],{type:'text/csv'})),download:'顯示器情報-查找-'+new Date().toISOString().slice(0,10)+'.csv'});
    document.body.appendChild(a);a.click();a.remove()});
  $('#freset').addEventListener('click',function(){$$('#filters input').forEach(function(e){if(e.type==='checkbox')e.checked=false;else e.value=''});$$('#filters select').forEach(function(e){e.value=''});run()});
  run();
}

// ---------- 歷期週報搜尋 ----------
var iq=$('#iq');
if(iq&&DATA){
  function irun(){var w=norm(iq.value).split(/\s+/).filter(Boolean),out=$('#ihits');out.textContent='';if(!w.length){$('#in').textContent='';return}
    var hits=DATA.filter(function(r){var s=norm(r.t+' '+r.d);return w.every(function(x){return s.indexOf(x)>=0})});
    $('#in').textContent='找到 '+hits.length+' 筆'+(hits.length>300?'（只列前 300）':'');
    hits.slice(0,300).forEach(function(r){var li=document.createElement('li');
      li.appendChild(el('a',r.d+' '+r.k+'：'+r.n,{href:r.key?'/model?k='+encodeURIComponent(r.key):'/issue/'+r.d}));
      li.appendChild(document.createTextNode(' '));li.appendChild(el('a','（那一期）',{href:'/issue/'+r.d,'class':'muted'}));
      if(r.s)li.appendChild(el('div',r.s,{'class':'muted'}));out.appendChild(li)})}
  iq.addEventListener('input',irun);irun();
}

// ---------- 已看 ----------
$$('button.seen').forEach(function(b){b.addEventListener('click',function(){var li=b.closest('[data-seen]');
  post('/api/seen',{keys:[li.getAttribute('data-seen')]}).then(function(j){if(j.ok)li.remove()})})});
var all=$('#seeall');if(all)all.addEventListener('click',function(){if(!confirm('把列出的全部標為已看？'))return;post('/api/seen',{all:true}).then(function(){location.reload()})});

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
      .then(function(j){msg.textContent=j.ok?j.message+'。重新整理就會看到新數值。':('沒有存：'+j.error);if(j.ok)$$('.grid input',fx).forEach(function(i){i.value=''})})
      .catch(function(){msg.textContent='連不到 NAS，沒有存'})})}
$$('button.push').forEach(function(b){b.addEventListener('click',function(){
  if(!confirm('周報 repo 是公開的，這筆更正的數值和來源說明任何人都看得到。確定送到 GitHub？'))return;
  var tr=b.closest('tr');b.disabled=true;post('/api/push',{csv:tr.getAttribute('data-csv')}).then(function(j){$('#cmsg').textContent=j.ok?j.message:j.error;if(j.ok)location.reload();else b.disabled=false})})});
$$('button.withdraw').forEach(function(b){b.addEventListener('click',function(){if(!confirm('撤回這筆只在 NAS 的更正？'))return;
  var tr=b.closest('tr');post('/api/withdraw',{csv:tr.getAttribute('data-csv')}).then(function(){location.reload()})})});

// ---------- 立即更新 ----------
var up=$('#update');
if(up)up.addEventListener('click',function(){var m=$('#umsg');up.disabled=true;m.textContent='更新中，最多幾分鐘…';
  post('/api/update',{}).then(function(j){m.textContent=j.message||j.error;up.disabled=false}).catch(function(){m.textContent='網頁正在重開，請過 30 秒重新整理';up.disabled=false})});
})();
