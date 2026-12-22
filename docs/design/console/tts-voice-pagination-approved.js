const {profiles, escape, modelVoices, presetAndSampleVoices, saveModelVoices} = ttsReview;
const $ = selector => document.querySelector(selector);
const url = new URLSearchParams(location.search);
const dialog = $('#voice-dialog');
const sample = $('#voice-sample');
let catalogProviderId = Object.hasOwn(ttsCatalogReview,url.get('provider'))?url.get('provider'):'openai';
let catalogProvider = ttsCatalogReview[catalogProviderId];
let catalogModel = catalogProvider.models.find(([id])=>id===url.get('model')) ?? catalogProvider.models[0];
let officialVoices = catalogModel?.[2].map((id,index)=>({id,name:id,source:'preset',modelDefault:index===0})) ?? [];
let catalogVoices=[], conn=true, page=1;
const savedLists=new Map(), PAGE_SIZE=10;
const syncSupported=()=>catalogProviderId==='minimax'||catalogProviderId==='qwen'&&['qwen-audio-3.1-tts-flash','cosyvoice-v3.5-plus','cosyvoice-v3.5-flash'].includes(catalogModel[0]);
const mockName={preset:'官方样例',system:'系统样例',clone:'复刻样例',account:'账号样例',manual:'手动样例',custom:'自定义样例'};
function generate() {
  const make=(from,to,source)=>Array.from({length:Math.max(0,to-from+1)},(_,j)=>{
    const n=String(j+from).padStart(2,'0');
    return {source,name:mockName[source]+' '+n,id:'demo_'+source+'_'+n};
  });
  if(syncSupported()) {
    const fromSystem=catalogProviderId==='minimax'||catalogModel[0]==='qwen-audio-3.1-tts-flash';
    return [...(fromSystem?make(1,12,'system'):[]),...make(1,16,catalogProviderId==='minimax'?'clone':'account'),...make(1,3,'manual')];
  }
  let presetCount=catalogProviderId==='openai'?catalogModel[1]:Math.min(catalogModel[1],17);
  return [...officialVoices,...make(officialVoices.length+1,presetCount,'preset'),...make(1,catalogProviderId==='openai'?0:14,'custom')];
}
function selectModel(id){
  catalogModel=catalogProvider.models.find(m=>m[0]===id)??catalogProvider.models[0];
  officialVoices=catalogModel[2].map((id,i)=>({id,name:id,source:'preset',modelDefault:i===0}));
  catalogVoices=savedLists.get(catalogProviderId+':'+catalogModel[0])??generate();
}
const groups = [
  {name:'阿里云百炼', logo:'qianwen.svg', models:['qwen_audio','qwen_realtime','cosyvoice']},
  {name:'火山引擎', logo:'volcengine.svg', models:['volcengine']},
  {name:'MiniMax', logo:'minimax.svg', models:['minimax']},
  {name:'vLLM-Omni', logo:'vllm.ico', models:['vllm','vllm_http']},
  {name:'讯飞开放平台', logo:'xunfei.ico', models:['xfyun_clone']},
];
const states = [['ready','正常'],['empty','空目录'],['loading','读取中'],['error','读取失败'],
  ['readonly','只读'],['preview-error','试听失败']];
if (catalogModel) states.push(['unconfigured','未配置连接']);
let modelId = groups.some(group=>group.models.includes(url.get('model'))) ? url.get('model') : 'qwen_audio';
let group=catalogProvider;
let state = url.get('state') || 'ready';
let view=url.get('view')==='models'?'models':'voices';
selectModel(catalogModel[0]);
let source = '', query = '', feedback = '', preview = null, opener;
const selection = new Set();
const isLocked = voice => voice.modelDefault || Boolean(voice.reference)||syncSupported();
const labelFor = voice => ({system:'系统',clone:'复刻',account:'账号音色',manual:'手动添加',preset:'官方预置',custom:'自定义'})[voice.source];
const tag = voice => `<span class="source-tag" data-source="${voice.source}">${labelFor(voice)}</span>`;
const restriction = voice => voice.modelDefault ? '模型默认音色' : voice.reference ? '引用 · '+voice.reference : '';
const voices=()=>state==='empty'?[]:state==='unconfigured'?catalogVoices.filter(v=>['preset','system'].includes(v.source)):catalogVoices;
const canManage = () => state !== 'readonly' && state !== 'unconfigured';
const currentModel = () => catalogModel?.[0] ?? profiles[modelId].model;
const filtered = () => {
  const term = query.trim().toLowerCase();
  return voices().filter(v=>(!source || source===v.source) && `${v.name} ${v.id}`.toLowerCase().includes(term));
};

document.documentElement.dataset.theme = url.get('theme') === 'dark' ? 'dark' : 'light';
document.querySelectorAll('[data-icon]').forEach(node=>node.innerHTML=icons[node.dataset.icon] || '');
$('#voice-theme').onclick = () => document.documentElement.dataset.theme =
  document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
$('#voice-menu').onclick = event => {
  const expanded = document.body.classList.toggle('fold');
  event.currentTarget.setAttribute('aria-expanded', String(expanded));
};

function brand(item) {
  return `<span class="pvMark">${item.logo ? `<img src="ui/provider-logos/${item.logo}" alt="">` : icons.Boxes}</span>`;
}

function render() {
  $('#voice-crumb').innerHTML = view==='models'
    ? '<b>模型供应商</b>' : '<span>模型供应商 / '+escape(group.name)+'</span><b>音色管理</b>';
  const scenario = `<details class="voice-review-scenarios"><summary>原型评审场景 · 示例数据</summary>
    <p>每页 10 项；先搜索或筛选全部已读取音色，再分页。不向供应商发请求。选中跨页保留；批量勾选仍作用于当前筛选的全部可删除项，不只本页。预置 TTS 模型页已移除划线提示。</p>
    <label class="row">目录状态 <select id="voice-state">${states.map(([value,label])=>
      `<option value="${value}" ${state===value?'selected':''}>${label}</option>`).join('')}</select></label></details>`;
  if (view==='models') {
    $('#voice-page').innerHTML = `<div class="voice-overview"><h1>模型供应商</h1><small>管理供应商连接、账户余额及模型目录。</small></div>
    <div class="between"><span class="source-tag">TTS</span><label class="row"><small>演示连接</small><select id="catalog-state" aria-label="演示连接"><option value="no">未配置</option><option value="yes" ${conn?'selected':''}>已配置</option></select></label></div>
    <div class="pvLayout"><section class="pvRail"><h2>供应商</h2><div>${Object.entries(ttsCatalogReview).map(([id,item])=>`
      <button type="button" data-action="provider" data-value="${id}" aria-pressed="${item===group}">${brand(item)}<span>${item.name}<small>${item.models.length} 个 TTS 模型</small></span></button>`).join('')}</div></section>
    <div class="stack"><section class="pvSummary panel"><div class="ident">${brand(group)}<div><h2>${group.name}</h2><small>${conn?'已配置':'未配置'}</small></div></div>
    <div class="pvFacts"><div><small>服务器 URL</small><code>${group.url}</code></div><div><small>API Key</small><b>${conn?'已配置':'未配置'}</b></div></div></section>
    <section class="panel model-catalog"><h2>预置 TTS 模型</h2>${group.models.map(m=>`<div class="voice-model-row"><div><strong>${m[0]}</strong><small>${m[1]?m[1]+' 个官方预置':'使用账号音色'} · ${conn?'已启用':'待配置连接'}</small></div><button type="button" data-action="open" data-value="${m[0]}">${conn?'管理音色':'查看音色'}</button></div>`).join('')}</section></div></div>${scenario}`;
    $('#catalog-state').onchange=e=>{conn=e.target.value==='yes';render()};
    return;
  }
  const available = !['loading','error'].includes(state);
  $('#voice-page').innerHTML = `<div class="voice-overview">
    <button type="button" class="ghost voice-back" data-action="models">${icons.ArrowLeft} 返回模型目录</button>
    <div class="ident">${brand(group)}<div>
      <h1>${escape(currentModel())}</h1><div class="row"><span class="source-tag">TTS</span><small>${escape(group.name)}</small></div>
    </div></div></div>
    <section class="voice-library" aria-labelledby="voice-library-title">
      <div class="between"><h2 id="voice-library-title">音色管理</h2>
        ${available&&canManage()&&syncSupported()?`<div class="row"><button type="button" data-action="refresh-demo">刷新音色</button><button type="button" data-action="add">添加音色 ID</button></div>`:available&&canManage()?`<div class="row"><button type="button" data-action="import">批量导入</button>
          <button type="button" class="primary" data-action="add">${icons.Plus} ${catalogModel ? '添加自定义音色' : '添加音色'}</button></div>`:''}</div>
      ${state==='readonly'?'<p role="status" class="info">当前账号只有查看和试听权限。</p>':''}
      ${catalogModel && !catalogModel[1] ? '<small>此模型使用账号音色。请在供应商平台取得与该模型匹配的音色 ID。</small>' : ''}
      ${catalogModel?.[1] > officialVoices.length ? '<small>原型展示部分官方音色样例。</small>' : ''}
      ${available?`<div class="voice-filters">
        <input id="voice-query" type="search" aria-label="搜索音色名称或 ID" placeholder="搜索音色名称或 ID" value="${escape(query)}">
        <select id="voice-source" aria-label="音色来源">${(syncSupported()?[['','全部来源'],...((catalogProviderId==='minimax'||catalogModel[0]==='qwen-audio-3.1-tts-flash')?[['system','系统']]:[]),[catalogProviderId==='minimax'?'clone':'account',catalogProviderId==='minimax'?'复刻':'账号音色'],['manual','手动添加']]:[['','全部来源'],['preset','官方预置'],['custom','自定义']]).map(([value,label])=>
          `<option value="${value}" ${source===value?'selected':''}>${label}</option>`).join('')}</select>
      </div><div id="voice-preview"></div><div id="voice-batch"></div><div id="voice-results"></div>`:state==='loading'
        ? '<div role="status"><p>正在读取音色目录</p><progress aria-label="读取音色目录"></progress></div>'
        : '<div class="info" role="alert"><p>无法读取音色目录</p><button type="button" data-action="retry">重试</button></div>'}
      <p id="voice-feedback" role="status" ${feedback?'':'hidden'}>${escape(feedback)}</p>
    </section>${scenario}`;
  if (available) {
    $('#voice-query').oninput = event => { query=event.target.value; page=1; renderList(); };
    $('#voice-source').onchange = event => { source=event.target.value; page=1; renderList(); };
    renderList();
    renderPlayer();
  }
  $('#voice-state').onchange = event => {
    stopPreview(); state=event.target.value; selection.clear(); page=1; feedback=''; render();
  };
}

function renderList() {
  const matching = filtered();
  const pages=Math.max(1,Math.ceil(matching.length/PAGE_SIZE));
  page=Math.max(1,Math.min(page,pages));
  const start=(page-1)*PAGE_SIZE, visible=matching.slice(start,start+PAGE_SIZE);
  const eligible = matching.filter(v=>!isLocked(v));
  if (canManage()&&!syncSupported()) {
    $('#voice-batch').innerHTML = `<div class="between voice-batch"><label class="row">
      <input type="checkbox" id="voice-all" ${eligible.length?'':'disabled'} ${eligible.length&&eligible.every(v=>selection.has(v.id))?'checked':''}>全选筛选结果中可删除的音色</label>
      <button type="button" class="text danger" data-action="delete-many" ${selection.size?'':'disabled'}>${icons.Trash2} 批量删除${selection.size?`（${selection.size}）`:''}</button></div>`;
    $('#voice-all').indeterminate = eligible.some(v=>selection.has(v.id)) && !eligible.every(v=>selection.has(v.id));
    $('#voice-all').onchange = event => {
      const enabled=event.currentTarget.checked;
      eligible.forEach(v=>enabled ? selection.add(v.id) : selection.delete(v.id));
      renderList();
      $('#voice-all').focus();
    };
  }
  $('#voice-results').innerHTML = matching.length ? `<table class="voice-list" aria-label="模型音色">
    <thead><tr><th scope="col">选择</th><th scope="col">音色名称</th><th scope="col">音色 ID</th><th scope="col">来源</th><th scope="col">操作</th></tr></thead>
    <tbody>${visible.map(v=>`<tr>
      <td data-column="select">${canManage()&&!syncSupported()?`<input type="checkbox" data-select="${escape(v.id)}" aria-label="选择 ${escape(v.name)}"
        ${isLocked(v)?'disabled':''} ${selection.has(v.id)?'checked':''}>`:''}</td>
      <td data-column="name"><strong>${escape(v.name)}</strong>${isLocked(v)?`<small>${escape(restriction(v))}</small>`:''}</td>
      <td data-column="id"><code>${escape(v.id)}</code></td><td data-column="source">${tag(v)}</td>
      <td data-column="actions"><div class="voice-actions">
        <button type="button" class="text" data-action="listen" data-value="${escape(v.id)}" aria-label="试听 ${escape(v.name)}" ${state==='unconfigured'?'disabled':''}>${icons.Play} 试听</button>
        ${canManage()&&!syncSupported()?`<button type="button" class="text danger" data-action="delete" data-value="${escape(v.id)}"
          aria-label="删除 ${escape(v.name)}" ${isLocked(v)?'disabled':''}>${icons.Trash2} 删除</button>`:''}
      </div></td></tr>`).join('')}</tbody></table>
    <div class="between pager" role="group" aria-label="音色分页">
    <small class="voice-count" role="status">第 ${start+1}–${start+visible.length} 项 · ${matching.length===voices().length?'共 '+voices().length+' 个音色':'匹配 '+matching.length+' / '+voices().length+' 个音色'}</small>
    ${pages>1?`<div class="row"><button type="button" data-action="page-prev" ${page===1?'disabled':''}>上一页</button>
    <span id="voice-page-index" tabindex="-1" aria-label="当前页" aria-live="polite">${page} / ${pages}</span>
    <button type="button" data-action="page-next" ${page===pages?'disabled':''}>下一页</button></div>`:''}</div>`
    : `<p role="status">${voices().length?'没有匹配的音色':
      catalogModel && !catalogModel[1] && canManage() ? '暂无自定义音色，添加从供应商取得的音色 ID' : '此模型暂无音色'}${query?'，可调整搜索条件。':'。'}</p>`;
  document.querySelectorAll('[data-select]').forEach(input=>input.onchange=()=>{
    input.checked ? selection.add(input.dataset.select) : selection.delete(input.dataset.select);
    renderList();
    Array.from(document.querySelectorAll('[data-select]')).find(node=>node.dataset.select===input.dataset.select)?.focus();
  });
}

function renderPlayer() {
  const player = $('#voice-preview');
  if (!player) return;
  if (!preview) { player.innerHTML=''; return; }
  const {voice,status} = preview;
  player.innerHTML = `<div class="between voice-player"><div class="ident">${icons.AudioLines}<div>
    <strong>试听 · ${escape(voice.name)}</strong>
    <div role="status"><small>${{loading:'正在准备音频', error:'试听失败，请重试', ready:'示例音频 · 你好，欢迎使用语音合成。', playing:'正在播放示例音频'}[status]}</small></div>
    </div></div><div class="row">
    ${status==='playing'?'<button type="button" data-action="stop">停止</button>':status==='loading'?'':`<button type="button" data-action="listen" data-value="${escape(voice.id)}">${status==='error'?'重试':'重新播放'}</button>`}
    <button type="button" class="ghost" data-action="stop" aria-label="关闭试听">${icons.X}</button></div></div>`;
}

function stopPreview() {
  preview=null;
  sample.pause();
  if (sample.readyState) sample.currentTime=0;
  renderPlayer();
}

function listen(voice) {
  stopPreview();
  const current = preview = {voice,status:'loading'};
  renderPlayer();
  if (state==='preview-error') {
    state='ready';
    current.status='error'; renderPlayer(); return;
  }
  sample.play().then(()=>{
    if (preview===current) { current.status='playing'; renderPlayer(); }
  }).catch(()=>{
    if (preview===current) { current.status='error'; renderPlayer(); }
  });
}
sample.onended = () => {
  if (preview) { preview.status='ready'; renderPlayer(); }
};

dialog.addEventListener('close',()=>{
  const focus = opener?.isConnected ? opener : document.querySelector('[data-action="add"],#voice-query');
  focus?.focus({preventScroll:true});
  opener=null;
});

function edit(trigger, options) {
  opener=trigger;
  odDialog(dialog,options);
  dialog.querySelectorAll('[data-do=close]').forEach(button=>button.onclick=()=>dialog.close());
  return dialog.querySelector('form');
}

function commit(list, message) {
  if (catalogModel) {
    if (!catalogModel[1] && list.length && !list.some(voice=>voice.modelDefault)) list[0].modelDefault=true;
    catalogVoices=list;
    savedLists.set(catalogProviderId+':'+catalogModel[0],list);
  } else {
    saveModelVoices(modelId,list);
  }
  if (state==='empty') state='ready';
  feedback=message;
  dialog.close();
  render();
}

function newVoice(name, id) {
  const preset = (catalogModel ? officialVoices : presetAndSampleVoices(modelId))
    .find(v=>v.id===id && v.source==='preset');
  return {id,name,source:syncSupported()?'manual':preset?'preset':'custom'};
}

function addVoice(trigger) {
  const form = edit(trigger,{title:catalogModel?'添加自定义音色':'添加音色', submit:'添加音色',content:
    `<p><code>${escape(currentModel())}</code></p>
    <label class="field">音色名称<input name="voiceName" maxlength="100" required placeholder="例如：客服播报"></label>
    <label class="field">音色 ID<input name="voiceId" maxlength="128" required spellcheck="false" placeholder="填写供应商提供的 ID"></label>`});
  form.onsubmit = event => {
    event.preventDefault();
    const name=form.elements.voiceName.value.trim(), id=form.elements.voiceId.value.trim();
    const error=form.querySelector('#err');
    error.textContent = !name || !id ? '请填写音色名称和 ID。'
      : voices().some(v=>v.id===id) ? '此模型已存在该音色 ID。' : '';
    error.hidden=!error.textContent;
    if (error.hidden) commit([...voices(),newVoice(name,id)],`已添加音色「${name}」。`);
  };
}

function csvRows(input) {
  const rows=input.replace(/^\uFEFF/,'').split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
  if (/^(?:名称|音色名称|name)\s*,\s*(?:音色\s*ID|ID)$/i.test(rows[0] || '')) rows.shift();
  const seen = new Set(voices().map(v=>v.id));
  return rows.map((line,index)=>{
    const parts = line.match(/^(?:"((?:[^"]|"")*)"|([^",]*)),\s*(?:"((?:[^"]|"")*)"|([^",]*))$/);
    const name=(parts?.[1] ?? parts?.[2] ?? '').replaceAll('""','"').trim();
    const id=(parts?.[3] ?? parts?.[4] ?? '').replaceAll('""','"').trim();
    const error=!id || !name ? '需要名称和 ID'
      : name.length>100 || id.length>128 ? '名称或 ID 过长' : seen.has(id) ? '重复 ID' : '';
    if (!error) seen.add(id);
    return {index:index+1,voice:newVoice(name,id),error};
  });
}

function importVoices(trigger) {
  const form = edit(trigger,{title:'批量导入音色',submit:'导入',content:
    `<p><code>${escape(currentModel())}</code></p>
    <label class="field">选择 CSV 文件<input type="file" accept=".csv,text/csv" name="csvFile"></label>
    <label class="field">或粘贴名称与 ID
      <textarea name="csvText" rows="4" placeholder="名称,ID&#10;客服一号,demo_customer_01"></textarea></label>
    <div id="voice-import-preview" aria-live="polite"><p>每行填写一个名称和一个 ID，用英文逗号分隔。</p></div>`});
  const submit=form.querySelector('button:is(.primary,.negative)');
  let valid=[];
  function update() {
    const rows=csvRows(form.elements.csvText.value);
    valid=rows.filter(row=>!row.error).map(row=>row.voice);
    submit.disabled=!valid.length;
    submit.textContent=valid.length?`导入 ${valid.length} 个音色`:'导入';
    form.querySelector('#voice-import-preview').innerHTML=rows.length?`<p>${valid.length} 个可导入，${rows.length-valid.length} 个将跳过</p>
      <div class="voice-preview-choices">${rows.map(({index,voice,error})=>`<div class="voice-import-item">
        <div><strong>${escape(voice.name || `第 ${index} 条`)}</strong><code>${escape(voice.id)}</code></div>
        <small class="${error?'danger':''}">${escape(error || labelFor(voice))}</small></div>`).join('')}</div>`
      : '<p>每行填写一个名称和一个 ID，用英文逗号分隔。</p>';
  }
  form.elements.csvText.oninput=update;
  form.elements.csvFile.onchange=async event=>{
    const file=event.currentTarget.files[0];
    if (!file) return;
    try { form.elements.csvText.value=await file.text(); update(); }
    catch { form.querySelector('#voice-import-preview').textContent='读取文件失败，请重新选择。'; }
  };
  form.onsubmit=event=>{
    event.preventDefault();
    if (valid.length) commit([...voices(),...valid],`已导入 ${valid.length} 个音色。`);
  };
  update();
}

function deleteVoices(trigger, chosen) {
  if (!chosen.length) return;
  const ids = new Set(chosen.map(v=>v.id));
  const form = edit(trigger,{title:chosen.length===1?'删除音色？':`删除 ${chosen.length} 个音色？`,
    submit:'确认删除',danger:true,content:
    `<p>删除后，这些音色将从此模型的应用可选列表中移除。</p><div class="voice-preview-choices">
      ${chosen.map(v=>`<div class="voice-import-item"><div><strong>${escape(v.name)}</strong><code>${escape(v.id)}</code></div>
        <div>${tag(v)}</div></div>`).join('')}</div>`});
  form.onsubmit=event=>{
    event.preventDefault();
    if (preview && ids.has(preview.voice.id)) stopPreview();
    ids.forEach(id=>selection.delete(id));
    commit(voices().filter(v=>!ids.has(v.id)),`已删除 ${ids.size} 个音色。`);
  };
}

document.addEventListener('click',event=>{
  const trigger=event.target.closest('[data-action]');
  if (!trigger || trigger.disabled) return;
  const {action,value}=trigger.dataset;
  const voice=voices().find(v=>v.id===value);
  switch(action) {
    case 'models': stopPreview(); conn=state!=='unconfigured';view='models';render();break;
    case 'provider': catalogProviderId=value; group=catalogProvider=ttsCatalogReview[value];selectModel(catalogProvider.models[0][0]);render();break;
    case 'open': selectModel(value);view='voices';query=source=feedback='';selection.clear();page=1;state=conn?'ready':'unconfigured';render();break;
    case 'refresh-demo': {
      const old=voices();
      catalogVoices=old.length>20?old.slice(0,14):generate();
      savedLists.set(catalogProviderId+':'+catalogModel[0],catalogVoices);
      if(preview&&!catalogVoices.some(v=>v.id===preview.voice.id))stopPreview();
      renderList();
      const msg=$('#voice-feedback');msg.hidden=false;msg.textContent='已更新模拟音色目录。';break;
    }
    case 'page-prev':case 'page-next': {
      page+=action==='page-prev'?-1:1;renderList();
      const same=$('[data-action="'+action+'"]');
      (same&&!same.disabled?same:$('#voice-page-index'))?.focus({preventScroll:true});
      break;
    }
    case 'retry': state='ready'; render(); break;
    case 'add': addVoice(trigger); break;
    case 'import': importVoices(trigger); break;
    case 'listen': if (voice) listen(voice); break;
    case 'stop': stopPreview(); break;
    case 'delete': if (voice && !isLocked(voice)) deleteVoices(trigger,[voice]); break;
    case 'delete-many': deleteVoices(trigger,voices().filter(v=>selection.has(v.id)&&!isLocked(v))); break;
  }
});

render();
const demoAction = url.get('demo');
if (view==='voices' && demoAction==='batch') {
  filtered().filter(voice=>!isLocked(voice)).slice(0,2).forEach(voice=>selection.add(voice.id));
  renderList();
}
