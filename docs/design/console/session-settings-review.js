(() => {
  const get = id => document.getElementById(id)
  const dialog = get('session-settings-dialog')
  const iconsFor = name => icons[name].replace('width="18" height="18"', 'width="16" height="16" aria-hidden="true"')
  const params = new URLSearchParams(location.search)
  const app = get('app-settings-review')
  if (app && params.get('view') === 'list') {
    get('app-list-review').hidden = false
    app.querySelector('.review-app-detail').hidden = true
    get('app-review-list-link').hidden = true
  }
  const systemPrompt = '你是一名助手，名叫小艾'
  const ttsPresets = [
    { id: 'calm', label: '自然平稳（默认）', prompt: '用自然、平静、温和的语气说话，保持音高、音量和语速稳定，避免夸张的情绪表达。' },
    { id: 'service', label: '专业客服', prompt: '以专业客服的口吻说话，亲切而克制，吐字清晰，语速适中，保持平稳的语调。' },
    { id: 'neutral', label: '冷静理性', prompt: '用冷静、理性、客观的语气说话，保持情绪中性，避免明显的音调变化和戏剧化表达。' },
  ]
  const profiles = {
    local: {
      name: '本地 TTS',
      speaker: 'Vivian',
      prompt: ttsPresets[0].prompt,
      voices: ['Vivian', 'Serena', 'Uncle_Fu', 'Ryan', 'Aiden', 'Ono_Anna', 'Sohee', 'Eric', 'Dylan'],
    },
    api: {
      name: 'vLLM / Qwen3-TTS CustomVoice',
      speaker: 'Serena',
      prompt: '',
      voices: ['Vivian', 'Serena', 'Uncle_Fu', 'Ryan', 'Aiden', 'Ono_Anna', 'Sohee', 'Eric', 'Dylan'],
    },
  }
  const unavailable = '当前 TTS 绑定不可用'
  const configuredBinding = params.get('binding')
  let binding = ['api', 'unavailable'].includes(configuredBinding) ? configuredBinding : 'local'
  let opener

  function showSettings(button, title, content, submit, onSubmit) {
    opener = button
    odDialog(dialog, { title, content, submit })
    dialog.querySelector('h2').id = 'sessionSettingsTitle'
    dialog.setAttribute('aria-labelledby', 'sessionSettingsTitle')
    const reset = dialog.querySelector('.settings-reset')
    if (reset) dialog.querySelector('.actions').prepend(reset)
    dialog.querySelector('form').addEventListener('submit', event => {
      event.preventDefault()
      onSubmit(new FormData(event.currentTarget))
    })
  }

  dialog.addEventListener('click', event => {
    if (event.target.closest('[data-do="close"]')) dialog.close()
  })
  dialog.addEventListener('close', () => opener?.focus({ preventScroll: true }))

  const ttsFields = `<label class="field">发音人<select name="speaker" required></select></label>
    <label class="field">语音风格<select name="ttsPreset">
      ${ttsPresets.map(({ id, label }) => `<option value="${id}">${label}</option>`).join('')}
      <option value="custom">自定义</option>
    </select></label>
    <label class="field">合成提示词<textarea name="ttsPrompt" rows="3" maxlength="1000"></textarea></label>`

  function syncTtsPreset(form) {
    const match = ttsPresets.find(({ prompt }) => prompt === form.elements.ttsPrompt.value)
    form.elements.ttsPreset.value = match?.id ?? 'custom'
  }

  function bindTtsPreset(form) {
    const preset = form.elements.ttsPreset
    const prompt = form.elements.ttsPrompt
    preset.addEventListener('change', () => {
      const choice = ttsPresets.find(({ id }) => id === preset.value)
      if (choice) prompt.value = choice.prompt
      else prompt.focus()
    })
    prompt.addEventListener('input', () => syncTtsPreset(form))
  }

  function fillTts(form, model, values = {}) {
    const speaker = form.elements.speaker
    const prompt = form.elements.ttsPrompt
    const preset = form.elements.ttsPreset
    speaker.replaceChildren(...model.voices.map(voice => new Option(voice, voice)))
    speaker.value = values.speaker ?? model.speaker
    prompt.value = values.ttsPrompt ?? model.prompt
    preset.closest('label').hidden = model !== profiles.local
    preset.disabled = model !== profiles.local
    prompt.placeholder = model === profiles.local ? '留空使用默认提示词' : '留空使用模型的默认播报风格'
    syncTtsPreset(form)
  }

  function readTts(values, base) {
    const speaker = values.get('speaker')
    const ttsPrompt = values.get('ttsPrompt')
    return {
      ...(speaker !== base.speaker ? { speaker } : {}),
      ...(ttsPrompt && ttsPrompt !== base.prompt ? { ttsPrompt } : {}),
    }
  }

  if (!app) {
    const panel = get('playground-settings')
    const systemField = get('settings-prompt')
    const locked = get('review-lock')
    const adjust = get('settings-adjust')
    const resetPrompt = get('settings-prompt-reset')
    const model = profiles[binding]
    const base = { temperature: '0.7', maxTokens: '1024', overlap: '允许打断', instructions: systemPrompt }
    let trial = {}

    function updatePanel() {
      const active = !locked.checked ? trial : {}
      get('settings-temperature').textContent = active.temperature ?? base.temperature
      get('settings-max-tokens').textContent = active.maxTokens ?? base.maxTokens
      get('settings-binding').textContent = model?.name ?? unavailable
      get('settings-speaker').textContent = active.speaker ?? model?.speaker ?? '—'
      get('settings-overlap').textContent = active.overlap ?? base.overlap
      systemField.value = active.instructions ?? base.instructions
      updatePromptSource()
      systemField.readOnly = locked.checked
      adjust.disabled = locked.checked || !model
      get('settings-locked').hidden = !locked.checked
    }

    function updatePromptSource() {
      const changed = systemField.value !== base.instructions && !locked.checked
      get('settings-source').textContent = changed
        ? '临时提示词 · 用于下次调试连接'
        : '应用默认 · 修改后用于下次调试连接'
      resetPrompt.hidden = !changed
    }

    systemField.addEventListener('input', () => {
      if (systemField.value === base.instructions || !systemField.value.trim()) delete trial.instructions
      else trial.instructions = systemField.value
      updatePromptSource()
    })
    systemField.addEventListener('blur', () => {
      if (!systemField.value.trim()) updatePanel()
    })
    resetPrompt.addEventListener('click', () => {
      delete trial.instructions
      updatePanel()
      systemField.focus()
    })
    locked.addEventListener('change', () => {
      updatePanel()
      panel.scrollIntoView({ block: 'nearest' })
    })

    adjust.addEventListener('click', () => {
      showSettings(adjust, '调整会话参数', `<div class="settings-dialog-fields">
        <small>当前值已填入。调整仅用于下次调试连接。</small>
        <div class="settings-dialog-grid">
          <label class="field">Temperature<input name="temperature" type="number" min="0" max="2" step="0.01" required></label>
          <label class="field">最大输出<input name="maxTokens" type="number" min="1" max="32768" required></label>
        </div>
        <label class="field">打断策略<select name="overlap"><option>允许打断</option><option>播放期间聆听</option></select><small>仅用于语音调试。</small></label>
        <label class="field">系统提示词<textarea name="instructions" rows="2" maxlength="8000"></textarea></label>
        <h3>语音合成 · ${model.name}</h3>
        ${ttsFields}
        <button type="button" class="text settings-reset" id="restore-playground">恢复应用配置</button>
        </div>`, '应用', values => {
        trial = {}
        for (const [key, original] of Object.entries(base)) {
          const value = values.get(key)
          if (value.trim() && value !== original) trial[key] = value
        }
        Object.assign(trial, readTts(values, model))
        updatePanel()
        dialog.close()
      })
      const form = dialog.querySelector('form')
      bindTtsPreset(form)
      function fillTrial(values) {
        for (const [key, value] of Object.entries(base)) form.elements[key].value = values[key] ?? value
        fillTts(form, model, values)
      }
      fillTrial(trial)
      get('restore-playground').addEventListener('click', () => fillTrial({}))
    })
    updatePanel()
    return
  }

  document.querySelectorAll('[data-icon]').forEach(element => { element.innerHTML = iconsFor(element.dataset.icon) })
  const theme = get('theme')
  theme.addEventListener('click', () => {
    const dark = document.documentElement.dataset.theme === 'light'
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    theme.innerHTML = iconsFor(dark ? 'Sun' : 'Moon')
    theme.setAttribute('aria-label', dark ? '切换到浅色主题' : '切换到深色主题')
  })
  const nav = document.querySelector('.nav-toggle')
  function toggleNavigation(open) {
    document.body.classList.toggle('fold', open)
    nav.setAttribute('aria-expanded', String(open))
  }
  nav.addEventListener('click', () => toggleNavigation(!document.body.classList.contains('fold')))
  document.querySelector('.veil').addEventListener('click', () => { toggleNavigation(false); nav.focus() })

  const tabs = [...document.querySelectorAll('[data-app-tab]')]
  function showTab(tab) {
    get('save-app').hidden = tab === 'overview'
    for (const button of tabs) {
      const selected = tab === button.dataset.appTab
      button.setAttribute('aria-pressed', String(selected))
      get('app-' + button.dataset.appTab).hidden = !selected
    }
  }
  tabs.forEach(button => button.addEventListener('click', () => showTab(button.dataset.appTab)))
  showTab(tabs.some(tab => tab.dataset.appTab === params.get('view')) ? params.get('view') : 'overview')

  const saved = get('save-app')
  const draftStatus = get('draft-state')
  const appPrompt = get('app-prompt')
  const historyMode = get('history-mode')
  const historyTurns = get('history-turns')
  let ttsValues = {}
  let dirty = false

  function updateDraft() {
    saved.disabled = !dirty || Boolean(app.querySelector('input:invalid:not([hidden])'))
    draftStatus.textContent = dirty ? '有未保存的修改' : ''
    get('app-prompt-source').textContent = appPrompt.value.trim() && appPrompt.value !== systemPrompt
      ? '应用自定义' : '服务默认'
  }

  function edit() {
    dirty = true
    updateDraft()
  }

  function updateBinding() {
    const model = profiles[binding]
    get('model-tts').textContent = get('overview-tts').textContent = model?.name ?? unavailable
    get('model-speaker').textContent = model ? '发音人 · ' + (ttsValues.speaker ?? model.speaker) : '请选择可用的 TTS 模型'
    document.querySelector('.app-heading a').href = 'playground-conversation-review.html' + (binding === 'local' ? '' : '?binding=' + binding)
  }

  const configure = get('configure-tts')
  configure.addEventListener('click', () => {
    showSettings(configure, '配置语音合成', `<div class="settings-dialog-fields">
      <label class="field">TTS 模型<select name="binding" aria-label="TTS 模型">
        <option value="local">本地 TTS</option>
        <option value="api">vLLM / Qwen3-TTS CustomVoice</option>
        ${binding === 'unavailable' ? '<option value="unavailable" disabled>当前绑定不可用</option>' : ''}
      </select></label>
      <div class="settings-dialog-fields" id="app-tts-fields">${ttsFields}
        <button type="button" class="text settings-reset" id="restore-tts">恢复默认值</button>
      </div>
      <p class="info" id="binding-unavailable" hidden>当前绑定不可用，请选择本地 TTS 或可用的 API TTS 模型。</p>
    </div>`, '确定', values => {
      const nextBinding = values.get('binding')
      const model = profiles[nextBinding]
      if (!model) return
      binding = nextBinding
      ttsValues = readTts(values, model)
      updateBinding()
      edit()
      dialog.close()
    })
    const form = dialog.querySelector('form')
    dialog.classList.add('tts-settings-dialog')
    bindTtsPreset(form)
    const modelField = form.elements.binding
    modelField.value = binding
    function loadModel(values) {
      const model = profiles[modelField.value]
      get('app-tts-fields').hidden = !model
      get('binding-unavailable').hidden = !!model
      get('restore-tts').hidden = !model
      form.querySelector('button[type="submit"], button:not([type])').disabled = !model
      form.elements.speaker.disabled = !model
      if (model) fillTts(form, model, values)
    }
    modelField.addEventListener('change', () => loadModel(modelField.value === binding ? ttsValues : {}))
    get('restore-tts').addEventListener('click', () => loadModel({}))
    loadModel(ttsValues)
  })

  const expandPrompt = get('expand-prompt')
  expandPrompt.addEventListener('click', () => {
    showSettings(expandPrompt, '编辑系统提示词', '<label class="field"><span class="review-sr">系统提示词</span><textarea name="instructions" rows="10" maxlength="8000"></textarea></label>', '确定', values => {
      appPrompt.value = values.get('instructions') || systemPrompt
      edit()
      dialog.close()
    })
    dialog.querySelector('textarea').value = appPrompt.value
  })
  appPrompt.addEventListener('blur', () => {
    if (!appPrompt.value.trim()) appPrompt.value = systemPrompt
    updateDraft()
  })
  historyMode.addEventListener('change', () => {
    historyTurns.hidden = historyMode.value === 'auto'
    historyTurns.required = !historyTurns.hidden
    if (!historyTurns.hidden) historyTurns.focus()
  })
  for (const id of ['app-session', 'app-tools']) get(id).addEventListener('input', edit)

  get('restore-app-session').addEventListener('click', () => {
    appPrompt.value = systemPrompt
    historyMode.value = 'auto'
    historyTurns.value = ''
    historyTurns.hidden = true
    historyTurns.required = false
    get('app-overlap').selectedIndex = 0
    get('app-vad').selectedIndex = 0
    get('app-silence').value = 500
    edit()
  })
  get('restore-app-tools').addEventListener('click', () => {
    get('round-limit').value = 5
    get('result-timeout').value = 30
    edit()
  })
  saved.addEventListener('click', () => {
    dirty = false
    updateDraft()
    draftStatus.textContent = '已保存示例配置'
  })
  updateBinding()
  if (params.get('open') === 'tts') {
    showTab('model')
    configure.click()
  }
})()
