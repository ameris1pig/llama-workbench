/* ---------- 轮询 ---------- */
async function tick(){
  if(TICKING || RESTARTING || SHUTDOWN) return;
  if(window.tokenGateOpen && window.tokenGateOpen()) return;   // 口令框打开时暂停轮询
  TICKING = true;
  try{
    const s = await getJSON('/api/status');
    LAST = s;
    if(benchState.running || $('bench-dialog')?.open) updateBench().catch(()=>{});
    updateDownload().catch(()=>{});
    window.__badRetry = 0;
    $('conn').textContent = '后端已连接'; $('connchip').classList.remove('off'); $('connchip').title = '后端已连接 · 点击立即刷新';
    const logo = $('logobtn');
    const loading = (s.servers || []).some(r => !r.ready);
    // 已加载实例：优先取正在生成的，否则取第一个就绪的
    const runNow = (s.servers || []).find(r => r.ready && r.generating) || (s.servers || []).find(r => r.ready) || null;
    logo.classList.toggle('load', loading);
    logo.classList.toggle('on', !loading && !!runNow);
    const logoSvg = logo.querySelector('svg');
    if(logoSvg){
      if(!loading && runNow){
        const d = logoBreathDur(runNow, s.gpus || []);
        if(d != null) logoSvg.style.animationDuration = d.toFixed(2) + 's';
      } else {
        logoSvg.style.animationDuration = '';
        LOGO_LOAD_EMA = null;   // 无实例时重置平滑值，下次加载重新累积
      }
    }
    if(!POINTER_DOWN && !selIn($('ts'))) $('ts').textContent = s.ts;
    renderAlerts(s); renderStats(s); sampleMonitor(s); renderRun(s); renderGpus(s); renderModels(s); renderApi(s);
    if(VIEW === 'monitor' || VIEW === 'usage') renderMonitor(s);
    if(VIEW === 'about') renderAbout(s);
    if(VIEW === 'about' && !enginePending.size && !ENG_LOADING && (++ENG_TICK % 5 === 0 || (ENGINES && Object.values(ENGINES.jobs || {}).some(j => j.state === 'running')))) loadEngines();
    if(s.running && !$('apibox').open && !$('apibox')._touched) $('apibox').open = true;
    if($('logbox').open && ++LOGTICK % 2 === 0){
      const id = s.running && s.servers[0].id ? s.servers[0].id : '';
      if(!POINTER_DOWN && !selIn($('logtext'))){
        $('logtext').textContent = id
          ? await getJSON('/api/log?id=' + encodeURIComponent(id))
          : await getJSON('/api/log?_=' + Date.now());
      }
    }
  }catch(e){
    const emsg = (e && e.message) || '';
    if(emsg === 'NO_TOKEN' || emsg === 'TOKEN_BAD'){
      // 改口令瞬间可能有一个带旧 token 的在途请求被拒：先延迟重试一次再弹框
      if(emsg === 'TOKEN_BAD' && window.__badRetry < 1){
        window.__badRetry = 1;
        TICKING = false;
        setTimeout(tick, 2000);
        return;
      }
      window.__badRetry = 0;
      showTokenGate(emsg === 'TOKEN_BAD');
      TICKING = false;
      return;
    }
    // BACKEND_DOWN 不弹口令框，直接走下面的「后端未连接」提示
    for(let i = NOTIFS.length - 1; i >= 0; i--) if(NOTIFS[i].ev !== true) NOTIFS.splice(i, 1);
    renderNotifs();
    $('conn').textContent = '后端未连接'; $('connchip').classList.add('off'); $('connchip').title = '后端未连接 · 点击立即刷新';
    $('runstate').innerHTML = '<div class="big" style="margin-bottom:6px"><span class="badge b-bad">无法连接后端</span></div>' +
      '<p class="hint">工作台后端没在跑。双击 <code>workbench\\start-workbench.bat</code> 启动后再刷新本页。</p>' +
      '<div class="kv"><span class="k">尝试地址</span><span><code>'+esc(API||location.origin)+'</code></span></div>';
  }finally{ TICKING = false; }
}

$('apibox').addEventListener('toggle', ()=>{ $('apibox')._touched = true; });
$('connchip').onclick = ()=>{ tick(); };
$('inboxbtn').onclick = ()=>{ openNtfPop(); };
document.querySelectorAll('.navbtn[data-view]').forEach(b=>{
  b.onclick = ()=> setView(b.dataset.view);
});

async function restartAll(btn){
  if(RESTARTING || SHUTDOWN) return;
  if(!confirm('硬重启前后端？\n\n后端进程会结束并重新拉起，页面随后自动重载。\n正在进行的请求可能中断。')) return;
  RESTARTING = true;
  btn.classList.add('busy'); btn.disabled = true;
  msg('正在重启后端和前端…', true);
  let oldPid = 0;
  try{
    const h0 = await getJSON('/api/health', {cache:'no-store'});
    oldPid = Number(h0.pid || 0);
  }catch(e){}
  try{
    const r = await post('/api/restart', {});
    if(!r.ok) throw new Error(r.error || '重启请求被拒绝');
    if(r.old_pid) oldPid = Number(r.old_pid);
  }catch(e){
    // 请求过程中连接被断开也继续探测，直到确认新进程就绪或超时
  }
  const deadline = Date.now() + 45000;
  while(Date.now() < deadline){
    await new Promise(r=>setTimeout(r, 700));
    try{
      const h = await getJSON('/api/health?_=' + Date.now(), {cache:'no-store'});
      if(h && h.ok && oldPid && Number(h.pid) !== oldPid){
        const u = new URL(location.href);
        u.searchParams.set('_r', String(Date.now()));
        location.replace(u.toString());
        return;
      }
    }catch(_){}
  }
  RESTARTING = false;
  btn.classList.remove('busy'); btn.disabled = false;
  msg('后端重启超时，请查看 logs\\workbench\\restart.log', false);
  tick();
}
$('refresh').onclick = ()=>restartAll($('refresh'));

async function shutdownBackend(){
  if(SHUTDOWN || RESTARTING) return;
  if(!confirm('关闭工作台后端？\n\n关闭后页面将停止刷新、无法再管理模型。\n重新启动：双击 workbench\\start-workbench.bat。')) return;
  const btn = $('restartall'); btn.disabled = true;
  try{ await post('/api/shutdown', {}); }catch(e){}
  SHUTDOWN = true;
  $('conn').textContent = '后端已关闭'; $('connchip').classList.add('off'); $('connchip').title = '后端已关闭';
  msg('后端已关闭。重新启动请双击 workbench\\start-workbench.bat', false);
}
$('restartall').onclick = shutdownBackend;

/* ---------- 主题自动开关 ---------- */
const SYS_DARK = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
function themeAuto(){ return lsGet('wb_auto_theme', '0') === '1'; }
function syncThemeSwitch(){
  const b = $('theme-auto-btn'); if(!b) return;
  const on = themeAuto();
  b.classList.toggle('on', on);
  b.setAttribute('aria-checked', on ? 'true' : 'false');
  const lbl = b.querySelector('.tp-txt');
  if(lbl) lbl.textContent = on ? '自动' : '手动';
  const meta = $('theme-auto-meta');
  if(meta) meta.textContent = document.documentElement.dataset.theme === 'classic' ? '深色主题' : '明亮主题';
  const d = $('theme-auto-desc');
  if(d) d.textContent = on
    ? ('已开启 · 当前跟随系统：' + (document.documentElement.dataset.theme === 'classic' ? '深色 · 经典' : '浅色 · 灰调'))
    : ('已关闭 · 使用网页记忆：' + (lsGet('wb_theme','light') === 'classic' ? '深色 · 经典' : '浅色 · 灰调'));
}
const THEME_COLORS = [
  {id:'green', name:'绿', dark:'#3FCF87', light:'#245F3B', fill:'#15803D'},
  {id:'teal', name:'青', dark:'#4FD0C4', light:'#0E5C56', fill:'#0C655E'},
  {id:'blue', name:'蓝', dark:'#6EA8E8', light:'#1A4E86', fill:'#1A4F88'},
  {id:'indigo', name:'靛', dark:'#8B97F0', light:'#2A3488', fill:'#2C3894'},
  {id:'purple', name:'紫', dark:'#B48AF0', light:'#5A2E92', fill:'#5C3096'},
  {id:'magenta', name:'品红', dark:'#E87AB8', light:'#8A245C', fill:'#8E2660'},
  {id:'red', name:'红', dark:'#F08A7A', light:'#8C3224', fill:'#903426'},
  {id:'orange', name:'橙', dark:'#E8A85A', light:'#8A4E12', fill:'#8E5214'},
  {id:'amber', name:'琥珀', dark:'#E2C15A', light:'#6A4C0C', fill:'#705010'},
  {id:'slate', name:'青灰', dark:'#7EC0E0', light:'#1A5C78', fill:'#1C6280'}
];
function themeColor(){ return THEME_COLORS.find(item=>item.id===lsGet('wb_theme_color','green')) || THEME_COLORS[0]; }
function applyThemeColor(){
  const item = themeColor();
  const dark = document.documentElement.dataset.theme === 'classic';
  const root = document.documentElement.style;
  root.setProperty('--theme', dark ? item.dark : item.light);
  root.setProperty('--theme-fill', item.fill);
  const meta = $('theme-color-meta'); if(meta) meta.textContent = item.name;
  document.querySelectorAll('.theme-swatch').forEach(button=>button.classList.toggle('on', button.dataset.color===item.id));
}
function applyTheme(t, save){
  const v = (t === 'classic') ? 'classic' : 'light';
  document.documentElement.dataset.theme = v;
  if(save !== false) lsSet('wb_theme', v);
  applyThemeColor();
  syncThemeSwitch();
}
function applyAutoTheme(){
  if(!themeAuto()) return;
  applyTheme(SYS_DARK && SYS_DARK.matches ? 'classic' : 'light', false);
}
if(SYS_DARK && SYS_DARK.addEventListener){
  SYS_DARK.addEventListener('change', ()=>{ applyAutoTheme(); syncThemeSwitch(); });
}
function renderThemeColors(){
  const box = $('theme-colors'); if(!box || box.childElementCount) return;
  box.replaceChildren(...THEME_COLORS.map(item=>{
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'theme-swatch'; button.dataset.color = item.id;
    button.style.background = item.dark; button.title = item.name; button.setAttribute('aria-label', item.name);
    return button;
  }));
}
function placeThemeColors(){
  const box = $('theme-colors'), btn = $('theme-color-btn');
  const rect = btn.getBoundingClientRect();
  box.hidden = false; btn.setAttribute('aria-expanded','true');
  const width = box.offsetWidth, height = box.offsetHeight;
  box.style.left = Math.max(12, Math.min(rect.left, innerWidth - width - 12)) + 'px';
  box.style.top = Math.max(12, Math.min(rect.bottom + 8, innerHeight - height - 12)) + 'px';
}
document.addEventListener('click', e=>{
  if(e.target.closest('.wb-upd')){
    applyWorkbenchUpdate();
    return;
  }
  const swatch = e.target.closest('.theme-swatch');
  if(swatch){
    lsSet('wb_theme_color', swatch.dataset.color);
    applyThemeColor();
    $('theme-colors').hidden = true;
    $('theme-color-btn').setAttribute('aria-expanded','false');
    return;
  }
  if(e.target.closest('#theme-color-btn')){
    renderThemeColors();
    const box = $('theme-colors');
    if(!box.hidden){ box.hidden = true; $('theme-color-btn').setAttribute('aria-expanded','false'); return; }
    placeThemeColors();
    applyThemeColor();
    return;
  }
  if(!e.target.closest('#theme-colors') && $('theme-colors') && !$('theme-colors').hidden){
    $('theme-colors').hidden = true;
    $('theme-color-btn').setAttribute('aria-expanded','false');
  }
  if(e.target.closest('#theme-auto-btn')){
    const on = !themeAuto();
    lsSet('wb_auto_theme', on ? '1' : '0');
    if(on) applyAutoTheme(); else applyTheme(lsGet('wb_theme','light'), false);
    syncThemeSwitch();
    return;
  }
  if(e.target.closest('#logobtn')){
    const cur = document.documentElement.dataset.theme;
    if(themeAuto()) lsSet('wb_auto_theme', '0');
    applyTheme(cur === 'classic' ? 'light' : 'classic', true);
    return;
  }
});
