'use strict'
const $=s=>document.querySelector(s), $$=s=>Array.from(document.querySelectorAll(s))
const pages={
apps:['应用','Blocks'],sessions:['仪表盘','ChartNoAxesCombined'],
providers:['模型供应商','Boxes'],services:['推理服务','Workflow'],instance:['服务详情','Cpu'],users:['用户管理','Users'],global:['MCP','Mcp'],audit:['审计日志','ScrollText'],
overview:['快速接入','CodeXml'],model:['模型配置','BrainCircuit'],defaults:['会话配置','SlidersHorizontal'],tools:['工具','Wrench'],keys:['API 密钥','KeyRound'],usage:['日志','ScrollText'],debug:['Playground','Mic'],trace:['会话详情','Route'],account:['我的账户','UserRound'],guide:['开发文档','BookOpen'],notices:['通知','Bell'],create:['创建应用','Plus']
}
const appTabs=['overview','model','defaults','tools','keys','usage'],personal=['sessions','debug','apps','global'],inference=['services','providers'],admin=['users','audit']
const url=new URL(location.href),themes=document.documentElement.dataset
let isAdmin=url.searchParams.get('role')!=='user',page,active=0,svc=0,period=0,session=0,source='sessions',filter='',modeFilter=0,offset=0,tab=0,mic=false,duration=0,timer,dialogAction,toastId
themes.theme=url.searchParams.has('dark')?'dark':'light'
const e=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;')
const I=(name,size=18)=>name?icons[name].replace('width="18" height="18"',`width="${size}" height="${size}"`):''
const act=(id,text,ic='',style='')=>`<button type="button" data-do="${id}" class="${style}" ${!text?'aria-label="'+(names[id.split(':')[0]]||((id.startsWith('manage:'))?'管理应用':ic))+'"':''}>${I(ic,17)}${text}</button>`
const names={menu:'折叠导航',theme:'切换主题',close:'关闭',more:'应用操作',prev:'上一页',next:'下一页'}
const go=(to,text,ic='',cls='text')=>`<a href="#${to}" class="btn ${cls}">${I(ic,16)}${text}</a>`
const tile=(ic,col='')=>`<span class="ic ${col}">${I(ic,21)}</span>`
const dot=(title,kind='')=>`<span class="dot ${kind}">${e(title)}</span>`
const tag=(text,tint=false)=>`<span class="pill ${tint?'tint':''}">${e(text)}</span>`
const title=(text,action='',desc='')=>`<div class="between"><div><h1>${text}</h1>${desc?`<p class="intro">${desc}</p>`:''}</div>${action}</div>`
const head=(text,action='')=>`<div class="between"><h2>${text}</h2>${action}</div>`
const section=(h,body,action='')=>`<section class="stack">${head(h,action)}${body}</section>`
const line=(left,right='')=>`<div class="between line">${left}${right}</div>`
const info=text=>`<div class="info">${I('Info',16)}<div>${text}</div></div>`
const pair=(key,val)=>`<div><small>${key}</small><b>${val}</b></div>`
const kv=rows=>`<dl>${rows.map(([a,b])=>`<dt>${a}</dt><dd>${b}</dd>`).join('')}</dl>`
const field=(title,inner,hint='')=>`<label class="field"><span>${title}</span>${inner}${hint?`<small>${hint}</small>`:''}</label>`
const input=(id,label,value='',ph='',attrs='')=>field(label,`<input name="${id}" value="${e(value)}" placeholder="${e(ph)}" ${attrs}>`)
const options=(arr,i=0)=>arr.map((t,j)=>`<option value="${j}" ${j===i?'selected':''}>${e(t)}</option>`).join('')
const choose=(id,arr,i=0,label='选择')=>`<select name="${id}" aria-label="${label}">${options(arr,i)}</select>`
const check=(id,label,on=false,disabled=false)=>`<label class="row"><input name="${id}" type="checkbox" ${on?'checked':''} ${disabled?'disabled':''}>${label}</label>`
const fieldSelect=(id,title,arr,i=0)=>field(title,choose(id,arr,i,title))
const blank=(text='没有匹配的记录')=>`<div class="empty">${I('Inbox',28)}<p>${text}</p>${filter||modeFilter||roleFilter||auditDates.range?act('reset','清除筛选','RotateCcw','small'):''}</div>`
const ident=(ico,text,sub='',color='')=>`<div class="ident">${tile(ico,color)}<div><h4>${text}</h4>${sub?`<small>${sub}</small>`:''}</div></div>`
const tabbar=(list,i)=>`<div class="tabs">${list.map((x,j)=>act('tab:'+j,x,'',j===i?'on':'')).join('')}</div>`
const table=(columns,rows)=>rows.length?`<div class="scroll phoneTable"><table><thead><tr>${columns.map(c=>`<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map((x,i)=>`<td data-col="${e(columns[i])}">${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:blank()
function search(hint,modes=[],extra=''){
return `<div class="between"><div class="bar"><label class="search">${I('Search',16)}<input aria-label="${hint}" type="search" name="filter" value="${e(filter)}" placeholder="${hint}"></label>${modes.length?choose('modeFilter',modes,modeFilter,modes[0]):''}</div>${extra}</div>`
}
function matches(str,type,isMode=false){return String(str).toLowerCase().includes(filter.trim().toLowerCase())&&(!modeFilter||(isMode?publicMode(type)===publicModes[modeFilter-1]:type===modeFilter-1))}
function paged(cols,rows,format=r=>r){
if(!rows.length)return blank()
if(offset>=rows.length)offset=0
return table(cols,rows.slice(offset,offset+6).map(format))+`<div class="between"><small>共 ${rows.length} 条</small>${rows.length>6?`<div class="row"><button data-do="prev" aria-label="上一页" ${offset?'':'disabled'}>${I('ChevronLeft',15)}</button>${1+offset/6} / ${Math.ceil(rows.length/6)}<button data-do="next" aria-label="下一页" ${offset+6<rows.length?'':'disabled'}>${I('ChevronRight',15)}</button></div>`:''}</div>`
}
const colors=['','teal','blue','purple','gold']
const modes=['全级联','全级联','端到端','AURA 2'], ids=['cascade','cascade','minicpm-o','aura']
const publicModes=[0,2,3], serviceModes=publicModes
const publicMode=i=>i===1?0:i
const byMode=(a,i)=>publicMode(a.mode)===i
const modelIds=['qwen3.5-9b','qwen3.5-4b','chat-small']
const providers=[{name:'推理网关 · 主站',host:'https://llm.example.com/v1',models:[0,1],enabled:true},{name:'推理网关 · 备用',host:'https://backup.example.com/v1',models:[2],enabled:true}]
const servers=[
['企业知识库','Database','kb',['search','list_docs'],['知识库检索','列出文档']],
['订单服务','Boxes','orders',['lookup','tracking'],['查询订单','查询物流']],
['天气查询','CloudSun','weather',['forecast','current'],['天气预报','实时天气']],
['日程助手','CalendarDays','calendar',['list_events','create_event'],['查询日程','新建日程']],
['公共时间服务','Clock3','clock',['now'],['查询时间']]
].map(([name,icon,id,tools,labels])=>({name,icon,id,tools,labels,enabled:true,host:'https://'+id+'.example.com/mcp',allowed:tools.slice()}))
const toolName=(s,n)=>s.id+'__'+n
let seq=100
const key=(name,prefix)=>({name,prefix:prefix||'demo_'+ ++seq,last:prefix?'今天 14:26':'尚未使用',expires:'2027-03-12',live:true})
const apps=[
['智能客服','Headset','8f3a2b',1,42,['kb__search','orders__lookup']],
['桌面助手','Monitor','2e4b19',0,58,['weather__current','calendar__list_events']],
['多模态助手','AudioLines','3b03af',2,28,[]],
['会议助理','Mic','9ab7fc',0,0,['kb__search']],
['售后回访','Phone','7312bc',1,0,['orders__tracking']],
['设备调试','Bot','538bc7',0,0,[]]
].map(([name,ic,id,mode,count,tools],i)=>({name,ic,id:'app_'+id,mode,count,tools,enabled:i!==5,model:i===4?2:0,keys:i===0?[key('生产环境','od_sk_a8f2'),key('开发测试','od_sk_b372')]:i<4?[key('默认密钥','od_sk_'+id.slice(0,4))]:[],prompt:i===0?'你是语音客服助手。请用简洁、自然的中文回答，优先解决用户当前的问题。':'',temp:'0.7',max:'512',voice:0,override:true}))
apps[0].creator='韩宁'
const users=['周瑶','沈言','林舟','夏川','韩宁','陈琳','宋遥','徐青'].map((n,i)=>({name:n,username:['zhouyao','shenyan','demo_admin','xiachuan','hanning','chenlin','songyao','xuqing'][i],email:['yao','yan','lin.zhou','chuan','ning','lin','song','qing'][i]+'@example.com',role:i===2?'管理员':'普通用户',state:i<2?0:i===5?2:1}))
const demoUserLabel=name=>users.find(u=>u.name===name)?.username||name
const userStates=['待审批','已启用','已禁用']
const audit=[['14:25:12','林舟','更新工具授权','智能客服','成功'],['14:20:05','林舟','批准用户','夏川','成功'],['14:16:53','韩宁','创建应用','个人助理','成功'],['14:12:22','林舟','连接测试','推理网关 · 主站','成功'],['14:08:09','陈琳','访问控制台','已禁用账号','拒绝'],['13:56:42','林舟','轮换密钥','开发测试','成功'],['13:42:05','夏川','添加 MCP 服务','项目日历','成功'],['13:35:19','林舟','修改模型','售后回访','成功']]
const sessions=Array.from({length:15},(_,i)=>{
const a=apps[[0,1,2,0,1,0,2][i%7]]
return {id:'rt_72'+(9431-i*37),a,mode:a.mode,model:a.model,k:i%3===0?a.keys[0]:null,when:['14:26:08','14:15:21','14:08:36','13:52:16','13:39:40','13:35:11','13:21:08','13:08:36','12:58:08','12:39:16','12:31:50','12:19:21','12:06:36','11:52:16','11:39:40'][i],duration:['02:14','08:42','03:51','06:23','05:10'][i%5],lat:[324,348,296,331,319][i%5],status:i<4?'进行中':i===5?'失败':'已结束'}
})
const app=()=>apps[active]
const llm=a=>[ 'Qwen3.5-9B',modelIds[a.model],'MiniCPM-o 4.5','aurateam/AURA_2'][a.mode]
const ready=a=>a.enabled&&(a.mode!==1||providers.some(p=>availableLLMs(p).includes(a.model)))
const activeTools=a=>a.tools.filter(t=>servers.some(s=>s.enabled&&s.allowed.some(n=>toolName(s,n)===t)))
const counts=()=>sessions.filter(r=>r.status==='进行中')
const activeKeys=a=>a.keys.filter(k=>k.live)
const ago=['今天','近 7 天','近 30 天']
let graphId=0
function graph(i=0,big=false){
const id='plot'+ ++graphId
const p=[9,12,11,16,14,13,18,26,24,18,21,15,22,25,29,26,28,37,32,30,35,29,27,23,30,41,37,43,39,36,41,45].map((v,j)=>[j*10,54-(i===2?50-v:v)+Math.sin(j*1.8+i+period)*4+(period?4*Math.cos(j/3+period):0)])
const path='M'+p[0]+p.slice(1).map(([x,y],j)=>' C'+(x-5)+' '+p[j][1]+' '+(x-5)+' '+y+' '+x+' '+y).join('')
return `<svg aria-hidden="true" class="spark" style="color:${['var(--od-wave)','var(--ok)','var(--amber)','var(--blue)'][i%4]}" viewBox="0 0 310 56" preserveAspectRatio="none"><defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".24"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs><path d="${path}V56H0Z" fill="url(#${id})"/><path d="${path}" fill="none" stroke="currentColor" stroke-width="${big?2.5:1.8}" vector-effect="non-scaling-stroke"/></svg>`
}
const chart=(name,i=0)=>section(name,`<div class="chart"><div class="axis">${(i===2?[600,450,300,150,0]:[80,60,40,20,0].map(v=>v*[1,6,27][period])).map(v=>"<span>"+v+"</span>").join("")}</div>${graph(i,true)}</div><div class="between ticks">${[['00:00','04:00','08:00','12:00','14:28'],['12/07','12/09','12/11','12/13'],['11/14','11/24','12/04','12/13']][period].map(s=>`<span>${s}</span>`).join('')}</div>`,tag(ago[period]))
const meters=rows=>`<div class="stack">${rows.map(([n,v,t,start],i)=>`<div class="meter"><span>${n}</span><div class="track"><div style="margin-left:${start||0}%;width:${v}%;color:${['var(--od-wave)','var(--blue)','var(--ok)','var(--violet)','var(--amber)'][i%5]}"></div></div><span>${t}</span></div>`).join('')}</div>`


const pathName='wss://voice.example.com/v1/realtime'
const foot=()=>`<div class="between note"><span>交互原型 · 模拟数据，刷新后重置</span><a href="index.html">返回设计档案 ↗</a></div>`
const appStatus=a=>!a.enabled?dot('已停用','off'):ready(a)?dot('已启用'):dot('模型不可用','bad')
const appChooser=()=>choose('active',apps.map(a=>a.name),active,'切换应用')

function firstApp(label){
 return title(label)+`<section class="hero onboarding"><div><h1>开始第一次通话</h1><p>创建应用并选择推理模式，就能在 Playground 测试语音对话。浏览器调试无需 API 密钥。</p>${go('create','创建应用','Plus','primary')}</div>${wave}</section>`
}
function chooseTestApp(){
 if(!apps.length)return nav('create')
 const selected=apps.findIndex(a=>a.id===usageFilter.appId)
 const index=selected>=0&&ready(apps[selected])?selected:ready(app())?active:apps.findIndex(ready)
 if(index<0)return modal('暂无可调试的应用',info('请先启用应用并确认模型可用。')+go('apps','应用','Blocks','primary'))
 const select=`<select name="testApp">${apps.map((a,i)=>`<option value="${i}" ${i===index?'selected':''} ${ready(a)?'':'disabled'}>${e(a.name)} · ${modes[a.mode]}${ready(a)?'':'（不可用）'}</option>`).join('')}</select>`
 modal('在线调试',field('选择应用',select)+info('Playground 会载入所选应用的模型、会话参数和工具授权。'),v=>{dialog.close();nav('debug/'+v.testApp)},'进入 Playground')
}

function appList(){
if(!apps.length)return firstApp('应用')
const visibles=apps.filter(a=>matches(a.name+a.id+llm(a),a.mode,true))
return title(pages.apps[0],go('create','创建应用','Plus','primary'),'所有已启用用户均可查看和编辑应用配置。保存后对所有用户生效。')+
search('搜索应用名称或 App ID',['全部模式',...publicModes.map(i=>modes[i])],`<small>共 ${visibles.length} 个应用</small>`)+
`<div class="grid tiles">${visibles.map(a=>{
const i=apps.indexOf(a)
return `<div class="card"><div class="between">${ident(a.ic,`<a href="#overview/${i}">${e(a.name)}</a>`,a.id,colors[i%5])}${act('manage:'+i,'','Ellipsis','ghost')}</div><div class="between">${tag(modes[a.mode])}<small>创建者 · ${a.creator||'我'}</small>${appStatus(a)}</div><div class="row muted">${I('BrainCircuit',16)}${e(llm(a))}</div><div class="tileFacts">${pair('今日会话',a.count)}${pair('云端工具',activeTools(a).length)}${pair('有效密钥',activeKeys(a).length)}</div><div class="between rule">${go('overview/'+i,'应用详情','ArrowUpRight')}<div class="row">${a.creator?go('model/'+i,'编辑配置','Pencil','small'):act('toggleApp:'+i,a.enabled?'停用':'启用','Power','small')}${!a.creator&&ready(a)?go('debug/'+i,'调试','Mic','small'):''}</div></div></div>`}).join('')}</div>`+(visibles.length?'':blank())
}
const form=(id,fields,label='保存修改')=>`<form class="stack" data-form="${id}">${fields}<div class="actions"><button class="primary">${I('Check',16)}${label}</button></div></form>`
function modelForm(a){
 return `<div class="stack">${field('推理模式',`<select aria-label="推理模式" name="mode">${publicModes.map(i=>`<option value="${i}" ${i===publicMode(a.mode)?'selected':''}>${modes[i]}</option>`).join('')}</select>`)}<div id="binding">${bindContent(a.mode,a.model,a.asr)}</div></div>`
}
function bindContent(mode,index,asr=''){
 if(mode>1)return info(mode===3?'AURA 2 连接已运行的 AURA Stage 服务，支持语音与文本。':'MiniCPM-o 4.5 由独立实例提供。切换为此模式会移除云端工具授权。')
 const llms=providers.map(p=>availableLLMs(p).length?`<optgroup label="${e(p.name)}">${availableLLMs(p).map(n=>`<option value="${n}" ${mode===1&&n===index?'selected':''}>${e(modelInfo[n].alias)}</option>`).join('')}</optgroup>`:'').join('')
 const unavailable=mode===1&&!providers.some(p=>availableLLMs(p).includes(index))?'<option value="" selected disabled>当前模型不可用，请重新选择</option>':''
 return field('语言模型（LLM）',`<select name="model" required>${unavailable}<option value="local" ${mode===0?'selected':''}>本地 LLM · 服务端配置</option>${llms}</select>`,'选择远程 LLM 会将文本及相关工具上下文发送至供应商。')+
 field('语音识别（ASR）',`<select name="asr"><option value="">本地 ASR · 服务端配置</option><option value="asr-demo" ${asr?'selected':''}>供应商 / ASR（示例）</option></select>`,'选择远程 ASR 会将提交的语音发送至供应商。')
}
function createApp(){
return title('创建应用',go('apps','返回列表','ArrowLeft','small'))+`<div class="split">${section('基本信息',form('create',input('name','应用名称','','例如，智能客服','required maxlength="24"')+input('desc','用途说明','','选填','maxlength="80"')+modelForm({mode:0,model:0}),'创建应用'))}${section('接入步骤',`<div>${line('01　绑定一种推理模式')}${line('02　配置会话和工具')}${line('03　在应用内创建密钥')}${line('04　通过 WebSocket 接入')}</div>`+info('创建应用不会启动新的推理实例。浏览器在线调试无需创建长期密钥。'))}</div>`
}
function appShell(a){
return `<section class="apphead"><div class="between"><div class="ident">${tile(a.ic)}<div><div class="row">${appChooser()}${appStatus(a)}</div><small>${a.id}　·　${modes[a.mode]}　·　${e(llm(a))}</small></div></div><div class="row">${act('manage:'+active,'管理','Settings2')}${a.creator?tag('创建者 · '+a.creator):go('debug/'+active,'在线调试','Mic','primary')}</div></div><div class="tabs">${appTabs.filter(t=>!a.creator||!['keys','usage'].includes(t)).map(t=>`<a ${page===t?'class="on" aria-current="page"':''} href="#${t}">${pages[t][0]}</a>`).join('')}</div></section>`
}
const codeBlock=s=>`<div class="stack tight"><pre class="sample">${e(s)}</pre>${act('copy','复制示例','Copy','small')}</div>`
const functionSample=JSON.stringify({type:'session.update',session:{tools:[{type:'function',name:'open_ticket',description:'打开工单页面',parameters:{type:'object',properties:{},required:[]}}]}},null,2)
const sdkSample=pathName+'\nAuthorization: Bearer <APP_API_KEY>'
function appContent(){
const a=app()
let html=''
if(page==='overview')html=`<div class="split">${section('快速接入',codeBlock(sdkSample)+`<div class="row">${a.creator?'':go('keys','管理应用密钥','KeyRound','small')}${go('guide','查看接入文档','BookOpen')}</div>`)}${section('应用信息',kv([['App ID',a.id],['调用标识',ids[a.mode]],['云端工具',activeTools(a).length+' 项'],['有效密钥',activeKeys(a).length+' 把'],['用途',e(a.desc||'未填写')]]))}</div>`
if(page==='model')html=`<div class="split">${section('推理服务',form('model',modelForm(a)+info('修改只影响新会话。已建立的连接继续使用原模型。'),'保存模型配置'))}${section('当前生效配置',kv([['推理模式',modes[a.mode]],['服务标识',ids[a.mode]],['模型',e(llm(a))],['活动会话',counts().filter(s=>s.a===a).length+' 路']])+`<p>每个应用绑定一个模式。切换模式前，请确认客户端支持目标服务的会话参数。</p>`)}</div>`
if(page==='defaults')html=`<div class="split">${section('会话默认值',form('defaults',field('系统提示词',`<textarea name="prompt" placeholder="留空使用运行时默认值">${e(a.prompt)}</textarea>`)+(a.mode!==2?`<div class="grid two">${input('temp','Temperature',a.temp,'默认','type="number" step=".1" min="0" max="2"')}${input('max','最大输出 Token',a.max,'默认','type="number" min="1"')}${fieldSelect('voice','音色',['Vivian','使用服务默认音色'],a.voice)}${fieldSelect('interrupt','打断策略',['允许打断','只听不打断'],a.interrupt||0)}</div>`:'')+check('override','允许客户端覆盖这些默认值',a.override),'保存默认值'))}${section('参数优先级',line('01　客户端会话参数')+line('02　应用默认值')+line('03　推理服务默认值')+info('服务端限制始终生效。连接初始化后，只有模型支持的参数可动态更新。'))}</div>`
if(page==='tools')html=a.mode===2?section('工具能力',info('当前端到端部署未开放工具。请使用支持工具调用的级联服务。')):`<div class="split">${section('云端 MCP 工具',form('tools','<p>从全局目录勾选工具，同一应用的所有密钥共享授权。</p>'+(servers.filter(s=>s.allowed.length&&(s.enabled||refs(s).includes(a))).map(s=>`<div class="inset"><div class="between line shade"><div class="row">${I(s.icon)}<b>${e(s.name)}</b></div>${s.enabled?tag(s.allowed.length+' 项'):dot('服务已停用','off')}</div>${s.tools.map((n,j)=>s.allowed.includes(n)&&(s.enabled||a.tools.includes(toolName(s,n)))?`<label class="ident line"><input type="checkbox" name="tool" value="${e(toolName(s,n))}" ${a.tools.includes(toolName(s,n))?'checked':''}><div>${e(s.labels[j])}<br><small class="mono">${e(toolName(s,n))}</small></div></label>`:'').join('')}</div>`).join('')||blank('暂无可选工具，请联系管理员开放 MCP 工具。'))+info('新增授权在新会话中生效，撤销后立即禁止再次调用。'),'保存授权'))}${section('客户端 Function','<p>在首次 session.update 注册函数，由当前客户端执行并回传结果。断开后清除。</p>'+codeBlock(functionSample)+info('注册名称不能与云端工具重复。客户端无需接触云端 MCP 凭证。'))}</div>`
if(page==='keys')html=section('应用密钥',info('仅能调用当前应用。原文只在创建时展示一次，列表只显示前缀。')+search('搜索名称或前缀',['全部状态','有效','已吊销'])+paged(['用途','密钥前缀','状态','到期日期','最近使用','操作'],a.keys.filter(k=>matches(k.name+k.prefix,k.live?0:1)).map(k=>[act('xkey:'+a.keys.indexOf(k),e(k.name),'','text'),`<code>${k.prefix}…</code>`,k.live?dot('有效'):dot('已吊销','off'),e(k.expires),k.last,k.live?`<div class="row">${act('rotate:'+a.keys.indexOf(k),'轮换','','text')}${act('revoke:'+active+':'+a.keys.indexOf(k),'吊销','','text danger')}</div>`:'—'])),act('newkey','创建密钥','Plus','primary'))
if(page==='usage')html=appLogs(a)
return appShell(a)+html
}


const firstAudio=[324,482,296,311]
const foreign=[{name:'个人助理',owner:'韩宁',id:'app_7a2813',enabled:true,mode:0,keys:[key('办公终端','od_sk_f273')],tools:[]},{name:'项目日历',owner:'夏川',id:'app_9b4261',enabled:true,mode:1,model:0,keys:[key('测试','od_sk_2c41')],tools:[]}]

const extraSessions=foreign.map((a,i)=>({a,id:'rt_73'+(2086-i*71),when:i?'14:19:52':'14:27:35',mode:a.mode,model:a.model,duration:i?'06:11':'00:47',status:'进行中',lat:firstAudio[a.mode],k:a.keys[0]}))
const allConnections=()=>[...counts(),...extraSessions.filter(s=>s.status==='进行中')]
function sessionTable(list,globalView=false){
 return paged(['会话 ID',globalView?'应用 / 所有人':'应用','接入方式','状态','时长','首音延迟','开始时间',''],list,s=>[
 `<code>${s.id}</code>`,e(s.a.name)+(globalView?'<br><small>'+e(demoUserLabel(s.a.owner||'林舟'))+'</small>':''),
 globalView?(s.k?'SDK':'WebUI'):e(s.k?.name||'WebUI'),dot(s.status,s.status==='失败'?'bad':s.status==='进行中'?'':'off'),s.duration,s.status==='失败'?'—':s.lat+' ms',globalView||page==='usage'?s.date.slice(5)+' '+s.when:s.when,
 act('trace:'+s.row,'详情','ChevronRight','text')])
}
function appLogs(a){
 const states=['进行中','已结束','失败']
 const rows=orderedData.filter(s=>s.a===a&&matches([s.id,s.k?.name||'WebUI',s.when,s.date,llm(s)].join(' '),states.indexOf(s.status)))
 return section('会话日志',search('会话 ID、密钥、模型或时间',['全部状态',...states])+sessionTable(rows))
}

// The offline archive uses the same fixed calendar as its home page.
const demoDate='2026-12-13'
const dayAt=n=>new Date(Date.parse(demoDate)-n*86400000).toISOString().slice(0,10)
const usageDefaults=()=>({appId:'',range:0,start:demoDate,end:demoDate})
let usageFilter=usageDefaults()
const sessionData=[...sessions,...extraSessions]
const two=n=>String(n).padStart(2,'0')
const clockText=t=>two(Math.floor(t/60))+':'+two(t%60)
sessionData.forEach((s,i)=>{s.row=i;s.date=demoDate})
// Keep recent live sessions intact and fill the archive with repeatable history.
for(let day=0;day<30;day++){
 const date=dayAt(day)
 const owners=everyone()
 owners.forEach((a,index)=>{
 const total=(a.owner?[410,308][index-apps.length]:a.count)
 const size=day?Math.round(total*(.66+.55*Math.abs(Math.sin(day*1.7+index)))):total-sessionData.filter(s=>s.a===a).length
 for(let i=0;i<size;i++){
 const seed=i*83+day*163+index*73
 const minute=Math.floor((day?1440:864)*Math.pow((i+.5)/size,.69)*(1+.024*Math.sin(34*(i+.5)/size)))
 const time=clockText(Math.min(day?1439:863,minute))+':'+two(seed%60)
 const row=sessionData.length
 sessionData.push({a,row,id:'rt_'+(840000+row),mode:a.mode,model:a.model,date,when:time,k:i%3?a.keys[0]:null,duration:clockText(60+seed%241),lat:firstAudio[a.mode]+seed%97-48,status:seed%127===11?'失败':'已结束'})
 }
 })
}
if(url.searchParams.has('new'))apps.length=0
const orderedData=sessionData.slice().sort((a,b)=>b.date.localeCompare(a.date)||b.when.localeCompare(a.when))
function usageControls(visible){
 const f=usageFilter
 return `<div class="usageFilters"><select aria-label="筛选应用" name="usageApp"><option value="">全部应用</option>${visible.map(a=>`<option value="${e(a.id)}" ${f.appId===a.id?'selected':''}>${e(a.name)}${a.owner?' · '+e(demoUserLabel(a.owner)):''}</option>`).join('')}</select>${choose('period',[...ago,'自定义时间'],f.range,'时间范围')}${f.range===3?act('editUsageDates','修改日期','CalendarDays','text'):''}${f.appId||f.range?act('clearUsage','重置','RotateCcw','text'):''}</div>`
}
function customDates(f=usageFilter){
 modal('自定义时间范围',input('start','开始日期',f.start,'',`type="date" max="${demoDate}" required`)+input('end','结束日期',f.end,'',`type="date" max="${demoDate}" required`)+info('包含开始和结束当天。演示数据覆盖 2026-11-14 至 2026-12-13。'),v=>{
 if(v.start>v.end)return '结束日期不能早于开始日期'
 Object.assign(f,{start:v.start,end:v.end,range:3});offset=0;dialog.close();render()
 },'应用')
}
function usageMetrics(rows){
 const good=rows.filter(s=>s.status!=='失败')
 const seconds=rows.reduce((sum,s)=>{const [m,t]=s.duration.split(':');return sum+60*Number(m)+Number(t)},0)
 return [rows.length,Math.round(seconds/60),good.length?Math.round(good.reduce((sum,s)=>sum+s.lat,0)/good.length):null,rows.length?Math.round(1000*good.length/rows.length)/10:null]
}
function usagePlot(values,big=false,limit=0){
 const max=limit||Math.max(...values,1)
 const points=values.map((v,i)=>`${310*i/(values.length-1)},${54-v/max*51}`).join(' ')
 return `<svg class="spark" aria-hidden="true" style="color:var(--od-wave)" viewBox="0 0 310 56" preserveAspectRatio="none"><polygon points="0,56 ${points} 310,56" fill="currentColor" opacity=".08"/><polyline points="${points}" stroke="currentColor" fill="none" stroke-width="${big?2.5:1.8}" stroke-linejoin="round" vector-effect="non-scaling-stroke"/></svg>`
}

let hourlyUsage=[]
const formatted=n=>n==null?'—':n.toLocaleString('zh-CN')
function hourlyPanel(field,title,unit){
 const data=hourlyUsage.map(b=>b[field])
 const max=4*Math.ceil(Math.max(...data,1)/4)
 const labels=Array.from({length:5},(_,i)=>{
 const tick=hourlyUsage[Math.round((data.length-1)*i/4)].label
 return data.length>24?tick.slice(0,5):tick.slice(-5)
 })
 const last=hourlyUsage.at(-1)
 const plot=`<div class="chart hourPlot" data-field="${field}">
 <div class="axis">${[4,3,2,1,0].map(n=>`<span>${max*n/4}</span>`).join('')}</div>
 ${usagePlot(data,true,max)}<i></i><input type="range" min="0" max="${data.length-1}" value="${data.length-1}" aria-label="${title}" aria-valuetext="${last.label} ${last[field]} ${unit}"></div>
 <div class="between ticks">${labels.map(l=>`<span>${l}</span>`).join('')}</div>`
 return section(title,plot,`<output data-hour="${field}" data-unit="${unit}">${last.label}　<b>${last[field]} ${unit}</b></output>`)
}
function selectHour(index){
 const bin=hourlyUsage[index]
 if(!bin)return
 for(const plot of document.querySelectorAll('.hourPlot')){
 const key=plot.dataset.field,out=$(`[data-hour="${key}"]`),input=plot.querySelector('input')
 out.innerHTML=`${bin.label}　<b>${bin[key]} ${out.dataset.unit}</b>`
 input.value=index
 input.setAttribute('aria-valuetext',out.textContent)
 plot.style.setProperty('--cursor',100*index/(hourlyUsage.length-1)+'%')
 }
}
document.addEventListener('input',ev=>{if(ev.target.closest('.hourPlot'))selectHour(+ev.target.value)})
document.addEventListener('pointermove',ev=>{
 const plot=ev.target.closest('.hourPlot')
 if(!plot||ev.pointerType==='touch')return
 const r=plot.getBoundingClientRect()
 selectHour(Math.round((ev.clientX-r.left)/r.width*(hourlyUsage.length-1)))
})

function usage(){
 if(!apps.length&&(!isAdmin||url.searchParams.has('new')))return firstApp('仪表盘')
 const visible=isAdmin?everyone():apps
 const f=usageFilter
 if(!visible.some(a=>a.id===f.appId))f.appId=''
 const rows=orderedData.filter(s=>visible.includes(s.a)&&(!f.appId||s.a.id===f.appId)&&s.date>=f.start&&s.date<=f.end)

 // Session counts use connection time. Attribute each turn to its own start hour.
 const start=Date.parse(f.start<dayAt(29)?dayAt(29):f.start)
 const until=Date.parse(f.end)+(f.end===demoDate?15:24)*3600000
 hourlyUsage=Array.from({length:Math.max(0,(until-start)/3600000)},(_,n)=>{
 const iso=new Date(start+n*3600000).toISOString()
 return {label:iso.slice(5,10).replace('-','/')+' '+iso.slice(11,16),sessions:0,turns:0,input:0,output:0}
 })
 for(const s of orderedData){
 if(!visible.includes(s.a)||(f.appId&&f.appId!==s.a.id)||s.date>f.end)continue
 const seconds=(Date.parse(s.date)-start)/1000+Number(s.when.slice(0,2))*3600+Number(s.when.slice(3,5))*60+Number(s.when.slice(-2))
 const bin=hourlyUsage[Math.floor(seconds/3600)]
 if(bin)bin.sessions++
 if(seconds< -3600)continue
 for(const t of turnUsage(s)){
 const hour=hourlyUsage[Math.floor((seconds+t.at)/3600)]
 if(hour){hour.turns++;hour.input+=t.input;hour.output+=t.output}
 }
 }
 const total=k=>hourlyUsage.reduce((sum,h)=>sum+h[k],0)
 const input=total('input'),output=total('output'),tokens=input+output
 const metrics=usageMetrics(rows)
 const fields=[['会话数','次',metrics[0]],['轮次数','轮',total('turns')],['Token 用量','',tokens],['通话时长','分钟',metrics[1]],['平均首音延迟','ms',metrics[2]],['连接成功率','%',metrics[3]]]
 const cards=`<div class="usageStats">${fields.map(([name,unit,value])=>`<section class="kpi"><small>${name}</small><div class="num">${formatted(value)} <sub>${unit}</sub></div></section>`).join('')}</div>`
 const distribution=[['输入 Token',input],['输出 Token',output]].map(([name,n])=>[name,100*n/(tokens||1),formatted(n)])
 const trends=!hourlyUsage.length?'':`<div class="grid two hourly">${hourlyPanel('sessions','每小时会话数','次')}${hourlyPanel('turns','每小时轮次数','轮')}</div>`

 let cumulative=0
 const mix=publicModes.map(i=>{
 const before=Math.round(cumulative)
 cumulative+=100*rows.filter(s=>byMode(s,i)).length/(rows.length||1)
 const percent=Math.round(cumulative)-before
 return [modes[i],percent,percent+'%']
 })
 const charts=rows.length||total('turns')?trends+`<div class="grid two">${section('用量分布',meters(mix)+'<p>按推理模式统计会话占比。</p>')}${section('Token 明细',`<div class="tokens">${meters(distribution)}</div><p>输入与输出合计 ${formatted(tokens)} Token。</p>`)}</div>`:blank('所选应用和时间范围内暂无会话')
 const records=rows.filter(s=>matches([s.id,s.a.name,demoUserLabel(s.a.owner||'林舟'),s.a.owner||'林舟',s.a.owner?'':s.k?.name,llm(s),s.when,s.date].join(' '),s.mode,true))
 return title('仪表盘',`<div class="row dashActions">${go('create','创建应用','Plus','')}${act('testApp','在线调试','Mic','primary')}</div>`)+`<div class="between dashFilter"><h2>会话与用量</h2>${usageControls(visible)}</div>`+cards+charts+section('会话记录',search('会话 ID、应用、模型或时间',['全部模式',...publicModes.map(i=>modes[i])])+sessionTable(records,true))
}

const refs=s=>apps.filter(a=>a.tools.some(n=>n.startsWith(s.id+'__')))
const bindings=p=>everyone().filter(a=>a.mode===1&&p.models.includes(a.model))
function mcp(){
const list=servers.filter(s=>matches([s.name,s.id,...s.tools,...s.labels].join(' '),Number(!s.enabled)))
return title('MCP',isAdmin?act('addServer','注册 MCP 服务','Plus','primary'):'','所有已启用用户均可编辑服务名称和开放工具。更改会影响引用此服务的应用。')+search('搜索服务或工具',['全部状态','已启用','已停用'])+
(list.length?`<div class="grid tiles">${list.map(s=>{const i=servers.indexOf(s)
return `<div class="card"><div class="between">${ident(s.icon,e(s.name),e(s.id),colors[i%5])}${s.enabled?dot('已启用'):dot('已停用','off')}</div><small>${e(s.host)}</small><div class="row">${s.allowed.map(n=>tag(n)).join('')||'未开放工具'}</div><div class="between rule"><small>${s.allowed.length} 个工具 · ${refs(s).length} 个应用</small>${act('server:'+i,'管理服务','ChevronRight','text')}</div></div>`}).join('')}</div>`:blank())+info('服务凭证仅在服务端使用。客户端 Function 由客户端按会话注册，无需在这里创建。')
}
const stageRows=i=>i===3?[['AURA Head','AURA 2',311,'GPU 3']]:i===2?[['端到端','MiniCPM-o 4.5',279,'GPU 2']]:[['ASR','Qwen3-ASR-1.7B',54,'GPU '+i],['Judge','Qwen3.5-4B',27,'GPU '+i],['LLM','应用绑定（本地或供应商）',129,'随来源'],['Talker','Qwen3-TTS',66,'GPU '+i],['Code2Wav','音频解码',24,'GPU '+i]]
const servicePicker=()=>`<select name="svc" aria-label="推理服务">${serviceModes.map(i=>`<option value="${i}" ${i===svc?'selected':''}>${modes[i]}</option>`).join('')}</select>`

const byService=i=>allConnections().filter(s=>byMode(s,i)).length
function servicePage(){
 const cards=serviceModes.map(i=>`<section class="stack">
 <div class="between">${ident(['Cpu','Cloud','AudioLines','Mic'][i],modes[i],ids[i])}${dot('在线')}</div>
 <div class="tileFacts">${pair('活动会话',byService(i)+' 路')}${pair('平均首音',firstAudio[i]+' ms')}${pair('Stage',stageRows(i).length)}</div>
 <div class="between rule"><small>${everyone().filter(a=>byMode(a,i)).length} 个应用绑定</small>${go('instance/'+i,'服务详情','ChevronRight')}</div></section>`).join('')
 return title('推理服务',act('models','查看 /v1/models','CodeXml','small'),'每种模式部署一个实例。打开服务详情查看加载模型、阶段性能和日志。')+
 `<div class="grid">${cards}</div>`+section('统一接入地址',codeBlock(pathName)+info('应用密钥或短期票据决定推理服务。显式传入 model 时，须与应用绑定一致。'),tag('WSS / 443'))+
 section('运行性能',table(['推理服务','平均首音','首音 P95','请求错误率','运行阶段',''],serviceModes.map(i=>[modes[i],firstAudio[i]+' ms',[542,675,489,507][i]+' ms',[0.6,1.2,0.5,0.5][i]+'%',dot(stageRows(i).length+' / '+stageRows(i).length+' 正常'),go('instance/'+i,'模型与 Stage','Cpu')])),tag('今天'))
}
function instancePage(){
 const list=stageRows(svc)
 const stages=table(['阶段','模型 / 进程','资源','平均耗时','P95','健康','操作'],list.map(([n,m,t,g],i)=>[n,m,g,t+' ms',Math.round(t*1.65)+' ms',dot('正常'),`<div class="row">${act('stage:'+i,'详情','','text')}${act('xlogs:'+i,'日志','','text')}</div>`]))
 const chain=list.map(([n])=>`<b>${n}</b>`).join(I('ArrowRight',15))
 const modelNote=svc===0?info('同一全级联入口按应用绑定选择本地或供应商 LLM、ASR。')+kv([['已引用供应商',providers.filter(p=>everyone().some(a=>a.mode===1&&p.models.includes(a.model))).map(p=>e(p.name)).join('、')||'暂无']])+go('providers','模型供应商','Cloud'):info('模型与资源随部署固定。这里展示当前实例实际加载的配置。')
 return title(modes[svc],servicePicker(),ids[svc]+'　·　单实例部署')+
 `<div class="split">${chart('服务端延迟趋势 · ms',2)}${section('实例状态',kv([['运行状态',dot('在线')],['活动会话',byService(svc)+' 路'],['平均首音',firstAudio[svc]+' ms'],['运行阶段',list.length+' / '+list.length],['采样时间','14:28:22']]),go('services','全部服务','ArrowLeft'))}</div>`+
 section('模型与 Stage',`<div class="bar">${chain}</div>`+stages+modelNote,tag('只读',true))+
 section('接入示例',codeBlock(pathName+'?model='+ids[svc])+`<small>各阶段可能并行执行，耗时之和不等于客户端首音延迟。</small>`,tag('WSS / 443'))
}

function everyone(){return [...apps,...foreign]}
function userPage(){
return title('用户管理',tag(users.filter(u=>!u.state).length+' 人等待审批',true),+config.approval?'通过 OIDC 登录的新用户自动启用为普通用户。':'通过 OIDC 登录的新用户需要管理员批准。')+section('平台用户',search('搜索用户名、姓名或邮箱',['全部状态',...userStates],adminFilters())+paged(['用户','角色','账号状态','应用数','操作'],users.filter(u=>matches(u.username+' '+u.name+' '+u.email,u.state)&&(!roleFilter||u.role===roleLabels[roleFilter])).map(u=>{const i=users.indexOf(u);return [ident('UserRound',u.username,u.email,colors[i%5]),u.role,dot(userStates[u.state],['wait','','off'][u.state]),everyone().filter(a=>(a.owner||'林舟')===u.name).length,`<div class="row">${u.state===0?act('approve:'+i,'批准','Check','primary small'):''}${act('user:'+i,'管理','ChevronRight','text')}</div>`]})))+info('角色变更后需要重新登录。平台至少保留一位启用的管理员。')
}

const roleLabels=['全部角色','管理员','普通用户']
const auditDefaults=()=>({start:demoDate,end:demoDate,range:0})
let roleFilter=0,auditDates=auditDefaults()
const auditChanges=[
 ['1 项工具','2 项工具'],['待审批','已启用'],['未创建','已创建'],null,null,
 ['旧密钥有效','旧密钥已吊销，新密钥已生效'],['未注册','已注册'],['Qwen3.5 · 4B','Qwen3.5 · 9B']
]
audit.forEach((record,i)=>{
 record.date=demoDate
 record.change=auditChanges[i]
})
for(const [days,event,target,before,after] of [
 [1,'调整角色','夏川','管理员','普通用户'],
 [4,'停用应用','开发测试','已启用','已停用'],
 [12,'修改日志保留','会话记录','14 天','30 天'],
 [29,'更新全局并发','平台','16 路','32 路']
]){
 const row=['10:15:00','林舟',event,target,'成功']
 row.date=dayAt(days)
 row.change=[before,after]
 audit.push(row)
}
const auditStamp=r=>(r.date||demoDate)+' '+r[0]
function adminFilters(){
 const isUsers=page==='users'
 const f=auditDates
 const periodLabel='自定义日期'
 const selection=isUsers?choose('roleFilter',roleLabels,roleFilter,'平台角色'):
   choose('auditPeriod',['今天','近 7 天','近 30 天',periodLabel],f.range,'审计时间范围')
 return `<div class="bar adminFilters">${selection}${!isUsers&&f.range===3?act('editAuditDates','修改日期','CalendarDays','text'):''}${filter||modeFilter||roleFilter||f.range?act('reset','重置','RotateCcw','text'):''}</div>`
}
function auditPage(){
 const f=auditDates
 const rows=audit.filter(r=>(r.date||demoDate)>=f.start&&(r.date||demoDate)<=f.end&&matches(r.slice(1,4).join(' ')+' '+demoUserLabel(r[1])+' '+demoUserLabel(r[3]),Number(r[4]==='拒绝')))
 return title('审计日志','','记录账号、应用、接入凭证和平台配置变更。')+
 section('操作记录',search('操作者、操作或目标',['全部结果','成功','拒绝'],adminFilters())+
 paged(['时间','操作者','操作','目标','结果',''],rows.map(r=>[
 auditStamp(r),e(demoUserLabel(r[1])),e(r[2]),e(demoUserLabel(r[3])),dot(r[4],r[4]==='成功'?'':'bad'),act('audit:'+audit.indexOf(r),'详情','ChevronRight','text')
 ])),tag(f.start===f.end?f.start:`${f.start} 至 ${f.end}`))
}
function auditDetail(i){
 const r=audit[i]
 const [,name,event,target,result,note]=r
 const changes=r.change?kv([['变更前',e(r.change[0])],['变更后',e(r.change[1])]]):
   info(result==='拒绝'?'操作被拒绝，未变更数据。':'此记录没有可展示的字段差异。')
 return drawer('审计详情',kv([['时间',auditStamp(r)],['操作者',e(demoUserLabel(name))],['操作',e(event)],['对象',e(demoUserLabel(target))],['结果',result],['请求 ID','req_7a'+(5000+audit.length-i)],['说明',e(note||'—')]])+head('变更摘要')+changes+info('仅显示可公开的字段，密钥与凭据原文已隐藏。'))
}

const issues={
 sessions:['统计加载失败','本次查询超时。重试后将使用当前的应用和时间范围。','重新查询','ChartNoAxesCombined'],
 debug:['麦克风不可用','浏览器没有麦克风权限。允许访问后重试，或使用文字测试。','重新检测','MicOff'],
 providers:['供应商验证失败','vLLM 未通过连接验证。已保存的模型目录保持不变。请检查地址和凭据。','重试验证','Plug'],
 global:['MCP 服务连接超时','暂时无法同步工具列表。已保存的授权保持不变。','重新连接','CloudOff'],
 services:['推理服务状态未知','无法读取实例心跳，暂时无法判断服务是否可用。','刷新状态','ServerCrash'],
 keys:['密钥创建失败','请求未提交，没有生成新密钥。请返回密钥列表后重新创建。','返回密钥列表','KeyRound'],
 usage:['日志读取失败','当前应用的日志请求超时，已保留应用选择。','重新加载','History'],
 users:['审批状态已更新','另一位管理员刚刚处理了审批请求。请刷新列表后确认账号状态。','刷新列表','Users'],
 audit:['审计日志读取失败','查询超时，重试会保留当前筛选条件。','重新查询','ScrollText']
}
let previewIssue=url.searchParams.get('issue')
function issuePage(){
 const [label,detail,retry,icon]=issues[page]
 const extra=page==='debug'?act('recoverText','文字测试','Terminal','small'):page==='providers'?act('recoverConfig','检查连接配置','Settings2','small'):''
 const controls=page==='sessions'?usageControls(isAdmin?everyone():apps):page==='audit'?search('操作者、操作或目标',['全部结果','成功','拒绝'],adminFilters()):''
 return title(pages[page][0],tag('异常演示'))+`<section class="stack">${controls}<div class="issueState" role="alert">
 ${I(icon,32)}<h2>${label}</h2><p>${detail}</p><div class="row">${act('recover',retry,'RotateCcw','primary')}${extra}</div>
 </div></section>`
}
function recoverIssue(cmd){
 previewIssue=null
 const next=new URL(location.href)
 next.searchParams.delete('issue')
 history.replaceState(null,'',next.href)
 render()
 if(cmd==='recoverConfig')return onAction('pvConfig:0')
 if(cmd==='recoverText'&&ready(app())){
   toggleMic()
   lab.muted=true
   render()
   return $('main [name=msg]')?.focus()
 }
 toast('已恢复演示页面')
}

const demoUsername=()=>isAdmin?'demo_admin':'demo_user'
function account(){
return `<section class="stack accountProfile">${I('ShieldCheck',32)}<h1>我的账户</h1>${kv([['用户名',demoUsername()],['邮箱','user@example.com'],['平台角色',isAdmin?'管理员':'普通用户']])}</section>`
}
function guide(){
return title('开发文档',appChooser())+`<div class="split"><div class="stack">${section('01　选择应用','<p>在「应用」绑定推理服务和模型。使用 SDK 时，请在应用详情创建密钥。浏览器调试使用短期票据。</p>'+go('keys','管理当前应用密钥','KeyRound','small'))}${section('02　连接 Realtime',codeBlock(sdkSample)+info('这是目标接口示例。凭证只随认证请求发送。显式提供 model 时须匹配应用的 '+ids[app().mode]+'。'))}${section('03　注册客户端 Function',codeBlock(functionSample)+'<p>按 call_id 回传 function_call_output。云端 MCP 由服务端统一处理。</p>')}</div>${section('当前应用',kv([['名称',e(app().name)],['模式',modes[app().mode]],['可用密钥',activeKeys(app()).length+' 把']])+go('debug','在线调试','Mic','primary'))}</div>`
}
const screens={apps:appList,create:createApp,global:mcp,services:servicePage,providers:()=>providerPage(),sessions:()=>usage(),debug:()=>playground(),trace:()=>trace(),instance:instancePage,users:userPage,audit:auditPage,account,guide,notices:()=>title('通知')+section('告警中心',`<p>通知入口只跳转告警中心，不提供独立内容。</p><a class="btn" href="session-log-notice-current.html?scene=alerts&role=${isAdmin?'admin':'user'}">前往告警中心</a>`)}
const dialog=$('dialog')
function toast(msg){clearTimeout(toastId);$('#toast').textContent=msg;$('#toast').hidden=false;toastId=setTimeout(()=>$('#toast').hidden=true,2700)}
function nav(hash){
if(location.hash==='#'+hash)route()
else location.hash=hash
}
function route(){
let [id,num]=location.hash.slice(1).split('/')
if(id==='platform')id='sessions'
if(id==='ops'||id==='home')id='sessions'
if(id==='playground')id='debug'
if(id==='stages')id='instance'
if(id==='mcp')id='global'
page=Object.hasOwn(pages,id)?id:id?'missing':'sessions'
if(!isAdmin&&((page==='trace'&&sessionData[session]?.a.owner)||[...admin,...inference].includes(parents[page]||page)))page='forbidden'
if(page==='logs'&&num!==undefined){
 const [service,stage]=num.split('-').map(Number)
 if(serviceModes.includes(publicMode(service))&&stageRows(publicMode(service))[stage]){svc=publicMode(service);stageIndex=stage}
 else page='missing'
}else if(page==='instance'&&num!==undefined){
 if(serviceModes.includes(publicMode(+num)))svc=publicMode(+num)
 else page='missing'
}else if(num!==undefined&&apps[Number(num)])active=Number(num)
else if(num!==undefined&&(appTabs.includes(page)||page==='debug'))page='missing'
if(!apps[active])active=0
if(apps[active]?.creator&&['keys','usage'].includes(page))page='forbidden'
if(page==='debug'&&num===undefined&&apps.length&&!ready(app()))active=Math.max(0,apps.findIndex(ready))
if((appTabs.includes(page)||page==='guide')&&!apps.length)page='apps'
roleFilter=0;auditDates=auditDefaults()
resetCatalog();dialog.close();document.body.classList.remove('fold')
filter='';modeFilter=offset=tab=period=0;mic=false;clearInterval(timer);resetExtra()
render();window.scrollTo(0,0)
}
function render(){
const group=appTabs.includes(page)||page==='create'?'apps':page==='trace'?'sessions':parents[page]||page
const links=arr=>arr.map(k=>`<a class="navlink ${group===k?'on':''}" href="#${k}">${I(pages[k][1])}${pages[k][0]}</a>`).join('')
$('aside').innerHTML=`<a href="#sessions" class="brand"><i>${I(marks[config.logo],26)}</i>${e(config.site)}</a><small>个人</small>${links(personal)}${isAdmin?`<small>推理管理</small>${links(inference)}<small>系统管理</small>${links(admin)}`:''}<footer>${links(['guide'])}</footer>`
const label=pages[page][0]
document.title=label+' · '+config.site
$('header').innerHTML=`<div class="row crumb">${act('menu','','PanelLeft','ghost')}<span class="sep"></span><small>${admin.includes(group)?'系统管理':inference.includes(group)?'推理管理':'个人'}　›</small>${group===page?'':`<a href="#${group}">${pages[group][0]}　›</a>`}${label}</div><div class="row">${act('theme','',themes.theme==='dark'?'Sun':'Moon','ghost')}${'<a class="btn ghost" aria-label="通知" href="session-log-notice-current.html?scene=alerts&role='+(isAdmin?'admin':'user')+'">'+I('Bell')+'</a>'}<span class="sep"></span>${act('account','<span class="avatar">'+I('UserRound',18)+'</span><span class="userInfo"><span class="accountId">'+demoUsername()+'</span>　<small>'+(isAdmin?'管理员':'普通用户')+'</small></span>'+I('ChevronDown',14),'','ghost')}</div>`
$('main').innerHTML=(previewIssue===page&&Object.hasOwn(issues,page)?issuePage():appTabs.includes(page)?appContent():screens[page]())+foot()
const chosen=$('.pvRail button[aria-pressed=true]')
if(chosen){const rail=chosen.parentNode;rail.scrollLeft=chosen.offsetLeft-rail.offsetLeft;rail.scrollTop=Math.max(0,chosen.offsetTop-rail.offsetTop-rail.clientHeight+chosen.offsetHeight)}
const selected=$('.tabs .on')
if(selected)selected.parentNode.scrollLeft=selected.offsetLeft-selected.parentNode.offsetLeft-10
}
function modal(t,body,action=null,caption='确定',danger=false,drawer=false){
dialogAction=action
odDialog(dialog,{title:t,content:body,submit:action?caption:'',danger,drawer})
}
const drawer=(t,content)=>modal(t,content,null,'',false,true)
function commit(what,target,note=''){
audit.unshift([new Date().toTimeString().slice(0,8),'林舟',what,target,'成功',note])
dialog.close();render();toast(what+' · 已在预览中更新')
}
function confirmAction(t,description,run,reason=false){
modal(t,info(description)+(reason?input('reason','操作原因','','请说明原因','required maxlength="100"'):''),f=>run(f.reason),t,true)
}
function stopSessions(test,reason){counts().filter(test).forEach(s=>{s.status='已结束';s.reason=reason})}
function manage(i){
const a=apps[i]
if(a.creator)return drawer('管理应用',ident(a.ic,e(a.name),a.id)+info('创建者 · '+a.creator)+act('editApp:'+i,'编辑基本信息','Pencil'))
drawer('管理应用',ident(a.ic,e(a.name),a.id)+act('editApp:'+i,'编辑基本信息','Pencil')+act('clone:'+i,'复制应用','Copy')+act('toggleApp:'+i,a.enabled?'停用应用':'启用应用','Power')+act('delete:'+i,'删除应用','Trash2','danger'))
}
function issue(i){
const a=app(),old=a.keys[i]
modal(old?'轮换密钥':'创建应用密钥',info(old?'确认后立即吊销旧密钥，并断开使用它的连接。':'新密钥继承「'+e(a.name)+'」的服务与工具授权。')+input('name','用途',old?.name,'例如，测试设备','required maxlength="28"')+input('expires','有效期至',old?.expires||'2027-03-12','','type="date" min="2026-12-14" required'),f=>{
if(old){old.live=false;stopSessions(s=>s.k===old,'密钥轮换')}
const k=key(f.name);k.expires=f.expires;a.keys.unshift(k);filter='';offset=modeFilter=0
commit(old?'轮换密钥':'创建密钥',a.name)
modal('请保存演示密钥',info('只展示一次。此示例无法用于真实认证。')+codeBlock(k.prefix+'_example_only')+act('close','我已保存','','primary'))
},old?'确认轮换':'创建密钥')
}


function serverPanel(i){
const s=servers[i]
const fields=s.tools.map((n,j)=>check('allow',`${e(s.labels[j])}　<code>${e(toolName(s,n))}</code>`,s.allowed.includes(n)).replace('name="allow"',`name="allow" value="${e(n)}"`)).join('')
modal('服务详情',ident(s.icon,e(s.name),'Streamable HTTP')+`<code class="sample">${e(s.host)}</code>`+kv([['连接状态',s.enabled?dot('已启用'):dot('已停用','off')],['引用应用',refs(s).map(a=>e(a.name)).join('、')||'暂无']])+'<h3>开放工具</h3>'+fields+(!isAdmin?act('editServer:'+i,'编辑','Pencil'):act('xschema:'+i,'查看 Schema 与测试','Braces')+
`<div class="bar">${act('probeMcp:'+i,'测试连接','Plug','small')}${act('editServer:'+i,'编辑','Pencil','small')}${act('stopServer:'+i,s.enabled?'停用':'启用','Power','small')}${act('deleteServer:'+i,'删除','','text danger')}</div>`),
(f,formData)=>{s.allowed=formData.getAll('allow');apps.forEach(a=>a.tools=a.tools.filter(t=>!t.startsWith(s.id+'__')||s.allowed.some(n=>toolName(s,n)===t)));commit('更新工具白名单',s.name)},'保存白名单',false,true)
}
function connectionFields(p,api){
return input('name','显示名称',p?.name,'输入名称','required maxlength="32"')+input('host',api?'Base URL':'服务地址',p?.host,api?'https://example.com/v1':'https://example.com/mcp','required type="url"')+
field('访问凭证',choose('secret',[p?'保留已配置凭证':'不使用凭证','使用演示凭证'],0,'演示凭证'))+info('仅模拟连接和发现，不发起网络请求。预览不会保存凭证。')
}
function safeHost(raw){
try{const u=new URL(raw);return u.protocol==='https:'&&!u.username&&!u.password&&!u.search&&!u.hash}catch{return false}
}
function editServer(i){
const s=servers[i]
if(!isAdmin)return modal('编辑 MCP 服务',
 input('name','显示名称',s.name,'','required maxlength="32"')+info('连接地址和访问凭证由管理员维护。'),
 f=>{s.name=f.name;commit('编辑 MCP 服务',s.name)})
modal(s?'编辑 MCP 服务':'注册 MCP 服务',connectionFields(s,false)+(s?'':input('id','工具命名前缀','','例如，docs','required maxlength="20" pattern="[a-zA-Z][a-zA-Z0-9_]*"')),f=>{
if(!safeHost(f.host))return '请输入不含凭证和查询参数的 HTTPS 地址'
if(!s&&servers.some(x=>x.id===f.id))return '此前缀已被使用'
if(s){s.name=f.name;s.host=f.host}
else servers.unshift({name:f.name,icon:'Cable',id:f.id,tools:['search'],allowed:['search'],labels:['示例检索'],enabled:true,host:f.host})
filter='';modeFilter=0;commit(s?'编辑 MCP 服务':'模拟发现 1 个工具',f.name)
},s?'保存修改':'模拟发现并添加')
}
function userPanel(i){
const u=users[i]
modal('用户详情',ident('UserRound',u.username,u.email)+kv([['用户名',u.username],['姓名',u.name],['登录方式','OIDC'],['账号状态',userStates[u.state]]])+
(u.state===1?fieldSelect('role','平台角色',['普通用户','管理员'],Number(u.role==='管理员'))+info('角色变更后需重新登录。至少保留一位已启用的管理员。'):'')+
act('userState:'+i,['批准账号','禁用账号','恢复账号'][u.state],'Power',u.state===1?'danger':''),
u.state===1?f=>{if(i===2&&+f.role===0)return '本次预览不允许移除自己的管理权限'
u.role=+f.role?'管理员':'普通用户';commit('更新用户',u.username)}:null,'保存修改',false,true)
}
function userState(i){
const u=users[i]
if(i===2)return modal('保留当前管理员',info('无法禁用当前登录账号。'))
const name=['批准账号','禁用账号','恢复账号'][u.state]
const apply=()=>{
u.state=u.state===1?2:1
if(u.state===2)extraSessions.filter(s=>s.a.owner===u.name).forEach(s=>{s.status='已结束';s.reason='账号禁用'})
if(u.state===2)foreign.filter(a=>a.owner===u.name).forEach(a=>{a.enabled=false;a.keys.forEach(k=>k.live=false)})
commit(name,u.username)}
if(u.state===1)confirmAction(name,'将禁用 '+u.username+'，撤销其密钥和登录会话。恢复后需重新创建密钥。',apply)
else modal(name,'<p>确认允许 '+u.username+' 登录控制台？</p>',apply,name)
}
function onAction(id,el){
const [cmd,f,g]=id.split(':'),i=Number(f),j=Number(g),a=apps[i],s=servers[i],p=providers[i]
if(!isAdmin&&['addServer','probeMcp','stopServer','deleteServer','xschema'].includes(cmd))return nav('forbidden')
if(cmd.startsWith('pv'))return isAdmin?providerAction(cmd,i,j,el):nav('forbidden')
if(cmd.startsWith('x'))return extraAction(cmd,i,j,el)
switch(cmd){
case 'testApp':return chooseTestApp()
case 'menu':document.body.classList.toggle('fold');return
case 'close':dialog.close();return
case 'account':return modal(demoUsername(),kv([['平台角色',isAdmin?'管理员':'普通用户']])+go('account','我的账户','UserRound','')+('<a class="btn" href="session-log-notice-current.html?scene=alerts&role='+(isAdmin?'admin':'user')+'">'+I('Bell')+' 通知</a>')+act('role','预览'+(isAdmin?'普通用户':'管理员')+'视角','Users')+act('logout','退出登录','LogOut','danger'))
case 'editAuditDates':return customDates(auditDates)
case 'editUsageDates':return customDates()
case 'clearUsage':usageFilter=usageDefaults();filter='';modeFilter=offset=0;break
case 'role':usageFilter=usageDefaults();session=0;source='sessions';isAdmin=!isAdmin;dialog.close();nav('sessions');return
case 'logout':return confirmAction('退出登录','退出当前演示会话并返回登录页。',()=>location.href='01-login.html'+(themes.theme==='dark'?'?dark':''))
case 'theme':themes.theme=themes.theme==='dark'?'light':'dark';if(page==='account')render();else $('header [data-do=theme]').innerHTML=I(themes.theme==='dark'?'Sun':'Moon');return
case 'copy':{const pre=el.parentNode.querySelector('pre');const fallback=()=>{const r=document.createRange();r.selectNodeContents(pre);getSelection().removeAllRanges();getSelection().addRange(r);el.textContent='请手动复制'};if(navigator.clipboard)navigator.clipboard.writeText(pre.textContent).then(()=>{el.textContent='已复制'}).catch(fallback);else fallback();return}
case 'prev':offset=Math.max(0,offset-6);break
case 'next':offset+=6;break
case 'recover':case 'recoverConfig':case 'recoverText':return recoverIssue(cmd)
case 'reset':roleFilter=0;auditDates=auditDefaults();filter='';offset=modeFilter=0;break
case 'tab':if(page==='debug')lab.view=i;tab=i;filter='';offset=modeFilter=0;break
case 'turn':return showTurn(i)
case 'trace':session=i;source=page;nav('trace');return
case 'manage':return manage(i)
case 'editApp':return modal('编辑应用',input('name','应用名称',a.name,'','required maxlength="24"')+input('desc','用途说明',a.desc,'','maxlength="80"'),v=>{a.name=v.name;a.desc=v.desc;commit('编辑应用',v.name)})
case 'clone':return modal('复制应用',input('name','新应用名称',a.name+' 副本','','required maxlength="32"')+info('复制推理配置和默认参数，密钥和工具授权需要重新设置。'),v=>{apps.push({...a,name:v.name,id:'app_demo'+ ++seq,count:0,enabled:true,keys:[],tools:[]});active=apps.length-1;commit('复制应用',v.name);nav('overview')},'创建副本')
case 'toggleApp':{
const target=apps[i],label=target.enabled?'停用应用':'启用应用'
return confirmAction(label,e(target.name)+(target.enabled?' 的所有活动连接将被断开，密钥暂不可调用。':' 将恢复接收新连接。'),()=>{target.enabled=!target.enabled;if(!target.enabled)stopSessions(s=>s.a===target,'应用停用');commit(label,target.name)})}
case 'delete':return confirmAction('删除应用','删除「'+e(a.name)+'」会吊销应用密钥、断开连接并移除授权。操作仅影响本次预览。',()=>{stopSessions(s=>s.a===a,'应用删除');a.keys.forEach(k=>k.live=false);apps.splice(i,1);active=0;dialog.close();audit.unshift(['刚刚','林舟','删除应用',a.name,'成功']);nav('apps')})
case 'newkey':return issue(-1)
case 'rotate':return issue(i)
case 'revoke':{
const k=app().keys[j]
return confirmAction('吊销密钥','将立即使 '+e(k.prefix)+'… 失效，并断开关联会话。',why=>{k.live=false;stopSessions(s=>s.k===k,'密钥吊销');commit('吊销密钥',k.prefix+'…',why)})}
case 'mic':return toggleMic()
case 'server':return serverPanel(i)
case 'addServer':case 'editServer':return editServer(i)
case 'probeMcp':return modal('模拟测试成功',kv([['服务',e(s.name)],['传输方式','Streamable HTTP'],['发现工具',s.tools.length+' 项'],['示例耗时','86 ms']])+act('server:'+i,'返回服务详情','ArrowLeft'))
case 'stopServer':return confirmAction(s.enabled?'停用服务':'启用服务','影响 '+refs(s).length+' 个应用。停用后立即阻止新调用。',()=>{s.enabled=!s.enabled;commit(s.enabled?'启用服务':'停用服务',s.name)})
case 'deleteServer':return refs(s).length?modal('仍有应用引用',info('请先移除应用中的工具授权。')):confirmAction('删除服务',e(s.name),()=>{servers.splice(i,1);commit('删除服务',s.name)})
case 'models':return modal('GET /v1/models',info('管理员预览。应用密钥只返回该应用绑定的服务。')+codeBlock(JSON.stringify({object:'list',data:publicModes.map(i=>ids[i]).map(id=>({id,object:'model'}))},null,2)))
case 'stage':{const [n,m,t,g]=stageRows(svc)[i];return drawer(n+' · 阶段详情',kv([['模型或进程',m],['推理服务',modes[svc]],['资源',g],['服务状态',dot('健康')],['平均耗时',t+' ms']])+chart('耗时趋势 · ms',2)+act('xlogs:'+i,'实时日志','Terminal'))}
case 'approve':case 'userState':return userState(i)
case 'user':return userPanel(i)
case 'audit':return auditDetail(i)
}
render()
}


function onSubmit(id,v,fd){
const a=app()
if(id==='pvBatch')return saveCatalog(v)
if(id.startsWith('x'))return extraSubmit(id,v,fd)
if(id==='dialog')return dialogAction?.(v,fd)
if(id==='create'){
apps.push({name:v.name,desc:v.desc,ic:'Blocks',id:'app_demo'+ ++seq,model:+v.model||0,mode:+v.mode===0&&v.model!=='local'?1:+v.mode,asr:v.asr||'',count:0,keys:[],tools:[],enabled:true,override:true,prompt:'',temp:'',max:'',voice:1})
active=apps.length-1;commit('创建应用',v.name);nav('overview')
}
if(id==='model'){
const save=()=>{a.mode=+v.mode===0&&v.model!=='local'?1:+v.mode;a.model=+v.model||0;a.asr=v.asr||'';if(a.mode===2)a.tools=[];commit('保存模型配置',a.name)}
if(+v.mode===2&&a.tools.length)confirmAction('切换模式','端到端模式会移除 '+a.tools.length+' 项云端工具授权，确认继续？',save)
else save()
}
if(id==='defaults'){Object.assign(a,{prompt:v.prompt,temp:v.temp??'',max:v.max??'',voice:+v.voice||0,interrupt:+v.interrupt||0,override:!!v.override});commit('保存会话配置',a.name)}
if(id==='tools'){a.tools=fd.getAll('tool').filter(t=>servers.some(s=>(s.enabled||a.tools.includes(t))&&s.allowed.some(n=>toolName(s,n)===t)));commit('更新工具授权',a.name)}
}
document.addEventListener('submit',ev=>{
ev.preventDefault()
const fd=new FormData(ev.target),v=Object.fromEntries(Array.from(fd,([k,v])=>[k,v.trim()]))
const err=['name','reason'].some(k=>k in v&&!v[k])?'请填写必填字段':onSubmit(ev.target.dataset.form,v,fd)
if(err&&dialog.open){$('#err').hidden=false;$('#err').textContent=err}
else if(err)toast(err)
})
document.addEventListener('click',ev=>{
const b=ev.target.closest('[data-do]')
if(b)onAction(b.dataset.do,b)
if(ev.target.closest('a[href^="#"]')){dialog.close();if(innerWidth<=1000)document.body.classList.remove('fold')}
})
document.addEventListener('change',ev=>{
const {name,value}=ev.target
if(name==='mode'){$('#binding').innerHTML=bindContent(+value===0&&page==='model'&&app()?.mode===1?1:+value,app()?.model||0,page==='model'?app()?.asr:'');return}
if(name==='active'){active=+value;if(page==='debug'||location.hash.includes('/'))history.replaceState(null,'','#'+page+'/'+active);resetExtra();mic=false;clearInterval(timer);filter='';modeFilter=offset=0}
else if(name==='usageApp'){usageFilter.appId=value;offset=0}
else if(name==='period'){
 if(+value===3){ev.target.value=usageFilter.range;return customDates()}
 Object.assign(usageFilter,{range:+value,start:dayAt([0,6,29][+value]),end:demoDate});offset=0
}
else if(name==='svc'){svc=+value;if(page==='instance')history.replaceState(null,'','#instance/'+svc);stageIndex=0;logLines=[];if(page==='logs')history.replaceState(null,'','#logs/'+svc+'-0')}
else if(name==='roleFilter'){roleFilter=+value;offset=0}
else if(name==='auditPeriod'){
 if(+value===3){ev.target.value=auditDates.range;return customDates(auditDates)}
 auditDates={range:+value,start:dayAt([0,6,29][+value]),end:demoDate};offset=0
}
else if(name==='modeFilter'){modeFilter=+value;offset=0}
else return
render()
})
function applySearch(){
const b=$('[name=filter]');if(!b)return
const next=b.value,focus=document.activeElement===b,pos=b.selectionStart
if(next===filter)return
filter=next;offset=0;render()
if(focus){const field=$('[name=filter]');field.focus({preventScroll:true});field.setSelectionRange(pos,pos)}
}
document.addEventListener('input',ev=>{if(ev.target.name==='filter'&&!ev.isComposing)applySearch()})
document.addEventListener('compositionend',ev=>{if(ev.target.name==='filter')applySearch()})
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!dialog.open&&innerWidth<=1000)document.body.classList.remove('fold')})
window.addEventListener('hashchange',route)
