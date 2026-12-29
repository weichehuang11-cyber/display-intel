"""12-29 瘦身第 2 支（介面）：自訂選單、頁尾不重複、拿掉口號與表情符號、觸控 44px。只用虛構資料。"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from display_intel import health, web

SRC = Path(web.__file__).parent
APP_JS = SRC / "web_static" / "app.js"
TPL = SRC / "templates"
NAVDOM_JS = r"""// 迷你假 DOM：只夠跑 app.js 的 NAVCFG（自訂選單）區塊。用法：node navdom.js <app.js> <navall.json> <saved-json-or-null>
const fs=require('fs');
class El{constructor(tag,cls){this.tagName=tag.toUpperCase();this.className=cls||'';this.children=[];this.parentNode=null;this.attrs={};this.textContent='';}
  get firstChild(){return this.children[0]||null}
  setAttribute(k,v){this.attrs[k]=String(v);if(k==='href')this.href=String(v)}getAttribute(k){return k==='href'?(this.href||null):(k in this.attrs?this.attrs[k]:null)}
  set href(v){this._href=v}get href(){return this._href}
  appendChild(c){if(c.parentNode)c.parentNode.removeChild(c);c.parentNode=this;this.children.push(c);return c}
  removeChild(c){this.children=this.children.filter(x=>x!==c);c.parentNode=null;return c}
  remove(){if(this.parentNode)this.parentNode.removeChild(this)}
  insertBefore(c,ref){if(c.parentNode)c.parentNode.removeChild(c);c.parentNode=this;const i=this.children.indexOf(ref);if(i<0)this.children.push(c);else this.children.splice(i,0,c);return c}
  all(){let o=[];for(const c of this.children){o.push(c);o=o.concat(c.all())}return o}
  match(sel){const m=sel.match(/^([a-z]*)(?:\.([\w-]+))?(\[href\])?$/);if(!m)throw new Error('sel '+sel);
    return (!m[1]||this.tagName===m[1].toUpperCase())&&(!m[2]||this.className.split(' ').includes(m[2]))&&(!m[3]||this._href!=null)}
  querySelectorAll(sel){if(sel===':scope>a')return this.children.filter(c=>c.tagName==='A');return this.all().filter(e=>e.match(sel))}
  querySelector(sel){return this.querySelectorAll(sel)[0]||null}
  get text(){return this.textContent+this.children.map(c=>c.text).join('')}}
const body=new El('body');
function a(h,t){const x=new El('a');x.setAttribute('href',h);x.textContent=t;return x}
const cfg=JSON.parse(fs.readFileSync(process.argv[3],'utf8'));
const desk=body.appendChild(new El('nav','desk'));cfg.default.main.forEach(h=>desk.appendChild(a(h,h)));
const dm=desk.appendChild(new El('details','more'));const dmenu=dm.appendChild(new El('div','menu'));cfg.items.filter(n=>!cfg.default.main.includes(n.href)).forEach(n=>dmenu.appendChild(a(n.href,n.label)));
const bar=body.appendChild(new El('nav','tabbar'));cfg.default.tabs.forEach(h=>bar.appendChild(a(h,h)));
const tm=bar.appendChild(new El('details','more tabmore'));const tmenu=tm.appendChild(new El('div','menu'));cfg.items.filter(n=>!cfg.default.tabs.includes(n.href)).forEach(n=>tmenu.appendChild(a(n.href,n.label)));
const src={textContent:JSON.stringify(cfg)};const st={};if(process.argv[4]!=='null')st['di-nav']=process.argv[4];
global.document={getElementById:id=>id==='navall'?src:null,querySelector:s=>body.querySelector(s),createElement:t=>new El(t),createTextNode:t=>{const e=new El('#text');e.textContent=t;return e},querySelectorAll:()=>[],addEventListener(){}};
global.localStorage={getItem:k=>st[k]||null,setItem:(k,v)=>{st[k]=v},removeItem:k=>{delete st[k]}};global.location={pathname:'/signals'};
const js=fs.readFileSync(process.argv[2],'utf8');const part=js.slice(js.indexOf('var NAVCFG=('),js.indexOf('\n(function(){\n\'use strict\';'));
eval(part+';global.NAVCFG=NAVCFG;');
const hrefs=n=>n.children.filter(c=>c.tagName==='A').map(c=>c.getAttribute('href'));
const out={desk:hrefs(desk),deskmore:hrefs(dmenu),tabs:hrefs(bar),tabmore:hrefs(tmenu),tablabels:bar.children.filter(c=>c.tagName==='A').map(c=>c.text),
  current:bar.children.filter(c=>c.getAttribute('aria-current')==='page').map(c=>c.getAttribute('href'))};
// 改設定後再套一次
if(process.argv[5]){NAVCFG.put(JSON.parse(process.argv[5]));NAVCFG.apply(NAVCFG.get());out.after={desk:hrefs(desk),deskmore:hrefs(dmenu),tabs:hrefs(bar),tabmore:hrefs(tmenu)};
  NAVCFG.reset();NAVCFG.apply(NAVCFG.def());out.reset={desk:hrefs(desk),tabs:hrefs(bar),saved:st['di-nav']||null}}
console.log(JSON.stringify(out));
"""


def test_nav_all_covers_every_page_once():
    hrefs = [n["href"] for n in web.NAV_ALL]
    assert hrefs == [n["href"] for n in web.NAV_MAIN + web.NAV_MORE] and len(set(hrefs)) == len(hrefs)
    assert web.NAV_DEFAULT == {"main": [n["href"] for n in web.NAV_MAIN], "tabs": [t["href"] for t in web.NAV_TABS]}
    assert all(n["short"] and n["label"] for n in web.NAV_ALL)
    assert {t["href"]: t["icon"] for t in web.NAV_TABS} == {n["href"]: n["icon"] for n in web.NAV_ALL if n["icon"]}


def test_base_footer_not_duplicate_and_has_navcfg():
    base = (TPL / "web" / "base.html").read_text(encoding="utf-8")
    foot = base.split("<footer")[1].split("</footer>")[0]
    assert 'href="/howto"' not in foot and 'href="/status"' not in foot  # 都在「更多」選單裡
    assert 'href="/logout"' in foot and 'id="navcfg"' in foot and 'id="navall" type="application/json"' in foot
    assert "列印／存成 PDF" in foot and 'data-k="fs"' in foot  # 原本的字級、密度、列印都還在


def test_home_no_slogan():
    home = (TPL / "web" / "home.html").read_text(encoding="utf-8")
    assert "2 分鐘看完" not in home and "kbd-hint" not in home
    assert "最近一次蒐集" in home and 'action="/search"' in home and 'action="/watch/mute"' in home


def test_mail_no_emoji_icons():
    mail = (TPL / "report.html.j2").read_text(encoding="utf-8")
    for e in ("🖥", "☀", "🎨", "👆", "🏭", "💲", "🟢", "🟡", "🔴", "◻ "):
        assert e not in mail, e
    assert "螢幕｜" in mail and "面板｜" in mail and "macro lv(level)" in mail
    assert health.LEVEL_TEXT == {"ok": "正常", "warn": "注意", "bad": "需處理"}
    assert all(ord(ch) < 0x1F000 for ch in "".join(health.LEVEL_TEXT.values()))


def test_touch_targets_css():
    css = (SRC / "web_static" / "app.css").read_text(encoding="utf-8")
    assert "@media (pointer:coarse){button.small,.uiopt button.small{min-height:44px;min-width:44px}" in css
    assert "ol.navlist li{" in css and "min-height:44px" in css.split("ol.navlist li{")[1].split("}")[0]


def _run(tmp_path, saved=None, change=None):
    (tmp_path / "navdom.js").write_text(NAVDOM_JS, encoding="utf-8")
    (tmp_path / "navall.json").write_text(json.dumps({"items": web.NAV_ALL, "default": web.NAV_DEFAULT, "unseen": 3},
                                                     ensure_ascii=False), encoding="utf-8")
    args = ["node", str(tmp_path / "navdom.js"), str(APP_JS), str(tmp_path / "navall.json"), saved or "null"]
    if change:
        args.append(change)
    out = subprocess.run(args, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_navcfg_default_leaves_menus_alone(tmp_path):
    r = _run(tmp_path)
    assert r["desk"] == web.NAV_DEFAULT["main"] and r["tabs"] == web.NAV_DEFAULT["tabs"]
    assert sorted(r["desk"] + r["deskmore"]) == sorted(n["href"] for n in web.NAV_ALL)


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_navcfg_saved_order_tabs_capped_and_reset(tmp_path):
    saved = json.dumps({"order": ["/compare", "/", "/signals", "/bogus"], "main": ["/compare", "/"],
                        "tabs": ["/compare", "/", "/signals", "/unseen", "/rank", "/status"]})
    r = _run(tmp_path, saved, json.dumps({"order": ["/rank"], "main": ["/rank"], "tabs": ["/rank"]}))
    assert r["desk"] == ["/compare", "/"] and r["tabs"] == ["/compare", "/", "/signals", "/unseen", "/rank"]  # 最多 5 個
    assert "/bogus" not in r["deskmore"] + r["tabmore"]  # 不認得的網址丟掉
    every = sorted(n["href"] for n in web.NAV_ALL)
    assert sorted(r["desk"] + r["deskmore"]) == every and sorted(r["tabs"] + r["tabmore"]) == every  # 一頁都沒少
    assert r["tablabels"][1] == "★重點" and r["tablabels"][3] == "●沒看過3" and r["current"] == ["/signals"]
    assert r["after"]["desk"] == ["/rank"] and r["after"]["tabs"] == ["/rank"]
    assert r["reset"]["desk"] == web.NAV_DEFAULT["main"] and r["reset"]["tabs"] == web.NAV_DEFAULT["tabs"]
    assert r["reset"]["saved"] is None
