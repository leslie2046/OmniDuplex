const query = new URLSearchParams(location.search)
const rail = document.querySelector('#providers')
const catalog = document.querySelector('#catalog')
const scenario = document.querySelector('#scenario')
const modelFilter = document.querySelector('#model-filter')
const dialog = document.querySelector('#catalog-dialog')
const providerReview = {
  ...ttsCatalogReview,
  deepseek: { name: 'DeepSeek', logo: 'deepseek.ico', url: 'https://api.deepseek.com/v1', models: [] },
  siliconflow: { name: '硅基流动', logo: 'siliconflow.ico', url: 'https://api.siliconflow.cn/v1', models: [] },
  xinference: { name: 'Xinference', logo: 'xinference.png', url: 'http://127.0.0.1:9997/v1', models: [] },
}
const llmExamples = { minimax: 'MiniMax-M2.5', qwen: 'qwen-plus', deepseek: 'deepseek-chat' }
const ttsOnly = ['xfyun', 'volcengine', 'openai']
const asrProviders = ['siliconflow', 'xinference', 'vllm']
const connections = new Map()
const otherModels = new Map()
const disabledPresets = new Set()
const fields = {
  appId: ['appId', 'App ID'],
  apiKey: ['apiKey', 'API Key', true],
  xfyunKey: ['apiKey', 'APIKey', true],
  apiSecret: ['apiSecret', 'APISecret', true],
  accessKey: ['accessKey', 'Access Key', true],
}
let provider = Object.hasOwn(providerReview, query.get('provider')) ? query.get('provider') : 'xfyun'
let theme = query.get('theme') === 'dark' ? 'dark' : 'light'
let kind = query.get('kind') === 'tts' ? 'tts' : 'all'
let restoreFocus
let noticeTimer

const escapeText = value => String(value).replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[char])
const connection = id => connections.get(id) ?? {
  saved: query.get('state') !== 'unconfigured',
  url: providerReview[id].url,
  auth: query.get('auth') === 'legacy' ? 'legacy' : 'key',
}
const fieldList = (id, auth) => id === 'xfyun' ? [['appId', 'APPID'], fields.xfyunKey, fields.apiSecret]
  : id === 'volcengine' && auth === 'legacy' ? [fields.appId, fields.accessKey] : [fields.apiKey]
const matchesKind = id => kind === 'all' || (kind === 'tts' && providerReview[id].models.length > 0)
  || (kind === 'llm' && !ttsOnly.includes(id)) || (kind === 'asr' && asrProviders.includes(id))

function mark(item) {
  const icon = item.logo ? `<img src="ui/provider-logos/${item.logo}" alt="">` : icons.Cloud
  return `<span class="pvMark">${icon}</span>`
}

function render() {
  const visible = Object.keys(providerReview).filter(matchesKind)
  if (!visible.includes(provider)) provider = visible[0]
  const current = providerReview[provider]
  const { saved, auth, url } = connection(provider)
  const showTts = kind === 'all' || kind === 'tts'
  const addTts = showTts && provider === 'vllm'
  const discover = kind === 'llm' || kind === 'asr' || kind === 'all' && !ttsOnly.includes(provider) && provider !== 'minimax'
  const models = (otherModels.get(provider) ?? []).filter(model => kind === 'all' || model.kind === kind)
  document.documentElement.dataset.theme = theme
  scenario.value = saved ? 'configured' : 'unconfigured'
  document.querySelector('#provider-count').textContent = visible.length + ' 个'
  modelFilter.querySelectorAll('[data-kind]').forEach(button => {
    button.classList.toggle('picked', button.dataset.kind === kind)
    button.setAttribute('aria-pressed', String(button.dataset.kind === kind))
  })
  rail.innerHTML = visible.map(id => `<button type="button" data-provider="${id}" aria-pressed="${id === provider}">${mark(providerReview[id])}
    <span>${providerReview[id].name}<small>${connection(id).saved ? '已启用' : '未配置'}</small></span>
    <i class="${connection(id).saved ? 'ok' : ''}"></i></button>`).join('')
  const exposedFields = fieldList(provider, auth).map(([, label]) => label).join(' · ')
  catalog.innerHTML = `<section class="panel pvSummary review-summary stack">
    <div class="between"><div class="row">${mark(current)}<div><h2>${current.name}</h2>
      <small class="${saved ? 'review-ready' : ''}">${saved ? '● 已启用' : '未配置'}</small></div></div>
      <button type="button" id="configure-provider">${icons.Settings2} 连接配置</button>
    </div>
    <div class="pvFacts"><div><small>服务器 URL</small><b><code>${escapeText(url)}</code></b></div>
      <div><small>${exposedFields}</small><b>${saved ? '已配置' : '未配置'}</b></div></div>
    </section>${showTts && current.models.length ? presetCatalog(current, saved) : ''}
    ${models.length || discover || addTts ? otherCatalog(models, discover, addTts, saved) : ''}`
}

function presetCatalog(current, saved) {
  return `<section class="panel stack" aria-labelledby="preset-tts-title">
    <h2 id="preset-tts-title">预置 TTS 模型</h2>
    ${!saved ? '<p class="review-support">保存供应商连接后可管理自定义音色、试听，并在应用中选择模型。</p>' : ''}
    <table class="review-table" aria-label="预置 TTS 模型">
      <thead><tr><th>模型 ID</th><th>官方音色</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>${current.models.map(([id, count, , description]) => {
        const custom = ttsReviewStoredVoices(provider, id)?.filter(voice => voice.source === 'custom').length || 0
        const available = count || custom
        const enabled = !disabledPresets.has(provider + ':' + id)
        const state = !saved ? '待配置连接' : !enabled ? '已停用' : available ? '已启用' : '待添加音色'
        return `<tr><td><code>${id}</code>${description ? `<small>${description}</small>` : ''}</td>
          <td>${count ? `${count} 个官方预置` : '使用账号音色'}${custom ? `<small>${custom} 个自定义</small>` : ''}</td>
          <td><div class="review-preset-state"><small class="${saved && enabled ? available ? 'review-ready' : 'review-pending' : ''}">${state}</small>
            ${saved ? `<button type="button" class="pvSwitch" data-toggle-model="${id}" role="switch"
              aria-label="启用 ${id}" aria-checked="${enabled}"></button>` : ''}</div></td>
          <td><a class="btn text" href="${ttsReviewVoiceURL(provider, id, theme, saved)}" aria-label="${saved ? '管理' : '查看'} ${id} 音色">
            ${saved ? '管理音色' : '查看音色'}</a></td></tr>`
      }).join('')}</tbody>
    </table>
  </section>`
}

function otherCatalog(models, discover, addTts, saved) {
  return `<section class="panel stack"><div class="between review-catalog-title"><h2>${kind === 'llm' ? '语言模型' : kind === 'asr' ? '语音识别模型' : '其他模型'}</h2>
    <div class="row">
      ${addTts ? `<button type="button" id="add-custom-tts" ${discover ? '' : 'class="primary"'} ${saved ? '' : 'disabled'}>${icons.Plus} 添加 TTS 模型</button>` : ''}
      ${discover ? `<button type="button" id="discover-models" class="primary" ${saved ? '' : 'disabled'}>${icons.ScanSearch} 批量添加</button>` : ''}
    </div></div>
    ${models.length ? `<table class="review-table" aria-label="已添加模型"><thead><tr><th>模型 ID</th><th>类型</th></tr></thead>
      <tbody>${models.map(model => `<tr><td><code>${escapeText(model.id)}</code></td><td>${model.kind.toUpperCase()}</td></tr>`).join('')}</tbody></table>`
      : `<p class="review-catalog-empty">${saved ? '暂无已添加模型' : '保存连接配置后可添加模型。'}</p>`}
    </section>`
}

function openDialog(trigger, options, onSubmit) {
  restoreFocus = '#' + trigger.id
  odDialog(dialog, options)
  const form = dialog.querySelector('form')
  form.addEventListener('submit', event => {
    event.preventDefault()
    onSubmit(new FormData(form), form)
  })
  return form
}

function showNotice(message) {
  const notice = document.querySelector('#notice')
  notice.textContent = message
  clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => { notice.textContent = '' }, 2400)
}

function configure(trigger) {
  const current = connection(provider)
  let clearing = false
  const form = openDialog(trigger, {
    title: '连接配置 · ' + providerReview[provider].name,
    submit: '保存配置',
    content: `<div class="stack review-fields">
      <label class="field">服务器 URL<input name="url" type="url" required maxlength="1024"></label>
      <small>${['vllm', 'xinference'].includes(provider) ? '自托管地址须从生产 Worker 可达。' : '仅允许官方 API 地址。'}</small>
      ${provider === 'volcengine' ? `<label class="field">鉴权方式<select name="auth">
        <option value="key">API Key（新版）</option><option value="legacy">App ID + Access Key（旧版）</option></select></label>` : ''}
      <div class="stack" id="credential-fields"></div>
      ${current.saved ? `<div class="between review-credential-status">
        <small data-clear-status>已保存凭据</small><button type="button" class="text danger" data-clear>清除凭据</button>
      </div>` : ''}
    </div>`,
  }, (values, form) => {
    const auth = values.get('auth') ?? current.auth
    const url = values.get('url').trim()
    const inputs = Array.from(form.querySelectorAll('[data-credential]'))
    const mustReplace = !current.saved || auth !== current.auth || url !== current.url || inputs.some(input => input.value.trim())
    if (!clearing && mustReplace) {
      const invalid = inputs.filter(input => !input.value.trim())
      invalid.forEach(input => {
        input.setAttribute('aria-invalid', 'true')
        form.querySelector('#' + input.id + '-error').hidden = false
      })
      if (invalid.length) {
        invalid[0].focus()
        return
      }
    }
    // The review records connection status only. Credential text is discarded.
    connections.set(provider, { saved: !clearing, url, auth })
    dialog.close()
    render()
    showNotice(clearing ? '示例凭据已清除' : '示例配置已保存')
  })
  form.elements.url.value = current.url
  if (form.elements.auth) form.elements.auth.value = current.auth

  function renderFields() {
    const auth = form.elements.auth?.value ?? 'key'
    const active = current.saved && auth === current.auth
    const credentials = fieldList(provider, auth)
    form.querySelector('#credential-fields').innerHTML = credentials.map(([name, label, secret]) => {
      const id = 'connection-' + name
      return `<div class="review-credential"><label for="${id}">${label}</label>
        <div class="review-secret">
          <input id="${id}" name="${name}" type="${secret ? 'password' : 'text'}" data-credential
            aria-describedby="${id}-error" autocomplete="${secret ? 'new-password' : 'off'}" spellcheck="false"
            placeholder="${clearing ? '保存后清除' : active ? credentials.length > 1 ? '已保存' : '已保存，留空保留' : '填写 ' + label}" ${clearing ? 'disabled' : ''}>
          ${secret ? `<button type="button" class="ghost" data-reveal="${id}" data-label="${label}" aria-label="显示 ${label}" ${clearing ? 'disabled' : ''}>${icons.Eye}</button>` : ''}
        </div>
        <small id="${id}-error" role="alert" hidden>请填写 ${label}</small>
      </div>`
    }).join('') + (active && credentials.length > 1 && !clearing ? '<small>全部留空可保留原凭据。替换时请填齐全部字段。</small>' : '')
  }
  renderFields()
  form.elements.auth?.addEventListener('change', renderFields)
  form.addEventListener('input', event => {
    if (!event.target.hasAttribute('data-credential')) return
    event.target.removeAttribute('aria-invalid')
    form.querySelector('#' + event.target.id + '-error').hidden = true
  })
  form.addEventListener('click', event => {
    const reveal = event.target.closest('[data-reveal]')
    if (reveal) {
      const input = form.querySelector('#' + reveal.dataset.reveal)
      const visible = input.type === 'password'
      input.type = visible ? 'text' : 'password'
      reveal.setAttribute('aria-label', (visible ? '隐藏 ' : '显示 ') + reveal.dataset.label)
      reveal.innerHTML = visible ? icons.EyeOff : icons.Eye
    }
    const clear = event.target.closest('[data-clear]')
    if (clear) {
      clearing = !clearing
      clear.textContent = clearing ? '撤销清除' : '清除凭据'
      clear.classList.toggle('danger', !clearing)
      form.querySelector('[data-clear-status]').textContent = clearing ? '保存后移除已存凭据' : '已保存凭据'
      if (form.elements.auth) form.elements.auth.disabled = clearing
      renderFields()
    }
  })
}

function addModel(trigger) {
  const custom = trigger.id === 'add-custom-tts'
  const example = llmExamples[provider]
  const modelKind = custom ? 'tts' : kind === 'asr' ? 'asr' : 'llm'
  const input = custom ? '<label class="field">上游模型 ID<input name="id" required maxlength="120"></label>'
    : example && modelKind === 'llm' ? `<label class="row"><input type="checkbox" name="id" value="${example}" required>${example} <span class="pill">LLM</span></label>`
      : '<p>此原型暂无该类型的发现结果。</p>'
  openDialog(trigger, {
    title: custom ? '添加 TTS 模型' : '批量添加模型',
    content: `<div class="stack review-fields">${input}</div>`,
    submit: custom ? '添加模型' : example && modelKind === 'llm' ? '添加所选模型' : '',
  }, values => {
    const id = values.get('id')?.trim()
    if (!id) return
    const models = otherModels.get(provider) ?? []
    if (!models.some(model => model.id === id)) otherModels.set(provider, [...models, { id, kind: modelKind }])
    dialog.close()
    render()
    showNotice('已添加示例模型')
  })
}

document.querySelectorAll('[data-icon]').forEach(node => { node.innerHTML = icons[node.dataset.icon] || '' })
const themeButton = document.querySelector('#theme')
function applyTheme() {
  themeButton.innerHTML = theme === 'dark' ? icons.Sun : icons.Moon
  render()
}
themeButton.onclick = () => { theme = theme === 'light' ? 'dark' : 'light'; applyTheme() }
document.querySelector('#catalog-menu').onclick = event => {
  event.currentTarget.setAttribute('aria-expanded', String(document.body.classList.toggle('fold')))
}
scenario.onchange = () => {
  connections.set(provider, { ...connection(provider), saved: scenario.value === 'configured' })
  render()
}
rail.onclick = event => {
  const source = event.target.closest('[data-provider]')
  if (!source) return
  provider = source.dataset.provider
  render()
  rail.querySelector('[aria-pressed=true]').focus({ preventScroll: true })
}
modelFilter.onclick = event => {
  const source = event.target.closest('[data-kind]')
  if (!source) return
  kind = source.dataset.kind
  render()
}
catalog.onclick = event => {
  const trigger = event.target.closest('button')
  if (trigger?.id === 'configure-provider') configure(trigger)
  else if (trigger?.matches('#discover-models, #add-custom-tts')) addModel(trigger)
  else if (trigger?.dataset.toggleModel) {
    const model = trigger.dataset.toggleModel
    const key = provider + ':' + model
    if (disabledPresets.has(key)) disabledPresets.delete(key)
    else disabledPresets.add(key)
    render()
    catalog.querySelector(`[data-toggle-model="${CSS.escape(model)}"]`).focus({ preventScroll: true })
  }
}
dialog.addEventListener('click', event => {
  if (event.target.closest('[data-do=close]')) dialog.close()
})
dialog.addEventListener('close', () => {
  dialog.querySelector('form')?.reset()
  document.querySelector(restoreFocus)?.focus({ preventScroll: true })
})
applyTheme()
