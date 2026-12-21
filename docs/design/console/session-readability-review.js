const byId = id => document.getElementById(id)
const all = selector => [...document.querySelectorAll(selector)]
const params = new URLSearchParams(location.search)
const scenes = {
  playground: ['个人', 'Playground'],
  dashboard: ['个人', '仪表盘'],
  monitor: ['应用', '监测'],
  logs: ['应用', '日志'],
  keys: ['应用', 'API 密钥'],
  settings: ['系统管理', '系统设置'],
}
const candidate = params.get('view')
const admin = params.get('role') !== 'user'
const view = Object.hasOwn(scenes, candidate) && (admin || !['settings','keys'].includes(candidate)) ? candidate : 'dashboard'
const empty = params.get('state') === 'empty'
let monitorState = params.get('state')
const zones = {
  plusEight: ['Etc/GMT-8', 'UTC+08:00'],
  utc: ['UTC', 'UTC±00:00'],
  minusEight: ['Etc/GMT+8', 'UTC−08:00'],
  pacific: ['America/Los_Angeles', 'America/Los_Angeles'],
}
const sampleNow = new Date('2026-12-21T04:56:07Z')
const records = [
  { id:'ses_demo93c8c…a02fb7', user:'lin', source:'browser', start:'2026-12-21T04:38:57Z', end:'2026-12-21T04:40:19Z', duration:'00:01:22', status:'completed' },
  { id:'ses_demo826d9…fa0fc5', user:'rui', source:'browser', start:'2026-12-21T04:38:23Z', end:'2026-12-21T04:38:53Z', duration:'00:00:30', status:'completed' },
  { id:'ses_demo827e9…cb2c61', user:null, key:'集成测试', source:'sdk', start:'2026-12-21T03:22:23Z', end:'2026-12-21T03:23:18Z', duration:'00:00:55', status:'completed' },
  { id:'ses_demo9aae9…a08a78', user:'lin', source:'browser', start:'2026-12-21T02:29:48Z', end:'2026-12-21T02:33:08Z', duration:'00:03:20', status:'completed' },
  { id:'ses_demo9c3e6…2630ca', user:null, key:'集成测试', source:'sdk', start:'2026-12-21T01:42:10Z', end:'2026-12-21T01:42:14Z', duration:'00:00:04', status:'failed' },
  { id:'ses_demo48e89…ce2b18', user:'lin', source:'browser', start:'2026-12-21T01:38:23Z', end:'2026-12-21T01:40:18Z', duration:'00:01:55', status:'completed' },
  { id:'ses_demo1a4c0…db5e7a', user:'lin', source:'browser', start:'2026-12-21T01:30:10Z', end:'2026-12-21T01:37:16Z', duration:'00:07:06', status:'completed' },
  { id:'ses_demo18b87…e3e9a1', user:'lin', source:'browser', start:'2026-12-21T01:27:59Z', end:'2026-12-21T01:29:01Z', duration:'00:01:02', status:'completed' },
  { id:'ses_demo8ce30…dde72c', user:null, key:'集成测试', source:'sdk', start:'2026-12-21T01:18:23Z', end:'2026-12-21T01:25:53Z', duration:'00:07:30', status:'completed' },
  { id:'ses_demo4af67…e91f56', user:'lin', source:'browser', start:'2026-12-21T01:11:20Z', end:'2026-12-21T01:14:26Z', duration:'00:03:06', status:'completed' },
  { id:'ses_demo3583b…003a90', user:'lin', source:'browser', start:'2026-12-21T00:57:41Z', end:'2026-12-21T00:58:41Z', duration:'00:01:00', status:'completed' },
  { id:'ses_demobcf0a…59410b', user:'lin', source:'browser', start:'2026-12-21T00:19:49Z', end:'2026-12-21T00:22:29Z', duration:'00:02:40', status:'completed' },
]
let theme = 'light'
let zone = 'plusEight'
try {
  if (sessionStorage.getItem('review-theme') === 'dark') theme = 'dark'
  const saved = sessionStorage.getItem('review-zone')
  if (Object.hasOwn(zones, saved)) zone = saved
} catch { /* The preview can also be opened from disk. */ }
if (['dark', 'light'].includes(params.get('theme'))) theme = params.get('theme')
let page = 1
let focusReturn
let realtimeRows

function icon(name) {
  return icons[name]
}
function paintIcons(root = document) {
  root.querySelectorAll('[data-icon]').forEach(element => {
    element.innerHTML = icon(element.dataset.icon)
    if (!element.hasAttribute('aria-label')) element.setAttribute('aria-hidden', 'true')
  })
}
function showTheme() {
  document.documentElement.dataset.theme = theme
  byId('theme').innerHTML = icon(theme === 'light' ? 'Moon' : 'Sun')
  byId('theme').setAttribute('aria-label', theme === 'light' ? '切换到深色主题' : '切换到浅色主题')
}
function format(value, parts = 'full') {
  const date = new Date(value)
  const fields = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
    timeZone: zones[zone][0], year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23',
  }).formatToParts(date).map(({ type, value }) => [type, value]))
  const dateLabel = fields.year + '-' + fields.month + '-' + fields.day
  const time = fields.hour + ':' + fields.minute + ':' + fields.second
  if (parts === 'day') return dateLabel
  if (parts === 'shortDay') return dateLabel.slice(5)
  if (parts === 'time') return time
  if (parts === 'hour') return fields.hour + ':00'
  if (parts === 'millis') return time + '.' + String(date.getUTCMilliseconds()).padStart(3, '0')
  return dateLabel + ' ' + time
}
const time = stamp => stamp ? '<time datetime="' + stamp + '">' + format(stamp) + '</time>' : '—'

all('[data-scene]').forEach(element => { element.hidden = element.dataset.scene !== view })
const appView = ['logs','monitor','keys'].includes(view)
byId('review-app-header').hidden = !appView
all('[data-app-tab]').forEach(element => {
  if (element.dataset.appTab !== view) return
  element.classList.add('on')
  element.setAttribute('aria-current', 'page')
  requestAnimationFrame(()=>element.scrollIntoView({block:'nearest',inline:'nearest'}))
})
all('[data-view]').forEach(element => {
  if (element.dataset.view !== (appView ? 'logs' : view)) return
  element.classList.add('on')
  element.setAttribute('aria-current', 'page')
})
byId('group').textContent = scenes[view][0]
byId('crumb').textContent = scenes[view][1]
byId('settings-wave').innerHTML = wave
if (!admin) {
  all('[data-admin]').forEach(element => { element.hidden = true })
  byId('review-account').textContent = 'rui'
  byId('review-role').textContent = '普通用户'
  all('a[href^="?view="]').filter(link => link.id !== 'role-preview').forEach(link => { link.href += '&role=user' })
  const search = document.querySelector('[data-search="logs"]')
  search.placeholder = '搜索会话 ID'
  search.setAttribute('aria-label', search.placeholder)
  byId('role-preview').href = '?view=dashboard'
  byId('role-preview').textContent = '管理员预览'
}
paintIcons()
showTheme()
function toggleNavigation() {
  const open = document.body.classList.toggle('fold')
  byId('navigation').setAttribute('aria-expanded', String(open))
}
byId('navigation').addEventListener('click', toggleNavigation)
document.querySelector('.veil').addEventListener('click', () => {
  toggleNavigation()
  byId('navigation').focus()
})
byId('theme').addEventListener('click', () => {
  theme = theme === 'light' ? 'dark' : 'light'
  try { sessionStorage.setItem('review-theme', theme) } catch {}
  showTheme()
})
const configToggle = byId('config-toggle')
const configuration = byId('config')
configuration.hidden = matchMedia('(max-width: 700px)').matches
function paintConfigToggle() {
  configToggle.setAttribute('aria-expanded', String(!configuration.hidden))
  configToggle.lastElementChild.textContent = configuration.hidden ? '展开配置' : '收起配置'
}
configToggle.addEventListener('click', () => {
  configuration.hidden = !configuration.hidden
  paintConfigToggle()
})
paintConfigToggle()

function setupTool() {
  const state = params.get('tool')
  const running = state === 'running'
  const failed = state === 'failed'
  byId('weather-tool').open = ['expanded', 'running', 'failed'].includes(state)
  byId('tool-status').dataset.state = running ? 'running' : failed ? 'failed' : 'completed'
  byId('tool-status').textContent = running ? '执行中' : failed ? '执行失败（0.593s）' : '执行成功（0.593s）'
  byId('tool-elapsed').textContent = running ? '—' : '593 ms'
  byId('tool-input').textContent = JSON.stringify({ city: '南京' })
  byId('tool-output').textContent = JSON.stringify(failed
    ? { isError: true, content: [{ type:'text', text:'工具等待超时，请稍后重试。' }] }
    : { content: [{ type:'text', text:'查询成功。南京当前 5°C，晴，湿度 55%，西南风 3–4 级，空气质量指数 90。未来五天最高气温 3–7°C，部分时段有雨。' }],
        metadata: { provider:'juhe', city_code:'demo_nanjing', observed_at:'2026-12-21T04:38:57Z' } }, null, 2)
  byId('tool-output-preview').hidden = running
  byId('tool-pending').hidden = !running
  byId('weather-reply').hidden = running
  byId('answer-copy').innerHTML = failed
    ? '<p>天气查询暂未返回，请稍后重试。</p>'
    : '<p>南京今天<strong>晴，5°C</strong>。</p><ul><li>湿度 55%，西南风 3–4 级。</li><li>空气质量指数 90。</li></ul><p>早晚偏冷，出门可带一件厚外套。</p>'
}
setupTool()

const sampleEvents = [
  ['2026-12-21T04:38:57.679Z', '发送', 'input_audio_buffer.append', { type:'input_audio_buffer.append', audio:'[演示音频载荷]' }],
  ['2026-12-21T04:38:57.680Z', '接收', 'response.listen', { type:'response.listen', event_id:'event_demo_8ee4a4c2', session_id:'duplex-demo-82411c0d0a4b4a1e9a06742492382c4b', epoch:3,
    response:{ object:'realtime.response', status:'listening', metadata:{ type:'response.listen', reason:'silence_or_noise' } }, server_event_seq:3402 }],
  ['2026-12-21T04:38:57.681Z', '发送', 'input_audio_buffer.append', { type:'input_audio_buffer.append', audio:'[演示音频载荷]' }],
  ['2026-12-21T04:38:57.692Z', '接收', 'conversation.item.input_audio_transcription.completed', { type:'conversation.item.input_audio_transcription.completed', transcript:'查一下南京今天的天气。' }],
  ['2026-12-21T04:38:57.756Z', '接收', 'response.function_call_arguments.done', { type:'response.function_call_arguments.done', name:'juhe__get_weather', arguments:'{"city":"南京"}' }],
  ['2026-12-21T04:38:58.349Z', '接收', 'response.done', { type:'response.done', response:{ id:'resp_demo_01', status:'completed' } }],
]
realtimeRows = empty ? [] : sampleEvents.slice()
const eventsDialog = byId('events-dialog')
const clearDialog = byId('clear-dialog')
const sessionDialog = byId('session-dialog')
const usersDialog = byId('users-dialog')

function renderEvents() {
  const list = eventsDialog.querySelector('.event-body')
  list.replaceChildren()
  eventsDialog.querySelector('[data-event-count]').textContent = realtimeRows.length + ' 条事件'
  eventsDialog.querySelector('.event-empty').hidden = realtimeRows.length > 0
  list.hidden = !realtimeRows.length
  eventsDialog.querySelector('[data-export]').disabled = !realtimeRows.length
  eventsDialog.querySelector('[data-clear]').disabled = !realtimeRows.length
  realtimeRows.forEach(([stamp, direction, type, payload], index) => {
    const details = document.createElement('details')
    details.className = 'event-row'
    details.open = index === 1
    details.innerHTML = '<summary><i class="disclosure" data-icon="ChevronRight"></i><time></time><span class="event-direction"></span><code class="event-type"></code></summary><pre tabindex="0"></pre>'
    details.querySelector('time').dateTime = stamp
    details.querySelector('time').textContent = format(stamp, 'millis')
    const label = details.querySelector('.event-direction')
    label.classList.add(direction === '发送' ? 'event-send' : 'event-receive')
    label.textContent = direction
    details.querySelector('code').textContent = type
    details.querySelector('pre').textContent = JSON.stringify(payload)
    list.append(details)
  })
  paintIcons(list)
}
function openEvents() {
  odDialog(eventsDialog, {
    title:'Realtime 事件',
    content:`<div class="between event-toolbar"><div><small data-event-count></small> <small>· ${zones[zone][1]}</small></div><div class="row"><button type="button" class="ghost danger" data-clear><i data-icon="Trash2"></i>清空</button><button type="button" class="primary" data-export>批量导出</button></div></div>
      <div class="event-body" role="region" aria-label="Realtime 事件记录" tabindex="0"></div><p class="empty-records event-empty" hidden>暂无 Realtime 事件</p>`,
  })
  paintIcons(eventsDialog)
  renderEvents()
  eventsDialog.querySelector('[data-clear]').addEventListener('click', () => {
    odDialog(clearDialog, { title:'清空 Realtime 事件？', content:'<p>清空当前记录的全部 Realtime 事件。对话和通话状态会保留，后续事件会继续记录。</p>', submit:'确认清空', danger:true })
  })
  eventsDialog.querySelector('[data-export]').addEventListener('click', () => {
    const data = realtimeRows.map(([at, direction, type, raw]) => ({ at:format(at,'millis'), direction, type, raw:JSON.stringify(raw) }))
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type:'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = 'realtime-demo.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  })
}
byId('events-open').addEventListener('click', openEvents)
for (const dialog of [eventsDialog, clearDialog, sessionDialog, usersDialog]) {
  dialog.addEventListener('click', event => {
    if (event.target.closest('[data-do=close]') || event.target === dialog) dialog.close()
  })
}
clearDialog.addEventListener('submit', event => {
  event.preventDefault()
  realtimeRows = []
  renderEvents()
  clearDialog.close()
  eventsDialog.querySelector('[data-do=close]').focus()
})
eventsDialog.addEventListener('close', () => byId('events-open').focus())
sessionDialog.addEventListener('close', () => focusReturn?.focus())
usersDialog.addEventListener('close', () => focusReturn?.focus())
all('[data-user-help]').forEach(button => button.addEventListener('click', () => {
  focusReturn = button
  odDialog(usersDialog, { title:'活跃用户数', content:'<p>在所选时间和应用范围内至少发起一次会话的已登录 Console 用户数，同一用户只计一次。无法识别实际用户的 SDK 会话不计入。</p>' })
}))
if (view === 'playground' && params.get('events') === 'open') openEvents()

const hourDuration = 3600000
const dashboardHours = [4, 3, 2, 1, 0].map(offset => sampleNow.getTime() - offset * hourDuration)
const monitorPeriods = {
  1: { duration:'30', sessions:'12', open:'0', closed:'12', turns:'40', users:'2', tokens:'32.3 K', input:'29.2 K', output:'3.1 K', ttfa:'449', success:'92' },
  7: { duration:'214', sessions:'96', open:'0', closed:'96', turns:'348', users:'2', tokens:'269 K', input:'244 K', output:'25 K', ttfa:'428', success:'96' },
  30: { duration:'961', sessions:'428', open:'0', closed:'428', turns:'1,629', users:'2', tokens:'1.2 M', input:'1.1 M', output:'121 K', ttfa:'441', success:'97' },
}

function renderTrendPair(region, hours, sessions, turns, totalSessions = false) {
  region.replaceChildren()
  const last = hours.length - 1
  const chartEnd = 419
  const chartStart = 43
  const chartWidth = chartEnd - chartStart
  const x = index => chartStart + index * chartWidth / last
  let selected = null
  let pinned = false
  const charts = []
  const status = document.createElement('span')
  status.className = 'chart-sr'
  status.setAttribute('role', 'status')
  function show(index, fixed = false, announce = false) {
    selected = index
    pinned = fixed
    for (const chart of charts) {
      chart.tip.hidden = index === null
      chart.cursor.toggleAttribute('hidden', index === null)
      chart.marker.toggleAttribute('hidden', index === null)
      chart.dataRows.forEach(row => row.removeAttribute('aria-current'))
      if (index === null) continue
      chart.dataRows[index].setAttribute('aria-current', 'true')
      chart.cursor.setAttribute('x1', x(index))
      chart.cursor.setAttribute('x2', x(index))
      chart.marker.setAttribute('cx', x(index))
      chart.marker.setAttribute('cy', chart.y(chart.points[index]))
      chart.tip.querySelector('time').textContent = format(hours[index], 'shortDay') + ' ' + format(hours[index], 'hour')
      chart.tip.querySelector('time').dateTime = new Date(hours[index]).toISOString()
      chart.tip.querySelector('strong').textContent = chart.points[index]
      chart.tip.querySelector('small').hidden = !pinned
      chart.tip.dataset.side = index / last > 0.55 ? 'start' : 'end'
    }
    status.textContent = index === null ? '' : announce
      ? format(hours[index], 'hour') + '，会话 ' + sessions[index] + '，对话 ' + turns[index] + ' 轮' + (fixed ? '，已固定' : '')
      : status.textContent
  }
  function chart(title, note, label, points, series) {
    const max = Math.max(2, Math.ceil(Math.max(...points) / 2) * 2)
    const y = value => 126 - value * 106 / max
    const grid = [0, max / 2, max].map(value =>
      '<line class="gridline" x1="43" x2="419" y1="' + y(value) + '" y2="' + y(value) + '"/><text x="36" y="' + (y(value) + 4) + '" text-anchor="end">' + value + '</text>').join('')
    const tickIndices = [...new Set(Array.from({length:5}, (_, index) => Math.round(index * last / 4)))]
    const ticks = tickIndices.map(index => '<text x="' + x(index) + '" y="151" text-anchor="' + (index === 0 ? 'start' : index === last ? 'end' : 'middle') + '">'
      + format(hours[index], last >= 24 ? 'shortDay' : 'hour') + '</text>').join('')
    const instructions = region.id + '-' + series + '-instructions'
    const panel = document.createElement('section')
    panel.className = 'panel trend'
    const dots = points.length <= 24 ? points.map((value, index) => '<circle class="trend-point ' + series + '" cx="' + x(index) + '" cy="' + y(value) + '" r="2.7"/>').join('') : ''
    panel.innerHTML = '<div class="between"><h3>' + title + '</h3><small>' + note + '</small></div>'
      + '<div class="trend-plot"><svg tabindex="0" role="img" aria-label="' + title + '图表" aria-describedby="' + instructions + '" viewBox="0 0 432 160">'
      + grid + '<line class="trend-cursor" hidden y1="16" y2="128"/>'
      + '<polyline class="series ' + series + '" points="' + points.map((value, index) => x(index) + ',' + y(value)).join(' ') + '"/>'
      + dots + '<circle class="trend-point trend-marker ' + series + '" hidden r="5"/>' + ticks + '</svg>'
      + '<div class="chart-tip" hidden aria-hidden="true"><time></time><div>' + label + ' <strong></strong></div><small hidden>已固定 · 再点取消</small></div></div>'
      + '<p id="' + instructions + '" class="chart-sr">使用左右方向键选择小时，回车固定，Esc 清除。</p>'
      + '<details class="trend-data"><summary>查看数据</summary><div class="trend-data-scroll">'
      + '<table><thead><tr><th scope="col">小时</th><th scope="col">' + label + '</th></tr></thead><tbody>'
      + hours.map((stamp,index) => '<tr><td>' + format(stamp,'shortDay') + ' ' + format(stamp,'hour') + '</td><td>' + points[index] + '</td></tr>').join('')
      + '</tbody></table></div></details>'
    const plot = panel.querySelector('svg')
    function pointAt(event) {
      const rect = plot.getBoundingClientRect()
      const position = (event.clientX - rect.left) * 432 / rect.width
      return Math.max(0, Math.min(last, Math.round((position - chartStart) * last / chartWidth)))
    }
    plot.addEventListener('pointermove', event => {
      if (!pinned && event.pointerType === 'mouse') show(pointAt(event))
    })
    plot.addEventListener('pointerleave', () => {
      if (!pinned) show(null)
    })
    plot.addEventListener('click', event => {
      const index = pointAt(event)
      show(pinned && index === selected ? null : index, !pinned || index !== selected, true)
    })
    plot.addEventListener('focus', () => {
      if (selected === null) show(last, false, true)
    })
    plot.addEventListener('blur', () => {
      if (!pinned) show(null)
    })
    plot.addEventListener('keydown', event => {
      const index = selected ?? last
      const targets = {ArrowLeft:index - 1, ArrowRight:index + 1, Home:0, End:last}
      if (Object.hasOwn(targets,event.key)) show(Math.max(0, Math.min(last, targets[event.key])), pinned, true)
      else if (event.key === 'Enter' || event.key === ' ') show(pinned ? null : index, !pinned, true)
      else if (event.key === 'Escape') show(null)
      else return
      event.preventDefault()
    })
    charts.push({ tip:panel.querySelector('.chart-tip'), cursor:panel.querySelector('.trend-cursor'),
      marker:panel.querySelector('.trend-marker'), dataRows:[...panel.querySelectorAll('tbody tr')], y, points })
    region.append(panel)
  }
  chart('每小时会话数', '按连接开始小时', totalSessions ? '发起会话' : '已完成', sessions, 'completed')
  chart('每小时对话轮数', '按输入归属小时', '对话轮数', turns, 'turns')
  region.append(status)
  if (params.get('chart') === 'pinned') show(last - 1, true)
}

function renderMonitor() {
  const notice = byId('monitor-state')
  const messages = { loading:'正在读取应用监测数据…', empty:'所选时间范围没有会话记录。', error:'无法读取应用监测数据。', forbidden:'当前账号无权查看该应用。' }
  const message = messages[monitorState]
  notice.hidden = !message
  byId('monitor-message').textContent = message ?? ''
  byId('monitor-retry').hidden = monitorState !== 'error'
  byId('monitor-data').hidden = Boolean(message)
  if (message || view !== 'monitor') return
  const period = Number(byId('monitor-period').value)
  const stats = monitorPeriods[period]
  all('[data-monitor]').forEach(node => { node.textContent = stats[node.dataset.monitor] })
  const end = Math.floor(sampleNow.getTime() / hourDuration) * hourDuration
  const hours = [...dashboardHours]
  if (period > 1) {
    const start = end - ((period - 1) * 24 + 12) * hourDuration
    hours.splice(0, hours.length, ...Array.from({length:(end - start) / hourDuration + 1}, (_, i) => start + i * hourDuration))
  }
  const beforeToday = hours.length - 5
  const sessions = hours.map((_, i) => i < beforeToday ? [0, 1, 2, 0, 0, 3, 1, 0, 2, 0, 1][i % 11] : [2, 6, 1, 1, 2][i - beforeToday])
  const turns = hours.map((_, i) => i < beforeToday ? sessions[i] * (2 + i % 5) : [4, 12, 2, 8, 14][i - beforeToday])
  renderTrendPair(byId('app-trends'), hours, sessions, turns, true)
}
byId('monitor-period').addEventListener('change', () => {
  if (monitorState !== 'forbidden') monitorState = null
  renderMonitor()
})
function reloadMonitor() {
  if (monitorState === 'forbidden') return
  monitorState = 'loading'
  renderMonitor()
  window.setTimeout(() => {
    monitorState = null
    renderMonitor()
  }, 270)
}
byId('monitor-refresh').addEventListener('click', reloadMonitor)
byId('monitor-retry').addEventListener('click', reloadMonitor)

function badge(record, dashboard) {
  if (record.status === 'failed') return '<span class="dot bad">失败</span>'
  if (record.status === 'active') return '<span class="dot">进行中</span>'
  return dashboard ? '<span class="dot blue">已完成</span>' : '<span class="dot off">已结束</span>'
}
function detailsButton(record) {
  return '<button type="button" class="text" data-detail="' + records.indexOf(record) + '">' + icon('ChevronRight') + '详情</button>'
}
function username(record) {
  return (admin || record.user === 'rui') && record.user || '—'
}
function renderRecords(context) {
  const region = document.querySelector('[data-records="' + context + '"]')
  const dashboard = context === 'dashboard'
  const search = document.querySelector('[data-search="' + context + '"]').value.trim().toLowerCase()
  const filterStatus = byId('filter-status').value
  const filterSource = byId('filter-source').value
  const visible = empty ? [] : records.filter(record => {
    if (dashboard && format(record.start, 'day') !== format(sampleNow, 'day')) return false
    if (!dashboard && (filterStatus && filterStatus !== record.status || filterSource && filterSource !== record.source)) return false
    return !search || [record.id, dashboard ? 'API 级联应用' : admin ? record.key : undefined]
      .some(value => value?.toLowerCase().includes(search))
  })
  if (!visible.length) {
    region.innerHTML = '<p class="empty-records" role="status">' + (search || filterStatus || filterSource ? '没有匹配的会话' : '暂无会话记录') + '</p>'
    return
  }
  const pages = Math.ceil(visible.length / 5)
  page = Math.min(page, pages)
  const pageRows = visible.slice((page - 1) * 5, page * 5)
  const headers = dashboard ? ['会话 ID', '应用', '用户', '状态', '开始时间', '结束时间', '操作']
    : ['会话 ID', '用户', '状态', '时长', '开始时间', '操作']
  const body = pageRows.map(record => {
    const columns = ['<code>' + record.id + '</code>']
    if (dashboard) columns.push('API 级联应用')
    columns.push(username(record), badge(record, dashboard))
    if (!dashboard) columns.push(record.duration)
    columns.push(time(record.start))
    if (dashboard) columns.push(time(record.end))
    columns.push(detailsButton(record))
    return '<tr>' + columns.map(cell => '<td>' + cell + '</td>').join('') + '</tr>'
  }).join('')
  const cards = pageRows.map(record => '<article class="record-card"><div class="between"><code>' + record.id + '</code>' + badge(record, dashboard) + '</div><dl class="record-facts">'
    + (dashboard ? '<div><dt>应用</dt><dd>API 级联应用</dd></div>' : '')
    + '<div><dt>用户</dt><dd>' + username(record) + '</dd></div>'
    + (dashboard ? '' : '<div><dt>时长</dt><dd>' + record.duration + '</dd></div>')
    + '<div><dt>开始时间</dt><dd>' + time(record.start) + '</dd></div>'
    + (dashboard ? '<div><dt>结束时间</dt><dd>' + time(record.end) + '</dd></div>' : '')
    + '</dl><div class="between"><span></span>' + detailsButton(record) + '</div></article>').join('')
  region.innerHTML = '<div class="wide"><table class="records"><thead><tr>' + headers.map(label => '<th scope="col">' + label + '</th>').join('') + '</tr></thead><tbody>' + body + '</tbody></table></div><div class="narrow">' + cards + '</div>'
    + '<div class="between record-end"><small>共 ' + visible.length + ' 条</small>' + (pages > 1
    ? '<div class="row"><button class="ghost icon-button" data-page="-1" aria-label="上一页"' + (page === 1 ? ' disabled' : '') + '>' + icon('ChevronLeft') + '</button><small>' + page + ' / ' + pages + '</small><button class="ghost icon-button" data-page="1" aria-label="下一页"' + (page === pages ? ' disabled' : '') + '>' + icon('ChevronRight') + '</button></div>' : '') + '</div>'
}
function openSession(record, trigger) {
  focusReturn = trigger
  const fields = [['用户', username(record)], ['接入方式', record.source === 'browser' ? '浏览器' : 'SDK'],
    ...(view === 'logs' && admin && record.key ? [['密钥名称', record.key]] : []),
    ['开始时间', time(record.start)], ['结束时间', time(record.end)], ['时长', record.duration]]
  odDialog(sessionDialog, { title:'会话详情', drawer:true, content:'<div class="between"><code>' + record.id + '</code>' + badge(record, view === 'dashboard')
    + '</div><small>时间使用 ' + zones[zone][1] + '</small><dl class="detail-facts">'
    + fields.map(([label, value]) => '<dt>' + label + '</dt><dd>' + value + '</dd>').join('') + '</dl>' })
}
function renderDashboardSummary() {
  const stats = { sessions:'12', turns:'40', tokens:'32.3 K', input:'29.2 K', output:'3.1 K', duration:'30', ttfa:'449', success:'92', users:'8' }
  all('[data-stat]').forEach(node => { node.textContent = empty ? (['tokens', 'input', 'output', 'ttfa', 'success'].includes(node.dataset.stat) ? '—' : '0') : stats[node.dataset.stat] })
  const pie = byId('usage-pie')
  pie.dataset.mix = empty ? '0' : '75'
  pie.setAttribute('aria-label', empty ? '暂无用量数据' : '浏览器 9 次，占 75%；SDK 3 次，占 25%')
  byId('pie-legend').hidden = empty
  byId('pie-empty').hidden = !empty
  byId('pie-legend').innerHTML = '<li><button class="ghost pie-key dot" data-source="browser" aria-pressed="false">浏览器 <span>75%</span></button></li><li><button class="ghost pie-key dot blue" data-source="sdk" aria-pressed="false">SDK <span>25%</span></button></li>'
  if (empty) return
  const buttons = all('.pie-key')
  let pinned = null
  function show(source) {
    pie.dataset.selected = source ?? ''
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.source === pinned)))
  }
  const toggle = source => {
    pinned = pinned === source ? null : source
    show(pinned)
  }
  for (const button of buttons) {
    const source = button.dataset.source
    button.addEventListener('pointerenter', () => show(source))
    button.addEventListener('pointerleave', () => show(pinned))
    button.addEventListener('focus', () => show(source))
    button.addEventListener('blur', () => show(pinned))
    button.addEventListener('click', () => toggle(source))
  }
  pie.addEventListener('click', event => {
    const bounds = pie.getBoundingClientRect()
    const angle = Math.atan2(event.clientX - bounds.left - bounds.width / 2, -event.clientY + bounds.top + bounds.height / 2)
    toggle(angle < 0 && angle >= -Math.PI / 2 ? 'sdk' : 'browser')
  })
}
function renderTimes() {
  all('[data-zone]').forEach(node => { node.textContent = zones[zone][1] })
  all('[data-refresh-time]').forEach(node => {
    node.dateTime = sampleNow.toISOString()
    node.textContent = format(sampleNow, 'time')
  })
  if (view === 'dashboard') {
    if (empty) byId('dashboard-trends').replaceChildren()
    else renderTrendPair(byId('dashboard-trends'), dashboardHours, [2, 6, 1, 1, 2], [4, 12, 2, 8, 14])
  }
  if (view === 'monitor') renderMonitor()
  if (['logs', 'dashboard'].includes(view)) renderRecords(view)
}
all('[data-search]').forEach(input => input.addEventListener('input', () => {
  page = 1
  renderRecords(view)
}))
for (const id of ['filter-status', 'filter-source']) {
  byId(id).addEventListener('change', () => { page = 1; renderRecords('logs') })
}
all('[data-records]').forEach(region => {
  region.addEventListener('click', event => {
    const detail = event.target.closest('[data-detail]')
    const paging = event.target.closest('[data-page]')
    if (detail) openSession(records[Number(detail.dataset.detail)], detail)
    if (paging) {
      page += Number(paging.dataset.page)
      renderRecords(view)
      region.querySelector('[data-page]:not(:disabled)')?.focus({ preventScroll:true })
    }
  })
})
all('[data-refresh]').forEach(button => button.addEventListener('click', () => {
  renderTimes()
  button.disabled = true
  setTimeout(() => { button.disabled = false }, 250)
}))
const zoneInput = byId('zone')
const save = byId('save-settings')
const status = byId('settings-status')
zoneInput.value = zone
zoneInput.addEventListener('change', () => {
  status.hidden = true
  save.disabled = zoneInput.value === zone
})
byId('site-settings').addEventListener('submit', event => {
  event.preventDefault()
  zone = zoneInput.value
  try { sessionStorage.setItem('review-zone', zone) } catch {}
  renderTimes()
  save.disabled = true
  status.textContent = '系统设置已保存'
  status.hidden = false
})
renderDashboardSummary()
renderTimes()
