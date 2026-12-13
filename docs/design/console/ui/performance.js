
// Per-turn snapshots for the offline Playground. Times are relative to speech end or text submission.
function samplePerformance(index,mode,msg,reply,voice,tool='',cancelled=false){
 const jitter=(index*13+msg.length)%37
 const wait=voice?632+jitter*4:0
 const asr=voice&&mode!==2?61+jitter:0
 const anchor=wait+asr
 const rows=[]
 const add=(label,start,first,total,partial=false)=>rows.push({label,start,first,total,partial})
 const input=Math.ceil(msg.length*1.5)+96+index*17
 const output=cancelled?0:Math.ceil(reply.length*1.5)
 const decode=cancelled||output<2?null:Math.round((output-1)*(14+jitter/10))
 const ttft=cancelled?null:(mode===2?153:mode===1?196:82)+jitter+(tool?tool==='open_ticket'?24:86:0)
 const ttfa=cancelled?null:ttft+(mode===2?102:214)+jitter
 if(voice)add('轮次检测',0,null,wait)
 if(asr){
   add('ASR',wait,asr,asr)
   add('Response Judge',anchor,null,27)
 }
 const toolTime=tool?(tool==='open_ticket'?24:86):0
 if(tool)add(tool==='open_ticket'?'Function':'MCP',anchor,null,toolTime)
 if(mode===2){
   add('MiniCPM-o',anchor,ttft,cancelled?68:ttfa+decode,cancelled)
 }else{
   const start=asr?27:toolTime
   add('LLM',anchor+start,cancelled?null:ttft-start,cancelled?32:ttft-start+decode,cancelled)
   if(!cancelled){
     add('TTS Talker',anchor+ttft+12,30,decode+243)
     add('Code2Wav',anchor+ttft+76,ttfa-ttft-76,decode+310)
   }
 }
 const latency=[]
 if(!cancelled){
   latency.push(['TTFT',anchor,ttft],['TTFA',anchor,ttfa])
   if(voice)latency.push(['E2E-TTFT',0,anchor+ttft],['E2E-TTFA',0,anchor+ttfa])
 }
 return {rows,latency,voice,tool,cancelled,mode,ttft,ttfa,input,output,decode,anchor,kind:voice?'语音':tool?'工具':'文字'}
}
function turnPerformanceLink(i){
 const m=lab.turns[i][3]
 return `<div class="between perfLink"><small>第 ${i+1} 轮 · ${m.kind} · ${m.cancelled?'已打断':'TTFA '+m.ttfa+' ms'}</small>${act('xperf:'+i,'性能指标','Activity','text')}</div>`
}
function labSummary(){
 const turns=lab.turns
 if(!turns.length)return blank('开始模拟通话后，可查看每轮性能指标。')
 const total=turns.reduce((n,[,,,m])=>n+m.input+m.output,0)
 return kv([['对话轮数',turns.length],['Token 用量',total],['工具调用',lab.calls.length+' 次'],['工具总耗时',lab.calls.reduce((n,c)=>n+c[3],0)+' ms']])+
 head('逐轮性能')+`<div class="conversation">${turns.map((_,i)=>turnPerformanceLink(i)).join('')}</div>`
}
function perfChart(m,full){
 const end=Math.max(...m.rows.map(r=>r.start+r.total))
 const span=full||m.cancelled?end:m.anchor+m.ttfa
 const scale=Math.max(100,Math.ceil(span/100)*100)
 const pct=n=>100*n/scale+'%'
 function row({label,start,first,total,partial}){
   const lead=first===null?0:first
   return `<div class="perfRow" data-stage="${label}"><span>${label}</span><div class="perfTrack">
   <i style="left:${pct(start)};width:${pct(total)}"><b style="width:${100*lead/total}%"></b></i>
   ${first===null?'':`<em style="left:${pct(start+first)}"></em>`}</div>
   <code>${first??'—'}</code><code>${partial?'≥':''}${total}</code></div>`
 }
 const latency=m.latency.map(([label,start,total])=>row({label,start,total,first:null})).join('')
 return `<div class="perfChart"><div class="perfRow"><span>阶段 / 指标</span><div class="perfAxis">${[0,1,2,3,4].map(n=>`<span>${n*scale/4}</span>`).join('')}</div><span>首输出</span><span>耗时</span></div>
 ${m.voice?'<h4>轮次检测 · 客户端</h4>'+row(m.rows[0]):''}
 <h4>模型阶段${m.tool?' · '+e(m.tool):''}</h4>${m.rows.slice(m.voice?1:0).map(row).join('')}
 <h4>首包延迟</h4>${latency||'<small>回复被打断，未观测到首包。</small>'}</div>
 <p class="perfNote">${end>scale?'首包视图已截短长阶段，右侧保留完整耗时。':''}浅色表示首输出前的等待，竖线标记首输出，实色表示后续处理。— 表示无数据，≥ 表示已观测下限。</p>`
}
function showPerformance(i,full=false){
 const [time,q,,m]=lab.turns[i]
 const items=[['TTFT',m.ttft,'ms'],['TTFA',m.ttfa,'ms']]
 if(m.decode)items.push(['TPS',((m.output-1)*1000/m.decode).toFixed(2),'tokens/s'],['TPOT',(m.decode/(m.output-1)).toFixed(2),'ms/token'])
 const picker=`<div class="between"><div class="row">${tag(m.kind,true)}${dot(m.cancelled?'已打断':'已完成',m.cancelled?'wait':'')}<small>${time} · ${e(modes[m.mode])}</small></div>
 <select name="perfTurn" aria-label="选择轮次">${options(lab.turns.map(([,,,{kind}],n)=>`第 ${n+1} 轮 · ${kind}`),i)}</select></div>`
 const metrics=`<div class="perfStats">${items.map(([label,value,unit])=>`<div><small>${label}</small><strong>${value??'—'}</strong> <small>${unit}</small></div>`).join('')}</div>`
 drawer('第 '+(i+1)+' 轮 · 性能指标',picker+`<p class="perfQuery">${e(q)}</p>`+metrics+
 `<div class="row perfTokens"><span>输入 ${m.input} Tokens</span><span>输出 ${m.output} Tokens</span><span>解码耗时 ${m.decode===null?'—':m.decode+' ms'}</span></div>`+
 head('性能瀑布图 · ms',m.cancelled?'':act(`xperf:${i}:${full?0:1}`,full?'首包视图':'完整视图','ScanSearch','small'))+
 `<small>模拟数据 · ${m.voice?'以估算发声结束为零点，E2E 包含轮次检测。':'以提交为零点。'}TTFT / TTFA 从${m.voice?(m.mode===2?'轮次检测结束':' ASR 完成'):'输入提交'}起算，分别表示首文本和首音频延迟。</small>`+
 perfChart(m,full))
 dialog.classList.add('perfDrawer')
 const select=dialog.querySelector('[name=perfTurn]')
 select.onchange=()=>showPerformance(+select.value,full)
 const title=dialog.querySelector('#dialogTitle')
 title.tabIndex=-1
 title.focus({preventScroll:true})
}
