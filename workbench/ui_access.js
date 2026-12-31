(function(){
  const mask = document.getElementById('tokmask');
  let GATE_SHOWN = false;
  window.showTokenGate = function(bad){
    if(GATE_SHOWN) return;          // 已弹出不重复弹、不清空输入
    GATE_SHOWN = true;
    document.getElementById('tokmsg').textContent = needsSetup ?
      '首次使用，请在本机设置 12–128 个字符的口令。' : '请输入工作台访问口令。';
    $('tok-heading').textContent=needsSetup?'设置工作台口令':'工作台访问口令';
    $('tok-repeat').hidden=!needsSetup;
    $('tok-repeat').value='';
    $('tokinput').autocomplete=needsSetup?'new-password':'current-password';
    $('tokok').textContent=needsSetup?'设置并进入':'进入';
    mask.hidden = false;
    const inp = document.getElementById('tokinput');
    inp.value = '';
    setTimeout(()=>inp.focus(), 50);
  };
  window.tokenGateOpen = function(){ return GATE_SHOWN && !mask.hidden; };
  async function submit(){
    if(location.protocol !== 'https:' && !['127.0.0.1','localhost','[::1]'].includes(location.hostname)){
      $('tokmsg').textContent='局域网登录需使用 HTTPS，请在服务器本机或 HTTPS 地址打开。';
      return;
    }
    const v = (document.getElementById('tokinput').value || '').trim();
    if(!v) return;
    if(needsSetup && v!==$('tok-repeat').value.trim()){
      $('tokmsg').textContent='两次输入不一致，请重新确认。';
      return;
    }
    try{
      const result = await post('/api/login',{token:v,setup:needsSetup});
      if(!result.ok){ $('tokmsg').textContent=result.error; return; }
    }catch{ $('tokmsg').textContent='登录失败，请检查工作台连接'; return; }
    needsSetup = false;
    $('tok-repeat').value='';
    $('tokinput').value = '';
    document.getElementById('tokmask').hidden = true;
    GATE_SHOWN = false;
    window.dispatchEvent(new Event('wb-login-complete'));
    // 登录前 /api/models 被挡过，CATALOG 可能是空的：登录后补拉一次再刷新
    try{ const d = await getJSON('/api/models'); CATALOG = d.models || []; }catch(e){}
    await refreshContextResults();
    await tick();
  }
  document.getElementById('tokok').addEventListener('click', submit);
    $('tokinput').addEventListener('keydown',e=>{ if(e.key==='Enter') needsSetup ? $('tok-repeat').focus() : submit(); });
    $('tok-repeat').addEventListener('keydown',e=>{ if(e.key==='Enter') submit(); });
  // ---- 设定卡片里的「重置口令」弹窗 ----
  const dlg = document.getElementById('tokdlg');
  document.getElementById('tok-cancel').addEventListener('click', ()=>{ dlg.hidden = true; });
  async function doTokenSave(){
    const v = (document.getElementById('token-new').value || '').trim();
    if(v.length < 12 || v.length > 128){ msg('新口令需 12–128 个字符', false); return; }
    const okBtn = document.getElementById('tok-ok');
    okBtn.disabled = true;
    try{
      const d = await post('/api/access-token', {token: v});
      if(d.ok){
        $('token-new').value = '';
        dlg.hidden = true;
        msg(d.msg || '口令已更新', true);
        setTimeout(tick, 300);
      }else{
        msg(d.error || '保存失败', false);
      }
    }catch(err){ msg('请求失败：' + err.message, false); }
    okBtn.disabled = false;
  }
  document.getElementById('tok-ok').addEventListener('click', doTokenSave);
  document.getElementById('token-new').addEventListener('keydown', e=>{
    if(e.key === 'Enter') doTokenSave();
    else if(e.key === 'Escape') dlg.hidden = true;
  });
  // ---- 新增模型表单 ----
  const addDlg = document.getElementById('adddlg');
  function suggestPort(){
    const used = new Set((CATALOG || []).map(m => Number(m.port)).filter(Boolean));
    used.add(8090); used.add(10100);
    for(let p = 8089; p <= 8200; p++) if(!used.has(p)) return p;
    return 8089;
  }
  function openAddDlg(){
    ['add-id','add-name','add-alias','add-file','add-mmproj','add-weight','add-role'].forEach(id=>{ document.getElementById(id).value=''; });
    document.getElementById('add-port').value = suggestPort();
    document.getElementById('add-ctx').value = 262144;
    document.getElementById('add-maxctx').value = 262144;
    document.getElementById('add-vision').checked = false;
    document.getElementById('add-ctxsel').checked = true;
    addDlg.hidden = false;
    setTimeout(()=> document.getElementById('add-id').focus(), 50);
  }
  window.openAddDlg = openAddDlg;
  async function doAddSave(){
    const model = {
      id: document.getElementById('add-id').value.trim(),
      name: document.getElementById('add-name').value.trim(),
      alias: document.getElementById('add-alias').value.trim(),
      port: Number(document.getElementById('add-port').value),
      file: document.getElementById('add-file').value.trim(),
      mmproj: document.getElementById('add-mmproj').value.trim() || null,
      ctx: Number(document.getElementById('add-ctx').value),
      max_ctx: Number(document.getElementById('add-maxctx').value),
      weight_bytes: Number(document.getElementById('add-weight').value) || null,
      vision: document.getElementById('add-vision').checked,
      ctx_selectable: document.getElementById('add-ctxsel').checked,
      role: document.getElementById('add-role').value.trim(),
    };
    if(!model.id || !model.name || !model.file || !model.port || !model.ctx || !model.max_ctx){
      msg('请填写标识、名称、端口、权重文件、上下文和最大上下文', false); return;
    }
    const okBtn = document.getElementById('add-ok');
    okBtn.disabled = true;
    try{
      const d = await post('/api/models/edit', {action:'add', model});
      if(d.ok){
        addDlg.hidden = true;
        msg(d.msg || '已添加', true);
        if(d.models) CATALOG = d.models;
        if(LAST) renderModels(LAST, true);
      } else msg(d.error || '添加失败', false);
    }catch(err){ msg('请求失败：' + err.message, false); }
    okBtn.disabled = false;
  }
  document.getElementById('add-cancel').addEventListener('click', ()=>{ addDlg.hidden = true; });
  document.getElementById('add-ok').addEventListener('click', doAddSave);
  addDlg.addEventListener('keydown', e=>{ if(e.key === 'Escape') addDlg.hidden = true; });
})();
(()=>{
  const dlg=document.getElementById('hf-search');
  if(!dlg) return;
  const input=dlg.querySelector('input');
  const status=dlg.querySelector('#hf-status'), results=dlg.querySelector('#hf-results');
  let timer, request;
  function reset(){
    clearTimeout(timer);
    request?.abort();
    request=null;
    results.replaceChildren();
    status.textContent='输入关键词搜索 GGUF 模型';
  }
  function recommendQuant(rows,gpus){
    const cards = (Array.isArray(gpus) ? gpus : []).filter(g =>
      Number.isFinite(g?.mem_total) && g.mem_total > 0);
    const used = g => Number.isFinite(g.mem_used) && g.mem_used >= 0 && g.mem_used <= g.mem_total
      ? g.mem_used : Infinity;
    const gpu = cards.sort((a,b) => b.mem_total - a.mem_total || used(a) - used(b))[0];
    if(!gpu) return {pick:null, note:'缺少有效的显存容量信息，暂不推荐量化版本。'};

    const fmt = mib => (mib / 1024).toFixed(2) + ' GiB';
    const total = gpu.mem_total;
    const name = 'GPU' + (gpu.index == null ? '' : ' ' + gpu.index) + (gpu.name ? ' ' + gpu.name : '');
    const prefix = (gpus.length > 1 ? '多卡仅按已知总显存最大的单卡估算，不叠加显存。' : '')
      + name + ' 总显存 ' + fmt(total) + '，';
    if(!Number.isFinite(used(gpu))) return {pick:null, note:prefix + '当前显存占用未知或异常，暂不推荐。'};
    const free = total - gpu.mem_used;
    const reserve = Math.max(1024, total / 6);
    const budget = Math.max(0, free - reserve);
    const note = prefix + '已用 ' + fmt(gpu.mem_used) + '，空闲 ' + fmt(free)
      + '。上下文和运行开销预计需预留 ' + fmt(reserve) + '，权重预算约 ' + fmt(budget) + '。';
    if(!budget) return {pick:null, note:note + '当前空闲显存不足，暂不推荐。'};

    // 同一模型的常见 GGUF 格式按大致保真度排序，未知格式不凭文件大小推断质量。
    const order = ('F32 FP32 BF16 F16 FP16 Q8_0 Q8_K Q6_K Q5_K_M Q5_K_S Q5_1 Q5_0 '
      + 'Q4_K_M Q4_K_S IQ4_NL Q4_1 IQ4_XS Q4_0 MXFP4 Q3_K_L Q3_K_M IQ3_M IQ3_S '
      + 'Q3_K_S IQ3_XS IQ3_XXS Q2_K Q2_K_S IQ2_M IQ2_S IQ2_XS IQ2_XXS TQ2_0 TQ1_0 IQ1_M IQ1_S').split(' ');
    let pick = null, best = order.length, sized = false, fits = false;
    for(const row of Array.isArray(rows) ? rows : []){
      if(typeof row?.file !== 'string' || !Number.isFinite(row.size) || row.size <= 0) continue;
      sized = true;
      if(row.size > budget * 1024 ** 2) continue;
      fits = true;
      const file = row.file.split('/').pop().toUpperCase().replace(/(-\d{5}-OF-\d{5})?\.GGUF$/, '');
      const rank = order.indexOf(file.split(/[-. ]/).pop());
      if(rank >= 0 && (rank < best || (rank === best && row.size < pick.size))){
        pick = row;
        best = rank;
      }
    }
    if(!pick) return {pick, note:note + (!sized ? '缺少有效的权重文件或大小信息。'
      : fits ? '预算内的量化格式无法可靠排序，暂不推荐。'
      : '已知大小的版本均超出当前单卡预算，可考虑释放显存或评估分层卸载。')};
    return {pick, note:note + '按文件大小和常见量化质量粗估，无法保证能加载或推理，长上下文可能需要更多显存。'};
  }
  async function expand(details,repo){
    if(!details.open || details.dataset.busy) return;
    details.dataset.busy='1';
    const list=details.lastElementChild;
    list.textContent='读取量化版本…';
    try{
      const {rows,sha}=await hfRequest({action:'variants',repo});
      if(!details.isConnected || !details.open) return;
      rows.sort((a,b)=>a.size-b.size);
      const {pick,note}=recommendQuant(rows,LAST?.gpus);
      list.textContent=rows.length?'仓库版本 '+sha.slice(0,8)+' · '+note:'没有可下载的完整 GGUF 权重';
      if(rows.some(r=>r.checking)){
        const retry=document.createElement('button');retry.className='mini';retry.textContent='刷新校验结果';
        retry.onclick=()=>expand(details,repo);list.append(retry);
      }
      for(const r of rows){
        const line=document.createElement('div'), label=document.createElement('div');
        line.className='hf-row';
        const name=r.file.split('/').pop().replace(/(-00001-of-\d{5})?\.gguf$/i,'');
        const quant=name.match(/(?:^|[-. ])((?:UD-)?(?:I?Q\d|TQ\d|BF16|F16|F32|FP16|MXFP4)[\w.-]*)$/i);
        label.textContent=quant?quant[1]:name;
        label.title=r.file;
        const size=document.createElement('small');
        size.textContent=hfSize(r.size)+(r.count>1?' · '+r.count+' 分片':'');
        label.append(size);line.append(label);
        if(pick===r){const badge=document.createElement('b');badge.textContent='单卡推荐';line.append(badge);}
        const btn=document.createElement('button');btn.type='button';btn.className='mini';
        const active=downloadState.tasks?.some(t=>t.repo===repo && t.file===r.file && t.sha===sha);
        const caption=r.installed?'已下载':active?'任务中':r.checking?'校验中':r.update?'下载新版':downloadState.running?'加入队列':'下载';
        if(r.update&&!r.installed) size.textContent+=' · 保留旧版';
        btn.textContent=caption;
        btn.disabled=!!(r.installed||active||r.checking);
        btn.onclick=async()=>{
          btn.disabled=true;btn.textContent='准备中';
          try{
            await hfRequest({action:'online',repo,sha,file:r.file});
            dlg.close();await updateDownload();
            document.getElementById('hf-task').scrollIntoView({block:'nearest'});
          }catch(e){status.textContent=e.message;btn.disabled=false;btn.textContent=caption;}
        };
        line.append(btn);list.append(line);
      }
    }catch(e){list.textContent=e.message+'，收起后重新展开可重试';}
    finally{delete details.dataset.busy;if(details.open && details.repoLink) list.append(details.repoLink);}
  }
  async function search(){
    reset();
    const q=input.value.trim();
    if(!q) return;
    const ctrl=request=new AbortController();
    const timeout=setTimeout(()=>ctrl.abort(),15000);
    status.textContent='正在搜索…';
    try{
      const response=await fetch('https://huggingface.co/api/models?filter=gguf&limit=20&search='+encodeURIComponent(q),{signal:ctrl.signal});
      if(!response.ok) throw new Error();
      const models=await response.json();
      if(request!==ctrl) return;
      for(const model of models){
        if(!/^[a-z0-9_.-]+[/][a-z0-9_.-]+$/i.test(model.id)) continue;
        const details=document.createElement('details'),summary=document.createElement('summary');
        const link=document.createElement('a'), meta=document.createElement('small');
        summary.textContent=model.id;
        link.href='https://huggingface.co/'+model.id;
        link.target='_blank'; link.rel='noopener noreferrer';
        link.textContent='打开仓库 ↗';
        meta.textContent='下载 '+Number(model.downloads||0).toLocaleString()+' 次 · 喜欢 '+Number(model.likes||0).toLocaleString();
        summary.append(meta);details.append(summary,document.createElement('div'));
        details.repoLink=link;details.ontoggle=()=>expand(details,model.id);
        results.append(details);
      }
      status.textContent=results.childElementCount?'显示 '+results.childElementCount+' 个 GGUF 仓库，展开查看量化版本和大小':'未找到 GGUF 模型，请换个关键词';
    }catch{
      if(request===ctrl) status.textContent='搜索失败，请检查网络后点击搜索重试';
    }finally{ clearTimeout(timeout); }
  }
  document.getElementById('hf-open').onclick=()=>{reset();input.value='';dlg.showModal();input.focus();};
  dlg.querySelector('#hf-close').onclick=()=>dlg.close();
  dlg.onclose=reset;
  dlg.querySelector('form').onsubmit=e=>{e.preventDefault();search();};
  input.oninput=e=>{reset();if(!e.isComposing && input.value.trim()) timer=setTimeout(search,400);};
})();
