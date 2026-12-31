// file:// 打开时显式指向本机后端（后端允许 Origin: null）
const API = location.protocol === 'file:' ? 'http://127.0.0.1:8090' : '';
let CATALOG = [], LAST = null, LOGTICK = 0, TICKING = false, APISIG = '', VIEW = 'home', RESTARTING = false, SHUTDOWN = false;
let EDIT_MODE = false;
let ENGINES = null, ENG_SIG = '', ENG_TICK = 0, ENG_LOADING = false;
try{ ENGINES = JSON.parse(lsGet('wb_engines_cache', '')) || null; }catch(e){ ENGINES = null; }
const SEENFAIL = new Set();
const CTX_STOPS = [
  {key:'8', value:8192, label:'8K'},
  {key:'16', value:16384, label:'16K'},
  {key:'32', value:32768, label:'32K'},
  {key:'64', value:65536, label:'64K'},
  {key:'128', value:131072, label:'128K'},
  {key:'256', value:262144, label:'256K'},
  {key:'512', value:524288, label:'512K'},
  {key:'1024', value:1048576, label:'1M'}
];
const CTX_MAP = {}, CTX_PRESETS = {};
CTX_STOPS.forEach(s=>{ CTX_MAP[s.key] = s; CTX_PRESETS[s.key] = s.value; });
let CTX_DRAG = false;
let DRAFT_DRAG = false;
const HIST = {vram:[], ram:[], tok:[]}, HMAX = 30;
const MHIST = {tok:[], ram:[], vram:[], ctx:[], util:[[],[]], temp:[[],[]]}, MHMAX = 60;
let CFG = {};
function lsGet(k, d){ try{ const v = localStorage.getItem(k); return v == null ? d : v; }catch(e){ return d; } }
function lsSet(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
try{ CFG = JSON.parse(lsGet('wb_model_cfg', '{}')) || {}; }catch(e){ CFG = {}; }

const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const gib = b => (b / 1073741824).toFixed(1) + ' GiB';
const toMiB = b => b / 1048576;
const mib2gib = m => (m / 1024).toFixed(1) + ' GiB';
const pct = (a, b) => b > 0 ? Math.min(100, Math.round(a / b * 100)) : 0;
const fmtTok = n => { n = Number(n) || 0; if(n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M'; if(n >= 1e3) return (n / 1e3).toFixed(n >= 1e5 ? 0 : 1) + 'K'; return String(n); };
function bar(a, b, warnAt, critAt){
  const p = pct(a,b), w = warnAt || 70, c = critAt || 90;
  return '<div class="bar '+(p >= c ? 'crit' : (p >= w ? 'hi' : ''))+'"><i style="width:'+p+'%"></i></div>';
}
function uptime(s){
  s = s || 0;
  if(s < 60) return s + 's';
  const h = Math.floor(s/3600), m = Math.floor(s%3600/60), x = s%60;
  return (h?h+'h ':'') + m + 'm' + (x?' '+x+'s':'');
}
function msg(t, ok){ ntfPush(t, ok ? 'info' : 'bad'); }
/* ---------- 通知栈：侧边栏感叹号图标，最多同屏 5 个，超出翻页 ---------- */
const NOTIFS = [];
let ntfPage = 0;
const NTF_PER = 5, NTF_PER_MOBILE = 3, NTF_MAX = 30, NTF_TTL = 30000;
function ntfPer(){ return window.matchMedia('(max-width:880px)').matches ? NTF_PER_MOBILE : NTF_PER; }
const NTF_HISTORY = (() => {
  try {
    const saved = JSON.parse(lsGet('wb_notification_history', '[]'));
    return Array.isArray(saved) ? saved.filter(item => item && typeof item.text === 'string' && typeof item.id === 'string') : [];
  } catch(e) { return []; }
})();
function saveNtfHistory(){ lsSet('wb_notification_history', JSON.stringify(NTF_HISTORY)); }
let ntfUnread = false;
function setInboxUnread(v){ ntfUnread = v; const d = $('inboxdot'); if(d) d.classList.toggle('show', v); }
const NTF_SUPPRESSED = new Set();   // 清理过的后端警告：消失前不再回来   // 本次启动后的全部通知：不淘汰、不截断，弹窗用这份
let ntfHoverActive = false, ntfHoverTimer = null;   // 悬停图标或提示时暂停清理与重绘
function ntfPush(t, level){
  const id = level + '|' + t;
  const ex = NOTIFS.find(x => x.id === id);
  if(ex) ex.ts = Date.now();
  else NOTIFS.unshift({id, text:t, level, ts:Date.now(), ev:true});
  if(NOTIFS.length > NTF_MAX) NOTIFS.length = NTF_MAX;
  ntfRecord(level, t);
  ntfPage = 0;
  renderNotifs();
}
function ntfRecord(level, text){
  const id = level + '|' + text;
  if(!NTF_HISTORY.some(h => h.id === id)){ NTF_HISTORY.unshift({id, level, text, ts: Date.now()}); saveNtfHistory(); setInboxUnread(true); }
}
function ntfSync(list){
  const curIds = new Set(list.map(x => (x.bad ? 'bad' : 'warn') + '|' + x.t));
  for(const id of [...NTF_SUPPRESSED]) if(!curIds.has(id)) NTF_SUPPRESSED.delete(id);
  for(let i = NOTIFS.length - 1; i >= 0; i--) if(NOTIFS[i].ev !== true) NOTIFS.splice(i, 1);
  for(const x of list.slice().reverse()){
    const id = (x.bad ? 'bad' : 'warn') + '|' + x.t;
    if(NTF_SUPPRESSED.has(id)) continue;
    ntfRecord(x.bad ? 'bad' : 'warn', x.t);
    if(!NOTIFS.some(y => y.id === id)) NOTIFS.unshift({id, text:x.t, level:x.bad ? 'bad' : 'warn', ts:Date.now()});
  }
  renderNotifs();
}
function renderNotifs(){
  const box = $('notifies'); if(!box) return;
  const now = Date.now();
  if(!ntfHoverActive){
    for(let i = NOTIFS.length - 1; i >= 0; i--){
      const n = NOTIFS[i];
      if(n.ev && now - n.ts > NTF_TTL) NOTIFS.splice(i, 1);
    }
  }
  if(ntfHoverActive) return;   // 悬停图标/提示时不重绘：避免 tick 把图标拆掉、提示闪没
  const per = ntfPer();
  const pages = Math.max(1, Math.ceil(NOTIFS.length / per));
  if(ntfPage >= pages) ntfPage = pages - 1;
  const slice = NOTIFS.slice(ntfPage * per, ntfPage * per + per);
  if(ntfTipLocked) return;   // 鼠标在悬停提示上时不重绘图标区，避免提示被误隐藏
  hideNtfTip();
  const bang = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 7v6.5"/><path d="M12 17.2h.01"/></svg>';
  const up = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M6 14l6-6 6 6"/></svg>';
  const dn = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M6 10l6 6 6-6"/></svg>';
  let h = '';
  if(pages > 1) h += '<button class="ntfairrow" type="button" aria-label="上一页通知"' + (ntfPage === 0 ? ' disabled' : '') + ' data-page="' + (ntfPage - 1) + '">' + up + '</button>';
  for(const n of slice){
    h += '<button type="button" class="ntf ' + n.level + '" data-text="' + esc(n.text) + '" data-lvl="' + n.level + '" aria-label="' + esc(n.text) + '">' + bang + '</button>';
  }
  if(pages > 1) h += '<button class="ntfairrow" type="button" aria-label="下一页通知"' + (ntfPage === pages - 1 ? ' disabled' : '') + ' data-page="' + (ntfPage + 1) + '">' + dn + '</button>';
  box.innerHTML = h;
  box.querySelectorAll('.ntfairrow').forEach(b => b.onclick = () => { ntfPage = Number(b.dataset.page); renderNotifs(); });
  box.querySelectorAll('.ntf').forEach(el => {
    el.onmouseenter = () => { ntfHoverActive = true; cancelHoverEnd(); showNtfTip(el); };
    el.onmouseleave = null;
    const h = () => { scheduleHoverEnd(); hideNtfTipSoon(); };
    el._ntfLeave = h;
    el.addEventListener('mouseleave', h);
    el.onclick = () => openNtfPop();
  });
  bindTipHover();
}
let ntfHideTimer = null, ntfTipLocked = false, ntfTipEl = null;
function cancelHideNtfTip(){ if(ntfHideTimer){ clearTimeout(ntfHideTimer); ntfHideTimer = null; } }
function hideNtfTipSoon(){ cancelHideNtfTip(); ntfHideTimer = setTimeout(hideNtfTip, 350); }
function cancelHoverEnd(){ if(ntfHoverTimer){ clearTimeout(ntfHoverTimer); ntfHoverTimer = null; } }
function scheduleHoverEnd(){ cancelHoverEnd(); ntfHoverTimer = setTimeout(() => { ntfHoverTimer = null; ntfHoverActive = false; renderNotifs(); }, 350); }
function tipMouseEnter(){
  ntfHoverActive = true; cancelHoverEnd();
  ntfTipLocked = true;
  cancelHideNtfTip();
  document.querySelectorAll('#notifies .ntf').forEach(el => { if(el._ntfLeave) el.removeEventListener('mouseleave', el._ntfLeave); });
}
function tipMouseLeave(){
  ntfTipLocked = false;
  document.querySelectorAll('#notifies .ntf').forEach(el => {
    if(el._ntfLeave) return;
    const h = () => hideNtfTipSoon();
    el._ntfLeave = h;
    el.addEventListener('mouseleave', h);
  });
  scheduleHoverEnd(); hideNtfTipSoon();
}
function bindTipHover(){
  if(!ntfTipEl) ntfTipEl = $('ntftip');
  if(!ntfTipEl || ntfTipEl._ntfBound) return;
  ntfTipEl._ntfBound = true;
  ntfTipEl.addEventListener('mouseenter', tipMouseEnter);
  ntfTipEl.addEventListener('mouseleave', tipMouseLeave);
  ntfTipEl.addEventListener('mousedown', e => e.stopPropagation());
  ntfTipEl.addEventListener('click', e => e.stopPropagation());
}
function fmtNtfTime(ts){
  const d = new Date(ts);
  const p = n => String(n).padStart(2, '0');
  return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}
function openNtfPop(){
  setInboxUnread(false);
  hideNtfTip();
  const mask = $('ntfpopmask'); if(!mask) return;
  const list = $('ntfpop-list');
  const items = NTF_HISTORY.slice();
  const titleEl = $('ntfpop-title'); if(titleEl) titleEl.textContent = '系统消息 · 共 ' + items.length + ' 条';
  list.innerHTML = items.length
    ? items.map(n => '<div class="ntfitem ' + n.level + '"><span class="dot"></span><span class="ntft">' + esc(n.text) + '</span><button class="cpbtn ntfcopy" data-act="copy" data-copy="' + esc(n.text) + '" type="button" title="复制消息" aria-label="复制消息">' + COPY_ICON + '</button><span class="ntftime">' + fmtNtfTime(n.ts) + '</span></div>').join('')
    : '<div class="ntfempty">暂无通知</div>';
  mask.hidden = false;
}
function closeNtfPop(){ const mask = $('ntfpopmask'); if(mask) mask.hidden = true; }
function clearNtfHistory(){ NTF_HISTORY.forEach(h => NTF_SUPPRESSED.add(h.id)); NTF_HISTORY.length = 0; saveNtfHistory(); NOTIFS.length = 0; ntfPage = 0; openNtfPop(); }
document.addEventListener('click', e=>{
  if(e.target.closest('#ntfpop-clear')){ clearNtfHistory(); return; }
  if(e.target.closest('#ntfpop-close')){ closeNtfPop(); return; }
  if(e.target.id === 'ntfpopmask') closeNtfPop();
});
document.addEventListener('keydown', e=>{ if(e.key === 'Escape') closeNtfPop(); });
function showNtfTip(el){
  cancelHideNtfTip();
  let tip = $('ntftip');
  if(!tip){ tip = document.createElement('div'); tip.id = 'ntftip'; document.body.appendChild(tip); }
  bindTipHover();
  const lvl = el.dataset.lvl;
  tip.innerHTML = '<b style="opacity:.8">' + (lvl === 'bad' ? '错误' : lvl === 'warn' ? '警告' : '提示') + '</b><br>' + esc(el.dataset.text);
  tip.style.left = '-9999px'; tip.style.top = '-9999px';
  tip.classList.add('show');
  const r = el.getBoundingClientRect(), tw = tip.offsetWidth, th = tip.offsetHeight;
  let x = r.right + 12, y = r.top + r.height / 2 - th / 2;
  if(x + tw > window.innerWidth - 8) x = r.left - tw - 12;
  if(y < 8) y = 8;
  if(y + th > window.innerHeight - 8) y = window.innerHeight - th - 8;
  tip.style.left = x + 'px'; tip.style.top = y + 'px';
}
function hideNtfTip(){ cancelHideNtfTip(); const tip = $('ntftip'); if(tip) tip.classList.remove('show'); }
function fmtCtx(n){
  n = Number(n) || 0;
  if(n >= 1048576) return '1M';
  if(n >= 1024) return Math.round(n/1024) + 'K';
  return String(n);
}
