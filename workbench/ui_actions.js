/* ---------- 全局点击：操作 + 卡片配置 ---------- */
document.addEventListener('click', async e=>{
  // 模型卡片内的配置按钮（上下文 / 多模态 / GPU）
  const cb = e.target.closest('[data-cfg]');
  if(cb){
    const m = CATALOG.find(x=>x.id === cb.dataset.id);
    if(!m) return;
    const cfg = cfgOf(m);
    const kind = cb.dataset.cfg;
    if(kind === 'ctx'){
      cfg.ctx = cb.dataset.val;
    } else if(kind === 'mod'){
      const key = cb.dataset.val, i = cfg.mods.indexOf(key);
      if(i >= 0) cfg.mods.splice(i, 1); else cfg.mods.push(key);
    } else if(kind === 'gpu'){
      const selection = gpuPolicy(m,cfg);
      if(selection.required.includes(Number(cb.dataset.val))) return;
      cfg.gpus = selection.gpus;
      const idx = Number(cb.dataset.val), i = cfg.gpus.indexOf(idx);
      if(i >= 0){
        cfg.gpus.splice(i, 1);
      } else {
        cfg.gpus.push(idx);
      }
      cfg.gpus.sort((a,b)=>a-b);
    }
    saveCfg();
    if(LAST) renderModels(LAST, true);
    return;
  }

  const b = e.target.closest('button[data-act]');
  if(!b) return;
  const act = b.dataset.act;
  if(act === 'model-group'){
    const key = b.dataset.group;
    GROUP_USER.set(key, b.getAttribute('aria-expanded') !== 'true');
    if(LAST) renderModels(LAST, true);
    return;
  }
  if(act === 'gpu-procs'){
    const gpu = (LAST?.gpus || []).find(item=>item.index === Number(b.dataset.index));
    const runs = LAST?.servers || [];
    const rows = (LAST?.gpu_procs || []).filter(item=>gpu && item.uuid===gpu.uuid && !runs.some(run=>run.pid===item.pid));
    rows.sort((a,c)=>(a.name||'').localeCompare(c.name||'') || a.pid-c.pid);
    $('gpu-procs-title').textContent = 'GPU '+(gpu?gpu.index:'')+' 其他 CUDA 进程';
    $('gpu-procs-list').replaceChildren(...(rows.length ? rows.map(item=>{
      const li = document.createElement('li');
      const name = (item.name || '').split(/[\\/]/).pop() || '未知进程';
      const left = document.createElement('span');
      left.textContent = name;
      const pid = document.createElement('small');
      pid.textContent = 'PID '+item.pid+(item.mem_mib ? ' · '+Math.round(item.mem_mib)+' MiB' : '');
      left.appendChild(pid);
      li.appendChild(left);
      return li;
    }) : [Object.assign(document.createElement('li'), {textContent:'没有其他 CUDA 进程'})]));
    $('gpu-procs').showModal();
    return;
  }
  if(act === 'theme-auto') return;
  if(act === 'copy'){ copy(b.dataset.copy || ''); return; }
  if(act === 'models-refresh'){
    b.disabled=true; b.setAttribute('aria-busy','true');
    try {
      const d=await post('/api/models/edit',{action:'refresh'});
      if(!d.ok) throw new Error(d.error || '刷新失败');
      CATALOG=d.models; if(LAST) renderModels(LAST,true);
      msg(d.msg,true);
    } catch(err){ msg(err.message,false); }
    finally { b.disabled=false; b.removeAttribute('aria-busy'); }
    return;
  }
  if(act === 'models-edit-toggle'){
    EDIT_MODE = !EDIT_MODE;
    const bar = $('models-editbar');
    if(bar){
      bar.classList.toggle('editing', EDIT_MODE);
      const eb = $('models-edit-btn');
      if(eb){ eb.textContent = EDIT_MODE ? '完成' : '编辑'; eb.setAttribute('aria-pressed', String(EDIT_MODE)); }
    }
    if(LAST) renderModels(LAST, true);
    return;
  }
  if(act === 'models-add-open'){ openAddDlg(); return; }
  if(act === 'model-del'){
    const mm = CATALOG.find(x=>x.id === b.dataset.id);
    if(!mm) return;
    if(!EDIT_MODE) return;
    b.disabled = true;
    try{
      const plan=await post('/api/models/edit',{action:'preview-remove',id:mm.id});
      if(!plan.ok) throw new Error(plan.error || '无法获取文件列表');
      if(!confirm('永久删除「'+mm.name+'」的以下文件？\n\n'+plan.files.join('\n')+'\n\n共用文件会保留。删除后无法撤销。')) return;
      const d=await post('/api/models/edit',{action:'remove',id:mm.id,stamp:plan.stamp});
      if(d.models){ CATALOG=d.models; if(LAST) renderModels(LAST,true); }
      msg(d.msg || d.error,!!d.ok);
    }catch(err){ msg(err.message,false); }
    finally { b.disabled=false; }
    return;
  }
  if(act === 'token-reset'){
    const dlg = $('tokdlg');
    dlg.hidden = false;
    $('token-new').value = '';
    setTimeout(()=> $('token-new').focus(), 50);
    return;
  }
  if(act === 'models-dir-pick'){
    await openDirPicker();
    return;
  }
  if(act === 'eng-act'){
    const eng = b.dataset.engine, op = b.dataset.op;
    if(op==='rollback'){ explainRollback(eng); return; }
    if(op === 'install' && !confirm('从官方源下载并安装 '+eng+'？安装脚本与日志会保存在 logs\\engines\\ 供审计。')) return;
    if(op === 'update' && !confirm(eng === 'dspine'
      ? '编译并运行社区分支 '+ENGINES.dspine.latest.slice(0,7)+'？请先停止模型。\n新旧版各跑三轮编程测速。通过校验且速度下降不超过 5% 时自动切换，保留上一版。'
      : eng === 'llamacpp'
      ? '从官方源下载最新 llama.cpp CUDA 12.4 构建并切换到新引擎目录？\n当前运行中的模型不受影响，下次启动生效。'
      : eng==='strata'?'更新 Strata？官方更新程序可能停止并重新启动正在运行的 Strata 模型。':'更新 Magnitude？')) return;
    b.disabled = true;
    try{
      const st = await runEngineAction(eng,op);
      const label = {check:'检查',install:'安装',update:'更新',rollback:'回退'}[op];
      if(op==='check'){
        const ver=eng==='dspine'?st.latest?.slice(0,7):st.shape_upgrade||st.latest;
        msg(ENG_LABEL[eng]+' 已刷新 · '+(hasUpgrade(eng,st)?'发现新版本 '+ver:ver?'已是最新版本':'未取得最新版本号'),true);
      }else msg(eng+' '+label+'完成'+(st?.version ? ' · '+st.version : ''),true);
    }catch(err){ msg(eng+' · '+err.message, false); }
    b.disabled = false;
    return;
  }
  if(act === 'eng-clean-engine'){ await previewCleanup(b.dataset.engine); return; }
  if(act === 'eng-log' || act === 'eng-script'){
    const eng = b.dataset.engine;
    const box = $('englogbox'); box.open = true;
    $('englog-actions').innerHTML = '<button class="mini" data-act="eng-log" data-engine="'+esc(eng)+'" type="button">安装/更新日志</button>' +
      '<button class="mini" data-act="eng-script" data-engine="'+esc(eng)+'" type="button">'+(eng==='dspine'?'本地编译脚本':'官方安装脚本')+'</button>' +
      '<span class="muted" style="margin-left:8px">'+esc(eng)+'</span>';
    $('englogtext').textContent = '读取中…';
    try{
      const u = act === 'eng-log' ? '/api/engines/log?engine=' : '/api/engines/script?engine=';
      const log = $('englogtext');
      log.textContent = await getJSON(u + encodeURIComponent(eng));
      log.scrollTop = act === 'eng-log' ? log.scrollHeight : 0;
      box.scrollIntoView({block:'nearest'});
    }catch(err){ $('englogtext').textContent = '读取失败：'+err.message; }
    return;
  }
  if(act === 'stopgpu' || act === 'stopall'){
    const gi = Number(b.dataset.gpu);
    const gpuKnown = Number.isFinite(gi);
    if(!confirm(gpuKnown ? ('停止 GPU '+gi+' 上的模型？正在进行的请求会中断。') : '停止全部运行中的模型？正在进行的请求会中断。')) return;
    b.disabled = true;
    try{
      const runs = (LAST && LAST.servers) || [];
      const targets = gpuKnown ? runs.filter(r => runGpuIndexes(r).includes(gi)) : runs;
      if(!targets.length) msg('该显卡上没有运行中的模型', false);
      for(const r of targets){
        const d = await post('/api/stop', {pid:r.pid});
        msg(d.msg || d.error || '操作完成', !!d.ok);
      }
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.disabled = false;
    setTimeout(tick, 700);
    return;
  }

  const m = CATALOG.find(x=>x.id === b.dataset.id);
  if(act === 'stop'){
    if(!confirm('停止 '+(b.dataset.name || '当前模型')+'？正在进行的请求会中断。')) return;
    b.disabled = true;
    const old = b.textContent; b.textContent = '停止中…';
    try{
      const d = await post('/api/stop', {pid:Number(b.dataset.pid)});
      msg(d.msg || d.error || '操作完成', !!d.ok);
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.textContent = old; b.disabled = false;
    setTimeout(tick, 700);
    return;
  }

  if(!m) return;
  const cfg = gpuPolicy(m,cfgOf(m));
  const ctx = m.ctx_selectable ? cfg.ctx : ctxDefaultOf(m);
  const vision = cfg.mods.indexOf('vision') >= 0;
  const gpu = gpuModeOf(cfg);
  const draftN = m.has_draft ? cfg.draft_n_max : undefined;

  async function stopByEngine(curRun){
    if(!confirm('停止 ' + m.name + '？正在进行的请求会中断。')) return;
    b.disabled = true;
    try{
      const d = await post('/api/stop', {pid:Number(curRun.pid)});
      msg(d.msg || d.error || '操作完成', !!d.ok);
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.disabled = false;
    setTimeout(tick, 700);
  }

  if(act === 'start'){
    const curRun = ((LAST && LAST.servers) || []).find(x=>x.id === m.id);
    if(curRun && curRun.engine === 'llamacpp'){ await stopByEngine(curRun); return; }
    if(curRun){
      if(!confirm('切换到 '+engineName('llamacpp',m.id)+' 引擎启动 ' + m.name + '？\n\n会先停止当前实例（包括另一张显卡上的模型），然后按本卡片选择的上下文 / 多模态 / GPU 启动。')) return;
      b.disabled = true;
      const old = b.textContent; b.textContent = '…';
      try{
        const d = await post('/api/switch', {id:m.id, gpu:gpu, ctx:ctx, vision:vision, engine:'llamacpp', draft_n_max:draftN});
        msg(d.msg || d.error || '操作完成', !!d.ok);
      }catch(err){ msg('请求失败：' + err.message, false); }
      b.textContent = old; b.disabled = false;
      setTimeout(tick, 700);
      return;
    }
    if(gpu !== 'both' && m.ctx_selectable && ctx === '1024'){
      if(!confirm('1M 上下文的 KV 缓存约 10 GiB（q8_0），加上权重约 21 GiB，单显卡放不下。\n建议勾选双卡后再启动。仍要继续？')) return;
    }
    if(gpu !== 'both'){
      const idx = Number(String(gpu).replace('cuda', ''));
      const g = ((LAST && LAST.gpus) || []).find(x=>x.index === idx);
      if(g && !qwen4FitsSingle(m,g,CTX_PRESETS[ctx]) && toMiB(m.weight_bytes || m.size_bytes) > g.mem_total * 0.9){
        const ok = confirm('所选显卡显存 '+mib2gib(g.mem_total)+'，模型权重 '+mib2gib(toMiB(m.weight_bytes || m.size_bytes))+'。\n单卡放不下，会大量卸载到 CPU 或直接加载失败。\n仍要继续？');
        if(!ok) return;
      }
    }
    b.disabled = true;
    const old = b.textContent; b.textContent = '启动中…';
    try{
      const d = await post('/api/start', {id:m.id, gpu:gpu, ctx:ctx, vision:vision, engine:'llamacpp', draft_n_max:draftN});
      msg(d.msg || d.error || '操作完成', !!d.ok);
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.textContent = old; b.disabled = false;
    setTimeout(tick, 700);
    return;
  }

  if(act === 'strata'){
    const curS = ((LAST && LAST.servers) || []).find(x=>x.id === m.id);
    if(curS && curS.engine === 'strata'){ await stopByEngine(curS); return; }
    const sure = confirm('用 Strata 引擎启动 ' + m.name + '？\n\n' +
      '· 固定占用两张显卡（会先停止占卡的实例，包括副卡上的翻译模型）\n' +
      '· 上下文 ' + ctxLabelOf(m, cfg) +
      '，多模态 ' + (vision ? '视觉开' : '视觉关') + '\n' +
      '· 首次就绪约 3–5 分钟');
    if(!sure) return;
    b.disabled = true;
    const old = b.textContent; b.textContent = '…';
    try{
      const d = await post('/api/switch', {id:m.id, gpu:'both', ctx:ctx, vision:vision, engine:'strata'});
      msg((d.msg || d.error || '操作完成') + (d.ok ? '（首启约 3–5 分钟就绪）' : ''), !!d.ok);
      // Strata 自带专属页面：启动成功后自动打开（?wb= 防浏览器沿用旧 llama.cpp 页面缓存）
      if(d.ok && d.web_ui){ try{ window.open(d.web_ui, '_blank'); }catch(e2){} }
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.textContent = old; b.disabled = false;
    setTimeout(tick, 700);
  }

  if(act === 'magnitude'){
    const curM = ((LAST && LAST.servers) || []).find(x=>x.id === m.id);
    if(curM && curM.engine === 'magnitude'){ await stopByEngine(curM); return; }
    const sure = confirm('用 Magnitude 引擎启动 ' + m.name + '？\n\n' +
      '· Magnitude 会自动占用两张显卡（会先停止其他正在运行的实例）\n' +
      '· 上下文 / 多模态 / GPU 由 Magnitude 自动配置（最高 1M，视觉自动开启）\n' +
      '· 首次加载需要编译内核，可能数分钟；之后加载会快很多');
    if(!sure) return;
    b.disabled = true;
    const old = b.textContent; b.textContent = '…';
    try{
      const d = await post('/api/switch', {id:m.id, gpu:'both', ctx:ctx, vision:true, engine:'magnitude'});
      msg((d.msg || d.error || '操作完成'), !!d.ok);
    }catch(err){ msg('请求失败：' + err.message, false); }
    b.textContent = old; b.disabled = false;
    setTimeout(tick, 700);
  }
});

/* ---------- 上下文滑块：拖动 / 点击 / 键盘（只停在模型支持的档位） ---------- */
document.addEventListener('pointerdown', e=>{
  const tr = e.target.closest('.ctxtrack');
  if(!tr || tr.classList.contains('locked')) return;
  const sl = tr.closest('.ctxslider');
  if(!sl || sl.dataset.slide !== '1') return;
  const inner = tr.querySelector('.ctxinner');
  const opts = (sl.dataset.opts || '').split(',').filter(k=>CTX_MAP[k]);
  if(!inner || opts.length <= 1) return;
  e.preventDefault();
  CTX_DRAG = true;
  try{ tr.setPointerCapture(e.pointerId); }catch(_){}
  const paintAt = ev=>{
    const r = inner.getBoundingClientRect();
    if(r.width <= 0) return;
    let x = (ev.clientX - r.left) / r.width;
    x = Math.max(0, Math.min(1, x));
    const idx = Math.round(x * (CTX_STOPS.length - 1));
    const key = ctxNearestAllowed(opts, idx);
    if(sl.dataset.cur !== key){ sl.dataset.cur = key; paintCtx(sl, key); }
  };
  const end = ()=>{
    document.removeEventListener('pointermove', paintAt);
    document.removeEventListener('pointerup', end);
    document.removeEventListener('pointercancel', end);
    CTX_DRAG = false;
    const m = CATALOG.find(x=>x.id === sl.dataset.id);
    if(m && sl.dataset.cur){
      const cfg = cfgOf(m); cfg.ctx = sl.dataset.cur; saveCfg();
    }
    if(LAST) renderModels(LAST, true);
  };
  document.addEventListener('pointermove', paintAt);
  document.addEventListener('pointerup', end);
  document.addEventListener('pointercancel', end);
  paintAt(e);
});

document.addEventListener('keydown', e=>{
  const tr = e.target && e.target.closest && e.target.closest('.ctxtrack');
  if(!tr || tr.classList.contains('locked')) return;
  const sl = tr.closest('.ctxslider');
  if(!sl || sl.dataset.slide !== '1') return;
  const opts = (sl.dataset.opts || '').split(',').filter(k=>CTX_MAP[k]);
  const curI = opts.indexOf(sl.dataset.cur);
  let ni = -1;
  if(e.key === 'ArrowRight' || e.key === 'ArrowUp') ni = Math.min(opts.length - 1, curI + 1);
  else if(e.key === 'ArrowLeft' || e.key === 'ArrowDown') ni = Math.max(0, curI - 1);
  else if(e.key === 'Home') ni = 0;
  else if(e.key === 'End') ni = opts.length - 1;
  if(ni < 0 || ni === curI) return;
  e.preventDefault();
  const m = CATALOG.find(x=>x.id === sl.dataset.id);
  if(!m) return;
  const cfg = cfgOf(m); cfg.ctx = opts[ni]; saveCfg();
  if(LAST) renderModels(LAST, true);
  requestAnimationFrame(()=>{
    const el = document.querySelector('.ctxslider[data-id="'+m.id+'"] .ctxtrack');
    if(el) el.focus();
  });
});

document.addEventListener('pointerdown', e=>{
  const tr = e.target.closest('.drafttrack');
  if(!tr) return;
  const sl = tr.closest('.draftslider');
  if(!sl || sl.dataset.slide !== '1') return;
  const inner = tr.querySelector('.ctxinner');
  if(!inner) return;
  e.preventDefault();
  DRAFT_DRAG = true;
  try{ tr.setPointerCapture(e.pointerId); }catch(_){}
  const paintAt = ev=>{
    const r = inner.getBoundingClientRect();
    if(r.width <= 0) return;
    let x = (ev.clientX - r.left) / r.width;
    x = Math.max(0, Math.min(1, x));
    const min = Number(sl.dataset.min), max = Number(sl.dataset.max);
    const v = Math.round(min + x * (max - min));
    if(sl.dataset.cur !== String(v)){ sl.dataset.cur = String(v); paintDraft(sl, v); }
  };
  const end = ()=>{
    document.removeEventListener('pointermove', paintAt);
    document.removeEventListener('pointerup', end);
    document.removeEventListener('pointercancel', end);
    DRAFT_DRAG = false;
    const m = CATALOG.find(x=>x.id === sl.dataset.id);
    if(m && sl.dataset.cur){
      const cfg = cfgOf(m); cfg.draft_n_max = Number(sl.dataset.cur); saveCfg();
    }
    if(LAST) renderModels(LAST, true);
  };
  document.addEventListener('pointermove', paintAt);
  document.addEventListener('pointerup', end);
  document.addEventListener('pointercancel', end);
  paintAt(e);
});

document.addEventListener('keydown', e=>{
  const tr = e.target && e.target.closest ? e.target.closest('.drafttrack') : null;
  if(!tr) return;
  const sl = tr.closest('.draftslider');
  if(!sl || sl.dataset.slide !== '1') return;
  const min = Number(sl.dataset.min), max = Number(sl.dataset.max);
  const cur = Number(sl.dataset.cur);
  let nv = -1;
  if(e.key === 'ArrowRight' || e.key === 'ArrowUp') nv = Math.min(max, cur + 1);
  else if(e.key === 'ArrowLeft' || e.key === 'ArrowDown') nv = Math.max(min, cur - 1);
  else if(e.key === 'Home') nv = min;
  else if(e.key === 'End') nv = max;
  if(nv < 0 || nv === cur) return;
  e.preventDefault();
  const m = CATALOG.find(x=>x.id === sl.dataset.id);
  if(!m) return;
  const cfg = cfgOf(m); cfg.draft_n_max = nv; saveCfg();
  if(LAST) renderModels(LAST, true);
  requestAnimationFrame(()=>{
    const el = document.querySelector('.draftslider[data-id="'+m.id+'"] .drafttrack');
    if(el) el.focus();
  });
});
