/* ---------- 关于页 ---------- */
function factsHtml(rows){
  return rows.map(([k,v])=>'<dt>'+esc(k)+'</dt><dd>'+v+'</dd>').join('');
}
function copyLine(url){
  return '<code>'+esc(url)+'</code> <button class="mini" data-act="copy" data-copy="'+esc(url)+'" type="button">复制</button>';
}
function renderOverviewCard(s){
  const el = $('eng-overview'); if(!el) return;
  if(!s || !s.sys){
    el.innerHTML = '<dl class="facts">' +
      factsHtml([['状态', '<span class="muted">读取中…</span>']]) + '</dl>';
    return;
  }
  const sy = s.sys;
  const cores = (sy.cpu_phys && sy.cpu_logical) ? ' · ' + esc(sy.cpu_phys) + ' 核 / ' + esc(sy.cpu_logical) + ' 线程'
    : (sy.cpu_logical ? ' · ' + esc(sy.cpu_logical) + ' 线程' : '');
  const mem = sy.mem_total ? '已用 ' + gib(sy.mem_used) + ' / 共 ' + gib(sy.mem_total) + ' · ' + esc(sy.mem_pct) + '%'
    : '<span class="muted">未知</span>';
  const facts = [
    ['处理器', esc(sy.cpu) + cores],
    ['内存占用', mem],
    ['主板型号', esc(sy.board || sy.platform || '未知')],
  ];
  const disks = new Map((sy.disks || []).map(d=>[d.root.charAt(0).toUpperCase(),d]));
  const letters = [...new Set(['C','D','F',...disks.keys()])];
  el.innerHTML = letters.map((letter,i)=>{
      const d = disks.get(letter);
      const info = facts[i] ? '<dl class="facts">'+factsHtml([facts[i]])+'</dl>' : '';
      const bar = d ? gpuBar(letter + ' | ' + (d.used / 1073741824).toFixed(1) + ' / ' +
        (d.total / 1073741824).toFixed(1) + ' GiB | 剩 ' + gib(d.free),
        d.pct + '%', d.pct, null, 'gbar-mem') : '';
      return '<div class="overview-row">'+info+bar+'</div>';
    }).join('');
}

function renderAbout(s){
  const tokEl = $('about-token');
  if(tokEl) tokEl.innerHTML = factsHtml([
    ['当前状态', s.access_custom
      ? '<span style="color:var(--ok)">自定义口令</span>'
      : '<span style="color:var(--warn)">待设置</span>'],
    ['作用范围', '工作台页面与全部管理接口；模型推理接口（8080–8085）不受影响']]);
  const trm = $('token-reset-meta');
  if(trm){
    const td = (s.access_token_updated || '').slice(0,10);
    trm.textContent = '上次重置 ' + (td ? td.replace(/-/g,' ') : '—');
  }

  renderOverviewCard(s);
  const apiRows = [];
  const wb = location.protocol === 'file:' ? 'http://127.0.0.1:' + (s.workbench_port || 8090) + '/' : location.origin + '/';
  apiRows.push(['工作台', '<div class="fline">本机 '+copyLine(wb)+'</div><div class="fline">局域网 '+copyLine(s.web_ui_lan || '')+'</div>']);
  const strataRuns = (s.servers || []).filter(r => r.engine === 'strata' && r.port);
  const strataHtml = strataRuns.length
    ? strataRuns.map(r => {
        const local = 'http://127.0.0.1:'+r.port+'/';
        const lan = 'http://'+(s.lan_ip||'127.0.0.1')+':'+r.port+'/';
        return '<div class="fline">本机专属页面 '+copyLine(local)+'</div>' +
          '<div class="fline">局域网专属页面 '+copyLine(lan)+'</div>';
      }).join('')
    : '<div class="fline">用 Strata 启动后，专属页面在该实例端口，例如 http://127.0.0.1:端口/</div>';
  apiRows.push(['Strata', strataHtml]);
  if(s.magnitude_ok){
    const mp = s.magnitude_port || 10100;
    apiRows.push(['Magnitude', '<div class="fline">控制台 '+copyLine('http://127.0.0.1:'+mp+'/')+'</div>' +
      '<div class="fline">本机 API '+copyLine('http://127.0.0.1:'+mp+'/inference/v1')+'</div>' +
      '<div class="fline">局域网 API '+copyLine('http://'+(s.lan_ip||'127.0.0.1')+':'+mp+'/inference/v1')+'（需带 Bearer 密钥）</div>']);
  }
  $('about-api').innerHTML = factsHtml(apiRows);
  renderEngineCards();
}

/* ---------- 引擎卡片 / 模型库路径 ---------- */
function engBadge(st){
  if(!st.installed) return '<span class="badge b-warn">未安装</span>';
  if(st.env_ready) return '<span class="badge b-ok">已安装 · 环境就绪</span>';
  return '<span class="badge b-warn">已安装 · 环境待配置</span>';
}
function engJobHtml(job){
  if(!job || job.state !== 'error') return '';
  const busy = job.state === 'running' || job.state === 'queued';
  return '<div class="hint" style="margin:10px 0 0">' +
    (busy ? '<span class="badge b-warn">进行中</span> ' : '<span class="badge b-bad">失败</span> ') +
    esc(job.phase || job.op || '') + (job.msg ? ' · ' + esc(job.msg) : '') +
    ' <button class="mini" data-act="eng-log" data-engine="'+esc(job.engine||'')+'" type="button">查看日志</button>' +
    '</div>';
}
function storageHtml(st){
  const s=st.storage;
  if(!s) return '统计中…';
  const fields=[['current','当前版本'],['protected','受保护'],['removable','可清理'],['other','其他文件']];
  return '<b title="共享文件只计一次，不含模型和日志">'+esc(s.total)+'</b>'+(s.incomplete?' · 部分文件无法读取':'')+
    '<div class="storage-detail">'+fields.filter(([key])=>key!=='other'||s.bytes.other).map(([key,label])=>
      '<span>'+label+' '+esc(s[key])+'</span>').join('')+'</div>'+
    (st.size_note?'<small>'+esc(st.size_note)+'</small>':'');
}
function hasUpgrade(key, st){
  if(key==='strata' && st.installed && st.check_ok && st.shape_upgrade) return true;
  if(!st.installed || !st.latest || st.runtime_override) return false;
  if(key==='dspine') return !!st.commit && !st.latest.startsWith(st.commit);
  if(!st.check_ok) return false;
  const ver=x=>String(x||'').replace(/^b/,'').split('.').map(Number);
  const a=ver(st.latest), b=ver(st.version);
  if(!st.version || [...a,...b].some(x=>!Number.isFinite(x))) return false;
  for(let i=0;i<Math.max(a.length,b.length);i++){
    const diff=(a[i]||0)-(b[i]||0); if(diff) return diff>0;
  }
  return false;
}
function versionAction(key,st,job,busy){
  if(busy){
    const pct=Number.isFinite(job.percent)?Math.max(0,Math.min(100,job.percent)):null;
    const seconds=Math.max(0,Math.floor(Date.now()/1000-job.started));
    return '<span class="version-state" role="status">'+esc(job.phase||'准备中')+
      (job.op==='check'?'':' <progress aria-label="任务进度" max="100" '+(pct==null?'':'value="'+pct+'"')+'></progress>')+
      (pct==null?' '+seconds+' 秒':' '+pct+'%')+'</span>';
  }
  if(job?.state==='error' && !hasUpgrade(key,st)) return '<span class="version-state" style="color:var(--bad)">'+({check:'检查',update:'更新',rollback:'回退',install:'安装'}[job.op]||'操作')+'失败</span>';
  if(hasUpgrade(key,st))
    return '<button type="button" class="version-link" data-act="eng-act" data-engine="'+key+'" data-op="update">更新</button>';
  if(job?.state==='done' && ['update','rollback'].includes(job.op) && Date.now()/1000-job.ended<45)
    return '<span class="version-state">'+(job.op==='rollback'?'已回退':'更新完成')+'</span>';
  return '';
}
function renderEngCard(id, title, key, st){
  const el = $(id); if(!el) return;
  const job = (ENGINES && ENGINES.jobs) ? ENGINES.jobs[key] : null;
  const busy = !!(job && (job.state === 'running' || job.state === 'queued'));
  const upd = hasUpgrade(key,st);
  let latestHtml = '—';
  if(st.installed){
    const latestVer = st.latest || st.version || '—';
    const badge = st.runtime_override ? '<span class="badge b-warn">WB_RUNTIME 覆盖</span>'
      : upd ? '<span class="badge b-warn">可更新</span>'
      : st.check_ok ? '<span class="badge b-ok">已是最新</span>'
      : '<span class="badge b-bad" title="'+esc(st.check_text || '')+'">检查失败</span>';
    latestHtml = esc(latestVer) + ' ' + badge;
  }
  const rows = [
    ['运行状态', engBadge(st) + (st.service_up ? ' <span class="badge b-ok">服务运行中</span>' : '')],
    ['已装版本', (st.version ? esc(st.version) : '—') + versionAction(key,st,job,busy) +
      (st.version_extra?' <span class="muted">/ '+esc(st.version_extra)+'</span>':'') +
      (st.engine_version?' <span class="muted">· 推理 '+esc(st.engine_version)+'</span>':'')],
    key === 'dspine' ? ['分支版本', !st.latest ? '未检查 · 独立更新' :
      esc(st.latest.slice(0,7)) + (st.commit && st.latest.startsWith(st.commit) ? ' · 已是最新' : ' · 可编译验证')] : ['最新版本', latestHtml],
    ['总占用', storageHtml(st)],
    ['安装路径', st.installed ? '<code>'+esc(st.path)+'</code>' : '—'],
  ];
  if(key === 'dspine'){
    rows.push(['模型文件', 'Qwen3.8-27B · '+esc(st.models || 0)+' / '+esc(st.total || 2)+' · 草稿'+(st.draft_ready?'就绪':'缺失')]);
  } else if(key === 'llamacpp'){
    rows.push(['引擎模式', 'GPU ' + esc((st.gpu_modes || []).join(' / ')) + ' · 模型条目 ' + esc(st.models || 0)]);
  } else {
    rows.push([key === 'strata' ? '配置模板' : '配置文件',
      st.installed ? ((key === 'strata' ? st.template_ok : st.config_ok)
        ? '<span style="color:var(--theme)">就绪</span>' : '<span style="color:var(--warn)">待生成</span>')
        + ' · <code>'+esc(key === 'strata' ? st.template : st.config)+'</code>' : '—']);
  }
  if(st.hints && st.hints.length) rows.push(['提示信息', st.hints.map(esc).join('<br>')]);
  const action=(op,label,off=false,hint='')=>'<button type="button" class="mini" data-act="eng-act" data-engine="'+key+'" data-op="'+op+'" title="'+esc(hint)+'" '+(busy||off?'disabled':'')+'>'+label+'</button>';
  const install=!st.installed && ['strata','magnitude'].includes(key);
  let acts=install?action('install','一键安装'):'';
  acts+=action('rollback','回退',false,st.rollback?'查看回退说明':(st.rollback_reason||'没有可用的上一版'));
  acts+='<button class="mini" data-act="eng-log" data-engine="'+key+'" type="button">'+(install?'安装日志':'更新日志')+'</button>';
  if(key==='dspine') acts+='<a class="mini" href="https://github.com/Ajay9o9/llama.cpp/tree/dspine" target="_blank" rel="noopener noreferrer">分支源码</a>';
  acts+='<button class="mini" data-act="eng-clean-engine" data-engine="'+key+'" type="button" '+(busy?'disabled':'')+'>清理旧版本</button>';
  const refreshing=busy && job.op==='check';
  const hint=refreshing?'正在刷新 '+title:'刷新 '+title+' 数据并检查新版本';
  const refresh='<button type="button" class="engine-refresh" data-act="eng-act" data-op="check" data-engine="'+key+'" title="'+esc(hint)+'" aria-label="'+esc(hint)+'" aria-busy="'+refreshing+'" '+(busy?'disabled':'')+'>'+
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 10a8 8 0 0 0-13.7-3.7L4 9m0 0h5M4 9V4M4 14a8 8 0 0 0 13.7 3.7L20 15m0 0h-5m5 0v5"/></svg></button>';
  el.innerHTML = '<div class="card-h"><span class="t">'+title+'</span><span class="s">'+
    (key === 'dspine' ? 'CUDA · 推测解码' : key === 'llamacpp' ? '随包部署' : (key === 'strata' ? '独立推理引擎' : '独立服务与模型管理'))+'</span>'+refresh+'</div>' +
    '<dl class="facts">'+factsHtml(rows)+'</dl>' +
    '<div class="eng-actions">'+acts+'</div>' + engJobHtml(job);
}
function renderModelsDirCard(){
  const d = ENGINES && ENGINES.models_dir; if(!d) return;
  const inp = $('models-dir-input');
  if(inp && inp.textContent !== d.path){ inp.textContent = d.path; inp.title = d.path; }
}
/* ---------- 模型库目录选择器 ---------- */
let PICK_PATH = '';
async function openDirPicker(){
  const d = ENGINES && ENGINES.models_dir;
  PICK_PATH = (d && d.path) || '';
  $('dirpicker').hidden = false;
  await loadDirPicker(PICK_PATH || 'root');
}
function closeDirPicker(){ $('dirpicker').hidden = true; }
async function loadDirPicker(path){
  const box = $('picker-list');
  box.innerHTML = '<div class="picker-empty">读取中…</div>';
  try{
    const d = await getJSON('/api/dir-browse?path=' + encodeURIComponent(path));
    if(!d.ok) throw new Error(d.error || '读取失败');
    PICK_PATH = d.path || '';
    $('picker-path').textContent = d.root ? '此电脑' : d.path;
    $('picker-up').disabled = !d.parent;
    $('picker-drives').innerHTML = (d.drives || []).map(v =>
      '<button class="mini' + (d.path.toUpperCase() === v.toUpperCase() ? ' on' : '') + '" data-drive="' + esc(v) + '" type="button">' + esc(v) + '</button>').join('');
    box.innerHTML = (d.dirs || []).length
      ? d.dirs.map(x => '<button class="picker-item" data-dir="' + esc(x.path) + '" type="button"><span class="pico">▸</span><span>' + esc(x.name) + '</span></button>').join('')
      : '<div class="picker-empty">' + (d.root ? '选择盘符' : '无子目录') + '</div>';
    $('picker-tip').textContent = d.root ? '选择盘符进入目录' : ((d.dirs || []).length + ' 个子目录 · ' + (d.files || 0) + ' 个文件');
    $('picker-ok').disabled = !PICK_PATH;
  }catch(err){
    box.innerHTML = '<div class="picker-empty">' + esc(err.message) + '</div>';
    $('picker-ok').disabled = true;
  }
}
document.addEventListener('click', async e=>{
  if(e.target.closest('#picker-close')){ closeDirPicker(); return; }
  const drv = e.target.closest('[data-drive]');
  if(drv){ await loadDirPicker(drv.dataset.drive); return; }
  const dir = e.target.closest('[data-dir]');
  if(dir){ await loadDirPicker(dir.dataset.dir); return; }
  if(e.target.closest('#picker-up')){
    const d = await getJSON('/api/dir-browse?path=' + encodeURIComponent(PICK_PATH || 'root'));
    if(d.ok && d.parent) await loadDirPicker(d.parent);
    return;
  }
  if(e.target.closest('#picker-ok')){
    if(!PICK_PATH) return;
    const b = $('picker-ok'); b.disabled = true;
    try{
      const d = await post('/api/models-dir', {path: PICK_PATH});
      msg(d.msg || d.error || '已保存', !!d.ok);
      if(d.ok){ closeDirPicker(); CATALOG=d.models || []; if(LAST) renderModels(LAST,true); await loadEngines(); setTimeout(tick, 300); }
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.disabled = false;
    return;
  }
  if(e.target === $('dirpicker')) closeDirPicker();
});
document.addEventListener('keydown', e=>{ if(e.key === 'Escape' && !$('dirpicker').hidden) closeDirPicker(); });

function renderEngineCards(){
  const sig = ENGINES ? JSON.stringify(ENGINES) : ('__' + (ENG_LOADING ? 'loading' : 'empty'));
  if(sig === ENG_SIG) return;
  ENG_SIG = sig;
  if(!ENGINES){
    const tip = ENG_LOADING ? '加载中…' : '读取失败，请刷新页面重试';
    const ph = '<div class="card-h"><span class="t">引擎信息</span></div><dl class="facts">' +
      factsHtml([['运行状态', '<span class="muted">'+tip+'</span>']]) + '</dl>';
    ['eng-llamacpp','eng-dspine','eng-strata','eng-magnitude'].forEach(id=>{
      const el = $(id); if(el) el.innerHTML = ph;
    });
    return;
  }
  renderModelsDirCard();
  renderEngCard('eng-llamacpp', 'llama.cpp', 'llamacpp', ENGINES.llamacpp || {});
  renderEngCard('eng-dspine', 'DSpine', 'dspine', ENGINES.dspine || {});
  renderEngCard('eng-strata', 'Strata', 'strata', ENGINES.strata || {});
  renderEngCard('eng-magnitude', 'Magnitude', 'magnitude', ENGINES.magnitude || {});
}
const ENG_LABEL={llamacpp:'llama.cpp',dspine:'DSpine',strata:'Strata',magnitude:'Magnitude'};
async function previewCleanup(engineKey){
  const dialog=$('clean-dialog'), items=$('clean-items'), note=$('clean-note');
  const close=$('clean-close'), apply=$('clean-apply');
  $('clean-title').textContent=engineKey ? '清理 '+(ENG_LABEL[engineKey]||engineKey)+' 旧版本' : '清理旧版本';
  const token=Symbol(); dialog.previewToken=token; apply.onclick=null;
  items.replaceChildren(); note.textContent='正在核对引擎版本…';
  close.disabled=false; close.textContent='取消'; apply.hidden=true; apply.disabled=false;
  close.onclick=()=>dialog.close();
  dialog.oncancel=e=>{ if(close.disabled) e.preventDefault(); };
  dialog.showModal();
  const request=async payload=>{
    try{ return await post('/api/engines/cleanup',engineKey ? {engine:engineKey,...payload} : payload); }
    catch(e){return {ok:false,error:e.message==='HTTP 404'?'请先重启工作台后端以启用清理功能。':e.message};}
  };
  const plan=await request({action:'preview'});
  if(!dialog.open || dialog.previewToken!==token) return;
  if(!plan.ok || !plan.storage){
    note.textContent=plan.error || '请刷新工作台后重试'; close.textContent='关闭'; return;
  }
  const s=plan.storage;
  const summary=document.createElement('div');
  summary.innerHTML='总占用 '+storageHtml({storage:s}); items.append(summary);
  if(ENGINES?.[engineKey]){
    Object.assign(ENGINES[engineKey],{storage:s,size:s.total,size_bytes:s.total_bytes});
    renderEngCard('eng-'+engineKey,ENG_LABEL[engineKey],engineKey,ENGINES[engineKey]);
  }
  const hint=document.createElement('small');
  hint.textContent='按文件大小统计，含启动器，不含模型和日志。共享文件只计一次，优先计入当前版本。'+
    (s.shared && s.shared!=='0 B'?'受保护版本中已去重 '+s.shared+'。':'');
  items.append(hint);
  function group(label,rows){
    if(!rows.length) return;
    const title=document.createElement('h3'); title.textContent=label; items.append(title);
    for(const row of rows){
      const el=document.createElement('div'); el.className='clean-item';
      const name=document.createElement('span'), size=document.createElement('b');
      name.textContent=row.name; size.textContent=row.size;
      const detail=row.folder_bytes>row.size_bytes?'目录大小 '+row.folder_size+'，右侧为去重后占用':'';
      for(const text of [row.reason,detail,row.path].filter(Boolean)){
        const line=document.createElement('small'); line.textContent=text; name.append(line);
      }
      el.append(name,size); items.append(el);
    }
  }
  group('可清理 · '+s.removable,plan.items);
  group('受保护 · '+s.protected,s.retained);
  if(s.bytes.other){
    const other=document.createElement('small'); other.textContent='其他文件包括安装记录、运行缓存和未确认用途的文件，清理时保留。'; items.append(other);
  }
  if(!plan.items.length){
    note.textContent=s.retained.length?'可释放 0 B。受保护的版本会保留。':'没有可清理的旧版本。';
    close.textContent='关闭'; return;
  }
  note.textContent='仅永久删除「可清理」下的文件。当前版本、受保护版本和模型均保留。';
  apply.textContent='确认删除 · '+plan.size; apply.hidden=false;
  apply.onclick=async()=>{
    close.disabled=apply.disabled=true; note.textContent='正在清理…';
    const result=await request({action:'delete',stamp:plan.stamp});
    apply.hidden=true; close.disabled=false; close.textContent='关闭';
    const summary=result.removed ? '已清理 '+result.removed.length+' 项 · '+result.size : '';
    note.textContent=[summary,result.error].filter(Boolean).join('\n');
    if(result.removed?.length){ items.replaceChildren(); await loadEngines(); }
  };
}
const enginePending=new Set();
function explainRollback(engine){
  const dialog=$('rollback-dialog'), st=ENGINES[engine], ok=$('rb-confirm');
  const target=st.rollback ? st.rollback_target : '';
  const current=engine==='strata'?st.engine_version:engine==='dspine'?st.commit:st.version;
  const label=engine==='strata'?'Strata · Q4 Lite 推理引擎':ENG_LABEL[engine];
  const notes={
    llamacpp:'切换工作台使用的 llama.cpp 运行时。已启动的实例不受影响，下次启动模型时生效。',
    dspine:'切换 DSpine 编译版本。已启动的实例不受影响，下次启动模型时生效。',
    strata:'仅切换 Q4 Lite 推理引擎，控制组件和启动器不变。请先停止使用该引擎的模型。',
    magnitude:'仅切换工作台使用的 Magnitude 版本。请先关闭 Magnitude 服务，系统安装的版本不变。'
  };
  $('rollback-title').textContent='回退 '+label;
  $('rb-current').textContent=current || '未检测到';
  $('rb-target').textContent=target ? (target==='base'?'初始版本':engine==='strata'?target.split('-')[0]:target) : '暂无可用版本';
  const lines=[notes[engine],'保留现有版本和模型文件，不会下载或删除模型。'];
  if(!target) lines.unshift((st.rollback_reason||'没有可用的上一版')+'，本次无法回退。');
  else lines.push('旧版可能不支持新版功能或配置。确认后开始切换。');
  $('rollback-notes').replaceChildren(...lines.map(t=>{const li=document.createElement('li');li.textContent=t;return li;}));
  ok.disabled=!target;
  $('rb-cancel').onclick=()=>dialog.close();
  ok.onclick=async()=>{
    if(!dialog.open || ok.disabled || !target) return;
    ok.disabled=true;
    const fresh=ENGINES[engine];
    if(fresh.rollback_target!==target || fresh.version!==st.version || fresh.engine_version!==st.engine_version || fresh.commit!==st.commit){
      dialog.close();msg('版本已变化，请重新查看回退说明',false);return;
    }
    dialog.close();
    try{ await runEngineAction(engine,'rollback',target); msg(label+' 已回退到 '+(target==='base'?'初始版本':target),true); }
    catch(err){msg(err.message,false);}
  };
  dialog.showModal();
}
async function runEngineAction(engine, op, target){
  if(enginePending.has(engine)) throw new Error('任务正在进行');
  enginePending.add(engine);
  if(op==='rollback' && !target){enginePending.delete(engine);throw new Error('请先确认目标版本');}
  try{
    const d=await post('/api/engines/action',{engine,op,target});
    if(!d.ok) throw new Error(d.error || '任务未启动');
    const deadline=Date.now()+(op==='check'?180000:7200000);
    while(Date.now()<deadline){
      const status=await getJSON('/api/engines/jobs');
      const job=status.jobs?.[engine];
      if(!job || job.op!==op) throw new Error('任务已变更，请查看日志');
      if(ENGINES){
        ENGINES.jobs=status.jobs;
        if(VIEW==='about') renderEngCard('eng-'+engine,ENG_LABEL[engine],engine,ENGINES[engine]);
      }
      if(op==='check' && (job.state==='done'||job.state==='error')){
        const fresh=await getJSON('/api/engines/card?engine='+encodeURIComponent(engine));
        if(!fresh.ok || !fresh[engine]) throw new Error(fresh.error||'刷新卡片失败');
        ENGINES[engine]=fresh[engine];
        lsSet('wb_engines_cache',JSON.stringify(ENGINES));
        if(VIEW==='about') renderEngCard('eng-'+engine,ENG_LABEL[engine],engine,ENGINES[engine]);
        if(job.state==='error') throw new Error(job.msg||'版本检查失败');
        return fresh[engine];
      }
      if(job.state==='error') throw new Error(job.msg || '执行失败，请查看日志');
      if(job.state==='done' && job.ok){
        const state=await loadEngines();
        if(!state) throw new Error('任务已结束，版本信息读取失败');
        return state[engine];
      }
      await new Promise(resolve=>setTimeout(resolve,1000));
    }
    throw new Error('等待超时，后台任务可能仍在运行，请查看日志');
  }finally{ enginePending.delete(engine); }
}
let branchChecked=false;
async function loadEngines(){
  ENG_LOADING = true;
  let result = null;
  if(!ENGINES && VIEW === 'about') renderEngineCards();
  try{
    const d = await getJSON('/api/engines');
    if(d && d.ok !== false){ result = ENGINES = d; lsSet('wb_engines_cache', JSON.stringify(d)); }
  }catch(e){}
  ENG_LOADING = false;
  if(VIEW === 'about'){
    renderEngineCards();
    if(!branchChecked && result?.dspine?.installed && !result.dspine.latest && !result.jobs?.dspine && !enginePending.size){
      branchChecked=true;
      runEngineAction('dspine','check').catch(()=>{});
    }
  }
  return result;
}
