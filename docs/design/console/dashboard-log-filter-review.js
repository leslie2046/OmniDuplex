// Offline design review only. Synthetic records and account states.
const $ = selector => document.querySelector(selector)
const params = new URLSearchParams(location.search)
const logs = params.get('view') === 'logs'
const role = params.get('role') || 'admin'
const roles = {user:'lin　普通用户', admin:'chen　管理员', local:'admin　超级管理员'}
const states = {ready:'有记录',empty:'暂无记录',loading:'加载中',error:'加载失败',denied:'无权访问'}
let state = params.get('state') || 'ready'
const theme = mode => {
  document.documentElement.dataset.theme = mode
  $('#theme').innerHTML = mode === 'dark' ? icons.Sun : icons.Moon
  params.set('theme',mode)
}
document.querySelectorAll('[data-icon]').forEach(el => el.innerHTML=icons[el.dataset.icon])
theme(params.get('theme') || 'light')
$('#theme').onclick = () => theme(params.get('theme') === 'light' ? 'dark' : 'light')
const [accountName,roleName] = roles[role].split('　')
$('#who').innerHTML = accountName+' <small>'+roleName+'</small>'
$('#group').textContent = '个人'
$('#crumb').textContent = logs ? '应用' : '仪表盘'
$('#home').hidden = logs
$('#app').hidden = $('#reload').hidden = $('#filters').hidden = !logs
document.querySelectorAll('[data-admin]').forEach(el => el.hidden=role==='user')
document.querySelectorAll('[data-view]').forEach(link => {
  if(link.dataset.view === (logs?'logs':'dashboard')){
    link.classList.add('on')
    link.setAttribute('aria-current','page')
  }
  link.onclick = e => {
    e.preventDefault()
    params.set('view',link.dataset.view)
    params.delete('state')
    location.search=params
  }
})
function toggleNav(){
  document.body.classList.toggle('fold')
  $('#navigation').setAttribute('aria-expanded',getComputedStyle($('#sidebar')).display!=='none')
}
$('#navigation').onclick = $('.veil').onclick = toggleNav
document.addEventListener('keydown',e=>{
  if(e.key==='Escape' && matchMedia('(max-width:1000px)').matches && document.body.classList.contains('fold') && !$('dialog').open){
    toggleNav()
    $('#navigation').focus()
  }
})
const dialog=$('dialog')
dialog.onclick=e=>{if(e.target.closest('[data-do=close]')) dialog.close()}
$('#preview').onclick=()=>{
  const choices=(name,items,current)=>'<select name="'+name+'">'+Object.entries(items).map(([k,v])=>
    '<option value="'+k+'" '+(current===k?'selected':'')+'>'+v+'</option>').join('')+'</select>'
  odDialog(dialog,{title:'原型预览 · 模拟数据',content:
    '<label class="field">登录身份'+choices('role',roles,role)+'</label>'+
    '<label class="field">页面'+choices('view',{dashboard:'登录后首页',logs:'应用 · 日志'},logs?'logs':'dashboard')+'</label>'+
    '<label class="field">列表状态'+choices('state',states,state)+'</label>',submit:'预览'})
  dialog.querySelector('form').onsubmit=e=>{
    e.preventDefault()
    for(const [k,v] of new FormData(e.target))params.set(k,v)
    location.search=params
  }
}
document.querySelectorAll('.metric > small').forEach(el => el.insertAdjacentHTML('beforeend',icons.Info))
function plot(bars, values, max){
  const coords=values.map((y,x)=>[36+x*18,204-y*176/max])
  const curve=coords.reduce((path,[x,y],i)=>i?path+' C'+(x-9)+' '+coords[i-1][1]+' '+(x-9)+' '+y+' '+x+' '+y:'M'+x+' '+y,'')
  const series=bars?coords.map(([x,y])=>'<rect x="'+(x-5)+'" y="'+y+'" width="10" height="'+(204-y)+'" rx="2" fill="var(--od-chart-bar)"/>').join(''):
    '<defs><linearGradient id="area" x2="0" y2="1"><stop stop-color="var(--od-chart-fade)"/><stop offset="1" stop-color="var(--od-chart-fade)" stop-opacity="0"/></linearGradient></defs>'+
    '<path d="'+curve+' V204 H36 Z" fill="url(#area)"/><path d="'+curve+'" fill="none" stroke="var(--od-chart-line)" stroke-width="2"/>'
  const ticks=[0,1,2,3,4].map(i=>'<g transform="translate(0 '+(204-i*44)+')"><path d="M26 0H463" stroke="var(--od-line)"/><text x="17" y="5" text-anchor="end">'+max*i/4+'</text></g>').join('')
  const hours=[0,4,8,12,16,20,23].map(h=>'<text x="'+(36+18*h)+'" y="230" text-anchor="middle">'+String(h).padStart(2,'0')+':00</text>').join('')
  const title=bars?'每小时对话轮数':'每小时会话数'
  return '<section><div class="between"><h2>'+title+'</h2><small>'+(bars?'中国标准时间':'按连接开始小时')+'</small></div>'+
    '<svg class="plot" role="img" aria-label="'+title+'" viewBox="0 0 478 240">'+ticks+hours+series+'</svg><small class="legend">'+(bars?'对话轮数':'已完成')+'</small></section>'
}
$('#dashboard-trends').innerHTML=plot(false,[0,0,0,0,0,0,0,0,1,2,1,0,0,1,0,2,1],4)+plot(true,[0,0,0,0,0,0,0,0,4,9,3,0,0,5,0,8,7],12)
const rows=[
  ['6ac88221a95c','lin','已结束','01:08','16:12:32'],
  ['1235071c365a','chen','已结束','02:17','15:08:51'],
  ['03ffbbc845c4','lin','已结束','00:16','15:07:24'],
  ['ee632f7f6d51','defaultUser','已结束','04:41','13:03:25'],
  ['9bc9d9a084a6','mei','失败','00:09','10:26:17'],
  ['55ce2a79161b','chen','已结束','01:03','09:52:59'],
  ['0ca793e2f0bb','defaultUser','已结束','00:24','09:50:18'],
  ['e81b8661ee4f','lin','已结束','02:02','08:49:30']
]
const query=$('#query'), statusFilter=$('#status'), actor=$('#actor'), people=$('#people')
let user=''
if(logs){
  $('#heading').textContent='会话日志'
  $('#filters').prepend($('.search'))
  $('.tabs').scrollLeft=$('.tabs').scrollWidth
}
query.placeholder=logs?'搜索会话 ID 或密钥名称':'搜索会话 ID 或应用'
query.setAttribute('aria-label',query.placeholder)
const output=$('#output')
function results(){
  $('#records').classList.toggle('hold',Boolean(query.value))
  const term=query.value.trim().toLowerCase()
  const matching=rows.filter(([id,name,status])=>
    (!user||name===user) && (!statusFilter.value||statusFilter.value===status) &&
    ('ses_'+id+' '+(logs?(name==='defaultUser'?'演示密钥':''):'纯本地级联')).includes(term))
  $('#reset').hidden=!(query.value||user||statusFilter.value)
  const denied=state==='denied'
  $('#records .between').hidden=denied
  $('#filters').hidden=!logs||denied
  if(state==='loading')output.innerHTML='<div class="message">加载中…</div>'
  else if(denied)output.innerHTML='<div class="message">无权查看会话<a class="btn" href="?view=dashboard">返回仪表盘</a></div>'
  else if(state==='error')output.innerHTML='<div class="message">会话加载失败<button id="retry">重试</button></div>'
  else if(state==='empty'||!matching.length)output.innerHTML='<div class="empty">'+icons.ScrollText+
    (state==='empty'?'暂无会话记录':'没有匹配的会话')+'</div><small>共 0 条</small>'
  else {
    const labels=logs?['会话 ID','用户','状态','时长','开始时间','操作']:['会话 ID','应用','用户','状态','开始时间','结束时间','操作']
    const body=matching.map(([id,name,status,duration,time])=>{
      const start='2026-12-31 '+time
      const end=new Date(Date.parse('2026-12-31T'+time+'Z')+1000*(Number(duration.slice(0,2))*60+Number(duration.slice(3)))).toISOString().slice(0,19).replace('T',' ')
      const badge='<span class="dot '+(status==='失败'?'bad':'off')+'">'+(logs||status==='失败'?status:'已完成')+'</span>'
      const cells=['<code>ses_'+id+'</code>',...(logs?[name,badge,'00:'+duration,start]:['纯本地级联',name,badge,start,end]),'<span class="text">详情</span>']
      return '<tr>'+cells.map((v,i)=>'<td data-col="'+labels[i]+'">'+v+'</td>').join('')+'</tr>'
    }).join('')
    output.innerHTML='<div class="phoneTable"><table><thead><tr>'+labels.map(l=>'<th>'+l+'</th>').join('')+'</tr></thead><tbody>'+body+'</tbody></table></div><small>共 '+matching.length+' 条</small>'
  }
}
let timer
function refresh(){
  clearTimeout(timer)
  if(state==='error'||state==='loading')state='ready'
  output.setAttribute('aria-busy','true')
  timer=setTimeout(()=>{
    results()
    output.removeAttribute('aria-busy')
  },220)
}
query.oninput=refresh
statusFilter.onchange=refresh
document.querySelectorAll('.refresh').forEach(btn=>btn.onclick=refresh)
output.onclick=e=>{if(e.target.id==='retry')refresh()}
$('#reset').onclick=()=>{
  query.value=statusFilter.value=user=''
  actor.firstElementChild.textContent='全部用户'
  query.focus({preventScroll:true})
  refresh()
}
function closeList(focus){
  people.hidden=true
  actor.setAttribute('aria-expanded','false')
  if(focus)actor.focus({preventScroll:true})
}
const users=['',...new Set(rows.map(r=>r[1]))]
function openList(){
  people.innerHTML=users.map(name=>'<div role="option" tabindex="-1" aria-selected="'+(name===user)+'">'+(name||'全部用户')+(user===name?icons.Check:'')+'</div>').join('')
  people.hidden=false
  actor.setAttribute('aria-expanded','true')
  people.children[users.indexOf(user)].focus({preventScroll:true})
}
actor.onclick=()=>people.hidden?openList():closeList(true)
actor.onkeydown=e=>{if(['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();openList()}}
function selectUser(i){
  user=users[i]
  actor.firstElementChild.textContent=user||'全部用户'
  closeList(true)
  refresh()
}
people.onclick=e=>{
  const item=e.target.closest('[role=option]')
  if(item)selectUser([...people.children].indexOf(item))
}
people.onkeydown=e=>{
  const i=[...people.children].indexOf(document.activeElement)
  if(e.key==='Tab'){closeList(true);return}
  e.preventDefault()
  if(e.key==='Escape')closeList(true)
  if(e.key==='Enter'||e.key===' ')selectUser(i)
  const target={ArrowDown:i+1,ArrowUp:i-1,Home:0,End:users.length-1}[e.key]
  if(target!==undefined)people.children[(target+users.length)%users.length].focus()
}
document.addEventListener('pointerdown',e=>{if(!$('#picker').contains(e.target))closeList(false)})
results()
