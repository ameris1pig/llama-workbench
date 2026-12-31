let WB_UPD = null, wbSwitching = false;
async function updateHistory(){
  try {
    const h = await getJSON('/api/workbench-history');
    const r = h.result;
    const el = $('wb-restore');
    el.hidden = !h.restore || h.pending;
    if(h.restore) el.textContent = '恢复 v'+h.restore;
    $('wb-history').textContent = h.pending ? '正在验证启动…' : r ?
      (new Date(r.time*1000).toLocaleString()+' · '+r.old+' → '+r.new+' · '+
       (r.ok ? '已验证' : r.recovered ? '失败，已恢复旧版' : '恢复未完成，请检查升级日志')) : '';
  } catch(e) { /* Older servers have no history endpoint. */ }
}
$('wb-restore').onclick = ()=>{
  if(confirm('恢复上次在线升级前的控制台？后端将重启，模型配置不会覆盖。')) applyWorkbenchUpdate(true);
};
window.addEventListener('wb-login-complete',()=>checkWorkbenchUpdate());
$('wb-check').onclick=()=>checkWorkbenchUpdate(true);
async function checkWorkbenchUpdate(force=false){
  if(wbSwitching) return;
  if(force) msg('正在检查 GitHub 更新…',true);
  updateHistory();
  try{
    const d = await getJSON('/api/workbench-update'+(force?'?refresh=1':''));
    if(!d.ok){ if(force) msg(d.error || '未能检查更新',false); return; }
    WB_UPD = d;
    if(!d.newer){ if(force) msg('当前已是最新版本',true); return; }
    if(force) msg('发现新版本 v'+d.latest,true);
    const label = '更新到 v ' + String(d.latest||'').replace(/^[vV]\s*/, '');
    ['ver-upd','ver-upd-about'].forEach(id=>{
      const el = $(id);
      if(!el) return;
      el.hidden = false;
      el.disabled = false;
      el.textContent = label;
    });
  }catch(e){ if(force) msg('检查失败，请检查网络或重新登录',false); }
}
async function applyWorkbenchUpdate(rollback=false){
  if(wbSwitching) return;
  wbSwitching = true;
  const buttons = ['ver-upd','ver-upd-about','wb-restore'].map(id=>$(id)).filter(Boolean);
  const labels = buttons.map(el=>el.textContent);
  buttons.forEach(el=>{ el.disabled=true; el.textContent=rollback?'正在恢复…':'正在下载并验证…'; });
  try{
    const d = await post(rollback?'/api/workbench-rollback':'/api/workbench-update',
                         rollback?{}:{version:WB_UPD?.latest});
    if(!d?.ok) throw new Error(d?.error || '更新失败');
    if(d.already){ msg('当前已是最新版本',true); return; }
    if(!d.latest || !d.old_pid) throw new Error('未收到可以核验的版本和进程号');
    buttons.forEach(el=>el.textContent='正在验证新进程…');
    const until=Date.now()+135000;
    let pid=null, count=0;
    while(Date.now()<until){
      await new Promise(r=>setTimeout(r,1000));
      const ctl=new AbortController(), timer=setTimeout(()=>ctl.abort(),2500);
      let h;
      try { h=await getJSON('/api/health',{signal:ctl.signal,cache:'no-store'}); }
      catch(e){ count=0; continue; } finally { clearTimeout(timer); }
      if(!h?.ok || !h.pid || h.pid===d.old_pid || h.updating){ count=0; continue; }
      count=pid===h.pid ? count+1 : 1; pid=h.pid;
      if(count<3) continue;
      if(h.version===d.latest){ location.reload(); return; }
      if(h.version===d.previous) throw new Error('切换失败，已恢复 v'+h.version+'。请刷新并重新登录。');
      throw new Error('实际启动版本与目标不符，请检查升级日志。');
    }
    throw new Error('未能确认升级结果，请检查 logs/workbench/update-start.log，勿重复更新。');
  }catch(e){ msg(String(e.message || e),false); }
  finally{
    wbSwitching=false;
    buttons.forEach((el,i)=>{ el.disabled=false; el.textContent=labels[i]; });
  }
}

(async function init(){
  try{
    const u = new URL(location.href);
    if(u.searchParams.has('_r')){ u.searchParams.delete('_r'); history.replaceState(null, '', u.toString()); }
  }catch(e){}
  applyTheme(themeAuto() ? (SYS_DARK && SYS_DARK.matches ? 'classic' : 'light') : lsGet('wb_theme', 'light'), false);
  syncThemeSwitch();
  if(location.hash === '#api'){ $('apibox').open = true; $('apibox')._touched = true; }
  const h = (location.hash || '').replace('#','');
  const initial = h === 'performance' ? 'usage' : (h === 'monitor' || h === 'usage' || h === 'about') ? h : lsGet('wb_view', 'home');
  setView(initial, true);
  try{
    const health = await getJSON('/api/health');
    needsSetup = !!health.setup;
    if(health.version){
      const label = 'v ' + String(health.version).replace(/^[vV]\s*/, '');
      if($('ver')) $('ver').textContent = label;
      if($('ver-about')) $('ver-about').textContent = label;
    }
  }catch{}
  checkWorkbenchUpdate();
  try{ const d = await getJSON('/api/models'); CATALOG = d.models || []; }catch(e){ CATALOG = []; }
  await refreshContextResults();
  refreshCatalogSpeeds();
  setInterval(refreshContextResults, 30000);
  setInterval(async()=>{
    if(!CATALOG.some(model=>model.downloading_pct!=null)) return;
    try{
      CATALOG = (await getJSON('/api/models')).models;
      if(LAST) renderModels(LAST,true);
    }catch{}
  },30000);
  if(h==='performance' && VIEW==='usage') revealPerformance();
  // 自适应轮询：模型加载/生成时 2 秒，空闲时 5 秒；await 串行，慢请求不堆叠
  let pollDelay = 2000;
  async function scheduleTick(){ await tick(); pollDelay = (LAST && (LAST.servers || []).some(r => !r.ready)) ? 2000 : 5000; setTimeout(scheduleTick, pollDelay); }
  scheduleTick();
})();
