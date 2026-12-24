const $ = selector => document.querySelector(selector);
const params = new URLSearchParams(location.search);
const qwen = params.get('provider') === 'qwen';
const provider = qwen ? '千问' : 'MiniMax';
const server = qwen ? 'https://dashscope.aliyuncs.com/compatible-mode/v1' : 'https://api.minimaxi.com/v1';
const realtime = 'qwen3-tts-flash-realtime';
const qwenFlash = 'qwen-audio-3.1-tts-flash';
const models = qwen
  ? ['cosyvoice-v3.5-flash', 'cosyvoice-v3.5-plus', qwenFlash, realtime]
  : ['speech-2.8-hd', 'speech-2.8-turbo'];
const accountLabel = qwen ? '账号音色' : '复刻';
const scenarios = [
  ['ready', '读取成功'], ['idle', '尚未同步'], ['loading', '正在读取'], ['empty', qwen ? '暂无账号音色' : '暂无复刻音色'],
  ['error', '首次读取失败'], ['stale', '刷新失败 · 有上次结果'], ['unconfigured', '未配置 API Key'],
  ['forbidden', '无管理权限'],
];
const miniMaxSamples = [
  ['少女', 'female-shaonv', '系统'],
  ['青涩青年', 'male-qn-qingse', '系统'],
  ['Captivating Lady', 'English_captivating_female1', '系统'],
  ['客服播报', 'demo_service_clone', '复刻'],
  ['产品导览', 'demo_guide_clone', '复刻'],
];
const manual = [];
const main = $('#voice-page');
const dialog = $('#voice-dialog');
const logo = `<span class="pvMark review-brand"><img src="ui/provider-logos/${qwen ? 'qianwen' : 'minimax'}.svg" alt=""></span>`;
let model = models.find(id => id === params.get('model'));
let state = scenarios.some(([id]) => id === params.get('state')) ? params.get('state') : 'ready';
let previousModel;
const syncSupported = () => model !== realtime;
const systemAvailable = () => !qwen || model === qwenFlash || model === realtime;
function samples() {
  if (!qwen) return miniMaxSamples;
  if (model === realtime) return [['Cherry', 'Cherry', '系统'], ['Serena', 'Serena', '系统']];
  const system = model === qwenFlash ? [['龙安欢', 'longanhuan_v3.1', '系统'], ['龙安灵心', 'longanlingxin_v3.1', '系统']] : [];
  return [...system, ['客服播报（复刻）', model + '-demo-001', accountLabel],
    ['产品导览（设计）', model + '-vd-demo-002', accountLabel]];
}
function canShowList() {
  return manual.some(voice => voice.model === model) || ['ready', 'idle', 'empty', 'stale'].includes(state) ||
    (qwen && systemAvailable() && ['loading', 'error', 'unconfigured'].includes(state));
}
let dialogTrigger;
let requestTimer;
let previewTimer;

function escapeText(value) {
  const node = document.createElement('span');
  node.textContent = value;
  return node.innerHTML;
}

function render() {
  $('#voice-crumb').innerHTML = model ? `<span>模型供应商 / ${provider}</span><b>音色管理</b>` : '<b>模型供应商</b>';
  const scenariosControl = `<details class="review-controls"><summary>原型评审场景 · 示例数据</summary>
    <label class="row">读取状态 <select id="review-state">${scenarios.map(([id, label]) =>
      `<option value="${id}" ${id === state ? 'selected' : ''}>${label}</option>`).join('')}</select></label></details>`;
  if (state === 'forbidden') {
    main.innerHTML = `<h1>模型供应商</h1><section><p role="alert">当前账号没有模型供应商管理权限。</p></section>${scenariosControl}`;
    return;
  }
  if (!model) {
    main.innerHTML = `<h1>模型供应商</h1>
      <div class="row review-tools"><button class="primary" type="button" aria-pressed="true">TTS</button></div>
      <div class="pvLayout topspace">
        <section class="pvRail"><div class="between"><h2>供应商</h2></div><div>
          <button type="button" aria-pressed="true">${logo}<span>${provider}<small>${models.length} 个 TTS 模型</small></span></button>
          <a class="navlink" href="?provider=${qwen ? 'minimax' : 'qwen'}">${qwen ? 'MiniMax' : '千问'}</a>
        </div></section>
        <div class="stack">
          <section class="pvSummary"><div class="between"><div class="ident">${logo}<div><h2>${provider}</h2>
            <span class="dot">${state === 'unconfigured' ? '未配置' : '已启用'}</span></div></div>
            <button data-action="connection">连接配置</button></div>
            <div class="pvFacts"><div><small>服务器 URL</small><code>${server}</code></div>
            <div><small>API Key</small><code>${state === 'unconfigured' ? '未配置' : '已配置'}</code></div></div></section>
          <section><h2>预置 TTS 模型</h2>
          <table class="review-list"><thead><tr><th scope="col">模型 ID</th><th scope="col">音色来源</th><th scope="col">操作</th></tr></thead>
            <tbody>${models.map(id => `<tr><td><code>${id}</code></td><td>${!qwen ? '系统、复刻' : id === realtime ? '系统预置' : id === qwenFlash ? '系统预置、账号音色' : '账号音色'}</td>
            <td><button class="text" data-action="open" data-model="${id}">管理音色</button></td></tr>`).join('')}</tbody></table></section>
        </div>
      </div>${scenariosControl}`;
    return;
  }

  const configured = state !== 'unconfigured';
  const hasList = canShowList();
  main.innerHTML = `<div class="stack"><button type="button" class="ghost review-back" data-action="back">${icons.ArrowLeft} 返回模型目录</button>
      <div class="ident">${logo}<div><h1>${model}</h1><small>${provider} · TTS</small></div></div>
      <section><div class="between review-tools"><h2>音色管理</h2><div class="row review-tools">
        ${configured ? `${syncSupported() ? `<button data-action="refresh" ${state === 'loading' ? 'disabled' : ''}>${state === 'loading' ? '正在读取' : '刷新音色'}</button>` : ''}
        <button data-action="add">添加音色 ID</button>` : '<button class="primary" data-action="connection">连接配置</button>'}</div></div>
      ${syncSupported() ? `<div class="review-feedback" role="${['error', 'stale'].includes(state) ? 'alert' : 'status'}">${{
        ready: `<small>已从 ${provider} 读取${qwen ? '账号' : ''}音色</small>`,
        idle: '<small>尚未同步音色，点击「刷新音色」读取。</small>',
        loading: '<div class="skeleton" aria-label="正在读取音色"><i></i><i></i><i></i></div>',
        empty: `<small>已从 ${provider} 读取${qwen ? '账号' : ''}音色</small>`,
        error: `<p class="info">无法读取${qwen ? '账号' : ' MiniMax '}音色。请重试或检查 <button class="text" data-action="connection">连接配置</button>。</p>`,
        stale: '<p class="info">刷新失败，正在显示上次成功读取的音色。请重试或检查 <button class="text" data-action="connection">连接配置</button>。</p>',
        unconfigured: `<p class="info">保存 ${provider} API Key 后，点击「刷新音色」读取${qwen ? '账号' : '系统与复刻'}音色。</p>`,
      }[state]}</div>` : '<p class="review-caption">系统音色来自百炼官方目录。</p>'}
      ${qwen && model === qwenFlash ? '<p class="review-caption">系统音色来自百炼官方目录。账号音色包括复刻与设计。</p>' : ''}
      ${hasList ? `<div class="row review-filters">
        <input id="review-query" type="search" placeholder="搜索音色名称或 ID" aria-label="搜索音色名称或 ID">
        <select id="review-source" aria-label="音色来源"><option value="">全部来源</option>
        ${systemAvailable() ? '<option>系统</option>' : ''}
        ${syncSupported() ? `<option ${state === 'empty' ? 'selected' : ''}>${accountLabel}</option>` : ''}<option>手动添加</option></select>
      </div><div id="review-results"></div>` : ''}
      <p id="review-preview" class="review-caption" role="status" hidden></p>
      </section>${scenariosControl}</div>`;
  renderList();
}

function renderList() {
  const results = $('#review-results');
  if (!results) return;
  const source = $('#review-source').value;
  const query = $('#review-query').value.trim().toLowerCase();
  const accountVoices = samples().filter(([, , type]) =>
    type !== accountLabel || ['ready', 'stale'].includes(state));
  const localVoices = manual.filter(voice => voice.model === model).map(voice => [voice.name, voice.id, '手动添加']);
  const matches = [...accountVoices, ...localVoices].filter(([name, id, type]) =>
    (!source || type === source) && [name, id].some(value => value.toLowerCase().includes(query)));
  results.innerHTML = matches.length ? `<table class="review-list topspace"><thead><tr>
    <th scope="col">音色名称 / ID</th><th scope="col">来源</th><th scope="col">操作</th></tr></thead>
    <tbody>${matches.map(([name, id, type], index) => `<tr><td><strong>${escapeText(name)}</strong>
      <small><code>${escapeText(id)}</code></small></td><td><span class="pill">${type}</span></td>
      <td><button class="text" data-action="preview" data-index="${index}" ${state === 'unconfigured' ? 'disabled' : ''}>${icons.Play} 试听</button></td></tr>`).join('')}</tbody></table>
      <small role="status">显示 ${matches.length} 个音色</small>` :
    `<p class="info" role="status">${!query && source === accountLabel && state === 'empty'
      ? qwen ? '此模型暂无可用的账号音色。已有音色 ID 时可手动添加。'
        : '暂无复刻音色。MiniMax 会列出已用于语音合成的复刻音色。已有音色 ID 时可手动添加。'
      : !query && state === 'idle' ? '尚未同步音色，点击「刷新音色」读取。' : '没有匹配的音色。请调整搜索或来源筛选。'}</p>`;
  results.onclick = event => {
    const button = event.target.closest('[data-action=preview]');
    if (!button) return;
    const preview = $('#review-preview');
    clearTimeout(previewTimer);
    preview.hidden = false;
    preview.textContent = '正在准备试听';
    const [name] = matches[Number(button.dataset.index)];
    previewTimer = setTimeout(() => {
      preview.textContent = `试听 · ${name}（原型反馈）`;
    }, 450);
  };
}

function refresh() {
  clearTimeout(requestTimer);
  state = 'loading';
  render();
  requestTimer = setTimeout(() => {
    state = 'ready';
    render();
    $('[data-action=refresh]')?.focus();
  }, 650);
}

function showDialog(trigger, type) {
  dialogTrigger = trigger;
  dialog.dataset.kind = type;
  odDialog(dialog, type === 'connection' ? {
    title: `连接配置 · ${provider}`, submit: '保存', content: `
      <label class="field">服务器 URL<input type="url" value="${server}" required></label>
      <label class="field">API Key<input type="password" placeholder="原型使用示例凭据" autocomplete="off"></label>`,
  } : {
    title: '添加音色 ID', submit: '添加音色', content: `
      <label class="field">音色名称<input name="name" required maxlength="100"></label>
      <label class="field">音色 ID<input name="id" required maxlength="128" spellcheck="false"></label>
      <small>适用于已取得 ID、暂未出现在供应商列表中的音色。</small>`,
  });
}

main.addEventListener('click', event => {
  const button = event.target.closest('button[data-action]');
  if (!button) return;
  switch (button.dataset.action) {
    case 'open':
      previousModel = model = button.dataset.model;
      render();
      $('[data-action=back]').focus();
      break;
    case 'back':
      clearTimeout(requestTimer);
      if (state === 'loading') state = 'ready';
      model = undefined;
      render();
      $(`[data-model="${previousModel}"]`)?.focus();
      break;
    case 'refresh': refresh(); break;
    case 'connection':
    case 'add': showDialog(button, button.dataset.action); break;
  }
});
main.addEventListener('input', event => {
  if (event.target.id === 'review-query') renderList();
});
main.addEventListener('change', event => {
  if (event.target.id === 'review-source') renderList();
  if (event.target.id === 'review-state') {
    clearTimeout(requestTimer);
    state = event.target.value;
    render();
    $('.review-controls').open = true;
    $('#review-state').focus();
  }
});
dialog.addEventListener('click', event => {
  if (event.target.closest('[data-do=close]')) dialog.close();
});
dialog.addEventListener('close', () => dialogTrigger?.focus());
dialog.addEventListener('submit', event => {
  event.preventDefault();
  if (dialog.dataset.kind === 'connection') {
    dialog.close();
    state = 'idle'; render();
    if (model && syncSupported()) $('[data-action=refresh]')?.focus();
    else $('[data-action=connection]')?.focus();
    return;
  }
  const fields = new FormData(event.target);
  const id = fields.get('id').trim();
  const name = fields.get('name').trim();
  const error = $('#err');
  if (!id || !name || samples().some(([, value]) => value === id) ||
      manual.some(voice => voice.model === model && voice.id === id)) {
    error.textContent = !id || !name ? '请输入音色名称和 ID。' : '该音色 ID 已存在。';
    error.hidden = false;
    return;
  }
  manual.push({model, name, id});
  dialog.close();
  render();
  $('[data-action=add]')?.focus();
  if ($('#review-source')) {
    $('#review-source').value = '手动添加';
    $('#review-query').value = '';
    renderList();
  }
  const preview = $('#review-preview');
  preview.hidden = false;
  preview.textContent = `已添加音色 · ${name}`;
});
$('#voice-theme').onclick = () => {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
};
$('#voice-menu').onclick = event => {
  const open = document.body.classList.toggle('fold');
  event.currentTarget.setAttribute('aria-expanded', String(open));
};
document.querySelectorAll("[data-icon]").forEach(node => { node.innerHTML = icons[node.dataset.icon] || ""; });
if (params.get('theme') === 'dark') document.documentElement.dataset.theme = 'dark';
render();
