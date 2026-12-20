const $ = selector => document.querySelector(selector)
const $$ = selector => [...document.querySelectorAll(selector)]
const parameters = new URLSearchParams(location.search)
const number = new Intl.NumberFormat('zh-CN')
const compact = new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:1})
const decimal = new Intl.NumberFormat('en-US',{maximumFractionDigits:1})
const previewDay = '2026-12-20'
const hour = 3600000
const clock = Date.parse(`${previewDay}T08:36:20Z`)
const app = $('#app')
const period = $('#period')
const scenario = $('#scenario')
const interval = $('#interval')
const refresh = $('#refresh')
const freshness = $('#freshness')
const alert = $('#dashboard-alert')
const dialog = $('#info-dialog')
const chartReading = $('#chart-reading')
const memberView = parameters.get('role')==='member'
const previewUser = memberView?{id:27,label:'演示普通用户'}:{id:12,label:'演示管理员'}
const plots = $$('[data-plot]').map(panel => ({panel, canvas:panel.querySelector('canvas'), tip:panel.querySelector('.plot-tip'), kind:panel.dataset.plot}))
const series = {
  ended:{label:'已完成',color:'--od-blue',dash:[6,4]},
  turns:{label:'对话轮数',color:'--od-violet',dash:[]},
}
const help = {
  sessions:['会话数','会话按连接开始时间计入所选范围。进行中指网关连接租约仍有效。已完成指已有结束记录，包含失败或取消。无结束记录且没有有效租约的连接标记为状态未知。'],
  turns:['对话轮数','同一会话中，能明确关联到同一次用户输入的响应合计一轮。工具调用和续答不重复计数。按已记录的输入时间归属小时，历史记录缺少输入时间时使用该轮首个关联响应的时间。'],
  token:['Token 用量','总量合计已上报的输入和输出。K、M、B 分别表示千、百万和十亿。音频尚无独立计数，暂时留空。'],
  duration:['通话时长','累加所选范围内已有结束记录的会话时长。'],
  ttfa:['平均首音延迟','统计所选范围内已完成且已采集首音的响应样本。'],
  success:['连接成功率','成功标记为就绪的连接数，占可以判定结果的连接数。'],
  usage:['用量分布','按浏览器与 SDK 的连接次数统计。选择图例可固定对应接入方式的数量和占比。'],
}
const appNames = {voice:'语音助手',support:'客服助手'}
const demoRecords = [
  {id:'demo-064',app:'voice',userId:previewUser.id,source:'浏览器',state:'进行中',stamp:`${previewDay} 08:30:11`,endedAt:null},
  {id:'demo-063',app:'support',userId:27,source:'SDK',state:'已完成',stamp:`${previewDay} 08:26:18`,endedAt:`${previewDay} 08:29:42`},
  {id:'demo-062',app:'voice',userId:12,source:'SDK',state:'已完成',stamp:`${previewDay} 08:20:05`,endedAt:`${previewDay} 08:23:17`},
]
let buckets = []
let totals = {sessions:0,browser:0,sdk:0}
let pinned = null
let hovered = null
let usagePinned = null
let usageHover = null
let updateCount = 0
let refreshTimer = null
let refreshVersion = 0
let opener

function setTheme(dark){
  document.documentElement.dataset.theme = dark ? 'dark' : 'light'
  $('#theme').innerHTML = dark ? icons.Moon : icons.Sun
  $('#theme').setAttribute('aria-label', dark ? '切换浅色主题' : '切换深色主题')
  drawPlots()
}

function dateRange(){
  if(period.value==='custom'){
    const start = Date.parse($('#start').value), end = Date.parse($('#end').value)
    if(!Number.isFinite(start) || !Number.isFinite(end) || start>end || end>Date.parse(previewDay) || end-start>30*24*hour)return null
    return [start,Math.min(clock,end+24*hour-1)]
  }
  const days = {today:1,week:7,month:30}[period.value]
  return [Date.parse(previewDay)-(days-1)*24*hour,clock]
}

function makeBuckets([start,end]){
  const length=Math.floor((end-start)/hour)+1
  const activeHour=Math.floor(clock/hour)*hour
  const sessions=[2,4,3,7,5,10,12,8,13]
  const turns=[5,9,12,21,17,33,40,31,46]
  const fraction=app.value==='all'?1:app.value==='voice'?.66:.34
  return Array.from({length},(_,index)=>{
    const stamp=start+index*hour
    const today=stamp>=Date.parse(previewDay)
    const h=new Date(stamp).getUTCHours()
    const visit=today?sessions[h]??0:h<6?0:2+(index*7+Math.floor(index/24)*4)%11
    const turn=today?turns[h]??0:visit?visit*3+(index%7):0
    const incremental=stamp===activeHour?updateCount%5:0
    const empty=scenario.value==='empty'
    const total=empty?0:Math.round((visit+incremental)*fraction)
    const open=stamp===activeHour?Math.min(total,app.value==='all'?2:1):0
    const unknown=scenario.value==='unknown'&&stamp===activeHour&&total>open?1:0
    return {stamp,open,unknown,ended:total-open-unknown,turns:empty?0:Math.round((turn+2*incremental)*fraction)}
  })
}

function setAlert(text){
  alert.hidden=!text
  alert.textContent=text
}

function formatToken(value){
  if(value===null)return '—'
  if(value<1000)return number.format(value)
  if(value>=1e9)return `${decimal.format(value/1e9)} B`
  return compact.formatToParts(value).map(part=>part.type==='compact'?' '+part.value:part.value).join('')
}

function updateStats(){
  const sum=key=>buckets.reduce((total,bucket)=>total+bucket[key],0)
  const open=sum('open'), ended=sum('ended'), unknown=sum('unknown'), turns=sum('turns')
  const sessions=open+ended+unknown
  const browser=Math.round(sessions*.69)
  const largeTokens=scenario.value==='large-tokens'
  const input=turns?Math.round(turns*7880/214)*(largeTokens?1000000:1):null
  const output=turns?Math.round(turns*2250/214)*(largeTokens?1000:1):null
  totals={sessions,browser,sdk:sessions-browser}
  for(const [id,value] of Object.entries({
    'sessions-total':sessions,'sessions-open':open,'sessions-ended':ended,'sessions-unknown':unknown,'turns-total':turns,
    'tokens-total':turns?input+output:null,'tokens-input':input,'tokens-output':output,
    'duration-value':Math.round(ended*87/62),'ttfa-value':turns?288:null,'success-value':sessions?100:null,
  })){
    const element=document.getElementById(id)
    const count=value===null?'—':number.format(value)
    element.textContent=id.startsWith('tokens-')?formatToken(value):count
    if(id.startsWith('tokens-'))element.title=count
  }
  $('#unknown-stat').hidden=unknown===0
  $('#usage-body').hidden=!sessions
  $('#usage-empty').hidden=Boolean(sessions)
  const share=sessions?Math.round(browser/sessions*100):0
  $('#browser-label').textContent=`${number.format(browser)} 次 · ${share}%`
  $('#sdk-label').textContent=`${number.format(totals.sdk)} 次 · ${sessions?100-share:0}%`
  $('.donut').style.setProperty('--browser-share',`${share}%`)
  renderUsage()
}

function renderRecords(){
  const query=$('#record-search').value.trim().toLowerCase()
  const range=dateRange()
  const records=scenario.value==='empty'||!range?[]:demoRecords.filter(row=>{
    const time=Date.parse(`${row.stamp.replace(' ','T')}Z`)
    return time>=range[0]&&time<=range[1]&&`${row.id} ${appNames[row.app]}`.toLowerCase().includes(query)
  })
  $('#record-rows').innerHTML=records.length?records.map(row=>{
    const userId=!memberView||row.userId===previewUser.id?`<code>${row.userId}</code>`:'—'
    return `<tr><td><code>${row.id}</code></td><td data-label="应用">${appNames[row.app]}</td><td class="record-user" data-label="用户 ID">${userId}</td><td data-label="状态"><span class="${row.state==='进行中'?'status-open':'status-ended'}">${row.state}</span></td><td data-label="开始时间 UTC">${row.stamp.slice(5)}</td><td data-label="结束时间 UTC">${row.endedAt?.slice(5)??'—'}</td><td><button type="button" class="text" data-record="${row.id}">详情</button></td></tr>`
  }).join(''):'<tr><td colspan="7" class="empty-state">没有匹配的会话</td></tr>'
  $('#record-count').textContent=`共 ${records.length} 条演示记录`
}

function updateSample(keepSelection=false){
  const range=dateRange()
  if(!keepSelection){pinned=hovered=null;chartReading.textContent=''}
  $('#date-fields').hidden=period.value!=='custom'
  setAlert(range?'':'请选择有效日期，范围最多 31 天且不得晚于今天。')
  refresh.disabled=!range
  buckets=range?makeBuckets(range):[]
  updateStats()
  renderRecords()
  drawPlots()
}

function drawPlots(){
  for(const plot of plots)drawPlot(plot)
}

const themeColor=name=>getComputedStyle(document.documentElement).getPropertyValue(name).trim()
const hourLabel=stamp=>new Date(stamp).toISOString().slice(11,16)
const fullLabel=stamp=>new Date(stamp).toISOString().slice(5,16).replace('T',' ')

function drawPlot(plot){
  const {canvas,tip,kind}=plot
  const width=canvas.clientWidth,height=canvas.clientHeight,dpr=devicePixelRatio||1
  if(!width||!height)return
  canvas.width=Math.round(width*dpr)
  canvas.height=Math.round(height*dpr)
  const ctx=canvas.getContext('2d')
  ctx.scale(dpr,dpr)
  ctx.font=`12px ${themeColor('--od-font')}`
  const left=32,right=width-16,top=16,bottom=height-30
  const key=kind==='sessions'?'ended':'turns'
  const {label,color,dash}=series[key]
  const maxValue=Math.max(0,...buckets.map(bucket=>bucket[key]))
  tip.hidden=true
  if(maxValue===0){
    ctx.fillStyle=themeColor('--od-muted')
    ctx.textAlign='center'
    ctx.fillText(kind==='sessions'?'所选范围暂无已完成会话':'所选范围暂无对话轮次',width/2,height/2)
    canvas.setAttribute('aria-disabled','true')
    return
  }
  canvas.removeAttribute('aria-disabled')
  const step=maxValue<6?Math.max(1,Math.ceil(maxValue/3)):Math.ceil(maxValue/15)*5
  const maximum=Math.ceil(maxValue/step)*step
  const x=index=>buckets.length===1?(left+right)/2:left+(right-left)*index/(buckets.length-1)
  const y=value=>bottom-(bottom-top)*value/maximum
  const active=pinned??hovered
  ctx.lineWidth=1
  ctx.fillStyle=themeColor('--od-muted')
  for(let value=0;value<=maximum;value+=step){
    const h=y(value)
    ctx.strokeStyle=themeColor('--od-line')
    ctx.beginPath();ctx.moveTo(left,h);ctx.lineTo(right,h);ctx.stroke()
    ctx.textAlign='right';ctx.fillText(value,left-7,h+4)
  }
  const tickCount=width>460?5:3
  const ticks=new Set(Array.from({length:tickCount},(_,i)=>Math.round((buckets.length-1)*i/(tickCount-1))))
  for(const index of ticks){
    ctx.textAlign=index===0?'left':index===buckets.length-1?'right':'center'
    const stamp=buckets[index].stamp
    ctx.fillText(buckets.length>24?new Date(stamp).toISOString().slice(5,10):hourLabel(stamp),x(index),bottom+19)
  }
  if(active!==null&&buckets[active]){
    ctx.strokeStyle=themeColor('--od-muted')
    ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x(active),top);ctx.lineTo(x(active),bottom);ctx.stroke();ctx.setLineDash([])
  }
  ctx.strokeStyle=themeColor(color);ctx.lineWidth=2;ctx.setLineDash(dash);ctx.beginPath()
  buckets.forEach((bucket,i)=>i===0?ctx.moveTo(x(i),y(bucket[key])):ctx.lineTo(x(i),y(bucket[key])))
  ctx.stroke();ctx.setLineDash([])
  ctx.fillStyle=themeColor(color)
  if(buckets.length<=24)buckets.forEach((bucket,i)=>{
    ctx.beginPath();ctx.arc(x(i),y(bucket[key]),3,0,2*Math.PI);ctx.fill()
  })
  if(active!==null&&buckets[active]){
    ctx.beginPath();ctx.arc(x(active),y(buckets[active][key]),5,0,2*Math.PI);ctx.fill()
  }
  if(active!==null&&buckets[active]){
    const selected=buckets[active]
    tip.innerHTML=`<p>${fullLabel(selected.stamp)} UTC</p><dl><dt>${label}</dt><dd>${number.format(selected[key])}</dd></dl>${pinned!==null?'<small>已固定 · 再点取消</small>':''}`
    tip.hidden=false
    tip.style.left=`${Math.max(4,Math.min(width-tip.offsetWidth-4,x(active)+(x(active)>width*.57?-tip.offsetWidth-12:12)))}px`
  }
}

function selectReading(index,announce=false){
  hovered=index
  drawPlots()
  if(announce&&buckets[index]){
    const point=buckets[index]
    chartReading.textContent=`${fullLabel(point.stamp)} UTC，已完成会话 ${point.ended}，对话轮数 ${point.turns}${pinned!==null?'，已固定':''}。`
  }
}

function plotIndex(canvas,clientX){
  const bounds=canvas.getBoundingClientRect()
  const ratio=(clientX-bounds.left-32)/Math.max(1,bounds.width-48)
  return Math.max(0,Math.min(buckets.length-1,Math.round(ratio*(buckets.length-1))))
}

for(const {canvas} of plots){
  canvas.addEventListener('pointermove',event=>{
    if(event.pointerType==='mouse'&&pinned===null&&canvas.getAttribute('aria-disabled')!=='true')selectReading(plotIndex(canvas,event.clientX))
  })
  canvas.addEventListener('pointerleave',()=>{if(pinned===null){hovered=null;drawPlots()}})
  canvas.addEventListener('click',event=>{
    if(canvas.getAttribute('aria-disabled')==='true')return
    const next=plotIndex(canvas,event.clientX)
    if(pinned===next){pinned=hovered=null;drawPlots();return}
    pinned=next
    selectReading(pinned,true)
  })
  canvas.addEventListener('focus',()=>{if(hovered===null&&pinned===null&&canvas.getAttribute('aria-disabled')!=='true')selectReading(buckets.length-1,true)})
  canvas.addEventListener('blur',()=>{if(pinned===null){hovered=null;drawPlots()}})
  canvas.addEventListener('keydown',event=>{
    if(canvas.getAttribute('aria-disabled')==='true')return
    const selected=pinned??hovered??buckets.length-1
    if(event.key==='Escape'){
      pinned=hovered=null;drawPlots();chartReading.textContent='已清除所选小时。';return
    }
    if(event.key==='Enter'||event.key===' '){
      event.preventDefault();pinned=pinned===null?selected:null;selectReading(selected,true);return
    }
    const next={ArrowLeft:selected-1,ArrowRight:selected+1,Home:0,End:buckets.length-1}[event.key]
    if(next===undefined)return
    event.preventDefault()
    const index=Math.max(0,Math.min(next,buckets.length-1))
    if(pinned!==null)pinned=index
    selectReading(index,true)
  })
}

function renderUsage(){
  const key=usageHover??usagePinned
  const total=totals.sessions, count=key?totals[key]:total
  const share=total?Math.round(count/total*100):0
  $('.donut').dataset.selection=key??''
  $('#usage-number').textContent=key?`${share}%`:number.format(count)
  $('#usage-label').textContent=key?`${key==='browser'?'浏览器':'SDK'} · ${number.format(count)} 次`:'全部会话'
  $$('[data-usage]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.usage===usagePinned)))
}

function donutSegment(event){
  const bounds=$('.donut').getBoundingClientRect()
  const x=event.clientX-(bounds.left+bounds.width/2)
  const y=event.clientY-(bounds.top+bounds.height/2)
  const degrees=(Math.atan2(x,-y)*180/Math.PI+360)%360
  return degrees/360<totals.browser/totals.sessions?'browser':'sdk'
}

function schedule(){
  clearInterval(refreshTimer)
  const delay=Number(interval.value)*1000
  if(delay)refreshTimer=setInterval(()=>{if(!document.hidden&&dateRange())refreshSample()},delay)
}

function refreshSample(){
  if(refresh.disabled||!dateRange())return
  const version=++refreshVersion
  refresh.disabled=true
  refresh.setAttribute('aria-busy','true')
  freshness.textContent='刷新中…'
  setTimeout(()=>{
    if(version!==refreshVersion)return
    refresh.removeAttribute('aria-busy')
    refresh.disabled=!dateRange()
    if(scenario.value==='failure'){
      freshness.textContent=`最近成功更新 ${new Date(clock+updateCount*30000).toISOString().slice(11,19)} UTC`
      setAlert('刷新失败，仍显示上次成功采样。可再次点击刷新。')
      return
    }
    updateCount++
    updateSample(true)
    freshness.textContent=`最近更新 ${new Date(clock+updateCount*30000).toISOString().slice(11,19)} UTC`
  },360)
}

function openDialog(title,content,drawer=false){
  opener=document.activeElement
  odDialog(dialog,{title,content,drawer})
}

function openNav(open){
  document.body.classList.toggle('fold',open)
  $('#nav-toggle').setAttribute('aria-expanded',String(open))
  if(open)$('#sidebar .on').focus()
  else $('#nav-toggle').focus()
}

for(const button of $$('[data-usage]')){
  const key=button.dataset.usage
  button.addEventListener('pointerenter',()=>{usageHover=key;renderUsage()})
  button.addEventListener('pointerleave',()=>{usageHover=null;renderUsage()})
  button.addEventListener('focus',()=>{usageHover=key;renderUsage()})
  button.addEventListener('blur',()=>{usageHover=null;renderUsage()})
  button.addEventListener('click',()=>{usagePinned=usagePinned===key?null:key;renderUsage()})
}
$('.donut').addEventListener('pointermove',event=>{
  if(event.pointerType!=='mouse')return
  usageHover=donutSegment(event);renderUsage()
})
$('.donut').addEventListener('pointerleave',()=>{usageHover=null;renderUsage()})
$('.donut').addEventListener('click',event=>{
  const key=donutSegment(event)
  usagePinned=usagePinned===key?null:key
  renderUsage()
})
$$('[data-icon]').forEach(node=>{node.innerHTML=icons[node.dataset.icon]||''})
$$('[data-help]').forEach(button=>button.addEventListener('click',()=>{
  const key=button.dataset.help
  const [title,text]=help[key]
  const exact=key==='token'?`<dl><dt>总量</dt><dd>${$('#tokens-total').title}</dd><dt>输入</dt><dd>${$('#tokens-input').title}</dd><dt>输出</dt><dd>${$('#tokens-output').title}</dd><dt>音频</dt><dd>—</dd></dl>`:''
  openDialog(title,`<p>${text}</p>${exact}`)
}))
$$('[data-preview]').forEach(button=>button.addEventListener('click',()=>{
  const action=button.dataset.preview
  openDialog(action,action==='在线调试'?`<p>本次演示使用登录用户 ID <code>${previewUser.id}</code>。会话记录按该 ID 归属。</p>`:'<p>此入口由现有控制台打开。原型使用演示页面。</p>')
}))
$('#record-rows').addEventListener('click',event=>{
  const row=demoRecords.find(item=>item.id===event.target.closest('[data-record]')?.dataset.record)
  if(row)openDialog('会话详情',`<code>${row.id}</code><dl><dt>应用</dt><dd>${appNames[row.app]}</dd><dt>状态</dt><dd>${row.state}</dd><dt>接入方式</dt><dd>${row.source}</dd><dt>开始时间 UTC</dt><dd>${row.stamp}</dd><dt>结束时间 UTC</dt><dd>${row.endedAt??'—'}</dd></dl>`,true)
})
dialog.addEventListener('click',event=>{if(event.target.closest('[data-do="close"]'))dialog.close()})
dialog.addEventListener('close',()=>opener?.focus())
$('#theme').addEventListener('click',()=>setTheme(document.documentElement.dataset.theme!=='dark'))
$('#nav-toggle').addEventListener('click',()=>openNav($('#nav-toggle').getAttribute('aria-expanded')!=='true'))
$('.veil').addEventListener('click',()=>openNav(false))
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&$('#nav-toggle').getAttribute('aria-expanded')==='true')openNav(false)})
for(const control of [app,period,$('#start'),$('#end'),scenario])control.addEventListener('change',()=>{
  refreshVersion++
  refresh.removeAttribute('aria-busy')
  freshness.textContent='最近更新 08:36:20 UTC'
  updateSample()
})
$('#record-search').addEventListener('input',renderRecords)
$('#reset').addEventListener('click',()=>{
  refreshVersion++
  refresh.removeAttribute('aria-busy')
  app.value='all';period.value='today';$('#start').value=$('#end').value=previewDay
  $('#record-search').value='';freshness.textContent='最近更新 08:36:20 UTC'
  updateSample()
})
refresh.addEventListener('click',refreshSample)
interval.addEventListener('change',()=>{
  try{localStorage.setItem('od-dashboard-review-interval',interval.value)}catch{}
  schedule()
})
try{
  const saved=localStorage.getItem('od-dashboard-review-interval')
  if([...interval.options].some(option=>option.value===saved))interval.value=saved
}catch{}
if([...interval.options].some(option=>option.value===parameters.get('refresh')))interval.value=parameters.get('refresh')
if([...scenario.options].some(option=>option.value===parameters.get('state')))scenario.value=parameters.get('state')
if(memberView)$$('[data-admin]').forEach(node=>{node.hidden=true})
$('#preview-role').textContent=`${previewUser.label} · ID ${previewUser.id}`
setTheme(parameters.get('theme')==='dark')
updateSample()
if(parameters.has('selected')&&buckets.length){
  pinned=Math.max(0,Math.min(Number(parameters.get('selected'))||0,buckets.length-1))
  selectReading(pinned,true)
}
const resize=new ResizeObserver(drawPlots)
plots.forEach(({panel})=>resize.observe(panel))
schedule()
