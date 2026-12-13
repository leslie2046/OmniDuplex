'use strict'
const config={site:'OmniDuplex',logo:0,origin:'https://console.example.com',issuer:'https://id.example.com',client:'omni-console',approval:0,total:32,limit:4,days:30,auditDays:180}
const marks=['AudioLines','Radio','Waves']
const settingsTabs=['settings','oidc','limits','retention']
const problems={
 forbidden:['403','无权访问','当前账号没有此页面的访问权限。可向管理员申请授权。','个人账户','account','ShieldAlert'],
 missing:['404','找不到此页面','链接可能已失效，或对应的资源已被删除。','我的应用','apps','FileQuestion'],
 failure:['500','服务暂时出错','请求未完成。若问题持续，请向管理员提供请求编号 demo_5038。','重试','sessions','ServerCrash'],
 expired:['登录过期','请重新登录','登录凭据已失效。重新通过 OIDC 验证身份后继续。','重新登录','','LockKeyhole'],
 maintenance:['维护中','控制台正在维护','预计 15:30 恢复访问。已建立的语音会话可继续使用。','检查恢复状态','sessions','Wrench']
}
Object.assign(pages,{settings:['系统设置','Settings2'],oidc:['OIDC 登录','Fingerprint'],limits:['准入与并发','Gauge'],retention:['日志保留','Archive'],logs:['Stage 日志','Terminal'],discovery:['模型发现','ScanSearch'],schema:['工具测试','Braces'],empty:['首次使用','Inbox'],loading:['加载中','Loader'],retry:['加载失败','CloudOff']})
admin.push('settings')
const parents={oidc:'settings',limits:'settings',retention:'settings',logs:'services',instance:'services',discovery:'providers',schema:'global',empty:'apps',loading:'apps',retry:'apps'}
for(const [k,v] of Object.entries(problems)){
 pages[k]=[v[0]+' · '+v[1],v[5]]
 screens[k]=()=>`<section class="problem stack">${tile(v[5])}<small>${v[0]}</small><h1>${v[1]}</h1><p>${v[2]}</p><div class="row">${v[4]?go(v[4],v[3],'ArrowRight','primary'):'<a class="btn primary" href="01-login.html">重新登录</a>'}${v[4]&&v[4]!=='sessions'?go('sessions','返回仪表盘'):''}</div></section>`
}
const numberField=(k,label,val,min=1,max=999,step=1)=>input(k,label,val,'',`type="number" required min="${min}" max="${max}" step="${step}"`)
const tabsFor=arr=>`<div class="tabs">${arr.map(k=>`<a href="#${k}" class="${page===k?'on':''}">${pages[k][0]}</a>`).join('')}</div>`
function settingsPage(){
 const c=config
 const fields={
 settings:input('site','站点名称',c.site,'','required maxlength="16"')+fieldSelect('logo','品牌图标',['声纹','广播','波形'],+c.logo)+input('origin','控制台地址',c.origin,'','required type="url"')+info('站点名称与图标显示在左侧导航。地址决定 OIDC 登录回调地址。'),
 oidc:input('issuer','Issuer',c.issuer,'','required type="url"')+input('client','Client ID',c.client,'','required')+field('Client Secret','<code class="sample">由部署环境注入 · 已配置</code>')+act('xoidc','测试当前配置','Plug'),
 limits:fieldSelect('approval','新用户首次登录',['等待管理员审批','自动启用为普通用户'],+c.approval)+numberField('total','全局并发会话上限',c.total)+numberField('limit','新用户默认并发上限',c.limit)+info('新用户默认值不会覆盖已有配额。达到全局上限后，仅拒绝新连接。'),
 retention:numberField('days','会话元数据保留天数',c.days,1,3650)+numberField('auditDays','审计日志保留天数',c.auditDays,1,3650)+info('每日 03:00 清理过期记录。缩短期限可能导致历史记录被永久删除。')
 }
 const side={
 settings:ident(marks[c.logo],e(c.site),'管理员 · 控制台')+`<div class="voice mini">${wave}</div>`,
 oidc:kv([['登录方式','OIDC · PKCE'],['身份标识','iss + sub'],['回调地址',`<code>${e(c.origin)}/auth/callback</code>`]])+info('请将完整回调地址加入身份提供方的允许列表。'),
 limits:kv([['角色','管理员 / 普通用户'],['用户并发','共享至名下所有应用'],['密钥','继承账号并发上限']])+go('users','调整已有用户配额','Users'),
 retention:kv([['原始音频','不保存'],['完整对话','不保存'],['凭证','隐藏原文']])+go('audit','查看审计日志','ScrollText')
 }
 return title('系统设置')+tabsFor(settingsTabs)+`<div class="split">${section(['站点与品牌','身份提供方','默认访问策略','数据生命周期'][settingsTabs.indexOf(page)],form('xsettings',fields[page],'保存设置'))}${section(['当前外观','接入信息','适用范围','隐私保护'][settingsTabs.indexOf(page)],side[page])}</div>`
}
function validUrl(str){try{const u=new URL(str);return u.protocol==='https:'&&!u.username&&!u.password&&!u.search&&!u.hash}catch{return false}}
function extraSubmit(id,v,fd){
 if(id==='xsettings'){
 if(v.origin&&!validUrl(v.origin)||v.issuer&&!validUrl(v.issuer))return '请使用不含凭据或查询参数的 HTTPS 地址'
 if(+v.limit>+v.total)return '用户上限不能超过全局并发'
 if(v.origin)v.origin=v.origin.replace(/\/+$/,'')
 const save=()=>{Object.assign(config,v);commit('保存系统设置',pages[page][0])}
 if(+v.days<+config.days||+v.auditDays<+config.auditDays||v.approval==='1'&&+config.approval===0||v.issuer&&v.issuer!==config.issuer||v.origin&&v.origin!==config.origin||v.client&&v.client!==config.client){
 confirmAction('确认变更',page==='retention'?'下次清理时将移除超过新期限的记录。':page==='limits'?'后续首次登录将自动获得普通用户权限。':'登录配置将改变，请确认身份提供方已同步配置。',save);return}
 save();return
 }
 if(id==='xsend'){if(!v.msg)return '请输入消息';lab.view=0;turn(v.msg);return}
 if(id==='xjson'){testSchema(v);return}
}
Object.assign(screens,{settings:settingsPage,oidc:settingsPage,limits:settingsPage,retention:settingsPage,
 empty:()=>title('我的应用')+`<section class="problem stack">${tile('Blocks')}<h2>创建第一个应用</h2><p>选择推理服务后，就可以调试对话并创建应用密钥。</p>${go('create','创建应用','Plus','primary')}</section>`,
 loading:()=>title('我的应用',go('apps','完成加载','ArrowRight'))+`<div class="grid" aria-busy="true">${'<section class="skeleton"><i></i><i></i><i></i></section>'.repeat(6)}</div>`,
 retry:()=>title('我的应用')+`<section class="problem stack">${tile('CloudOff')}<h2>未能加载应用列表</h2><p>读取应用时连接超时。请检查网络后重试。</p>${go('apps','重新加载','RotateCcw','primary')}</section>`
})


let lab,stream,logLines=[],paused=false,stageIndex=0,providerIndex=0,serverIndex=0,toolIndex=0
function resetExtra(){
 clearInterval(stream);paused=false;logLines=[]
 lab={turns:[],events:[],calls:[],muted:false,fn:false,temp:app()?.temp,max:app()?.max,voice:app()?.voice,prompt:app()?.prompt,collapsed:false,view:0}
 duration=0
}
const elapsed=()=>[Math.floor(duration/60),duration%60].map(n=>String(n).padStart(2,'0')).join(':')
function turn(msg,tool='',voice=false){
 if(!mic)return
 const stamp=elapsed()
 const reply=tool==='open_ticket'?'已在客户端打开工单页面。':tool?`已收到 ${tool} 的模拟结果。`:'收到，这是一条模拟回复。你可以继续说话，或选择工具测试调用。'
 lab.turns.push([stamp,msg,reply])
 lab.events.push(stamp+'  '+(voice?'input_audio_buffer.speech_started':'conversation.item.create'))
 if(tool){
 const kind=tool==='open_ticket'?'客户端 Function':'云端 MCP'
 lab.calls.push([stamp,kind,tool,kind==='云端 MCP'?86:24])
 lab.events.push(stamp+'  response.function_call_arguments.done · '+tool,stamp+'  conversation.item.create · function_call_output')
 }
 lab.events.push(stamp+'  response.done')
 render()
 const box=$('.conversation');if(box)box.scrollTop=box.scrollHeight
 if(!voice&&!tool)$('[name=msg]').focus()
}
function toggleMic(){
 if(mic){mic=false;clearInterval(timer);lab.events.push(elapsed()+'  连接结束');lab.fn=false;render();return}
 if(!ready(app()))return
 lab.events=['00:00  session.created','00:00  session.updated'];lab.turns=[];lab.calls=[];lab.muted=false
 lab.failed=false;duration=0;mic=true
 timer=setInterval(()=>{duration++;if($('time'))$('time').textContent=elapsed()},1000)
 turn('你好，请帮我测试一下语音连接。','',true)
}
function playground(){
 if(!apps.length)return firstApp('Playground')
 const a=app(),tools=a.mode===2?[]:activeTools(a),on=ready(a),l=lab
 const messages=l.turns.map(([t,q,r])=>`<div><small>${t}　我</small><p>${e(q)}</p><small>助手</small><p>${e(r)}</p></div>`).join('')
 const panels=[
 `<div class="conversation" aria-live="polite">${messages||blank('开始模拟通话后，用户和助手的消息会显示在这里。')}</div>`,
 table(['时间','执行方','名称','耗时','结果'],l.calls.map(([t,k,n,d],i)=>[t,k,e(n),d+' ms',act('xcall:'+i,'详情','','text')])),
 l.events.length?codeBlock(l.events.join('\n')).replace('复制示例','复制事件'):blank('暂无连接事件'),
 kv([['对话轮数',l.turns.length],['Token 用量',l.turns.reduce((sum,[,q,r])=>sum+Math.ceil((q.length+r.length)*1.5),0)],['首音延迟',l.turns.length?'438 ms':'—'],['模型响应',l.turns.length?stageRows(a.mode)[a.mode===2?0:2][2]+' ms':'—'],['工具调用',l.calls.length+' 次'],['工具总耗时',l.calls.reduce((n,c)=>n+c[3],0)+' ms']])+(l.turns.length?head('Stage 耗时')+kv(stageRows(a.mode).map(([n,,ms])=>[n,ms+' ms'])):'')
 ]

 const transcript=tabbar(['实时转写','工具记录','Realtime 事件','性能'],l.view)+panels[l.view]+(mic?`<form data-form="xsend" class="composer"><input aria-label="文本消息" name="msg" maxlength="500" placeholder="输入文本消息…" required><button class="primary">${I('Send')}发送</button></form>`:'')
 const toolPanel=a.mode===2?info('端到端模式未开放工具。'):`<div>${tools.map((t,i)=>line(`<code>${e(t)}</code>`,mic?act('xrun:'+i,'模拟调用','','text'):tag('云端 MCP'))).join('')||'<small>未授权云端工具</small>'}${line('<code>open_ticket</code>',l.fn?(mic?act('xrun:-1','模拟调用','','text'):tag('待注册')):act('xfn','注册 Function','','text'))}</div>`+info('Function 由客户端执行，断开后清除。')

 const header=title('Playground',`<div class="row labSettings"><button data-do="xpanel" aria-expanded="${!l.collapsed}" aria-controls="labControls">${I('SlidersHorizontal',16)}${l.collapsed?'展开配置':'收起配置'}</button></div>`)
 const status=mic?dot(l.muted?'已静音':'模拟通话中'):tag(l.failed?'连接超时':l.events.length?'已结束':'未连接')
 const call=`<section class="studio stack"><div class="between"><div class="row labPicker">${tile(a.ic)}${appChooser()}</div>${status}</div>
 <div class="voice room ${mic&&!l.muted?'live':''}">
 <div class="roomMeta">${e(modes[a.mode])}　·　${e(llm(a))}</div>
 <time>${elapsed()}</time>${wave}
 <div class="row labButtons">${mic?act('xmute',l.muted?'取消静音':'静音',l.muted?'MicOff':'Mic')+(!l.muted?act('xspeak','模拟说话','AudioLines'):'')+act('xinterrupt','打断','AudioLines'):''}${on?act('mic',mic?'结束通话':l.failed?'重新连接':'开始模拟通话',mic?'PhoneOff':'Mic',mic?'negative':'primary'):appStatus(a)}</div>
 </div>${l.failed?info('连接超时。重新连接会清除上次会话的调试记录。'):''}
 <div class="labNote"><small>使用短期票据模拟通话，不读取麦克风或连接外部服务。</small>${mic?act('xscenario','异常演示','','text'):!on?go('overview/'+active,'查看应用'):''}</div></section>`
 const panel=`<div class="stack" id="labControls" ${l.collapsed?'hidden':''}>${section('会话参数',
 (a.mode===2?info('使用端到端部署参数。'):kv([['Temperature',l.temp||'默认'],['最大输出',l.max?l.max+' tokens':'默认'],['音色',+l.voice?'服务默认':'Vivian']]))+
 `<div class="promptPreview"><small>系统提示词</small><p>${e(l.prompt||'使用服务默认提示词')}</p></div>`+
 `<small>${a.override?'调整仅用于本次调试。':'此应用已关闭客户端覆盖。'}</small>`,a.override?act('xparams','调整','SlidersHorizontal','text'):go('defaults','默认值'))}
 ${section('会话工具',toolPanel,go('tools','授权'))}${go('overview/'+active,'查看应用配置','ArrowUpRight','small')}</div>`
 return header+`<div class="labGrid ${l.collapsed?'full':''}"><div class="stack">${call}<section class="stack transcript">${transcript}${l.events.length?act('xclear','清空记录','Trash2','text'):''}</section></div>${panel}</div>`

}


const verified=new Set([0])
const candidates=()=>['chat-pro','chat-fast','reason-mini'].map(n=>n+'-'+(providerIndex+1))
function discovery(){
 const p=providers[providerIndex]||providers[providerIndex=0]
 if(!p)return title('模型发现')+go('providers','添加供应商')
 const rows=[...p.models.map(n=>modelIds[n]),...candidates().filter(n=>!providers.some(x=>x.models.some(id=>modelIds[id]===n)))]
 return title('模型发现',go('providers','返回供应商','ArrowLeft','small'),'模拟读取兼容接口的模型清单。登记后可在应用的 API 级联配置中选择。')+
 section('上游连接',fieldSelect('xp','供应商',providers.map(p=>p.name),providerIndex)+`<code>${e(p.host)}/models</code>`,act('provider:'+providerIndex,'管理连接','Settings2','small'))+
 section('可用模型',p.enabled?table(['模型 ID','登记状态','流式输出','工具调用','操作'],rows.map(n=>{
 const id=modelIds.lastIndexOf(n)
 return [e(n),id<0?tag('新发现',true):dot('已登记'),id>=0&&(id<3||verified.has(id))?'支持':'待验证',verified.has(id)?'支持':'待验证',id<0?act('xadd:'+candidates().indexOf(n),'登记','Plus','text'):`<div class="row">${act('probe:'+providerIndex+':'+id,'能力测试','','text')}${act('xremove:'+id,'移除','','text danger')}</div>`]
 })):info('连接已停用，请在供应商详情中启用。'),act('addModel:'+providerIndex,'手动添加','Plus','small'))
}
function schemaData(){
 const s=servers[serverIndex],n=s.allowed[toolIndex]
 const [key,value]=({lookup:['order_id','OD-1024'],tracking:['order_id','OD-1024'],forecast:['city','上海'],current:['city','上海'],now:['timezone','Asia/Shanghai'],create_event:['title','项目例会'],list_events:['date','2026-12-13'],list_docs:['folder','售后']})[n]||['query','退货政策']
 return {s,n,key,value}
}
function schemaPage(){
 const s=servers[serverIndex]||servers[serverIndex=0]
 const top=title('工具测试',go('global','返回 MCP','ArrowLeft','small'),'在本地检查参数并预览返回结构，不发送请求或执行写入。')
 if(!s)return top+blank('请先添加服务')
 const pick=fieldSelect('xs','服务',servers.map(s=>s.name),serverIndex)
 if(!s.enabled||!s.allowed.length)return top+section('服务',pick+info('当前服务停用或未开放工具。'))
 if(!s.allowed[toolIndex])toolIndex=0
 const {n,key,value}=schemaData()
 const spec={type:'object',properties:{[key]:{type:'string',minLength:1}},required:[key],additionalProperties:false}
 return top+`<div class="grid two">${section('工具定义',pick+fieldSelect('xt','已开放工具',s.allowed.map(t=>s.labels[s.tools.indexOf(t)]),toolIndex)+`<code>${e(toolName(s,n))}</code><h3>Input Schema</h3>`+codeBlock(JSON.stringify(spec,null,2)))}${section('模拟调用',form('xjson',field('参数 JSON',`<textarea class="mono" name="json" rows="6" required>${e(JSON.stringify({[key]:value},null,2))}</textarea>`),'运行测试')+'<div id="result" aria-live="polite">'+blank('运行后查看结果')+'</div>')}</div>`
}
function testSchema(v){
 const {key,n}=schemaData()
 let data
 try{data=JSON.parse(v.json)}catch{$('#result').innerHTML=info('JSON 语法错误，请检查引号和逗号。');return}
 $('#result').innerHTML=typeof data?.[key]==='string'&&data[key].trim()&&Object.keys(data).length===1?dot('模拟成功 · 86 ms')+codeBlock(JSON.stringify({content:[{type:'text',text:n+' · '+data[key]+' · 示例结果'}],isError:false},null,2)):info('仅允许字段 '+key+'，值必须为非空字符串。')
}
function logs(){
 clearInterval(stream)
 const rows=stageRows(svc)
 if(!rows[stageIndex])stageIndex=0
 const [name,m,t,g]=rows[stageIndex]
 const next=()=>{
 const now=new Date().toTimeString().slice(0,8)
 logLines.push(`${now}  INFO   ${name}  inference.done   ${t+logLines.length%7} ms`)
 if(logLines.length>80)logLines.shift()
 const box=$('#stream')
 if(box){box.textContent=logLines.join('\n');box.scrollTop=box.scrollHeight}
 }
 if(!logLines.length)logLines.push(`14:26:00  INFO   ${name}  worker.ready`, `14:26:01  INFO   ${name}  request.accepted`, `14:26:02  INFO   ${name}  inference.done   ${t} ms`)
 if(!paused)stream=setInterval(next,2000)
 return title('Stage 日志',go('instance/'+svc,'返回服务详情','ArrowLeft','small'),'模拟实时日志，仅展示运行信息。')+`<div class="bar">${servicePicker()}${choose('xstage',rows.map(r=>r[0]),stageIndex,'阶段')}${paused?tag('已暂停'):dot('实时更新')}</div><div class="split">${section('运行日志',`<pre id="stream" class="sample">${e(logLines.join('\n'))}</pre>`,act('xpause',paused?'继续':'暂停',paused?'Play':'Pause','small'))}<div class="stack">${section('阶段信息',kv([['名称',name],['模型或进程',m],['资源',g],['平均耗时',t+' ms']]))}${section('耗时趋势 · ms',chart('平均耗时',2))}</div></div>`
}
Object.assign(screens,{discovery,schema:schemaPage,logs})
document.addEventListener('change',ev=>{
 const {name,value}=ev.target
 if(name==='xp')providerIndex=+value
 else if(name==='xs'){serverIndex=+value;toolIndex=0}
 else if(name==='xt')toolIndex=+value
 else if(name==='xstage'){stageIndex=+value;logLines=[];history.replaceState(null,'','#logs/'+svc+'-'+stageIndex)}
 else return
 render()
})


function extraAction(cmd,i,j,el){
 const a=app(),p=providers[providerIndex]
 switch(cmd){
 case 'xoidc':{
 const data=new FormData(el.form)
 if(!validUrl(data.get('issuer'))||!data.get('client').trim())return toast('请检查 Issuer 与 Client ID')
 return modal('OIDC 配置检查',kv([['Issuer',e(data.get('issuer'))],['地址格式',dot('通过')],['发现文档','模拟可用'],['签名密钥','模拟可用']])+info('仅检查本地输入。未访问身份服务，未保存修改。'))}
 case 'xpanel':lab.collapsed=!lab.collapsed;$('#labControls').hidden=lab.collapsed;$('.labGrid').classList.toggle('full',lab.collapsed);el.setAttribute('aria-expanded',String(!lab.collapsed));el.lastChild.textContent=lab.collapsed?'展开配置':'收起配置';return
 case 'xparams':return modal('调整会话参数',(a.mode===2?'':numberField('temp','Temperature',lab.temp||0.7,0,2,.1)+numberField('max','最大输出 Token',lab.max||512,1,65536)+fieldSelect('voice','音色',['Vivian','使用服务默认音色'],+lab.voice))+field('系统提示词',`<textarea name="prompt" rows="4" placeholder="使用服务默认提示词">${e(lab.prompt)}</textarea>`)+info('仅影响当前调试，不修改应用默认值。'),v=>{Object.assign(lab,v);if(mic)lab.events.push(elapsed()+'  session.updated');dialog.close();render()},'应用')
 case 'xfn':return modal('注册客户端 Function',codeBlock(functionSample)+info('仅注册到本次模拟连接。'),()=>{
 if(activeTools(a).includes('open_ticket'))return '名称与云端工具冲突'
 lab.fn=true;if(mic)lab.events.push(elapsed()+'  session.updated · open_ticket');dialog.close();render()
 },'注册')
 case 'xscenario':return modal('模拟异常',info('观察会话在打断与连接故障下的表现。')+act('xinterrupt','打断回复','AudioLines')+act('xdrop','模拟连接超时','CloudOff'))
 case 'xinterrupt':dialog.close();lab.events.push(elapsed()+'  response.cancel');lab.turns.push([elapsed(),'我要补充一下。','已停止播放，等待新的输入。']);lab.view=0;break
 case 'xdrop':dialog.close();toggleMic();lab.events.push(elapsed()+'  error · connection_timeout');lab.view=2;lab.failed=true;break
 case 'xmute':lab.muted=!lab.muted;break
 case 'xspeak':lab.view=0;return turn('继续测试语音输入。','',true)
 case 'xrun':{const n=i===-1?'open_ticket':activeTools(a)[i];lab.view=1;return turn('测试 '+n,n)}
 case 'xcall':{const [t,k,n,d]=lab.calls[i];return drawer('调用详情',kv([['工具',e(n)],['执行方',k],['时间',t],['耗时',d+' ms'],['状态',dot('模拟成功')]])+codeBlock(JSON.stringify({name:n,result:{ok:true,simulated:true}},null,2)))}
 case 'xclear':return confirmAction('清空记录','仅清空当前调试的转写、事件与性能记录。',()=>{lab.turns=[];lab.calls=[];lab.events=[];dialog.close();render()})
 case 'xpause':paused=!paused;break
 case 'xlogs':stageIndex=i;return nav('logs/'+svc+'-'+i)
 case 'xdiscover':providerIndex=i;return nav('discovery')
 case 'xschema':serverIndex=i;toolIndex=0;return nav('schema')
 case 'xadd':{const name=candidates()[i];return modal('登记模型',info(e(name)+' 将出现在应用模型选择列表中。'),()=>{p.models.push(modelIds.push(name)-1);commit('登记模型',name)},'确认登记')}
 case 'xremove':{
 if(bindings(p).some(a=>a.model===i))return modal('无法移除',info('请先修改引用该模型的应用配置。'))
 return confirmAction('移除模型','仅移除本地登记，供应商的模型不受影响。',()=>{const name=modelIds[i];p.models.splice(p.models.indexOf(i),1);verified.delete(i);commit('移除模型',name)})}
 case 'xprobe':{
 const target=providers[i],id=Number.isInteger(j)?j:target.models[0]
 if(!target.enabled)return modal('测试失败',info('供应商已停用，请先启用连接。'))
 if(id!==undefined)verified.add(id)
 render()
 return modal('能力测试 · 模拟结果',kv([['供应商',e(target.name)],['接口连接',dot('可用')],['模型',e(modelIds[id]||'尚未登记')],['流式首段',id===undefined?'—':'182 ms'],['工具调用',id===undefined?'—':dot('通过')],['网络请求','未发出']])+act('xdiscover:'+i,'发现模型','ScanSearch'))}
 case 'xkey':{
 const k=a.keys[i]
 return drawer('密钥权限与配额',ident('KeyRound',e(k.name),e(k.prefix)+'…')+kv([['状态',k.live?dot('有效'):dot('已吊销','off')],['应用',e(a.name)],['模型',e(llm(a))],['权限','仅建立本应用会话'],['到期日',k.expires],['用户共享并发',users[2].quota],['全局并发',config.total]])+head('继承的云端工具')+(a.mode!==2&&activeTools(a).length?activeTools(a).map(t=>`<code>${e(t)}</code>`).join(''):info('没有可调用的云端工具'))+go('tools','查看应用授权','ArrowRight')+info('密钥不授予管理权限。客户端 Function 仅对注册它的会话生效。'))}
 }
 render()
}
route()
