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
    refreshCatalogSpeeds();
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
