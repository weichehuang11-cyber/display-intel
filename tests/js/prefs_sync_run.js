// DI-113（12-29）：只跑 app.js 的「我的設定同步」那段（DIPREFS，在自訂選單之前），用假的 localStorage、fetch 檢查同步規則。
// 用法：node prefs_sync_run.js <app.js> <情境 JSON>；印出 JSON：{ls: 最後的 localStorage, posts: 送出的內容}
const vm = require('vm'), fs = require('fs');
const [,, file, scen] = process.argv;
const sc = JSON.parse(scen);
const src = fs.readFileSync(file, 'utf8');
const head = src.slice(src.indexOf('// DI-113（12-29）：我的設定也存在 NAS'), src.indexOf('// 自訂選單（12-29）'));
function Storage() { this._d = {} }
Storage.prototype.getItem = function (k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null };
Storage.prototype.setItem = function (k, v) { this._d[k] = String(v) };
Storage.prototype.removeItem = function (k) { delete this._d[k] };
const ls = new Storage();
Object.assign(ls._d, sc.local || {});
const posts = [];
const timers = [];
const ctx = {
  Storage, localStorage: ls, JSON, Object, Array, String,
  document: { getElementById: (i) => i === 'di-prefs' ? { textContent: JSON.stringify({ prefs: sc.server || {}, labels: sc.labels }) } : null },
  fetch: (url, opt) => { posts.push(JSON.parse(opt.body)); return Promise.resolve({ json: () => Promise.resolve({ ok: true, at: '2099-01-01T00:00:00+00:00' }) }) },
  setTimeout: (f) => { timers.push(f); return timers.length }, clearTimeout() {},
};
ctx.window = ctx;
vm.runInNewContext(head + '\n;this.DIPREFS=DIPREFS;', ctx, { filename: 'app.js' });
for (const a of sc.actions || []) {
  if (a.set) ls.setItem(a.set[0], a.set[1]);
  if (a.localOnly) ctx.DIPREFS.setLocalOnly(a.localOnly[0], a.localOnly[1]);
}
while (timers.length) timers.shift()();
setImmediate(() => { console.log(JSON.stringify({ ls: ls._d, posts })) });
