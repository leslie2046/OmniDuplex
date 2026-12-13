'use strict'
// Transcript and timings are synthetic. Derive every view from the same turns.
// Synthetic usage from the same turn boundaries as the transcript.
function turnUsage(s){
 const [minutes,seconds]=s.duration.split(':').map(Number)
 const duration=minutes*60+seconds
 const count=s.row<17?3:1+(s.row*7+seconds)%3
 return Array.from({length:count},(_,i)=>({
 at:[1,Math.floor(duration*.34),Math.floor(duration*.68)][i],
 input:86+(s.row*17)%113+i*74,
 output:s.status==='失败'&&i===count-1?0:26+(s.row*7+i*37)%61
 }))
}
function sessionTurns(s){
 const customer=s.a.id==='app_8f3a2b'&&s.mode!==2
 const script=customer?[
 ['我想查一下昨天买的耳机发货了吗？','可以，请告诉我订单号的后四位。'],
 ['尾号是 1024。','查到了，包裹今天上午已经发出，预计明天下午送达。',['orders__lookup','云端 MCP',108]],
 ['我想改收货地址，能帮我打开工单吗？','已打开工单页面。请填写新地址，提交后客服会联系你确认。',['open_ticket','客户端 Function',42]]
 ]:[
 ['我准备做一个三分钟的项目汇报，怎么安排时间？','可以用半分钟讲目标，两分钟展示成果，最后半分钟说下一步计划。'],
 ['成果部分应该重点讲什么？','挑一个最能说明变化的指标，先说之前的情况，再展示改进后的结果。'],
 ['帮我想一句开场白。','过去一个月，我们集中解决了一个问题：怎样让用户更快完成第一次操作？']
 ]
 const usage=turnUsage(s)
 return script.slice(0,usage.length).map(([question,answer,tool],i)=>{
 const failed=s.status==='失败'&&i===usage.length-1
 const {at,input,output}=usage[i]
 const start=at*1000+1600
 const stages=s.mode===2?[['输入处理',42+i*4],['MiniCPM-o',173+i*18],['音频交付',24]]:
 [['语音识别',54+i*6],['回复判断',27+i*3],['语言模型',(s.mode===1?198:129)+i*23],['语音合成',66+i*4],['音频交付',24]]
 if(i===0){
 const ratio=(s.lat-24)/stages.reduce((n,r)=>n+r[1],0)
 for(const stage of stages)stage[1]=Math.round(stage[1]*ratio)
 }
 if(tool&&!failed)stages.splice(3,0,[tool[1],tool[2]],['模型续答',73])
 if(failed)stages.splice(s.mode===2?1:2,stages.length,[s.mode===2?'MiniCPM-o':'语言模型',5000])
 let total=0
 const spans=stages.map(([name,ms])=>{const from=total;total+=ms;return {name,ms,from}})
 const events=[[start,'response.created','请求响应']]
 if(tool&&!failed){
 const call=spans[3]
 events.push([start+call.from,'response.function_call_arguments.done',tool[0]],[start+call.from+call.ms,'conversation.item.create','工具返回'])
 }
 if(failed)events.push([start+total,'error','模型请求超时'])
 else events.push([start+total,'response.audio.delta','首段音频'],[start+total+2900,'response.done','回复完成'])
 return {input,output,id:s.id.replace('rt_','tr_')+'_'+two(i+1),question,answer:failed?'模型请求超时，本轮未生成回复。':answer,at,failed,tool:failed?null:tool,spans,total,events}
 })
}
const relativeTime=ms=>ms<1000?'+'+ms+' ms':'+'+(ms/1000).toFixed(3)+' s'
function turnEvents(turns,selected=-1){
 return table(['相对时间','轮次','Realtime 事件','结果'],[
 ['+0 ms','连接','session.created','连接成功'],['+26 ms','连接','session.updated','会话初始化'],
 ...turns.flatMap((t,i)=>selected>=0&&selected!==i?[]:t.events.map(([ms,event,result])=>[relativeTime(ms),act('turn:'+i,'第 '+(i+1)+' 轮','','text'),`<code>${event}</code>`,e(result)]))])
}
function turnCard(t,i){
 return `<button type="button" class="turnCard" data-do="turn:${i}" aria-label="查看第 ${i+1} 轮追踪">
 <span class="between"><span class="row"><strong>第 ${i+1} 轮</strong><small class="mono">${clockText(t.at)}</small></span><span class="row">${t.failed?dot('超时','bad'):`<small>${t.total} ms</small>`}<span class="traceLink">${I('Route',15)}查看追踪</span></span></span>
 <span class="utterance human"><span class="bubble">${e(t.question)}</span>${tile('UserRound','blue')}</span>
 <span class="utterance">${tile('AudioLines')}<span class="bubble ${t.failed?'danger':''}">${e(t.answer)}</span></span>
 ${t.tool?`<span class="callLine">${I('Wrench',14)}${t.tool[1]} · ${e(t.tool[0])}</span>`:''}</button>`
}
function trace(){
 const s=sessionData[session],bad=s.status==='失败',turns=sessionTurns(s)
 const details=kv([['状态',dot(s.status,bad?'bad':'')],['开始时间',s.date+' '+s.when],['接入方式',source==='sessions'?(s.k?'SDK':'WebUI'):e(s.k?.name||'WebUI')],['推理服务',ids[s.mode]],['模型',e(llm(s))],['通话时长',s.duration],['Token 用量',formatted(turns.reduce((n,t)=>n+t.input+t.output,0))],['客户端首音',s.lat+' ms'],['结束原因',bad?'模型超时':s.status==='进行中'?'—':s.reason||'用户结束']])
 return title('会话详情',go(source,'返回列表','ArrowLeft','small'),s.id+'　·　'+e(s.a.name)+(source==='sessions'?'　·　'+e(s.a.owner||'林舟'):''))+
 `<div class="split traceLayout">${section('对话记录',`<div class="turnList">${turns.map(turnCard).join('')}</div>`,tag(turns.length+' 轮'))}${section('连接信息',details+info('对话为模拟转写。每轮耗时从服务端开始响应计至首段音频或超时。'))}</div>`+
 section('事件时间线','<div id="turnEvents">'+turnEvents(turns)+'</div>',choose('eventTurn',['全部轮次',...turns.map((t,i)=>'第 '+(i+1)+' 轮')],0,'筛选事件轮次'))
}
document.addEventListener('change',ev=>{
 if(ev.target.name==='eventTurn')$('#turnEvents').innerHTML=turnEvents(sessionTurns(sessionData[session]),Number(ev.target.value)-1)
})
function showTurn(i){
 const s=sessionData[session],turns=sessionTurns(s),t=turns[i]
 if(!t||(!isAdmin&&s.a.owner))return
 const navButtons=`<div class="between"><button type="button" data-do="turn:${i-1}" ${i===0?'disabled':''}>${I('ArrowLeft',15)}上一轮</button><small>${i+1} / ${turns.length}</small><button type="button" data-do="turn:${i+1}" ${i===turns.length-1?'disabled':''}>下一轮${I('ArrowRight',15)}</button></div>`
 const spans=t.spans.map(({name,ms,from})=>[name,100*ms/t.total,ms+' ms',100*from/t.total])
 const chart=meters(spans)+`<div class="between ticks"><span>0 ms</span><span>${Math.round(t.total/2)} ms</span><span>${t.total} ms</span></div>`
 const calls=t.tool?kv([['工具名称',`<code>${e(t.tool[0])}</code>`],['执行位置',t.tool[1]],['调用耗时',t.tool[2]+' ms'],['状态',dot('成功')]]):'<small>本轮未调用工具</small>'
 drawer('第 '+(i+1)+' 轮追踪',navButtons+`<div class="between"><code>${t.id}</code>${t.failed?dot('超时','bad'):dot('成功')}</div>`+
 `<div class="turnSummary"><small>用户 · ${clockText(t.at)}</small><p>${e(t.question)}</p><small>助手</small><p>${e(t.answer)}</p></div>`+
 kv([['输入 Token',t.input],['输出 Token',t.output]])+head('响应链路',tag(t.total+' ms',true))+chart+(t.failed?info('模型等待达到 5 秒，未收到首段音频。'):'')+
 head('工具调用')+calls+head('本轮事件')+`<div>${t.events.map(([ms,event])=>line(`<code>${event}</code>`,`<small>${relativeTime(ms)}</small>`)).join('')}</div>`)
 dialog.classList.add('turnDrawer')
 $('#dialogTitle').tabIndex=-1
 $('#dialogTitle').focus({preventScroll:true})
}
