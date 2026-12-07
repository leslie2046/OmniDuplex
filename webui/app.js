import { requiresVideoInput, videoFields } from "./audio-input.js";
import { buildSessionPrompt } from "./session-prompt.js";
import { ResponseAudioQueue } from "./response-audio-queue.js";
import {visionEligible} from "./vision-gate.js";
import {ToolLoop} from "./tool-loop.js?v=console2";
import {ClientRegistry} from "./client-tools.js?v=sse1";
const $=id=>document.getElementById(id);
let ws,ctx,mic,cam,node,ready=false,endMs=0,spoken=false,quiet=0,turnMs=0,commitAt=0,ttft=false,ttfa=false,nextPlay=0,lastFrame=0,events=[],sources=new Set(),responseId=null,playback=new Map();
const model="aurateam/AURA_2";
let pending=[],pendingSpeech=false,preRoll=[],speechMs=0;
let smartTurn=true;
let videoRequired=false, cameraOpening=false, cameraGeneration=0;
let sessionConfigured=false,voicePending=false,visionAwait=null,visionBuffered=false;
let lastVoiceAt=0,lastVisionCommitAt=0,lastPlaybackAt=-Infinity;
let visionStats={ticks:0,silent:0,respond:0,cancelled:0,errors:0};
const visionResponses=new Map();
function visionStatus(text){const el=$("visionStatus");if(el&&el.textContent!==text)el.textContent=text;}
function renderVisionStats(){const el=$("visionStats");if(el)el.textContent=`提交 ${visionStats.ticks} · 静默 ${visionStats.silent} · 回复 ${visionStats.respond} · 取消/异常 ${visionStats.cancelled+visionStats.errors}`;}
function resetVision(){sessionConfigured=false;videoRequired=false;voicePending=false;visionAwait=null;visionBuffered=false;lastVoiceAt=lastVisionCommitAt=performance.now();lastPlaybackAt=-Infinity;visionResponses.clear();visionStats={ticks:0,silent:0,respond:0,cancelled:0,errors:0};renderVisionStats();}
function visionEnabled(){return $("visionEnabled")?.checked===true;}
function syncVisionControls(){
 const enabled=visionEnabled();
 const toggle=$("visionEnabled");if(!toggle)return;
 toggle.disabled=Boolean(ws);
 $("visionInterval").disabled=!enabled;
 $("visionCooldown").disabled=!enabled;
 $("visionMode").disabled=!enabled||Boolean(ws);
 if(!enabled)visionStatus("已关闭");
 else if(!smartTurn)visionStatus("请切换到 Smart Turn");
 else if(!cameraReady())visionStatus(cam||cameraOpening?"正在等待画面":"等待开启摄像头");
 else if(!ready||!sessionConfigured)visionStatus("等待连接");
}
let textPending=null;
function visionTick(now){
 if(textPending){visionStatus("文字轮次进行中");return;}
 if(toolLoop.busy){visionStatus("工具调用中");return;}
 if(!visionEnabled()||!smartTurn||!ready||!sessionConfigured||!cameraReady()){syncVisionControls();return;}
 if(responsePending||sources.size){if(sources.size)lastPlaybackAt=now;visionStatus("语音交互优先");return;}
 if(visionAwait){visionStatus(now-visionAwait.at>30000?"视觉请求尚未结束，请查看日志或重新连接":"正在分析画面");return;}
 if(voicePending||now-lastVoiceAt<800){visionStatus("等待语音轮次结束");return;}
 const intervalMs=Number($("visionInterval").value),cooldownMs=Number($("visionCooldown").value);
 if(!visionEligible({enabled:true,configured:sessionConfigured,ready,camera:true,smartTurn,voicePending,busy:responsePending||sources.size>0,inFlight:Boolean(visionAwait),quietMs:now-lastVoiceAt,sinceCommitMs:now-lastVisionCommitAt,intervalMs,sincePlaybackMs:now-lastPlaybackAt,cooldownMs,bufferedFrame:visionBuffered})){visionStatus("持续观察 · 等待下一次视觉轮次");return;}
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
 return buildSessionPrompt({
   instructions:$("prompt").value,
   lengthPreference:generationLengthPrompt($("thinkerLength").value),
   toolsEnabled:toolCatalog.length>0,
   visionMode:visionEnabled()&&smartTurn?$("visionMode").value:null,
 });
}

let responsePending=false, sessionGeneration=0;
let interruptionMode="semantic", duckedResponse=null;
const retired=new Set(), outputGains=new Map();
const responseAudio=new ResponseAudioQueue(playAudio);

function eventId(e){return e.response_id||e.response?.id||null;}
function duckPlayback(id=null){
 if(duckedResponse) {
   const gain=outputGains.get(duckedResponse);
   if(gain)gain.gain.setTargetAtTime(1,ctx.currentTime,.015);
 }
 duckedResponse=id;
 if(id){
   const gain=outputGains.get(id);
   if(gain)gain.gain.setTargetAtTime(.3,ctx.currentTime,.015);
 }
}
function startSoftInterruption(){
 if(!["semantic","duration"].includes(interruptionMode))return;
 duckPlayback(sources.values().next().value?.id||responseAudio.first||null);
}
function interruptPlayback(reason, id=null){
 const ids=id?new Set([id]):new Set([...outputGains.keys(),...responseAudio.responses.keys()]);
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
 const includeVideo=cameraReady();
 send({
   type:"input_audio_buffer.append",
   audio:base64(new Uint8Array(pcm.buffer)),
   format:"pcm16",
   sample_rate_hz:16000,
   duration_ms:duration,
   audio_end_ms:endMs,
   ...(smartTurn?{}:{is_speech:pendingSpeech}),
   ...videoFields(includeVideo, captureFrame),
 });
 if(smartTurn&&includeVideo)visionBuffered=true;
 pending=[];
 pendingSpeech=false;
}
function log(direction,event){const copy={...event};for(const k of ["audio","video_frames"])if(copy[k])copy[k]="[media omitted]";if(/audio\.delta$/.test(copy.type||""))copy.delta="[audio omitted]";const item={time:new Date().toISOString(),direction,...copy};events.push(item);if(events.length>5000)events.shift();if(!$("logsPage").hidden)scheduleLogRender();}
function send(event,record=true){if(ws?.readyState!==WebSocket.OPEN)return false;ws.send(JSON.stringify(event));if(record)log("out",event);return true;}
let chatTurns=[], chatResponses=new Map(), chatInputs=new Map(), chatActive=null;
function chatScroll(){const el=$("conversation");el.scrollTop=el.scrollHeight;}
function chatNode(tag,cls,text){const el=document.createElement(tag);el.className=cls;if(text!==undefined)el.textContent=text;return el;}
function chatInputId(e){return e?.item_id||e?.input_item_id||e?.item?.id||null;}
function chatNewTurn(e={},visual=false){
 const id=chatInputId(e);
 if(id&&chatInputs.has(id))return chatInputs.get(id);
 if(chatActive&&!chatActive.response&&!chatActive.finished)chatActive.finished=true;
 const group=chatNode("div","chat-turn");
 const user=chatNode("div","chat-message user-message");
 const userBody=chatNode("div","chat-bubble user-bubble");
 userBody.append(chatNode("div","chat-author",visual?"视觉触发":"你 · ASR"));
 const userText=chatNode("div","chat-text chat-placeholder",visual?"摄像头画面":"正在识别…");userBody.append(userText);user.append(userBody);
 const answer=chatNode("div","chat-message assistant-message");answer.hidden=true;
 const avatar=chatNode("span","chat-avatar","A");
 const body=chatNode("div","chat-bubble assistant-bubble");
 body.append(chatNode("div","chat-author","AURA"));
 const assistantText=chatNode("div","chat-text","");const state=chatNode("div","chat-state","");body.append(assistantText,state);answer.append(avatar,body);
 const note=chatNode("div","chat-note","");note.hidden=true;
 group.append(user,answer,note);$("conversation").append(group);
 if(visual)group.hidden=true;
 const turn={group,userText,answer,assistantText,state,note,id,response:null,asr:"",hasAsr:visual,visual,finished:false,channel:null,tools:[]};chatTurns.push(turn);updateTurnCount();if(id)chatInputs.set(id,turn);chatActive=turn;chatScroll();return turn;
}
function chatBindResponse(e){
 const id=eventId(e);if(!id)return;
 if(chatResponses.has(id))return;
 const v=visionAwait?.phase==="committed"?visionAwait:null;
 const follow=toolLoop.takeFollowup();
 const typed=textPending&&!textPending.response?textPending:null;
 const turn=follow||typed?.turn||v?.turn||chatTurns.find(t=>!t.response&&!t.finished)||chatNewTurn();
 if(v){v.phase="response";v.responseId=id;visionResponses.set(id,v);}
 turn.response=id;chatResponses.set(id,turn);if((typed&&!follow)||(follow&&textPending?.turn===follow)){textPending.response=id;const typed=textPending;clearTimeout(typed.timer);typed.timer=setTimeout(()=>failText("文字回复超时，请重新连接"),120000);}
}
function chatASR(e){
 const id=chatInputId(e);let turn=(id&&chatInputs.get(id))||(eventId(e)&&chatResponses.get(eventId(e)));
 if(!turn&&textPending)return;
 if(!turn)turn=chatTurns.find(t=>!t.hasAsr&&!t.finished)||chatActive||chatNewTurn(e);
 if(turn.typed)return;
 if(id&&!chatInputs.has(id))chatInputs.set(id,turn);
 const text=e.transcript??e.text??e.delta??"";
 if(typeof text!=="string")return;
 if(turn.visual){if(!text.trim())return;turn.visual=false;turn.group.hidden=false;turn.userText.parentElement.querySelector(".chat-author").textContent="你 · ASR";const v=visionResponses.get(turn.response)||visionAwait;if(v)v.contested=true;}
 if(e.transcript!==undefined||e.text!==undefined||/completed|done|final/.test(e.type||""))turn.asr=text;else turn.asr+=text;
 turn.hasAsr=Boolean(turn.asr)||/completed|done|final/.test(e.type||"");
 turn.userText.textContent=turn.asr||"未识别到有效语音";turn.userText.classList.toggle("chat-placeholder",!turn.asr);chatScroll();
}
function chatDelta(e){
 const turn=chatResponses.get(eventId(e));if(!turn)return;
 const text=e.delta??e.text??"";if(typeof text!=="string"||!text)return;
 const channel=/audio_transcript/.test(e.type)?"audio":"text";
 // Prefer the first transcript channel; avoid duplicate mirrored text.
 if(turn.channel&&turn.channel!==channel)return;turn.channel=channel;
 turn.group.hidden=false;turn.answer.hidden=false;turn.note.hidden=true;turn.assistantText.textContent+=text;turn.state.textContent="";chatScroll();
}
function chatListen(e){
 const turn=chatResponses.get(eventId(e))||chatActive;if(!turn||turn.finished)return;
 turn.finished=true;if(!turn.assistantText.textContent){turn.answer.hidden=true;turn.note.textContent="◌  保持聆听 · 未生成回复";turn.note.hidden=false;}chatScroll();
}
function chatFinish(id,interrupted=false){
 const turn=chatResponses.get(id);if(!turn)return;
 turn.finished=true;
 if(interrupted){if(turn.assistantText.textContent){turn.state.textContent="已打断";}else if(!turn.note.hidden){return;}else{turn.note.textContent="回复已打断";turn.note.hidden=false;}}
 else if(!turn.assistantText.textContent&&turn.note.hidden){turn.note.textContent="未生成文本回复";turn.note.hidden=false;}
 chatScroll();
}
function chatReset(clear=false){chatTurns=[];chatResponses.clear();chatInputs.clear();chatActive=null;if(clear){$("conversation").replaceChildren();toolCards.clear();}updateTurnCount();}
function say(text){const msg=String(text).trim();if(!msg)return;const note=chatNode("div","chat-notice",msg);$("conversation").append(note);chatScroll();}
function base64(bytes){let s="";for(let i=0;i<bytes.length;i+=8192)s+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(s);}
function captureFrame(){
 const canvas=document.createElement("canvas");
 canvas.width=320;
 canvas.height=240;
 canvas.getContext("2d").drawImage($("video"),0,0,canvas.width,canvas.height);
 return canvas.toDataURL("image/jpeg",.7).split(",")[1];
}
function commit(){if(smartTurn||!ready||!canSendAudio()||!turnMs)return;flushAudio();commitAt=performance.now();ttft=ttfa=false;$("ttft").textContent=$("ttfa").textContent="—";send({type:"input_audio_buffer.commit",final:true,response_create:true});spoken=false;quiet=0;turnMs=0;speechMs=0;preRoll=[];setPhase("thinking");chatNewTurn();}
function capture(pcm){
 if(!ready||!sessionConfigured||!canSendAudio())return;
 let sum=0;for(const v of pcm)sum+=(v/32768)**2;
 const rms=Math.sqrt(sum/pcm.length);$("rms").textContent=rms.toFixed(3);updateMeter(rms);
 const speech=rms>=Number($("threshold").value);
 if(ws.bufferedAmount>1024*1024){say("\nNetwork backpressure; disconnecting.\n");disconnect();return;}
 if(smartTurn){
   const now=performance.now();if(rms>=Math.min(.008,Number($("threshold").value)*.6))lastVoiceAt=now;
   if(sources.size)lastPlaybackAt=now;
   pending.push(pcm);pendingSpeech ||= speech;
   // Continuous audio including silence; server Silero + Smart Turn owns commits.
   if(pending.length>=10){flushAudio();visionTick(now);}
   return;
 }
 const auto=$("auto").checked;
 const overlapping=responsePending||sources.size;
 if(auto&&!spoken){
   preRoll.push(pcm);if(preRoll.length>15)preRoll.shift();
   if(!speech){speechMs=0;return;}
   speechMs+=20;
   if(speechMs<80)return;
   if(overlapping)startSoftInterruption();
   spoken=true;quiet=0;
   const onset=preRoll.length-speechMs/20;
   pending.push(...preRoll.slice(0,onset));
   if(pending.length)flushAudio();
   pending.push(...preRoll.slice(onset));
   turnMs+=preRoll.length*20;pendingSpeech=true;preRoll=[];
 }else{
   if(pending.length&&pendingSpeech!==speech)flushAudio();
   pending.push(pcm);turnMs+=20;pendingSpeech ||= speech;
   if(speech){if(!spoken&&overlapping)startSoftInterruption();spoken=true;quiet=0;}
   else if(spoken){quiet+=20;if(interruptionMode==="duration")duckPlayback();}
 }
 if(pending.length>=5)flushAudio();
 if((auto&&spoken&&quiet>=Number($("silence").value))||turnMs>=30000)commit();
}

function releaseOutputGain(id){
 if(responseAudio.has(id)||[...sources].some(source=>source.id===id))return;
 outputGains.get(id)?.disconnect();
 outputGains.delete(id);
 if(duckedResponse===id)duckPlayback();
}

function playAudio(e){
 const id=eventId(e);
 const data=e.delta||e.audio;
 if(typeof data!=="string"||!data||!ctx)return;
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
   gain.gain.value=duckedResponse===id ? .3 : 1;
   gain.connect(ctx.destination);
   outputGains.set(id,gain);
 }
 const source=ctx.createBufferSource();
 source.buffer=buf;
 source.connect(gain);
 const start=Math.max(ctx.currentTime+.02,nextPlay);
 nextPlay=start+buf.duration;
 const meta={source,id,start,duration:buf.duration,item:e.item_id,generation:sessionGeneration};
 sources.add(meta);
 source.onended=()=>{
   sources.delete(meta);
   source.disconnect();
   if(meta.generation!==sessionGeneration||retired.has(id))return;
   if(!sources.size&&ready&&!responsePending)setPhase("listening");
   const ms=(playback.get(id)||0)+buf.duration*1000;
   playback.set(id,ms);
   send({type:"playback.ack",response_id:id,item_id:e.item_id,played_ms:Math.round(ms),committed_ms:Math.round(ms)},false);
   releaseOutputGain(id);
 };
 source.start(start);
}
function receive(e){
 log("in",e);const t=e.type||"";
 if((t==="session.created"||t==="session.updated")&&e.session?.capabilities){
   videoRequired=requiresVideoInput(e.session.capabilities);
   syncCamera();
 }
 if(t==="response.output_item.done"&&e.item?.type==="function_call"&&currentEvent(e)){toolLoop.call(e);return;}
 if(t==="session.updated"){
   const confirmedMode=e.session?.interruption_mode;
   if(["semantic","instant","duration","disabled"].includes(confirmedMode))interruptionMode=confirmedMode;
   sessionConfigured=true;syncVisionControls();syncTextControls();return;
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
 if(t==="session.created"){ready=true;$("status").textContent="Connected";syncControls();setPhase("listening");return;}
 if(smartTurn&&t==="input_audio_buffer.speech_started"){
   voicePending=true;lastVoiceAt=performance.now();
   if(visionAwait?.phase==="sent")visionAwait.contested=true;
   startSoftInterruption();
   if(!sources.size)setPhase("listening");
   return;
 }
 if(t==="input_audio_buffer.speech_stopped"){
   if(interruptionMode==="duration")duckPlayback();
   return;
 }
 if(smartTurn&&t==="input_audio_buffer.committed"){
   const v=visionAwait?.phase==="sent"?visionAwait:null;
   const visual=Boolean(v&&!v.contested&&!voicePending);
   voicePending=false;visionBuffered=false;lastVisionCommitAt=performance.now();
   commitAt=performance.now();ttft=ttfa=false;$("ttft").textContent=$("ttfa").textContent="—";if(!sources.size)setPhase("thinking");
   const turn=chatNewTurn(e,visual);
   if(v){v.phase="committed";v.turn=turn;if(!visual)log("local",{type:"vision.contested",event_id:v.eventId});}
   responsePending=true;return;
 }
 if(t==="response.created"){if(beginResponse(e)){if(!sources.size)setPhase("thinking");chatBindResponse(e);}return;}
 if(/input_audio_transcription|input_audio_transcript|asr\.transcript/.test(t)){chatASR(e);return;}
 if(t==="error"){duckPlayback();if(textPending&&(!textPending.response||e.error?.event_id===textPending.eventId||e.error?.event_id===textPending.createId))failText(e.error?.message||"文字请求失败");if(visionAwait&&(e.error?.event_id===visionAwait.eventId||e.event_id===visionAwait.eventId||e.error?.code==="input_audio_buffer_empty")){visionStats.errors++;visionAwait=null;renderVisionStats();visionStatus("视觉提交失败，请查看协议日志");}say("\nError: "+JSON.stringify(e.error||e)+"\n");if(["invalid_input_modality","semantic_vad_unavailable","server_vad_unavailable","invalid_turn_detection","turn_detection_unsupported"].includes(e.error?.code)||/semantic_vad|turn_detection/i.test(e.error?.message||""))disconnect();return;}
 if(t==="response.listen"||t==="response.model_listen"){
   const decision=e.response?.metadata;
   if(decision?.reason==="silence_or_noise"&&decision.model_listen!==true)return;
   const id=eventId(e),v=visionResponses.get(id);
   if(v)v.silent=true;
   if(decision?.model_listen===true||e.model_listen===true||t==="response.model_listen")duckPlayback();
   if(!id||id===responseId){responsePending=false;if(!sources.size)setPhase("listening");chatListen(e);}
   return;
 }
 if(t==="response.speak"){
   if(!voicePending&&eventId(e)!==duckedResponse)duckPlayback();
   return;
 }
 if(t==="response.done"){finishVision(eventId(e),e.response?.status||"completed");if(textPending?.response===eventId(e)&&!toolLoop.busy)finishText();}
 if(!currentEvent(e))return;
 if(["response.output_text.delta","response.text.delta","response.output_audio_transcript.delta","response.audio_transcript.delta"].includes(t)){const v=visionResponses.get(eventId(e));if(v&&e.delta)v.responded=true;if(!ttft&&commitAt){$("ttft").textContent=Math.round(performance.now()-commitAt)+" ms";ttft=true;}chatDelta(e);}
 if(["response.output_audio.delta","response.audio.delta"].includes(t)){const v=visionResponses.get(eventId(e));if(v)v.responded=true;lastPlaybackAt=performance.now();if(!ttfa&&commitAt){$("ttfa").textContent=Math.round(performance.now()-commitAt)+" ms";ttfa=true;}setPhase("speaking");responseAudio.append(eventId(e),e);}
 if(t==="response.done"){
   const id=eventId(e);
   if(!toolLoop.busy)chatFinish(id);
   responseAudio.finish(id);
   if(e.response?.status==="failed")duckPlayback();
   releaseOutputGain(id);
   if(id===responseId){responsePending=false;if(!sources.size)setPhase(toolLoop.busy?"thinking":"listening");}
 }
}
function stopLocal(ids){
 const now=ctx?.currentTime||0;
 const partial=new Map();
 for(const m of sources){
   if(ids&&!ids.has(m.id))continue;
   const played=Math.max(0,Math.min(m.duration,now-m.start))*1000;
   if(played>0){
     const prev=partial.get(m.id)||{ms:0,item:m.item};
     prev.ms+=played;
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
   send({type:"playback.ack",response_id:id,item_id:p.item,played_ms:Math.round(ms),committed_ms:Math.round(ms)},false);
 }
 for(const [id,gain] of outputGains){
   if(!ids||ids.has(id)){gain.disconnect();outputGains.delete(id);}
 }
 nextPlay=Math.max(now,...[...sources].map(m=>m.start+m.duration));
 if(ready&&!sources.size)setPhase(responsePending?"thinking":"listening");
}
async function disconnect(){if(textPending)failText("连接已断开");toolLoop.cancel();void registry.close();ready=false;sessionConfigured=false;visionAwait=null;visionResponses.clear();voicePending=false;sessionGeneration++;responseAudio.clear();duckPlayback();stopLocal();if(ws?.readyState===WebSocket.OPEN){send({type:"session.close"});ws.close();}else ws?.close();ws=null;mic?.getTracks().forEach(t=>t.stop());mic=null;closeCamera();node?.disconnect();if(ctx&&ctx.state!=="closed")await ctx.close();ctx=null;$("status").textContent="Disconnected";$("connect").disabled=false;setPhase("idle");syncCamera();syncControls();}
async function connect(){
 if(ws||$("connect").disabled)return;
 $("connect").disabled=true;
 chatReset();
 resetVision();
 toolLoop.reset();
 smartTurn=$("turnMode").value!=="legacy";
 try{
   await loadToolCatalog();
   if(!navigator.mediaDevices)throw Error("Use HTTPS or localhost for microphone access.");
   ctx=new AudioContext();
   await ctx.resume();
   mic=await navigator.mediaDevices.getUserMedia({
     audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},
   });
   await ctx.audioWorklet.addModule("pcm-worklet.js");
   node=new AudioWorkletNode(ctx,"pcm-capture");
   node.port.onmessage=e=>capture(e.data);
   const gain=ctx.createGain();
   gain.gain.value=0;
   ctx.createMediaStreamSource(mic).connect(node).connect(gain).connect(ctx.destination);
   endMs=turnMs=quiet=lastFrame=commitAt=speechMs=nextPlay=0;
   spoken=pendingSpeech=responsePending=false;
   pending=[];preRoll=[];
   retired.clear();playback.clear();responseAudio.clear();
   responseId=null;
   interruptionMode=$("interruptionMode").value;
   sessionGeneration++;
   const protocol=location.protocol==="https:"?"wss:":"ws:";
   const socket=new WebSocket(protocol+"//"+location.host+"/v1/realtime?duplex=1&model="+encodeURIComponent(model));
   ws=socket;
   $("status").textContent="Connecting";
   setPhase("connecting");
   syncControls();
   socket.onopen=()=>{
     const instructions=sessionPrompt();
     send({type:"session.update",session:{
       model,
       modalities:["text","audio"],
       ...thinkerSettings(),
       ...(toolCatalog.length?{tools:toolCatalog}:{}),
       input_audio_format:"pcm16",
       output_audio_format:"pcm16",
       sample_rate_hz:16000,
       audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},
       turn_detection:smartTurn?{
         type:"semantic_vad",
         eagerness:$("turnMode").value,
         create_response:true,
         interrupt_response:false,
       }:null,
       instructions,
       extra_body:{
         interruption_mode:interruptionMode,
         interruption_duration_ms:500,
         auto_response:!smartTurn,
         aura_system_prompt:instructions,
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
$("connect").onclick=connect;$("disconnect").onclick=disconnect;$("commit").onclick=commit;$("stop").onclick=()=>{interruptPlayback("manual_stop");send({type:"output_audio_buffer.clear"});};$("camera").onclick=toggleCamera;
for(const event of ["loadeddata","playing","waiting"])$("video").addEventListener(event,syncCamera);
$("export").onclick=()=>{const a=document.createElement("a");const url=URL.createObjectURL(new Blob([events.map(e=>JSON.stringify(e)).join("\n")],{type:"application/x-ndjson"}));a.href=url;a.download="omni-events.jsonl";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};

const voiceDescriptions={"Vivian":"普通话 · 清亮女声","Serena":"普通话 · 温柔女声","Uncle_Fu":"普通话 · 沉稳男声","Dylan":"北京话 · 青年男声","Eric":"四川话 · 活泼男声","Ryan":"英语 · 节奏感男声","Aiden":"英语 · 阳光男声","Ono_Anna":"日语 · 轻盈女声","Sohee":"韩语 · 温暖女声"};
function preference(key,value){try{if(value===undefined)return localStorage.getItem("omni."+key);localStorage.setItem("omni."+key,value);}catch{}return null;}
function syncVoice(){const v=$("speaker").value;$("voiceInitial").textContent=v[0];$("voiceName").textContent=v;$("voiceDetail").textContent=voiceDescriptions[v]||"";preference("speaker",v);}
function syncControls(){syncTextControls();syncToolControls();syncVisionControls();const active=Boolean(ws);$("status").dataset.connected=String(ready);$("commit").disabled=!ready||smartTurn||!canSendAudio();$("stop").disabled=!ready;$("disconnect").disabled=!active;for(const id of ["speaker","language","prompt","turnMode","interruptionMode","ttsStyle","ttsInstruct","ttsReset","thinkerMaxTokens","thinkerTemperature","thinkerLength","thinkerReset"]){const control=$(id);if(control)control.disabled=active;}for(const id of ["auto","silence","threshold"])$(id).disabled=$("turnMode").value!=="legacy";}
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
 document.querySelector(".stage").dataset.camera=String(active);
 $("video").parentElement.dataset.active=String(active);
 $("cameraStatus").textContent=hasVideo?"已开启":active||cameraOpening?"等待画面":"未开启";
 $("inputModalities").textContent=hasVideo?"音频 + 文本 + 视频":canSpeak?"音频 + 文本":"文本 · 后端要求开启摄像头才能发送语音";
 $("camera").setAttribute("aria-pressed",String(active||cameraOpening));
 $("camera").title=active?"关闭摄像头":cameraOpening?"取消开启摄像头":"开启摄像头";
 $("cameraLabel").textContent=$("camera").title;
 $("commit").disabled=!ready||smartTurn||!canSpeak;
 if(!canSpeak){
   pending=[];
   preRoll=[];
   pendingSpeech=spoken=false;
   speechMs=quiet=turnMs=0;
 }
 syncVisionControls();
}
function setPhase(phase){syncTextControls();const states={idle:["准备就绪","开始一场对话","点击下方麦克风连接 AURA"],connecting:["正在连接","正在连接","建立实时会话"],listening:["聆听中","我在听","自然说话，停顿后自动提交"],thinking:["处理中","正在思考","识别与生成回复"],speaking:["回复中","正在回复","实时流式语音播放"]};const s=states[phase]||states.idle;document.querySelector(".stage").dataset.phase=phase;$("phase").textContent=s[0];$("stageLabel").textContent=s[1];$("stageHint").textContent=s[2];if(phase==="idle"){$("rms").textContent="—";updateMeter(0);}}
function updateMeter(rms){const energy=Math.min(1,Math.max(0,rms*5));$("level").style.width=energy*100+"%";document.querySelector(".stage").style.setProperty("--energy",energy);}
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
$("clear").onclick=()=>chatReset(true);
$("theme").onclick=()=>{const t=document.documentElement.dataset.theme==="dark"?"light":"dark";document.documentElement.dataset.theme=t;preference("theme",t);};
document.documentElement.dataset.theme=preference("theme")||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");

const ttsPresets={"default":"","calm":"用自然、平静、温和的语气说话，保持音高、音量和语速稳定，避免夸张的情绪表达。","service":"以专业客服的口吻说话，亲切而克制，吐字清晰，语速适中，保持平稳的语调。","neutral":"用冷静、理性、客观的语气说话，保持情绪中性，避免明显的音调变化和戏剧化表达。"};
function matchingTtsStyle(value){return Object.keys(ttsPresets).find(key=>ttsPresets[key]===value)||"custom";}
function updateTtsStyle(save=false){
 const value=$("ttsInstruct").value;
 $("ttsStyle").value=matchingTtsStyle(value);
 $("ttsInstructCount").textContent=value.length+" / 1000";
 if(save)preference("ttsInstruct",value);
}
const storedTtsInstruct=preference("ttsInstruct");
$("ttsInstruct").value=storedTtsInstruct===null?ttsPresets.calm:storedTtsInstruct.slice(0,1000);
$("ttsStyle").onchange=()=>{
 const style=$("ttsStyle").value;
 if(style==="custom"){$("ttsInstruct").focus();return;}
 if(Object.hasOwn(ttsPresets,style)){$("ttsInstruct").value=ttsPresets[style];updateTtsStyle(true);}
};
$("ttsInstruct").oninput=()=>updateTtsStyle(true);
$("ttsReset").onclick=()=>{$("ttsInstruct").value=ttsPresets.calm;updateTtsStyle(true);};
updateTtsStyle();

const lengthPrompts={short:"默认简洁回答，但用户指定字数或要求详细时必须尽可能满足。",auto:"回答长度遵循用户要求；明确指定字数、段落或详细程度时尽可能满足，不擅自缩短。讲故事应有背景、人物、情节发展、冲突、高潮和结局；长篇任务不要过早结束。简单问题简洁回答。",detail:"默认充分展开解释，提供具体细节和例子；明确指定字数时尽可能满足。",long:"默认采用长篇完整回答，故事包含完整情节和结局，详细问题充分展开；仍遵循用户明确要求。"};
function generationLengthPrompt(mode){return lengthPrompts[mode]||lengthPrompts.auto;}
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

const savedVoice=preference("speaker");if(savedVoice&&voiceDescriptions[savedVoice])$("speaker").value=savedVoice;
const savedLanguage=preference("language");if(savedLanguage&&Array.from($("language").options).some(o=>o.value===savedLanguage))$("language").value=savedLanguage;
$("speaker").onchange=syncVoice;$("language").onchange=()=>preference("language",$("language").value);syncVoice();syncCamera();setPhase("idle");

const turnMode=document.createElement("select");turnMode.id="turnMode";for(const [value,label] of [["high","Smart Turn · 低延迟"],["auto","Smart Turn · 均衡"],["low","Smart Turn · 耐心等待"],["legacy","客户端 VAD"]]){const o=document.createElement("option");o.value=value;o.textContent=label;turnMode.append(o);}const turnField=document.createElement("label");turnField.className="field";turnField.textContent="轮次检测（重新连接生效）";turnField.append(turnMode);document.querySelector(".switch-line").before(turnField);const savedTurn=preference("turnMode");if([...turnMode.options].some(o=>o.value===savedTurn))turnMode.value=savedTurn;turnMode.onchange=()=>{preference("turnMode",turnMode.value);smartTurn=turnMode.value!=="legacy";syncControls();};smartTurn=turnMode.value!=="legacy";
const interruptionSelect=document.createElement("select");
interruptionSelect.id="interruptionMode";
for(const [value,label] of [["semantic","语义 · AURA 判定"],["instant","即时 · 检出说话即打断"],["duration","持续 · 500 ms"],["disabled","关闭自动打断"]]){
 const option=document.createElement("option");
 option.value=value;
 option.textContent=label;
 interruptionSelect.append(option);
}
const interruptionField=document.createElement("label");
interruptionField.className="field";
interruptionField.textContent="打断策略（重新连接生效）";
interruptionField.append(interruptionSelect);
turnField.after(interruptionField);
const savedInterruption=preference("interruptionMode");
if([...interruptionSelect.options].some(option=>option.value===savedInterruption))interruptionSelect.value=savedInterruption;
interruptionSelect.onchange=()=>preference("interruptionMode",interruptionSelect.value);
syncControls();

const visionPanel=document.createElement("section");
visionPanel.className="panel settings";
visionPanel.innerHTML=`<div class="section-head"><div><span class="eyebrow">05 / PROACTIVE</span><h2>主动视觉交互</h2></div></div>
<label class="switch-line"><span><strong>启用 Vision Tick</strong><small>Smart Turn + 摄像头 · 重新连接生效</small></span><input type="checkbox" id="visionEnabled"><span class="switch" aria-hidden="true"></span></label>
<label class="field">交互模式（重新连接生效）<select id="visionMode"><option value="both">混合模式</option><option value="conditional">条件触发 Proactive QA</option><option value="autonomous">自主交互 MIC</option></select></label>
<label class="field">视觉轮次间隔<select id="visionInterval"><option value="500">0.5 秒</option><option value="1000">1 秒</option><option value="2000">2 秒</option><option value="5000">5 秒</option></select></label>
<label class="field">播报结束后冷却<select id="visionCooldown"><option value="1000">1 秒</option><option value="3000">3 秒</option><option value="5000">5 秒</option><option value="10000">10 秒</option></select></label>
<p id="visionStatus" class="subtle">等待连接</p><p id="visionStats" class="subtle"></p>
<p class="subtle">语音优先；静默视觉轮次不显示聊天气泡。建议先测试举手、招手与迎宾。</p>`;
document.querySelector(".camera-panel").after(visionPanel);
$("visionEnabled").checked=preference("visionEnabled")==="true";
for(const [id,fallback] of [["visionMode","both"],["visionInterval","2000"],["visionCooldown","3000"]]){
 const el=$(id),saved=preference(id);el.value=[...el.options].some(o=>o.value===saved)?saved:fallback;
 el.onchange=()=>{preference(id,el.value);syncVisionControls();};
}
$("visionEnabled").onchange=()=>{preference("visionEnabled",String($("visionEnabled").checked));lastVisionCommitAt=performance.now();syncVisionControls();};
renderVisionStats();syncVisionControls();

let toolCatalog=[];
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
const toolLoop=new ToolLoop({
 send,current:id=>ready&&id===responseId&&!retired.has(id),
 canFollow:()=>ready&&!voicePending&&!sources.size,
 turn:id=>chatResponses.get(id),
 status:text=>{$("toolStatus").textContent=text;},
 record:event=>{log("local",event);renderToolEvent(event);},
 execute:(name,args,signal)=>registry.run(name,args,signal)
});
async function loadToolCatalog(){
 toolCatalog=[];renderToolCatalog();
 if(!$("toolEnabled")?.checked){await registry.close();return;}
 $("toolStatus").textContent="正在注册客户端工具…";
 try{
   const functions=JSON.parse($("functionConfig").value||"[]"), config=JSON.parse($("mcpConfig").value||"{}");
   if(Array.isArray(config.servers))config.mcpServers=Object.fromEntries(config.servers.map(x=>[x.id,x]));
   if(!Array.isArray(functions)||!config.mcpServers||typeof config.mcpServers!=="object"||Array.isArray(config.mcpServers))throw Error("Invalid configuration");
   const data=await registry.configure(functions,config.mcpServers,manualTool,AbortSignal.timeout(25000));
   toolCatalog=data.tools;renderToolCatalog();
   $("toolStatus").textContent="已注册 "+toolCatalog.length+" 个工具"+(data.errors.length?"；"+data.errors.join("；"):"");
 }catch(e){$("toolStatus").textContent="注册失败："+e.message;}
}
function syncToolControls(){const e=$("toolEnabled");if(!e)return;const active=Boolean(ws);e.disabled=active;for(const id of ["functionConfig","mcpConfig","toolDiscover"])$(id).disabled=active;}
const toolPanel=document.createElement("section");toolPanel.className="panel settings";
toolPanel.innerHTML=`<div class="section-head"><div><span class="eyebrow">06 / TOOLS</span><h2>客户端 Function Call / MCP</h2></div></div>
<label class="switch-line"><span><strong>启用工具调用</strong><small>重新连接生效 · 浏览器直接执行</small></span><input type="checkbox" id="toolEnabled"><span class="switch" aria-hidden="true"></span></label>
<details class="advanced"><summary>Function Call JSON</summary><label class="field"><textarea aria-label="Function Call JSON" id="functionConfig" rows="10" spellcheck="false"></textarea></label></details>
<details class="advanced"><summary>MCP Servers JSON</summary><label class="field"><textarea aria-label="MCP Servers JSON" id="mcpConfig" rows="10" spellcheck="false"></textarea></label></details>
<button id="toolDiscover" class="action">发现 / 注册工具</button><p id="toolStatus" class="subtle">等待连接</p><div id="toolList" class="registered-tools"></div>
<div id="manualCall" hidden><strong>待执行客户端工具</strong><pre id="manualArgs"></pre><label class="field">填写工具结果<textarea id="manualResult" rows="4"></textarea></label><button id="manualSubmit" class="action">返回结果</button><button id="manualReject" class="action">拒绝调用</button></div>
<p class="subtle">配置仅保留在当前页面。外部 MCP 需支持 CORS。</p>`;
visionPanel.after(toolPanel);
$("toolEnabled").checked=preference("toolEnabled")!=="false";
$("toolEnabled").onchange=()=>preference("toolEnabled",String($("toolEnabled").checked));
$("functionConfig").value=JSON.stringify([{type:"function",name:"current_datetime",description:"获取客户端当前真实日期、时间、星期和时区；用户询问现在几点、今天日期或星期时必须调用。",parameters:{type:"object",properties:{timezone:{type:"string",description:"可选 IANA 时区，如 Asia/Shanghai；省略使用客户端系统时区"}},additionalProperties:false},execution:{type:"local",handler:"current_datetime"}}],null,2);
$("mcpConfig").value=JSON.stringify({mcpServers:{}},null,2);
$("toolDiscover").onclick=loadToolCatalog;
$("manualSubmit").onclick=()=>manualPending?.finish(null,$("manualResult").value);
$("manualReject").onclick=()=>manualPending?.finish(Error("User rejected tool call"));
syncToolControls();

const toolCards=new Map();
function updateTurnCount(){const el=$("turnCount");if(el)el.textContent=$("conversation").querySelectorAll(".chat-turn:not([hidden])").length+" 轮";}
function renderToolCatalog(){
 const list=$("toolList");if(!list)return;list.replaceChildren();
 const mcpCount=toolCatalog.filter(t=>registry.routes.get(t.name)?.source==="mcp").length;
 $("toolMetric").textContent=String(toolCatalog.length);
 $("toolMetricDetail").textContent=toolCatalog.length?"Function "+(toolCatalog.length-mcpCount)+" · MCP "+mcpCount:"尚未注册工具";
 for(const t of toolCatalog){const row=chatNode("div","registered-tool");const info=chatNode("div","registered-info");info.append(chatNode("strong","",t.name),chatNode("small","",t.description||""));const source=registry.routes.get(t.name)?.source==="mcp"?"MCP":"Function";row.append(chatNode("span","tool-symbol","◇"),info,chatNode("span","tool-kind",source));list.append(row);}
 if(!toolCatalog.length)list.append(chatNode("div","subtle","暂无已注册工具"));
}
function formatToolValue(v){if(typeof v==="string"){try{return JSON.stringify(JSON.parse(v),null,2);}catch{return v;}}return JSON.stringify(v??{},null,2);}
function renderToolEvent(e){
 if(e.type==="tool.start"){
   const turn=chatResponses.get(e.response_id)||chatActive;if(!turn)return;
   const card=chatNode("details","tool-call");card.open=true;
   const summary=chatNode("summary","tool-call-head");
   const title=chatNode("span","tool-call-title");title.append(chatNode("span","tool-symbol","◇"),chatNode("strong","",e.name));
   const status=chatNode("span","tool-state","调用中");status.dataset.status="running";
   const duration=chatNode("span","tool-duration","—");summary.append(title,status,duration);
   const content=chatNode("div","tool-call-content");
   const args=chatNode("div","tool-data");args.append(chatNode("span","eyebrow","调用参数"),chatNode("pre","",formatToolValue(e.arguments)));
   const result=chatNode("div","tool-data");const output=chatNode("pre","","等待工具结果…");result.append(chatNode("span","eyebrow","执行结果"),output);content.append(args,result);card.append(summary,content);
   turn.group.hidden=false;turn.group.insertBefore(card,turn.answer);turn.tools.push(card);
   toolCards.set(e.call_id,{card,status,duration,output});updateTurnCount();chatScroll();
 }else if(e.type==="tool.finish"||e.type==="tool.cancel"){
   const v=toolCards.get(e.call_id);if(!v)return;
   const state=e.type==="tool.cancel"?"cancelled":e.ok===false?"failed":"completed";
   v.status.dataset.status=state;v.status.textContent={cancelled:"已取消",failed:"失败",completed:"已完成"}[state];
   v.duration.textContent=Number.isFinite(e.elapsed_ms)?e.elapsed_ms+" ms":"—";
   v.output.textContent=e.type==="tool.cancel"?"客户端已取消等待；外部操作可能已经执行。":formatToolValue(e.output);
   // Keep long result payloads collapsed; users can inspect them on demand.
   if(state==="completed")v.card.open=false;chatScroll();
 }
}
$("exportChat").onclick=()=>{
 const text=[...$("conversation").querySelectorAll(".chat-turn:not([hidden]),.chat-notice")].map(n=>n.innerText).join("\n\n");
 const url=URL.createObjectURL(new Blob([text],{type:"text/plain;charset=utf-8"}));const link=document.createElement("a");link.href=url;link.download="omni-conversation.txt";link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
};
renderToolCatalog();
// Keep the sidebar independently scrollable on desktop; advanced editors stay collapsed.
const visionHeading=visionPanel.querySelector("h2");if(visionHeading)visionHeading.textContent="主动视觉交互";
const configPanel=document.querySelector(".side > .settings");
const legacyToggle=$("auto").closest(".switch-line"), legacyFields=$("silence").closest(".two");
const legacyDetails=document.createElement("details");legacyDetails.className="advanced legacy-config";legacyDetails.innerHTML="<summary>传统 VAD 参数</summary>";legacyToggle.before(legacyDetails);legacyDetails.append(legacyToggle,legacyFields);

function textBlockReason(){
 if(!ready||!sessionConfigured||ws?.readyState!==WebSocket.OPEN)return "连接后可发送";
 if(textPending||responsePending||sources.size||visionAwait||toolLoop.busy)return "等待当前轮次结束";
 if(voicePending||spoken||(!smartTurn&&turnMs>0)||(smartTurn&&performance.now()-lastVoiceAt<800))return "等待语音结束";
 return "";
}
function syncTextControls(){
 const button=$("textSend"),status=$("textStatus");if(!button||!status)return;
 const reason=textBlockReason();button.disabled=Boolean(reason)||!$("textInput").value.trim();
 const next=reason||"就绪";if(status.textContent!==next)status.textContent=next;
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
 commitAt=performance.now();ttft=ttfa=false;$("ttft").textContent=$("ttfa").textContent="—";
 responsePending=true;setPhase("thinking");
 if(!send({type:"conversation.item.create",event_id:eventId,item:{id,type:"message",role:"user",content:[{type:"input_text",text}]}})||!send({type:"response.create",event_id:createId})){responsePending=false;failText("发送失败");return;}
 input.value="";syncTextControls();
}
$("textComposer").onsubmit=e=>{e.preventDefault();sendText();};
$("textInput").oninput=syncTextControls;
$("textInput").onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();sendText();}};
setInterval(syncTextControls,200);
syncTextControls();

 // Route existing DOM nodes, never recreate session controls or media elements.
 const pages={chat:["实时对话","语音 · 视觉 · 文本 · 工具调用"],settings:["会话设置","模型参数 · 主动视觉 · Function Call / MCP"],logs:["开发者日志","Realtime 协议事件 · 调试与诊断"]};
 $("cameraMount").append(document.querySelector(".camera-panel"));
 $("manualMount").append($("manualCall"));
 function showPage(){
   const route=location.hash.slice(1),page=Object.hasOwn(pages,route)?route:"chat";
   for(const el of document.querySelectorAll("[data-page]"))el.hidden=el.dataset.page!==page;
   for(const link of document.querySelectorAll("[data-page-link]")){if(link.dataset.pageLink===page)link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");}
   $("pageTitle").textContent=pages[page][0];$("pageSubtitle").textContent=pages[page][1];
   if(page==="chat")requestAnimationFrame(chatScroll);
   if(page==="logs")renderEvents();
   window.scrollTo(0,0);
 }
 window.addEventListener("hashchange",showPage);showPage();

$("contextLimit").textContent="16,384";
$("contextBudget").textContent="仓库默认配置：输出上限 2,049 · 历史 30 轮 · 视频 8 轮";
