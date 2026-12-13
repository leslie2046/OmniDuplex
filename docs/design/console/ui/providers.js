
'use strict'
// Local prototype. Never send, persist or redisplay a credential.
const modelKinds=['LLM','ASR']
const modelInfo=modelIds.map((id,i)=>({alias:['Qwen 3.5 · 9B','Qwen 3.5 · 4B','Chat Small'][i],type:0,enabled:true,verified:i===0}))
const availableLLMs=p=>p.enabled&&p.configured?p.models.filter(n=>modelInfo[n].enabled&&modelInfo[n].type===0):[]
const modelRefs=n=>everyone().filter(a=>a.mode===1&&a.model===n)
function addEntry(p,id,type,alias=id,other={}){
 const n=modelIds.push(id)-1
 modelInfo[n]={alias,type,enabled:true,...other}
 p.models.push(n)
}
const presets=[
 ['vLLM','vllm.ico','vllm',true],['Moonshot','moonshot.svg','moonshot',false,86.20],
 ['千问','qianwen.svg','qwen'],['DeepSeek','deepseek.ico','deepseek',false,215.80],['硅基流动','siliconflow.ico','silicon',false,42.35],
 ['Xinference','xinference.png','xinference',true],['MiniMax','minimax.svg','minimax'],['火山方舟','volcengine.svg','ark'],['阿里云百炼','aliyun.ico','bailian'],['讯飞星辰 MaaS','xunfei.ico','spark'],['华为云 MaaS','huaweiyun.ico','huawei']
]
presets.forEach(([name,logo,slug,local=false,balance],i)=>{
 const configured=i<5
 const p={name,logo,local,balance,configured,enabled:configured,hasKey:configured&&!local,host:`https://${slug}.example.com/v1`,models:providers[i]?.models||[]}
 providers[i]=p
})
addEntry(providers[0],'whisper-large-v3',1,'Whisper · Large V3',{enabled:false})
addEntry(providers[1],'kimi-k2',0,'Kimi K2')
addEntry(providers[2],'qwen3-asr-flash',1,'Qwen3 ASR Flash')
addEntry(providers[2],'qwen-plus',0,'Qwen Plus')
addEntry(providers[3],'deepseek-chat',0,'DeepSeek Chat')
addEntry(providers[4],'Qwen/Qwen3-8B',0)
let providerIndex=0,kind=-1,importList=null
function resetCatalog(){kind=-1;importList=null;if(!providers[providerIndex])providerIndex=0}
const badge=p=>`<span class="pvMark" aria-hidden="true">${p.logo
 ? `<img src="ui/provider-logos/${p.logo}" alt="">` : I('Boxes',22)}</span>`
document.addEventListener('error',event=>{
 const img=event.target
 if(img.matches?.('.pvMark img')) img.parentElement.innerHTML=I('Boxes',22)
},true)
const pvSwitch=(key,on,label)=>`<button type="button" class="pvSwitch" role="switch" aria-label="${e(label)}" aria-checked="${!!on}" data-do="${key}"></button>`
const pvKinds=(ids,selected,cmd,types=modelKinds)=>`<div class="pvKinds">${['全部',...types].map((t,i)=>act(cmd+':'+(i-1),t+` <small>${i?ids.filter(k=>k===i-1).length:ids.length}</small>`,'',selected===i-1?'picked':'')).join('')}</div>`
const pvStatus=p=>!p.configured?dot('未配置','off'):p.enabled?dot('已启用'):dot('已停用','off')
const norm=s=>s.trim().toLowerCase()
function providerPage(){
 const query=norm(filter)
 const relevant=p=>p.models.filter(n=>!query||norm([p.name,modelInfo[n].alias,modelIds[n]].join(' ')).includes(query))
 const filtered=p=>relevant(p).filter(n=>kind===-1||modelInfo[n].type===kind)
 const visible=providers.filter(p=>(!modeFilter||(modeFilter===1?p.enabled:modeFilter===2?!p.configured:p.configured&&!p.enabled))&&(filtered(p).length||kind===-1&&norm(p.name).includes(query)))
 if(visible.length&&!visible.includes(providers[providerIndex]))providerIndex=providers.indexOf(visible[0])
 const p=providers[providerIndex],i=providerIndex
 if(offset>=filtered(p).length)offset=0
 const top=title('模型供应商',act('pvNew','添加供应商','Plus','primary'),'管理语言模型（LLM）和语音识别模型（ASR）。API 级联应用仅可选择已启用的 LLM。')+
 `<div class="between pvFilter">${pvKinds(providers.flatMap(x=>x.models.map(n=>modelInfo[n].type)),kind,'pvKind')}${search('搜索供应商、模型或别名',['全部状态','已启用','未配置','已停用'])}</div>`
 if(!visible.length)return top+section('供应商',`<div class="empty">没有匹配的供应商或模型${act('pvReset','重置筛选','RotateCcw','small')}</div>`)
 const rail=`<section class="pvRail">${head('供应商',tag(visible.length))}<div>${visible.map(x=>`<button type="button" data-do="pvPick:${providers.indexOf(x)}" aria-pressed="${x===p}">${badge(x)}<span>${e(x.name)}<small>${x.configured?filtered(x).length+' 个模型':'未配置'}</small></span><i class="${x.enabled?'ok':''}"></i></button>`).join('')}</div></section>`
 const summary=`<section class="pvSummary stack"><div class="between"><div class="row">${badge(p)}<h2>${e(p.name)}</h2>${pvStatus(p)}</div><div class="row">${act('pvConfig:'+i,'连接配置','Settings2','small')}${p.configured?pvSwitch('pvPower:'+i,p.enabled,'启用供应商 '+p.name):''}</div></div>
 <div class="pvFacts">${pair('连接地址',`<code>${e(p.host)}</code>`)}${pair('可选 LLM',availableLLMs(p).length)}${pair('引用应用',bindings(p).length)}${p.balance!=null&&p.configured?pair('账户余额',act('pvBalance:'+i,'¥ '+p.balance.toFixed(2),'RotateCcw','text')):''}</div></section>`
 const actions=`<div class="row">${act('pvImport:'+i,'批量导入','ScanSearch','small')}${act('pvModel:'+i,'添加模型','Plus','small primary')}</div>`
 const list=filtered(p)
 const modelRows=list.slice(offset,offset+6).map(n=>{
 const m=modelInfo[n]
 return `<div class="pvRow"><div><button class="text pvName" data-do="pvModel:${i}:${n}">${e(m.alias)}</button><small class="mono">${e(modelIds[n])}</small></div><div>${tag(modelKinds[m.type],m.type===0)}</div><small>${modelRefs(n).length} 个应用</small><div class="row">${act('pvTest:'+i+':'+n,m.verified?'已验证':'测试','','text')}${pvSwitch('pvToggle:'+i+':'+n,m.enabled,'启用模型 '+m.alias)}${act('pvModel:'+i+':'+n,'','Pencil','ghost').replace('aria-label="Pencil"','aria-label="编辑模型"')}</div></div>`
 }).join('')
 const pagination=list.length>6?`<div class="between"><small>共 ${list.length} 个模型</small><div class="row">${offset?act('prev','','ChevronLeft','small'):''}${1+offset/6} / ${Math.ceil(list.length/6)}${offset+6<list.length?act('next','','ChevronRight','small'):''}</div></div>`:''
 const content=section('模型目录',list.length?`<div class="pvRows"><div class="pvRow pvLabels"><span>别名 / 模型 ID</span><span>类型</span><span>引用</span><span>验证与启用</span></div>${modelRows}</div>`+pagination:blank('尚未添加模型，可批量导入或手动添加。'),actions)
 return top+`<div class="pvLayout">${rail}<div class="stack">${summary}${content}${!p.enabled?info('保存配置后启用供应商，应用才能使用其模型。'):''}<small>离线演示 · 连接、模型和余额均为示例，不发送网络请求。</small></div></div>`
}


function credentials(p,model){
 const saved=model?.custom?model:p
 return input('host','服务器 URL',saved.host,'https://gateway.example.com/v1','required type="url"')+
 field('API Key'+(p.local?'（可选）':''),`<input name="secret" type="password" autocomplete="off" placeholder="${saved.hasKey?'已保存，留空沿用':'仅填写演示值'}">`,'请勿输入真实密钥。本原型仅模拟验证。')
}
function validateConnection(p,v,m){
 const stored=m?.custom?m:p
 if(!safeHost(v.host)&&!(p.local&&/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/[\w./-]*)?$/.test(v.host)))return '请填写 HTTPS 服务地址，自托管演示也可使用本机 HTTP 地址。'
 if(!v.secret&&stored.hasKey&&stored.host!==v.host)return '地址已变更，请重新填写演示密钥。'
 if(!p.local&&!v.secret&&!stored.hasKey)return '请填写演示 API Key。'
 if(v.secret==='invalid')return '模拟验证失败，请检查凭据。'
 return ''
}
const verifyBar=`<div class="row">${act('pvVerify','验证连接','Plug','small')}<span class="pvFeedback" role="status"></span></div>`
const formValues=form=>Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,v.trim()]))
function saveCredentials(p,v){
 p.host=v.host;p.hasKey=!!v.secret||!!p.hasKey
 if(!p.configured)p.enabled=true
 p.configured=true
}
function clearCatalog(){filter='';modeFilter=offset=0;kind=-1}
function editConnection(i){
 const fresh=!providers[i]
 const p=providers[i]||{name:'',host:'',models:[],local:true,custom:true}
 modal(fresh?'添加供应商':e(p.name)+' · 连接配置',(p.custom?input('name','供应商名称',p.name,'自定义兼容服务','required maxlength="32"'):'')+
 credentials(p)+verifyBar+info(`共 ${bindings(p).length} 个应用引用此供应商。验证不会保存更改。`)+
 (!fresh&&p.custom?act('pvDelete:'+i,'删除供应商','Trash2','text danger'):''),v=>{
 const error=validateConnection(p,v)
 if(error)return error
 if(p.custom){
 if(providers.some(x=>x!==p&&norm(x.name)===norm(v.name)))return '已存在同名供应商'
 p.name=v.name
 }
 if(fresh)providerIndex=providers.push(p)-1
 saveCredentials(p,v);clearCatalog()
 p.models.forEach(n=>{if(!modelInfo[n].custom)modelInfo[n].verified=false})
 commit('保存供应商连接',p.name)
 },'保存连接')
 if(fresh)$('dialog form').dataset.fresh='1'
}
function editCatalogModel(i,n){
 const p=providers[i],m=modelInfo[n],locked=modelRefs(n).length>0
 const model=m||{type:Math.max(0,kind),alias:''}
 const selected=!!model.custom||!p.configured
 const inputId=input('model','上游模型 ID',modelIds[n]||'','例如 Qwen/Qwen3-8B','maxlength="120" required'+(locked?' readonly':''))
 modal(m?'编辑模型':'添加模型',ident('Boxes',e(p.name),m?'模型配置':'手动登记')+fieldSelect('kind','模型类型',modelKinds,model.type)+inputId+
 input('alias','模型别名',model.alias,'默认与模型 ID 相同','maxlength="120"')+
 check('custom','单独设置模型凭据',selected)+`<div class="stack pvCred" ${selected?'':'hidden'}>${credentials(p,m).replace('required type="url"','type="url"')}</div>`+verifyBar+
 (locked?info('此模型已绑定应用。仅可更改别名或凭据。'):m?act('pvRemove:'+i+':'+n,'移除模型','Trash2','text danger'):'')+
 (!p.configured?info('首次登记时，此连接也将作为供应商的默认连接。'):''),v=>{
 if(!locked&&!modelKinds[+v.kind])return '请选择 LLM 或 ASR'
 if(!v.model)return '请填写上游模型 ID'
 const alias=v.alias||v.model
 if(p.models.some(k=>k!==n&&norm(modelInfo[k].alias)===norm(alias)))return '该供应商下的模型别名已存在。'
 if(locked&&modelIds[n]!==v.model)return '请先解除应用绑定。'
 if(!m&&p.models.length>=500)return '每个供应商最多登记 500 个模型。'
 if(!v.custom&&!p.configured)return '请设置模型凭据或先配置供应商。'
 if(v.custom){
 const error=validateConnection(p,v,m)
 if(error)return error
 if(!p.configured)saveCredentials(p,v)
 }
 const meta={alias,type:locked?m.type:+v.kind,custom:!!v.custom,host:v.custom?v.host:'',hasKey:!!v.custom&&!!(v.secret||(m?.custom?m.hasKey:p.hasKey)),verified:false}
 if(m){modelIds[n]=v.model;Object.assign(m,meta)}
 else addEntry(p,v.model,+v.kind,alias,meta)
 clearCatalog();commit(m?'编辑模型':'添加模型',alias)
 },'保存模型',false,true)
 if(!selected)for(const input of document.querySelectorAll('.pvCred input'))input.disabled=true
 if(m)$('dialog form').dataset.modelId=n
 if(locked)$('dialog [name=kind]').disabled=true
 $('dialog form').dataset.editor='model'
}
function providerAction(cmd,i,j,el){
 const p=providers[i],m=modelInfo[j]
 switch(cmd){
 case 'pvReset':clearCatalog();break
 case 'pvNew':return editConnection(-1)
 case 'pvConfig':return editConnection(i)
 case 'pvModel':return editCatalogModel(i,j)
 case 'pvPick':providerIndex=i;offset=0;break
 case 'pvKind':kind=i;offset=0;break
 case 'pvImport':providerIndex=i;return nav('discovery')
 case 'pvDelete':return bindings(p).length?modal('无法删除',info('请先解除应用绑定。')):confirmAction('删除供应商','将同时移除该供应商的模型和凭据。',()=>{providers.splice(i,1);providerIndex=0;clearCatalog();commit('删除供应商',p.name)})
 case 'pvPower':return confirmAction(p.enabled?'停用供应商':'启用供应商',`涉及 ${bindings(p).length} 个应用。停用后相关应用无法建立新会话。`,()=>{p.enabled=!p.enabled;commit(p.enabled?'启用供应商':'停用供应商',p.name)})
 case 'pvToggle':{
 const apply=()=>{m.enabled=!m.enabled;commit(m.enabled?'启用模型':'停用模型',m.alias)}
 return m.enabled&&modelRefs(j).length?confirmAction('停用模型','受影响的应用将无法建立新会话。涉及 '+modelRefs(j).map(a=>e(a.name)).join('、'),apply):apply()}
 case 'pvRemove':return confirmAction('移除模型','仅从本地目录移除 '+e(m.alias)+'，上游不受影响。',()=>{p.models.splice(p.models.indexOf(j),1);offset=0;commit('移除模型',m.alias)})
 case 'pvBalance':return modal('账户余额',kv([['供应商',e(p.name)],['可用余额','CNY '+p.balance.toFixed(2)],['刷新时间',new Date().toTimeString().slice(0,8)]])+info('模拟查询结果，不访问供应商接口。'))
 case 'pvTest':
 if(!p.enabled||!m.enabled)return modal('无法测试',info('请先启用供应商和模型。'))
 m.verified=true;render()
 return modal('能力测试 · 模拟结果',kv([['供应商',e(p.name)],['模型',e(modelIds[j])],['模型类型',modelKinds[m.type]],['连接',dot('验证成功')],...(m.type===0?[['流式首段','182 ms'],['工具调用',dot('通过')]]:[['语音识别',dot('通过')],['首段转写','96 ms']]),['网络请求','未发出']]))
 case 'pvVerify':case 'pvFetch':{
 const form=el.form,v=formValues(form),current=providers[providerIndex]
 const inherited=form.dataset.editor==='model'&&!v.custom
 const target=form.dataset.fresh?{local:true}:current
 const model=form.dataset.modelId?modelInfo[+form.dataset.modelId]:null
 const err=inherited?(current.configured?'':'请先配置供应商'):validateConnection(target,v,model)
 form.querySelector('.pvFeedback').innerHTML=err?`<small class="danger">${err}</small>`:dot('模拟验证成功')
 if(!err&&cmd==='pvFetch'){fetchCatalog(current);$('#pvResults').scrollIntoView({block:'nearest'})}
 return}
 case 'pvAll':case 'pvNone':case 'pvCategory':return importAction(cmd,i)
 }
 render()
}


function discovery(){
 const p=providers[providerIndex]
 return title('批量导入模型',go('providers','返回供应商','ArrowLeft','small'),'先验证连接并获取目录。只有保存所选模型时才会更新供应商配置。')+
 `<form class="stack" data-form="pvBatch"><section class="stack">${head('01　连接供应商',tag('离线模拟'))}<div class="pvInputs">${fieldSelect('pvSource','供应商',providers.map(x=>x.name),providerIndex)}${credentials(p)}</div><div class="bar">${act('pvVerify','验证连接','Plug')}${act('pvFetch','获取模型列表','ScanSearch','primary')}<span class="pvFeedback" role="status"></span></div></section>
 <section class="stack">${head('02　选择模型','<small id="pvCount"></small>')}<div id="pvResults">${blank('获取列表后，在这里选择要导入的模型。')}</div><div class="between rule"><small>已添加的模型不会重复导入。</small><button id="pvSave" class="primary" disabled>保存所选模型（0）</button></div></section></form>`
}
function fetchCatalog(p){
 const remote=[['qwen3.5-9b',0],['qwen3-32b',0],['qwen3-asr-1.7b',1],['whisper-large-v3',1],['qwen3-8b',0]]
 importList={category:-1,query:'',items:remote.filter(([,type])=>modelKinds[type]).map(([id,type])=>({id,type,added:p.models.some(n=>modelIds[n]===id),selected:false}))}
 $('#pvResults').innerHTML=`<div class="stack"><div class="between"><div id="pvCategories"></div><input class="pvQuery" type="search" aria-label="搜索模型" placeholder="搜索模型" name="pvQuery"></div><div class="bar">${act('pvAll','全选当前结果','','small')}${act('pvNone','取消当前选择','','small')}<small>仅显示 LLM 和 ASR 模型</small></div><div id="pvChoices"></div></div>`
 showChoices()
}
const inResult=r=>(importList.category===-1||r.type===importList.category)&&norm(r.id).includes(norm(importList.query))
function showChoices(){
 const list=importList.items
 $('#pvCategories').innerHTML=pvKinds(list.map(r=>r.type),importList.category,'pvCategory',modelKinds)
 $('#pvChoices').innerHTML=list.map((r,i)=>!inResult(r)?'':`<div class="between line"><label class="row"><input type="checkbox" data-choice="${i}" ${r.selected?'checked':''} ${r.added?'disabled':''}><code>${e(r.id)}</code></label><div class="row">${tag(modelKinds[r.type])}${r.added?dot('已添加','off'):''}</div></div>`).join('')||blank('没有符合条件的模型')
 updateTotal()
}
function updateTotal(){
 const count=importList.items.filter(r=>r.selected).length
 $('#pvCount').textContent=`已选 ${count} / ${importList.items.length}`
 $('#pvSave').disabled=!count
 $('#pvSave').textContent=`保存所选模型（${count}）`
}
function importAction(cmd,i){
 if(cmd==='pvCategory')importList.category=i
 else importList.items.filter(inResult).forEach(r=>{if(!r.added&&modelKinds[r.type])r.selected=cmd==='pvAll'})
 showChoices()
}
function saveCatalog(v){
 const p=providers[providerIndex],items=importList?.items.filter(r=>r.selected&&!r.added&&modelKinds[r.type])
 if(!items?.length)return '请选择模型'
 const error=validateConnection(p,v)
 if(error)return error
 if(p.models.length+items.length>500)return '最多可登记 500 个模型'
 if(items.some(r=>p.models.some(n=>norm(modelInfo[n].alias)===norm(r.id))))return '存在同名别名，请先修改或取消勾选对应模型。'
 if(v.secret||p.host!==v.host)p.models.forEach(n=>{if(!modelInfo[n].custom)modelInfo[n].verified=false})
 saveCredentials(p,v)
 items.forEach(r=>addEntry(p,r.id,r.type))
 clearCatalog();commit('导入 '+items.length+' 个模型',p.name);nav('providers')
}
document.addEventListener('input',ev=>{
 const t=ev.target
 if(t.name==='pvQuery'){importList.query=t.value;showChoices()}
 if(t.closest('form')?.querySelector('.pvFeedback')&&t.name!=='pvQuery'&&!t.dataset.choice){
 t.form.querySelector('.pvFeedback').textContent=''
 if(page==='discovery'&&importList){
 importList=null;$('#pvResults').innerHTML=blank('连接已更改，请重新获取列表。');$('#pvSave').disabled=true;$('#pvSave').textContent='保存所选模型（0）';$('#pvCount').textContent=''
 }
 }
})
document.addEventListener('change',ev=>{
 const t=ev.target
 if(t.name==='custom'&&$('.pvCred')){$('.pvCred').hidden=!t.checked;for(const input of document.querySelectorAll('.pvCred input'))input.disabled=!t.checked}
 if(t.name==='pvSource'){providerIndex=+t.value;importList=null;render()}
 if(t.dataset.choice){importList.items[+t.dataset.choice].selected=t.checked;updateTotal()}
})
