const $ = selector => document.querySelector(selector)
const params = new URLSearchParams(location.search)
const labels = { apps: '应用', services: '推理服务', users: '用户管理', audit: '审计日志' }
const groups = { apps: '个人', services: '推理管理', users: '系统管理', audit: '系统管理' }
const page = Object.hasOwn(labels, params.get('view')) ? params.get('view') : 'apps'
const itemId = params.get('item')
let theme = params.get('theme') === 'dark' ? 'dark' : 'light'
const apps = [
  { id: 'demo-cascade', name: 'API 级联应用', kind: '全级联', mode: 'cascade', tools: 3, keys: 3, enabled: true },
  { id: 'demo-aura', name: 'AURA 模式', kind: 'AURA 2', mode: 'aura', tools: 0, keys: 0, enabled: true },
]
const services = [
  { id: 'cascade', name: '全级联', icon: 'Cpu', state: '健康端点正常', values: ['0', '9 / 9', '8 / 8'], performance: ['246 ms', '338 ms', '0.9%'], apps: 1 },
  { id: 'minicpm-o', name: '端到端', icon: 'AudioLines', state: '网关待接入', values: ['0', '—', '—'], performance: ['—', '—', '—'], apps: 0 },
  { id: 'aura', name: 'AURA 2', icon: 'AudioLines', state: '未配置', values: ['—', '—', '—'], performance: ['—', '—', '—'], apps: 1 },
]
const users = [
  { id: 'admin', name: 'admin', email: '未提供邮箱', role: '超级管理员', time: '2026/12/20 15:56:37', auth: '本地密码' },
  { id: 'demo', name: 'demo-admin', email: 'demo@example.test', role: '管理员', time: '2026/12/21 08:28:06', auth: 'OIDC' },
]
const audits = [
  { id: 'r-01', time: '2026/12/21 09:58:46', actor: 'demo-admin', action: '更新供应商', target: 'pv_demo_minimax', before: '已启用', after: '已更新连接配置' },
  { id: 'r-02', time: '2026/12/21 09:58:44', actor: 'demo-admin', action: '更新供应商', target: 'pv_demo_openai', before: '未配置', after: '已配置' },
  { id: 'r-03', time: '2026/12/21 08:29:00', actor: 'demo-admin', action: '发现 MCP 工具', target: 'mc_demo_calendar', before: '未记录', after: '已发现 3 个工具' },
]
const main = $('#review-main')
const drawer = $('#review-drawer')
const dialog = $('#review-dialog')
let drawerTrigger
let dialogTrigger

function href(view, item) {
  return '?' + new URLSearchParams({ view, theme, ...(item ? { item } : {}) })
}
const dot = (label, active = true) => `<span class="dot ${active ? '' : 'off'}">${label}</span>`
const facts = (names, values) => `<div class="entry-facts">${names.map((name, index) => `<div><small>${name}</small><b>${values[index]}</b></div>`).join('')}</div>`
const heading = (label, detail) => `<div class="entry-heading"><h1>${label}</h1><p>${detail}</p></div>`
const filter = (label, options) => `<select aria-label="${label}">${options.map(value => `<option>${value}</option>`).join('')}</select>`

function renderApps() {
  const detail = apps.find(app => app.id === itemId)
  if (detail) return `<a class="btn text" href="${href('apps')}">${icons.ArrowLeft} 返回应用</a><section class="panel stack">
    <div class="ident"><i>${icons.Blocks}</i><div><h1>${detail.name}</h1><small>${detail.kind} · ${detail.id}</small></div></div>
    <div class="tabs"><b>快速接入</b></div>
    <h2>应用接入</h2><dl><dt>App ID</dt><dd><code>${detail.id}</code></dd><dt>模型</dt><dd><code>${detail.mode}</code></dd></dl>
  </section>`
  return heading('应用','所有已启用用户均可查看和编辑应用配置。保存后对所有用户生效。') + `
    <div class="row entry-filters"><input type="search" aria-label="搜索应用" placeholder="搜索应用名称或 App ID">
    ${filter('推理模式筛选',['全部模式', '全级联', 'AURA 2'])}</div>
    <div class="entry-grid">${apps.map(app => `<article class="panel entry-card" data-app-card="${app.id}">
      <div class="between"><div class="ident"><i>${icons.Blocks}</i><h2><a class="entry-link" href="${href('apps',app.id)}">${app.name}</a></h2></div>
        <button type="button" class="ghost entry-secondary" data-action="manage" data-id="${app.id}" aria-label="管理应用 ${app.name}">${icons.Ellipsis}</button>
      </div>
      <div class="between"><span class="pill">${app.kind}</span><small>创建者 · 我</small>${dot(app.enabled?'已启用':'已停用',app.enabled)}</div>
      <div class="row">${icons.BrainCircuit}<small>${app.mode}</small></div>
      ${facts(['今日会话','云端工具','有效密钥'], ['—',app.tools,app.keys])}
      <div class="between entry-divide"><span class="entry-action-label" aria-hidden="true">${icons.ArrowUpRight} 应用详情</span>
        <div class="row entry-secondary">
          <button type="button" data-action="toggle" data-id="${app.id}">${icons.Power} ${app.enabled?'停用':'启用'}</button>
          ${app.enabled?`<a class="btn" href="playground-conversation-review.html">${icons.Mic} 调试</a>`:''}
        </div>
      </div>
    </article>`).join('')}</div>`
}

function renderServices() {
  const detail = services.find(service => service.id === itemId)
  if (detail) return `<a class="btn text" href="${href('services')}">${icons.ArrowLeft} 返回推理服务</a>
    ${heading(detail.name, detail.id)}<section class="panel stack"><div class="between"><h2>运行概览</h2>${dot(detail.state,detail.id==='cascade')}</div>
      ${facts(['网关会话','运行容器','推理阶段就绪'],detail.values)}
      ${detail.id==='cascade'?'<a class="btn" href="inference-review-v5.html#overview">查看实例与运行状态</a>':''}
    </section>`
  return heading('推理服务','同一推理模式可配置多个实例。打开服务详情查看实际主机与运行状态。') + `
    <div class="entry-grid services">${services.map(service => `<article class="panel entry-card entry-service">
      <div class="between"><div class="ident"><i>${icons[service.icon]}</i><div><h2><a class="entry-link" href="${href('services',service.id)}">${service.name}</a></h2><small>${service.id}</small></div></div>${dot(service.state,service.id==='cascade')}</div>
      ${facts(['网关会话','运行容器','推理阶段就绪'],service.values)}
      <div class="stack entry-divide"><small>响应性能 · 近 24 小时</small>${facts(['平均首音','首音 P95','响应失败率'],service.performance)}</div>
      <div class="between entry-divide"><small>${service.apps} 个应用绑定</small><span class="entry-action-label" aria-hidden="true">${icons.ChevronRight} 服务详情</span></div>
    </article>`).join('')}</div>
    <section class="panel stack"><h2>当前异常检测</h2><p class="info">当前可用观测未触发规则，不代表全部服务健康。</p></section>`
}

function identity(user) {
  return `<div class="ident"><i>${icons.UserRound}</i><div><b>${user.name}</b><small>${user.email}</small></div></div>`
}
const rowAction = (label, id) => `<button type="button" class="text entry-action-label" data-open="${id}" aria-haspopup="dialog">${icons.ChevronRight} ${label}</button>`
function renderRows() {
  const isUser = page === 'users'
  const rows = isUser ? users : audits
  const names = isUser ? ['用户','角色','账号状态','最近登录','操作'] : ['时间','操作者','操作','目标','结果','操作']
  const title = isUser ? '平台用户' : '操作记录'
  const action = row => rowAction(isUser?'管理':'详情',row.id)
  const state = dot(isUser?'已启用':'成功')
  return heading(labels[page],isUser?'通过 OIDC 登录的新用户需要管理员批准。':'记录账号、应用、接入凭证和平台配置变更。') + `
    <section class="panel"><div class="between entry-heading"><h2>${title}</h2>
      <button type="button" ${isUser?'class="ghost" aria-label="刷新用户"':''} data-refresh>${icons.RotateCcw}${isUser?'':'刷新'}</button></div>
      <div class="row entry-filters"><input type="search" aria-label="搜索列表" placeholder="${isUser?'搜索用户名、姓名或邮箱':'操作者、操作或目标'}">
      ${isUser?filter('账号状态',['全部状态','已启用'])+filter('平台角色',['全部角色','管理员','超级管理员']):
        filter('操作类型',['全部操作','更新供应商','发现 MCP 工具'])+filter('操作结果',['全部结果','成功'])+filter('日期',['今天','近 7 天'])}</div>
      <table class="entry-data" aria-label="${title}"><thead><tr>${names.map(label=>`<th scope="col">${label}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(row=>`<tr class="entry-row" data-record="${row.id}">${isUser?
          `<td>${identity(row)}</td><td>${row.role}</td><td>${state}</td><td>${row.time}</td>`:
          `<td>${row.time}</td><td>${row.actor}</td><td>${row.action}</td><td>${row.target}</td><td>${state}</td>`}
          <td>${action(row)}</td></tr>`).join('')}</tbody></table>
      <div class="entry-narrow">${rows.map(row=>`<article class="entry-row stack" data-record="${row.id}">
        ${isUser?identity(row):`<strong>${row.action}</strong><small>${row.target}</small>`}
        <small>${isUser?row.role:row.actor} · ${row.time}</small><div class="between">${state}${action(row)}</div>
      </article>`).join('')}</div><small class="entry-count">共 ${rows.length} 条</small>
    </section>${isUser?'<p class="info">角色变更后需要重新登录。平台至少保留一位启用的管理员。</p>':''}`
}

function openRecord(row, trigger) {
  drawerTrigger = trigger
  const isUser = page === 'users'
  const content = isUser ? `${identity(row)}<dl><dt>用户名</dt><dd>${row.name}</dd><dt>登录方式</dt><dd>${row.auth}</dd>
      <dt>角色</dt><dd>${row.role}</dd><dt>账号状态</dt><dd>${dot('已启用')}</dd><dt>最近登录</dt><dd>${row.time}</dd></dl>
      ${row.id==='admin'?'<p class="info">受保护的本地超级管理员，仅部署者可重置凭据。</p>':
        '<div class="row"><button type="button">降为普通用户</button><button type="button" class="danger">禁用账号</button></div>'}
      <h3>操作历史</h3><p>暂无操作历史。</p>` :
    `<div class="between"><b>${row.action}</b>${dot('成功')}</div><dl><dt>时间</dt><dd>${row.time}</dd><dt>操作者</dt><dd>${row.actor}</dd>
      <dt>操作</dt><dd>${row.action}</dd><dt>对象</dt><dd>${row.target}</dd><dt>请求 ID</dt><dd><code>${row.id}</code></dd></dl>
      <h3>变更摘要</h3><dl><dt>变更前</dt><dd>${row.before}</dd><dt>变更后</dt><dd>${row.after}</dd></dl>
      <p class="info">仅显示已记录的脱敏状态和标识。</p>`
  odDialog(drawer,{ title:isUser?'用户详情':'审计详情', content:`<div class="entry-drawer-fields">${content}</div>`, drawer:true })
}

function render() {
  document.documentElement.dataset.theme = theme
  $('#review-crumb').innerHTML = `<span>${groups[page]}</span><span aria-hidden="true">›</span><b>${labels[page]}</b>`
  $('#review-theme').innerHTML = theme==='dark'?icons.Sun:icons.Moon
  document.querySelectorAll('[data-page]').forEach(link=>{
    link.href=href(link.dataset.page)
    link.classList.toggle('on',link.dataset.page===page)
    if(link.dataset.page===page)link.setAttribute('aria-current','page')
  })
  main.innerHTML = page === 'apps' ? renderApps() : page === 'services' ? renderServices() : renderRows()
}

function filterRows() {
  const search = main.querySelector('input[type=search]')
  const term = search?.value.trim().toLowerCase() ?? ''
  const selected = Array.from(main.querySelectorAll('.entry-filters select'))
    .map(select => select.value).filter(value => !value.startsWith('全部') && !['今天','近 7 天'].includes(value))
  const matches = value => value.toLowerCase().includes(term) && selected.every(filter => value.includes(filter))
  main.querySelectorAll('[data-app-card]').forEach(card=>{
    card.hidden=!matches(card.textContent+' '+card.dataset.appCard)
  })
  const rows = page==='users'?users:page==='audit'?audits:[]
  const visible = new Set(rows.filter(row=>matches(Object.values(row).join(' ')+' '+(page==='users'?'已启用':'成功'))).map(row=>row.id))
  main.querySelectorAll('[data-record]').forEach(row=>{row.hidden=!visible.has(row.dataset.record)})
  const count=main.querySelector('.entry-count')
  if(count)count.textContent=visible.size?'共 '+visible.size+' 条':'没有匹配的记录'
}

main.addEventListener('input',event=>{if(event.target.closest('.entry-filters'))filterRows()})
main.addEventListener('change',event=>{if(event.target.closest('.entry-filters'))filterRows()})
main.addEventListener('click',event=>{
  const row = event.target.closest('[data-record]')
  if (row) {
    const record = (page==='users'?users:audits).find(record=>record.id===row.dataset.record)
    if (record) openRecord(record,row.querySelector('[data-open]'))
    return
  }
  const action = event.target.closest('[data-action]')
  if (!action) return
  const app=apps.find(app=>app.id===action.dataset.id)
  if (!app) return
  dialogTrigger=action
  if (action.dataset.action==='manage') {
    odDialog(dialog,{title:'管理应用 · '+app.name,content:`<a class="btn" href="${href('apps',app.id)}">应用详情</a>`})
  } else {
    const name=app.enabled?'停用':'启用'
    odDialog(dialog,{title:name+'应用？',danger:app.enabled,submit:'确认'+name,content:`<p>${app.name}</p>`})
    dialog.querySelector('form').onsubmit=event=>{
      event.preventDefault()
      app.enabled=!app.enabled
      dialog.close()
      render()
      dialogTrigger=main.querySelector(`[data-action=toggle][data-id="${app.id}"]`)
    }
  }
})
for (const [overlay,restore] of [[drawer,()=>drawerTrigger],[dialog,()=>dialogTrigger]]) {
  overlay.addEventListener('click',event=>{if(event.target.closest('[data-do=close]'))overlay.close()})
  overlay.addEventListener('close',()=>restore()?.focus({preventScroll:true}))
}
function setNavigation(expanded) {
  document.body.classList.toggle('fold',expanded)
  $('#review-menu').setAttribute('aria-expanded',String(expanded))
}
$('#review-menu').onclick=()=>setNavigation(!document.body.classList.contains('fold'))
$('.veil').onclick=()=>{setNavigation(false);$('#review-menu').focus()}
$('#review-theme').onclick=()=>{theme=theme==='dark'?'light':'dark';render()}
document.querySelectorAll('[data-icon]').forEach(node=>{node.innerHTML=icons[node.dataset.icon]??''})
render()
