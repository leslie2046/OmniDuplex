const byId = id => document.getElementById(id)
const params = new URLSearchParams(location.search)
const admin = params.get('role') !== 'user'
const requestedView = params.get('view')
const view = ['list','overview','service','center'].includes(requestedView) ? requestedView : 'service'
const service = view === 'service'
const showingAlerts = service || view === 'center'
const nav = byId(view === 'center' ? 'nav-center' : 'nav-service')
const services = [
  {id:'cascade',name:'全级联',icon:'Cpu',health:'健康端点正常',ready:true,facts:['0','9 / 9','8 / 8'],performance:['349 ms','434 ms','0.8%']},
  {id:'minicpm-o',name:'端到端',icon:'AudioLines',health:'网关待接入',facts:['0','—','—'],performance:['—','—','—']},
  {id:'aura',name:'AURA 2',icon:'AudioLines',health:'未配置',facts:['0','—','—'],performance:['—','—','—']},
]
const selected = services.find(item=>item.id===params.get('service')) ?? services[0]
const PAGE_SIZE = 5
const sample = [
  ['上游不可达','cascade','cascade','2026-12-21T04:16:25Z',300],
  ['响应失败率超阈值','cascade','cascade','2026-12-20T09:47:33Z',5040],
  ['上游不可达','cascade','cascade','2026-12-20T07:47:30Z',300],
  ['容器异常','cascade','gpu-node-a:code2wav','2026-12-20T07:44:30Z',120],
  ['容器异常','cascade','gpu-node-a:talker','2026-12-20T07:44:30Z',120],
  ['容器异常','cascade','gpu-node-a:llm','2026-12-18T02:55:22Z',180],
  ['容器异常','cascade','gpu-node-a:judge','2026-12-18T02:55:22Z',180],
  ['容器异常','cascade','gpu-node-a:asr','2026-12-18T02:55:22Z',180],
  ['容器异常','cascade','gpu-node-a:head','2026-12-18T02:55:22Z',null],
  ['容器异常','cascade','gpu-node-a:code2wav','2026-12-18T02:32:22Z',793],
  ['容器异常','cascade','gpu-node-a:talker','2026-12-18T02:32:22Z',null],
  ['容器异常','cascade','gpu-node-a:llm','2026-12-18T02:32:22Z',null],
  ['采集器异常','aura','gpu-node-b','2026-12-18T01:10:15Z',180],
  ['上游不可达','aura','aura','2026-12-17T23:02:05Z',300],
].map(([rule,service,subject,end,seconds], index) => ({
  id:120-index,rule,service,subject,end,seconds,start:seconds===null?null:new Date(Date.parse(end)-seconds*1000).toISOString(),
}))
const rows = sample.filter(row => !service || row.service === selected.id)
const pages = Math.max(1,Math.ceil(rows.length / PAGE_SIZE))
let page = Math.max(1, Math.min(pages, Number.parseInt(params.get('page'),10) || 1))
let state = params.get('state')
let lastTrigger
let refreshTimer
const region = byId('record-list')
const detail = byId('alert-detail')
const overviewDetail = byId('overview-detail')
const previous = byId('previous')
const next = byId('next')
const formatter = new Intl.DateTimeFormat('sv-SE',{
  timeZone:'Etc/GMT-8',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',
})
const time = stamp => stamp ? '<time datetime="' + stamp + '">' + formatter.format(new Date(stamp)) + '</time>' : '—'
const duration = seconds => {
  if (seconds === null) return '—'
  if (seconds >= 3600) return Math.floor(seconds / 3600) + ' 小时 ' + Math.floor(seconds % 3600 / 60) + ' 分'
  return Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒'
}
const status = '<span class="dot recovered">已恢复</span>'
const details = row => '<button type="button" class="text" data-detail="' + row.id + '">详情</button>'

function iconsIn(root = document) {
  root.querySelectorAll('[data-icon]').forEach(node => { node.innerHTML = icons[node.dataset.icon] })
}
function showDetail(row, trigger) {
  lastTrigger = trigger
  odDialog(detail,{
    title:'告警详情',drawer:true,
    content:'<h3>' + row.rule + '</h3><dl><dt>推理服务</dt><dd>' + row.service + '</dd><dt>观测对象</dt><dd>'
      + row.subject + '</dd><dt>状态</dt><dd>' + status + '</dd><dt>持续时间</dt><dd>' + duration(row.seconds)
      + '</dd></dl><h3>告警事件</h3><ul class="timeline">'
      + (row.start ? '<li><b>触发</b><br>' + time(row.start) + '</li>' : '<li>触发事件不在返回的历史窗口内。</li>')
      + '<li><b>恢复</b><br>' + time(row.end) + '</li></ul>',
  })
}
function renderList(announce = false) {
  const unavailable = !admin || !rows.length || ['loading','empty','error'].includes(state)
  byId('pagination').hidden = unavailable || pages===1
  byId('history-note').hidden = !admin || state === 'loading' || state === 'error'
  if (unavailable) {
    const messages = {loading:'正在读取历史告警…',empty:'暂无历史告警',error:'无法读取后台告警'}
    const message = admin ? messages[state] ?? messages.empty : '需要管理员权限'
    region.innerHTML = '<div class="alert-empty" role="' + (!admin || state === 'error' ? 'alert' : 'status') + '">' + message
      + (admin && state === 'error' ? '<button type="button" data-retry>重试</button>' : '') + '</div>'
    return
  }
  const items = rows.slice((page-1)*PAGE_SIZE, page*PAGE_SIZE)
  const cards = items.map(row => '<article class="alert-card"><div class="between"><b>' + row.rule + ' · ' + row.subject + '</b>'
    + status + '</div><small>' + row.service + ' · 恢复 ' + time(row.end) + ' · ' + duration(row.seconds)
    + '</small>' + details(row) + '</article>').join('')
  const table = '<table class="alert-history"><thead><tr>'
    + ['告警名称 / 实例','触发时间','恢复时间','持续时间','状态','操作'].map(label => '<th scope="col">' + label + '</th>').join('')
    + '</tr></thead><tbody>' + items.map(row => '<tr><td><div class="alert-identity"><b>' + row.rule + '</b><small>' + row.service
      + ' · ' + row.subject + '</small></div></td><td>' + time(row.start) + '</td><td>' + time(row.end)
      + '</td><td>' + duration(row.seconds) + '</td><td>' + status + '</td><td>' + details(row) + '</td></tr>').join('')
    + '</tbody></table>'
  region.innerHTML = (service ? '' : table) + '<div class="alert-cards">' + cards + '</div>'
  region.classList.toggle('service-records',service)
  byId('count').textContent = '共 ' + rows.length + ' 条'
  byId('page-number').textContent = page + ' / ' + pages
  previous.disabled = page === 1
  next.disabled = page === pages
  if (announce) byId('page-status').textContent = '历史告警第 ' + page + ' 页，共 ' + pages + ' 页'
}
function setPage(value) {
  page = Math.max(1, Math.min(pages,value))
  const activeButton = document.activeElement
  const url = new URL(location.href)
  url.searchParams.set('page',page)
  history.replaceState(null,'',url)
  renderList(true)
  if (activeButton.disabled) (activeButton === previous ? next : previous).focus({preventScroll:true})
}
function refresh() {
  if(view==='overview'){
    byId('overview-sampled').textContent='采样 2026-12-21 14:03:10 · 30 秒刷新'
    return
  }
  window.clearTimeout(refreshTimer)
  const refreshing = byId('page-status')
  refreshing.textContent = '正在刷新历史告警'
  if (state === 'error' || state === 'loading') {
    state = 'loading'
    renderList()
  }
  refreshTimer = window.setTimeout(() => {
    if (state === 'loading') state = null
    renderList()
    refreshing.textContent = '历史告警已刷新'
  }, 220)
}

function showServiceCards() {
  const labels=['网关会话','运行容器','推理阶段就绪']
  const perfLabels=['平均首音','首音 P95','响应失败率']
  const facts=(names,values)=>names.map((name,i)=>'<div><small>'+name+'</small><b>'+values[i]+'</b></div>').join('')
  byId('service-cards').innerHTML=services.map(item=>
    '<section class="panel review-stack service-card"><div class="between"><div class="ident"><i class="ic" data-icon="'+item.icon+'"></i><div>'
      +'<h2><a href="?view=overview&service='+item.id+'">'+item.name+'</a></h2><small>'+item.id+'</small></div></div>'
      +'<span class="dot'+(item.ready?'':' off')+'">'+item.health+'</span></div>'
      +'<div class="card-facts">'+facts(labels,item.facts)+'</div><div class="card-performance"><small>响应性能 · 近 24 小时</small>'
      +'<div class="card-facts">'+facts(perfLabels,item.performance)+'</div></div></section>').join('')
}

const stages = [
  ['Head','—','—','健康',true],
  ['ASR','1/1','6.38 GiB','Native 就绪',true],
  ['Response Judge','1/1','8.98 GiB','Native 就绪',true],
  ['LLM','1/1','10.99 GiB','Native 就绪',true],
  ['Talker','1/1','5.48 GiB','Native 就绪',true],
  ['Code2Wav','1/1','0.97 GiB','Native 就绪',true],
  ['API ASR Worker','—','—','健康',true],
  ['API LLM Worker','—','—','健康',false],
  ['API TTS Worker','—','—','健康',false],
]
function stageActions(index,hasLog) {
  return '<div class="row stage-actions"><button type="button" class="text" data-stage="'+index+'">详情</button>'
    +(hasLog?'<button type="button" class="text" data-stage-log="'+index+'">日志</button>':'')+'</div>'
}
function showOverview() {
  byId('instance-bar').hidden = !selected.ready
  byId('overview-live').hidden = !selected.ready
  byId('overview-empty').hidden = Boolean(selected.ready)
  if (!selected.ready) return
  byId('stage-tiles').innerHTML=['ASR','Judge','LLM','Talker','Code2Wav'].map(name=>'<div><b>'+name+'</b><small>1/1</small></div>').join('')
  const stageRow=([name,routes,memory,status,hasLog],index)=>
    '<tr><th scope="row">'+name+'</th><td><span class="dot">运行中</span></td><td>'+routes+'</td><td>'+memory+'</td><td><span class="dot">'+status+'</span></td><td>'+stageActions(index,hasLog)+'</td></tr>'
  const workerRows=stages.slice(6).map((stage,i)=>stageRow(stage,i+6)).join('')
  const cards=stages.map(([name,routes,memory,status,hasLog],i)=>'<article class="alert-card">'
    +'<div class="between"><b>'+name+'</b><span class="dot">'+status+'</span></div><small>运行中 · Native 可路由 '+routes+' · 显存 '+memory+'</small>'+stageActions(i,hasLog)+'</article>').join('')
  byId('stage-rows').innerHTML='<table class="stage-table"><thead><tr>'
    +['阶段','Docker','Native 可路由','显存','健康状态','操作'].map(name=>'<th scope="col">'+name+'</th>').join('')
    +'</tr></thead><tbody>'+stages.slice(0,6).map(stageRow).join('')
    +'<tr class="stage-group"><th scope="rowgroup" colspan="6">API Worker</th></tr>'+workerRows
    +'</tbody></table><div class="stage-cards">'+cards+'</div>'
}
function showServiceHeading() {
  byId('service-name').textContent=selected.name
  byId('service-status').textContent=selected.health
  byId('service-status').classList.toggle('off',!selected.ready)
  byId('service-caption').textContent=selected.id+' · '+(selected.ready?'正常接入 · 1 个监控实例':'未配置监控实例')
  byId('service-metrics').innerHTML=[
    ['运行容器',selected.facts[1],'当前实例 · 含 Head 和 API Worker'],
    ['推理阶段就绪',selected.facts[2],'当前实例 · Native Stage 与 API Worker'],
    ['有效网关会话',selected.facts[0],'服务级 · 当前'],
    ['平均首音',selected.performance[0],'服务级 · 近 24 小时'],
  ].map(([label,value,note])=>'<div><small>'+label+'</small><strong>'+value+'</strong><small>'+note+'</small></div>').join('')
  byId('overview-tab').href='?view=overview&service='+selected.id
  byId('alerts-tab').href='?view=service&service='+selected.id
  const tab=byId(view==='overview'?'overview-tab':'alerts-tab')
  tab.classList.add('on')
  tab.setAttribute('aria-current','page')
}

byId('crumb').textContent = view==='center' ? '告警中心' : view==='list' ? '推理服务' : '推理服务 / '+selected.name
nav.classList.add('on')
nav.setAttribute('aria-current','page')
if (admin) {
  byId('list-heading').hidden = view!=='list'
  byId('service-heading').hidden = view!=='overview'&&!service
  byId('center-heading').hidden = view!=='center'
  byId('overview-content').hidden = view!=='overview'
  byId('alert-panel').hidden = !showingAlerts
  byId('service-overview').hidden = !service
  byId('snapshot').hidden = !service
  byId('alert-panel').classList.toggle('service-alerts',service)
  if(service){
    byId('alert-panel').removeAttribute('aria-labelledby')
    byId('alert-panel').setAttribute('aria-label','服务告警')
  }
  if(view==='list')showServiceCards()
  if(service||view==='overview')showServiceHeading()
  if(view==='overview')showOverview()
  if(service&&!selected.ready)byId('snapshot-status').textContent='尚未配置监控实例，主机及 Stage 检测不可用。'
  if(service&&state==='active'){
    byId('abnormal-count').textContent='1 条异常'
    byId('snapshot-status').textContent='gpu-node-a · Talker 无可路由副本'
    byId('current-alerts').innerHTML='<b>上游不可达 · '+selected.id+'</b><br><small>最后有效观测 2026-12-21 13:59:28 · 严重</small>'
    byId('current-alerts').className='active-record'
  }
} else {
  byId('role').textContent = '普通用户'
  byId('sidebar').hidden = true
  byId('nav-toggle').hidden = true
  document.body.classList.add('fold')
}
document.documentElement.dataset.theme = params.get('theme') === 'dark' ? 'dark' : 'light'
iconsIn()
byId('theme').addEventListener('click', () => {
  const dark = document.documentElement.dataset.theme === 'dark'
  document.documentElement.dataset.theme = dark ? 'light' : 'dark'
  byId('theme').innerHTML = icons[dark ? 'Moon' : 'Sun']
})
function toggleNav() {
  const open = document.body.classList.toggle('fold')
  byId('nav-toggle').setAttribute('aria-expanded',String(open))
}
byId('nav-toggle').addEventListener('click',toggleNav)
document.querySelector('.veil').addEventListener('click',()=>{
  toggleNav()
  byId('nav-toggle').focus()
})
previous.addEventListener('click',()=>setPage(page-1))
next.addEventListener('click',()=>setPage(page+1))
document.querySelectorAll('[data-refresh]').forEach(button=>button.addEventListener('click',refresh))
byId('refresh-list').addEventListener('click',()=>{
  const button=byId('refresh-list')
  button.disabled=true
  window.setTimeout(()=>{
    button.disabled=false
    byId('list-status').textContent='推理服务列表已刷新'
  },220)
})
function openOverview(title,content,trigger) {
  lastTrigger=trigger
  odDialog(overviewDetail,{title,content,drawer:true})
}
byId('deployment').addEventListener('click',event=>openOverview('部署信息','<dl class="review-facts"><dt>实例</dt><dd>gpu-node-a</dd><dt>公开服务标识</dt><dd>cascade</dd><dt>应用绑定</dt><dd>1</dd><dt>已启用应用</dt><dd>1</dd></dl>',event.currentTarget))
byId('stage-rows').addEventListener('click',event=>{
  const trigger=event.target.closest('[data-stage],[data-stage-log]')
  if(!trigger)return
  const log=trigger.hasAttribute('data-stage-log')
  const [name,routes,memory,status]=stages[Number(trigger.dataset.stage??trigger.dataset.stageLog)]
  openOverview(name+(log?' · 日志':' · 详情'),log?'<p>暂无演示日志。</p>':'<dl class="review-facts"><dt>健康状态</dt><dd>'+status+'</dd><dt>Native 可路由</dt><dd>'+routes+'</dd><dt>显存</dt><dd>'+memory+'</dd></dl>',trigger)
})
region.addEventListener('click',event=>{
  const button=event.target.closest('button')
  if (!button) return
  if (button.hasAttribute('data-retry')) refresh()
  const row=rows.find(item=>item.id===Number(button.dataset.detail))
  if (row) showDetail(row,button)
})
for(const dialog of [detail,overviewDetail]){
  dialog.addEventListener('click',event=>{
    if (event.target.closest('[data-do=close]')||event.target===dialog)dialog.close()
  })
  dialog.addEventListener('close',()=>lastTrigger?.focus({preventScroll:true}))
}
if(showingAlerts||!admin)renderList()
