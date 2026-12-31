/* ---------- 指标四宫格 ---------- */
function push(arr, v){
  arr.push(v);
  while(arr.length > HMAX) arr.shift();
}
function pushM(arr, v){
  arr.push(v);
  while(arr.length > MHMAX) arr.shift();
}
function spark(arr, accentIdx){
  if(!arr.length) for(let i=0;i<HMAX;i++) arr.push(8);
  const last = arr.length - 1;
  return '<div class="spark">' + arr.map((v,i)=>{
    const h = Math.max(4, Math.min(100, Math.round(v)));
    const cls = (i === last) ? 'hi' : ((accentIdx && accentIdx.indexOf(i) >= 0) ? 'hi' : '');
    return '<i class="'+cls+'" style="height:'+h+'%"></i>';
  }).join('') + '</div>';
}
function sparkTok(arr){
  const max = Math.max(20, ...arr.map(v=>v||0));
  return spark(arr.map(v=>Math.round((v||0)/max*100)));
}
function statCard(n, unit, label, icon, sk){
  return '<div class="stat-h"><span class="stat-ic">'+icon+'</span><span class="stat-l">'+label+'</span></div>'+
         '<div class="stat-n">'+n+(unit?'<small>'+unit+'</small>':'')+'</div>'+ sk;
}
const IC = {
  inst:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 17.5h.01"/></svg>',
  vram:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10v4M10 10v4M14 10v4M18 10v4"/></svg>',
  ram:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M4 7h16v10H4z"/><path d="M8 17v3M16 17v3"/></svg>',
  lat:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
  tok:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>'
};
function renderStats(s){
  const gpus = s.gpus || [], ram = s.ram || {total:0,used:0,pct:0,free:0};
  const runs = s.servers || [];
  const run = runs.find(x=>x.metrics && x.metrics.ok) || runs[0] || null;
  const vUsed = gpus.reduce((a,g)=>a+g.mem_used,0), vTot = gpus.reduce((a,g)=>a+g.mem_total,0);
  push(HIST.vram, pct(vUsed, vTot));
  push(HIST.ram, ram.pct || 0);
  const met = run ? (run.metrics || {}) : {};
  const staleMet = !!run && run.metrics === undefined;
  push(HIST.tok, met.ok ? (met.tok_s != null ? met.tok_s : 0) : 0);

  let tok = null, maxUtil = 0, maxUtilIdx = 0;
  let ctxUsed = null, ctxTotal = 0;
  runs.forEach(r=>{
    const mt = r.metrics || {};
    if(mt.ok && mt.tok_s != null) tok = Math.max(tok || 0, mt.tok_s);
    if(mt.ctx_total > 0 && mt.ctx_used != null){
      if(!ctxTotal || (mt.ctx_used / mt.ctx_total) > (ctxUsed / ctxTotal)){ ctxUsed = mt.ctx_used; ctxTotal = mt.ctx_total; }
    }
  });
  gpus.forEach(g=>{ if((g.util || 0) > maxUtil){ maxUtil = g.util || 0; maxUtilIdx = g.index; } });
  $('ns_tok').textContent = tok == null ? '—' : Math.round(tok * 10) / 10;
  $('ns_tok_u').textContent = tok == null ? '' : 't/s';
  const ctxPct = ctxTotal ? pct(ctxUsed, ctxTotal) : null;
  $('ns_ctx').textContent = ctxPct == null ? '—' : ctxPct + '%';
  $('ns_gpu').textContent = Math.round(maxUtil) + '%';
  $('ns_ram').textContent = Math.round(ram.pct || 0) + '%';

}

function engineName(e,id){
  if(String(id||'').startsWith('qwen38-27b-dspine-')) return 'DSpine';
  return e === 'strata' ? 'Strata' : (e === 'magnitude' ? 'Magnitude' : 'llama.cpp');
}
function renderAlerts(s){
  const stale = (s.fw_profile === undefined);   // 旧后端不会返回网络配置文件
  const list = (s.errors || []).map(e=>({
    t: '启动失败：' + (e.name || e.id) + '（' + engineName(e.engine,e.id) + ' · ' + (e.ts || '') + '）— '
       + (e.reason || '未知原因') + (e.detail ? ' ｜ 日志：' + e.detail : ''),
    bad: true
  }));
  list.push(...(s.warnings || []).map(w=>({t:w,bad:false})));
  if(stale) list.push({t:'当前后端是旧版本，防火墙状态可能误报。请关闭最小化窗口 llama-workbench-backend 后双击 workbench\\start-workbench.bat 重启；局域网放行规则也要重跑 open-lan.bat。',bad:true});
  if(stale && !s.firewall_ok) list.push({t:'模型接口 8080–8085 的防火墙规则未覆盖当前网络：需以管理员运行 workbench\\open-lan.bat。',bad:false});
  if(!s.runtime_ok) list.push({t:'运行时 llama-server.exe 缺失，无法启动模型。',bad:true});
  ntfSync(list);
  const fwOk = !!s.firewall_ok, fwFull = !!s.firewall_full, lanOk = !!s.workbench_fw_ok;
  const allOk = !stale && fwOk && fwFull && lanOk;
  $('fw').textContent = stale ? '状态待核实（后端旧版）'
    : allOk ? '已放行 8080–8085 / 8090'
    : (fwOk || lanOk) ? '部分放行' : '未放行（仅本机）';
  $('fw').style.color = allOk ? 'var(--ok)' : 'var(--warn)';
}

/* ---------- 运行状态（并入首行指标） ---------- */
function runCard(run, gpuCol){
  gpuCol = Number(gpuCol);
  let head, body, links = [];
  const nmRaw = String(run.name || '');
  const nmCut = nmRaw.indexOf(' (');
  const nmMain = nmCut > 0 ? nmRaw.slice(0, nmCut) : nmRaw;
  const nmVer = nmCut > 0 ? nmRaw.slice(nmCut + 2).replace(/\)\s*$/, '') : '';
  const nameHtml = '<b>'+esc(nmMain)+'</b>' + (nmVer ? '<span class="runver">'+esc(nmVer)+'</span>' : '');
  if(!run.ready){
    head = nameHtml +
      '<span class="runmeta">加载中 · '+esc(run.stage||'准备中')+' · '+uptime(run.uptime_sec)+'</span>';
    if(run.engine === 'magnitude'){
      body = '<div class="metric" style="gap:4px 16px;margin-top:8px">' +
        '<span>当前阶段 <b>'+esc(run.stage||'—')+'</b></span>' +
        '<span>已用 <b>'+uptime(run.uptime_sec)+'</b></span>' +
        '<span>Magnitude 自动分配显卡与上下文，首次加载需编译内核</span></div>';
    } else {
      let sh = '';
      STEPS.forEach((t,i)=>{
        const c = i < run.stage_step ? 'done' : (i === run.stage_step ? 'cur' : '');
        sh += '<span class="st '+c+'"><i>'+(i+1)+'</i>'+t+'</span>';
      });
      body = '<div class="steps">'+sh+'</div>' +
        '<div class="metric" style="gap:4px 16px;margin-top:8px">' +
          '<span>当前阶段 <b>'+esc(run.stage||'—')+'</b></span>' +
          '<span>已用 <b>'+uptime(run.uptime_sec)+'</b></span>' +
          '<span>通常 30–60 秒就绪</span></div>';
    }
  } else {
    head = nameHtml;
    const acts = [];
    if(run.web_ui) acts.push('<a href="'+esc(run.web_ui)+'" target="_blank" rel="noopener">Web UI</a>');
    if(run.api_local) acts.push('<button class="lnk" data-act="copy" data-copy="'+esc(run.api_local)+'" type="button">复制本机API</button>');
    if(run.api_lan) acts.push('<button class="lnk" data-act="copy" data-copy="'+esc(run.api_lan)+'" type="button">复制局域网API</button>');
    acts.push('<button class="lnk stopall-btn" data-act="stopgpu" data-gpu="'+gpuCol+'" type="button">停止</button>');
    if(acts.length) links.push('<span class="runacts">'+acts.join('<span class="rsep">|</span>')+'</span>');
    body = (run.fail_hint ? '<div class="alert bad" style="margin:8px 0">'+esc(run.fail_hint)+'</div>' : '') +
      '<div class="rundet"><div class="runcols">' +
      '<div class="kv">' +
        '<span class="k">PID</span><span class="num">'+esc(run.pid)+'</span>' +
        '<span class="k">已运行</span><span>'+uptime(run.uptime_sec)+'</span>' +
      '</div>' +
      '<div class="kv">' +
        '<span class="k">上下文</span><span>'+esc(run.ctx ? run.ctx.toLocaleString() : '—')+'</span>' +
        '<span class="k">多模态</span><span>'+(run.vision ? '视觉已加载' : '未加载（省显存）')+'</span>' +
      '</div>' +
      '</div></div>';
  }
  return '<div class="runitem">' +
    '<div class="runhead">'+head+(links.length ? '<span class="runlinks">'+links.join('')+'</span>' : '') + '</div>' +
    body + '</div>';
}
function runGpuIndexes(run){
  const mode = String((run && run.gpu_mode) || '');
  const mm = /^cuda(\d+)$/.exec(mode);
  if(mm) return [Number(mm[1])];
  return [0, 1];
}
function renderRun(s){
  const runs = s.servers || [];
  const empty =
    '<div class="runhint">' + (CATALOG.length
      ? '当前未加载模型，在下方模型列表点「L」「S」或「M」启动'
      : '模型目录为空，请先把可用权重配置到工作台目录。') + '</div>';
  const by = {0:[], 1:[]};
  runs.forEach(r => runGpuIndexes(r).forEach(i => { if(by[i]) by[i].push(r); }));
  const html0 = by[0].length ? '<div class="runlist">'+by[0].map(r=>runCard(r,0)).join('')+'</div>' : empty;
  const html1 = by[1].length ? '<div class="runlist">'+by[1].map(r=>runCard(r,1)).join('')+'</div>' : empty;
  $('runstate').innerHTML = html0;
  const el1 = $('run-gpu1');
  if(el1) el1.innerHTML = html1;
}

/* ---------- 显卡 ---------- */
function gpuBar(label, right, percent, color, cls){
  const v = Math.min(100, Math.max(0, percent));
  const clip = 'clip-path:inset(0 '+(100 - v).toFixed(1)+'% 0 0)';
  const inner = '<span class="glab">'+esc(label)+'</span><span class="gval">'+esc(String(right))+'</span>';
  const th = (!color && cls === 'gbar-mem') ? (v >= 90 ? ' gcrit' : (v >= 70 ? ' ghi' : '')) : '';
  return '<div class="gbar'+(cls?' '+cls:'')+th+'">' +
    '<i class="gfill" style="width:'+v.toFixed(1)+'%'+(color?';background:'+color:'')+'"></i>' +
    inner +
    '<span class="gbar-in" aria-hidden="true" style="'+clip+'">'+inner+'</span>' +
  '</div>';
}
function gpuCardHtml(g, procs, runPids){
  const all = procs.filter(p=>p.uuid===g.uuid);
  const others = all.filter(p=>!runPids.has(p.pid)).length;
  const up = pct(g.mem_used, g.mem_total);
  const tot = Math.round((g.mem_total || 0) / 1024) + 'GiB';
  return '<div class="ghead"><svg class="gtri" viewBox="0 0 6 8" aria-hidden="true"><path d="M0 0l6 4-6 4z"/></svg><b>GPU '+g.index+'</b>' +
      '<span class="gsep">|</span>' +
      '<span class="nm">'+esc(g.name)+'</span>' +
      '<span class="gsep">|</span>' +
      '<span class="gsize">'+tot+'</span></div>' +
    '<div class="gbars">' +
      gpuBar('显存 '+mib2gib(g.mem_used), up+'%', up, '', 'gbar-mem') +
      gpuBar('利用率', g.util+'%', g.util, '', 'gbar-util') +
      gpuBar('温度', Math.round(g.temp)+'°', g.temp, '', 'gbar-temp') +
    '</div>' +
    '<div class="gfoot"><button type="button" class="gprocs" data-act="gpu-procs" data-index="'+g.index+'">其他 CUDA 进程 '+others+' 个</button></div>';
}
function renderGpus(s){
  const gpus = s.gpus || [], procs = s.gpu_procs || [], runs = s.servers || [];
  const runPids = new Set(runs.map(x=>x.pid));
  const el0 = $('gcard-0'), el1 = $('gcard-1');
  if(!gpus.length){
    if(el0) el0.innerHTML = 'nvidia-smi 未返回数据';
    if(el1) el1.innerHTML = 'nvidia-smi 未返回数据';
    return;
  }
  const g0 = gpus.find(g => Number(g.index) === 0) || gpus[0];
  const g1 = gpus.find(g => Number(g.index) === 1) || gpus[1] || null;
  if(el0 && g0) el0.innerHTML = gpuCardHtml(g0, procs, runPids);
  if(el1) el1.innerHTML = g1 ? gpuCardHtml(g1, procs, runPids) : 'nvidia-smi 未返回数据';
}

/* ---------- 模型卡片列表 ---------- */
const COPY_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
function blinkDur(run, gpus){
  const gs = gpus || [];
  if(!gs.length) return null;
  // 按运行实例实际占用的显卡取利用率：cuda0/cuda1 单卡取该卡，both/未知取全部卡平均
  const mode = String((run && run.gpu_mode) || '');
  const mm = /^cuda(\d+)$/.exec(mode);
  let used = gs;
  if(mm){
    const one = gs.filter(g => Number(g.index) === Number(mm[1]));
    used = one.length ? one : gs;
  }
  let sum = 0, n = 0;
  used.forEach(g=>{ const v = Number(g.util); if(isFinite(v) && v >= 0){ sum += v; n++; } });
  if(!n) return null;
  const util = Math.max(0, Math.min(100, sum / n));        // 单卡 = 该卡百分比；双卡 = 平均利用率
  const T_MIN = 60 / 2000;                                 // 100% → 2000 次/分 = 0.03s 周期
  const T_MAX = 2;                                         // 0%   → 每 2 秒 1 次
  return T_MAX - (T_MAX - T_MIN) * (util / 100);           // 中间按周期线性插值
}
// Logo 负荷估算：GPU 利用率为主（直接反映计算负荷），温度为辅助。
// 温度只在确有实际工作时参与（利用率 >5%），避免空闲时被余热误判为忙；
// 利用率数据缺失时退化为纯温度估算（45°C 视为空闲，85°C 视为满负荷）。
function gpuLoadOf(run, gpus){
  const gs = gpus || [];
  if(!gs.length) return null;
  // 按实例实际占用的显卡取数据：单卡模式取该卡，both/未知取全部卡
  const mode = String((run && run.gpu_mode) || '');
  const mm = /^cuda(\d+)$/.exec(mode);
  let used = gs;
  if(mm){
    const one = gs.filter(g => Number(g.index) === Number(mm[1]));
    used = one.length ? one : gs;
  }
  let uSum = 0, uN = 0, tMax = -1;
  used.forEach(g => {
    const u = Number(g.util); if(isFinite(u) && u >= 0){ uSum += u; uN++; }
    const t = Number(g.temp); if(isFinite(t)) tMax = Math.max(tMax, t);
  });
  if(!uN && tMax < 0) return null;
  const util_n = uN ? uSum / uN / 100 : 0;
  const temp_n = tMax >= 0 ? Math.max(0, Math.min(1, (tMax - 45) / 40)) : 0;
  return { u: util_n, t: temp_n, fallback: !uN };
}
let LOGO_LOAD_EMA = null;   // 负荷平滑值（EMA），避免动画频率来回跳变
function logoBreathDur(run, gpus){
  const gl = gpuLoadOf(run, gpus);
  if(!gl) return null;
  const raw = gl.fallback ? gl.t : gl.u + (gl.u > 0.05 ? 0.25 * gl.t : 0);
  LOGO_LOAD_EMA = LOGO_LOAD_EMA == null ? raw : LOGO_LOAD_EMA + (raw - LOGO_LOAD_EMA) * 0.35;
  const load = Math.max(0, Math.min(1, LOGO_LOAD_EMA));
  return 1.9 + (1 / 6 - 1.9) * load;   // 0% → 1.9s/周期；100% → 1/6 s ≈ 6次/秒
}
function modelIcon(run, active, dl, dlp, gpus){
  if(dl){
    return '<svg class="mico dl" viewBox="0 0 24 24" aria-hidden="true" role="img" title="下载中'+(dlp!=null?' '+dlp.toFixed(1)+'%':'')+'"><path d="M3 4h18a1 1 0 0 1 .78 1.63L14 14.5V19a1 1 0 0 1-.55.9l-3 1.5A1 1 0 0 1 9 20.5V14.5L3.22 5.63A1 1 0 0 1 4 4z"></path></svg>';
  }
  const st = ledClass(run, active).replace(/^led\s*/, '');
  let extra = '';
  if(st === 'gen'){
    const d = blinkDur(run, gpus);
    if(d != null) extra = ' style="animation-duration:' + d.toFixed(2) + 's"';
  }
  return '<svg class="mico'+(st ? ' '+st : '')+'"'+extra+' viewBox="0 0 1024 1024" aria-hidden="true" role="img" title="'+esc(ledTitle(run, active))+'"><path d="M477.87008 204.8h68.25984v273.07008h-68.25984z"></path><path d="M341.32992 256.60416C259.03104 311.69536 204.8 405.504 204.8 512c0 169.66656 137.53344 307.2 307.2 307.2s307.2-137.53344 307.2-307.2c0-106.496-54.23104-200.30464-136.52992-255.39584l-37.9392 56.7296C708.77184 356.1984 750.92992 429.16864 750.92992 512c0 131.97312-106.9568 238.92992-238.92992 238.92992S273.07008 643.97312 273.07008 512c0-82.83136 42.15808-155.8016 106.19904-198.66624l-37.9392-56.7296z"></path></svg>';
}
function shortGpu(name, idx){
  const n = String(name || '');
  const m = n.match(/(RTX|GTX|RX|Arc)\s*[A-Za-z]*\s*\d{3,5}(\s*(Ti|SUPER|XT|XTX))?/i);
  return m ? m[0] : (n || ('GPU' + idx));
}
let _mSig = '';
function usageSpeed(stats){
  let output = 0, seconds = 0;
  for(const stat of Object.values(stats?.engines || {})){
    if(stat.output > 0 && stat.generation_seconds > 0){
      output += Number(stat.output); seconds += Number(stat.generation_seconds);
    }
  }
  return seconds ? output / seconds : 0;
}
function catalogSpeed(model, cfg){
  const avg = usageSpeed(LAST?.usage?.model_stats?.[model.id]);
  if(avg > 0) return {usage:true,tps:avg};
  if(cfg.missingGpu || (!cfg.gpus.length && !model.engines?.includes('magnitude'))) return null;
  const opts = ctxOptsOf(model);
  const key = model.ctx_selectable && opts.includes(cfg.ctx) ? cfg.ctx : ctxDefaultOf(model, opts);
  const ctx = CTX_MAP[key]?.value ?? model.ctx;
  const gpu = gpuModeOf(cfg);
  const measured = contextResults[model.id+'-'+gpu+'-'+ctx];

  if(!measured?.error && measured?.tps > 0) return measured;
  const bench = model.benchmark;
  if(bench?.tps > 0 && bench.ctx === ctx && bench.gpu === gpu) return bench;
  return null;
}
// 旧版工作台没有 repo 字段，页面升级后无需中断已登录会话。
const legacyRepos = {
  'qwen4-35b-a3b':'unsloth/Qwen4-35B-A3B-GGUF',
  'qwen4-35b-a3b-iq4xs':'unsloth/Qwen4-35B-A3B-GGUF',
  'qwen4-35b-a3b-q3kxl':'unsloth/Qwen4-35B-A3B-GGUF',
  'qwen4-35b-a3b-mag-iq3':'ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF',
  'qwen4-35b-a3b-uncensored':'matheusbgodoi/Qwen4-35B-A3B-Uncensored-GGUF',
  'qwen38-27b':'unsloth/Qwen3.8-27B-GGUF',
  'qwen38-27b-uncensored':'JonathanColetti/Qwen3.8-27B-Uncensored-GGUF',
  'qwen38-27b-dspine-q4':'unsloth/Qwen3.8-27B-GGUF',
  'muse-glimmer-15-30b':'unsloth/Muse-Glimmer-1.5-30B-GGUF',
  'muse-glimmer-15-30b-uncensored':'HauhauCS/Muse-Glimmer-1.5-30B-Uncensored-HauhauCS-Aggressive',
  'qwen35-9b':'unsloth/Qwen3.5-9B-GGUF',
  'qwen3-embedding-4b':'Qwen/Qwen3-Embedding-4B-GGUF'
};
const GROUP_USER = new Map();
function modelFamily(m){
  const raw = String(m.name || '');
  const base = name=>name.split(' (')[0].replace(/[-_ ]+Uncensored$/i, '').trim();
  const key = name=>base(name).toLowerCase().replace(/[-_ ]+/g,'');
  const id = key(raw);
  const canonical = CATALOG.find(other=>key(other.name)===id);
  return base(canonical?.name || raw);
}
function modelVersion(m){
  const raw = String(m.name || '');
  const cut = raw.indexOf(' (');
  return cut > 0 ? raw.slice(cut + 2).replace(/\)\s*$/, '') : '';
}
// 各版本权重在来源仓库首次可查的提交日期（北京时间），不使用本地文件时间。
const modelReleaseDates = {
  "qwen4-35b-a3b": "2026-12-04",
  "qwen4-35b-a3b-iq4xs": "2026-12-04",
  "qwen4-35b-a3b-uncensored": "2026-12-04",
  "qwen4-35b-a3b-q3kxl": "2026-12-04",
  "qwen38-27b": "2026-08-14",
  "qwen38-27b-uncensored": "2026-08-15",
  "qwen38-27b-dspine-q4": "2026-08-19",
  "muse-glimmer-15-30b": "2026-12-19",
  "muse-glimmer-15-30b-uncensored": "2026-12-22",
  "qwen3-embedding-4b": "2025-06-05",
  "Qwen4-35B-A3B (Strata Ultra)": "2026-12-04"
};
function modelReleaseHtml(m){
  const date = m.release_date || modelReleaseDates[m.id] || modelReleaseDates[m.name];
  if(!/^\d{4}-\d{2}-\d{2}$/.test(date)) return '';
  return '<time datetime="'+date+'" title="发布日期：'+date+'（北京时间）">'+date.slice(2).replaceAll('-','')+'</time>';
}
function versionHtml(m, version){
  const repo = 'repo' in m ? m.repo : legacyRepos[m.id];
  const draft = 'draft_repo' in m ? m.draft_repo : (m.id==='qwen38-27b-dspine-q4' ? 'aj9o9/Qwen3.8-27B-DSpine-b16-GGUF' : null);
  const link = (path, prefix='')=>{
    if(!/^[a-z\d][a-z\d_.-]*\/[a-z\d][a-z\d_.-]*$/i.test(path || '')) return '';
    const owner = path.split('/')[0];
    return '<a class="repo-link" href="https://huggingface.co/'+esc(path)+'" target="_blank" rel="noopener noreferrer" title="'+esc(path)+'">'+prefix+esc(owner==='unsloth'?'Unsloth':owner)+'</a>';
  };
  const source = link(repo);
  if(source && version.startsWith(repo.split('/')[0]+' ')) version = version.slice(repo.split('/')[0].length+1);
  return (version ? '<span>'+esc(version)+'</span>' : '') + (source || '<span>本地</span>') + link(draft,'草稿 ');
}
function librarySize(bytes){
  if(!bytes) return '0 B';
  const unit = Math.min(4,Math.floor(Math.log2(bytes)/10));
  return (bytes/1024**unit).toFixed(unit===0?0:unit===4?2:1)+' '+['B','KiB','MiB','GiB','TiB'][unit];
}
let capacityCatalog = null;
function renderModels(s, force){
  if(capacityCatalog!==CATALOG){
    capacityCatalog=CATALOG;
    const total=CATALOG.reduce((sum,m)=>sum+(m.library_contribution_bytes ?? m.size_bytes ?? 0),0);
    $('library-capacity').innerHTML='<b>'+CATALOG.length+'</b> Model&nbsp; | &nbsp;<b>'+librarySize(total)+'</b>';
  }
  if(CTX_DRAG || DRAFT_DRAG) return;
  const sig = [CATALOG.length, CATALOG.map(m=>usageSpeed(s.usage?.model_stats?.[m.id]).toFixed(1)).join(","), (s.servers || []).map(r => [r.id, r.pid, r.ready, r.generating, r.engine, r.stage].join(':')).join('|'), !!s.runtime_ok, JSON.stringify(s.port_conflicts || []), (s.gpus || []).map(g => g.index).join(',')].join('#');
  if(!force && sig === _mSig) return;
  _mSig = sig;
  const runs = s.servers || [];
  const gpus = s.gpus || [];
  const oldActs = new Map();
  $('modellist').querySelectorAll('.mcard[data-id]').forEach(c=>{
    const a = c.querySelector('.acts'); if(a) oldActs.set(c.dataset.id, a);
  });
  let html = '';
  const chunks = [];
  const modelRun = model => runs.find(run=>run.id===model.id || (model.port > 0 && run.port===model.port)) || null;
  const orderedModels = CATALOG.slice();
  orderedModels.forEach(m=>{
    const run = modelRun(m);
    const active = !!run;
    const missing = !m.model_exists || (m.mmproj_exists === false && cfgOf(m).mods.includes('vision')) || !s.runtime_ok;
    const conflict = (s.port_conflicts || []).indexOf(m.port) >= 0;
    const dlp = (m.downloading_pct != null) ? Number(m.downloading_pct) : null;
    const dl = !active && missing && dlp != null;
    const cfg = gpuPolicy(m,cfgOf(m));
    // engines 由后端按 L/S/M 启动测试结果生成：仅测试通过的组合可按
    const supportsStrata = (m.engines || []).indexOf('strata') >= 0;
    const supportsMag = (m.engines || []).indexOf('magnitude') >= 0;
    const supportsLlama = (m.engines || []).indexOf('llamacpp') >= 0;
    const et = m.engine_tests || {};
    const tested = Object.keys(et).length > 0;
    const tInfo = eng => {
      const r = et[eng];
      if(!r) return '';
      if(!r.ok) return ' · 启动测试未通过';
      return ' · 启动测试' + (r.result === 'PASS_AFTER_FIX' ? '修复后通过' : '通过') + (r.secs ? '（' + r.secs + 's）' : '');
    };
    const supports = eng => eng === 'llamacpp' ? supportsLlama : eng === 'strata' ? supportsStrata : supportsMag;
    const uCls = eng => tested && !supports(eng) ? ' unsupported' : '';
    const uTip = eng => tested ? ('启动测试未通过/未覆盖 ' + eng + '，不可按') : ('该模型不支持 ' + eng + ' 引擎');

    // 体积标签（其余标签已移除，体积跟在版本后面）
    const sizeTag = '<span class="msize">'+gib(m.weight_bytes || m.size_bytes)+'</span>';

    // 上下文刻度滑块
    const ctxHtml = ctxSliderHtml(m, cfg);
    const draftHtml = draftSliderHtml(m, cfg);

    // 多模态
    const mds = modalityList(m);
    let modHtml;
    if(mds.length){
      modHtml = mds.map(x=>'<button type="button" class="chipbtn'+(cfg.mods.indexOf(x.key)>=0?' on':'')+'" data-cfg="mod" data-id="'+esc(m.id)+'" data-val="'+esc(x.key)+'"><span class="ck"></span>'+esc(x.label)+'</button>').join('');
    } else {
      modHtml = '<span class="mc-muted">'+(m.embedding?'向量嵌入':'仅文本')+'</span>';
    }

    // GPU 多选
    const gl = gpus.length ? gpus : [{index:0, name:'GPU0', mem_total:0}, {index:1, name:'GPU1', mem_total:0}];
    let gpuHtml = gl.map(g=>{
      const on = cfg.gpus.indexOf(g.index) >= 0;
      const locked = cfg.required.includes(g.index);
      const tip = locked ? (cfg.required.length===2 ? '当前档位需双卡，已锁定' : '当前档位需保留 '+g.name+'，另一张卡可选') : g.name;
      return '<button type="button" class="chipbtn gcell'+(on?' on':'')+'" data-cfg="gpu" data-id="'+esc(m.id)+'" data-val="'+g.index+'" '+(locked?'disabled ':'')+'title="'+esc(tip)+'"><span class="ck"></span>'+esc(shortGpu(g.name, g.index))+'</button>';
    }).join('');

    // 按钮：L（llama.cpp 引擎）+ S（独立启动 Strata）+ M（Magnitude）
    // 运行中的引擎按钮 = 与模型图标同色同闪的状态，再点一次即停止；不再单列「停止」按钮
    let btns = '';
    if(EDIT_MODE){
      btns = '<button class="go del" data-act="model-del" data-id="'+esc(m.id)+'" type="button" aria-label="删除模型" '+(active?'disabled title="请先停止模型"':'title="删除模型及对应文件"')+'><svg class="xicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M5 5l14 14M19 5L5 19"/></svg></button>';
    } else {
    const curEngine = active ? run.engine : null;
    const running = active && !!run.ready;                 // 启动成功（就绪/生成中）
    const cCls = eng => curEngine === eng ? (running ? ' on' : ' loading') : '';
    const X_ICON = '<svg class="xicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M5 5l14 14M19 5L5 19"/></svg>';
    const cTxt = (eng, dflt) => curEngine === eng ? (running ? X_ICON : '…') : dflt;
    const cSty = () => '';
    const gpuHint = cfg.missingGpu ? '未检测到所需显卡' : '请先在 GPU 列勾选显卡';
    const noGpuBtn = eng => (!cfg.gpus.length || cfg.missingGpu) && curEngine !== eng;
    const lOff = !supportsLlama || missing || conflict || noGpuBtn('llamacpp');
    const lTip = noGpuBtn('llamacpp') ? gpuHint
      : (supportsLlama ? (curEngine === 'llamacpp' ? 'L · 运行中，点击停止'
          : ('L · llama.cpp 推理引擎' + (curEngine==='strata'||curEngine==='magnitude'?'（切换到 llama.cpp）':'') + tInfo('llamacpp')))
        : uTip('llamacpp'));
    btns += '<button class="go'+uCls('llamacpp')+cCls('llamacpp')+'" data-act="start" data-id="'+esc(m.id)+'" type="button"'+
      (lOff ? ' disabled' : '')+cSty('llamacpp')+' title="'+esc(m.dspine ? lTip.replace('L ·','D · DSpine ·') : lTip)+'">'+cTxt('llamacpp',m.dspine?'D':'L')+'</button>';
    const sOff = !supportsStrata || missing || conflict || noGpuBtn('strata');
    const sTip = noGpuBtn('strata') ? gpuHint : supportsStrata
      ? (curEngine === 'strata' ? 'S · 运行中，点击停止' : ('S · 独立启动 Strata（双卡）· 上下文 ' + ctxLabelOf(m, cfg) +
         ' · 多模态 ' + (cfg.mods.indexOf('vision')>=0 ? '视觉开' : '视觉关') + (curEngine==='llamacpp' ? ' · 切换到 Strata' : '') + tInfo('strata')))
      : uTip('strata');
    btns += '<button class="go sbtn'+uCls('strata')+cCls('strata')+'" data-act="strata" data-id="'+esc(m.id)+'" type="button"'+
      (sOff ? ' disabled' : '')+cSty('strata')+' title="'+esc(sTip)+'">'+cTxt('strata','S')+'</button>';
    const otherRun = runs.some(r=>r.id !== m.id);
    const mOff = !supportsMag || missing || conflict || otherRun || noGpuBtn('magnitude');
    const mTip = noGpuBtn('magnitude') ? gpuHint : supportsMag
      ? (curEngine === 'magnitude' ? 'M · 运行中，点击停止'
        : ('M · Magnitude 引擎（自动分配显卡与调优）· 上下文/多模态由 Magnitude 自动配置（最高 1M）' +
         (curEngine ? ' · 切换到 Magnitude' : '') +
         (otherRun ? ' · 请先停止其他运行中的实例' : '') + tInfo('magnitude')))
      : uTip('magnitude');
    btns += '<button class="go mbtn'+uCls('magnitude')+cCls('magnitude')+'" data-act="magnitude" data-id="'+esc(m.id)+'" type="button"'+
      (mOff ? ' disabled' : '')+cSty('magnitude')+' title="'+esc(mTip)+'">'+cTxt('magnitude','M')+'</button>';
    }

    const nmRaw = String(m.name || '');
    const nmCut = nmRaw.indexOf(' (');
    const nmBase = nmCut > 0 ? nmRaw.slice(0, nmCut) : nmRaw;
    const uncensored = /\s+Uncensored$/i.test(nmBase);
    const nmMain = nmBase.replace(/\s+Uncensored$/i, '');
    const nmVer = nmCut > 0 ? nmRaw.slice(nmCut + 2).replace(/\)\s*$/, '') : '';
    const title = modelVersion(m) || nmRaw;
    const apiMatch = String(m.api_local || '').match(/:(\d+)/);
    const bolt = '<button type="button" class="bolt" data-bench="'+esc(m.id)+'" data-missing="'+(missing?'1':'0')+'" '+(missing||benchState.running?'disabled ':'')+'title="'+(missing?'请先准备模型文件':'单项测速')+'" aria-label="'+esc(m.name)+' 单项测速">'+boltIcon+'</button>';
    const piece = '<div class="mcard'+(run?.ready?' ready':'')+'" data-id="'+esc(m.id)+'">' +
      '<div class="mc c-model">' +
        '<div class="mc-name"><span class="mnm"><span class="mnm1"><span>'+esc(title)+'</span>'+(uncensored?'<small class="uncensored-tag" title="Uncensored" aria-label="Uncensored">U</small>':'')+bolt+'</span><span class="mnm2">'+versionHtml(m,'')+modelReleaseHtml(m)+sizeTag+
        (dl?'<span>下载中 '+dlp.toFixed(1)+'%</span>':m.missing_files?.length?'<button class="mini" type="button" data-download="'+esc(m.id)+'" title="'+esc(m.missing_files.join(' · '))+'">下载</button>':'')+'</span></span></div>' +
      '</div>' +
      '<div class="mc c-ctx">'+ctxHtml+'</div>' +
      '<div class="mc c-mod" title="'+(m.dspine?'DSpine 草稿长度，下一次启动生效':'默认不选；点击切换')+'">'+(m.dspine?draftHtml:modHtml)+'</div>' +
      '<div class="mc c-gpu" title="多选，默认全选">'+gpuHtml+'</div>' +
      '<div class="mc c-act">' +
        '<div class="acts'+(active?' merged':'')+'">'+btns+'</div>' +
      '</div>' +
    '</div>';
    chunks.push({family:modelFamily(m), version:modelVersion(m) || nmRaw, bytes:m.weight_bytes || m.size_bytes || 0, active:!!run, ready:!!run?.ready, piece});
  });
  const byName = (a,b)=>b.localeCompare(a, 'en', {numeric:true, sensitivity:'base'});
  const families = [...new Set(chunks.map(x=>x.family))].sort((a,b)=>
    Number(chunks.some(x=>x.family===b && x.ready)) - Number(chunks.some(x=>x.family===a && x.ready)) || byName(a,b));
  for(const family of families){
    const members = chunks.filter(x=>x.family === family).sort((a,b)=>Number(b.ready)-Number(a.ready) || byName(a.version, b.version));
    const open = GROUP_USER.has(family) ? GROUP_USER.get(family) : members.some(x=>x.active);
    html += '<div class="mgroup'+(open?' open':'')+(members.some(x=>x.ready)?' live':'')+'" data-group="'+esc(family)+'">' +
      '<button type="button" class="mgroup-h" data-act="model-group" data-group="'+esc(family)+'" aria-expanded="'+(open?'true':'false')+'">' +
        '<span class="mnm1"><span>'+esc(family)+'</span></span>' +
      '</button><div class="mgroup-body"'+(open?'':' hidden')+'>' +
      members.map(x=>x.piece).join('') + '</div></div>';
  }
  $('modellist').innerHTML = html || '<div class="card" style="border:0;padding:14px 0">模型库为空。放入 GGUF 文件后，点击「刷新模型库」。</div>';
  // 复用按钮容器，使「三圆 → 药丸」与「药丸 → 三圆」走 CSS 过渡
  $('modellist').querySelectorAll('.mcard[data-id]').forEach(c=>{
    const na = c.querySelector('.acts'), oa = oldActs.get(c.dataset.id);
    if(!na || !oa || na.querySelector(".del") || oa.querySelector(".del") || na.querySelectorAll('.go').length !== oa.querySelectorAll('.go').length) return;
    const cls = na.className;
    const btnData = Array.from(na.querySelectorAll('.go')).map(x=>({cls:x.className,disabled:x.disabled,title:x.title,html:x.innerHTML}));
    na.replaceWith(oa);
    void oa.offsetWidth;
    oa.className = cls;
    const ob = oa.querySelectorAll('.go');
    btnData.forEach((d,i)=>{
      if(!ob[i]) return;
      ob[i].className = d.cls; ob[i].disabled = d.disabled; ob[i].title = d.title; ob[i].innerHTML = d.html;
    });
  });
  // innerHTML 重建了全部行，即便模型名称没变，也必须重新应用列宽和间距。
  alignRoles(true);
}
// 只在内容变化（renderModels 首次/变更）或容器尺寸变化时重算，
// 避免每 tick 重测把列宽撑大（自引用无限变宽）。
let _mcolKey = '';
let _mcolLastW = 0;
function alignRoles(force){
  const list = $('modellist'); if(!list) return;
  const cards = [...list.querySelectorAll('.mcard')].filter(c=>!c.closest('[hidden]'));
  const headEl = document.querySelector('.mhead');
  if(!headEl || !cards.length) return;
  const key = cards.map(c => c.dataset.id + ':' + (c.querySelector('.mc-name')?.textContent || '') + ':' + (c.querySelector('.c-ctx')?.textContent || '') + ':' + (c.querySelector('.acts')?.className || '')).join('|');
  const cardW = headEl.parentElement.clientWidth || cards[0].getBoundingClientRect().width;
  if(!cardW) return; // 首页隐藏时量不到宽度，保留上次布局，切回首页时再重算
  if(!force && key === _mcolKey && Math.abs(cardW - _mcolLastW) < 1) return;
  _mcolKey = key; _mcolLastW = cardW;
  // 先清掉上一轮行内列宽，回到 repeat(7,auto) 固有宽度再测，避免自引用放大
  for(const row of [headEl, ...cards]){
    row.style.gridTemplateColumns = '';
    row.style.columnGap = '';
  }
  const emPx = 12;
  const heads = [...headEl.children];
  if(heads.length !== 5) return;
  const contentEls = [
    c => c.querySelector('.mc-name'),
    c => c.querySelector('.ctxslider'),
    c => c.querySelector('.draftslider') || c.querySelector('.c-mod'),
    c => c.querySelector('.c-gpu'),
    c => c.querySelector('.acts')
  ];
  const baseW = [];
  for(let i = 0; i < heads.length; i++){
    let maxW = 0;
    const hEl = heads[i];
    if(hEl) maxW = Math.max(maxW, hEl.getBoundingClientRect().width);
    cards.forEach(c => {
      const el = contentEls[i](c);
      if(el) maxW = Math.max(maxW, el.getBoundingClientRect().width);
    });
    baseW.push(Math.ceil(maxW));
  }
  if(baseW.every(w => !w)) return; // 元素不可见，量不到任何列宽，放弃本次重算
  // 先压缩每列的左右余量（12px -> 0），再让间距继续变小；间距保底 8px
  const columnWidths = padding => baseW.map(width => width + 2 * padding);
  let slack = emPx, colW = columnWidths(slack);
  let gapPx = (cardW - colW.reduce((a, b) => a + b, 0)) / (heads.length - 1);
  while(gapPx < 8 && slack > 0){
    slack = Math.max(0, slack - 2);
    colW = columnWidths(slack);
    gapPx = (cardW - colW.reduce((a, b) => a + b, 0)) / (heads.length - 1);
  }
  gapPx = Math.max(8, gapPx);
  const tmpl = colW.map(w => w + 'px').join(' ');
  headEl.style.gridTemplateColumns = tmpl; headEl.style.columnGap = gapPx.toFixed(2) + 'px';
  cards.forEach(c => { c.style.gridTemplateColumns = tmpl; c.style.columnGap = gapPx.toFixed(2) + 'px'; });
}
window.addEventListener('resize', ()=>{ if(typeof alignRoles==='function') alignRoles(); });
