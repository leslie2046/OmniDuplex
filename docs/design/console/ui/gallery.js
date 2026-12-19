const labels={"firstUse":"仪表盘 · 首次使用","apps":"我的应用","sessions":"仪表盘 · 管理员","providers":"模型供应商","services":"推理服务","personalUsage":"仪表盘 · 普通用户","instance":"推理服务详情 · 模型与 Stage","users":"用户管理","global":"MCP","audit":"审计日志","overview":"快速接入","model":"模型配置","defaults":"会话配置","tools":"工具","keys":"API 密钥","usage":"日志","debug":"Playground","trace":"会话详情","account":"个人账户","guide":"开发文档","notices":"通知","create":"创建应用","settings":"系统设置","limits":"准入与并发","retention":"日志保留","logs":"Stage 日志","discovery":"批量导入模型","schema":"工具测试","empty":"首次使用","loading":"加载中","retry":"加载失败","forbidden":"403 · 无权访问","missing":"404 · 找不到此页面","failure":"500 · 服务暂时出错","expired":"登录过期 · 请重新登录"}

const groups={'登录与准入':['login','pending','disabled'],'个人工作空间':['sessions','personalUsage','firstUse','debug','apps','create','trace'],'应用详情':['overview','model','defaults','tools','keys','usage'],'推理管理':['services','instance','logs','providers'],'系统管理':['users','global','audit'],'账户与帮助':['account','notices','guide']}
Object.assign(labels,{login:'用户名密码 / SSO 登录',pending:'等待审批',disabled:'账号已禁用'})
const overlays={'app-actions':'我的应用 · 更多操作','create-key':'创建密钥','rotate-key':'轮换密钥','revoke-key':'吊销密钥','create-server':'注册 MCP','manage-server':'MCP 服务详情','add-provider':'添加供应商','manage-provider':'供应商连接配置','user-detail':'用户详情','disable-app':'停用应用','enable-app':'恢复应用','audit-event':'审计详情','instance-api':'API 级联 · 服务详情','instance-e2e':'端到端 · 服务详情','stage-health':'Stage 健康','global-tools':'MCP 工具白名单','timeout':'会话超时','turn-cloud':'逐轮追踪 · 云端 MCP','turn-local':'逐轮追踪 · 客户端 Function','turn-failed':'逐轮追踪 · 模型超时','turn-mobile':'逐轮追踪 · 手机','simulation':'Playground · 模拟通话','quick-test':'仪表盘 · 选择调试应用','focus-call':'Playground · 收起配置'}
groups['推理管理'].push('discovery')
groups['系统管理'].splice(2,0,'schema')

groups['系统设置']=['settings','limits','retention']
groups['通用状态']=['empty','loading','retry','forbidden','missing','failure','expired']
Object.assign(overlays,{"key-details":"密钥权限与工具","one-time":"密钥一次性展示","edit-app":"编辑应用","delete-app":"删除应用","tool-result":"工具返回结果","tool-error":"参数校验失败","manual-model":"手动添加模型","provider-balance":"余额查询","import-selection":"批量选择模型","in-use":"模型引用保护","capabilities":"模型能力测试","retention-warning":"缩短保留期限","session-params":"调试参数","function":"注册客户端 Function","tool-calls":"双端工具调用","events":"Realtime 事件","metrics":"性能统计","reconnect":"超时重连"})
const $=s=>document.querySelector(s)
Object.assign(overlays,{'play-turn':'Playground · 逐轮性能瀑布图','play-turn-mobile':'Playground · 逐轮性能（手机深色）'})
groups['操作与异常快照']=Object.keys(overlays)
Object.keys(groups).forEach(g=>$('#group').add(new Option(g,g)))
const original={login:['01-login.html','01'],pending:['02-access.html','02-pending'],disabled:['02-access.html#disabled','02-disabled']}
function draw(){
const dark=document.documentElement.dataset.theme==='dark',size=$('#size').value,q=$('input').value.toLowerCase().trim()
let content=''
for(const [group,arr] of Object.entries(groups)){
if($('#group').selectedIndex&&$('#group').value!==group)continue
let cards=''
for(const key of arr){
const state=overlays[key],title=state||labels[key]
if(![group,title,key].join(' ').toLowerCase().includes(q))continue
const file=(sz,m)=>state?'previews/'+key+'.png':(original[key]?.[1]||'previews/'+key)+'-'+sz+'-'+m+'.png'
const src=file(size,dark?'dark':'light')
const currentScene={trace:'session',usage:'usage',notices:'alerts'}[key]
const dest=currentScene?'session-log-notice-current.html?scene='+currentScene+(dark?'&dark=1':''):key==='firstUse'?'console.html?role=user&new'+(dark?'&dark':'')+'#sessions':key==='personalUsage'?'console.html?role=user'+(dark?'&dark':'')+'#sessions':state?src:original[key]?.[0]?.replace(".html",dark?".html?dark":".html")||'console.html'+(dark?'?dark':'')+'#'+key
if(key==='login'){
  cards+=`<article><a class="cover ${size==='390'?'mobile':''}" href="${dest}"><img src="${src}" loading="lazy" alt="历史登录缩略图（仅 OIDC）"></a><div class="details"><div class="row"><h3>${title}</h3><a class="link" href="${dest}">打开新版原型 ↗</a></div><p>历史缩略图 · 以新版交互原型为准</p><div class="links"><a href="01-login.html">浅色</a><a href="01-login.html?dark">深色</a><a href="01-login.html?state=error">登录失败</a><a href="01-login.html?local=disabled">仅 SSO</a></div></div></article>`
  continue
}
cards+=`<article><a class="cover ${!state&&size==='390'?'mobile':''}" href="${dest}"><img src="${src}" loading="lazy" alt="${title}"></a><div class="details"><div class="row"><h3>${title}</h3><a class="link" href="${dest}">${state?'查看大图':'打开原型'} ↗</a></div>${state?'':`<div class="links">${[1440,390].map(w=>['light','dark'].map(m=>`<a href="${file(w,m)}">${w===390?'手机':'桌面'}${m==='dark'?'深色':'浅色'}</a>`).join('')).join('')}</div>`}</div></article>`
}
if(cards)content+='<section><h2>'+group+'</h2><div class="grid">'+cards+'</div></section>'
}
$('main').innerHTML=content||'<h2>没有匹配的页面</h2>'
}
$('#theme').onclick=()=>{const dark=document.documentElement.dataset.theme!=='dark';document.documentElement.dataset.theme=dark?'dark':'light';$('#theme').textContent=dark?'切换浅色':'切换深色';draw()}
$('input').oninput=draw
$('#group').onchange=$('#size').onchange=()=>{draw();window.scrollTo(0,0)}
draw()
