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
