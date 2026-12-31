/* ---------- 上下文刻度滑块（8K → 1M；仅模型支持的档位可滑到） ---------- */
function ctxIdx(key){
  const i = CTX_STOPS.findIndex(s=>s.key === key);
  return i < 0 ? 0 : i;
}
function ctxPctOf(key){ return ctxIdx(key) / (CTX_STOPS.length - 1) * 100; }
function ctxKeyOf(v){
  v = Number(v) || 0;
  const hit = CTX_STOPS.find(s=>s.value === v);
  if(hit) return hit.key;
  let best = CTX_STOPS[0].key;
  CTX_STOPS.forEach(s=>{ if(s.value <= v) best = s.key; });
  return best;
}
function ctxOptsOf(m){
  let opts = Array.isArray(m.ctx_options) ? m.ctx_options.filter(k=>CTX_MAP[k]) : [];
  if(!opts.length){
    if(m.ctx_selectable){
      const mx = Number(m.max_ctx) || 0;
      opts = CTX_STOPS.filter(s=>!mx || s.value <= mx).map(s=>s.key);
    } else {
      opts = [ctxKeyOf(m.ctx)];
    }
  }
  return opts;
}
// 这两个 Unsloth 分片版本的 Engram 表由主机映射，文件总大小不等于显存需求。
const qwen4Single = new Set(['qwen4-35b-a3b-iq4xs','qwen4-35b-a3b-q3kxl']);
function qwen4FitsSingle(m, card, ctx){
  return qwen4Single.has(m.id) && ctx > 0 && ctx <= 65536 &&
    card?.mem_total >= 24000 && /NVIDIA|RTX/i.test(card.name);
}
function ctxDefaultOf(m, opts){
  opts = opts || ctxOptsOf(m);
  if(qwen4Single.has(m.id) && opts.includes('64')) return '64';
  if(m.ctx_default && opts.indexOf(m.ctx_default) >= 0) return m.ctx_default;
  const k = ctxKeyOf(m.ctx);
  return opts.indexOf(k) >= 0 ? k : (opts[opts.length - 1] || k);
}
function ctxLabelOf(m, cfg){
  const opts = ctxOptsOf(m);
  const k = (m.ctx_selectable && cfg && opts.indexOf(cfg.ctx) >= 0) ? cfg.ctx : ctxDefaultOf(m, opts);
  return (CTX_MAP[k] || {label: fmtCtx(m.ctx)}).label;
}
function ctxNearestAllowed(opts, idx){
  let best = opts[0];
  opts.forEach(k=>{ if(Math.abs(ctxIdx(k) - idx) < Math.abs(ctxIdx(best) - idx)) best = k; });
  return best;
}
function paintCtx(sl, key){
  const p = ctxPctOf(key);
  const thumb = sl.querySelector('.ctxthumb'); if(thumb) thumb.style.left = p + '%';
  const tr = sl.querySelector('.ctxtrack');
  const model = CATALOG.find(item=>item.id === sl.dataset.id);
  if(model) sl.querySelector('.ctxhead').innerHTML = contextHeader(model,cfgOf(model),key,sl.dataset.def,sl.dataset.slide === '1');
  if(tr){
    const tok = Number(CTX_PRESETS[key] || 0);
    tr.setAttribute('aria-valuenow', String(tok));
    tr.setAttribute('aria-valuetext', (CTX_MAP[key] || {}).label || key);
    tr.title = '上下文 ' + ((CTX_MAP[key] || {}).label || key) + ' · ' + tok.toLocaleString() +
      ' tokens' + (sl.dataset.slide === '1' ? '（拖动刻度调整）' : '（固定）');
  }
}
let contextResults = {};
const boltIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 1 3 14h7l-1 9 12-14h-8z"/></svg>';
$('bench-all').innerHTML = boltIcon;
let benchState = {};
function hfSize(n){return n<1024**3?(n/1024**2).toFixed(1)+' MiB':(n/1024**3).toFixed(2)+' GiB';}
const hfOwner=(()=>{
  const key='wb-download-device';
  const id=Array.from(crypto.getRandomValues(new Uint8Array(6)),n=>n.toString(16).padStart(2,'0')).join('');
  try{
    const saved=localStorage.getItem(key);
    if(/^[a-f0-9]{12}$/.test(saved)) return saved;
    localStorage.setItem(key,id);
  }catch{}
  return id;
})();
async function hfRequest(body){
  const result=body.action==='variants'
    ?await getJSON('/api/model-download?repo='+encodeURIComponent(body.repo))
    :await post('/api/model-download',{...body,owner:hfOwner});
  if(!result.ok) throw new Error(result.error||'操作失败');
  return result;
}
let hfPoll=0, downloadState={}, hfRevision;
const hfPending=new Set();
function renderHfTask(state){
  const bar=$('hf-task'), tasks=state.tasks||[];
  bar.hidden=!tasks.length;
  const nodes=new Map(Array.from(bar.children,n=>[n.dataset.key,n]));
  let position=0;
  tasks.forEach((t,i)=>{
    let row=nodes.get(t.id);
    nodes.delete(t.id);
    if(!row){
      row=document.createElement('div');row.className='hf-transfer';row.dataset.key=t.id;
      row.innerHTML='<div><strong></strong><small></small><progress max="100" aria-label="下载进度"></progress><small></small></div><button class="mini" type="button"></button><button type="button" class="mini hf-remove">取消</button>';
    }
    if(bar.children[i]!==row) bar.insertBefore(row,bar.children[i]||null);
    const [name,source,progress,detail]=row.firstElementChild.children;
    const [toggle,cancel]=row.querySelectorAll('button');
    const mine=t.owner===hfOwner, waiting=t.state==='queued';
    const retry=t.state==='failed'||t.state==='paused';
    name.textContent=t.file.split('/').pop().replace(/-00001-of-\d{5}/,'');
    source.textContent=(mine?'本浏览器':t.owner?'其他浏览器 · '+t.owner.slice(-6):'来源未知')+' · '+t.repo+' @ '+t.sha.slice(0,8);
    const phase=t.cancelling?'清理中':waiting?'排队第 '+(++position)+' 位':t.state==='failed'?'失败':t.state==='paused'?'已暂停':t.phase;
    progress.value=t.percent;
    detail.textContent=phase+' · '+t.percent+'% · '+hfSize(t.received)+' / '+hfSize(t.total)+(t.error?' · '+t.error:'');
    detail.className=t.error?'hf-error':'';
    toggle.textContent=t.state==='failed'?'重试':retry?'继续':'暂停';
    toggle.disabled=cancel.disabled=!!(t.finishing||t.cancelling||hfPending.has(t.id));
    const control=async action=>{
      if(hfPending.has(t.id)) return;
      if((!mine||action==='cancel')&&!confirm((mine?'':'这是其他浏览器的任务。')+(action==='cancel'?'确认取消并删除此任务的临时文件？':'确认'+toggle.textContent+'该任务？')+'\n'+t.file)) return;
      hfPending.add(t.id);toggle.disabled=cancel.disabled=true;
      try{await hfRequest({id:t.id,action});}
      catch(e){msg(e.message,false);}
      finally{hfPending.delete(t.id);updateDownload().catch(()=>{});}
    };
    toggle.onclick=()=>control(retry?'resume':'pause');cancel.onclick=()=>control('cancel');
  });
  for(const n of nodes.values()) n.remove();
}
async function updateDownload(){
  const seq=++hfPoll;
  const state=await getJSON('/api/model-download');
  if(seq!==hfPoll) return;
  renderHfTask(state);
  const finished=!state.running && downloadState.running && !downloadState.online && !!downloadState.id;
  downloadState=state;
  if(finished || (state.revision!==hfRevision && (hfRevision!==undefined||state.revision))){
    CATALOG=(await getJSON('/api/models')).models;
    if(seq!==hfPoll) return;
    if(finished||hfRevision!==undefined) msg(state.error&&finished?'下载失败：'+state.error:'下载及校验完成，模型列表已更新',!(finished&&state.error));
    if(LAST) renderModels(LAST,true);
  }
  hfRevision=state.revision;
  for(const button of document.querySelectorAll('[data-download]')){
    const active = state.running && state.id===button.dataset.download;
    button.disabled = !!state.running || !!benchState.running;
    button.textContent = active ? state.phase+' '+state.percent+'%' : '下载';
    if(active) button.title = state.filename || state.phase;
  }
}
document.addEventListener('click',async event=>{
  const button = event.target.closest('button[data-download]');
  if(!button || button.disabled) return;
  const model = CATALOG.find(item=>item.id===button.dataset.download);
  if(!model || !confirm('下载到当前模型库？\n'+model.missing_files.join('\n'))) return;
  button.disabled = true;
  try{
    const response = await post('/api/model-download',{id:model.id});
    if(!response.ok) return msg(response.error,false);
    downloadState = {running:true,id:model.id};
    await updateDownload();
  }catch(error){ msg(error.message,false); }
  finally{ button.disabled = !!downloadState.running; }
});
let benchTarget = '';
function paintBench(state){
  const dialog = $('bench-dialog');
  if(!dialog?.open) return;
  const running = !!state.running;
  const started = dialog.dataset.started === '1';
  $('bench-run').hidden = !started;
  if(started){
    const done = state.done || 0, total = state.total || 0;
    $('bench-current').textContent = state.current || state.message || (running ? '准备中' : '等待结果');
    $('bench-bar').value = total ? Math.round(done * 100 / total) : 0;
    $('bench-meta').textContent = done+' / '+total+' · 失败 '+(state.failed||0)+' · 跳过 '+(state.skipped||0);
  }
  const go = $('bench-go');
  if(running){ go.textContent = '停止'; go.dataset.mode = 'stop'; }
  else if(started){ go.textContent = '关闭'; go.dataset.mode = 'close'; }
  else { go.textContent = '确定'; go.dataset.mode = 'start'; }
}
function openBenchDialog(id){
  benchTarget = id || '';
  const model = id ? CATALOG.find(item=>item.id===id) : null;
  const name = model ? model.name : '全部模型';
  const dialog = $('bench-dialog');
  $('bench-title').textContent = '测速须知';
  $('bench-notes').replaceChildren(...[
    '将测试「'+name+'」的可用上下文档位和显卡组合。',
    '每项先预热，再测 3 轮，耗时可能较长。',
    '请先停止正在运行的模型。测速过程中不要启动模型。',
    '显存不够的组合会跳过或记为失败，不会改动模型文件。'
  ].map(text=>{ const li=document.createElement('li'); li.textContent=text; return li; }));
  dialog.dataset.started = benchState.running ? '1' : '';
  $('bench-cancel').hidden = false;
  paintBench(benchState);
  if(!dialog.open) dialog.showModal();
}
async function updateBench(){
  const state = await getJSON('/api/benchmark');
  const button = $('bench-all');
  const ended = benchState.running && !state.running;
  const changed = state.done !== benchState.done;
  benchState = state;
  button.classList.toggle('busy',state.running);
  $('bench-progress').textContent = state.running ? (state.done||0)+'/'+state.total : '';
  const summary = state.message ? state.message+' · 已处理 '+state.done+'/'+state.total+' · 失败 '+state.failed+' · 跳过 '+state.skipped : '';
  button.title = state.running ? '测速进行中，点击查看' : '全部测速';
  button.setAttribute('aria-label',state.running?'查看测速进度':'全部测速');
  $('bench-progress').title = summary;
  document.querySelectorAll('.mcard .bolt').forEach(item=>{ item.disabled=state.running || item.dataset.missing==='1'; });
  paintBench(state);
  if(ended && $('bench-dialog')?.open) msg(summary,!state.failed);
  if(ended || changed) await refreshContextResults();
}
document.addEventListener('click',async event=>{
  const button = event.target.closest('button[data-bench]');
  if(!button || button.disabled) return;
  openBenchDialog(button.dataset.bench);
});
$('bench-cancel').onclick = ()=> $('bench-dialog').close();
$('gpu-procs-close').onclick = ()=> $('gpu-procs').close();
$('bench-go').onclick = async ()=>{
  const go = $('bench-go');
  const dialog = $('bench-dialog');
  if(go.dataset.mode === 'close'){ dialog.close(); return; }
  go.disabled = true;
  try{
    if(go.dataset.mode === 'stop'){
      const result = await post('/api/benchmark',{action:'stop'});
      if(!result.ok) throw new Error(result.error || '停止失败');
      await updateBench();
      return;
    }
    const result = await post('/api/benchmark',{action:'start',id:benchTarget||null});
    if(!result.ok) throw new Error(result.error || '测速未开始');
    dialog.dataset.started = '1';
    benchState = {running:true,done:0,total:result.total,failed:0,skipped:0,current:'准备中',message:''};
    paintBench(benchState);
  }catch(error){ msg(error.message,false); }
  finally{ go.disabled = false; }
};
async function refreshContextResults(){
  try{
    const results = await getJSON('/api/context-speeds');
    if(JSON.stringify(results) === JSON.stringify(contextResults)) return;
    contextResults = results;
    if(LAST) renderModels(LAST,true);
  }catch{}
}
function gpuPolicy(model,cfg){
  const cards = LAST?.gpus || [];
  const ctx = CTX_PRESETS[cfg.ctx] || model.ctx;
  const fits = index=>{
    const tested = contextResults[model.id+'-cuda'+index+'-'+ctx];
    if(tested?.requires_dual || tested?.oom) return false;
    if(tested?.tps > 0 || (model.benchmark?.gpu === 'cuda'+index && model.benchmark.ctx === ctx && model.benchmark.tps > 0)) return true;
    const card = cards.find(card=>card.index === index);
    if(qwen4FitsSingle(model,card,ctx)) return true;
    const total = card?.mem_total;
    return !total || !(model.weight_bytes > total * 1048576);
  };
  const fixed = model.engines?.length && model.engines.every(engine=>['strata','magnitude'].includes(engine));
  const required = fixed ? [0,1] : cards.length===1 ? [cards[0].index] : [0,1].filter(index=>!fits(1-index));
  const gpus = [...new Set([...required,...cfg.gpus])].filter(index=>cards.some(card=>card.index===index));
  return {...cfg,gpus,required,missingGpu:required.some(index=>!gpus.includes(index))};
}
function speedHtml(m,cfg){
  const r = catalogSpeed(m, cfg);
  if(!r) return '<span class="mspd">未测速</span>';
  if(r.usage) return '<span class="mspd" title="用量统计 · 本模型总输出 Tokens ÷ 总生成时间">'+r.tps.toFixed(1)+' t/s</span>';
  const gpu = {cuda0:LAST?.gpus?.find(g=>g.index===0)?.name || 'GPU 0',cuda1:LAST?.gpus?.find(g=>g.index===1)?.name || 'GPU 1',both:'双卡',single:'单卡（用户确认）'}[r.gpu];
  const note =     [r.engine, gpu, r.ctx ? (r.ctx/1024)+'K' : '引擎默认上下文', r.draft ? '草稿 '+r.draft : '',
    r.task==='embedding'?'向量输入吞吐量':r.task==='translation'?'英译中':'Python 编程', '预热后 '+r.samples.length+' 轮中位数',
    r.samples.map(t=>t.predicted_per_second.toFixed(2)).join(' / ')+' t/s',r.date.slice(0,10)].filter(Boolean).join(' · ');
  return '<span class="mspd" title="'+esc(note)+'">'+r.tps.toFixed(1)+' t/s</span>';
}
function contextHeader(model,cfg,key,defKey,canSlide){
  cfg = gpuPolicy(model,{...cfg,ctx:key});
  const measured = ctxOptsOf(model).map(option=>({
    key:option, speed:contextResults[model.id+'-'+gpuModeOf(cfg)+'-'+CTX_PRESETS[option]] ||
      (model.benchmark?.ctx === CTX_PRESETS[option] && model.benchmark.gpu === gpuModeOf(cfg) ? model.benchmark : null)
  })).filter(item=>item.speed?.tps > 0);
  const threshold = Math.max(...measured.map(item=>item.speed.tps)) * 0.95;
  const best = measured.filter(item=>item.speed.tps >= threshold).pop();
  const recommended = cfg.gpus.length && canSlide && measured.length > 1 && best?.key === key;
  const note = !canSlide ? '固定' : recommended ? '推荐' : key === defKey ? '默认' : ['512','1024'].includes(key) ? 'YaRN' : '';
  return speedHtml(model,{...cfg,ctx:key}) +
    '<span class="ctxval">'+esc(CTX_MAP[key].label.replace('K','k'))+'</span>' +
    (note ? '<span class="ctxnote'+(note==='YaRN'?' yarn':'')+'"'+(note==='推荐'?' title="同显卡下达到已测最高速度 95% 的最长上下文"':'')+'>'+note+'</span>' : '');
}
function ctxSliderHtml(m, cfg){
  const opts = ctxOptsOf(m);
  const defKey = ctxDefaultOf(m, opts);
  const curKey = opts.indexOf(cfg.ctx) >= 0 ? cfg.ctx : defKey;
  const canSlide = !!m.ctx_selectable && opts.length > 1;
  const curP = ctxPctOf(curKey);
  const firstTok = CTX_PRESETS[opts[0]] || m.ctx || 0;
  const lastTok = CTX_PRESETS[opts[opts.length - 1]] || m.ctx || 0;
  const curTok = CTX_PRESETS[curKey] || m.ctx || 0;
  const title = '上下文 ' + (CTX_MAP[curKey] || {}).label + ' · ' + Number(curTok).toLocaleString() + ' tokens' +
    (canSlide ? '（拖动刻度调整，支持 ' + CTX_MAP[opts[0]].label + ' – ' + CTX_MAP[opts[opts.length-1]].label + '）' : '（固定）');
  return '<div class="ctxslider" data-id="'+esc(m.id)+'" data-opts="'+esc(opts.join(','))+'" data-def="'+esc(defKey)+'" data-cur="'+esc(curKey)+'" data-slide="'+(canSlide?1:0)+'">' +
    '<div class="ctxhead">'+contextHeader(m,cfg,curKey,defKey,canSlide)+'</div>' +
    '<div class="ctxtrack'+(canSlide?'':' locked')+'" role="slider" tabindex="'+(canSlide?'0':'-1')+'" aria-label="上下文大小" aria-valuemin="'+firstTok+'" aria-valuemax="'+lastTok+'" aria-valuenow="'+curTok+'" aria-valuetext="'+esc((CTX_MAP[curKey]||{}).label||'')+'" aria-disabled="'+(canSlide?'false':'true')+'" title="'+esc(title)+'">' +
      '<div class="ctxinner"><div class="ctxrail"></div><span class="ctxthumb" style="left:'+curP+'%"></span></div>' +
    '</div>' +
  '</div>';
}
function draftPctOf(min, max, v){
  const span = Math.max(1, Number(max) - Number(min));
  return Math.max(0, Math.min(100, (Number(v) - Number(min)) / span * 100));
}
function draftLabelOf(v){
  const n = Number(v);
  if(n <= 3) return '长推理';
  if(n <= 6) return '平衡';
  if(n <= 9) return '偏编程';
  if(n <= 12) return '编程';
  return '激进';
}
function paintDraft(sl, v){
  const min = Number(sl.dataset.min), max = Number(sl.dataset.max);
  const thumb = sl.querySelector('.ctxthumb'); if(thumb) thumb.style.left = draftPctOf(min, max, v) + '%';
  const val = sl.querySelector('.ctxval'); if(val) val.textContent = String(v);
  const note = sl.querySelector('.ctxnote'); if(note) note.textContent = draftLabelOf(v);
  const tr = sl.querySelector('.drafttrack');
  if(tr){
    tr.setAttribute('aria-valuenow', String(v));
    tr.setAttribute('aria-valuetext', '草稿长度 ' + v + ' · ' + draftLabelOf(v));
    tr.title = '草稿长度 ' + v + ' · ' + draftLabelOf(v) + '（拖动刻度调整，下次启动生效）';
  }
}
function draftSliderHtml(m, cfg){
  if(!m.has_draft) return '';
  const min = Number(m.draft_min || 2), max = Number(m.draft_max || 16), def = Number(m.draft_default || 6);
  const cur = Number.isFinite(Number(cfg.draft_n_max)) ? Math.min(max, Math.max(min, Math.round(Number(cfg.draft_n_max)))) : def;
  return '<div class="draftslider" data-id="'+esc(m.id)+'" data-min="'+min+'" data-max="'+max+'" data-cur="'+cur+'" data-slide="1">' +
    '<div class="ctxhead"><span class="ctxval">'+cur+'</span><span class="ctxnote">'+draftLabelOf(cur)+'</span></div>' +
    '<div class="drafttrack" role="slider" tabindex="0" aria-label="草稿长度" aria-valuemin="'+min+'" aria-valuemax="'+max+'" aria-valuenow="'+cur+'" aria-valuetext="草稿长度 '+cur+' · '+draftLabelOf(cur)+'" title="草稿长度 '+cur+' · '+draftLabelOf(cur)+'（拖动刻度调整，下次启动生效）">' +
      '<div class="ctxinner"><div class="ctxrail"></div><span class="ctxthumb" style="left:'+draftPctOf(min, max, cur)+'%"></span></div>' +
    '</div>' +
  '</div>';
}
let needsSetup = false;
try{
  localStorage.removeItem('wb_token');
  const clean = new URL(location.href);
  clean.searchParams.delete('token');
  history.replaceState(null,'',clean);
}catch{}
async function getJSON(path, opts){
  const r = await fetch(API+path, opts);
  if(r.status === 401) throw new Error('TOKEN_BAD');
  if(!r.ok) throw new Error('HTTP ' + r.status);
  if((r.headers.get('content-type') || '').startsWith('text/plain')) return r.text();
  return r.json();
}
async function post(path, body){
  return getJSON(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
}
function copy(t){
  const done = ok => msg(ok ? ('已复制：'+ (t.length > 60 ? t.slice(0,60)+'…' : t)) : '复制失败，请手动选中', ok);
  const fallback = ()=>{
    try{
      const ta = document.createElement('textarea');
      ta.value = t; ta.readOnly = true;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
      document.body.appendChild(ta);
      ta.focus(); ta.select();
      let ok = false;
      try{ ok = document.execCommand('copy'); }catch(_){ ok = false; }
      document.body.removeChild(ta);
      done(ok);
    }catch(_){ done(false); }
  };
  if(navigator.clipboard && window.isSecureContext){
    navigator.clipboard.writeText(t).then(()=>done(true), fallback);
  } else fallback();
}

/* ---------- 渲染防抖：内容未变或正在选字/拖拽时不重建 DOM ---------- */
let POINTER_DOWN = false;
function selIn(el){
  const sel = window.getSelection();
  if(!sel || sel.isCollapsed || !sel.rangeCount) return false;
  const a = sel.anchorNode, f = sel.focusNode;
  return !!((a && el.contains(a)) || (f && el.contains(f)));
}
document.addEventListener('pointerdown', ()=>{ POINTER_DOWN = true; }, true);
['pointerup','pointercancel','drop'].forEach(n=>document.addEventListener(n, ()=>{ POINTER_DOWN = false; }, true));
(function(){
  const d = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
  if(!d || !d.set || !d.get) return;
  Object.defineProperty(Element.prototype, 'innerHTML', {
    configurable: true,
    get: function(){ return d.get.call(this); },
    set: function(v){
      if(this._h === v) return;
      if(POINTER_DOWN || selIn(this)) return;
      this._h = v;
      d.set.call(this, v);
    }
  });
})();
window.addEventListener('error', e=>{
  try{ const c = document.getElementById('conn'); if(c && e && e.message) c.textContent = '脚本错误：' + e.message; }catch(_){}
});

const STEPS = ['读取权重','分配显存 / 上下文','预热 / 槽位','监听端口'];

/* 三态指示灯：灰=未加载 / 橙=加载中 / 绿常亮=就绪 / 绿闪烁=正在吐 token */
function ledClass(run, active){
  if(!active || !run) return 'led';
  if(!run.ready) return 'led load';
  return run.generating ? 'led gen' : 'led on';
}
function ledTitle(run, active){
  if(!active || !run) return '模型未加载';
  if(!run.ready) return '正在加载模型';
  return run.generating ? '正在生成 token' : '模型已就绪';
}

/* ---------- 每模型配置（上下文 / 多模态 / GPU） ---------- */
function modalityList(m){
  const map = {vision:'视觉', image:'图像', audio:'声音', video:'视频'};
  let keys = [];
  if(Array.isArray(m.modalities)) keys = m.modalities.slice();
  else if(m.vision || m.vision_selectable) keys = ['vision'];
  return keys.filter(k=>map[k]).map(k=>({key:k, label:map[k]}));
}
function cfgOf(m){
  const all = ((LAST && LAST.gpus) || []).map(g=>g.index);
  const pool = all.length ? all : [0,1];
  let c = CFG[m.id];
  if(!c || typeof c !== 'object') c = CFG[m.id] = {};
  if(m.ctx_selectable){
    const opts = ctxOptsOf(m);
    const dft = ctxDefaultOf(m, opts);
    if(opts.indexOf(c.ctx) < 0) c.ctx = dft;
  } else c.ctx = ctxDefaultOf(m);
  if(m.has_draft){
    const dmin = Number(m.draft_min || 2), dmax = Number(m.draft_max || 16), ddef = Number(m.draft_default || 6);
    const dv = Number(c.draft_n_max);
    c.draft_n_max = Number.isFinite(dv) ? Math.min(dmax, Math.max(dmin, Math.round(dv))) : ddef;
  } else delete c.draft_n_max;
  if(!Array.isArray(c.mods)) c.mods = [];
  const sup = modalityList(m).map(x=>x.key);
  c.mods = c.mods.filter(k=>sup.indexOf(k) >= 0);     // 默认不选任何多模态
  if(!Array.isArray(c.gpus)){
    const preferred = LAST?.gpus?.find(g=>qwen4FitsSingle(m,g,CTX_PRESETS[c.ctx]));
    c.gpus = preferred ? [preferred.index] : m.dspine ? [0] : pool.slice();
  }
  const validGpu = c.gpus.filter(i=>pool.indexOf(i) >= 0);
  c.gpus = (c.gpus.length && !validGpu.length) ? pool.slice() : validGpu;  // 显式全不选则保持为空
  return c;
}
function saveCfg(){ lsSet('wb_model_cfg', JSON.stringify(CFG)); }
function gpuModeOf(cfg){
  const arr = (cfg.gpus || []).slice().sort((a,b)=>a-b);
  if(!arr.length) return 'both';
  return arr.length >= 2 ? 'both' : 'cuda' + arr[0];
}
function gpuLabelShort(gm){
  if(gm === 'both') return '双卡';
  if(gm === 'cuda0' || gm === 'cuda1') return 'GPU ' + gm.slice(4);
  return gm || '—';
}
