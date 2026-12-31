/* ---------- 监控页 ---------- */
function barsM(arr, maxv, cls){
  const a = (arr && arr.length) ? arr : new Array(24).fill(0);
  const mx = maxv || Math.max(1, ...a.map(v=>v||0));
  return '<div class="spark mspark">'+a.map(v=>{
    const h = Math.max(4, Math.min(100, Math.round((v||0)/mx*100)));
    return '<i class="'+(cls||'')+'" style="height:'+h+'%" title="'+esc(String(v==null?'—':v))+'"></i>';
  }).join('')+'</div>';
}
function sampleMonitor(s){
  const gpus = s.gpus || [], ram = s.ram || {}, runs = s.servers || [];
  const run = runs.find(x=>x.metrics && x.metrics.ok && x.metrics.tok_s != null) || null;
  const tok = run ? run.metrics.tok_s : null;
  const vUsed = gpus.reduce((a,g)=>a+g.mem_used,0), vTot = gpus.reduce((a,g)=>a+g.mem_total,0);
  pushM(MHIST.tok, tok);
  pushM(MHIST.ram, ram.pct || 0);
  pushM(MHIST.vram, pct(vUsed, vTot));
  let cu = null, ct = 0;
  runs.forEach(r=>{ const mt = r.metrics || {}; if(mt.ctx_total > 0 && mt.ctx_used != null){ if(!ct || (mt.ctx_used/mt.ctx_total) > (cu/ct)){ cu = mt.ctx_used; ct = mt.ctx_total; } } });
  pushM(MHIST.ctx, ct ? pct(cu, ct) : null);
  gpus.forEach(g=>{
    if(!MHIST.util[g.index]) MHIST.util[g.index] = [];
    if(!MHIST.temp[g.index]) MHIST.temp[g.index] = [];
    pushM(MHIST.util[g.index], g.util || 0);
    pushM(MHIST.temp[g.index], g.temp || 0);
  });
}
function revealPerformance(){
  if(VIEW!=='usage') setView('usage');
  requestAnimationFrame(()=>$('perf-panel').scrollIntoView({block:'start'}));
}
window.addEventListener('hashchange',()=>{
  if(location.hash==='#performance') revealPerformance();
});
const perf = {period:'7d', groups:[], selected:'', expanded:false, request:0, updated:0, pending:false};
const perfKey = row=>JSON.stringify([row.id,row.engine,row.gpu,row.ctx,row.draft]);
const perfName = row=>CATALOG.find(model=>model.id===row.id)?.name || row.id;
const perfConfig = row=>[row.engine, row.gpu==='auto'?'自动分配':gpuLabelShort(row.gpu),
  row.ctx===1048576 ? '1M' : row.ctx ? (row.ctx/1024)+'K' : '', row.draft ? '草稿 '+row.draft : ''].filter(Boolean).join(' · ');
const perfBar = (value,max)=>'<span class="perf-rail"><i style="width:'+(max ? Math.min(100,100*value/max) : 0)+'%"></i></span>';
function perfTrend(values){
  if(values.length<2) return '<small>再完成一次请求即可查看走势</small>';
  const max = Math.max(1,...values);
  const points = values.map((value,index)=>[index*300/(values.length-1),60-value/max*54]);
  const path = points.map(point=>point.join(',')).join(' ');
  const dots = points.map(([x,y],index)=>'<circle cx="'+x+'" cy="'+y+'" r="4" fill="transparent"><title>第 '+(index+1)+' 个点 · '+values[index]+' t/s</title></circle>').join('');
  return '<svg viewBox="-4 0 308 66" preserveAspectRatio="none" role="img" aria-label="最近生成速度走势">' +
    '<polygon points="0,62 '+path+' 300,62" fill="currentColor" opacity=".1"/>'+
    '<polyline points="'+path+'" fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke"/>'+
    '<circle cx="300" cy="'+points[points.length-1][1]+'" r="2.8" fill="currentColor"/>'+dots+'</svg>';
}
function renderPerfDetail(row){
  const labels = ['< 4K','4–16K','16–32K','32–64K','≥ 64K'];
  const speeds = row.buckets.map(([count,out,ms])=>ms ? out*1000/ms : 0);
  const max = Math.max(...speeds);
  const facts = [
    ['典型输入',row.prompts_p50 == null ? '—' : fmtTok(row.prompts_p50)],
    ['输入 P90',row.prompts_p90 == null ? '—' : fmtTok(row.prompts_p90)],
    ['输入处理时间中位数',row.prefill_p50 == null ? '—' : (row.prefill_p50/1000).toFixed(2)+' s'],
    ['输入处理时间 P90',row.prefill_p90 == null ? '—' : (row.prefill_p90/1000).toFixed(2)+' s']
  ];
  if(row.drafted) facts.push(['草稿接受率',(100*row.accepted/row.drafted).toFixed(1)+'%'],
    ['平均接受长度',row.mean_n ? (row.means/row.mean_n).toFixed(2)+' Token' : '—']);
  $('perf-detail').innerHTML = '<h3>'+esc(perfName(row))+'</h3><small>'+esc(perfConfig(row))+'</small>'+
    '<div class="perf-between"><b>最近 '+row.trend.length+' 次生成</b><small>中位数 '+row.speeds_p50+' t/s · 所选时段</small></div>'+
    perfTrend(row.trend)+'<div class="perf-between"><b>输入长度与生成速度</b><small>t/s · 样本数</small></div>'+
    row.buckets.map(([count],index)=>'<div class="perf-bucket"><span>'+labels[index].replace('<','&lt;')+'</span>'+
      perfBar(speeds[index],max)+'<span>'+(count?speeds[index].toFixed(1):'—')+'</span><span class="muted">'+count+' 次</span></div>').join('')+
    (row.buckets.some(([count])=>count>0 && count<5)?'<small style="margin-top:10px;color:var(--warn)">少于 5 次的分组仅供参考</small>':'')+
    '<div class="perf-facts">'+facts.map(([label,value])=>'<div><small>'+label+'</small><b>'+value+'</b></div>').join('')+'</div>';
}
/* Model ranking: combine raw counts before calculating any rates. */
function rankModels(groups, metric){
  const totals = new Map();
  for(const row of groups){
    if(!totals.has(row.id)) totals.set(row.id,{id:row.id,configs:0});
    const model=totals.get(row.id);
    model.configs++;
    for(const key of ['output','count','input_tokens','input_samples','ms','cached','cache_input','accepted','drafted']){
      model[key]=(model[key] || 0)+(Number(row[key]) || 0);
    }
  }
  const rows=[];
  for(const m of totals.values()){
    const value={
      output:m.output, input:m.input_samples ? m.input_tokens : null, count:m.count,
      speed:m.ms>0 ? 1000*m.output/m.ms : null,
      average:m.count>0 ? m.output/m.count : null, duration:m.ms/1000,
      cache:m.cache_input>0 ? 100*m.cached/m.cache_input : null,
      draft:m.drafted>0 ? 100*m.accepted/m.drafted : null
    }[metric];
    if(Number.isFinite(value)) rows.push({...m,value});
  }
  rows.sort((a,b)=>b.value-a.value || b.count-a.count || String(a.id).localeCompare(String(b.id)));
  rows.forEach((row,i)=>{row.rank=i && row.value===rows[i-1].value ? rows[i-1].rank : i+1;});
  return rows;
}
function rankValue(value, metric){
  if(metric==='speed') return value.toFixed(1)+' t/s';
  if(metric==='duration') return value>=3600 ? (value/3600).toFixed(2)+' 小时' : value>=60 ? (value/60).toFixed(1)+' 分钟' : value.toFixed(1)+' 秒';
  if(metric==='cache'||metric==='draft') return value.toFixed(1)+'%';
  return Math.round(value).toLocaleString('zh-CN')+(metric==='count'?' 次':'');
}
let rankExpanded=false;
function renderRanking(){
  const key=$('rank-metric').value;
  const rows=rankModels(perf.groups,key);
  const note={speed:'总输出 ÷ 总生成时间',average:'总输出 ÷ 请求数',input:'仅统计有输入长度记录的请求',cache:'复用 Token ÷ 可统计输入 Token',draft:'接受 Token ÷ 草稿 Token',duration:'仅计生成耗时'}[key];
  $('rank-note').textContent='全部模型 · 跨配置合并 · 时段与历史推理表现同步'+(note?' · '+note:'');
  const visible=rankExpanded ? rows : rows.slice(0,5);
  const max=key==='cache'||key==='draft'?100:rows[0]?.value;
  $('rank-list').innerHTML=visible.map(row=>{
    const name=perfName(row);
    const detail=(key==='input'?row.input_samples:row.count).toLocaleString('zh-CN')+' 次请求 · '+row.configs+' 套配置';
    return '<li class="rank-entry'+(row.rank===1?' leading':'')+'"><span class="rank-place">'+row.rank+'</span>'+
      '<span class="rank-name">'+esc(name)+'<small>'+detail+'</small></span>'+perfBar(row.value,max)+
      '<strong class="rank-value">'+rankValue(row.value,key)+'</strong></li>';
  }).join('');
  $('rank-status').textContent=perf.loadError?'请求记录读取失败，稍后自动重试':!rows.length ?
    (perf.groups.length?'此时段没有该指标的有效数据':'所选时段暂无请求记录') :
    (perf.unavailable?.length?'部分来源暂时无法同步，显示已有记录':'');
  const more=$('rank-more');
  more.hidden=rows.length<=5;
  more.textContent=rankExpanded?'收起':'展开全部 '+rows.length+' 个模型';
  more.setAttribute('aria-expanded',String(rankExpanded));
}
$('rank-metric').onchange=()=>{rankExpanded=false;renderRanking();};
$('rank-more').onclick=()=>{rankExpanded=!rankExpanded;renderRanking();};
$('rank-period').onchange=()=>setPerfPeriod($('rank-period').value);

function renderPerformance(){
  const sort = $('perf-sort').value, model = $('perf-model').value;
  const rows = perf.groups.filter(row=>!model || model===row.id).sort((left,right)=>right[sort]-left[sort]);
  $('perf-body').hidden = !rows.length;
  $('perf-status').textContent = !rows.length ? '所选时段暂无可用的请求记录' :
    (perf.unavailable?.length ? '暂时无法同步 '+perf.unavailable.join('、')+'，显示已保存的记录' : '');
  if(!rows.length) return;
  const sum = key=>rows.reduce((total,row)=>total+row[key],0);
  const kpis = [['有效请求',sum('count').toLocaleString(),rows.length+' 套运行配置'],
    ['生成速度',(1000*sum('output')/sum('ms')).toFixed(1)+' t/s','按生成耗时加权'],
    ['输出 Token',fmtTok(sum('output')),'平均每次 '+fmtTok(Math.round(sum('output')/sum('count')))],
    ['缓存命中率',sum('cache_input')?(100*sum('cached')/sum('cache_input')).toFixed(1)+'%':'—',
      sum('cache_input')?'复用 '+fmtTok(sum('cached'))+' / 输入 '+fmtTok(sum('cache_input')):'暂无缓存记录'],
    ['草稿接受率',sum('drafted')?(100*sum('accepted')/sum('drafted')).toFixed(1)+'%':'—',
      sum('drafted')?'接受 '+fmtTok(sum('accepted'))+' / '+fmtTok(sum('drafted')):'暂无草稿计数']];
  $('perf-kpis').innerHTML = kpis.map(([label,value,detail])=>'<div><small>'+label+'</small><strong>'+value+'</strong><small>'+detail+'</small></div>').join('');
  const visible = perf.expanded ? rows : rows.slice(0,5);
  const selected = visible.find(row=>perfKey(row)===perf.selected) || visible[0];
  perf.selected = perfKey(selected);
  $('perf-list').innerHTML = visible.map(row=>{
    const value = sort==='count'?row.count+' 次':sort==='output'?fmtTok(row.output):row.tps.toFixed(1)+' t/s';
    return '<button class="perf-row" data-key="'+esc(perfKey(row))+'" aria-pressed="'+(row===selected)+'">'+
      '<span><b>'+esc(perfName(row))+'</b><small>'+esc(perfConfig(row))+'</small></span>'+
      perfBar(row[sort],rows[0][sort])+'<span><b>'+value+'</b><small>'+
      (sort==='count'?row.tps.toFixed(1)+' t/s':row.count+' 次')+'</small></span></button>';
  }).join('');
  $('perf-more').hidden = rows.length<=5;
  $('perf-more').textContent = perf.expanded ? '收起' : '展开全部 '+rows.length+' 套配置';
  renderPerfDetail(selected);
}
async function loadPerformance(force=false){
  if(VIEW!=='usage' || (!force && (perf.pending || Date.now()-perf.updated<15000))) return;
  const request = ++perf.request;
  perf.pending = true;
  if(force || !perf.updated) $('perf-status').textContent = '正在汇总请求记录…';
  try{
    const result = await getJSON('/api/performance?period='+perf.period);
    if(request!==perf.request) return;
    if(!result.ok) throw Error();
    const changed = JSON.stringify(perf.groups)!==JSON.stringify(result.groups);
    perf.groups = result.groups;
    const redrawRank=changed || force || !perf.updated || perf.loadError || String(perf.unavailable)!==String(result.unavailable);
    perf.unavailable = result.unavailable;
    perf.loadError=false;
    if(redrawRank) renderRanking();
    const picker = $('perf-model');
    if(picker.options.length!==CATALOG.length+1){
      picker.replaceChildren(new Option('全部模型',''),...CATALOG.map(model=>new Option(model.name,model.id)));
    }
    if(changed || force || !perf.updated || $('perf-status').textContent || result.unavailable.length) renderPerformance();
    perf.updated = Date.now();
  }catch(error){
    if(request===perf.request){
      perf.loadError=true;
      $('perf-status').textContent = '历史记录暂时无法读取，稍后自动重试';
      renderRanking();
    }
  }finally{
    if(request===perf.request) perf.pending=false;
  }
}
$('perf-period').addEventListener('click',event=>{
  const choice = event.target.closest('[data-span]');
  if(!choice) return;
  setPerfPeriod(choice.dataset.span);
});
function setPerfPeriod(period){
  perf.period=period;
  $('rank-period').value=period;
  for(const button of $('perf-period').children) button.setAttribute('aria-pressed',String(button.dataset.span===period));
  $('perf-body').hidden=true;
  perf.groups=[];
  perf.updated=0;
  rankExpanded=false;
  $('rank-list').replaceChildren();
  $('rank-more').hidden=true;
  $('rank-status').textContent='正在汇总请求记录…';
  loadPerformance(true);
}
$('perf-model').onchange = $('perf-sort').onchange = ()=>{
  perf.selected=''; perf.expanded=false; renderPerformance();
};
$('perf-more').onclick = ()=>{perf.expanded=!perf.expanded;renderPerformance()};
$('perf-list').onclick = event=>{
  const button=event.target.closest('.perf-row');
  if(!button) return;
  perf.selected=button.dataset.key;
  for(const item of $('perf-list').children) item.setAttribute('aria-pressed',String(item===button));
  renderPerfDetail(perf.groups.find(row=>perfKey(row)===perf.selected));
};

function renderMonitor(s){
  loadPerformance();
  const gpus = s.gpus || [], runs = s.servers || [], ram = s.ram || {total:0,used:0,free:0,pct:0};
  $('mon-ts').textContent = s.ts || '--';

  // 状态卡
  let state = 'unloaded', label = '等待请求 · 当前没有模型运行', detail = '';
  if(runs.length){
    const allReady = runs.every(r=>r.ready);
    const anyGen = runs.some(r=>r.generating);
    if(!allReady){
      state = 'loading'; label = '模型加载中';
      detail = runs.filter(r=>!r.ready).map(r=>r.name + ' · ' + (r.stage || '加载中')).join('；');
    } else if(anyGen){
      state = 'generating'; label = '正在生成';
      detail = runs.filter(r=>r.generating).map(r=>r.name).join('、');
    } else {
      state = 'ready'; label = '模型已就绪';
      detail = runs.map(r=>r.name).join('、');
    }
  }
  const ST = [['unloaded','未加载'],['loading','加载中'],['ready','就绪'],['generating','生成中']];
  $('mon-state').innerHTML =
    '<div class="card-h" style="margin-bottom:8px"><span class="t">模型状态</span>' +
      '<span class="mbadges">'+ST.map(([k,l])=>'<span class="mbadge'+(state===k?' on':'')+'">'+l+'</span>').join('')+'</span></div>' +
    '<div class="state-row"><span class="state-label">'+esc(label)+'</span>' +
      (detail ? '<span class="muted">'+esc(detail)+'</span>' : '') + '</div>' +
    '<div class="bar"><i style="width:'+(state==='unloaded'?0:100)+'%"></i></div>';

  // 指标格
  let tok = null, maxUtil = 0, maxTemp = 0;
  runs.forEach(r=>{ const mt = r.metrics || {}; if(mt.ok && mt.tok_s != null) tok = Math.max(tok || 0, mt.tok_s); });
  let hotIdx = 0, hotTemp = -1, maxUtilIdx = 0;
  gpus.forEach(g=>{ if((g.util || 0) > maxUtil){ maxUtil = g.util || 0; maxUtilIdx = g.index; } if((g.temp || 0) > hotTemp){ hotTemp = g.temp || 0; hotIdx = g.index; } maxTemp = Math.max(maxTemp, g.temp || 0); });
  const vUsed = gpus.reduce((a,g)=>a+g.mem_used,0), vTot = gpus.reduce((a,g)=>a+g.mem_total,0);
  const cell = (label, val, unit, sub, bars) =>
    '<div class="mcell"><div class="ml">'+esc(label)+'</div>' +
    '<div class="mv">'+val+(unit?'<small>'+unit+'</small>':'')+'</div>' +
    (sub ? '<div class="ms">'+sub+'</div>' : '') + (bars || '') + '</div>';
  const utilBars = MHIST.util[maxUtilIdx]||[];
  $('mon-metrics').innerHTML =
    cell('生成速度', tok == null ? '—' : tok, 'tok/s',
         runs.length ? '当前实例实时输出' : '无运行实例',
         barsM(MHIST.tok, null, 'hi')) +
    cell('显存占用', pct(vUsed, vTot), '%',
         '已用 '+mib2gib(vUsed)+' / 共 '+mib2gib(vTot),
         barsM(MHIST.vram, 100, '')) +
    cell('GPU 利用率', Math.round(maxUtil), '%',
         '两张卡最高值', barsM(utilBars, 100, 'vio')) +
    cell('GPU 温度', Math.round(maxTemp), '°C',
         gpus.length ? ('最高 GPU'+hotIdx) : '无显卡数据', barsM(MHIST.temp[hotIdx]||[], 100, 'ok')) +
    cell('系统内存', ram.pct || 0, '%',
         '已用 '+gib(ram.used || 0)+' · 可用 '+gib(ram.free || 0),
         barsM(MHIST.ram, 100, '')) +
    cell('运行实例', runs.length, '/ '+CATALOG.length,
         runs.length ? '可双卡并行' : '待机');

  // 每张显卡
  const dspineRuns = runs.filter(r=>r.metrics?.dspine);
  $('mon-dspine').innerHTML = dspineRuns.map(run=>{
    const d = run.metrics.dspine;
    const show = (v,unit) => v == null ? '—' : esc(v) + unit;
    return '<div class="card-h"><span class="t">DSpine · '+esc(run.name)+'</span></div>' +
      '<div class="mmetrics">' +
      cell('草稿接受率', show(d.acceptance,'%'), '', d.generated == null ? '等待完成请求' : esc(d.accepted)+' / '+esc(d.generated)+' Token') +
      cell('平均接受长度', show(d.mean_length,''), 'Token', '最近完成请求，含主模型 Token') +
      cell('草稿长度', show(d.draft_length,''), 'Token', '每轮草稿上限') +
      cell('速度倍率', show(d.speedup,'×'), '', d.reference_tps == null ? '无基线' : '相对历史普通推理 '+esc(d.reference_tps)+' t/s · 8K 单卡基线') +
      '</div>';
  }).join('');
  $('mon-gpus').innerHTML = gpus.length ? gpus.map(g=>{
    const up = pct(g.mem_used, g.mem_total);
    return '<div class="gcard mon-gcard">' +
      '<div class="ghead"><b>GPU '+g.index+'</b>' +
        '<span class="chip">'+mib2gib(g.mem_total)+'</span>' +
        '<span class="nm">'+esc(g.name)+'</span></div>' +
      '<div class="mrow"><span>显存</span><b>'+mib2gib(g.mem_used)+' / '+mib2gib(g.mem_total)+'（'+up+'%）</b></div>' +
      bar(g.mem_used, g.mem_total, 70, 90) +
      '<div class="mrow"><span>利用率</span><b>'+Math.round(g.util)+'%</b></div>' +
      barsM(MHIST.util[g.index]||[], 100, 'vio') +
      '<div class="mrow"><span>温度</span><b>'+Math.round(g.temp)+'°C</b></div>' +
      barsM(MHIST.temp[g.index]||[], 100, 'ok') +
    '</div>';
  }).join('') : '<div class="gcard">无显卡数据</div>';

  // 运行实例表
  $('mon-runcount').textContent = runs.length ? (runs.length + ' 个实例运行中') : '无运行实例';
  const rows = runs.map(r=>{
    const mt = r.metrics || {};
    return '<tr>' +
      '<td><b>'+esc(r.name)+'</b><br><span class="muted">'+esc(r.alias||'')+'</span></td>' +
      '<td>'+engineName(r.engine,r.id)+'</td>' +
      '<td class="num">'+r.port+'</td>' +
      '<td class="num">'+(r.ctx ? r.ctx.toLocaleString() : '—')+'</td>' +
      '<td>'+(r.vision ? '视觉开' : '视觉关')+'</td>' +
      '<td>'+esc(r.engine==='magnitude'?'自动':gpuLabelShort(r.gpu_mode))+'</td>' +
      '<td><span class="'+ledClass(r,true)+'"></span>'+(r.ready ? (r.generating ? '生成中' : '就绪') : '加载中')+'</td>' +
      '<td class="num">'+(mt.ok && mt.tok_s != null ? mt.tok_s : '—')+'</td>' +
      '<td class="num">'+(mt.ok && mt.tokens_total != null ? mt.tokens_total.toLocaleString() : '—')+'</td>' +
      '<td class="num">'+uptime(r.uptime_sec)+'</td>' +
    '</tr>';
  }).join('');
  $('mon-runs').innerHTML = rows || '<tr><td colspan="10" class="muted">当前没有运行实例</td></tr>';

  // Token 用量面板
  const us = s.usage || {}, td = us.today || {};
  const totOut = us.total_tokens_out || 0;
  const live = us.live || [];
  const modelRows = Object.entries(us.model_stats || {}).flatMap(([id, model]) =>
    Object.entries(model.engines || {}).map(([engine, stat])=>{
      const draft = stat.dspine_latest || {};
      const totals = stat.draft_totals || {};
      const acceptance = totals.generated ? (100*totals.accepted/totals.generated).toFixed(1)+'%' : '—';
      const mean = totals.requests ? (totals.mean_sum/totals.requests).toFixed(2) : '—';
      const speed = stat.generation_seconds > 0 ? (stat.output / stat.generation_seconds).toFixed(1) : '—';
      return '<tr><td><b>'+esc(model.name || id)+'</b></td><td>'+engineName(engine,id)+'</td>' +
        '<td class="num">'+(stat.instances || 0)+'</td><td class="num">'+fmtTok(stat.input || 0)+'</td>' +
        '<td class="num">'+fmtTok(stat.output || 0)+'</td><td class="num">'+speed+'</td>' +
        '<td class="num" title="'+(draft.acceptance == null ? '' : '最近请求 '+esc(draft.acceptance)+'%')+'">'+acceptance+'</td>' +
        '<td class="num">'+mean+'</td><td class="num">'+(draft.draft_length == null ? '—' : esc(draft.draft_length))+'</td>' +
        '<td class="num">'+(draft.speedup == null ? '—' : esc(draft.speedup)+'×')+'</td></tr>';
    }));
  $('usage-model-stats').innerHTML = modelRows.join('') || '<tr><td colspan="10" class="muted">使用模型后自动累计</td></tr>';
  $('mon-usage-today').innerHTML =
    cell('今日输出', fmtTok(td.tokens_out || 0), '', '实例停止时结算累计') +
    cell('今日输入', fmtTok(td.tokens_prompt || 0), '', 'prompt tokens') +
    cell('今日会话', td.sessions || 0, ' 次', '启动→停止计一次') +
    cell('累计输出', fmtTok(totOut), '', '近 ' + ((us.trend || []).length ? '7' : '0') + ' 天合计');
  $('mon-usage-live').innerHTML = live.length
    ? '<div style="border-top:1px solid var(--line2);margin-top:16px">' + live.map(l=>'<div style="display:flex;align-items:center;gap:8px;margin:10px 0;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap"><b>在途实例</b><span class="muted">|</span><b>'+esc(l.name||'—')+'</b><span class="muted">|</span>' +
        '<span class="muted">输出 '+fmtTok(l.tokens_out||0)+' · 输入 '+fmtTok(l.tokens_prompt||0)+
        ' · 已运行 '+uptime(l.duration_sec||0)+' · 平均 '+esc(l.avg_tok_s||0)+' tok/s</span></div>').join('') + '</div>'
    : '';
  const sess = us.sessions || [];
  $('mon-usage-sessions').innerHTML = sess.length ? sess.slice().reverse().map(x=>
    '<tr>' +
      '<td>'+esc((x.ended||'').slice(5))+'</td>' +
      '<td><b>'+esc(x.name||x.id||'—')+'</b></td>' +
      '<td>'+engineName(x.engine,x.id)+'</td>' +
      '<td class="num">'+(x.tokens_out||0).toLocaleString()+'</td>' +
      '<td class="num">'+(x.tokens_prompt||0).toLocaleString()+'</td>' +
      '<td class="num">'+uptime(x.duration_sec||0)+'</td>' +
      '<td class="num">'+(x.avg_tok_s||'—')+'</td>' +
    '</tr>').join('')
    : '<tr><td colspan="7" class="muted">暂无记录——启动并停止一次模型后这里会出现会话</td></tr>';
  const trend = us.trend || [];
  const tmax = Math.max(1, ...trend.map(t=>t.tokens_out||0));
  $('mon-usage-trend').innerHTML = trend.length ? trend.map(t=>{
    const w = Math.round((t.tokens_out||0) * 100 / tmax);
    return '<div class="kv" style="margin:3px 0"><span class="muted" style="width:74px;display:inline-block">'+esc((t.date||'').slice(5))+'</span>' +
      '<div class="bar" style="display:inline-block;width:calc(100% - 150px);vertical-align:middle"><i style="width:'+w+'%"></i></div>' +
      '<b style="margin-left:8px">'+fmtTok(t.tokens_out||0)+'</b>' +
      '<span class="muted" style="margin-left:6px">('+(t.sessions||0)+' 次)</span></div>';
  }).join('') : '<div class="muted">暂无数据</div>';
}
