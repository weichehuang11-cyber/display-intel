// DI-105（12-29）：用很簡單的假 DOM 跑 app.js，抓「變數沒定義」這類一跑就停的錯（不是真瀏覽器）。
// 用法：node fake_dom_run.js <app.js> <頁面上有的元素 id…>；印 OK 或 ERROR
const vm = require('vm'), fs = require('fs');
const [,, file, ...ids] = process.argv;
const have = new Set(ids);
function el(id) {
  const kids = [];
  const e = { id, tagName: 'DIV', children: kids, childNodes: kids, style: {}, dataset: {}, hidden: false, open: false, textContent: id === 'navall' ? JSON.stringify({items: [{href: '/', label: '本週重點', short: '重點', icon: ''}], default: {main: ['/'], tabs: ['/']}, unseen: 0}) : '[]',
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false } },
    setAttribute() {}, getAttribute(k) { return null }, removeAttribute() {}, hasAttribute() { return false },
    appendChild(c) { kids.push(c); return c }, insertBefore(c) { kids.push(c); return c }, removeChild() {}, remove() {}, replaceChildren() {},
    addEventListener() {}, querySelector() { return null }, querySelectorAll() { return [] }, closest() { return null }, contains() { return false },
    cloneNode() { return el(id) }, focus() {}, scrollIntoView() {}, getBoundingClientRect() { return {top: 0, left: 0, width: 0, height: 0} } };
  Object.defineProperty(e, 'firstChild', { get() { return null } });
  return e;
}
const store = {};
const ls = { getItem(k) { return store[k] ?? null }, setItem(k, v) { store[k] = String(v) }, removeItem(k) { delete store[k] } };
const document = { getElementById: (i) => have.has(i) ? el(i) : null, querySelector: (s) => { const m = s.match(/^#([\w-]+)$/); return m && have.has(m[1]) ? el(m[1]) : null },
  querySelectorAll: () => [], createElement: (t) => el(t), createElementNS: (n, t) => el(t), createTextNode: (t) => ({ t }), addEventListener() {}, body: el('body'), documentElement: el('html'), readyState: 'complete' };
const ctx = { document, window: null, localStorage: ls, sessionStorage: ls, location: { pathname: '/analysis', search: '', hash: '', href: '' }, history: { replaceState() {} },
  navigator: { userAgent: 'x' }, fetch: () => new Promise(() => {}), setTimeout, clearTimeout, setInterval() {}, clearInterval() {}, console, URLSearchParams, JSON, Math, Date,
  matchMedia: () => ({ matches: true, addEventListener() {} }), performance: { getEntriesByType: () => [] }, getComputedStyle: () => ({ getPropertyValue: () => '' }),
  requestAnimationFrame: (f) => 0, XMLSerializer: function () {}, IntersectionObserver: function () { return { observe() {} } } };
ctx.window = ctx; ctx.window.addEventListener = () => {}; ctx.window.matchMedia = ctx.matchMedia; ctx.window.scrollTo = () => {};
try { vm.runInNewContext(fs.readFileSync(file, 'utf8'), ctx, { filename: 'app.js' }); console.log('OK 沒有錯誤'); }
catch (e) { console.log('ERROR', e.name + ':', e.message, (e.stack.split('\n')[1] || '').trim()); }
