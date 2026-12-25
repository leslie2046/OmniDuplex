const byId = id => document.getElementById(id)
const icon = (name, size = 16) => icons[name].replace('width="18" height="18"', `width="${size}" height="${size}" aria-hidden="true"`)

document.querySelectorAll('[data-icon]').forEach(element => {
  element.innerHTML = icon(element.dataset.icon, Number(element.dataset.size) || 16)
})
byId('wave').innerHTML = wave

const theme = byId('theme')
theme.addEventListener('click', () => {
  const dark = document.documentElement.dataset.theme === 'light'
  document.documentElement.dataset.theme = dark ? 'dark' : 'light'
  theme.innerHTML = icon(dark ? 'Sun' : 'Moon')
  theme.setAttribute('aria-label', dark ? '切换到浅色主题' : '切换到深色主题')
})
const navToggle = document.querySelector('.nav-toggle')
function setNavigation(open) {
  document.body.classList.toggle('fold', open)
  navToggle.setAttribute('aria-expanded', String(open))
}
navToggle.addEventListener('click', () => setNavigation(!document.body.classList.contains('fold')))
document.querySelector('.veil').addEventListener('click', () => {
  setNavigation(false)
  navToggle.focus()
})
const config = byId('config')
const configToggle = byId('config-toggle')
configToggle.addEventListener('click', () => {
  config.hidden = !config.hidden
  configToggle.setAttribute('aria-expanded', String(!config.hidden))
  configToggle.lastElementChild.textContent = config.hidden ? '展开配置' : '收起配置'
})

const scenario = byId('scenario')
const conversation = byId('conversation')
const typedTurns = byId('typed-turns')
const composer = byId('composer')
const messageInput = byId('message-input')
const sendText = byId('send-text')
const textToggle = byId('text-toggle')
const callStart = byId('call-start')
const callEnd = byId('call-end')
const mute = byId('call-mute')
const interrupt = byId('call-interrupt')
const level = byId('demo-level')
const testMic = byId('preview-mic')
const micStatus = byId('preview-mic-status')
const inputWave = createInputWave(byId('wave').querySelector('svg'), byId('input-level'))
let previewSession
let liveInput
let sampleInput = exampleInput(() => Number(level.value) / 76)
const tool = byId('tool-call')
const secondTool = byId('second-tool')
const toolLogo = byId('tool-logo')
function showFallbackLogo() {
  toolLogo.hidden = true
  byId('tool-logo-fallback').hidden = false
}
toolLogo.addEventListener('error', showFallbackLogo)
if (toolLogo.complete && !toolLogo.naturalWidth) showFallbackLogo()
const weather = '杭州今天**多云，18–25 °C**。'
const weatherHtml = '<p>杭州今天<strong>多云，18–25 °C</strong>。</p>'
const firstTip = '早晚偏凉，带一件**薄外套**。'
const firstTipHtml = '<li>早晚偏凉，带一件<strong>薄外套</strong>。</li>'
const secondTip = '下午出门记得带水，户外活动更舒适。'
const replyFrames = [
  [weather, weatherHtml],
  [`${weather}\n\n1. ${firstTip}`, `${weatherHtml}<ol>${firstTipHtml}</ol>`],
  [`${weather}\n\n1. ${firstTip}\n2. ${secondTip}`, `${weatherHtml}<ol>${firstTipHtml}<li>${secondTip}</li></ol>`],
]
const airQuality = '空气质量优（AQI 48）。'
const failedReply = '天气工具调用失败，可以稍后重试。'
const weatherInput = { city: '杭州' }
const weatherOutput = { city: '杭州', weather: '多云', temperature: '18–25 °C' }
const toolElapsedMs = 300
const toolErrorOutput = {
  isError: true,
  content: [{ type: 'text', text: 'tool_execution_failed' }],
}
let replyMarkdown = ''
let timers = []
let phase = 'idle'
let callTimer
let microphoneMuted = false
let textEnabled = false
let pendingTurn
let replyTimer
let nextTurn = 1

function showReply([markdown, html], state = '') {
  replyMarkdown = markdown
  byId('reply').innerHTML = html
  byId('assistant').hidden = !markdown
  byId('reply-status').hidden = !state
  byId('reply-status').textContent = state
}
function showPayload(id, data, note) {
  const code = byId('tool-' + id)
  const message = byId('tool-' + id + '-note')
  const missing = data === undefined
  code.textContent = missing ? '' : typeof data === 'string' ? data : JSON.stringify(data, null, 2)
  code.parentElement.hidden = missing
  message.hidden = !missing
  message.textContent = note
}
function showTool(state, hasPayload = true) {
  const running = state === 'running'
  const duration = (toolElapsedMs / 1000).toFixed(1) + 's'
  const status = byId('tool-status')
  status.dataset.state = state
  status.textContent = running ? '执行中' : `${state === 'completed' ? '执行成功' : '执行失败'}（${duration}）`
  byId('tool-time').textContent = running ? '—' : toolElapsedMs + ' ms'
  const requestId = byId('tool-request')
  requestId.textContent = running ? '—' : 'req_demo_94a82f1'
  requestId.title = running ? '' : 'req_demo_94a82f1a1b2c3d4e5f6'
  requestId.parentElement.querySelector('[data-copy-id]').hidden = running
  showPayload('input', hasPayload ? weatherInput : undefined, '未收到工具输入。')
  const output = !hasPayload || running ? undefined : state === 'failed' ? toolErrorOutput : weatherOutput
  showPayload('output', output, running ? '等待工具返回…' : '未收到工具输出。')
}
function showMetricsState(state) {
  const turn = byId('turn')
  turn.dataset.metrics = state
  turn.querySelector('.reply-latencies').innerHTML = reviewPerformance.labels(turn)
}
function showScenario(state) {
  timers.forEach(clearTimeout)
  timers = []
  clearTimeout(replyTimer)
  pendingTurn = undefined
  typedTurns.replaceChildren()
  const empty = state === 'empty'
  const multiple = state === 'multiple'
  const running = state === 'stream' || state === 'tool-running'
  const turnNumber = multiple ? 2 : 1
  resetDemoEvents(empty)
  byId('turn').hidden = empty
  byId('empty').hidden = !empty
  byId('previous-turn').hidden = !multiple
  byId('turn').dataset.number = turnNumber
  byId('turn').setAttribute('aria-label', `第 ${turnNumber} 轮`)
  nextTurn = empty ? 1 : turnNumber + 1
  tool.open = false
  tool.hidden = empty || state === 'no-reply'
  secondTool.open = false
  secondTool.hidden = state !== 'complete'
  byId('assistant-group').hidden = empty || state === 'no-reply'
  showTool(state === 'failed' ? 'failed' : running ? 'running' : 'completed', state !== 'metadata-only')
  if (state === 'stream') {
    showReply(['', ''])
    showMetricsState('unavailable')
    timers.push(setTimeout(() => showTool('completed'), 1800))
    replyFrames.forEach((frame, index) => {
      timers.push(setTimeout(() => {
        const complete = index === replyFrames.length - 1
        showReply(frame, complete ? '' : '生成中')
        if (complete) showMetricsState('available')
      }, 2400 + index * 1200))
    })
  } else if (empty || state === 'no-reply' || state === 'tool-running') {
    showReply(['', ''])
    showMetricsState('unavailable')
  } else if (state === 'failed') {
    showReply([failedReply, `<p>${failedReply}</p>`])
    showMetricsState('failed')
  } else if (state === 'interrupted') {
    showReply(replyFrames[1], '已打断')
    showMetricsState('interrupted')
  } else {
    const [markdown, html] = replyFrames[2]
    showReply(state === 'complete'
      ? [markdown.replace(weather, weather + airQuality), html.replace('</p>', airQuality + '</p>')]
      : [markdown, html])
    showMetricsState('available')
  }
  conversation.scrollTop = 0
}

scenario.addEventListener('change', () => {
  showScenario(scenario.value)
  messageInput.value = ''
  microphoneMuted = false
  textEnabled = scenario.value === 'mixed'
  setCall(scenario.value === 'voice' || scenario.value === 'mixed' ? 'voice' : 'idle')
  byId('call-error').hidden = scenario.value !== 'mic-denied'
  if (scenario.value !== 'voice' && scenario.value !== 'mixed') {
    byId('transcript').scrollIntoView({ block: 'nearest' })
  }
})

function updateComposer() {
  const audio = phase === 'voice'
  const connecting = phase === 'connecting'
  const connected = audio && !microphoneMuted || phase === 'text'
  const label = byId('call-state')
  label.className = 'dot ' + (connecting ? 'wait' : connected ? '' : 'off')
  label.textContent = ({ idle: '未连接', connecting: '连接中', voice: microphoneMuted ? '麦克风已静音' : '通话中', text: '文字会话', ended: '已结束' })[phase]
  callStart.hidden = audio || connecting
  callStart.classList.toggle('primary', phase !== 'text')
  callEnd.hidden = phase === 'idle' || phase === 'ended'
  callEnd.dataset.voice = String(audio)
  callEnd.lastElementChild.textContent = connecting ? '取消连接' : phase === 'text' ? '结束对话' : '结束通话'
  mute.hidden = interrupt.hidden = !audio
  mute.setAttribute('aria-pressed', String(microphoneMuted))
  mute.setAttribute('aria-label', microphoneMuted ? '取消静音' : '静音')
  mute.title = mute.getAttribute('aria-label')
  mute.innerHTML = icon(microphoneMuted ? 'MicOff' : 'Mic')
  interrupt.disabled = !pendingTurn
  textToggle.setAttribute('aria-pressed', String(textEnabled))
  messageInput.disabled = !textEnabled
  messageInput.placeholder = textEnabled ? '输入消息…' : '开启文本输入后可以发送消息'
  sendText.hidden = !textEnabled
  sendText.disabled = !messageInput.value.trim() || connecting || Boolean(pendingTurn)
}

function setCall(state) {
  clearTimeout(callTimer)
  const wasVoice = phase === 'voice'
  phase = state
  byId('wave').hidden = state !== 'voice' && state !== 'text'
  if (state !== 'voice') microphoneMuted = false
  byId('level-control').hidden = state !== 'voice'
  byId('call-error').hidden = true
  updateComposer()
  if (state === 'voice' && !wasVoice) {
    sampleInput = exampleInput(() => Number(level.value) / 76)
    inputWave.start(() => microphoneMuted ? { ...silence, muted: true } : liveInput?.sample() ?? sampleInput())
  } else if (state !== 'voice') {
    inputWave.stop()
    closeMicPreview()
  }
}

function closeMicPreview() {
  previewSession?.close()
  previewSession = liveInput = undefined
  testMic.setAttribute('aria-pressed', 'false')
  testMic.lastElementChild.textContent = '体验本机麦克风'
  micStatus.textContent = ''
  byId('demo-gain').hidden = false
}

testMic.addEventListener('click', async () => {
  if (previewSession) {
    closeMicPreview()
    inputWave.reset()
    return
  }
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
    micStatus.textContent = '当前浏览器无法访问麦克风，可继续使用示例音量。'
    return
  }
  let session
  try {
    session = previewMicrophone()
    previewSession = session
    testMic.setAttribute('aria-pressed', 'true')
    testMic.lastElementChild.textContent = '取消麦克风预览'
    micStatus.textContent = '等待麦克风授权…'
    const input = await session.capture
    if (previewSession !== session || !input) return
    liveInput = input
    liveInput.mute(microphoneMuted)
    inputWave.reset()
    testMic.lastElementChild.textContent = '停止麦克风预览'
    micStatus.textContent = '使用本机麦克风'
    byId('demo-gain').hidden = true
    byId('wave').scrollIntoView({ block: 'nearest' })
  } catch {
    if (previewSession !== session) return
    closeMicPreview()
    micStatus.textContent = '无法访问麦克风，已切回示例音量。'
  }
})
window.addEventListener('pagehide', () => previewSession?.close())

callStart.addEventListener('click', () => {
  if (scenario.value === 'mic-denied') {
    byId('call-error').hidden = false
    return
  }
  setCall('connecting')
  callEnd.focus()
  resetDemoEvents(true)
  callTimer = setTimeout(() => {
    setCall('voice')
    recordDemoEvent('发送', 'session.update', { session: { model: 'cascade' } })
    recordDemoEvent('接收', 'session.created', { session: { id: 'rt_demo' } })
  }, 420)
})
callEnd.addEventListener('click', () => {
  finishTypedReply(true)
  setCall('ended')
  callStart.focus()
})
mute.addEventListener('click', () => {
  microphoneMuted = !microphoneMuted
  liveInput?.mute(microphoneMuted)
  updateComposer()
})
interrupt.addEventListener('click', () => finishTypedReply(true))
textToggle.addEventListener('click', () => {
  textEnabled = !textEnabled
  updateComposer()
  if (textEnabled) messageInput.focus({ preventScroll: true })
})
messageInput.addEventListener('input', updateComposer)
messageInput.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault()
    composer.requestSubmit()
  }
})

function finishTypedReply(interrupted) {
  if (!pendingTurn) return
  clearTimeout(replyTimer)
  const { article, response, assistant, performance } = pendingTurn
  pendingTurn = undefined
  article.dataset.metrics = interrupted ? 'interrupted' : 'available'
  response.textContent = interrupted ? '回复已打断。' : phase === 'voice' ? '收到了。你可以继续发送文字，也可以直接说话。' : '收到了。你可以继续输入下一条消息。'
  recordDemoEvent('接收', 'response.done', { response: { status: interrupted ? 'cancelled' : 'completed' } })
  assistant.setAttribute('aria-busy', 'false')
  performance.hidden = false
  performance.querySelector('.reply-latencies').innerHTML = reviewPerformance.labels(article)
  updateComposer()
  conversation.scrollTop = conversation.scrollHeight
}

composer.addEventListener('submit', event => {
  event.preventDefault()
  if (!textEnabled || sendText.disabled) return
  const text = messageInput.value.trim()
  if (phase !== 'voice' && phase !== 'text') resetDemoEvents(true)
  if (phase !== 'voice') setCall('text')
  recordDemoEvent('发送', 'conversation.item.create', { item: { role: 'user', content: [{ type: 'input_text', text }] } })
  byId('empty').hidden = true
  const article = document.createElement('article')
  article.dataset.number = nextTurn
  article.dataset.channel = phase === 'voice' ? '文字输入 · 语音通话' : '文字'
  article.setAttribute('aria-label', `第 ${nextTurn} 轮`)
  nextTurn += 1
  article.innerHTML = `
    <div class="utterance user">
      <span class="speaker-icon">${icon('UserRound')}</span>
      <div class="message"><small>我</small><p class="bubble typed-prompt"></p></div>
    </div>
    <div class="utterance assistant" aria-busy="true">
      <span class="speaker-icon">${icon('AudioLines')}</span>
      <div class="message"><small>助手</small><p class="bubble typed-response">正在回复…</p>
        <div class="message-actions">
          <button type="button" class="ghost review-icon" data-copy="typed" aria-label="复制助手回复" title="复制消息">${icon('Copy')}</button>
          <button type="button" class="ghost reply-performance" data-perf aria-label="查看本轮性能指标" hidden>${icon('Activity')}<span class="reply-latencies"></span></button>
        </div>
      </div>
    </div>`
  article.querySelector('.typed-prompt').textContent = text
  typedTurns.append(article)
  pendingTurn = {
    article,
    response: article.querySelector('.typed-response'),
    assistant: article.querySelector('.assistant'),
    performance: article.querySelector('[data-perf]'),
  }
  messageInput.value = ''
  updateComposer()
  conversation.scrollTop = conversation.scrollHeight
  replyTimer = setTimeout(() => finishTypedReply(false), 600)
})

const dialog = byId('metrics')
let returnFocus
function renderMetrics(article) {
  const number = article.dataset.number ?? 1
  odDialog(dialog, {
    title: `第 ${number} 轮 · 性能指标`,
    drawer: true,
    content: '<section class="waterfall"></section>',
  })
  dialog.querySelector('h2').id = 'metricsTitle'
  dialog.setAttribute('aria-labelledby', 'metricsTitle')
  dialog.classList.add('performance-drawer')
  const chart = dialog.querySelector('.waterfall')
  let full = false
  chart.innerHTML = reviewPerformance.waterfall(article)
  chart.addEventListener('click', event => {
    if (!event.target.closest('[data-waterfall-toggle]')) return
    full = !full
    chart.innerHTML = reviewPerformance.waterfall(article, full)
    chart.querySelector('[data-waterfall-toggle]').focus({ preventScroll: true })
  })
}
conversation.addEventListener('click', event => {
  const button = event.target.closest('[data-perf]')
  if (!button) return
  returnFocus = button
  renderMetrics(button.closest('article'))
})
dialog.addEventListener('click', event => {
  if (event.target.closest('[data-do="close"]') || event.target === dialog && event.clientX < dialog.getBoundingClientRect().left) dialog.close()
})
dialog.addEventListener('close', () => returnFocus?.focus({ preventScroll: true }))

const eventsDialog = byId('events-dialog')
const clearEventsDialog = byId('clear-events-dialog')
const eventButton = byId('show-events')
const demoEvents = []
const collapsedTypes = ['input_audio_buffer.append', 'response.audio.delta', 'response.output_audio.delta']

function recordDemoEvent(direction, type, payload, at = new Date().toTimeString().slice(0, 8) + '.000') {
  const entry = { at, direction, type, raw: JSON.stringify({ type, ...payload }) }
  demoEvents.push(entry)
  if (eventsDialog.open) {
    eventsDialog.querySelector('.event-log').append(eventRow(entry))
    updateEventToolbar()
  }
}

function resetDemoEvents(empty) {
  demoEvents.length = 0
  if (empty) return
  recordDemoEvent('发送', 'session.update', {
    session: { model: 'cascade', input_audio_format: 'pcm16', output_audio_format: 'pcm16', modalities: ['text', 'audio'] },
  }, '09:29:46.741')
  recordDemoEvent('接收', 'session.created', {
    event_id: 'event_demo_001',
    session: { id: 'rt_demo', state: 'open', model: 'cascade', modalities: ['text', 'audio'], voice: 'Vivian' },
  }, '09:29:47.317')
  recordDemoEvent('发送', 'input_audio_buffer.append', { audio: 'AAAAAAA=' }, '09:29:48.201')
  recordDemoEvent('接收', 'conversation.item.input_audio_transcription.completed', { transcript: byId('prompt').textContent }, '09:29:49.024')
  recordDemoEvent('接收', 'response.text.delta', { delta: '杭州今天多云。' }, '09:29:49.795')
  recordDemoEvent('接收', 'response.done', { response: { id: 'resp_demo_001', status: 'completed' } }, '09:29:50.338')
}

function eventRow({ at, direction, type, raw }) {
  const row = document.createElement('details')
  const summary = document.createElement('summary')
  const timestamp = document.createElement('time')
  const directionLabel = document.createElement('span')
  const payload = document.createElement('pre')
  timestamp.textContent = at
  directionLabel.className = 'event-direction'
  directionLabel.toggleAttribute('data-send', direction === '发送')
  directionLabel.textContent = direction
  payload.textContent = raw
  summary.append(timestamp, ' ', directionLabel, ' ', type)
  row.append(summary, payload)
  row.open = !collapsedTypes.includes(type)
  return row
}

function updateEventToolbar() {
  const empty = !demoEvents.length
  eventsDialog.querySelector('#event-count').textContent = demoEvents.length + ' 条事件'
  eventsDialog.querySelector('#clear-events').disabled = empty
  eventsDialog.querySelector('#export-events').disabled = empty
  eventsDialog.querySelector('.event-log').hidden = empty
  eventsDialog.querySelector('.event-empty').hidden = !empty
}

eventButton.addEventListener('click', () => {
  odDialog(eventsDialog, {
    title: 'Realtime 事件',
    content: `<div class="event-toolbar">
      <small id="event-count"></small>
      <div class="event-actions">
        <button type="button" id="clear-events" class="ghost danger">${icon('Trash2')}清空</button>
        <button type="button" id="export-events" class="primary">批量导出</button>
      </div>
    </div>
    <div class="event-log" aria-label="Realtime 事件记录" tabindex="0"></div>
    <p class="event-empty" role="status" hidden>暂无连接事件</p>`,
  })
  eventsDialog.querySelector('h2').id = 'eventsTitle'
  eventsDialog.querySelector('.event-log').append(...demoEvents.map(eventRow))
  updateEventToolbar()
})
eventsDialog.addEventListener('click', event => {
  if (event.target.closest('[data-do="close"]')) eventsDialog.close()
  else if (event.target.closest('#clear-events') && demoEvents.length) {
    odDialog(clearEventsDialog, {
      title: '清空 Realtime 事件？',
      content: '<p>清空当前记录的全部 Realtime 事件。对话和通话状态会保留，后续事件会继续记录。</p>',
      submit: '确认清空',
      danger: true,
    })
    clearEventsDialog.querySelector('h2').id = 'clearEventsTitle'
  } else if (event.target.closest('#export-events') && demoEvents.length) {
    const file = new Blob([JSON.stringify(demoEvents, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(file)
    const link = document.createElement('a')
    const stamp = new Date().toISOString().slice(0, 19).replaceAll(':', '-')
    link.href = url
    link.download = `realtime-events-${stamp}Z.json`
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
})
eventsDialog.addEventListener('close', () => eventButton.focus({ preventScroll: true }))
clearEventsDialog.addEventListener('click', event => {
  if (event.target.closest('[data-do="close"]')) clearEventsDialog.close()
})
clearEventsDialog.addEventListener('submit', event => {
  event.preventDefault()
  demoEvents.length = 0
  eventsDialog.querySelector('.event-log').replaceChildren()
  updateEventToolbar()
  clearEventsDialog.close()
})
clearEventsDialog.addEventListener('close', () => {
  eventsDialog.querySelector(demoEvents.length ? '#clear-events' : '[data-do="close"]').focus({ preventScroll: true })
})

const notice = byId('notice')
let noticeTimer
const copyTimers = new WeakMap()
conversation.addEventListener('click', async event => {
    const button = event.target.closest('[data-copy]')
    if (!button) return
    const source = button.dataset.copy
    const contents = source === 'id' ? button.dataset.copyId : source === 'reply' ? replyMarkdown
      : source === 'typed' ? button.closest('article').querySelector('.typed-response').textContent
      : byId(source).textContent
    try {
      await navigator.clipboard.writeText(contents)
      button.dataset.copied = 'true'
      button.innerHTML = icon('Check')
      clearTimeout(copyTimers.get(button))
      copyTimers.set(button, setTimeout(() => {
        button.dataset.copied = 'false'
        button.innerHTML = icon('Copy')
      }, 1800))
      notice.textContent = '已复制'
    } catch {
      if(source === 'id') button.parentElement.querySelector('code').textContent = contents
      notice.textContent = source === 'id' ? '请手动复制' : '复制失败，请重试'
    }
    clearTimeout(noticeTimer)
    noticeTimer = setTimeout(() => { notice.textContent = '' }, 1800)
})

const previousTurn = byId('previous-turn')
previousTurn.querySelector('.reply-latencies').innerHTML = reviewPerformance.labels(previousTurn)
showScenario(scenario.value)
updateComposer()
