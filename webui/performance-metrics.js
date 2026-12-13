// Preserve observations rather than treating later snapshots as first outputs.
export function mergeStageObservations(previous, metrics) {
 const next={...previous};
 for(const [id,value] of Object.entries(metrics)){
   if(!value||typeof value!=="object"||Array.isArray(value))continue;
   const old=next[id]||{};
   const first=Number.isFinite(old.firstObservedMs)?old.firstObservedMs:
     Number.isFinite(value.serving_time_to_first_output_ms)&&value.serving_time_to_first_output_ms>=0?value.serving_time_to_first_output_ms:null;
   const latest=Number.isFinite(value.serving_time_to_first_output_ms)&&value.serving_time_to_first_output_ms>=0?value.serving_time_to_first_output_ms:old.latestObservedMs??null;
   const gen=Number.isFinite(value.stage_gen_time_ms)&&value.stage_gen_time_ms>=0?value.stage_gen_time_ms:old.latestGenMs??null;
   next[id]={firstObservedMs:first,latestObservedMs:latest,latestGenMs:gen,changed:Boolean(old.changed||first!==null&&latest!==null&&first!==latest),raw:{...old.raw,...value}};
 }
 return next;
}
export function pcmDurationMs(data,rate=24000){
 if(typeof data!=="string"||!data||!Number.isFinite(rate)||rate<=0)return null;
 // The negotiated native output is mono PCM16. Invalid payloads are not counted.
 if(!/^[A-Za-z0-9+/]+={0,2}$/.test(data)||data.length%4!==0)return null;
 const bytes=data.length/4*3-(data.endsWith("==")?2:data.endsWith("=")?1:0);
 return bytes>0&&bytes%2===0?bytes/2/rate*1000:null;
}
export function timelinePoints(l,typed=false){
 const origin=typed?l.startedAt:Number.isFinite(l.speechEndAt)?l.speechEndAt:l.startedAt;
 if(!Number.isFinite(origin))return [];
 return [
   [typed?"文字提交":Number.isFinite(l.speechEndAt)?"发声结束（估算）":"ASR 完成",origin],
   ["轮次结束事件",l.endpointAt],["ASR 完成事件",typed?null:l.startedAt],
   ["首文本",l.textAt],["首音频包",l.audioAt],["预计首播",l.playAt],["最后音频包",l.lastAudioAt]
 ].filter(([name,at],i)=>Number.isFinite(at)&&at>=origin&&!(i===2&&!typed&&origin===l.startedAt&&!Number.isFinite(l.speechEndAt))).map(([name,at])=>({name,ms:at-origin})).sort((a,b)=>a.ms-b.ms);
}

/** Client-clock intervals only. Missing or reversed endpoints are not fabricated. */
export function clientWaterfall(l,typed=false){
 const speech=!typed&&Number.isFinite(l.speechEndAt);
 const endpoint=!typed&&Number.isFinite(l.endpointAt);
 const origin=typed?l.startedAt:speech?l.speechEndAt:endpoint?l.endpointAt:l.startedAt;
 const originLabel=typed?"文字提交":speech?"发声结束（估算）":endpoint?"轮次结束事件":"ASR 完成事件";
 const valid=at=>Number.isFinite(origin)&&Number.isFinite(at)&&at>=origin;
 const rows=[];
 const interval=(name,a,b,kind,estimated=false)=>{
   const ok=valid(a)&&valid(b)&&b>=a;
   rows.push({name,kind,estimated,start:ok?a-origin:null,end:ok?b-origin:null});
 };
 if(!typed){
   interval("轮次检测等待",l.speechEndAt,l.endpointAt,"wait",true);
   interval("轮次结束 → ASR",l.endpointAt,l.startedAt,"asr");
 }
 interval(typed?"提交 → 首文本":"ASR → 首文本",l.startedAt,l.textAt,"text");
 interval(typed?"提交 → 首音频":"ASR → 首音频",l.startedAt,l.audioAt,"audio");
 interval("首音频 → 预计首播",l.audioAt,l.playAt,"play",true);
 interval("首音频 → 末包",l.audioAt,l.lastAudioAt,"receive");
 const max=Math.max(1,...rows.map(r=>r.end??0));
 const step=Math.max(50,Math.ceil(max/4/50)*50);
 return {originLabel,estimatedOrigin:speech,available:Number.isFinite(origin),rows,scale:step*4,step};
}

function waterfallScale(values){
 const max=Math.max(1,...values.filter(Number.isFinite));
 const magnitude=10**Math.floor(Math.log10(Math.max(1,max/4)));
 const step=Math.ceil(([1,2,2.5,5,10].find(n=>n*magnitude>=max/4)??10)*magnitude);
 return {step,scale:step*4};
}
// Latency definitions match the headline metrics, not playback scheduling.
export function latencyWaterfall(l,typed=false){
 const speech=Number.isFinite(l.speechEndAt)&&!typed;
 const origin=typed?l.startedAt:speech?l.speechEndAt:l.startedAt;
 const rows=[];
 function add(name,a,b,kind,estimated){
   const ok=[origin,a,b].every(Number.isFinite)&&a>=origin&&b>=a;
   rows.push({name,kind,estimated,start:ok?a-origin:null,end:ok?b-origin:null});
 }
 add("TTFT",l.startedAt,l.textAt,"text",l.source==="rms");
 add("TTFA",l.startedAt,l.audioAt,"audio",l.source==="rms");
 add("E2E-TTFT",typed?l.startedAt:l.speechEndAt,l.textAt,"text",!typed);
 add("E2E-TTFA",typed?l.startedAt:l.speechEndAt,l.audioAt,"audio",!typed);
 return {rows,available:Number.isFinite(origin),originLabel:typed?"文字提交":speech?"发声结束（估算）":"ASR 完成事件（E2E 缺失）",...waterfallScale(rows.map(r=>r.end))};
}
// Each response owns its server request axis. Never splice upstream cumulative
// metrics into observed timestamps, and never infer missing boundaries.
export function stageWaterfall(metrics,judge,aura=false){
 const names=judge===false?["ASR",aura?"AURA · LLM":"LLM","TTS Talker","Code2Wav"]:["ASR","Response Judge","LLM","TTS Talker","Code2Wav"];
 const kinds=judge===false?["asr","text","audio","receive"]:["asr","judge","text","audio","receive"];
 const ids=Object.keys({...Object.fromEntries(names.map((_,i)=>[i,{}])),...metrics}).sort((a,b)=>Number(a)-Number(b));
 const rows=ids.map(id=>{
   const raw=metrics[id]?.raw||{};
   const value=k=>Number.isFinite(raw[k])&&raw[k]>=0?raw[k]:null;
   const talker=judge!==undefined&&kinds[Number(id)]==="audio";
   const codec=judge!==undefined&&kinds[Number(id)]==="receive";
   const submit=codec?value("omni_codec_recv_ms"):value("omni_observed_submit_ms");
   const firstRaw=talker?value("omni_codec_first_ms"):value("omni_observed_first_ms");
   const last=talker?value("omni_codec_last_ms"):value("omni_observed_last_ms"),finish=value("omni_observed_finish_ms");
   const first=submit!==null&&firstRaw!==null&&firstRaw>=submit?firstRaw:null;
   const valid=first!==null;
   const complete=submit!==null&&finish!==null&&finish>=submit&&(!valid||finish>=first);
   const end=complete?finish:valid&&last!==null&&last>=first?last:null;
   return {name:judge===undefined?"Stage "+id:names[Number(id)]||"Stage "+id,kind:judge===undefined?"wait":kinds[Number(id)]||"wait",outputKind:talker?"codec_frame":codec?"codec_receive":raw.omni_observed_output_kind,submit,first,last,finish,start:valid||complete?submit:null,end,observedEnd:end!==null,complete};
 });
 return {rows,...waterfallScale(rows.flatMap(r=>[r.start,r.first,r.end]))};
}

/** Align a single voice response using observed ASR completion as a clock anchor.
 * Client receives that event after transport delay, so this is approximate.
 * Never align unrelated tool responses or invent a missing timestamp.
 */
export function combinedWaterfall(l,typed=false){
 const latency=latencyWaterfall(l,typed);
 const entries=l.nativeStageMetrics?.size?[...l.nativeStageMetrics.values()]:[{}];
 const origin=typed?l.startedAt:Number.isFinite(l.speechEndAt)?l.speechEndAt:l.startedAt;
 const stages=entries.map(metrics=>stageWaterfall(metrics,l.judge,l.aura));
 let aligned=false;
 if(!typed&&entries.length===1&&Number.isFinite(origin)&&Number.isFinite(l.startedAt)){
   const asr=stages[0].rows[0];
   // Completion (not first output) corresponds to the final ASR event.
   if(asr?.complete&&Number.isFinite(asr.finish)){
     const shift=l.startedAt-origin-asr.finish;
     if(Number.isFinite(shift)&&shift>=0){
       const move=v=>Number.isFinite(v)?v+shift:null;
       stages[0]={...stages[0],shift,rows:stages[0].rows.map(r=>({
         ...r,start:move(r.start),first:move(r.first),end:move(r.end),
         alignedSubmit:move(r.submit),alignedLast:move(r.last),alignedFinish:move(r.finish)
       }))};
       aligned=true;
     }
   }
 }
 const turnRows=[];
 if(!typed&&Number.isFinite(l.speechEndAt)&&Number.isFinite(l.endpointAt)&&l.endpointAt>=l.speechEndAt){
   turnRows.push({name:"轮次检测等待",kind:"wait",estimated:true,start:0,end:l.endpointAt-l.speechEndAt});
 }
 return {latency,stages,turnRows,aligned,...waterfallScale([...latency.rows,...stages.flatMap(c=>c.rows),...turnRows].flatMap(r=>[r.start,r.first,r.end]))};
}

// Server cumulative token IDs and output timestamps; no browser token estimates.
export function llmPerformance(metrics,judge){
 const id=judge===false?"1":judge===true?"2":Object.keys(metrics).find(k=>Object.hasOwn(metrics[k]?.raw||{},"omni_llm_output_tokens"));
 const raw=metrics[id]?.raw||{};
 const value=k=>!raw.omni_llm_token_count_invalid&&Number.isFinite(raw[k])&&raw[k]>=0?raw[k]:null;
 return {input:value("omni_llm_input_tokens"),output:value("omni_llm_output_tokens"),decode:value("omni_llm_decode_ms"),tps:value("omni_llm_tps"),tpot:value("omni_llm_tpot_ms"),complete:Number.isFinite(raw.omni_observed_finish_ms)};
}

// Same response and same host request axis; never fall back to upstream stats.
export function codecHandoffMs(metrics,judge){
 if(typeof judge!=="boolean")return null;
 const first=metrics[judge?3:2]?.raw?.omni_codec_first_ms;
 const recv=metrics[judge?4:3]?.raw?.omni_codec_recv_ms;
 return Number.isFinite(first)&&first>=0&&Number.isFinite(recv)&&recv>=first?recv-first:null;
}

// Browser receive span / decoded PCM duration, not model generation RTF.
export function audioReceiveRtf(l){
 const {audioAt,lastAudioAt,receivedAudioMs,audioPackets,completedAudio}=l;
 if(!completedAudio||!(audioPackets>1)||!Number.isFinite(receivedAudioMs)||receivedAudioMs<=0||
    !Number.isFinite(audioAt)||!Number.isFinite(lastAudioAt)||lastAudioAt<audioAt)return null;
 return (lastAudioAt-audioAt)/receivedAudioMs;
}
