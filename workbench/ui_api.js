/* ---------- 接入方式 ---------- */
function apiBlock(s, name, base, alias){
  const curl = 'curl ' + base + '/chat/completions \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    '  -d \'{"model":"' + alias + '","messages":[{"role":"user","content":"你好"}],"max_tokens":512}\'';
  const py = [
    'from openai import OpenAI',
    '',
    'c = OpenAI(base_url="' + base + '", api_key="demo")   # 无鉴权，key 随便填',
    'r = c.chat.completions.create(',
    '    model="' + alias + '",',
    '    messages=[{"role": "user", "content": "你好"}],',
    '    max_tokens=512,',
    ')',
    'm = r.choices[0].message',
    'print(m.content)                                      # 正式回答',
    'print((m.model_extra or {}).get("reasoning_content"))  # 思维链，可能为 None'
  ].join('\n');
  return (name ? '<h3 style="font-size:13px;margin:4px 0 8px;color:var(--sub)">'+esc(name)+'</h3>' : '') +
    '<div class="kv" style="margin-bottom:12px">' +
      '<span class="k">Base URL</span><span><code>'+esc(base)+'</code><button class="mini" data-act="copy" data-copy="'+esc(base)+'">复制</button></span>' +
      '<span class="k">工作台</span><span><code>'+esc(s.web_ui_lan)+'</code><button class="mini" data-act="copy" data-copy="'+esc(s.web_ui_lan)+'">复制</button></span>' +
      '<span class="k">model</span><span><code>'+esc(alias)+'</code><button class="mini" data-act="copy" data-copy="'+esc(alias)+'">复制</button></span>' +
      '<span class="k">鉴权</span><span>无（<code>Authorization</code> 可省略；SDK 里 api_key 填任意值）</span>' +
    '</div>' +
    '<div class="snippet-h"><span>curl</span><button class="mini" data-act="copy" data-copy="'+esc(curl)+'">复制</button></div>' +
    '<pre>'+esc(curl)+'</pre>' +
    '<div class="snippet-h"><span>Python · OpenAI SDK</span><button class="mini" data-act="copy" data-copy="'+esc(py)+'">复制</button></div>' +
    '<pre>'+esc(py)+'</pre>';
}
function strataBlock(s, t, base, alias){
  const host = location.hostname || '127.0.0.1';
  const page = 'http://' + host + ':' + t.port + '/';
  const pageLan = 'http://' + (s.lan_ip || host) + ':' + t.port + '/';
  const curl = 'curl ' + base + '/chat/completions \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    '  -d \'{"model":"' + alias + '","messages":[{"role":"user","content":"用一句话介绍你自己"}],"max_tokens":512}\'';
  const py = [
    'from openai import OpenAI',
    '',
    'c = OpenAI(base_url="' + base + '", api_key="demo")',
    'r = c.chat.completions.create(',
    '    model="' + alias + '",',
    '    messages=[{"role": "user", "content": "用一句话介绍你自己"}],',
    '    max_tokens=512,          # 含思维链，别太小',
    ')',
    'm = r.choices[0].message',
    'print(m.content)',
    'print(getattr(m, "reasoning_content", None))   # 思维链',
  ].join('\n');
  const row = (k, url) => '<span class="k">'+k+'</span><span><code>'+esc(url)+'</code>' +
    '<button class="mini" data-act="copy" data-copy="'+esc(url)+'">复制</button>' +
    ' <a class="mini" href="'+esc(url)+'" target="_blank" rel="noopener" style="text-decoration:none">打开</a></span>';
  return (t.name ? '<h3 style="font-size:13px;margin:4px 0 8px;color:var(--sub)">'+esc(t.name)+' · Strata 引擎</h3>' : '') +
    '<div class="kv" style="margin-bottom:12px">' +
      row('专属页面', page) +
      row('局域网页面', pageLan) +
      row('API Base', base) +
      '<span class="k">可用接口</span><span><code>POST /chat/completions</code>（OpenAI 兼容） · <code>POST /responses</code>（Responses API） · <code>GET /models</code> · <code>GET /health</code></span>' +
      '<span class="k">model</span><span><code>'+esc(alias)+'</code><button class="mini" data-act="copy" data-copy="'+esc(alias)+'">复制</button></span>' +
      '<span class="k">鉴权</span><span>无（SDK 里 api_key 填任意值）</span>' +
    '</div>' +
    '<div class="snippet-h"><span>curl · OpenAI 兼容</span><button class="mini" data-act="copy" data-copy="'+esc(curl)+'">复制</button></div>' +
    '<pre>'+esc(curl)+'</pre>' +
    '<div class="snippet-h"><span>Python · OpenAI SDK</span><button class="mini" data-act="copy" data-copy="'+esc(py)+'">复制</button></div>' +
    '<pre>'+esc(py)+'</pre>';
}
function magBlock(s, t, base, mid){
  const host = location.hostname || '127.0.0.1';
  const mp = s.magnitude_port || 10100;
  const page = 'http://' + host + ':' + mp + '/';
  const curl = 'curl ' + base + '/chat/completions \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    '  -d \'{"model":"' + mid + '","messages":[{"role":"user","content":"用一句话介绍你自己"}],"max_tokens":512}\'';
  const py = [
    'from openai import OpenAI',
    '',
    'c = OpenAI(base_url="' + base + '", api_key="demo")   # 本机回环无需鉴权，key 任意',
    'r = c.chat.completions.create(',
    '    model="' + mid + '",',
    '    messages=[{"role": "user", "content": "用一句话介绍你自己"}],',
    '    max_tokens=512,',
    ')',
    'print(r.choices[0].message.content)',
  ].join('\n');
  const row = (k, url) => '<span class="k">'+k+'</span><span><code>'+esc(url)+'</code>' +
    '<button class="mini" data-act="copy" data-copy="'+esc(url)+'">复制</button>' +
    ' <a class="mini" href="'+esc(url)+'" target="_blank" rel="noopener" style="text-decoration:none">打开</a></span>';
  return (t.name ? '<h3 style="font-size:13px;margin:4px 0 8px;color:var(--sub)">'+esc(t.name)+' · Magnitude 引擎</h3>' : '') +
    '<div class="kv" style="margin-bottom:12px">' +
      row('控制台', page) +
      '<span class="k">API Base</span><span><code>'+esc(base)+'</code><button class="mini" data-act="copy" data-copy="'+esc(base)+'">复制</button></span>' +
      '<span class="k">model</span><span><code>'+esc(mid)+'</code><button class="mini" data-act="copy" data-copy="'+esc(mid)+'">复制</button></span>' +
      '<span class="k">鉴权</span><span>本机回环无需 key；局域网访问需在 <code>config.json</code> 的 <code>network.apiKey</code> 用 <code>Authorization: Bearer …</code></span>' +
    '</div>' +
    '<div class="snippet-h"><span>curl · OpenAI 兼容</span><button class="mini" data-act="copy" data-copy="'+esc(curl)+'">复制</button></div>' +
    '<pre>'+esc(curl)+'</pre>' +
    '<div class="snippet-h"><span>Python · OpenAI SDK</span><button class="mini" data-act="copy" data-copy="'+esc(py)+'">复制</button></div>' +
    '<pre>'+esc(py)+'</pre>';
}
function renderApi(s){
  const runs = s.servers || [];
  const targets = runs.length ? runs : CATALOG.slice(0, 1).map(m=>({name:m.name, port:m.port, alias:m.alias, engine:'llamacpp'}));
  const sig = targets.map(t=>t.port+'|'+t.alias+'|'+(t.engine||'')).join(';');
  if(sig === APISIG) return;
  APISIG = sig;
  const host = location.hostname || '127.0.0.1';
  const hasStrata = targets.some(t=>t.engine === 'strata');
  const hasMag = targets.some(t=>t.engine === 'magnitude');
  let html = !runs.length && targets.length
    ? '<div class="warnline" style="display:block">当前没有实例在运行，下面用 '+esc(targets[0].name)+' 的参数做示例；启动后会自动替换为实际实例的地址与别名。</div>' : '';
  html += targets.map(t=>{
    if(t.engine === 'magnitude'){
      const base = 'http://' + host + ':' + (s.magnitude_port || 10100) + '/inference/v1';
      return magBlock(s, t, base, t.alias);
    }
    const base = 'http://' + host + ':' + t.port + '/v1';
    return t.engine === 'strata' ? strataBlock(s, t, base, t.alias) : apiBlock(s, t.name, base, t.alias);
  }).join('<hr style="border:0;border-top:1px solid var(--line);margin:18px 0">');
  html += '<ul class="notes">' +
      '<li><b>max_tokens 别太小。</b>Qwen4 先输出思维链再给正文，<code>max_tokens=60</code> 时 <code>content</code> 可能为空字符串；建议 ≥ 512。翻译模型无默认 system prompt，请在消息里写明「把下面内容翻译成…」。</li>' +
      '<li><b>思维链字段是 <code>reasoning_content</code></b>，不在 <code>content</code> 里；不需要就直接丢。</li>' +
      '<li><b><code>model</code> 填别名</b>（= 启动参数 <code>--alias</code>），不是 gguf 文件名；两个模型同时运行时按各自端口分别调用。</li>' +
      '<li>视觉模型传图（需在模型卡片点选「视觉」后启动）：<code>content</code> 用数组 <code>[{"type":"text","text":"…"},{"type":"image_url","image_url":{"url":"data:image/png;base64,…"}}]</code>。</li>' +
      (hasStrata ? '<li><b>Strata 引擎</b>（卡片上的 S 按钮启动时）：兼容 OpenAI <code>/v1/chat/completions</code>，也支持 <code>/v1/responses</code>（参数用 <code>input</code> + <code>max_output_tokens</code>）；思维链可能在 <code>reasoning_content</code>。浏览器聊天直接用上面的「专属页面」，无需写 API。</li>' : '') +
      (hasMag ? '<li><b>Magnitude 引擎</b>（卡片上的 M 按钮启动时）：共用独立服务 <code>127.0.0.1:10100</code>，OpenAI 兼容地址是 <code>/inference/v1</code>，<code>model</code> 必须填 Magnitude 的完整模型 id；本机回环免鉴权，局域网请求要带 <code>network.apiKey</code>。浏览器直接用「Magnitude 控制台」。</li>' : '') +
      '<li>同机其他程序、局域网内设备（<code>'+esc(s.lan_ip)+'</code> 同一网段）都能直连（接口无鉴权）。</li>' +
    '</ul>';
  $('apibody').innerHTML = html;
}

/* ---------- 左侧导航 ---------- */
const VIEW_NAMES = {home:'首页', monitor:'监控', usage:'用量', about:'关于'};
function setView(v, skipSave){
  if(!VIEW_NAMES[v]) v = 'home';
  VIEW = v;
  ['home','monitor','usage','about'].forEach(x=>{
    const el = $('view-' + x);
    if(el) el.classList.toggle('hidden', x !== v);
  });
  document.querySelectorAll('.navbtn').forEach(b=>b.classList.toggle('on', b.dataset.view === v));
  if(!skipSave) lsSet('wb_view', v);
  if(v === 'home') requestAnimationFrame(()=>{ if(typeof alignRoles==='function') alignRoles(true); });
  if(LAST){
    if(v === 'monitor' || v === 'usage') renderMonitor(LAST);
    if(v === 'about'){ if(LAST) renderAbout(LAST); else renderEngineCards(); loadEngines(); }
  }
  const _c = document.querySelector('.content'); if(_c) _c.scrollTop = 0;
  try{ window.scrollTo(0, 0); }catch(e){}
}
