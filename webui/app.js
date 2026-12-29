import {nativeTtsUpdate,nativeTtsConfirmed} from "./native-session.js?v=ttsHot2";
import {renderTtsSettings} from "./tts-settings.js";
let apiTtsValues=null;
import {serverMcpDeclarations,redactMcpDeclarations} from "./server-mcp-config.js?v=1";
import {completedPlaybackCursor,PlaybackCursor} from "./playback-cursor.js?v=2";
import {PcmJitterBuffer} from "./pcm-jitter-buffer.js?v=2";
import { requiresVideoInput, videoFields, microphoneOptions, audioProcessingStatus } from "./audio-input.js?v=audio3a1";
import { interruptionConfig } from "./interruption-config.js?v=5";
import { buildSessionPrompt, buildCascadePrompt, DEFAULT_CASCADE_PROMPT } from "./session-prompt.js?v=3";
import { ResponseAudioQueue } from "./response-audio-queue.js?v=2";
import {visionEligible} from "./vision-gate.js?v=2";
import {ToolLoop} from "./tool-loop.js?v=serverMcp2";
import {FunctionCallCollector} from "./function-calls.js?v=1";
import {ClientRegistry} from "./client-tools.js?v=direct1";
import {mergeStageObservations,pcmDurationMs,combinedWaterfall,llmPerformance,codecHandoffMs,audioReceiveRtf} from "./performance-metrics.js?v=sharedNative1";
const $=id=>document.getElementById(id);
let ws,ctx,mic,cam,node,ready=false,endMs=0,nextPlay=0,lastFrame=0,events=[],sources=new Set(),responseId=null,playback=new Map(), playbackAck=new Map(), playbackFrames=new Map();
import {backends,nativeSession,nativeFrameBoundary,backendSocketUrl,NativeLatencyClock,nativeCascadeSession,nativeAuraSession,nativeUiCapabilities} from "./backend-adapter.js?v=auraParity2";
let deployment=null;
try{const r=await fetch("/native-profile.json",{cache:"no-store"});if(r.ok&&(r.headers.get("content-type")||"").includes("application/json")){const p=await r.json();if(["minicpm","nativecascade","aura"].includes(p.backend)&&p.model)deployment=p;}}catch{}
let backendKey=deployment?.backend||(["minicpm","pipecat"].includes(preference("backend"))?preference("backend"):"aura");
const nativeCascade=()=>backendKey==="nativecascade";
const nativeAura=()=>backendKey==="aura"&&deployment?.nativeRuntime===true;
const smallLocalTts=()=>nativeCascade()&&deployment?.tts_model==="Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice";
const nativeApiLlm=()=>nativeCascade()&&deployment?.llmBackend==="api";
const nativeSamplingDefaults={nativeTemperature:"0.7",nativeMaxTokens:"1024",nativeTopP:"0.8",nativeTopK:"20",nativeMinP:"0",nativePresencePenalty:"1.5",nativeRepetitionPenalty:"1",nativeHistoryTurns:""};
const nativePromptDefault=()=>backendKey==="minicpm"?"Streaming Omni Conversation.":nativeAura()?$("prompt").defaultValue:"你是一个自然、简洁的中文语音助手。";
const nativePromptKey=()=>backendKey==="minicpm"?"e2ePrompt":nativeAura()?"auraNativePrompt":"nativePrompt";
const savedNativePrompt=()=>preference(nativePromptKey())??(nativeAura()?preference("prompt"):null)??nativePromptDefault();
const samplingKey=id=>nativeAura()?"aura."+id:id;
const samplingDefault=id=>nativeAura()?({nativePresencePenalty:"0",nativeRepetitionPenalty:"1",nativeHistoryTurns:""}[id]??""):nativeSamplingDefaults[id];
const savedSampling=id=>preference(samplingKey(id))??(nativeAura()&&id==="nativeTemperature"?preference("thinkerTemperature"):nativeAura()&&id==="nativeMaxTokens"?preference("thinkerMaxTokens"):null)??samplingDefault(id);
const settingsDefaults=new Map([...document.querySelectorAll("#settingsPage input[id],#settingsPage select[id],#settingsPage textarea[id]")].map(e=>[e.id,e.type==="checkbox"?e.defaultChecked:e.value]));

if(deployment){backends[backendKey]={...backends[backendKey],model:deployment.model};}
const cascade=()=>backendKey==="pipecat";
const native=()=>backendKey==="minicpm"||nativeCascade();
const uiCapabilities=()=>nativeUiCapabilities(backendKey,deployment);
const nativeMetrics=()=>uiCapabilities().stageMetrics;
const bufferedPlayback=()=>uiCapabilities().bufferedPlayback;
const backend=()=>backends[backendKey];
let heartbeat=null,nativeRefAudio=null,nativeVoiceLoad=0;
const nativeClock=new NativeLatencyClock();
let pending=[];
let sessionCapabilities=null, sessionUpdateId=null, activeToolTimeout=null;
let pendingTtsUpdate=null, ttsUpdateTimer=null;
const serverVadFields={
 serverVadSilence:"silence_duration_ms",
 serverVadThreshold:"threshold",
 serverVadPrefix:"prefix_padding_ms",
 serverVadMinSpeech:"min_speech_duration_ms",
};
let videoRequired=false, cameraOpening=false, cameraGeneration=0;
let sessionConfigured=false,voicePending=false,visionAwait=null,visionBuffered=false;
let lastVoiceAt=0,lastVisionCommitAt=0,lastPlaybackAt=-Infinity;
let visionStats={ticks:0,silent:0,respond:0,cancelled:0,errors:0};
const visionResponses=new Map();
function visionStatus(text){const el=$("visionStatus");if(el&&el.textContent!==text)el.textContent=text;}
function renderVisionStats(){const el=$("visionStats");if(el)el.textContent=`提交 ${visionStats.ticks} · 静默 ${visionStats.silent} · 回复 ${visionStats.respond} · 取消/异常 ${visionStats.cancelled+visionStats.errors}`;}
function resetVision(){sessionConfigured=false;videoRequired=false;voicePending=false;visionAwait=null;visionBuffered=false;lastVoiceAt=lastVisionCommitAt=performance.now();lastPlaybackAt=-Infinity;visionResponses.clear();visionStats={ticks:0,silent:0,respond:0,cancelled:0,errors:0};renderVisionStats();}
function visionEnabled(){return !native()&&!cascade()&&$("visionEnabled")?.checked===true;}
function syncVisionControls(){
 const enabled=visionEnabled();
 const toggle=$("visionEnabled");if(!toggle)return;
 toggle.disabled=Boolean(ws);
 $("visionInterval").disabled=!enabled;
 $("visionCooldown").disabled=!enabled;
 $("visionMode").disabled=!enabled||Boolean(ws);
 if(!enabled)visionStatus("已关闭");
 else if(!cameraReady())visionStatus(cam||cameraOpening?"正在等待画面":"等待开启摄像头");
 else if(!ready||!sessionConfigured)visionStatus("等待连接");
}
let textPending=null;
function visionTick(now){
 if(textPending){visionStatus("文字轮次进行中");return;}
 if(toolLoop.busy){visionStatus("工具调用中");return;}
 if(!visionEnabled()||!ready||!sessionConfigured||!cameraReady()){syncVisionControls();return;}
 if(responsePending||sources.size){if(sources.size)lastPlaybackAt=now;visionStatus("语音交互优先");return;}
 if(visionAwait){visionStatus(now-visionAwait.at>30000?"视觉请求尚未结束，请查看日志或重新连接":"正在分析画面");return;}
 if(voicePending||now-lastVoiceAt<800){visionStatus("等待语音轮次结束");return;}
 const intervalMs=Number($("visionInterval").value),cooldownMs=Number($("visionCooldown").value);
 if(!visionEligible({enabled:true,configured:sessionConfigured,ready,camera:true,voicePending,busy:responsePending||sources.size>0,inFlight:Boolean(visionAwait),quietMs:now-lastVoiceAt,sinceCommitMs:now-lastVisionCommitAt,intervalMs,sincePlaybackMs:now-lastPlaybackAt,cooldownMs,bufferedFrame:visionBuffered})){visionStatus("持续观察 · 等待下一次视觉轮次");return;}
 // The preceding flush carries real camera frames and continuous mic audio.
 // Never clear the server buffer or mark buffered speech as silence.
 const eventId="vision_"+crypto.randomUUID();
 visionAwait={at:now,eventId,phase:"sent",contested:false,responded:false,silent:false};
 if(!send({type:"input_audio_buffer.commit",event_id:eventId,final:true,create_response:true,response_create:true})){visionAwait=null;return;}
 visionBuffered=false;lastVisionCommitAt=now;visionStats.ticks++;renderVisionStats();visionStatus("正在分析画面");
 log("local",{type:"vision.tick",event_id:eventId,interval_ms:intervalMs});
}
function finishVision(id, status){
 const v=visionResponses.get(id);if(!v)return;
 visionResponses.delete(id);
 if(status==="cancelled"||status==="failed"||status==="incomplete")visionStats.cancelled++;
 else if(v.silent)visionStats.silent++;
 else if(v.responded)visionStats.respond++;
 else visionStats.errors++;
 if(visionAwait===v)visionAwait=null;
 renderVisionStats();visionStatus("持续观察");
 log("local",{type:"vision.result",response_id:id,status,silent:v.silent,responded:v.responded});
}
function sessionPrompt(){
 if(cascade())return buildCascadePrompt({
   instructions:$("cascadePrompt").value,
   lengthPreference:generationLengthPrompt($("cascadeLength").value),
   toolsEnabled:toolCatalog.length>0,
 });
 return buildSessionPrompt({
   instructions:nativeAura()?$("nativePrompt").value:$("prompt").value,
   lengthPreference:nativeAura()?null:generationLengthPrompt($("thinkerLength").value),
   toolsEnabled:toolCatalog.length>0,
   visionMode:visionEnabled()?$("visionMode").value:null,
 });
}

let responsePending=false, sessionGeneration=0;
let interruptionMode="semantic", duckedResponse=null, softInterruptionGain=.3;
const retired=new Set(), outputGains=new Map();
const jitter=new PcmJitterBuffer({
 config:()=>({initial:Number($("playbackInitial").value),rebuffer:Number($("playbackRebuffer").value),maxWait:Number($("playbackMaxWait").value),adaptive:$("playbackAdaptive").checked}),
 clock:()=>ctx?.currentTime||0,wall:()=>performance.now(),setTimer:(fn,ms)=>setTimeout(fn,ms),clearTimer:id=>clearTimeout(id),
 play:playAudio,report:(id,stats)=>{const turn=chatResponses.get(id);if(turn){const byResponse=turn.latency.playbackStats??=new Map();byResponse.set(id,stats);renderTurnLatency(turn);}}
});
const responseAudio=new ResponseAudioQueue(e=>{
 if(!bufferedPlayback()){playAudio(e);return;}
 const data=e.delta||e.audio;if(typeof data!=="string"||!data)return;
 // Base64 encodes PCM16 mono; account for padding without decoding twice.
 const duration=pcmDurationMs(data,e.sample_rate_hz??24000);
 if(duration!==null)jitter.append(eventId(e),e,duration);
},id=>{
 if(bufferedPlayback()){
   jitter.finish(id);
   const stats=chatResponses.get(id)?.latency.playbackStats?.get(id);
   if(stats)log("local",{type:"playback.quality",response_id:id,...stats});
 }
 releaseOutputGain(id);
});
const playbackBusy=()=>sources.size>0||jitter.busy||[...responseAudio.responses.values()].some(r=>r.chunks.length>0);

function eventId(e){return e.response_id||e.response?.id||null;}
function duckPlayback(id=null){
 if(id===duckedResponse)return;
 if(duckedResponse) {
   const gain=outputGains.get(duckedResponse);
   if(gain)gain.gain.setTargetAtTime(1,ctx.currentTime,.015);
 }
 duckedResponse=id;
 if(id){
   const gain=outputGains.get(id);
   if(gain)gain.gain.setTargetAtTime(softInterruptionGain,ctx.currentTime,.015);
 }
}
function startSoftInterruption(){
 if(interruptionMode!=="semantic")return;
 duckPlayback(sources.values().next().value?.id||jitter.first||responseAudio.first||null);
}
function interruptPlayback(reason, id=null){
 const ids=id?new Set([id]):new Set([...outputGains.keys(),...responseAudio.responses.keys(),...jitter.states.keys()]);
 if(!id&&responseId)ids.add(responseId);
 if(!id||id===responseId){
   if(textPending&&(!id||textPending.response===id))failText("文字轮次已打断");
   toolLoop.cancel();
   responsePending=false;
 }
 for(const target of ids){retired.add(target);chatFinish(target,true);}
 if(ids.has(duckedResponse))duckPlayback();
 stopLocal(ids);
 responseAudio.discard(ids);
 log("local",{type:"playback.interrupted",reason,response_ids:[...ids]});
}
function beginResponse(e){
 const id=eventId(e);if(!id||retired.has(id)||responseAudio.has(id))return false;
 responseAudio.start(id);
 responseId=id;responsePending=true;return true;
}
function currentEvent(e){
 const id=eventId(e);
 return Boolean(id&&!retired.has(id)&&(id===responseId||responseAudio.has(id)));
}

function flushAudio(){
 if(!pending.length||!canSendAudio())return;
 const pcm=new Int16Array(pending.reduce((size,chunk)=>size+chunk.length,0));
 let offset=0;
 for(const chunk of pending){
   pcm.set(chunk,offset);
   offset+=chunk.length;
 }
 const duration=pcm.length/16;
 endMs+=duration;
 const includeVideo=!cascade()&&cameraReady()&&(!native()||nativeFrameBoundary(Math.round(endMs*16),sessionCapabilities?.chunk_period_ms||1000));
 send({
   type:"input_audio_buffer.append",
   audio:base64(new Uint8Array(pcm.buffer)),
   format:"pcm16",
   sample_rate_hz:16000,
   duration_ms:duration,
   audio_end_ms:endMs,
   ...videoFields(includeVideo, captureFrame),
 });
 if(includeVideo)visionBuffered=true;
 pending=[];
}
function log(direction,event){const copy={...event};if(Array.isArray(copy.session?.tools))copy.session={...copy.session,tools:redactMcpDeclarations(copy.session.tools)};if(copy.session?.extra_body&&Object.hasOwn(copy.session.extra_body,"cascade_llm_api_key"))copy.session={...copy.session,extra_body:{...copy.session.extra_body,cascade_llm_api_key:"[redacted]"}};if(copy.session?.extra_body?.cascade_judge_config)copy.session={...copy.session,extra_body:{...copy.session.extra_body,cascade_judge_config:{...copy.session.extra_body.cascade_judge_config,api_key:"[redacted]"}}};if(copy.session?.ref_audio)copy.session={...copy.session,ref_audio:"[reference audio omitted]"};for(const k of ["audio","video_frames","ref_audio"])if(copy[k])copy[k]="[media omitted]";if(/audio\.delta$/.test(copy.type||""))copy.delta="[audio omitted]";const item={time:new Date().toISOString(),direction,...copy};events.push(item);if(events.length>5000)events.shift();if(!$("logsPage").hidden)scheduleLogRender();}
function send(event,record=true){if(ws?.readyState!==WebSocket.OPEN)return false;ws.send(JSON.stringify(event));if(record)log("out",event);return true;}
let chatTurns=[], chatResponses=new Map(), chatInputs=new Map(), chatActive=null;
const nativeEndpoints=new Map(), nativeCommitted=[];
function rememberNativeEndpoint(e,at){
 const id=chatInputId(e);if(!id)return;
 const estimate=nativeClock.take(at);
 nativeEndpoints.set(id,{endpointAt:at,speechEndAt:estimate?.source==="rms"?estimate.at:null});
 if(nativeEndpoints.size>128)nativeEndpoints.delete(nativeEndpoints.keys().next().value);
}
function bindNativeEndpoint(turn,id){
 if(!id)return;
 const stamp=nativeEndpoints.get(id);
 if(stamp){Object.assign(turn.latency,stamp);nativeEndpoints.delete(id);}
}
function elapsed(a,b){return Number.isFinite(a)&&Number.isFinite(b)&&b>=a?b-a:null;}

function chatScroll(){const el=$("conversation");el.scrollTop=el.scrollHeight;}
function chatNode(tag,cls,text){const el=document.createElement(tag);el.className=cls;if(text!==undefined)el.textContent=text;return el;}
function chatInputId(e){return e?.item_id||e?.input_item_id||e?.item?.id||null;}
function chatNewTurn(e={},visual=false,receivedAt=performance.now(),{assistantOnly=false}={}){
 const id=chatInputId(e);
 if(id&&chatInputs.has(id))return chatInputs.get(id);
 if(chatActive&&!chatActive.response&&!chatActive.finished)chatActive.finished=true;
 const group=chatNode("div","chat-turn");
 const user=chatNode("div","chat-message user-message");
 user.hidden=assistantOnly;
 const userBody=chatNode("div","chat-bubble user-bubble");
 userBody.append(chatNode("div","chat-author",visual?"视觉触发":native()?"你 · 音频":"你 · ASR"));
 const userText=chatNode("div","chat-text chat-placeholder",visual?"摄像头画面":native()?"语音输入（未提供转写）":"正在识别…");userBody.append(userText);user.append(userBody);
 const answer=chatNode("div","chat-message assistant-message");answer.hidden=true;
 const avatar=chatNode("span","chat-avatar",native()?"M":cascade()?"P":"A");
 const body=chatNode("div","chat-bubble assistant-bubble");
 body.append(chatNode("div","chat-author",backend().name));
 const assistantText=chatNode("div","chat-text","");const state=chatNode("div","chat-state","");body.append(assistantText,state);answer.append(avatar,body);
 const note=chatNode("div","chat-note","");note.hidden=true;
 const latency=chatNode("div","chat-turn-latency");
 latency.title=native()?"从服务端语音结束事件或浏览器 RMS 估算的最后有效发声到首字/首音频；≈ 表示估算，不参与轮次决策。":"从语音转写完成、文字发送或视觉轮次提交，到收到第一个文本片段或音频包。";
 const firstText=chatNode("span","chat-ttft","—");
 const firstAudio=chatNode("span","chat-ttfa","—");
 const textLabel=chatNode("span","","TTFT ");textLabel.append(firstText);
 const audioLabel=chatNode("span","","TTFA ");audioLabel.append(firstAudio);
 latency.append(textLabel,audioLabel);
 const e2eText=chatNode("span","","—"),e2eAudio=chatNode("span","","—");
 const timingDetails=chatNode("details","cascade-timing-details");
 timingDetails.append(chatNode("summary","","阶段耗时"));
 const timingBody=chatNode("div","cascade-timing-body");
 timingDetails.append(timingBody);
 if(cascade()||nativeMetrics()){
   const tl=chatNode("span","","E2E-TTFT ");tl.append(e2eText);
   const al=chatNode("span","","E2E-TTFA ");al.append(e2eAudio);
   latency.append(tl,al);
   latency.title="TTFT/TTFA：收到 ASR 完成事件到首文本/首音频；E2E 为服务端 VAD 估算发声结束到首包，网络差异未校准。";
 }
 if(nativeMetrics()){timingDetails.querySelector("summary").textContent="性能详情";latency.title="TTFT/TTFA：ASR 完成到首包；E2E：客户端估算最后发声到首包（≈），缺失时不估算。";}
 group.append(user,answer,note,latency);
 if(bufferedPlayback())group.append(timingDetails);$("conversation").append(group);
 if(visual)group.hidden=true;
 const turn={group,userText,answer,assistantText,state,note,id,response:null,asr:"",hasAsr:visual,visual,finished:false,channel:null,tools:[],latency:{firstText,firstAudio,e2eText,e2eAudio,timingBody,nativeMetrics:nativeMetrics(),aura:nativeAura(),judge:nativeAura()?false:deployment?.judge,cascade:cascade(),stages:{},speechEndAt:null,playAt:null,startedAt:visual&&!nativeAura()?receivedAt:null,source:null,textAt:null,audioAt:null}};
 chatTurns.push(turn);updateTurnCount();if(id)chatInputs.set(id,turn);chatActive=turn;renderTurnLatency(turn);chatScroll();return turn;
}
function metricRow(text,help){
 const row=chatNode("div","",text);if(help)row.title=help;return row;
}
function renderCombinedWaterfall(l,typed){
 const chart=combinedWaterfall(l,typed);
 const fullScale=chart.scale;
 const shortScale=Math.max(2000,Math.ceil(Math.max(0,...chart.latency.rows.map(r=>r.end??0))/500)*500);
 if(!l.waterfallFull){chart.scale=Math.min(fullScale,shortScale);chart.step=chart.scale/4;}
 const panel=chatNode("section","client-waterfall wf-combined");
 const body=chatNode("div","wf-scroll");const grid=chatNode("div","wf-grid");
 const heading=chatNode("div","wf-heading","性能瀑布图");
 const toggle=chatNode("button","wf-zoom",l.waterfallFull?"首包视图":"完整视图");toggle.type="button";toggle.onclick=()=>{l.waterfallFull=!l.waterfallFull;panel.replaceWith(renderCombinedWaterfall(l,typed));};heading.append(toggle);
 panel.append(heading,chatNode("div","wf-caption",chart.aligned?"统一零点："+chart.latency.originLabel+" · ASR 完成事件估算对齐（含网络误差）":"统一毫秒刻度 · 缺少可靠对齐锚点，服务端与客户端使用独立零点"),body);body.append(grid);
 const axis=chatNode("div","wf-row wf-axis");
 const ticks=chatNode("div","wf-ticks");
 for(let i=0;i<=4;i++)ticks.append(chatNode("span","",String(i*chart.step)));
 axis.append(chatNode("span","","阶段 / 指标"),ticks,chatNode("span","wf-value","首输出 (ms)"),chatNode("span","wf-value","耗时 (ms)"));grid.append(axis);
 const fmt=v=>Number.isFinite(v)?String(Math.round(v)):"—";
 const draw=(rows,stage)=>{
   for(const r of rows){
     const row=chatNode("div","wf-row");const track=chatNode("div","wf-track");
     const known=Number.isFinite(r.start)&&Number.isFinite(r.end);
     const showFirst=stage&&r.kind!=="judge";
     const first=showFirst&&Number.isFinite(r.start)&&Number.isFinite(r.first)?r.first-r.start:null;
     const duration=known?r.end-r.start:null;
     const value=known?(r.estimated?"≈":stage&&!r.complete?"≥":"")+fmt(duration):"—";
     const label=stage?r.name+"：提交 "+fmt(chart.aligned?r.alignedSubmit:r.submit)+" · 首输出 "+fmt(r.first)+" · 末输出 "+fmt(chart.aligned?r.alignedLast:r.last)+" · 完成 "+fmt(chart.aligned?r.alignedFinish:r.finish)+" ms；提交至首输出 "+fmt(first)+" ms，提交至完成 "+value+" ms（含等待）"+(chart.aligned?"；位置为 ASR 锚点估算对齐":""):known?r.name+"："+fmt(r.start)+" → "+fmt(r.end)+" ms；区间 "+value+" ms":r.name+"：尚无有效事件区间";
     const accessibleLabel=stage&&r.kind==="judge"?r.name+"：总耗时 "+value+" ms":label;
     const outputNote=r.outputKind==="codec_frame"?"；首末输出为有效 Codec 帧观测。":r.outputKind==="codec_receive"?"；起点为首次接收有效 Codec 数据，非请求注册。":"";
     row.title=accessibleLabel+outputNote;row.setAttribute("aria-label",accessibleLabel+outputNote);
     const bar=(from,to,cls)=>{
       if(!Number.isFinite(from)||!Number.isFinite(to)||to<from)return;
       const b=chatNode("span","wf-bar wf-"+r.kind+" "+cls);
       if(from>=chart.scale)return; b.style.left=from/chart.scale*100+"%";b.style.width=(Math.min(to,chart.scale)-from)/chart.scale*100+"%";track.append(b);
     };
     if(showFirst&&Number.isFinite(r.start)&&Number.isFinite(r.first)){
       bar(r.start,r.first,"wf-before-first");
       if(known)bar(r.first,r.end,"");
       const point=chatNode("span","wf-first-point");point.style.left=r.first/chart.scale*100+"%";if(r.first<=chart.scale)track.append(point);
     }else if(known)bar(r.start,r.end,"");
     else track.append(chatNode("span","wf-missing","未采集"));
     row.append(chatNode("span","wf-label",r.name),track,chatNode("span","wf-value",stage&&r.kind==="judge"?"":fmt(first)),chatNode("span","wf-value",value));grid.append(row);
   }
 };
 if(chart.turnRows.length){
   grid.append(chatNode("div","wf-group","轮次检测 · 客户端"));
   draw(chart.turnRows,false);
 }
 chart.stages.forEach((c,i)=>{
   grid.append(chatNode("div","wf-group","模型 Stage"+(chart.stages.length>1?" · 响应 "+(i+1):"")+(chart.aligned?" · ASR 锚点对齐（估算）":" · 独立零点：本响应首次 Stage 提交")));
   draw(c.rows,true);
 });
 grid.append(chatNode("div","wf-group","首包延迟 · 零点："+(chart.latency.available?chart.latency.originLabel:"暂无有效时间点")));
 draw(chart.latency.rows,false);
 panel.append(chatNode("div","wf-caption",(chart.scale<fullScale?"首包视图：超出时间窗的条形已截断，右侧仍为完整观测耗时。":"")+"浅色：提交至首输出（含等待）；实色：首输出至完成；竖线：首输出。耗时为提交至完成，≥ 为未完成的已观测跨度。TTFT / TTFA 从 ASR 完成起算（文字输入从提交起算）；E2E 从估算发声结束起算。"+(chart.aligned?"Stage 位置含 ASR 事件传输延迟误差，区间耗时不变。":"无可靠锚点时不强行对齐。")+"缺失不推算。"));
 return panel;
}
function renderTurnLatency(turn){
 const {firstText,firstAudio,startedAt,textAt,audioAt}=turn.latency;
 const format=at=>startedAt!==null&&at!==null&&at>=startedAt?(turn.latency.source==="rms"?"≈":"")+Math.round(at-startedAt)+" ms":"—";
 firstText.textContent=format(textAt);
 firstAudio.textContent=format(audioAt);
 if(turn.latency.nativeMetrics){
   const l=turn.latency;
   const ms=v=>Number.isFinite(v)?Math.round(v)+" ms":"—";
   const fromEnd=at=>{const v=elapsed(turn.typed?l.startedAt:l.speechEndAt,at);return v===null?"—":(turn.typed?"":"≈")+ms(v);};
   l.e2eText.textContent=fromEnd(textAt);l.e2eAudio.textContent=fromEnd(audioAt);
   const endpoint=elapsed(l.speechEndAt,l.endpointAt);
   const receiveRtf=audioReceiveRtf(l);
   const names=l.judge===false?["ASR",l.aura?"AURA · LLM":"LLM","TTS Talker","Code2Wav"]:["ASR","Response Judge","LLM","TTS Talker","Code2Wav"];
   const snapshots=l.nativeStageMetrics||new Map();
   const rawOpen=l.timingBody.querySelector(".wf-raw")?.open??false;
   const rawDetails=chatNode("details","wf-raw");rawDetails.open=rawOpen;
   rawDetails.append(chatNode("summary","","原始性能指标"));
   const rawBody=chatNode("div","wf-raw-body");
   const summary=chatNode("div","wf-raw-summary");
   const pair=(name,value,help)=>{const item=chatNode("div","wf-raw-pair");item.title=help||"";item.append(chatNode("span","",name),chatNode("strong","",value));return item;};
   summary.append(
     pair("轮次检测",endpoint===null?"—":"≈"+ms(endpoint),"估算发声结束至轮次结束事件"),
     pair("结束 → ASR",ms(elapsed(l.endpointAt,l.startedAt))),
     pair("E2E 首播",fromEnd(l.playAt),"预计首播，非扬声器实际出声"),
     pair("ASR 后首播",format(l.playAt),"预计首播"),
     pair("Audio Receive RTF",receiveRtf===null?"—":receiveRtf.toFixed(3),"（末音频包接收时刻 − 首音频包接收时刻）/ 已接收 PCM 总时长；仅完整响应且至少两个有效音频包，无量纲，不含首包等待，非模型推理 RTF")
   );
   const quality=[...(l.playbackStats?.values()||[])];
   if(quality.length){const first=quality.find(s=>Number.isFinite(s.initial_buffer_ms));summary.append(pair("首播缓冲",ms(first?.initial_buffer_ms)),pair("首播缓冲等待",ms(first?.initial_wait_ms)),pair("播放欠载",String(quality.reduce((n,s)=>n+(s.underrun_count||0),0))+" 次"),pair("欠载时长",ms(quality.reduce((n,s)=>n+(s.underrun_ms||0),0))));}
   rawBody.append(summary);
   for(const [response,metrics] of snapshots){
     if(snapshots.size>1)rawBody.append(chatNode("div","wf-raw-response","响应 "+([...snapshots.keys()].indexOf(response)+1)));
     const handoff=codecHandoffMs(metrics,l.judge);
     rawBody.append(pair("Talker → Code2Wav 衔接等待",ms(handoff),"同一请求轴：首个 Codec 接收时刻 − 首个有效 Codec 帧观测时刻；含累积、传输及调度，不是纯传输耗时"));
     const wrap=chatNode("div","wf-raw-scroll");
     const table=chatNode("table","wf-raw-table");
     const thead=chatNode("thead",""), header=chatNode("tr","");
     for(const label of ["Stage","提交时刻","首输出时刻","末输出时刻","完成时刻","首输出延迟","观测耗时","上游首输出延迟*","上游生成耗时*"])header.append(chatNode("th","",label));
     thead.append(header);table.append(thead);
     const tbody=chatNode("tbody","");
     for(const id of Object.keys({...Object.fromEntries(names.map((_,i)=>[i,{}])),...metrics}).sort((a,b)=>Number(a)-Number(b))){
       const m=metrics[id]||{},raw=m.raw||{};
       const name=l.judge===undefined?"Stage "+id:(names[Number(id)]||"Stage "+id);
       const judge=name==="Response Judge";
       const row=chatNode("tr","");
       const cell=v=>Number.isFinite(v)?String(Math.round(v)):"—";
       const talker=name==="TTS Talker",codec=name==="Code2Wav";
       const submit=codec?raw.omni_codec_recv_ms:raw.omni_observed_submit_ms;
       const first=talker?raw.omni_codec_first_ms:raw.omni_observed_first_ms;
       const finish=raw.omni_observed_finish_ms;
       const values=[name,cell(submit),judge?"—":cell(first),cell(talker?raw.omni_codec_last_ms:raw.omni_observed_last_ms),cell(finish),judge?"—":cell(elapsed(submit,first)),cell(elapsed(submit,finish)),judge?"—":cell(m.firstObservedMs),cell(m.latestGenMs)];
       for(const v of values)row.append(chatNode("td","",v));
       if(talker)row.title="首末输出为有效 Codec 帧观测；上游首输出延迟为首次收到的原始统计，分句更新可能改变其基准。";
       tbody.append(row);
     }
     table.append(tbody);wrap.append(table);rawBody.append(wrap);
   }
   if(!snapshots.size)rawBody.append(metricRow("暂无服务端指标"));
   else rawBody.append(chatNode("div","wf-caption","单位 ms；时刻为同一响应请求轴的相对时间，延迟与耗时为时间差。Talker 首末输出为有效 Codec 帧观测；Code2Wav 提交时刻为首个 Codec 接收时刻。* 上游首输出延迟为首次收到的 serving_time_to_first_output_ms，上游生成耗时为最新 stage_gen_time_ms；流式分句可能更新上游统计基准，二者不可直接相减或作为请求轴时刻。缺失不推算。"));
   rawDetails.append(rawBody);
   const llmRows=[];
   const metricValue=(v,digits,unit="")=>Number.isFinite(v)?v.toFixed(digits)+unit:"—";
   for(const [response,metrics] of snapshots){
     const m=llmPerformance(metrics,l.judge);
     const label=snapshots.size>1?" · 响应 "+([...snapshots.keys()].indexOf(response)+1):"";
     const panel=chatNode("section","client-waterfall");
     panel.append(chatNode("div","wf-heading","LLM 生成性能"+label+(m.complete?"":"（进行中 / 未完成）")),
       metricRow("TPS： "+metricValue(m.tps,2," tokens/s")+" · TPOT： "+metricValue(m.tpot,2," ms/token"),
         "服务端 Orchestrator 观测的生成速度；首批之后的 Token 数 / 首末批输出时间差，不含首批等待；包含服务端调度与传输开销。"),
       metricRow("Input Tokens： "+metricValue(m.input,0)+" · Output Tokens： "+metricValue(m.output,0)+" · Decode Time： "+metricValue(m.decode,0," ms"),
         "模型实际 Token ID 数量（包括工具语法和特殊 Token）；Decode Time 为首末输出批次间隔。"));
     llmRows.push(panel);
   }
   l.timingBody.replaceChildren(...llmRows,renderCombinedWaterfall(l,turn.typed),rawDetails);
 }
 if(turn.latency.cascade){
   const l=turn.latency, fromEnd=at=>l.speechEndAt!==null&&at!==null&&at>=l.speechEndAt?"≈"+Math.round(at-l.speechEndAt)+" ms":"—";
   if(turn.typed){l.e2eText.textContent=format(textAt);l.e2eAudio.textContent=format(audioAt);}else{l.e2eText.textContent=fromEnd(textAt);l.e2eAudio.textContent=fromEnd(audioAt);}
   const stages=l.stages;
   const info=l.contextInfo;const contextRows=info?[chatNode("div","","工具模式： "+info.tool_mode.toUpperCase()+" · 上下文估算 "+info.estimated_input_tokens+"/"+info.budget+" · 裁剪 "+info.dropped_turns+" 轮")]:[];
   const stats=[...(l.playbackStats?.values()||[])],first=stats.find(s=>s.initial_buffer_ms!==null);
   const playbackRows=first?[chatNode("div","","首播缓冲： "+showPlayback(first.initial_buffer_ms)+" · 等待 "+showPlayback(first.initial_wait_ms)),chatNode("div","","欠载： "+stats.reduce((n,s)=>n+s.underrun_count,0)+" 次 · "+showPlayback(stats.reduce((n,s)=>n+s.underrun_ms,0))),chatNode("div","","音频包间隔 P95（各响应最大值）： "+showPlayback(Math.max(...stats.map(s=>s.chunk_interval_p95_ms??-1))))]:[];
   function showPlayback(v){return Number.isFinite(v)&&v>=0?Math.round(v)+" ms":"—";}
   const show=v=>Number.isFinite(v)?Math.round(v)+" ms":"—";
   const rows=[["轮次结束等待（含 Smart Turn）",stages.endpoint_ms],["Smart Turn 计算",stages.smart_turn_ms],["ASR",stages.asr_ms],["Response Judge",stages.response_judge],["LLM 首文本",stages.llm_ttft],["TTS 首包",stages.tts_first_audio]];
   if(turn.typed){l.timingBody.replaceChildren(chatNode("div","","文字输入：跳过 VAD / Smart Turn / ASR / Response Judge"),...rows.slice(4).map(([name,v])=>chatNode("div","",name+"： "+show(v))),chatNode("div","","预计首音播放： "+format(l.playAt)),...playbackRows,...contextRows);return;}
   const reasons={smart_turn:"Smart Turn 判定完成",vad:"VAD 结束",silence_timeout:"静音超时兜底",max_duration:"最大轮次时长"};
   const probability=Number.isFinite(stages.smart_turn_probability)?(stages.smart_turn_probability*100).toFixed(1)+"%":"—";
   l.timingBody.replaceChildren(...rows.map(([name,v])=>chatNode("div","",name+"： "+show(v))),chatNode("div","","轮次结束原因： "+(reasons[stages.endpoint_reason]||"—")),chatNode("div","","Smart Turn 推理次数： "+(stages.smart_turn_count??"—")+" · 完成概率： "+probability),chatNode("div","","预计首音播放： "+fromEnd(l.playAt)),...playbackRows,...contextRows);
 }
}
function chatBindResponse(e){
 const id=eventId(e);if(!id)return;
 if(chatResponses.has(id))return;
 const v=visionAwait?.phase==="committed"?visionAwait:null;
 const textOnly=(cascade()||uiCapabilities().typedInput)&&$("cascadeInputMode").value==="text";
 const explicitInput=e.input_item_id||e.response?.metadata?.duplex_event?.input_item_id||e.response?.metadata?.duplex_event?.realtime_item_id;
 const follow=toolLoop.takeFollowup(id,explicitInput);
 const sameTextInput=textOnly&&(!explicitInput||explicitInput===textPending?.turn.id);
 const typed=textPending&&(!textPending.response||sameTextInput)?textPending:null;
 const nativeInput=nativeCascade()&&!textOnly&&!follow&&!typed&&!v?(explicitInput||(nativeCommitted.length===1?nativeCommitted[0]:null)):null;
 if(nativeInput){const i=nativeCommitted.indexOf(nativeInput);if(i>=0)nativeCommitted.splice(i,1);}
 const matchedTurn=follow||((cascade()||nativeMetrics())&&explicitInput?chatInputs.get(explicitInput):null)||typed?.turn||v?.turn||(nativeInput?chatNewTurn({item_id:nativeInput}):null)||chatTurns.find(t=>!t.response&&!t.finished);
 const turn=matchedTurn||chatNewTurn({},false,undefined,{assistantOnly:textOnly});
 if(!follow)toolLoop.newTurn(turn);
 if(v){v.phase="response";v.responseId=id;visionResponses.set(id,v);}
 if(nativeMetrics()){bindNativeEndpoint(turn,nativeInput||explicitInput||turn.id);renderTurnLatency(turn);}
 else if(native()){const end=nativeClock.take(performance.now());if(end){turn.latency.startedAt=end.at;turn.latency.source=end.source;}renderTurnLatency(turn);}
 turn.response=id;chatResponses.set(id,turn);if((typed&&!follow)||(follow&&textPending?.turn===follow)){textPending.response=id;const typed=textPending;clearTimeout(typed.timer);typed.timer=setTimeout(()=>failText("文字回复超时，请重新连接"),120000);}
}
function chatASR(e,receivedAt){
 const id=chatInputId(e);let turn=(id&&chatInputs.get(id))||(eventId(e)&&chatResponses.get(eventId(e)));
 if(nativeCascade()&&!turn&&id){const candidates=chatTurns.filter(t=>t.response&&!t.finished&&!t.typed&&!t.hasAsr&&!t.id);if(candidates.length===1){turn=candidates[0];turn.id=id;chatInputs.set(id,turn);}else return;}
 if(!turn&&textPending)return;
 if(!turn)turn=chatTurns.find(t=>!t.hasAsr&&!t.finished)||chatActive||chatNewTurn(e);
 if(turn.typed)return;
 if(id&&!chatInputs.has(id))chatInputs.set(id,turn);
 const text=e.transcript??e.text??e.delta??"";
 if(typeof text!=="string")return;
 if(turn.visual){if(!text.trim())return;turn.visual=false;turn.latency.startedAt=null;turn.group.hidden=false;turn.userText.parentElement.querySelector(".chat-author").textContent="你 · ASR";const v=visionResponses.get(turn.response)||visionAwait;if(v)v.contested=true;renderTurnLatency(turn);}
 const final=/completed|done|final/.test(e.type||"")||e.is_final===true||e.type==="asr.transcript";
 if(final&&nativeMetrics()&&turn.latency.startedAt===null&&text.trim()){turn.latency.startedAt=receivedAt;turn.latency.source="asr";bindNativeEndpoint(turn,id);const i=nativeCommitted.indexOf(id);if(i>=0)nativeCommitted.splice(i,1);renderTurnLatency(turn);}
 if(final&&!native()&&!nativeAura()&&turn.latency.startedAt===null){
   turn.latency.startedAt=receivedAt;
   if(turn.latency.cascade&&e.cascade_timing){
     const timing=e.cascade_timing;
     Object.assign(turn.latency.stages,timing);
     if(Number.isFinite(timing.speech_end_to_asr_ms)&&timing.speech_end_to_asr_ms>=0)turn.latency.speechEndAt=receivedAt-timing.speech_end_to_asr_ms;
   }
   renderTurnLatency(turn);
 }
 if(e.transcript!==undefined||e.text!==undefined||final)turn.asr=text;else turn.asr+=text;
 turn.hasAsr=Boolean(turn.asr)||final;
 turn.userText.textContent=turn.asr||"未识别到有效语音";turn.userText.classList.toggle("chat-placeholder",!turn.asr);chatScroll();
}
function chatDelta(e,receivedAt){
 const turn=chatResponses.get(eventId(e));if(!turn)return;
 const text=e.delta??e.text??"";if(typeof text!=="string"||!text)return;
 const channel=/audio_transcript/.test(e.type)?"audio":"text";
 // Prefer the first transcript channel; avoid duplicate mirrored text.
 if(turn.channel&&turn.channel!==channel)return;turn.channel=channel;
 if(text.trim()&&turn.latency.textAt===null){turn.latency.textAt=receivedAt;renderTurnLatency(turn);}
 turn.group.hidden=false;turn.answer.hidden=false;turn.note.hidden=true;turn.assistantText.textContent+=text;turn.state.textContent="";chatScroll();
}
function chatListen(e){
 const turn=(cascade()&&chatInputId(e)?chatInputs.get(chatInputId(e)):null)||chatResponses.get(eventId(e))||chatActive;if(!turn||turn.finished)return;
 turn.finished=true;if(!turn.assistantText.textContent){turn.answer.hidden=true;turn.note.textContent="◌  保持聆听 · 未生成回复";turn.note.hidden=false;}chatScroll();
}
function chatFinish(id,interrupted=false){
 const turn=chatResponses.get(id);if(!turn)return;
 turn.finished=true;
 if(interrupted&&turn.latency.nativeMetrics){turn.latency.completedAudio=false;renderTurnLatency(turn);}
 if(interrupted){if(turn.assistantText.textContent){turn.state.textContent="已打断";}else if(!turn.note.hidden){return;}else{turn.note.textContent="回复已打断";turn.note.hidden=false;}}
 else if(!turn.assistantText.textContent&&turn.note.hidden){turn.note.textContent="未生成文本回复";turn.note.hidden=false;}
 chatScroll();
}
function chatReset(clear=false){nativeEndpoints.clear();nativeCommitted.length=0;chatTurns=[];chatResponses.clear();chatInputs.clear();chatActive=null;if(clear){$("conversation").replaceChildren();toolCards.clear();}updateTurnCount();}
function say(text){const msg=String(text).trim();if(!msg)return;const note=chatNode("div","chat-notice",msg);$("conversation").append(note);chatScroll();}
function base64(bytes){let s="";for(let i=0;i<bytes.length;i+=8192)s+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(s);}
function captureFrame(){
 const canvas=document.createElement("canvas");
 canvas.width=320;
 canvas.height=240;
 canvas.getContext("2d").drawImage($("video"),0,0,canvas.width,canvas.height);
 return canvas.toDataURL("image/jpeg",.7).split(",")[1];
}
function capture(pcm){
 if(!ready||!sessionConfigured||!canSendAudio()||(nativeAura()&&textPending))return;
 let sum=0;for(const v of pcm)sum+=(v/32768)**2;
 const rms=Math.sqrt(sum/pcm.length);$("rms").textContent=rms.toFixed(3);updateMeter(rms);
 if(ws.bufferedAmount>1024*1024){say("\nNetwork backpressure; disconnecting.\n");disconnect();return;}
 const now=performance.now();
 // Delay visual and typed requests while mic activity may still be in transit.
 if(rms>=.008)lastVoiceAt=now;
 if(native()||nativeAura())nativeClock.observe(rms,now);
 if(sources.size)lastPlaybackAt=now;
 pending.push(pcm);
 if(pending.length>=10){flushAudio();visionTick(now);}
}

function releaseOutputGain(id){
 if(responseAudio.has(id)||jitter.has(id)||[...sources].some(source=>source.id===id))return;
 outputGains.get(id)?.disconnect();
 outputGains.delete(id);
 if(duckedResponse===id)duckPlayback();
}

function playedFrameCursor(id,frames,rate){
 const clock=playbackFrames.get(id)||new PlaybackCursor();
 playbackFrames.set(id,clock);
 return clock.append(frames,rate);
}
function playAudio(e){
 const id=eventId(e);
 const data=e.delta||e.audio;
 if(!id||retired.has(id)||typeof data!=="string"||!data||!ctx)return;
 const raw=atob(data),n=Math.floor(raw.length/2);
 if(!n)return;
 const buf=ctx.createBuffer(1,n,e.sample_rate_hz||24000);
 const samples=buf.getChannelData(0);
 for(let i=0;i<n;i++){
   let sample=raw.charCodeAt(i*2)|(raw.charCodeAt(i*2+1)<<8);
   if(sample>=32768)sample-=65536;
   samples[i]=sample/32768;
 }
 let gain=outputGains.get(id);
 if(!gain){
   gain=ctx.createGain();
   gain.gain.value=duckedResponse===id ? softInterruptionGain : 1;
   gain.connect(ctx.destination);
   outputGains.set(id,gain);
 }
 const source=ctx.createBufferSource();
 source.buffer=buf;
 source.connect(gain);
 // Rebuffer cascade audio only when the playback cursor has underrun.
 // Preserve the original timing for native/AURA backends.
 const now=ctx.currentTime;
 const start=bufferedPlayback() ? (nextPlay<=now+.005 ? now+.015 : nextPlay) : Math.max(now+.02,nextPlay);
 nextPlay=start+buf.duration;
 const meta={source,id,start,duration:buf.duration,frames:buf.length,rate:buf.sampleRate,item:e.item_id,generation:sessionGeneration};
 sources.add(meta);
 source.onended=()=>{
   sources.delete(meta);
   source.disconnect();
   if(meta.generation!==sessionGeneration||retired.has(id))return;
   if(!playbackBusy()&&ready&&!responsePending)setPhase("listening");
   const ms=(playback.get(id)||0)+buf.duration*1000;
   playback.set(id,ms);
   recordPlayedAudio(id,ms);
   const local=playedFrameCursor(id,buf.length,buf.sampleRate);
   const cursor=nativeMetrics()?completedPlaybackCursor(e,local,playbackAck.get(id)||0):local;
   playbackAck.set(id,cursor);
   send({type:"playback.ack",response_id:id,item_id:e.item_id,played_ms:cursor,committed_ms:cursor},nativeMetrics());
   releaseOutputGain(id);
 };
 if(bufferedPlayback()){
   const turn=chatResponses.get(id);
   if(turn&&turn.latency.playAt===null){
     turn.latency.playAt=performance.now()+Math.max(0,start-ctx.currentTime)*1000;
     renderTurnLatency(turn);
   }
 }
 source.start(start);
 return {start,end:nextPlay};
}
function receive(e){
 const receivedAt=performance.now();
 log("in",e);const t=e.type||"";
 if(nativeMetrics()){
   const id=eventId(e),turn=chatResponses.get(id);
   const metrics=e.response?.metadata?.vllm_omni?.stage_metrics??e.metadata?.vllm_omni?.stage_metrics??e.vllm_omni?.stage_metrics;
   if(turn&&!retired.has(id)&&metrics&&typeof metrics==="object"&&!Array.isArray(metrics)){
     const byResponse=turn.latency.nativeStageMetrics??=new Map();
     const previous=byResponse.get(id)||{};
     byResponse.set(id,mergeStageObservations(previous,metrics));renderTurnLatency(turn);
   }
 }
 if(cascade()&&t==="cascade.context"){const turn=chatResponses.get(e.response_id);if(turn){turn.latency.contextInfo=e;renderTurnLatency(turn);}return;}
 if(cascade()&&t==="cascade.metric"){
   const turn=(e.item_id&&chatInputs.get(e.item_id))||(e.response_id&&chatResponses.get(e.response_id));
   if(turn&&["response_judge","llm_ttft","tts_first_audio"].includes(e.stage)&&Number.isFinite(e.elapsed_ms)&&turn.latency.stages[e.stage]===undefined){
     turn.latency.stages[e.stage]=e.elapsed_ms;
     renderTurnLatency(turn);
   }
   return;
 }
 if((native()||nativeAura())&&t==="input_audio_buffer.speech_stopped"){if(nativeMetrics())rememberNativeEndpoint(e,receivedAt);else nativeClock.serverEnd(receivedAt);voicePending=false;return;}
 if((native()||cascade()||nativeAura())&&t==="error"&&!sessionConfigured){say(e.error?.message||"会话配置失败");void disconnect();return;}
 if((t==="session.created"||t==="session.updated")&&e.session?.omniduplex_local_models){displayLocalASR(e.session.omniduplex_local_models.asr);}
 if((t==="session.created"||t==="session.updated")&&e.session?.capabilities){
   sessionCapabilities=e.session.capabilities;
   videoRequired=requiresVideoInput(sessionCapabilities);
   syncCamera();
 }
 if(t==="duplex.function_call.settled"){
   const {call_id,state}=e.event||{};
   toolLoop.settle(call_id,state);
   return;
 }
 if(["conversation.item.added","conversation.item.created","conversation.item.done"].includes(t)&&e.item?.type==="function_call_output"){
   toolLoop.settle(e.item.call_id,"accepted",e.item.output);
   return;
 }
 if(t==="error"&&e.error?.code==="tool_result_timeout")return;
 if(t==="error"&&["api_asr_turn_failed","api_llm_turn_failed","api_tts_turn_failed","native_tts_input_stream_closed","request_context_budget_exceeded"].includes(e.error?.code)){
   // The owning response, if one exists, is retired by its failed response.done.
   // An isolated request error must not restore/stop another reply's audio.
   say(e.error.message||"本轮模型请求失败，可以继续对话。");return;
 }
 if(t==="error"&&pendingTtsUpdate&&e.error?.event_id===pendingTtsUpdate.event_id){
   finishTtsUpdate("更新失败："+(e.error?.message||"服务端拒绝参数"));return;
 }
 if(t==="error"&&sessionUpdateId&&e.error?.event_id===sessionUpdateId){
   say(e.error.message||"会话配置失败");
   void disconnect();
   return;
 }
 const completedCall=callCollector.take(e);
 if(completedCall&&currentEvent(completedCall)){toolLoop.call(completedCall);return;}
 if(t==="session.updated"){
   if(e.session?.tts_config||apiTtsValues){
     apiTtsValues=renderTtsSettings($("apiTtsSettings"),e.session?.tts_config);
     $("legacyTtsSettings").hidden=Boolean(apiTtsValues);
   }
   if(pendingTtsUpdate&&nativeTtsConfirmed(e.session,pendingTtsUpdate))finishTtsUpdate("服务端已确认，新提交的推理请求生效。");
   const confirmedMode=e.session?.interruption_mode;
   if(["semantic","instant"].includes(confirmedMode))interruptionMode=confirmedMode;
   if(!native()&&!nativeAura()&&!sessionConfigured&&$("outputMode").value==="text"&&(
     !sessionCapabilities?.supports_text_only_output||
     e.session?.output_modalities?.join(",")!=="text"
   )){
     say("服务端未确认仅文本输出，请更新 AURA 后端或选择语音 + 文本。");
     void disconnect();
     return;
   }
   sessionUpdateId=null;
   sessionConfigured=true;syncControls();return;
 }
 if(t==="output_audio_buffer.cleared"||(t==="response.done"&&e.response?.status==="cancelled")){
   if(t==="response.done"){
     toolLoop.done(e);
     finishVision(eventId(e),"cancelled");
   }
   const reason=e.response?.status_details?.reason||t;
   const acousticInterruption=["interruption_instant","interruption_duration"].includes(reason);
   interruptPlayback(reason,acousticInterruption?null:eventId(e));
   return;
 }
 if(t==="response.done")toolLoop.done(e);
 if(t==="response.done"&&["failed","incomplete"].includes(e.response?.status)){
   const id=eventId(e);
   if(id)interruptPlayback(e.response.status,id);
   finishVision(id,e.response.status);
   return;
 }
 if(t==="session.created"){if(serverMcpTools.length){$("toolStatus").textContent="服务端 MCP 已连接";}if(native()||nativeAura()){sessionConfigured=true;sessionUpdateId=null;clearInterval(heartbeat);heartbeat=setInterval(()=>send({type:"session.heartbeat"},false),30000);}if((nativeCascade()||nativeAura())&&toolCatalog.length&&sessionCapabilities&&(sessionCapabilities.tool_mode==="none"||(Number.isInteger(sessionCapabilities.max_tools)&&toolCatalog.length>sessionCapabilities.max_tools))){say("当前原生后端不支持已注册工具数量或协议，请更新官方镜像。");void disconnect();return;}ready=true;renderToolCatalog();$("status").textContent="Connected";syncControls();setPhase("listening");return;}
 if(t==="input_audio_buffer.speech_started"){
   voicePending=true;lastVoiceAt=performance.now();
   if(visionAwait?.phase==="sent")visionAwait.contested=true;
   if(!native()&&!cascade()&&!nativeAura())startSoftInterruption();
   if(!playbackBusy())setPhase("listening");
   return;
 }
 if(t==="overlap.decision"&&interruptionMode==="semantic"&&voicePending&&e.action==="listen"&&e.reason==="aura_interruption_semantic"){
   const duration=e.metadata?.overlap_speech_ms;
   const speech=e.metadata?.interruption_speech_detected??(typeof duration==="number"?duration>0:undefined);
   if(speech===false)duckPlayback();
   else if(speech===true&&!duckedResponse)startSoftInterruption();
   return;
 }
 if(t==="input_audio_buffer.committed"){
   if(native()){
     if(nativeCascade()){
       const inputId=chatInputId(e);
       if(inputId){
         toolLoop.cancelAutomaticFollowup();
         if(!nativeCommitted.includes(inputId)){
           nativeCommitted.push(inputId);
           if(nativeCommitted.length>128)nativeCommitted.shift();
         }
       }
     }
     voicePending=false;
     return;
   }
   if(cascade())voicePending=false;
   const v=visionAwait?.phase==="sent"?visionAwait:null;
   const visual=Boolean(v&&!v.contested&&!voicePending);
   voicePending=false;visionBuffered=false;lastVisionCommitAt=performance.now();
   if(!playbackBusy())setPhase("thinking");
   const turn=chatNewTurn(e,visual,receivedAt);
   if(v){v.phase="committed";v.turn=turn;if(!visual)log("local",{type:"vision.contested",event_id:v.eventId});}
   responsePending=true;return;
 }
 if(t==="response.created"){if(beginResponse(e)){if(!playbackBusy())setPhase("thinking");chatBindResponse(e);}return;}
 if(/input_audio_transcription|input_audio_transcript|asr\.transcript/.test(t)){chatASR(e,receivedAt);return;}
 if(t==="error"){duckPlayback();if(textPending&&(!textPending.response||e.error?.event_id===textPending.eventId||e.error?.event_id===textPending.createId))failText(e.error?.message||"文字请求失败");if(visionAwait&&(e.error?.event_id===visionAwait.eventId||e.event_id===visionAwait.eventId||e.error?.code==="input_audio_buffer_empty")){visionStats.errors++;visionAwait=null;renderVisionStats();visionStatus("视觉提交失败，请查看协议日志");}say("\nError: "+JSON.stringify(e.error||e)+"\n");if(["invalid_input_modality","semantic_vad_unavailable","server_vad_unavailable","invalid_turn_detection","turn_detection_unsupported"].includes(e.error?.code)||/semantic_vad|turn_detection/i.test(e.error?.message||""))disconnect();return;}
 if(t==="response.listen"||t==="response.model_listen"){
   if(cascade()){chatListen(e);if(!playbackBusy()&&!responseAudio.responses.size){responsePending=false;setPhase("listening");}syncTextControls();return;}
   if(native()){if(nativeCascade()){chatListen(e);responsePending=false;}if(!responsePending&&!playbackBusy())setPhase("listening");return;}
   const decision=e.response?.metadata;
   if(decision?.reason==="silence_or_noise"&&decision.model_listen!==true)return;
   const id=eventId(e),v=visionResponses.get(id);
   if(v)v.silent=true;
   if(decision?.model_listen===true||e.model_listen===true||t==="response.model_listen")duckPlayback();
   if(!id||id===responseId){responsePending=false;if(!playbackBusy())setPhase("listening");chatListen(e);}
   return;
 }
 if(t==="response.speak"){
   if(!voicePending&&eventId(e)!==duckedResponse)duckPlayback();
   return;
 }
 if(t==="response.done"){finishVision(eventId(e),e.response?.status||"completed");if(textPending?.response===eventId(e)&&!toolLoop.busy)finishText();}
 if(!currentEvent(e))return;
 if(["response.output_text.delta","response.text.delta","response.output_audio_transcript.delta","response.audio_transcript.delta"].includes(t)){if(e.delta?.trim())toolLoop.answering(eventId(e));const v=visionResponses.get(eventId(e));if(v&&e.delta)v.responded=true;chatDelta(e,receivedAt);}
 if(["response.output_audio.delta","response.audio.delta"].includes(t)){
   const id=eventId(e),v=visionResponses.get(id),turn=chatResponses.get(id);
   if(v)v.responded=true;
   lastPlaybackAt=receivedAt;
   const audio=e.delta||e.audio;
   if(turn?.latency.nativeMetrics){
     const l=turn.latency;
     if(pcmDurationMs(audio,e.sample_rate_hz??24000)===null)return;
     if(typeof e.event_id==="string"&&e.event_id){const seen=l.audioEventIds??=new Set();if(seen.has(e.event_id))return;seen.add(e.event_id);}
   }
   if(turn&&typeof audio==="string"&&audio){
     const l=turn.latency;if(l.audioAt===null)l.audioAt=receivedAt;
     if(l.nativeCascade){const duration=pcmDurationMs(audio,e.sample_rate_hz??24000);if(duration!==null){l.receivedAudioMs=(l.receivedAudioMs||0)+duration;l.audioPackets=(l.audioPackets||0)+1;l.lastAudioAt=receivedAt;}}
     renderTurnLatency(turn);
   }
   setPhase("speaking");responseAudio.append(id,e);
 }
 if(t==="response.done"){
   const id=eventId(e);
   const turn=chatResponses.get(id);if(turn?.latency.nativeMetrics){turn.latency.completedAudio=e.response?.status==="completed";renderTurnLatency(turn);}
   if(!toolLoop.busy)chatFinish(id);
   responseAudio.finish(id);
   if(e.response?.status==="failed")duckPlayback();
   releaseOutputGain(id);
   if(id===responseId){responsePending=false;if(!playbackBusy())setPhase(toolLoop.busy?"thinking":"listening");}
 }
}
function recordPlayedAudio(id,ms){const turn=chatResponses.get(id);if(turn?.latency.nativeMetrics){(turn.latency.playedByResponse??=new Map()).set(id,ms);renderTurnLatency(turn);}}
function stopLocal(ids){
 jitter.discard(ids);
 const now=ctx?.currentTime||0;
 const partial=new Map();
 for(const m of sources){
   if(ids&&!ids.has(m.id))continue;
   const played=Math.max(0,Math.min(m.duration,now-m.start))*1000;
   if(played>0){
     const prev=partial.get(m.id)||{ms:0,cursor:playbackAck.get(m.id)||0,item:m.item};
     prev.ms+=played;
     const frames=now>=m.start+m.duration?m.frames:Math.min(m.frames,Math.floor(played*m.rate/1000));
     prev.cursor=playedFrameCursor(m.id,frames,m.rate);
     partial.set(m.id,prev);
   }
   m.source.onended=null;
   m.source.stop();
   m.source.disconnect();
   sources.delete(m);
 }
 for(const [id,p] of partial){
   const ms=(playback.get(id)||0)+p.ms;
   playback.set(id,ms);
   recordPlayedAudio(id,ms);
   const cursor=Math.max(playbackAck.get(id)||0,p.cursor);
   playbackAck.set(id,cursor);
   send({type:"playback.ack",response_id:id,item_id:p.item,played_ms:cursor,committed_ms:cursor},nativeMetrics());
 }
 for(const [id,gain] of outputGains){
   if(!ids||ids.has(id)){gain.disconnect();outputGains.delete(id);}
 }
 nextPlay=Math.max(now,...[...sources].map(m=>m.start+m.duration));
 if(ready&&!playbackBusy())setPhase(responsePending?"thinking":"listening");
}
function displayLocalASR(id){
 const supported=typeof id==="string"&&id.length<=120&&/^[A-Za-z0-9][A-Za-z0-9_.-]*(?:\/[A-Za-z0-9][A-Za-z0-9_.-]*)?$/.test(id)&&!id.split("/").some(part=>/^(od_sk_|sk-)/i.test(part));
 const [namespace,model]=supported?id.split("/"):[];
 const name=supported?(model&&model.toLowerCase().startsWith(namespace.toLowerCase())?model:id):"型号未上报";
 for(const el of document.querySelectorAll("[data-bound-local-asr]")){el.textContent="本地ASR/"+name;el.title=supported?id:"";}
}
async function disconnect(){displayLocalASR();apiTtsValues=renderTtsSettings($("apiTtsSettings"),null);$("legacyTtsSettings").hidden=false;finishTtsUpdate("连接后可热更新；已开始的合成不改变。");clearInterval(heartbeat);heartbeat=null;callCollector.reset();nativeClock.reset();nativeEndpoints.clear();nativeCommitted.length=0;sessionCapabilities=null;sessionUpdateId=null;activeToolTimeout=null;sessionConfigured=false;if(textPending)failText("连接已断开");toolLoop.cancel();void registry.close();ready=false;visionAwait=null;visionResponses.clear();voicePending=false;sessionGeneration++;responseAudio.clear();duckPlayback();stopLocal();if(ws?.readyState===WebSocket.OPEN){send({type:"session.close"});ws.close();}else ws?.close();ws=null;mic?.getTracks().forEach(t=>t.stop());mic=null;closeCamera();node?.disconnect();if(ctx&&ctx.state!=="closed")await ctx.close();ctx=null;$("status").textContent="Disconnected";$("connect").disabled=false;setPhase("idle");syncCamera();syncControls();}
function readNativeTurnSettings(){
 const number=id=>$(id).value===""?null:$(id).valueAsNumber;
 return {eagerness:$("nativeEagerness").value,turnDetection:$("nativeTurnDetection").value,
 serverVad:{threshold:number("nativeVadThreshold"),prefix_padding_ms:number("nativeVadPrefix"),silence_duration_ms:number("nativeVadSilence"),min_speech_duration_ms:number("nativeVadMinSpeech")},
 smartTurn:{candidate_silence_ms:number("nativeSmartCandidate"),max_silence_ms:number("nativeSmartMax"),completion_threshold:number("nativeSmartThreshold")}};
}
function readNativeCascadeSession(){
 const number=id=>$(id).value===""?null:$(id).valueAsNumber;
 return nativeCascadeSession({model:backend().model,instructions:$("nativePrompt").value,
 replyLanguage:$("nativeLanguage").value,
 llmBackend:nativeApiLlm()?"api":"local",historyTurns:number("nativeHistoryTurns"),
 speaker:$("speaker").value,language:$("language").value,instruct:$("ttsInstruct").value,
 outputMode:$("outputMode").value,temperature:number("nativeTemperature"),maxTokens:number("nativeMaxTokens"),
 topP:number("nativeTopP"),topK:number("nativeTopK"),minP:number("nativeMinP"),presencePenalty:number("nativePresencePenalty"),repetitionPenalty:number("nativeRepetitionPenalty"),tools:[...toolCatalog,...serverMcpTools],toolTimeout:activeToolTimeout,
 toolMode:$("cascadeToolMode").value,maxToolRounds:Number($("toolMaxRounds").value),overlap:$("nativeOverlap").value,...readNativeTurnSettings()});
}
async function connect(){
 if(ws||$("connect").disabled)return;
 if(smallLocalTts()&&$("ttsInstruct").value.trim()){say("当前 0.6B TTS 不支持风格指令。请清除已保存提示词或切回 1.7B。");return;}
 if(uiCapabilities().historyLimit&&!$("nativeHistoryTurns").validity.valid){
   openInvalidSetting("llm","nativeHistoryTurns","历史轮数须为 0–1000 的整数。");
   return;
 }
 const nativeTurn=readNativeTurnSettings();
 if(nativeAura()){const invalid=["nativeTemperature","nativeMaxTokens","nativeTopP","nativeTopK","nativeMinP"].find(id=>!$(id).validity.valid);if(invalid){openInvalidSetting("llm",invalid,"请检查生成参数。");return;}}
 if(nativeCascade()||nativeAura()){
   const fields=nativeTurn.turnDetection==="server_vad"?["nativeVadThreshold","nativeVadPrefix","nativeVadSilence","nativeVadMinSpeech"]:nativeTurn.eagerness==="custom"?["nativeSmartCandidate","nativeSmartMax","nativeSmartThreshold"]:[];
   const invalid=fields.find(id=>!$(id).validity.valid);
   if(invalid){openInvalidSetting("voice",invalid,"请检查轮次检测参数。");return;}
   if(nativeTurn.turnDetection==="semantic_vad"&&nativeTurn.eagerness==="custom"&&nativeTurn.smartTurn.max_silence_ms<nativeTurn.smartTurn.candidate_silence_ms){
     openInvalidSetting("voice","nativeSmartMax","最大静音等待不得小于首次静音阈值。");return;
   }
 }
 const turnMode=$("turnMode").value;
 let serverVad;
 if(!native()&&!cascade()&&!nativeAura()&&turnMode==="server_vad"){
   const invalid=Object.keys(serverVadFields).find(id=>!$(id).validity.valid);
   if(invalid){openInvalidSetting("voice",invalid,"请检查服务端 VAD 参数。");return;}
   serverVad=Object.fromEntries(Object.entries(serverVadFields).map(([id,key])=>[key,$(id).valueAsNumber]));
 }
 const timeout=$("toolTimeout");
 const timeoutSeconds=timeout.valueAsNumber;
 if((!native()||nativeCascade())&&toolsEnabled()&&(timeout.validity.badInput||(timeout.value&&!(Number.isFinite(timeoutSeconds)&&timeoutSeconds>0)))){
   openInvalidSetting("tools","toolTimeout","工具结果超时必须是大于 0 的秒数。");
   return;
 }
 if(cascade()&&timeout.value&&!(timeoutSeconds>=1&&timeoutSeconds<=300)){openInvalidSetting("tools","toolTimeout","Pipecat 工具超时需为 1–300 秒。");return;}
 activeToolTimeout=toolsEnabled()&&timeout.value ? timeoutSeconds : null;
 $("connect").disabled=true;
 syncVoiceInputControls();
 chatReset();
 resetVision();
 toolLoop.reset();
 const { mode, earlyBargeIn, overlap_policy, turn_detection }=interruptionConfig(
   $("interruptionMode").value,turnMode,$("earlyBargeIn").checked,serverVad
 );
 const interruptionDurationMs=$("interruptionDuration").valueAsNumber;
 softInterruptionGain=$("softInterruptionVolume").valueAsNumber/100;
 const microphoneConstraints=Object.fromEntries(microphoneOptions.map(id=>[id,$(id).checked]));
 try{
   if(!native()||nativeCascade()){const registered=await loadToolCatalog();if(registered?.errors?.length)throw Error("客户端工具注册失败："+registered.errors.join("；"));}else{toolCatalog=[];serverMcpTools=[];renderToolCatalog();}
   ctx=new AudioContext();
   await ctx.resume();
   if(!(cascade()||uiCapabilities().typedInput)||$("cascadeInputMode").value!=="text"){
     if(!navigator.mediaDevices)throw Error("Use HTTPS or localhost for microphone access.");
     mic=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,...microphoneConstraints}});
      log("local",{type:"client.audio_processing",processing:syncAudioProcessing()});
     await ctx.audioWorklet.addModule("pcm-worklet.js");
     node=new AudioWorkletNode(ctx,"pcm-capture");
     node.port.onmessage=e=>capture(e.data);
     const gain=ctx.createGain();
     gain.gain.value=0;
     ctx.createMediaStreamSource(mic).connect(node).connect(gain).connect(ctx.destination);
   }
   endMs=lastFrame=nextPlay=0;
   responsePending=false;
   pending=[];
   retired.clear();playback.clear();playbackAck.clear();playbackFrames.clear();responseAudio.clear();jitter.clear();
   responseId=null;
   interruptionMode=native()?"native":mode;
   sessionGeneration++;
   const socket=new WebSocket(backendSocketUrl(backendKey,location.origin,{nativeAura:nativeAura()}));
   ws=socket;
   $("status").textContent="Connecting";
   setPhase("connecting");
   syncControls();
   socket.onopen=()=>{
     
     sessionUpdateId="session_"+crypto.randomUUID();
     if(nativeCascade()){try{send({type:"session.update",event_id:sessionUpdateId,session:readNativeCascadeSession()});}catch(err){say(err.message);void disconnect();}return;}
     if(native()){send({type:"session.update",event_id:sessionUpdateId,session:nativeSession({language:$("nativeLanguage").value,instructions:$("nativePrompt").value,refAudio:nativeRefAudio})});return;}
     const instructions=sessionPrompt();
     if(nativeAura()){try{const number=id=>$(id).value===""?null:$(id).valueAsNumber;send({type:"session.update",event_id:sessionUpdateId,session:nativeAuraSession({model:backend().model,instructions,speaker:$("speaker").value,language:$("language").value,instruct:$("ttsInstruct").value.trim(),temperature:$("nativeTemperature").value===""?null:$("nativeTemperature").valueAsNumber,maxTokens:number("nativeMaxTokens"),topP:number("nativeTopP"),topK:number("nativeTopK"),minP:number("nativeMinP"),historyTurns:number("nativeHistoryTurns"),outputMode:$("outputMode").value,overlap:$("nativeOverlap").value,tools:[...toolCatalog,...serverMcpTools],toolTimeout:activeToolTimeout,toolMode:$("cascadeToolMode").value,maxToolRounds:Number($("toolMaxRounds").value),turnMode:nativeTurn.turnDetection==="server_vad"?"server_vad":nativeTurn.eagerness,serverVad:nativeTurn.serverVad,smartTurn:nativeTurn.smartTurn})});}catch(err){say(err.message);void disconnect();}return;}
     if(cascade()){let sampling;try{sampling={...cascadeSamplingSettings(),cascade_judge_config:judgeSettings(),...contextSettings(),...(activeToolTimeout!==null?{cascade_tool_timeout_s:activeToolTimeout}:{})};}catch(err){say(err.message);disconnect();return;}send({type:"session.update",event_id:sessionUpdateId,session:{model:backend().model,instructions,modalities:$("outputMode").value==="text"?["text"]:["audio","text"],tools:toolCatalog,extra_body:{...sampling,cascade_llm_model:$("cascadeLlm").value.trim(),cascade_llm_base_url:$("cascadeLlmBaseUrl").value.trim(),cascade_llm_api_key:$("cascadeLlmApiKey").value.trim(),smart_turn_enabled:$("cascadeSmart").checked,response_judge_enabled:$("cascadeJudge").checked,interruption_mode:$("cascadeInterruption").value,tts_speaker:$("speaker").value,tts_language:$("language").value,tts_instruct:$("ttsInstruct").value.trim()}}});return;}
     send({type:"session.update",event_id:sessionUpdateId,session:{
       model:backend().model,
       modalities:$("outputMode").value==="text"?["text"]:["text","audio"],
       ...thinkerSettings(),
       ...(toolCatalog.length?{tools:toolCatalog}:{}),
       input_audio_format:"pcm16",
       output_audio_format:"pcm16",
       sample_rate_hz:16000,
       audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},
       overlap_policy,
       turn_detection,
       instructions,
       extra_body:{
         interruption_mode:interruptionMode,
         interruption_early_barge_in:earlyBargeIn,
         ...(earlyBargeIn?{interruption_duration_ms:interruptionDurationMs}:{}),
         auto_response:false,
         aura_system_prompt:instructions,
         ...(activeToolTimeout!==null?{tool_result_timeout_s:activeToolTimeout}:{}),
         tts_task_type:"CustomVoice",
         tts_language:$("language").value,
         tts_speaker:$("speaker").value,
         tts_instruct:$("ttsInstruct").value.trim(),
       },
     }});
   };
   socket.onmessage=e=>{if(ws===socket)try{receive(JSON.parse(e.data));}catch(err){say(err.message);}};
   socket.onclose=()=>{if(ws===socket)disconnect();};
   socket.onerror=()=>say("WebSocket error; check server health and logs.");
 }catch(e){
   say(e.message);
   await disconnect();
 }
}
function stopPlayback(){
 if(native()&&!responsePending&&!playbackBusy()&&!toolLoop.busy)return;
 const id=native()&&responseId&&!retired.has(responseId)&&(!textPending||textPending.response===responseId)?responseId:null;
 interruptPlayback("manual_stop");
 // The native clear command also interrupts generation and accepts completed responses.
 send(id?{type:"output_audio_buffer.clear",response_id:id}:{type:"output_audio_buffer.clear"});
}
$("connect").onclick=connect;$("disconnect").onclick=disconnect;$("stop").onclick=stopPlayback;$("camera").onclick=toggleCamera;
for(const event of ["loadeddata","playing","waiting"])$("video").addEventListener(event,syncCamera);
$("export").onclick=()=>{const a=document.createElement("a");const url=URL.createObjectURL(new Blob([events.map(e=>JSON.stringify(e)).join("\n")],{type:"application/x-ndjson"}));a.href=url;a.download="omni-events.jsonl";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};

function preference(key,value){try{if(value===undefined)return localStorage.getItem("omni."+key);localStorage.setItem("omni."+key,value);}catch{}return null;}
function readAudioProcessing(){
 const requested=Object.fromEntries(microphoneOptions.map(id=>[id,$(id).checked]));
 const supported=navigator.mediaDevices?.getSupportedConstraints?.()??{};
 const track=mic?.getAudioTracks()[0];
 return audioProcessingStatus(requested,supported,track?.readyState==="live"?track.getSettings?.():null);
}
function syncAudioProcessing(){
 const status=readAudioProcessing();
 for(const id of microphoneOptions){
   const s=status[id];
   $(id+"Status").textContent=s.actual!==null
     ? (s.actual?"实际已开启":"实际已关闭")+(s.actual!==s.requested?"（与请求不一致）":"")
     : !navigator.mediaDevices?"当前环境无法访问麦克风":!s.supported?"浏览器未声明支持":mic?"实际状态未知":"浏览器支持 · 连接后确认";
 }
 return status;
}
function openInvalidSetting(pane,id,message){
 location.hash="settings/"+pane;
 showPage();
 const control=$(id),details=control.closest("details");
 if(details)details.open=true;
 control.setCustomValidity(message);
 control.reportValidity();
 control.setCustomValidity("");
 control.focus();
}
function syncVoiceInputControls(){
 const active=Boolean(ws)||$("connect").disabled;
 const semantic=$("interruptionMode").value==="semantic";
 $("semanticInterruptionSettings").hidden=!semantic||nativeAura();
 $("serverVadSettings").hidden=$("turnMode").value!=="server_vad";
 $("interruptionDurationRow").hidden=!semantic||!$("earlyBargeIn").checked;
 for(const id of ["turnMode","interruptionMode","earlyBargeIn","interruptionDuration","softInterruptionVolume","outputMode",...Object.keys(serverVadFields),...microphoneOptions])$(id).disabled=active;
 if(nativeAura()){
   $("interruptionMode").disabled=true;
   $("interruptionMode").closest("label").hidden=true;
   $("outputMode").disabled=active;
 }else{$("interruptionMode").closest("label").hidden=false;}
 syncAudioProcessing();
}
function syncControls(){syncTextControls();syncToolControls();syncVisionControls();syncVoiceInputControls();const active=Boolean(ws);$("status").dataset.connected=String(ready);$("connect").hidden=ready;$("stop").disabled=!ready||(!native()&&$("outputMode").value==="text");$("disconnect").disabled=!active;for(const id of ["playbackInitial","playbackRebuffer","playbackMaxWait","playbackAdaptive","prompt","thinkerMaxTokens","thinkerTemperature","thinkerLength","thinkerReset"]){const control=$(id);if(control)control.disabled=active;}for(const id of ["speaker","language","ttsStyle","ttsInstruct","ttsReset"])$(id).disabled=active&&!(uiCapabilities().turnBased&&ready&&sessionConfigured);syncBackendControls();}
function cameraReady(){
 const video=$("video");
 return Boolean(cam&&video.srcObject===cam&&video.readyState>=2&&video.videoWidth&&
   cam.getVideoTracks().some(track=>track.readyState==="live"&&!track.muted));
}
function canSendAudio(){return !videoRequired||cameraReady();}

function closeCamera(){
 cameraGeneration++;
 cameraOpening=false;
 const stream=cam;
 cam=null;
 $("video").srcObject=null;
 visionBuffered=false;
 stream?.getTracks().forEach(track=>track.stop());
 syncCamera();
}
async function toggleCamera(){
 if(cam||cameraOpening){closeCamera();return;}
 const generation=++cameraGeneration;
 cameraOpening=true;
 syncCamera();
 try{
   const stream=await navigator.mediaDevices.getUserMedia({video:{width:320,height:240}});
   if(generation!==cameraGeneration){
     stream.getTracks().forEach(track=>track.stop());
     return;
   }
   cam=stream;
   $("video").srcObject=stream;
   for(const track of stream.getVideoTracks()){
     track.addEventListener("mute",()=>{if(cam===stream){visionBuffered=false;syncCamera();}});
     track.addEventListener("unmute",()=>{if(cam===stream)syncCamera();});
     track.addEventListener("ended",()=>{
       if(cam===stream&&!stream.getVideoTracks().some(track=>track.readyState==="live"))closeCamera();
     });
   }
 }catch(err){
   if(generation===cameraGeneration)say("摄像头："+err.message);
 }finally{
   if(generation===cameraGeneration){cameraOpening=false;syncCamera();}
 }
}
function syncCamera(){
 const active=Boolean(cam);
 const hasVideo=cameraReady();
 const canSpeak=!videoRequired||hasVideo;
 $("cameraMount").hidden=!active&&!cameraOpening;
 $("cameraStatus").textContent=hasVideo?"已开启":active||cameraOpening?"等待画面":"未开启";
 $("inputModalities").textContent=nativeAura()&&$("cascadeInputMode").value==="text"?"仅文本":(cascade()||nativeCascade())?($("cascadeInputMode").value==="text"?"仅文本":"音频 + 文本"):native()?(hasVideo?"音频 + 视频":"音频"):hasVideo?"音频 + 文本 + 视频":canSpeak?"音频 + 文本":"仅文本";
 $("audioInputWarning").hidden=canSpeak||(nativeAura()&&$("cascadeInputMode").value==="text");
 $("camera").setAttribute("aria-pressed",String(active||cameraOpening));
 $("camera").title=active?"关闭摄像头":cameraOpening?"取消开启摄像头":"开启摄像头";
 $("cameraLabel").textContent=$("camera").title;
 if(!canSpeak)pending=[];
 syncVisionControls();
}
const phaseLabels={idle:"",connecting:"正在连接",listening:"聆听中",thinking:"处理中",speaking:"回复中"};
function setPhase(phase){
 syncTextControls();
 const voiceStatus=$("voiceStatus");
 voiceStatus.dataset.phase=phase;
 voiceStatus.hidden=phase==="idle";
 const label=$("phase");
 if(label.textContent!==phaseLabels[phase])label.textContent=phaseLabels[phase];
 if(phase==="idle"){$("rms").textContent="—";updateMeter(0);}
}
function updateMeter(rms){const energy=Math.min(1,Math.max(0,rms*5));$("level").style.width=energy*100+"%";}
let logRenderQueued=false;
function scheduleLogRender(){if(logRenderQueued)return;logRenderQueued=true;requestAnimationFrame(()=>{logRenderQueued=false;if(!$("logsPage").hidden)renderEvents();});}
function renderEvents(){
 const query=$("logSearch").value.trim().toLowerCase(),direction=$("logDirection").value;
 const matches=events.filter(e=>(!direction||e.direction===direction)&&(!query||JSON.stringify(e).toLowerCase().includes(query)));
 const shown=matches.slice(-500);const target=$("events");
 target.textContent=shown.map(e=>JSON.stringify(e)).join("\n")||"暂无匹配事件";
 $("logCount").textContent=matches.length+" / "+events.length+" 条"+(matches.length>500?" · 显示最近 500 条":"");
 if($("logFollow").checked)target.scrollTop=target.scrollHeight;
}
$("logSearch").oninput=renderEvents;$("logDirection").onchange=renderEvents;
$("logFollow").onchange=()=>{if($("logFollow").checked)renderEvents();};
$("clearLogs").onclick=()=>{events.length=0;renderEvents();};
const chatMenu=$("chatMenu");
const chatMenuTrigger=chatMenu.querySelector("summary");
document.addEventListener("click",event=>{
 if(chatMenu.open&&!chatMenu.contains(event.target))chatMenu.open=false;
});
chatMenu.addEventListener("keydown",event=>{
 if(event.key!=="Escape"||!chatMenu.open)return;
 event.preventDefault();
 chatMenu.open=false;
 chatMenuTrigger.focus();
});
$("clear").onclick=()=>{chatReset(true);chatMenu.open=false;};
$("theme").onclick=()=>{const t=document.documentElement.dataset.theme==="dark"?"light":"dark";document.documentElement.dataset.theme=t;preference("theme",t);};
document.documentElement.dataset.theme=preference("theme")||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");

const ttsPresets={"default":"","calm":"用自然、平静、温和的语气说话，保持音高、音量和语速稳定，避免夸张的情绪表达。","service":"以专业客服的口吻说话，亲切而克制，吐字清晰，语速适中，保持平稳的语调。","neutral":"用冷静、理性、客观的语气说话，保持情绪中性，避免明显的音调变化和戏剧化表达。"};
function finishTtsUpdate(message){
 clearTimeout(ttsUpdateTimer);ttsUpdateTimer=null;pendingTtsUpdate=null;
 $("nativeTtsStatus").textContent=message;
 $("nativeTtsApply").disabled=!(uiCapabilities().turnBased&&ready&&sessionConfigured&&ws?.readyState===WebSocket.OPEN);
}
function applyTtsUpdate(){
 if(!uiCapabilities().turnBased||!ready||!sessionConfigured||pendingTtsUpdate)return;
 try{
   const id="tts_"+crypto.randomUUID();
   const request=apiTtsValues?{type:"session.update",event_id:id,session:{extra_body:{tts_parameters:apiTtsValues()}}}:
     nativeTtsUpdate({speaker:$("speaker").value,language:$("language").value,instruct:$("ttsInstruct").value.trim()},id);
   if(!send(request))throw Error("会话未连接");
   pendingTtsUpdate=request;
   $("nativeTtsApply").disabled=true;
   $("nativeTtsStatus").textContent="等待服务端确认…";
   ttsUpdateTimer=setTimeout(()=>finishTtsUpdate("未收到参数确认；实际状态未知，可重新应用或检查日志。"),10000);
 }catch(err){finishTtsUpdate("更新失败："+err.message);}
}
$("nativeTtsApply").onclick=applyTtsUpdate;
function matchingTtsStyle(value){return Object.keys(ttsPresets).find(key=>ttsPresets[key]===value)||"custom";}
function updateTtsStyle(save=false){
 const value=$("ttsInstruct").value;
 $("ttsStyle").value=matchingTtsStyle(value);
 $("ttsInstructCount").textContent=value.length+" / 1000";
 if(save)preference("ttsInstruct",value);
}
const storedTtsInstruct=preference("ttsInstruct");
$("ttsInstruct").value=storedTtsInstruct===null?(smallLocalTts()?"":ttsPresets.calm):storedTtsInstruct.slice(0,1000);
$("ttsStyle").onchange=()=>{
 const style=$("ttsStyle").value;
 if(style==="custom"){
   $("ttsDetails").open=true;
   $("ttsInstruct").focus();
   return;
 }
 if(Object.hasOwn(ttsPresets,style)){$("ttsInstruct").value=ttsPresets[style];updateTtsStyle(true);}
};
$("ttsInstruct").oninput=()=>updateTtsStyle(true);
$("ttsReset").onclick=()=>{$("ttsInstruct").value=smallLocalTts()?"":ttsPresets.calm;updateTtsStyle(true);};
if(smallLocalTts()){
  for(const option of $("ttsStyle").options)option.disabled=option.value!=="default";
  $("ttsInstruct").readOnly=true;
  $("ttsReset").textContent="清除不受支持的风格指令";
  $("ttsDetails").querySelector("summary").textContent="0.6B 不支持风格指令";
}
updateTtsStyle();

const lengthPrompts={short:"默认简洁回答，但用户指定字数或要求详细时必须尽可能满足。",auto:"回答长度遵循用户要求；明确指定字数、段落或详细程度时尽可能满足，不擅自缩短。讲故事应有背景、人物、情节发展、冲突、高潮和结局；长篇任务不要过早结束。简单问题简洁回答。",detail:"默认充分展开解释，提供具体细节和例子；明确指定字数时尽可能满足。",long:"默认采用长篇完整回答，故事包含完整情节和结局，详细问题充分展开；仍遵循用户明确要求。"};
function generationLengthPrompt(mode){return lengthPrompts[mode]||lengthPrompts.auto;}
function contextSettings(){
 const fields=[["cascadeContextBudget","cascade_context_budget"],["cascadeHistoryTurns","cascade_history_turns"],["cascadeOutputReserve","cascade_output_reserve"]];
 const config={cascade_tool_mode:$("cascadeToolMode").value,cascade_max_tool_rounds:Number($("toolMaxRounds").value)};
 for(const [id,key] of fields){const e=$(id);if(id==="cascadeOutputReserve"&&!e.value)continue;if(!e.validity.valid||e.value==="")throw Error("无效上下文参数："+key);config[key]=Number(e.value);}
 return config;
}
function judgeSettings(){
 const cfg={model:$("judgeModel").value.trim(),base_url:$("judgeUrl").value.trim(),api_key:$("judgeKey").value.trim(),prompt:$("judgePrompt").value,context:$("judgeContext").value,error_policy:$("judgePolicy").value,enable_thinking:$("judgeThinking").value==="true"};
 for(const [id,key] of [["judgeTemp","temperature"],["judgeTopP","top_p"],["judgeTokens","max_tokens"],["judgeTimeout","timeout_ms"]]){
   const e=$(id);if(e.value==="")continue;if(!e.validity.valid)throw Error("无效 Judge 参数："+key);cfg[key]=Number(e.value);
 }
 return cfg;
}
function cascadeProtocol(){
 const mode=$("cascadeLlmProtocol").value;
 return mode==="auto"?($("cascadeLlmBaseUrl").value.trim()?"standard":"vllm"):mode;
}
function cascadeSamplingSettings(){
 const protocol=cascadeProtocol(), params={};
 for(const row of document.querySelectorAll("[data-llm-param]")){
   const key=row.dataset.llmParam, mode=row.dataset.llmMode;
   if(mode!=="standard"&&mode!==(protocol==="vllm"?"vllm":"reasoning"))continue;
   if(!$("llmOn_"+key).checked)continue;
   const input=$("llmVal_"+key);
   if(!input.validity.valid||input.value.trim()===""||(key==="top_k"&&Number(input.value)===0))throw new Error("无效的主 LLM 参数："+key);
   params[key]=key==="enable_thinking"?input.value==="true":key==="reasoning_effort"?input.value:Number(input.value);
 }
 return {cascade_llm_params:params,cascade_llm_extensions:protocol};
}
function syncCascadeSampling(active){
 const protocol=cascadeProtocol();
 for(const row of document.querySelectorAll("[data-llm-param]")){
   const key=row.dataset.llmParam,mode=row.dataset.llmMode;
   row.hidden=mode!=="standard"&&mode!==(protocol==="vllm"?"vllm":"reasoning");
   $("llmOn_"+key).disabled=active;
   $("llmVal_"+key).disabled=active||!$("llmOn_"+key).checked;
 }
 for(const id of ["cascadeLlmProtocol","cascadeLength","cascadeSamplingReset"])$(id).disabled=active;
}
function initCascadeSampling(){
 const ids=["cascadeLlmProtocol","cascadeLength",...Array.from(document.querySelectorAll("[data-llm-param]")).flatMap(row=>["llmOn_"+row.dataset.llmParam,"llmVal_"+row.dataset.llmParam])];
 const defaults=Object.fromEntries(ids.map(id=>[id,$(id).type==="checkbox"?$(id).checked:$(id).value]));
 for(const id of ids){
   const el=$(id),saved=preference(id);
   if(saved!==null){
     if(el.type==="checkbox")el.checked=saved==="true";
     else if(el.tagName==="SELECT"){if([...el.options].some(o=>o.value===saved))el.value=saved;}
     else{el.value=saved;if(!el.validity.valid||el.value==="")el.value=defaults[id];}
   }
   el.onchange=()=>{preference(id,el.type==="checkbox"?String(el.checked):el.value);syncCascadeSampling(Boolean(ws));};
 }
 $("cascadeSamplingReset").onclick=()=>{
   for(const id of ids){const el=$(id);if(el.type==="checkbox")el.checked=defaults[id];else el.value=defaults[id];preference(id,String(defaults[id]));}
   syncCascadeSampling(Boolean(ws));
 };
}
function thinkerSettings(){return {max_response_output_tokens:Number($("thinkerMaxTokens").value),temperature:Number($("thinkerTemperature").value)};}
function updateThinkerSettings(save=false){
 const p=thinkerSettings();
 $("thinkerTempValue").textContent=p.temperature.toFixed(2);
 $("thinkerBudget").textContent="理论输入预算："+(16384-p.max_response_output_tokens).toLocaleString()+" tokens（假设上下文为 16K；实际还受服务端配置限制）";
 if(save)for(const id of ["thinkerMaxTokens","thinkerTemperature","thinkerLength"])preference(id,$(id).value);
}
for(const [id,fallback] of [["thinkerMaxTokens","2049"],["thinkerTemperature","0.3"],["thinkerLength","auto"]]){
 const el=$(id),stored=preference(id);
 if(id==="thinkerTemperature")el.value=stored!==null&&stored.trim()!==""&&Number.isFinite(Number(stored))&&Number(stored)>=0&&Number(stored)<=1?stored:fallback;
 else el.value=[...el.options].some(o=>o.value===stored)?stored:fallback;
 el.oninput=()=>updateThinkerSettings(true);
 el.onchange=()=>updateThinkerSettings(true);
}
$("thinkerReset").onclick=()=>{$("thinkerMaxTokens").value="2049";$("thinkerTemperature").value="0.3";$("thinkerLength").value="auto";updateThinkerSettings(true);};
updateThinkerSettings();

const savedVoice=preference("speaker");if([...$("speaker").options].some(option=>option.value===savedVoice))$("speaker").value=savedVoice;
$("language").value="Auto";
$("speaker").onchange=()=>preference("speaker",$("speaker").value);
$("language").onchange=()=>preference("language",$("language").value);
syncCamera();setPhase("idle");

const outputMode=$("outputMode");
if(["text","audio-only"].includes(preference("outputMode")))outputMode.value=preference("outputMode");
outputMode.onchange=()=>{preference("outputMode",outputMode.value);syncControls();};
for(const id of Object.keys(serverVadFields)){
 const control=$(id),stored=preference(id);
 if(stored!==null){
   control.value=stored;
   if(!control.validity.valid)control.value=control.defaultValue;
 }
 control.onchange=()=>{if(control.validity.valid)preference(id,control.value);};
}
const turnMode=$("turnMode");
const savedTurn=preference("turnMode");
if([...turnMode.options].some(option=>option.value===savedTurn))turnMode.value=savedTurn;
else if(savedTurn!==null)preference("turnMode",turnMode.value);
const interruptionSelect=$("interruptionMode");
interruptionSelect.value=interruptionConfig(preference("interruptionMode"),turnMode.value).mode;
turnMode.onchange=()=>{
 preference("turnMode",turnMode.value);
 syncControls();
};
interruptionSelect.onchange=()=>{
 preference("interruptionMode",interruptionSelect.value);
 syncVoiceInputControls();
};
for(const id of ["earlyBargeIn",...microphoneOptions]){
 const control=$(id);
 const stored=preference(id);
 if(stored==="true"||stored==="false")control.checked=stored==="true";
 control.onchange=()=>{preference(id,String(control.checked));syncVoiceInputControls();};
}
for(const [id,unit] of [["interruptionDuration"," ms"],["softInterruptionVolume","%"]]){
 const control=$(id),stored=preference(id);
 const value=Number(stored);
 if(stored!==null&&stored.trim()!==""&&Number.isFinite(value)&&value>=Number(control.min)&&value<=Number(control.max))control.value=stored;
 const update=()=>{
   const text=control.value+unit;
   $(id+"Value").textContent=text;
   control.setAttribute("aria-valuetext",text);
 };
 control.oninput=()=>{update();preference(id,control.value);};
 update();
}
syncControls();

$("visionEnabled").checked=preference("visionEnabled")==="true";
for(const [id,fallback] of [["visionMode","both"],["visionInterval","2000"],["visionCooldown","3000"]]){
 const el=$(id),saved=preference(id);el.value=[...el.options].some(o=>o.value===saved)?saved:fallback;
 el.onchange=()=>{preference(id,el.value);syncVisionControls();};
}
$("visionEnabled").onchange=()=>{preference("visionEnabled",String($("visionEnabled").checked));lastVisionCommitAt=performance.now();syncVisionControls();};
renderVisionStats();syncVisionControls();

let toolCatalog=[];
let serverMcpTools=[];
function toolsEnabled(){return Boolean($('functionEnabled')?.checked||(uiCapabilities().serverMcp&&$('mcpEnabled')?.checked));}
const isServerMcpName=name=>serverMcpTools.some(t=>name.startsWith(t.server_label+'__'));
const registry=new ClientRegistry();
let manualPending=null;
function manualTool(name,args,signal){
 return new Promise((resolve,reject)=>{
   if(manualPending){reject(Error("Another manual call pending"));return;}
   $("manualCall").hidden=false;$("manualArgs").textContent=JSON.stringify({name,arguments:args},null,2);$("manualResult").value="";
   const finish=(error,value)=>{if(!manualPending)return;manualPending=null;$("manualCall").hidden=true;signal.removeEventListener("abort",abort);error?reject(error):resolve(value);};
   const abort=()=>finish(Error("Tool cancelled"));
   manualPending={finish};signal.addEventListener("abort",abort,{once:true});if(signal.aborted)abort();
 });
}
const callCollector=new FunctionCallCollector();
const toolLoop=new ToolLoop({
 send,current:id=>ready&&id===responseId&&!retired.has(id),
 canFollow:()=>ready&&!responsePending&&!voicePending&&!playbackBusy(),
 turn:id=>chatResponses.get(id),
 status:text=>{$("toolStatus").textContent=text;},
 record:event=>{log("local",event);renderToolEvent(event);},
 concurrency:()=>Number($("toolConcurrency").value),
 maxRounds:()=>uiCapabilities().toolMode?Number($("toolMaxRounds").value):6,
 chainTimeoutMs:()=>uiCapabilities().toolMode?Number($("toolChainTimeout").value)*1000:0,
 timeoutMs:()=>Number($("toolExecutionTimeout").value)*1000,
 continuation:()=>serverMcpTools.length?"automatic":sessionCapabilities?.function_call_output_continuation||"client_response_create",
 serverOwned:isServerMcpName,
 nativeProtocol:()=>nativeCascade()||nativeAura(),
 execute:(name,args,signal)=>registry.run(name,args,signal)
});
async function loadToolCatalog(){
 toolCatalog=[];serverMcpTools=[];renderToolCatalog();
 await registry.close();
 if(!toolsEnabled()){$("toolStatus").textContent="工具已关闭";return {tools:[],errors:[]};}
 $("toolStatus").textContent="正在检查工具配置…";
 try{
   let functions=[];
   if($("functionEnabled").checked){
     try{functions=JSON.parse($("functionConfig").value||"[]");}catch{throw Error("Function Call JSON 格式错误，请检查双引号及多余逗号");}
     if(!Array.isArray(functions))throw Error("Function Call JSON 必须为数组");
   }
   const mcp=uiCapabilities().serverMcp&&$("mcpEnabled").checked?serverMcpDeclarations($("mcpConfig").value):[];
   const data=await registry.configure(functions,{},manualTool,AbortSignal.timeout(25000));
   if(data.errors.length)throw Error(data.errors.join("；"));
   if(mcp.some(t=>data.tools.some(f=>f.name.startsWith(t.server_label+"__"))))throw Error("Function 名称不能使用已注册 MCP 服务前缀");
   toolCatalog=data.tools;serverMcpTools=mcp;renderToolCatalog();
   $("toolStatus").textContent="已检查 "+toolCatalog.length+" 个 Function，"+serverMcpTools.length+" 个 MCP 服务；连接后由服务端发现 MCP 工具";
   return data;
 }catch(e){await registry.close();toolCatalog=[];serverMcpTools=[];renderToolCatalog();$("toolStatus").textContent="配置失败："+e.message;throw e;}
}
function syncToolControls(){
 const f=$("functionEnabled"),m=$("mcpEnabled");if(!f||!m)return;
 const active=Boolean(ws)||$("connect").disabled;
 f.disabled=active;m.disabled=active||!uiCapabilities().serverMcp;
 $("functionConfig").disabled=active||!f.checked;
 $("mcpConfig").disabled=active||!m.checked||!uiCapabilities().serverMcp;
 for(const id of ["toolTimeout","toolDiscover","toolConcurrency","toolExecutionTimeout","toolMaxRounds","toolChainTimeout"])$(id).disabled=active||!toolsEnabled();
}
$("functionEnabled").checked=(preference("functionEnabled")??preference("toolEnabled"))!=="false";
$("mcpEnabled").checked=preference("mcpEnabled")==="true";
$("toolTimeout").value=preference("toolTimeout")||"";
for(const id of ["toolConcurrency","toolExecutionTimeout","toolMaxRounds","toolChainTimeout"]){const e=$(id),v=preference(id);if([...e.options].some(o=>o.value===v))e.value=v;e.onchange=()=>preference(id,e.value);}
$("toolTimeout").onchange=()=>{const input=$("toolTimeout");if(!input.validity.badInput&&(!input.value||input.valueAsNumber>0))preference("toolTimeout",input.value);};
for(const id of ["functionEnabled","mcpEnabled"])$(id).onchange=()=>{preference(id,String($(id).checked));toolCatalog=[];serverMcpTools=[];renderToolCatalog();$("toolStatus").textContent="等待检查配置";syncToolControls();};
$("functionConfig").value=JSON.stringify([{type:"function",name:"current_datetime",description:"获取客户端当前真实日期、时间、星期和时区；用户询问现在几点、今天日期或星期时必须调用。",parameters:{type:"object",properties:{timezone:{type:"string",description:"可选 IANA 时区，如 Asia/Shanghai；省略使用客户端系统时区"}},additionalProperties:false},execution:{type:"local",handler:"current_datetime"}}],null,2);
$("mcpConfig").value=JSON.stringify({mcpServers:uiCapabilities().serverMcp?{juhe:{
 name:"聚合数据",enabled:true,endpoint:"https://mcp.juhe.cn/mcp?token=YOUR_TOKEN",
 transport:"streamable-http",requestTimeoutMs:3000,
 allowedTools:[],disabledTools:[]
}}:{}},null,2);
$("toolDiscover").onclick=()=>{void loadToolCatalog().catch(()=>{});};
$("manualSubmit").onclick=()=>manualPending?.finish(null,$("manualResult").value);
$("manualReject").onclick=()=>manualPending?.finish(Error("User rejected tool call"));
syncToolControls();

const toolCards=new Map();
function updateTurnCount(){const el=$("turnCount");if(el)el.textContent=$("conversation").querySelectorAll(".chat-turn:not([hidden])").length+" 轮";}
function renderToolCatalog(){
 const list=$("toolList");if(!list)return;list.replaceChildren();
 const mcpCount=toolCatalog.filter(t=>registry.routes.get(t.name)?.source==="mcp").length;
 $("toolMetric").textContent=String(toolCatalog.length);
 $("toolMetricDetail").textContent=toolCatalog.length?"Function "+(toolCatalog.length-mcpCount)+" · MCP "+mcpCount:"";
 for(const t of toolCatalog){const row=chatNode("div","registered-tool");const info=chatNode("div","registered-info");info.append(chatNode("strong","",t.name),chatNode("small","",t.description||""));const source=registry.routes.get(t.name)?.source==="mcp"?"MCP":"Function";row.append(chatNode("span","tool-symbol","◇"),info,chatNode("span","tool-kind",source));list.append(row);}
 for(const t of serverMcpTools){const row=chatNode("div","registered-tool");const info=chatNode("div","registered-info");info.append(chatNode("strong","",t.server_label),chatNode("small","",ready?"服务端 MCP 已连接":"连接时发现工具"));row.append(chatNode("span","tool-symbol","◇"),info,chatNode("span","tool-kind","Server MCP"));list.append(row);}
 if(!toolCatalog.length&&!serverMcpTools.length)list.append(chatNode("div","subtle","暂无已注册工具"));
}
function formatToolValue(v){if(typeof v==="string"){try{return JSON.stringify(JSON.parse(v),null,2);}catch{return v;}}return JSON.stringify(v??{},null,2);}
function renderToolEvent(e){
 if(e.type==="tool.start"){
   const turn=chatResponses.get(e.response_id)||chatActive;if(!turn)return;
   const card=chatNode("details","tool-call");card.open=true;
   const summary=chatNode("summary","tool-call-head");
   const title=chatNode("span","tool-call-title");title.append(chatNode("span","tool-symbol","◇"),chatNode("strong","",e.name));
   const status=chatNode("span","tool-state",e.queued?"排队中":"调用中");status.dataset.status="running";
   const duration=chatNode("span","tool-duration","—");summary.append(title,status,duration);
   const content=chatNode("div","tool-call-content");
   const args=chatNode("div","tool-data");args.append(chatNode("span","eyebrow","调用参数"),chatNode("pre","",formatToolValue(e.arguments)));
   const result=chatNode("div","tool-data");const output=chatNode("pre","",activeToolTimeout===null?"等待工具结果…":`等待工具结果 · 服务端超时 ${activeToolTimeout} 秒`);result.append(chatNode("span","eyebrow","执行结果"),output);content.append(args,result);card.append(summary,content);
   turn.group.hidden=false;turn.group.insertBefore(card,turn.answer);turn.tools.push(card);
   toolCards.set(e.call_id,{card,status,duration,output});updateTurnCount();chatScroll();
 }else if(e.type==="tool.running"){const v=toolCards.get(e.call_id);if(v)v.status.textContent="调用中";
 }else if(["tool.finish","tool.cancel","tool.timeout"].includes(e.type)){
   const v=toolCards.get(e.call_id);if(!v)return;
   const state=e.type==="tool.timeout"?"timed_out":e.type==="tool.cancel"?"cancelled":e.ok===false?"failed":"completed";
   v.status.dataset.status=state;v.status.textContent={timed_out:"超时",cancelled:"已取消",failed:"失败",completed:"已完成"}[state];
   v.duration.textContent=Number.isFinite(e.elapsed_ms)?e.elapsed_ms+" ms":"—";
   if(state==="timed_out"){
     v.output.textContent=e.output?formatToolValue(e.output):"服务端等待工具结果超时。";
     v.card.open=true;
   }else{
     v.output.textContent=state==="cancelled"?"客户端已取消等待，外部操作可能已经执行。":formatToolValue(e.output);
   }
   // Keep long result payloads collapsed; users can inspect them on demand.
   if(state==="completed")v.card.open=false;chatScroll();
 }
}
$("exportChat").onclick=()=>{
 const text=[...$("conversation").querySelectorAll(".chat-turn:not([hidden]),.chat-notice")].map(n=>n.innerText).join("\n\n");
 const url=URL.createObjectURL(new Blob([text],{type:"text/plain;charset=utf-8"}));const link=document.createElement("a");link.href=url;link.download="omni-conversation.txt";link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 chatMenu.open=false;chatMenuTrigger.focus();
};
renderToolCatalog();
function textBlockReason(){
 if(native()&&!nativeCascade())return "原生 MiniCPM 会话不支持独立文字轮次";
 if(uiCapabilities().typedInput&&sessionCapabilities?.supports_text_only_turn===false)return "当前服务端不支持文字轮次";
 if(!ready||!sessionConfigured||ws?.readyState!==WebSocket.OPEN)return "连接后可发送";
 if(textPending||responsePending||playbackBusy()||visionAwait||toolLoop.busy)return "等待当前轮次结束";
 if(voicePending||(!(cascade()||nativeCascade())&&performance.now()-lastVoiceAt<800))return "等待语音结束";
 return "";
}
function syncTextControls(){
 const button=$("textSend"),status=$("textStatus");if(!button||!status)return;
 const hasDraft=Boolean($("textInput").value.trim()),reason=textBlockReason();button.disabled=Boolean(reason)||!hasDraft;
 status.hidden=!hasDraft||!reason;
 if(status.textContent!==reason)status.textContent=reason;
}
function finishText(){if(!textPending)return;clearTimeout(textPending.timer);textPending=null;syncTextControls();}
function failText(message){if(!textPending)return;responsePending=false;const turn=textPending.turn;turn.finished=true;turn.note.hidden=false;turn.note.textContent=message;finishText();}
function sendText(){
 const input=$("textInput"),raw=input.value.trim();if(!raw||raw.length>4000||textBlockReason())return;
 const mode=$("textMode").value;
 const id="item_"+crypto.randomUUID().replaceAll("-",""),eventId="text_"+crypto.randomUUID(),createId="create_"+crypto.randomUUID();
 const turn=chatNewTurn({item_id:id});turn.typed=true;turn.hasAsr=true;turn.asr=raw;
 turn.userText.textContent=raw;turn.userText.classList.remove("chat-placeholder");
 turn.userText.parentElement.querySelector(".chat-author").textContent=mode==="event"?"业务事件 · 调试":"你 · 文本";
 const text=mode==="event"?"【业务事件（客户端调试输入）】\n"+raw:raw;
 textPending={turn,eventId,createId,response:null,timer:setTimeout(()=>failText("文字请求未收到响应，请检查服务端补丁或重新连接"),30000)};
 responsePending=true;setPhase("thinking");
 turn.latency.startedAt=performance.now();
 if(cascade()){turn.latency.firstText.closest(".chat-turn-latency").title="从文字发送到首文本或首音频；不含语音识别。";renderTurnLatency(turn);}
 if(!send({type:"conversation.item.create",event_id:eventId,item:{id,type:"message",role:"user",content:[{type:"input_text",text}]}})||!send({type:"response.create",event_id:createId})){responsePending=false;failText("发送失败");return;}
 input.value="";syncTextControls();
}
$("textComposer").onsubmit=e=>{e.preventDefault();sendText();};
$("textInput").oninput=syncTextControls;
$("textInput").onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();sendText();}};
setInterval(syncTextControls,200);
syncTextControls();

const pages={
 chat:["实时对话","语音 · 视觉 · 文本 · 工具调用"],
 settings:["设置",""],
 logs:["开发者日志","Realtime 协议事件 · 调试与诊断"],
};
const settingsPanes=[...document.querySelectorAll("[data-settings-pane]")];

function syncBackendControls(){
 const caps=uiCapabilities();
 const active=Boolean(ws)||$("connect").disabled;
 $("nativeTtsApplyRow").hidden=!caps.turnBased;
 $("nativeTtsApply").disabled=!caps.turnBased||!ready||!sessionConfigured||Boolean(pendingTtsUpdate)||ws?.readyState!==WebSocket.OPEN;
 for(const button of document.querySelectorAll("[data-reset-settings]"))button.disabled=active;
 const onlyAudio=Array.from($("outputMode").options).find(o=>o.value==="audio-only");if(onlyAudio){onlyAudio.disabled=!caps.outputSelection;if(!caps.outputSelection&&$("outputMode").value==="audio-only")$("outputMode").value="audio";}
 $("backendSelect").disabled=active||Boolean(deployment);$("nativeLanguage").disabled=active;$("nativePrompt").disabled=active;$("cascadePrompt").disabled=active;$("nativeVoiceFile").disabled=active;$("nativeVoiceReset").disabled=active;
 for(const el of document.querySelectorAll("[data-aura-only]"))el.hidden=native()&&!(nativeCascade()&&(el.dataset.settingsLink==="tools"||el.dataset.settingsPane==="tools"||el.closest('[data-settings-pane="tools"]')||el.hasAttribute("data-native-cascade-compatible")));
 for(const el of document.querySelectorAll("[data-native-only]"))el.hidden=!native()&&!nativeAura();
 for(const el of document.querySelectorAll("[data-cascade-only]"))el.hidden=!cascade()&&!(nativeCascade()&&el.hasAttribute("data-native-cascade-compatible"));
 for(const el of document.querySelectorAll("[data-native-cascade-only]"))el.hidden=!nativeCascade();
 for(const el of document.querySelectorAll("[data-shared-mcp]"))el.hidden=!caps.serverMcp;
 for(const el of document.querySelectorAll("[data-shared-input]"))el.hidden=!(cascade()||caps.typedInput);
 for(const el of document.querySelectorAll("[data-shared-playback]"))el.hidden=!caps.bufferedPlayback;
 for(const el of document.querySelectorAll("[data-shared-asr]"))el.hidden=!caps.sharedAsr;
 for(const el of document.querySelectorAll("[data-shared-sampling]"))el.hidden=!caps.sampling;
 for(const el of document.querySelectorAll("[data-shared-history]"))el.hidden=!caps.historyLimit;
 for(const el of document.querySelectorAll("[data-extra-sampling]"))el.hidden=!caps.extraSampling;
 for(const el of document.querySelectorAll("[data-native-local-llm]"))el.hidden=!caps.localSampling;
 $("auraSamplingHelp").hidden=!caps.fusedJudge;
 $("nativeJudgeInfo").hidden=!caps.turnBased;
 $("nativeJudgeInfo").textContent=caps.fusedJudge?"响应判定：AURA 模型内置 Silent / Respond，无独立 Judge Stage。":"响应判定：独立 Response Judge，模型由服务端 Pipeline 配置。";
 $("nativeApiSamplingHelp").hidden=!nativeApiLlm();
 const serverVad=$("nativeTurnDetection").value==="server_vad";
 $("nativeSemanticRow").hidden=serverVad;
 $("nativeSmartTurnRows").hidden=serverVad||$("nativeEagerness").value!=="custom";
 $("nativeServerVadRows").hidden=!serverVad;
 for(const id of ["nativeOverlap","nativeEagerness","nativeTurnDetection","nativeVadThreshold","nativeVadPrefix","nativeVadSilence","nativeVadMinSpeech","nativeSmartCandidate","nativeSmartMax","nativeSmartThreshold",...Object.keys(nativeSamplingDefaults)])$(id).disabled=active;
 if(nativeAura()){for(const [id,value] of [["nativePresencePenalty","0"],["nativeRepetitionPenalty","1"]]){$(id).value=value;$(id).disabled=true;}}
 for(const el of document.querySelectorAll("[data-tool-mode]"))el.hidden=!caps.toolMode;
 $("toolModeHelp").textContent=uiCapabilities().turnBased?"ReAct：根据工具结果逐步决策；FC：直接按模型工具调用执行。两者均支持多轮与并发，使用原生 function_call 事件，不向 TTS 发送控制文本。":"Pipecat ReAct：Action / Observation；FC：原生工具调用。两者均支持多轮与并发。";
 for(const el of document.querySelectorAll("[data-cascade-unsupported]"))el.hidden=cascade()||native();
 $("legacyTurnSettings").hidden=cascade()||native()||nativeAura();
 $("legacyAsrSettings").hidden=cascade()||native()||caps.sharedAsr;
 $("legacyGenerationSettings").hidden=cascade()||native()||caps.sampling;
 $("legacyContextSettings").hidden=cascade()||native()||caps.sharedPrompt;
 $("nativeTurnSettings").hidden=!caps.turnBased;
 $("nativeOverlapRow").hidden=!caps.overlapSelection;
 $("nativeOverlapHelp").hidden=!caps.overlapSelection;
 for(const id of ["cascadeLlm","cascadeLlmBaseUrl","cascadeLlmApiKey","cascadeSmart","cascadeJudge","cascadeInterruption","cascadeInputMode"])$(id).disabled=active;
 syncCascadeSampling(active);
 for(const id of ["cascadeToolMode","cascadeContextBudget","cascadeHistoryTurns","cascadeOutputReserve","judgeModel","judgeUrl","judgeKey","judgeTemp","judgeTopP","judgeTokens","judgeTimeout","judgeContext","judgePolicy","judgeThinking","judgePrompt"])$(id).disabled=active;
 // Native incremental Qwen3-TTS currently supports explicit Chinese/English.
 for(const option of $("language").options)option.disabled=cascade()&&!["Chinese","English"].includes(option.value);
 if(cascade()&&$("language").selectedOptions[0]?.disabled)$("language").value="Chinese";
 $("camera").hidden=cascade()||nativeCascade();
 for(const el of document.querySelectorAll("[data-minicpm-only]"))el.hidden=backendKey!=="minicpm";
 for(const el of document.querySelectorAll(".model-tag,.chat-model"))el.textContent=backend().label;
 $("textInput").disabled=native()&&!nativeCascade();$("textMode").disabled=native()&&!nativeCascade();
 $("textInput").placeholder=native()&&!nativeCascade()?"MiniCPM 原生会话仅支持音频/视频输入":"输入消息，Enter 发送，Shift+Enter 换行";
 $("nativeCapabilities").hidden=!native()&&!nativeAura();
 $("nativeCapabilities").textContent=nativeAura()?"AURA 2 原生融合判定级联 · 摄像头可选 · 文本/语音输入输出 · FC/ReAct/服务端 MCP（待验证）":nativeCascade()?"实验性原生 Cascade · 官方 Smart Turn · Judge 按部署配置 · FC/ReAct（原生工具协议）":sessionCapabilities?`原生轮次：${sessionCapabilities.supports_model_native_turn_policy?"支持":"不支持"} · 音频周期 ${sessionCapabilities.chunk_period_ms??"?"} ms · 工具 ${sessionCapabilities.max_tools??0}`:"连接后读取服务端能力；默认原生聆听/回复，连续音频输入。";
}
function showPage(){
 const [route,section]=location.hash.slice(1).split("/");
 const page=Object.hasOwn(pages,route)?route:"chat";
 if(page!=="chat")chatMenu.open=false;
 for(const el of document.querySelectorAll("[data-page]"))el.hidden=el.dataset.page!==page;
 for(const link of document.querySelectorAll("[data-page-link]")){
   if(link.dataset.pageLink===page)link.setAttribute("aria-current","page");
   else link.removeAttribute("aria-current");
 }
 $("pageTitle").textContent=pages[page][0];
 $("pageSubtitle").textContent=pages[page][1];
 if(page==="settings"){
   const requested=({model:"llm",judge:"llm",vision:"pipeline"})[section]||section;
   const available=({pipeline:true,voice:true,asr:true,llm:true,tts:true,tools:true});
   const pane=available[requested]&&settingsPanes.some(el=>el.dataset.settingsPane===requested)?requested:"pipeline";
   for(const el of settingsPanes)el.hidden=el.dataset.settingsPane!==pane;
   for(const link of document.querySelectorAll("[data-settings-link]")){
     if(link.dataset.settingsLink===pane)link.setAttribute("aria-current","page");
     else link.removeAttribute("aria-current");
   }
 }
 if(page==="chat")requestAnimationFrame(chatScroll);
 if(page==="logs")renderEvents();
 window.scrollTo(0,0);
}
if(deployment){const select=$("backendSelect");select.replaceChildren(new Option(backends[backendKey].label,backendKey));}
$("backendSelect").value=backendKey;
$("cascadeInputMode").value=preference("cascadeInputMode")==="text"?"text":"both";
$("cascadeInputMode").onchange=()=>{preference("cascadeInputMode",$("cascadeInputMode").value);syncCamera();syncTextControls();};
$("cascadeLlm").value=preference("cascadeLlm")||"";
$("cascadeLlmBaseUrl").value=preference("cascadeLlmBaseUrl")||"";
$("cascadeLlmBaseUrl").onchange=()=>{preference("cascadeLlmBaseUrl",$("cascadeLlmBaseUrl").value);syncCascadeSampling(Boolean(ws));};
initCascadeSampling();
for(const id of ["cascadeToolMode","cascadeContextBudget","cascadeHistoryTurns","cascadeOutputReserve"]){const e=$(id),v=preference(id);if(v!==null)e.value=v;e.onchange=()=>preference(id,e.value);}
for(const id of ["judgeModel","judgeUrl","judgeTemp","judgeTopP","judgeTokens","judgeTimeout","judgeContext","judgePolicy","judgeThinking","judgePrompt"]){const e=$(id),v=preference(id);if(v!==null)e.value=v;e.onchange=()=>preference(id,e.value);}
$("cascadeLlmApiKey").value="";
$("cascadePrompt").value=preference("cascadePrompt")||DEFAULT_CASCADE_PROMPT;
$("cascadePrompt").onchange=()=>preference("cascadePrompt",$("cascadePrompt").value);
$("cascadeSmart").checked=preference("cascadeSmart")!=="false";
$("cascadeJudge").checked=preference("cascadeJudge")!=="false";
$("cascadeInterruption").value=["instant","semantic","disabled"].includes(preference("cascadeInterruption"))?preference("cascadeInterruption"):"semantic";
for(const id of ["cascadeLlm","cascadeSmart","cascadeJudge","cascadeInterruption"])$(id).onchange=()=>preference(id,$(id).type==="checkbox"?String($(id).checked):$(id).value);
for(const id of ["nativeOverlap","nativeEagerness","nativeTurnDetection","nativeVadThreshold","nativeVadPrefix","nativeVadSilence","nativeVadMinSpeech","nativeSmartCandidate","nativeSmartMax","nativeSmartThreshold"]){
 const el=$(id),saved=preference(id);
 if(saved!==null){
   if(el.tagName==="SELECT"){if([...el.options].some(o=>o.value===saved))el.value=saved;}
   else {const initial=el.value;el.value=saved;if(!el.validity.valid)el.value=initial;}
 }
 el.onchange=()=>{if(el.validity.valid)preference(id,el.value);syncControls();};
}
$("nativeLanguage").value=["auto","zh","en"].includes(preference("nativeLanguage"))?preference("nativeLanguage"):"auto";
$("nativePrompt").value=savedNativePrompt();
$("nativeLanguage").onchange=()=>preference("nativeLanguage",$("nativeLanguage").value);
$("nativePrompt").onchange=()=>preference(nativePromptKey(),$("nativePrompt").value);
for(const id of Object.keys(nativeSamplingDefaults)){const e=$(id);e.value=savedSampling(id);e.onchange=()=>preference(samplingKey(id),e.value);}
$("nativeVoiceFile").onchange=async()=>{
 const generation=++nativeVoiceLoad,file=$("nativeVoiceFile").files[0];
 nativeRefAudio=null;$("nativeVoicePreview").removeAttribute("src");
 if(!file){$("nativeVoiceStatus").textContent="模型默认音色";return;}
 try{
   if(file.size>5*1024*1024)throw Error("参考音频不能超过 5 MiB");
   const buffer=await file.arrayBuffer(),v=new DataView(buffer);
   if(buffer.byteLength<44||v.getUint32(0)!==0x52494646||v.getUint32(8)!==0x57415645)throw Error("请选择有效 WAV 文件");
   const data="data:audio/wav;base64,"+base64(new Uint8Array(buffer));
   if(generation!==nativeVoiceLoad)return;
   nativeRefAudio=data;$("nativeVoicePreview").src=data;$("nativeVoiceStatus").textContent=file.name+" · 自定义音色";
 }catch(err){if(generation!==nativeVoiceLoad)return;$("nativeVoiceFile").value="";$("nativeVoiceStatus").textContent=err.message;}
};
$("nativeVoiceReset").onclick=()=>{++nativeVoiceLoad;nativeRefAudio=null;$("nativeVoiceFile").value="";$("nativeVoicePreview").removeAttribute("src");$("nativeVoiceStatus").textContent="模型默认音色";};
$("backendSelect").onchange=()=>{if(ws||$("connect").disabled){$("backendSelect").value=backendKey;return;}backendKey=$("backendSelect").value;$("nativePrompt").value=savedNativePrompt();preference("backend",backendKey);syncCamera();syncControls();showPage();};
for(const id of ["playbackInitial","playbackRebuffer","playbackMaxWait","playbackAdaptive"]){const e=$(id),v=preference(id);if(e.type==="checkbox"){if(v!==null)e.checked=v==="true";}else if([...e.options].some(o=>o.value===v))e.value=v;e.onchange=()=>preference(id,e.type==="checkbox"?String(e.checked):e.value);}
for(const id of ["functionConfig","mcpConfig"])settingsDefaults.set(id,$(id).value);
settingsDefaults.set("functionEnabled",true);
settingsDefaults.set("mcpEnabled",false);
settingsDefaults.set("visionInterval","2000");
settingsDefaults.set("visionCooldown","3000");
settingsDefaults.set("cascadePrompt",DEFAULT_CASCADE_PROMPT);
for(const id of Object.keys(nativeSamplingDefaults))settingsDefaults.set(id,samplingDefault(id));
function resetSettingsPane(pane){
 if(ws||$("connect").disabled)return;
 if(!confirm("恢复本页默认参数？"))return;
 const controls=[...pane.querySelectorAll("input[id],select[id],textarea[id]")].filter(e=>e.type!=="file"&&e.type!=="password"&&!(e.id==="backendSelect"&&deployment));
 for(const e of controls){
   if(!settingsDefaults.has(e.id))continue;
   const v=e.id==="nativePrompt"?nativePromptDefault():Object.hasOwn(nativeSamplingDefaults,e.id)?samplingDefault(e.id):settingsDefaults.get(e.id);
   if(e.type==="checkbox")e.checked=v;else e.value=v;
   preference(e.id==="nativePrompt"?nativePromptKey():Object.hasOwn(nativeSamplingDefaults,e.id)?samplingKey(e.id):e.id,String(v));
 }
 for(const e of controls){
   if(e.id==="ttsStyle")continue;
   e.dispatchEvent(new Event("input",{bubbles:true}));
   e.dispatchEvent(new Event("change",{bubbles:true}));
 }
 if(pane.dataset.settingsPane==="tts")$("nativeVoiceReset").click();
 if(pane.dataset.settingsPane==="tools"){toolCatalog=[];serverMcpTools=[];renderToolCatalog();$("toolStatus").textContent="等待注册";}
 syncControls();
 pane.querySelector("[data-reset-status]").textContent="已恢复默认参数，重新连接后生效。";
}
for(const pane of settingsPanes){
 const button=pane.querySelector("[data-reset-settings]");
 if(button)button.onclick=()=>resetSettingsPane(pane);
}
window.addEventListener("hashchange",showPage);
showPage();syncControls();
