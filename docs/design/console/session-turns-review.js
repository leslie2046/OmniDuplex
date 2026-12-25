// 离线审核稿。所有连接、文本和耗时均为虚构示例。
const $ = selector => document.querySelector(selector)
const dialog = $('dialog')
const params = new URLSearchParams(location.search)
const wide = matchMedia('(min-width: 901px)')
const source = params.get('from') === 'app' ? 'app' : 'dashboard'
const admin = params.get('role') !== 'user'
let state = params.get('state') || 'full'
const sid = 'ses_demo_86a21fba0458ce76c407'
const demoSid = n => n<=0 ? sid : 'ses_'+String(n).padEnd(32,'0')
const app = '出行助手'
const states = {
  full:'含正文与参数', legacy:'旧会话 · 仅追踪', partial:'部分缺测与未关联调用',
  empty:'无对话', loading:'加载中', error:'加载失败', denied:'无权访问'
}
const turns = [
  {
    at:'11:57:05', replyAt:'11:57:06', input:'帮我查一下明天杭州的天气，适合去西湖骑车吗？',
    answer:'明天杭州多云，气温 8 到 15°C，偏北风 2 级。午后比较暖和，建议下午 1 点到 3 点去骑车，傍晚记得加件外套。',
    tools:[['get_weather',8,176]], text:624, audio:908, end:4312, tokens:[595,48]
  },
  {
    at:'11:57:16', replyAt:'11:57:17', input:'那西湖附近的空气质量怎么样？',
    answer:'西湖附近目前的空气质量指数是 42，等级为优，适合户外活动。明天出发前可以再查一次实时数据。',
    tools:[['find_station',4,85],['get_air_quality',12,224]], text:856, audio:1140, end:3928, tokens:[792,39]
  },
  {
    at:'11:57:25', replyAt:'11:57:26', input:'附近有共享单车吗？',
    answer:'暂时没查到实时车辆分布。你可以打开单车应用，在地图上查看附近的可用车辆。',
    tools:[['find_bikes',6,1000,'超时']], text:1460, audio:1792, end:3520, tokens:[933,31]
  }
]
const btn = (action,content,cls='',label='') =>
  `<button type="button" class="${cls}" data-do="${action}" ${label ? `aria-label="${label}" title="${label}"` : ''}>${content}</button>`
const kv = rows => '<dl>'+rows.map(([k,v])=>`<dt>${k}</dt><dd>${v}</dd>`).join('')+'</dl>'
const status = '<span class="session-status">已结束</span>'
const idRow = () => `<div class="id-row"><code title="${demoSid(current)}">${shortId('ses',demoSid(current))}</code>${btn('copy',icons.Copy,'ghost','复制会话 ID')}</div>`
const dark = () => document.documentElement.dataset.theme === 'dark'
const themeIcon = () => dark() ? icons.Sun : icons.Moon
const viewName = () => source==='app' ? '应用日志' : '仪表盘'
const legacy = () => state==='legacy'
const missing = n => state==='partial' && n===1
const ms = n => n==null ? '未记录' : n+' ms'
const tip = text => `<div class="trace-tip">${icons.Info}<span>${text}</span></div>`

function shell(page) {
  const nav = (icon,label,entry) => entry ?
    `<a class="navlink ${entry===source?'on':''}" href="${url(entry,'list')}">${icons[icon]}${label}</a>` :
    `<span class="navlink">${icons[icon]}${label}</span>`
  $('aside').innerHTML = `<div class="brand"><i>${icons.AudioLines}</i>OmniDuplex</div>
    <small>个人</small>${nav('PanelsTopLeft','仪表盘','dashboard')}${nav('Mic','Playground')}${nav('Blocks','应用','app')}${nav('Mcp','MCP')}
    ${admin?`<small>推理管理</small>${nav('Workflow','推理服务')}${nav('Cloud','模型供应商')}${nav('ShieldAlert','告警中心')}
      <small>系统管理</small>${nav('Users','用户管理')}${nav('ScrollText','审计日志')}${nav('SlidersHorizontal','系统设置')}`:''}`
  $('header').innerHTML = `<div class="row crumb">${icons.PanelLeft}<span class="sep"></span><small>个人</small><span class="wide">${icons.ChevronRight}</span>${viewName()}
    ${page?`<span class="wide">${icons.ChevronRight}　会话详情</span>`:''}</div>
    <div class="row">${btn('review','审核稿 · 模拟数据 '+icons.ChevronDown,'small review')}
      ${btn('theme',themeIcon(),'ghost','切换主题')}<span class="wide">${icons.Bell}</span>
      <span class="sep wide"></span><span class="avatar">${icons.UserRound}</span><span class="wide">林舟　${admin?'管理员':'普通用户'}　${icons.ChevronDown}</span></div>`
}

function url(from,view,scene=state,role=admin?'admin':'user') {
  return '?'+new URLSearchParams({from,view,state:scene,role,theme:dark()?'dark':'light'})
}

function review() {
  const options = (items,value) => Object.entries(items).map(([id,name])=>
    `<option value="${id}" ${id===value?'selected':''}>${name}</option>`).join('')
  odDialog(dialog,{title:'会话详情 · 设计审核',submit:'查看原型',content:`
    <p>两个入口共享对话记录、连接参数和逐轮性能。展开工具名称查看耗时。悬停或轻点气泡查看时间，助手回复下方还可打开「性能详情」。</p>
    <label>来源<select name="from">${options({dashboard:'仪表盘',app:'应用日志'},source)}</select></label>
    <label>视图<select name="view">${options({drawer:'会话抽屉',page:'独立详情页',trace:'抽屉与第 1 轮性能',inspect:'详情页与第 1 轮性能'},'drawer')}</select></label>
    <label>数据场景<select name="state">${options(states,state)}</select></label>
    <label>查看身份<select name="role">${options({admin:'管理员 · 查看本人会话',user:'普通用户 · 查看他人会话'},admin?'admin':'user')}</select></label>
    ${tip('仅用于评审。正文和连接生效值均为模拟数据，历史接口目前只支持部分元数据。正文仅演示经授权的查看场景，不改变现有权限。')}`})
  $('dialog form').onsubmit = event => {
    event.preventDefault()
    const {from,view,state,role} = Object.fromEntries(new FormData(event.target))
    location.href=url(from,view,state,role)
  }
}

function connection() {
  const config = legacy() ? tip('这次连接未记录参数快照。') :
    kv([['语音识别','Paraformer'],['语言模型','Qwen3-32B'],['语音合成','Qwen3-TTS'],['发音人','Vivian'],
        ['温度','0.7'],['最大输出','1,024 Token'],['轮次检测','语义检测'],['打断策略','允许打断'],['输出方式','语音、文本']])
  return `<div class="params">
    <h2>${icons.SlidersHorizontal}连接参数</h2>
    ${kv([['应用',app+' · v34'],['接入方式','浏览器'],['用户',admin?'林舟':'—'],['推理模式','全级联'],['连接时长','00:00:27']])}
    <h3>连接时生效的配置</h3>${config}
    <h3>连接事件<small>中国标准时间</small></h3>
    ${kv([['开始','2026-12-22 11:57:03'],['就绪','2026-12-22 11:57:04'],['结束','2026-12-22 11:57:30'],['结束原因','客户端断开']])}
    </div>`
}

function tool([name,queue,run,error]) {
  return `<details class="tool">
    <summary>${icons.Wrench}<code>${name}</code><span class="result ${error?'danger':'teal'}">${error?icons.Clock3:icons.Check}${error||'成功'}</span><small>${ms(queue+run)}</small>${icons.ChevronDown}</summary>
    ${kv([['MCP 服务',name==='find_bikes'?'bike-service':'weather-service'],['排队',ms(queue)],['执行',ms(run)],['总耗时',ms(run+queue)]])}
    </details>`
}

function bubble(content,at,metrics='') {
  return `<div class="utterance">
    <div class="bubble" tabindex="0">${content}</div>
    <div class="footnote"><time datetime="${at}">${at}</time>${metrics}</div>
  </div>`
}

function turn(t,n) {
  const hidden = legacy() || !admin
  const time = missing(n) ? '未记录' : ms(t.audio)
  return `<article aria-label="${t.at} 的对话" data-turn="${n}">
    <div class="message right"><span class="speaker" aria-label="用户">${icons.UserRound}</span>
      ${bubble(hidden?'用户输入':t.input,t.at)}</div>
    <div class="message"><span class="speaker" aria-label="助手">${icons.AudioLines}</span>
      <div class="response">
        <div class="calls">${t.tools.map(tool).join('')}</div>
        ${bubble(hidden?'助手回复':t.answer,t.replyAt,`
          <small>首字 ${ms(t.text)}　首音 ${time}</small>
          ${btn('perf-'+n,icons.Activity,'text','查看 '+t.replyAt+' 回复的性能详情')}`)}
      </div>
    </div>
  </article>`
}

function chat() {
  const empty = state==='empty'
  const partial = state==='partial'
  return `<div class="between chat-title"><div class="row"><h2>对话记录</h2><small>${empty?'暂无消息':'6 条消息 · '+(partial?5:4)+' 次工具调用'}</small></div>
    ${btn('refresh',icons.RotateCcw+'刷新','ghost')}</div>
    ${empty?'<div class="issueState">'+icons.Inbox+'<b>暂无对话记录</b><p>这次连接没有已记录的输入或响应。</p></div>':
      `${legacy()?tip('本次会话未留存正文，可查看各轮工具调用和性能。'):!admin?tip('你可以查看追踪信息，对话正文不可见。'):''}
      ${turns.map(turn).join('')}
      ${partial?`<h3>未关联轮次的调用</h3>${tool(['get_weather',0,78])}`:''}
      <details class="extra"><summary>ASR 识别记录 · 3 次${icons.ChevronDown}</summary>
      ${kv([['11:57:05','成功 · 142 ms'],['11:57:16','成功 · 153 ms'],['11:57:25','成功 · 128 ms']])}</details>`}`
}

const shortId=(kind,value)=>kind+'_'+(value.startsWith(kind+'_')?value.slice(kind.length+1):value).slice(0,12)
const traceKind=label=>({'输入关联 ID':'input','响应关联 ID':'res','原生请求 ID':'native'})[label]
const traceId=(label,value)=>'<div class="trace-id"><b>'+label+'</b><div><code title="'+value+'">'+shortId(traceKind(label),value)+'</code>'+btn('copy-trace',icons.Copy,'ghost','复制'+label).replace('data-do="copy-trace"','data-do="copy-trace" data-copy="'+value+'"')+'</div></div>'
const sampleId=(seed,n)=>(seed+String(n+1)).padEnd(64,seed)
function performancePanel(n) {
  const t=turns[n], audio=missing(n)?null:t.audio
  const events = [['ASR 完成',0],['响应创建',58],['首文本',t.text],['首音频包',audio],['响应结束',t.end]]
  const metric = (label,value) => `<div><small>${label}</small><b>${value??'未记录'}${value==null?'':' <small>ms</small>'}</b></div>`
  return `<div class="performance">
    <div class="between"><h2 tabindex="-1">第 ${n+1} 轮 · 性能详情</h2>
      ${btn('dismiss',icons.X,'ghost','关闭性能详情')}</div>
    <div class="row"><small>${t.at}　·　已完成</small>${btn('prev',icons.ChevronLeft,'ghost push','上一轮')}${btn('next',icons.ChevronRight,'ghost','下一轮')}</div>
    <div class="metrics">${metric('首字 TTFT',t.text)}${metric('首音 TTFA',audio)}${metric('响应结束',t.end)}</div>
    <h3>网关时间轴<small>从 ASR 完成起算</small></h3>
    <div class="timing">${events.map(([label,time])=>`
      <div>${label}${time===null?'<span></span>':`<svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
        <line x1="0" y1="4" x2="100" y2="4" stroke="var(--od-bg)" stroke-width="6"/>
        <line x1="0" y1="4" x2="${time/t.end*100}" y2="4" stroke="currentColor" stroke-width="6"/>
        </svg>`}<span>${ms(time)}</span></div>`).join('')}</div>
    ${kv([['轮次结束事件 → 首音',ms(audio==null?null:audio+58)],['输入 / 输出 Token',t.tokens.join(' / ')]])}
    <section class="extra"><b>原生请求 · 1 个</b>
      <small>原生请求 1 · 相对请求开始，独立计时</small>
      ${kv([['LLM','0 – '+(t.text-80)+' ms'],['Talker',missing(n)?'未记录':(t.text-80)+' – '+(audio-60)+' ms']])}</section>
    <section class="trace-ids extra" aria-label="关联 ID"><h3>关联 ID</h3>
      ${traceId('输入关联 ID',sampleId('a',n))}
      <b>请求 1 · 已完成</b>
      ${traceId('响应关联 ID',sampleId('b',n))}
      <small>原生请求 1</small>
      ${traceId('原生请求 ID',sampleId('c',n))}</section>
    </div>`
}

function issue() {
  if(state==='loading')return '<div class="skeleton" role="status" aria-label="正在加载会话"><i></i><i></i><i></i><i></i></div>'
  if(state==='error'||state==='denied') {
    const denied = state==='denied'
    return `<div class="issueState">${denied?icons.LockKeyhole:icons.CloudOff}
      <h2>${denied?'无权查看该会话':'会话加载失败'}</h2>
      <p>${denied?'请返回会话记录，选择可访问的会话。':'暂时无法读取记录，请稍后重试。'}</p>
      ${denied?btn('back','返回'+viewName()):btn('retry',icons.RotateCcw+'重试')}</div>`
  }
  return ''
}

function compact() {
  return `<details class="brief"><summary>
    <span><b>${app}</b><small>浏览器 · 全级联 · 00:00:27</small></span>
    <span>连接参数 ${icons.ChevronDown}</span></summary>${connection()}</details>`
}

let trigger=null, current=-1, lastPerf=null
function pageView() {
  shell(true)
  $('main').innerHTML = `<div class="between heading">
    <div><div class="row"><h1>会话详情</h1>${issue()?'':status}</div>${issue()?'':idRow()}</div>
    <div class="row">${source==='dashboard'&&!issue()?btn('app','查看应用日志','text wide'):''}
      ${btn('back',icons.ArrowLeft+'返回'+viewName(),'small')}</div>
    </div>
    ${issue()?`<section>${issue()}</section>`:`<div class="detail-layout">
      <section class="conversation"><div class="narrow">${compact()}</div>${chat()}</section>
      <section class="inspector">${connection()}</section>
    </div>`}`
  window.scrollTo(0,0)
}

function listView() {
  shell(false)
  const logs=source==='app'
  $('main').innerHTML = `<h1>${logs?app:'仪表盘'}</h1>
    ${logs?'<section class="tabs">快速接入　　模型配置　　会话配置　　工具　　API 密钥　　监测　　<b class="on">日志</b></section>':''}
    <section><div class="between"><h2>${logs?'会话日志':'会话记录'}</h2><small>中国标准时间</small></div>
    <div class="list-row muted"><span>会话 ID</span><span class="wide">${logs?'用户':'应用'}</span><span>状态</span><span class="wide">开始时间</span><span>操作</span></div>
    ${Object.entries(states).map(([key,value],n)=>`
      <div class="list-row"><div><code title="${demoSid(n)}">${shortId('ses',demoSid(n))}</code><br><small>${value}</small></div>
      <span class="wide">${logs?(admin?'林舟':'—'):app}</span>${status}<span class="wide">2026-12-22 11:57:03</span>
      ${btn('open-'+key,'详情','text')}</div>`).join('')}
    </section>`
  window.scrollTo(0,0)
}

function drawerView() {
  dialog.setAttribute('aria-labelledby','dialogTitle')
  const body = issue() || `${idRow()}${compact()}${chat()}
    ${source==='dashboard'?btn('app','查看应用日志','text'):''}`
  odDialog(dialog,{title:`会话详情 ${issue()?'':status}`,drawer:true,content:body})
  dialog.classList.add('session-drawer')
  dialog.insertAdjacentHTML('beforeend','<div class="side-trace" hidden></div>')
}

function showPerf(n,origin) {
  if(origin)lastPerf=origin
  current=n
  const drawer=dialog.classList.contains('session-drawer') && dialog.open
  const host=drawer?dialog:$('main')
  host.querySelectorAll('[data-turn]').forEach((el,i)=>{
    el.classList.toggle('chosen',i===n)
    el.querySelector('.footnote button').setAttribute('aria-expanded',String(i===n))
  })
  if(drawer) {
    dialog.classList.add('tracing')
    if(matchMedia('(max-width:1120px)').matches){
      dialog.removeAttribute('aria-labelledby')
      dialog.setAttribute('aria-label','第 '+(n+1)+' 轮性能详情')
    }
    const slot=$('.side-trace')
    slot.hidden=false
    slot.innerHTML=performancePanel(n)
    slot.scrollTop=0
  } else if(wide.matches) {
    $('.inspector').innerHTML=performancePanel(n)
    $('.inspector').scrollTop=0
  } else {
    odDialog(dialog,{title:'性能详情',drawer:true,content:performancePanel(n)})
    dialog.classList.add('turnDrawer')
    dialog.setAttribute('aria-label','第 '+(n+1)+' 轮性能详情')
    dialog.removeAttribute('aria-labelledby')
  }
  const panel=$('.performance')
  if(dialog.classList.contains('turnDrawer'))dialog.scrollTop=0
  panel.querySelector('[data-do=prev]').disabled=n===0
  panel.querySelector('[data-do=next]').disabled=n===turns.length-1
  panel.querySelector('h2').focus({preventScroll:true})
  if(!origin && (drawer?matchMedia('(min-width:1121px)').matches:wide.matches))host.querySelector('.chosen').scrollIntoView({block:'nearest'})
}

function dismiss() {
  current=-1
  if(dialog.classList.contains('tracing')){
    dialog.classList.remove('tracing')
    dialog.setAttribute('aria-labelledby','dialogTitle')
    dialog.removeAttribute('aria-label')
    $('.side-trace').hidden=true
    $('.side-trace').replaceChildren()
  }else if($('.inspector')){
    $('.inspector').innerHTML=connection()
    $('.inspector').scrollTop=0
    if(dialog.open)dialog.close()
  }
  $('.chosen')?.classList.remove('chosen')
  document.querySelectorAll('.footnote button').forEach(b=>b.setAttribute('aria-expanded','false'))
  lastPerf?.focus()
}

let timer
function notify(text) {
  const target=$('#notice')
  ;(dialog.open?dialog:document.body).append(target)
  target.textContent=text
  clearTimeout(timer)
  timer=setTimeout(()=>target.textContent='',2700)
}
dialog.oncancel = event => {
  if(current>=0){event.preventDefault();dismiss()}
}
dialog.onclose = () => {
  if(dialog.open)return
  if(dialog.querySelector('#notice'))document.body.append($('#notice'))
  dialog.replaceChildren()
  dialog.className=''
  dialog.setAttribute('aria-labelledby','dialogTitle')
  dialog.removeAttribute('aria-label')
  trigger?.focus({preventScroll:true})
  trigger=null
}
wide.onchange=()=>{if(current>=0)dismiss()}
document.addEventListener('keydown',event=>{
  if(event.key==='Escape' && current>=0 && !dialog.open)dismiss()
})
// 触屏轻点气泡切换操作行，点击其他位置收起。
document.addEventListener('click',async event=>{
  const tapped=event.target.closest('.bubble')?.parentElement
  const previous=$('.utterance.revealed')
  previous?.classList.remove('revealed')
  if(tapped && tapped!==previous && (event.pointerType==='touch'||event.pointerType==='pen')){
    tapped.classList.add('revealed')
  }
  const b=event.target.closest('[data-do]')
  if(!b)return
  const action=b.dataset.do
  if(action.startsWith('open-')){
    trigger=b
    state=action.slice(5)
    drawerView()
  }else if(action.startsWith('perf-'))showPerf(Number(action.slice(5)),b)
  else if(action==='next'||action==='prev')showPerf(current+(action==='next'?1:-1))
  else if(action==='dismiss')dismiss()
  else if(action==='theme'){
    document.documentElement.dataset.theme=dark()?'light':'dark'
    b.innerHTML=themeIcon()
  }else if(action==='copy'){
    try{await navigator.clipboard.writeText(demoSid(current));notify('会话 ID 已复制')}
    catch{b.parentElement.querySelector('code').textContent=demoSid(current);notify('复制失败，请手动选择会话 ID')}
  }else if(action==='copy-trace'){
    try{await navigator.clipboard.writeText(b.dataset.copy);notify('已复制')}
    catch{b.parentElement.querySelector('code').textContent=b.dataset.copy;notify('请手动复制')}
  }else if(action==='review'){
    if(current>=0)dismiss()
    review()
  }else if(action==='refresh')notify('已刷新模拟记录')
  else if(action==='app')location.href=url('app','list')
  else if(action==='retry'){
    state='full'
    if(dialog.open)drawerView()
    else pageView()
  }else if(action==='back'&&!dialog.open){
    current=-1
    listView()
  }else if(action==='close'||action==='back'){
    if(current>=0)dismiss()
    dialog.close()
  }
})

document.documentElement.dataset.theme=params.get('theme')==='dark'?'dark':'light'
const view=params.get('view')||'page'
if(['page','inspect'].includes(view))pageView()
else {
  listView()
  if(view!=='list')document.querySelectorAll('[data-do^=open-]')[Math.max(0,Object.keys(states).indexOf(state))].click()
}
if(['trace','inspect'].includes(view))$('[data-do=perf-0]')?.click()
