const $=id=>document.getElementById(id);
let ws,ctx,mic,cam,node,ready=false,endMs=0,spoken=false,quiet=0,turnMs=0,commitAt=0,ttft=false,ttfa=false,nextPlay=0,lastFrame=0,events=[],sources=new Set(),muted=new Set(),responseId=null,playback=new Map();
let model="aurateam/AURA";
async function loadRuntimeModel(){
  try{
    const res=await fetch("./runtime-model.json",{cache:"no-store"});
    if(!res.ok||!res.headers.get("content-type")?.includes("application/json"))return;
    const config=await res.json();
    if(config.version!==2||config.model!=="aurateam/AURA_2")return;
    model=config.model;
    document.querySelector(".model-tag").textContent="AURA 2.0 · Qwen3.5";
    const prompt=$("prompt");
    const paragraphs=prompt.value.split("\n\n");
    paragraphs[0]="You are a real-time multimodal AI companion in a live video conversation with the user. You are receiving a live video stream where the final frame is the present moment. Decide whether a response is needed based on the user's message or the visual context. If a response is needed, output `<|respond|>` followed immediately by the response content. If no response is needed, output exactly `<|silent|>` to signify silence.";
    prompt.value=paragraphs.join("\n\n");
  }catch(err){console.warn("Runtime model config unavailable",err);}
}
const runtimeModelReady=loadRuntimeModel();
let pending=[],pendingSpeech=false,preRoll=[],speechMs=0;
let smartTurn=true;
let awaitingResponse=false, responsePending=false, bargeMs=0, sessionGeneration=0, retired=new Set();
function eventId(e){return e.response_id||e.response?.id||null;}
function retire(id){if(id){muted.add(id);retired.add(id);}}
function interruptPlayback(reason){
 const ids=new Set([...sources].map(m=>m.id));if(responseId)ids.add(responseId);
 for(const id of ids){retire(id);chatFinish(id,true);}
 stopLocal();awaitingResponse=true;responsePending=false;
 log("local",{type:"playback.interrupted",reason,response_ids:[...ids]});
}
function beginResponse(e){
 const id=eventId(e);if(!id||retired.has(id))return false;
 if(responseId===id)return !awaitingResponse;
 if(responseId||sources.size){if(responseId)retire(responseId);stopLocal();}
 if(spoken&&!smartTurn){retire(id);return false;}
 responseId=id;awaitingResponse=false;responsePending=true;return true;
}
function currentEvent(e){const id=eventId(e);return !!id&&id===responseId&&!awaitingResponse&&!retired.has(id)&&!muted.has(id);}

function flushAudio(){if(!pending.length)return;const pcm=new Int16Array(pending.reduce((n,a)=>n+a.length,0));let offset=0;for(const a of pending){pcm.set(a,offset);offset+=a.length;}const duration=pcm.length/16;endMs+=duration;send({type:"input_audio_buffer.append",audio:base64(new Uint8Array(pcm.buffer)),format:"pcm16",sample_rate_hz:16000,duration_ms:duration,audio_end_ms:endMs,...(smartTurn?{}:{is_speech:pendingSpeech}),video_frames:[frame()]},true);pending=[];pendingSpeech=false;}
function log(direction,event){const copy={...event};for(const k of ["audio","video_frames"])if(copy[k])copy[k]="[media omitted]";if(/audio\.delta$/.test(copy.type||""))copy.delta="[audio omitted]";const item={time:new Date().toISOString(),direction,...copy};events.push(item);if(events.length>5000)events.shift();if($("diagnostics").open)renderEvents();}
function send(event,record=true){if(ws?.readyState!==WebSocket.OPEN)return false;ws.send(JSON.stringify(event));if(record)log("out",event);return true;}
let chatTurns=[], chatResponses=new Map(), chatInputs=new Map(), chatActive=null;
function chatScroll(){const el=$("conversation");el.scrollTop=el.scrollHeight;}
function chatNode(tag,cls,text){const el=document.createElement(tag);el.className=cls;if(text!==undefined)el.textContent=text;return el;}
function chatInputId(e){return e?.item_id||e?.input_item_id||e?.item?.id||null;}
function chatNewTurn(e={}){
 const id=chatInputId(e);
 if(id&&chatInputs.has(id))return chatInputs.get(id);
 if(chatActive&&!chatActive.response&&!chatActive.finished)chatActive.finished=true;
 const group=chatNode("div","chat-turn");
 const user=chatNode("div","chat-message user-message");
 const userBody=chatNode("div","chat-bubble user-bubble");
 userBody.append(chatNode("div","chat-author","你 · ASR"));
 const userText=chatNode("div","chat-text chat-placeholder","正在识别…");userBody.append(userText);user.append(userBody);
 const answer=chatNode("div","chat-message assistant-message");answer.hidden=true;
 const avatar=chatNode("span","chat-avatar","A");
 const body=chatNode("div","chat-bubble assistant-bubble");
 body.append(chatNode("div","chat-author","AURA"));
 const assistantText=chatNode("div","chat-text","");const state=chatNode("div","chat-state","");body.append(assistantText,state);answer.append(avatar,body);
 const note=chatNode("div","chat-note","");note.hidden=true;
 group.append(user,answer,note);$("conversation").append(group);
 const turn={group,userText,answer,assistantText,state,note,id,response:null,asr:"",hasAsr:false,finished:false,channel:null};chatTurns.push(turn);if(id)chatInputs.set(id,turn);chatActive=turn;chatScroll();return turn;
}
function chatBindResponse(e){
 const id=eventId(e);if(!id)return;
 if(chatResponses.has(id))return;
 const turn=chatTurns.find(t=>!t.response&&!t.finished)||chatNewTurn();
 turn.response=id;chatResponses.set(id,turn);
}
function chatASR(e){
 const id=chatInputId(e);let turn=(id&&chatInputs.get(id))||(eventId(e)&&chatResponses.get(eventId(e)));
 if(!turn)turn=chatTurns.find(t=>!t.hasAsr&&!t.finished)||chatActive||chatNewTurn(e);
 if(id&&!chatInputs.has(id))chatInputs.set(id,turn);
 const text=e.transcript??e.text??e.delta??"";
 if(typeof text!=="string")return;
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
 turn.answer.hidden=false;turn.note.hidden=true;turn.assistantText.textContent+=text;turn.state.textContent="";chatScroll();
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
function chatReset(clear=false){chatTurns=[];chatResponses.clear();chatInputs.clear();chatActive=null;if(clear)$("conversation").replaceChildren();}
function say(text){const msg=String(text).trim();if(!msg)return;const note=chatNode("div","chat-notice",msg);$("conversation").append(note);chatScroll();}
function base64(bytes){let s="";for(let i=0;i<bytes.length;i+=8192)s+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(s);}
function frame(){const v=$("video");const c=document.createElement("canvas");c.width=320;c.height=240;const g=c.getContext("2d");if(v.videoWidth)g.drawImage(v,0,0,320,240);else{g.fillStyle="#202020";g.fillRect(0,0,320,240);}return c.toDataURL("image/jpeg",.7).split(",")[1];}
function commit(){if(smartTurn||!ready||!turnMs)return;if(!awaitingResponse)interruptPlayback("new_turn");flushAudio();commitAt=performance.now();ttft=ttfa=false;$("ttft").textContent=$("ttfa").textContent="—";send({type:"input_audio_buffer.commit",final:true,response_create:true});spoken=false;quiet=0;turnMs=0;speechMs=0;preRoll=[];setPhase("thinking");chatNewTurn();}
function capture(pcm){
 if(!ready)return;
 let sum=0;for(const v of pcm)sum+=(v/32768)**2;
 const rms=Math.sqrt(sum/pcm.length);$("rms").textContent=rms.toFixed(3);updateMeter(rms);
 const speech=rms>=Number($("threshold").value);
 if(ws.bufferedAmount>1024*1024){say("\nNetwork backpressure; disconnecting.\n");disconnect();return;}
 if(smartTurn){
   pending.push(pcm);pendingSpeech ||= speech;
   // Continuous audio including silence; server Silero + Smart Turn owns commits.
   if(pending.length>=10)flushAudio();
   return;
 }
 const auto=$("auto").checked;
 // Only sustained energy triggers a local barge-in; browser AEC remains enabled.
 if(!spoken&&(responsePending||sources.size)){
   bargeMs=speech?bargeMs+20:0;
   if(bargeMs>=160){interruptPlayback("speech_detected");bargeMs=0;}
 }else bargeMs=0;
 if(auto&&!spoken){
   preRoll.push(pcm);if(preRoll.length>15)preRoll.shift();
   if(!speech){speechMs=0;return;}
   speechMs+=20;if(speechMs<((responsePending||sources.size)?160:80))return;
   if(!awaitingResponse&&(responsePending||sources.size))interruptPlayback("speech_detected");spoken=true;quiet=0;pending.push(...preRoll);turnMs+=preRoll.length*20;pendingSpeech=true;preRoll=[];
 }else{
   pending.push(pcm);turnMs+=20;pendingSpeech ||= speech;
   if(speech){spoken=true;quiet=0;}else if(spoken)quiet+=20;
 }
 // Every append must carry a frame. Aggregate to one-second media units,
 // then flush the residual audio before commit.
 if(pending.length>=50)flushAudio();
 if((auto&&spoken&&quiet>=Number($("silence").value))||turnMs>=30000)commit();
}
function audio(e){const id=eventId(e);if(!currentEvent(e))return;const data=e.delta||e.audio;if(typeof data!=="string"||!data||!ctx)return;const raw=atob(data);const n=Math.floor(raw.length/2);if(!n)return;const rate=e.sample_rate_hz||24000;const buf=ctx.createBuffer(1,n,rate);const f=buf.getChannelData(0);for(let i=0;i<n;i++){let x=raw.charCodeAt(i*2)|(raw.charCodeAt(i*2+1)<<8);if(x>=32768)x-=65536;f[i]=x/32768;}const source=ctx.createBufferSource();source.buffer=buf;source.connect(ctx.destination);const start=Math.max(ctx.currentTime+.02,nextPlay);nextPlay=start+buf.duration;const meta={source,id,start,duration:buf.duration,item:e.item_id,generation:sessionGeneration};sources.add(meta);source.onended=()=>{sources.delete(meta);if(meta.generation!==sessionGeneration||!currentEvent(e))return;if(!sources.size&&ready&&!responsePending)setPhase("listening");const ms=(playback.get(id)||0)+buf.duration*1000;playback.set(id,ms);send({type:"playback.ack",response_id:id,item_id:e.item_id,played_ms:Math.round(ms),committed_ms:Math.round(ms)},false);};source.start(start);}
function receive(e){
 log("in",e);const t=e.type||"";
 if(t==="session.created"){ready=true;$("status").textContent="Connected";syncControls();setPhase("listening");return;}
 if(smartTurn&&t==="input_audio_buffer.speech_started"){if(responsePending||sources.size)interruptPlayback("server_speech_started");setPhase("listening");return;}
 if(smartTurn&&t==="input_audio_buffer.committed"){if(responsePending||sources.size)interruptPlayback("server_commit");commitAt=performance.now();ttft=ttfa=false;$("ttft").textContent=$("ttfa").textContent="—";setPhase("thinking");chatNewTurn(e);return;}
 if(t==="response.created"){if(beginResponse(e)){setPhase("thinking");chatBindResponse(e);}return;}
 if(/input_audio_transcription|input_audio_transcript|asr\.transcript/.test(t)){chatASR(e);return;}
 if(t==="error"){say("\nError: "+JSON.stringify(e.error||e)+"\n");if(["invalid_input_modality","semantic_vad_unavailable","server_vad_unavailable","invalid_turn_detection","turn_detection_unsupported"].includes(e.error?.code)||/semantic_vad|turn_detection/i.test(e.error?.message||""))disconnect();return;}
 if(t==="response.listen"||t==="response.model_listen"){if(!eventId(e)||currentEvent(e)){responsePending=false;if(!sources.size)setPhase("listening");chatListen(e);}return;}
 if(!currentEvent(e))return;
 if(["response.output_text.delta","response.text.delta","response.output_audio_transcript.delta","response.audio_transcript.delta"].includes(t)){if(!ttft&&commitAt){$("ttft").textContent=Math.round(performance.now()-commitAt)+" ms";ttft=true;}chatDelta(e);}
 if(["response.output_audio.delta","response.audio.delta"].includes(t)){if(!ttfa&&commitAt){$("ttfa").textContent=Math.round(performance.now()-commitAt)+" ms";ttfa=true;}setPhase("speaking");audio(e);}
 if(t==="response.done"){chatFinish(eventId(e));responsePending=false;if(!sources.size)setPhase("listening");}
}
function stopLocal(){
 if(responseId)retire(responseId);
 const now=ctx?.currentTime||0;
 const partial=new Map();
 for(const m of sources){retire(m.id);const played=Math.max(0,Math.min(m.duration,now-m.start))*1000;if(played>0){const prev=partial.get(m.id)||{ms:0,item:m.item};prev.ms+=played;partial.set(m.id,prev);}m.source.onended=null;try{m.source.stop();m.source.disconnect();}catch{}}
 for(const [id,p] of partial){const ms=(playback.get(id)||0)+p.ms;playback.set(id,ms);send({type:"playback.ack",response_id:id,item_id:p.item,played_ms:Math.round(ms),committed_ms:Math.round(ms)},false);}
 sources.clear();nextPlay=now;responsePending=false;if(ready)setPhase("listening");
}
async function disconnect(){ready=false;sessionGeneration++;stopLocal();if(ws?.readyState===WebSocket.OPEN){send({type:"session.close"});ws.close();}else ws?.close();ws=null;mic?.getTracks().forEach(t=>t.stop());cam?.getTracks().forEach(t=>t.stop());mic=cam=null;$("video").srcObject=null;node?.disconnect();if(ctx&&ctx.state!=="closed")await ctx.close();ctx=null;$("status").textContent="Disconnected";$("connect").disabled=false;setPhase("idle");syncCamera();syncControls();}
async function connect(){if(ws||$("connect").disabled)return;$("connect").disabled=true;await runtimeModelReady;chatReset();smartTurn=$("turnMode").value!=="legacy";$("connect").disabled=true;try{if(!navigator.mediaDevices)throw Error("Use HTTPS or localhost for microphone access.");ctx=new AudioContext();await ctx.resume();mic=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}});await ctx.audioWorklet.addModule("pcm-worklet.js");node=new AudioWorkletNode(ctx,"pcm-capture");node.port.onmessage=e=>capture(e.data);const gain=ctx.createGain();gain.gain.value=0;ctx.createMediaStreamSource(mic).connect(node).connect(gain).connect(ctx.destination);endMs=turnMs=quiet=lastFrame=commitAt=0;spoken=false;pending=[];pendingSpeech=false;preRoll=[];speechMs=0;muted.clear();retired.clear();playback.clear();responseId=null;nextPlay=0;awaitingResponse=false;responsePending=false;bargeMs=0;sessionGeneration++;const socket=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/v1/realtime?duplex=1&model="+encodeURIComponent(model));ws=socket;$("status").textContent="Connecting";setPhase("connecting");syncControls();socket.onopen=()=>send({type:"session.update",session:{model,modalities:["text","audio"],input_audio_format:"pcm16",output_audio_format:"pcm16",sample_rate_hz:16000,audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},turn_detection:smartTurn?{type:"semantic_vad",eagerness:$("turnMode").value,create_response:true,interrupt_response:true}:null,instructions:$("prompt").value,extra_body:{auto_response:!smartTurn,aura_system_prompt:$("prompt").value,tts_task_type:"CustomVoice",tts_language:$("language").value,tts_speaker:$("speaker").value}}});socket.onmessage=e=>{if(ws===socket)try{receive(JSON.parse(e.data));}catch(err){say("\n"+err.message+"\n");}};socket.onclose=()=>{if(ws===socket)disconnect();};socket.onerror=()=>say("\nWebSocket error; check server health and logs.\n");}catch(e){say("\n"+e.message+"\n");await disconnect();}}
$("connect").onclick=connect;$("disconnect").onclick=disconnect;$("commit").onclick=commit;$("stop").onclick=()=>interruptPlayback("manual_stop");$("camera").onclick=async()=>{try{if(cam){cam.getTracks().forEach(t=>t.stop());cam=null;$("video").srcObject=null;}else{cam=await navigator.mediaDevices.getUserMedia({video:{width:320,height:240}});$("video").srcObject=cam;}}catch(e){say("\nCamera: "+e.message+"\n");}finally{syncCamera();}};$("export").onclick=()=>{const a=document.createElement("a");const url=URL.createObjectURL(new Blob([events.map(e=>JSON.stringify(e)).join("\n")],{type:"application/x-ndjson"}));a.href=url;a.download="omni-events.jsonl";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};

const voiceDescriptions={"Vivian":"普通话 · 清亮女声","Serena":"普通话 · 温柔女声","Uncle_Fu":"普通话 · 沉稳男声","Dylan":"北京话 · 青年男声","Eric":"四川话 · 活泼男声","Ryan":"英语 · 节奏感男声","Aiden":"英语 · 阳光男声","Ono_Anna":"日语 · 轻盈女声","Sohee":"韩语 · 温暖女声"};
function preference(key,value){try{if(value===undefined)return localStorage.getItem("omni."+key);localStorage.setItem("omni."+key,value);}catch{}return null;}
function syncVoice(){const v=$("speaker").value;$("voiceInitial").textContent=v[0];$("voiceName").textContent=v;$("voiceDetail").textContent=voiceDescriptions[v]||"";preference("speaker",v);}
function syncControls(){const active=Boolean(ws);$("status").dataset.connected=String(ready);$("commit").disabled=!ready||smartTurn;$("stop").disabled=!ready;$("disconnect").disabled=!active;for(const id of ["speaker","language","prompt","turnMode"])$(id).disabled=active;for(const id of ["auto","silence","threshold"])$(id).disabled=$("turnMode").value!=="legacy";}
function syncCamera(){const active=Boolean(cam);$("video").parentElement.dataset.active=String(active);$("cameraStatus").textContent=active?"已开启":"未开启";$("camera").setAttribute("aria-pressed",String(active));}
function setPhase(phase){const states={idle:["准备就绪","开始一场对话","点击下方麦克风连接 AURA"],connecting:["正在连接","正在连接","建立实时会话"],listening:["聆听中","我在听","自然说话，停顿后自动提交"],thinking:["处理中","正在思考","识别与生成回复"],speaking:["回复中","正在回复","实时流式语音播放"]};const s=states[phase]||states.idle;document.querySelector(".stage").dataset.phase=phase;$("phase").textContent=s[0];$("stageLabel").textContent=s[1];$("stageHint").textContent=s[2];if(phase==="idle"){$("rms").textContent="—";updateMeter(0);}}
function updateMeter(rms){const energy=Math.min(1,Math.max(0,rms*5));$("level").style.width=energy*100+"%";document.querySelector(".stage").style.setProperty("--energy",energy);}
function renderEvents(){$("events").textContent=events.slice(-80).map(e=>JSON.stringify(e)).join("\n");$("events").scrollTop=$("events").scrollHeight;}
$("diagnostics").ontoggle=()=>{if($("diagnostics").open)renderEvents();};
$("clear").onclick=()=>chatReset(true);
$("theme").onclick=()=>{const t=document.documentElement.dataset.theme==="dark"?"light":"dark";document.documentElement.dataset.theme=t;preference("theme",t);};
document.documentElement.dataset.theme=preference("theme")||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");
const savedVoice=preference("speaker");if(savedVoice&&voiceDescriptions[savedVoice])$("speaker").value=savedVoice;
const savedLanguage=preference("language");if(savedLanguage&&Array.from($("language").options).some(o=>o.value===savedLanguage))$("language").value=savedLanguage;
$("speaker").onchange=syncVoice;$("language").onchange=()=>preference("language",$("language").value);syncVoice();syncCamera();setPhase("idle");

const turnMode=document.createElement("select");turnMode.id="turnMode";for(const [value,label] of [["high","Smart Turn · 低延迟"],["auto","Smart Turn · 均衡"],["low","Smart Turn · 耐心等待"],["legacy","原有客户端 VAD"]]){const o=document.createElement("option");o.value=value;o.textContent=label;turnMode.append(o);}const turnField=document.createElement("label");turnField.className="field";turnField.textContent="轮次检测（重新连接生效）";turnField.append(turnMode);document.querySelector(".switch-line").before(turnField);const savedTurn=preference("turnMode");if([...turnMode.options].some(o=>o.value===savedTurn))turnMode.value=savedTurn;turnMode.onchange=()=>{preference("turnMode",turnMode.value);smartTurn=turnMode.value!=="legacy";syncControls();};smartTurn=turnMode.value!=="legacy";syncControls();
