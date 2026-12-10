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
