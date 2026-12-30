// Offline design study. All values and conversations are fictional.
const scenes = [
  ['仪表盘','去掉标题副文案和左侧统计时区，保留右侧刷新时间和图表时区。'],
  ['应用','去掉共享与创建者说明，保留卡片上的创建者。'],
  ['应用 · 工具','分页下方不再显示共享授权和 32 项上限。上限与调用限制仍生效。'],
  ['性能详情','去掉瀑布图下的整段说明，保留独立零点、首输出标记和请求 ID。'],
  ['会话详情','去掉相邻对话轮次之间的横线，保留原间距、时间及标题分隔线。'],
  ['MCP','去掉标题下的权限和影响范围说明。'],
  ['注册 MCP 服务','去掉注册表单底部整条提示，保留标识规则。管理服务弹窗维持原样。'],
  ['推理服务','去掉标题下的实例与详情入口说明。'],
  ['历史响应性能','去掉样本数下方的统计口径说明框，保留图例、操作说明与样本数。'],
  ['模型供应商','去掉标题下的连接、余额与目录说明。'],
  ['告警中心','A1 · 去掉标题说明，保留标签和各项计数。'],
  ['审计日志','A2 · 标题下直接展示操作记录和筛选条件。'],
  ['性能 · 图表','A3–A6 / B1 · 删除四条图注，操作说明移到标题旁的帮助按钮。'],
  ['GPU 历史趋势','B1 / B2 · 展开帮助示例。底部仅显示数据保留期、缺测及采样规则。'],
  ['工具 · 无匹配','A7 · 保留空状态和清除搜索按钮。'],
  ['MCP · 空目录','A8 · 保留尚未发现工具和更新按钮。'],
  ['用户 · 人工审批','B3 · 标题下显示审批模式，保留待审批人数。'],
  ['用户 · 自动审批','B3 · 根据设置显示自动审批。'],
  ['应用 · 会话日志','B4 · 时区随开始时间列展示，手机上放在对应字段名中。'],
  ['管理服务 · 原值','B5 · 未改连接时不显示目录更新说明。'],
  ['管理服务 · 已启用','B5 · 修改连接后提示保存时自动更新目录。'],
  ['管理服务 · 已停用','B5 · 修改连接后提示启用服务后手动更新。']
]
const params = new URLSearchParams(location.search)
const n = Number(params.get('scene'))
const before = params.has('before')
const $ = s => document.querySelector(s)
const I = icons
const old = s => before ? s : ''
const btn = (s,icon='',cls='',action='') => `<button type="button" class="${cls}" ${action}>${I[icon]||''}${s}</button>`
const search = s => `<label class="search">${I.Search}<input type="search" aria-label="${s}" placeholder="${s}"></label>`
const filter = s => `<select aria-label="${s}"><option>${s}</option></select>`
const dot = (s='已启用',off=false) => `<span class="dot ${off?'off':''}">${s}</span>`
const metric = (k,v) => `<div><small>${k}</small><h2>${v}</h2></div>`
const head = (title,desc,actions='') => `<div class="between"><div><h1>${title}</h1>${old('<p>'+desc+'</p>')}</div>${actions}</div>`
const note = s => old(`<div class="oldNote">${I.Info} ${s}</div>`)
const debug = btn('在线调试','Mic','primary')
const refresh = btn('刷新','RotateCcw')
const brand = s => `<span class="ic">${I[s]}</span>`
function review(){
  document.body.className='review'
  document.body.innerHTML=`<nav><div class="between">
    <b class="wide">OmniDuplex　/　#435　原型审核</b>
    <div class="row"><select aria-label="截图编号">${scenes.map(([name],i)=>`<option value="${i+1}">${String(i+1).padStart(2,'0')}　${name}</option>`).join('')}</select>
    <button id="version">看原稿</button><button class="wide" id="width">窄屏</button>
    <button id="mode" aria-label="切换主题">${I.Moon}</button></div>
  </div><small></small></nav><iframe title="控制台局部原型"></iframe>`
  const select=$('select'), frame=$('iframe')
  let original=false, dark=false
  function render(){
    const id=Number(select.value)
    $('small').textContent=(original?'原稿':'删除后')+' · 模拟数据　'+scenes[id-1][1]
    $('#version').textContent=original?'看删后':'看原稿'
    $('#mode').innerHTML=dark?I.Sun:I.Moon
    document.documentElement.dataset.theme=dark?'dark':'light'
    frame.src='?scene='+id+(original?'&before':'')+(dark?'&dark':'')
  }
  function route(){
    select.value=scenes[Number(location.hash.slice(1))-1]?location.hash.slice(1):'1'
    render()
  }
  select.onchange=()=>location.hash=select.value
  window.onhashchange=route
  $('#version').onclick=()=>{original=!original; render()}
  $('#width').onclick=()=>$('#width').textContent=frame.classList.toggle('narrow')?'宽屏':'窄屏'
  $('#mode').onclick=()=>{dark=!dark; render()}
  route()
}
function dashboard(){
  const cards=[['会话数','0'],['对话轮数','0 <small>轮</small>'],['Token 用量','—'],['用量分布','所选时间范围没有可统计的会话']]
  return head('仪表盘','平台汇总 · 当前身份域',`<div class="row">${btn('创建应用','Plus')}${debug}</div>`)+`
    <div class="between"><h2>会话与用量</h2><div class="bar">${filter('全部应用')}${filter('今天')}${btn('重置','','text')}${refresh}${filter('30 秒')}</div></div>
    <div class="between">${old('<small>统计时区 <b>中国标准时间</b></small>')}<small class="push">最近更新 08:57:01</small></div>
    <div class="grid four totals">${cards.map(([k,v],i)=>`<section class="stack"><small>${k}　${I.Info}</small>
    ${i===3?`<p class="empty">${I.Inbox} ${v}</p>`:i===2?`<div class="tokenValues">${['总量','输入','输出','音频'].map(t=>'<b>—<br><small>'+t+'</small></b>').join('')}</div>`:`<b class="number">${v}</b>`}
    ${i===0?'<div class="row">'+metric('进行中',0)+metric('已完成',0)+'</div>':''}</section>`).join('')}</div>
    <div class="grid four">${[['通话时长','0 分钟'],['平均首音延迟','—'],['连接成功率','—'],['活跃用户数','0 人']].map(([k,v])=>'<section>'+metric(k+'　'+I.Info,v)+'</section>').join('')}</div>
    <div class="grid two">${['每小时会话数','每小时对话轮数'].map((k,i)=>`<section class="stack"><div class="between"><h2>${k}</h2><small>${i?'中国标准时间':'按连接开始小时'}</small></div><p>${i?'所选范围暂无对话轮次':'所选范围暂无已完成会话'}</p></section>`).join('')}</div>`
}
function apps(){
  return head('应用','同一登录域内已启用用户共享应用、密钥及会话记录。创建者仅用于审计。',btn('创建应用','Plus','primary'))+`
    <div class="bar">${search('搜索应用名称或 App ID')}${filter('全部模式')}<small class="push">共 3 个应用</small></div>
    <div class="grid">${['语音助手','服务咨询','出行向导'].map((name,i)=>`<section class="stack">
    <div class="row">${brand('Blocks')}<h2>${name}</h2><span class="push">${I.Ellipsis}</span></div>
    <div class="between"><small>${i?'全级联':'端到端'}</small><small>创建者 · ${i===2?'demo':'我'}</small>${i?dot():dot('已停用',true)}</div>
    <small>${I.BrainCircuit}　${i?'cascade':'minicpm-o'}</small>
    <div class="triple inset">${metric('今日会话',i)}${metric('今日活跃用户',i?1:0)}${metric('P50 首音',i?'190 ms':'—')}</div>
    <div class="between divided">${btn('应用详情','ArrowUpRight','text')}<div class="row">${btn(i?'停用':'启用','Power')}${i?btn('调试','Mic'):''}</div></div></section>`).join('')}</div>`
}
function appHeader(tab){
  return `<section class="apphead"><div class="between"><div class="row">${brand('Blocks')}<div class="stack tight">
    <div class="row"><b>服务咨询 ${I.ChevronDown}</b>${dot()}</div><small>App ID　app_demo　｜　推理模式 全级联　｜　版本 v6</small></div></div>
    <div class="row">${btn('管理','Settings2')}${debug}</div></div><div class="tabs">${['快速接入','模型配置','会话配置','工具','API 密钥','监测','日志'].map(t=>btn(t,'',t===tab?'on':'')).join('')}</div></section>`
}
function toolsPage(){
  return appHeader('工具')+`<div class="split"><section class="stack toolsList">
    <div class="between"><h2>MCP 工具</h2><small>已启用 0 / 9</small></div>${search('搜索工具名称或来源')}
    ${['oil_price','weather','city_guide'].map(s=>`<div class="between divided"><div><b>demo__get_${s}</b><br><small>出行服务</small></div><span class="toggle"></span></div>`).join('')}
    <div class="between"><small>共 9 项</small><div class="row">${btn('上一页')} 2 / 2 ${btn('下一页','','','disabled')}</div></div>
    ${old('<small>同一应用的所有密钥共享授权，最多 32 项。</small>')}</section>
    <section class="stack"><h2>调用限制</h2>${[['最大调用轮数',5,5],['结果等待（秒）',30,120]].map(([k,v,m])=>`<label class="between divided"><span><b>${k}</b><br><small>默认 ${v} · 1 – ${m}</small></span><input type="number" min="1" max="${m}" value="${v}"></label>`).join('')}${btn('恢复默认值','','text')}</section></div>`
}
const closeButton=btn('','X','ghost','data-do="close" aria-label="关闭"')
function chat(){
  return `<small>ses_demo　${I.Copy}</small>
    <div class="between inset"><div><b>服务咨询</b><br><small>浏览器 · 全级联 · 00:00:45</small></div>${btn('连接参数 ﹀','','text')}</div>
    <div><div class="row conversation"><h2>对话记录</h2><small>2 组记录 · 0 次工具调用</small><div class="push">${btn('刷新','RotateCcw','ghost')}</div></div>
    ${[['周六几点开门？','周六上午九点开门。'],['周日呢？','周日也是上午九点开门。']].map(([q,a],i)=>`<div class="stack turn">
      <small class="push">2026-12-30 09:19:${i?'47':'39'} · 语音输入</small>
      <div class="row end me"><span class="bubble">${q}</span><span class="speaker">${I.UserRound}</span></div>
      <div class="row"><span class="speaker">${I.AudioLines}</span><span class="bubble">${a}</span></div>
      <div class="row reading"><small>首字 91 ms　首音 190 ms</small>${btn('','Activity','text','data-do="trace" aria-label="查看第 '+(i+1)+' 轮性能详情"')}</div>
    </div>`).join('')}</div>`
}
function history(){
  return appHeader('日志')+`<section class="stack"><h2>会话日志</h2><div class="bar">${search('搜索会话 ID 或密钥名称')}${filter('全部状态')}${filter('全部接入')}</div>
    <small>时间使用 中国标准时间</small><div class="between inset"><b>会话 ID</b><b>用户</b><b>状态</b><b>操作</b></div>
    <div class="between"><code>ses_demo</code>demo ${dot('已结束',true)}${btn('详情','','text','data-do="history"')}</div></section>`
}
const chatTitle=`<span class="row">会话详情 ${dot('已结束',true)}</span>`
function trace(turn){
  return `<div class="duo"><div class="stack">
    <div class="between"><h2 id="traceTitle">第 ${turn} 轮 · 性能详情</h2>${btn('','X','ghost','data-do="back" aria-label="关闭性能详情"')}</div>
    <small>2026-12-30 09:19:${turn===1?'39':'47'} · 已完成</small>
    <div class="triple inset">${metric('首字 TTFT','91 ms')}${metric('首音 TTFA','190 ms')}${metric('整轮结束','556 ms')}</div>
    <div>输入关联 ID　<code>input_demo_${turn}</code></div>
    <b class="divided">请求与 Stage 明细</b>
    <section class="stack tight"><b>请求 1 · 已完成</b><div>响应关联 ID　<code>res_demo_${turn}</code></div>
    <small>输入 / 输出 Token　45 / 9　原生请求　1 个</small>
    <div class="between divided"><b>网关时间轴明细</b>${I.ChevronDown}</div>
    <b class="divided">原生请求 1 · Stage 瀑布图（独立零点）</b>
    <small class="flow">阶段<span class="between">0 ms <span>500 ms</span></span><span>耗时</span></small>
    ${[['LLM',0,170,45],['Talker',45,440,70],['Code2Wav',130,370,140]].map(([k,x,w,line])=>`<div class="flow"><b>${k}</b><svg viewBox="0 0 500 20" preserveAspectRatio="none"><rect x="${x}" y="1" width="${w}" height="18" fill="var(--od-chart-bar)"/><path d="M${line} 0v20" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"/></svg><span>${w} ms ${I.ChevronDown}</span></div>`).join('')}
    <details><summary>查看原生请求 ID</summary><code>req_demo_${turn}</code></details>
    ${old('<small>各原生请求时钟与网关独立。条形为观测区间，竖线为首输出；未完成或缺测不补齐。</small>')}</section>
    </div><div class="stack"><div class="between"><h2>${chatTitle}</h2>${closeButton}</div>${chat()}</div></div>`
}
function mcp(){
  return head('MCP','所有已启用用户均可编辑服务名称和开放工具。更改会影响引用此服务的应用。',btn('注册 MCP 服务','Plus','primary','data-do="register"'))+`
    <div class="bar">${search('搜索服务或工具')}${filter('全部状态')}</div>
    <div class="grid">${[['出行服务','demo'],['产品知识库','product'],['门店查询','stores']].map(([name,id],i)=>`<section class="stack">
    <div class="row">${brand('Mcp')}<div><h2>${name}</h2><small>${id}</small></div></div>
    <div class="between divided"><div>${i?1:7} 个工具 · 引用 ${i?0:1} 个应用<br><small>更新于 3 天前</small></div>${dot()}</div></section>`).join('')}</div>`
}
function register(){
  const field=(name,hint)=>`<label class="field">${name}<input placeholder="${hint}" autocomplete="off"></label>`
  return `<div class="row"><div class="grow">${field('服务名称','例如：聚合数据')}</div>${brand('Mcp')}</div>
    ${field('服务标识','例如 juhe')}<small>MCP 服务器的唯一标识。支持小写字母、数字、下划线和连字符，最多 24 个字符。</small>
    ${field('Endpoint','https://mcp.example.com/mcp')}${field('Authorization（可选）','Bearer token')}
    ${note('支持 Streamable HTTP。配置和凭据加密存储，修改连接后需重新更新工具目录。')}`
}
function inference(){
  return head('推理服务','同一推理模式可配置多个实例。打开服务详情查看实际主机与运行状态。',refresh)+`
    <div class="grid two">${['全级联','端到端'].map((name,i)=>`<section class="stack">
    <div class="between"><div class="row">${brand(i?'AudioLines':'Cpu')}<div><h2>${name}</h2><small>${i?'minicpm-o':'cascade'}</small></div></div>
    ${i?'<div class="row">'+dot('模型运行：未确认',true)+'Gateway '+dot('未配置',true)+'</div>':dot('健康')}</div>
    <div class="triple">${metric('会话中',0)}${metric('运行容器',i?'0 / 0':'9 / 9')}${metric('推理阶段就绪',i?'—':'8 / 8')}</div>
    <div class="stack tight divided"><small>响应性能 · 近 24 小时</small><div class="triple">${metric('平均首音',i?'—':'1209 ms')}${metric('首音 P95',i?'—':'4400 ms')}${metric('响应失败率',i?'0.0%':'1.6%')}</div></div>
    ${i?'<small>未采集内部 Native Stage 就绪指标。</small>':''}</section>`).join('')}</div>`
}
function chart(title,i){
  const series=[10,22,32,19,22,31,50,24,20,19,10,13,9,17,8,9,7,12,8,16,12,9,6,8]
  const line=(values,color,dash='')=>`<polyline points="${values.map((v,k)=>[k*20+10,120-v].join(',')).join(' ')}" fill="none" stroke="var(--od-${color})" stroke-width="2" stroke-dasharray="${dash||'none'}" vector-effect="non-scaling-stroke"/>`
  const bars=series.map((v,k)=>`<rect x="${k*20+4}" y="${120-v*2}" width="12" height="${v*2}" fill="var(--od-chart-bar)"/>`).join('')
  const plot=i===3?bars:i===2?line(series.map((_,k)=>k===6?90:0),'danger'):line(series.map(v=>v*(i?1.3:1)),'chart-line')+line(series.map(v=>v*2.1),'violet','4 4')
  return `<section class="stack tight"><div class="between"><h2>${title}</h2><div class="row"><small>最近有效桶</small><h2>${['80 ms','208 ms','0 %','16 次'][i]}</h2></div></div>
    <small>${i<2?'<span class="blue">━</span>　平均　<span class="purple">┄</span>　P95':i===2?'<span class="danger">━</span>　失败率':'<span class="blue">▮</span>　已测响应'}</small>
    <div class="graph"><small class="ticks">${[4,3,2,1,0].map(t=>'<span>'+t*[300,600,1,30][i]+'</span>').join('')}</small>
    <svg class="plot" viewBox="0 0 480 120" preserveAspectRatio="none"><path d="M0 0h480M0 30h480M0 60h480M0 90h480M0 120h480" stroke="var(--od-line)"/>${plot}</svg></div>
    <small class="between plotText"><span>09:00</span><span>15:00</span><span>21:00</span><span>03:00</span><span>09:00</span></small>
    <small>${i<2?'平均值与 P95 同轴显示':i===2?'纵轴随范围调整 · 无测量时留空':'每根柱代表一个时间桶'}</small></section>`
}
function performancePage(){
  return `<section class="stack"><div class="between"><div><h2>历史响应性能</h2><small>服务级 · 不按实例筛选</small></div>
    <div class="row">${filter('最近 24 小时')}${btn('刷新性能','RotateCcw')}</div></div>
    <small>2026-12-29 09:00:00 — 2026-12-30 09:00:00 · 每 60 分钟聚合 · 中国标准时间</small>
    <small>悬停看数值，点击或点触固定。键盘可用 ← / → 选点，回车固定，Esc 清除。</small>
    <div class="grid two">${['首字延迟（TTFT）','首音延迟（TTFA）','响应失败率','响应量'].map(chart).join('')}</div>
    <small>TTFT 有效样本 780 · TTFA 有效样本 774 · 失败 3 / 786</small>
    ${note('按完成或失败响应的结束时间分桶；首尾可能是不完整时间桶。延迟只统计已完成且有对应测量的响应；失败率不含取消和未完成。没有测量时延迟和失败率显示为 —，响应量为实际记录数。')}</section>`
}
function providers(){
  return head('模型供应商','管理供应商连接、账户余额及模型目录。')+`<div class="bar">${btn('全部','','primary')}${btn('LLM')}${btn('ASR')}${btn('TTS')}
    ${search('搜索供应商、模型 ID')}${filter('全部状态')}${btn('重置')}</div>
    <div class="choices"><section class="stack"><div class="between"><h2>供应商</h2><small>5 个</small></div>
    <div class="stack rail">${[['vLLM','vllm.ico',1],['千问','qianwen.svg',6],['DeepSeek','deepseek.ico',2],['硅基流动','siliconflow.ico',6],['MiniMax','minimax.svg',5]].map(([name,src,num])=>`<div class="row pick"><img alt="" src="ui/provider-logos/${src}"><div><b>${name}</b><br><small>${num} 个模型 · 已启用</small></div><span class="dot push"></span></div>`).join('')}</div></section>
    <div class="stack"><section class="stack"><div class="between"><div class="row"><img class="logo" alt="" src="ui/provider-logos/vllm.ico"><div><h2>vLLM</h2>${dot()}</div></div>${btn('连接配置','Settings2')}</div>
    <div class="divided"><small>服务器 URL</small><br><code>https://tts.example.com/v1</code></div></section>
    <section class="stack"><h2>预置 TTS 模型</h2><div class="between inset"><small>模型 ID</small><small class="wide">官方音色　　　状态　　　操作</small></div>
    <div class="between"><code>Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice　TTS</code>${dot()}${btn('音色管理','','text')}</div></section>
    <section class="stack"><h2>其他模型</h2><p>没有匹配模型。</p></section></div></div>`
}
function extra(){
  const view=(title,desc,box,actions='')=>head(title,desc,actions)+box
  const empty=(s,tip)=>`<div class="empty stack tight">${I.Inbox}<p>${s}</p>${old('<small>'+tip+'</small>')}</div>`
  const fields=(labels,row)=>`<div class="wide"><table><thead><tr>${labels.map(l=>'<th>'+l+'</th>').join('')}</tr></thead><tbody><tr>${row.map(v=>'<td>'+v+'</td>').join('')}</tr></tbody></table></div>
    <div class="compactFields stack">${labels.map((l,i)=>`<div class="between"><small>${l}</small>${row[i]}</div>`).join('')}</div><small>共 1 条</small>`
  const action=btn('详情','','text')
  const time='2026-12-30 09:19:39'
  const panel=(title,filters,body)=>`<section class="stack"><div class="between"><h2>${title}</h2>${refresh}</div><div class="bar">${filters}</div>${body}</section>`
  if(n===11)return view('告警中心','查看当前故障、历史告警及通知投递记录。',`<div class="tabs">${btn('当前告警 (0)','','on')}${btn('历史告警')}${btn('通知记录')}</div>
    <div class="grid"><section>${metric('当前告警',0)}<small>尚未恢复</small></section><section>${metric('严重告警',0)}<small>当前告警中</small></section>
    <section class="stack tight"><small>告警引擎</small>${dot('正常')}<small>最后检测 ${time} · 8 项观测</small></section></div>
    <section class="stack"><div class="between"><h2>当前告警</h2><small>0 条未恢复</small></div><p class="empty">${I.Inbox}暂无当前告警</p></section>`,refresh)
  if(n===12)return view('审计日志','记录账号、应用、接入凭证和平台配置变更。',panel('操作记录',search('搜索操作者、操作或目标')+filter('全部操作')+filter('全部结果')+filter('今天')+btn('重置','','text'),
    fields(['时间','操作者','操作','目标','结果','操作'],[time,'demo','创建应用','服务咨询',dot('成功'),action])))
  if(n===13||n===14){
    const help='悬停看数值，点击或点触固定。键盘可用 ← / → 选点，回车固定，Esc 清除。'
    const hint=before?'':`<div class="hintBox"><button type="button" aria-label="图表操作说明" class="ghost" popovertarget="help">${I.Info}</button><div id="help" popover>${help}</div></div>`
    const base=performancePage().replace('<h2>历史响应性能</h2>',`<div class="row"><h2>历史响应性能</h2>${hint}</div>`)
      .replace('<small>'+help+'</small>',old('<small>'+help+'</small>')).replace(/<div class="oldNote">.*?<\/div>/,'')
    if(n===13)return before?base:base.replace(/<small>(平均值与 P95 同轴显示|纵轴随范围调整 · 无测量时留空|每根柱代表一个时间桶)<\/small>/g,'')
    const gpu=['显存占用','GPU 利用率','温度','功耗'].map((name,i)=>{
      const unit=['GiB','%','°C','W'][i],step=[6,25,20,80][i]
      return `<section class="stack tight"><div class="between"><h2>${name}</h2><small>最近有效采样　<b>${step*2} ${unit}</b></small></div>
        <small>━　${name}</small><div class="graph"><small class="ticks">${[4,3,2,1,0].map(t=>'<span>'+t*step+'</span>').join('')}</small>
        <svg class="plot" viewBox="0 0 480 120" preserveAspectRatio="none"><path d="M0 0h480M0 30h480M0 60h480M0 90h480M0 120h480" stroke="var(--od-line)"/>
        <path d="M0 90L60 75L100 84L200 30L280 70L370 50L420 75L480 60" stroke="var(--od-chart-line)" stroke-width="2" vector-effect="non-scaling-stroke" fill="none"/></svg></div>
        <small class="between plotText">09:00 <span>21:00</span> 09:00</small><small>有效样本 1,440 · 范围 ${step} ${unit} – ${step*3} ${unit}</small></section>`
    }).join('')
    return base.split('<div class="grid two">')[0].replace('历史响应性能','GPU 历史趋势').replace('服务级 · 不按实例筛选','监控实例 demo · 所选物理 GPU').replace('刷新性能','刷新历史指标').replace('每 60 分钟聚合','每 1 分钟最多一个实际样本 · 1440 条').replace('</select>','</select>'+filter('GPU 0 · Demo'))+
      `<div class="grid two">${gpu}</div><div class="oldNote">${I.Info} ${before?'数据来自 Console PostgreSQL，保留 30 天。缺失区间不连线、不填零。7 天视图取每 5 分钟最后一条实际样本（非平均值）。GPU 为主机级物理设备指标，不代表 Stage 的资源归属。设备选项包含近期历史设备，不代表当前在线状态。':'数据保留 30 天，缺测处留空。7 天视图取每 5 分钟最后一个样本。'}</div></section>`
  }
  if(n===15)return appHeader('工具')+`<div class="split"><section class="stack toolsList"><div class="between"><h2>MCP 工具</h2><small>已启用 0 / 9</small></div>
    ${search('搜索工具名称或来源').replace('type="search"','type="search" value="example"')}${empty('没有匹配的工具','试试工具名称或来源。')}${btn('清除搜索')}<small>匹配 0 / 9 项</small></section>`+toolsPage().split('toolsList">')[1].split('</section>')[1]+'</section></div>'
  if(n===17||n===18){
    const auto=n===18
    return `<div class="between approval"><div><h1>用户管理</h1><p>${before?(auto?'通过 OIDC 登录的新用户自动启用为普通用户。':'通过 OIDC 登录的新用户需要管理员批准。'):(auto?'自动审批':'人工审批')}</p></div><b class="inset">0 人等待审批</b></div>`+
      panel('平台用户',search('搜索用户名、姓名或邮箱')+filter('全部状态')+filter('全部角色'),fields(['用户','角色','账号状态','最近登录','操作'],['demo','普通用户',dot(),time,action]))
  }
  if(n===19)return appHeader('日志')+panel('会话日志',search('搜索会话 ID 或密钥名称')+filter('全部状态')+filter('全部接入方式'),
    old('<small>时间使用 <b>中国标准时间</b></small>')+fields(['会话 ID','用户','状态','时长',before?'开始时间':'开始时间（中国标准时间）','操作'],['ses_demo','demo',dot('已结束',true),'00:00:45',time,action]))
  return mcp()
}
function extraDialog(){
  const drawer=n===16
  const content=drawer?`<div class="stack inset"><div class="between"><small>Endpoint</small>${dot()}</div>https://mcp.example.com/mcp</div>
    <div class="between"><small>引用 0 个应用</small>${btn('管理服务','Settings2')}</div>
    <div class="row divided"><h2>工具目录</h2><small>0 个工具</small><div class="push">${btn('更新','RotateCcw')}</div></div>
    <p class="empty">${I.Inbox}尚未发现工具</p>${old('<p class="empty">更新目录以获取工具说明和参数。</p>')}`:
    register()+(!before&&n!==20?`<div class="oldNote">${I.Info} ${n===21?'保存后将自动更新工具目录。':'保存后请先启用服务，再更新工具目录。'}</div>`:'')+btn('删除服务','','danger')
  odDialog($('dialog'),{title:drawer?'出行服务':'管理服务',content,drawer,submit:drawer?'':'保存'})
  if(!drawer)document.querySelectorAll('dialog input').forEach((e,i)=>e.value=['出行服务','demo',n===20?'https://mcp.example.com/mcp':'https://mcp.example.com/v2',''][i])
}

function draw(){
  document.documentElement.dataset.theme=params.has('dark')?'dark':'light'
  document.body.classList.toggle('before',before)
  const pages=[dashboard,apps,toolsPage,history,history,mcp,mcp,inference,performancePage,providers]
  const navIndex=[0,2,2,2,2,3,3,4,4,5,6,8,4,4,2,3,7,7,2,3,3,3][n-1]
  const names=['仪表盘','Playground','应用','MCP','推理服务','模型供应商','告警中心','用户管理','审计日志','系统设置']
  const links=['ChartNoAxesCombined','Mic','Blocks','Mcp','Workflow','Cloud','ShieldAlert','Users','ScrollText','Settings2']
  const groups={0:'个人',4:'推理管理',7:'系统管理'}
  document.body.innerHTML=`<aside><div class="brand"><i>${I.AudioLines}</i>OmniDuplex</div>
    ${names.map((name,i)=>(groups[i]?'<small>'+groups[i]+'</small>':'')+`<div class="navlink ${i===navIndex?'on':''}">${I[links[i]]}${name}</div>`).join('')}</aside>
    <header><div class="row crumb">${I.PanelLeft}<small>${navIndex<4?'个人':navIndex<7?'推理管理':'系统管理'}</small>${I.ChevronRight} ${names[navIndex]}</div>
    <div class="row">${params.has('dark')?I.Sun:I.Moon} ${I.Bell}<span class="sep"></span>${I.UserRound}<small class="wide">demo　管理员</small>${I.ChevronDown}</div></header>
    <main>${(pages[n-1]||extra)()}</main><dialog aria-labelledby="dialogTitle"></dialog>`
  const dialog=$('dialog')
  let selected=1
  function open(action){
    if(action==='close'){dialog.close();return}
    const inspect=action==='trace'
    const modal=action==='register'
    dialog.setAttribute('aria-labelledby',inspect?'traceTitle':'dialogTitle')
    odDialog(dialog,{title:modal?'注册 MCP 服务':chatTitle,content:modal?register():inspect?trace(selected):chat(),drawer:!modal,submit:modal?'保存':''})
    if(inspect){
      dialog.classList.add('inspect')
      $('[data-do="back"]').focus({preventScroll:true})
    }
    if(action==='back')dialog.querySelectorAll('[data-do="trace"]')[selected-1].focus()
    if(modal)$('dialog .primary').disabled=true
  }
  document.onclick=e=>{
    const b=e.target.closest('[data-do]')
    if(!b)return
    if(b.dataset.do==='trace')selected=Array.from(dialog.querySelectorAll('[data-do="trace"]')).indexOf(b)+1
    open(b.dataset.do)
  }
  dialog.oncancel=e=>{
    if(dialog.classList.contains('inspect')){e.preventDefault();open('back')}
  }
  dialog.onsubmit=e=>e.preventDefault()
  if(n===16||n>=20)extraDialog()
  if(n===14&&!before)$('.hintBox button').click()
  if(n===19)$('.tabs .on').scrollIntoView({block:'nearest',inline:'nearest'})
  if(n===7||n===4||n===5){
    const launch=$(n===7?'[data-do="register"]':'[data-do="history"]')
    launch.focus({preventScroll:true})
    launch.click()
    if(n===4)open('trace')
  }
}
if(scenes[n-1])draw()
else review()
