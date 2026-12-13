import {nativeModalities,nativeTurnPolicy,nativeInstructions} from "./native-session.js?v=6";
import {nativeToolInstructions} from "./native-tool-mode.js?v=multi1";
export const backends={
 aura:{model:"aurateam/AURA_2",label:"AURA 2.0 · Qwen3.5",name:"AURA",path:"/v1/realtime"},
 nativecascade:{model:"Qwen/Qwen3-ASR-1.7B",label:"Cascade · Native experimental",name:"Cascade",path:"/v1/realtime"},
 pipecat:{model:"pipecat-cascade",label:"Pipecat · Cascade",name:"Pipecat",path:"/cascade/v1/realtime"},
 minicpm:{model:"openbmb/MiniCPM-o-4_5",label:"MiniCPM-o 4.5 · Native Duplex",name:"MiniCPM",path:"/e2e/v1/realtime"},
};
export function backendSocketUrl(key,origin,{nativeAura=false}={}){
 const profile=backends[key];
 const url=new URL(profile.path,origin);
 url.protocol=url.protocol==="https:"?"wss:":"ws:";
 url.searchParams.set("duplex","1");
 url.searchParams.set("model",profile.model);
 // Suppress server-side default session creation. Instructions and reference
 // audio are immutable once the native session is opened.
 if(key==="minicpm"||key==="nativecascade"||nativeAura)url.searchParams.set("autostart","0");
 return url.href;
}
export function nativeSession({language="auto",instructions="",refAudio=null}={}){
 const custom=instructions.trim();
 const languageInstruction={zh:"请使用中文回复。",en:"Please respond in English."}[language]||"";
 const prompt=[custom||"Streaming Omni Conversation.",languageInstruction].filter(Boolean).join("\n");

 return {model:backends.minicpm.model,...((custom||languageInstruction)?{instructions:prompt}:{}),...(refAudio?{ref_audio:refAudio}:{}),modalities:["audio","text"],input_audio_format:"pcm16",output_audio_format:"pcm16",turn_detection:null,overlap_policy:"listen_only",playback_commit_policy:"ack_only",extra_body:{auto_response:true,force_listen_count:0}};
}
export function nativeFrameBoundary(endSamples,period=1000){return endSamples>0&&endSamples%(period*16)===0;}

// Measurement only: never gates audio, commits turns, or interrupts playback.
export class NativeLatencyClock {
 constructor(){this.reset();}
 reset(){this.last=null;this.frames=0;this.end=null;}
 observe(rms,at){
   if(rms>=0.008){if(this.last===null||at-this.last>=300){this.frames=0;this.end=null;}this.last=at;this.frames++;if(this.frames>=5)this.end={at,source:"rms"};}
 }
 serverEnd(at){this.end={at,source:"server"};}
 take(at){const end=this.end;this.reset();return end&&at>=end.at&&at-end.at<=15000?end:null;}
}

export function nativeCascadeSession({model=backends.nativecascade.model,instructions="",speaker="Vivian",language="Chinese",instruct="",tools=[],toolTimeout=null,toolMode="fc",maxToolRounds=5,outputMode="audio",temperature=null,maxTokens=null,topP=null,topK=null,minP=null,presencePenalty=null,repetitionPenalty=null,llmBackend="local",historyTurns=null,context="",replyLanguage="auto",overlap="barge_in_on_speech",eagerness="auto",turnDetection="semantic_vad",serverVad={},smartTurn={}}={}){
 if(!Number.isInteger(maxToolRounds)||maxToolRounds<1||maxToolRounds>5)throw Error("Invalid max tool rounds");
 const prompt=nativeInstructions(instructions,context,replyLanguage)+nativeToolInstructions(toolMode,tools.length>0);
 const numeric={temperature,max_tokens:maxTokens};
 if(historyTurns!==null&&(!Number.isInteger(historyTurns)||historyTurns<0||historyTurns>1000))throw Error("历史轮数须为 0–1000 的整数");
 const extras={top_p:topP,presence_penalty:presencePenalty,
   ...(llmBackend==="api"?{}:{top_k:topK,min_p:minP,repetition_penalty:repetitionPenalty})};
 for(const [key,value] of Object.entries({...numeric,...extras}))if(value!==null&&(!Number.isFinite(value)|| (key==="temperature"&&(value<0||value>2))||(key==="max_tokens"&&(!Number.isInteger(value)||value<1))||(key==="top_p"&&(value<=0||value>1))||(key==="top_k"&&(!Number.isInteger(value)||value< -1||value===0||value>100000))||(key==="min_p"&&(value<0||value>1))||(key==="presence_penalty"&&(value< -2||value>2))||(key==="repetition_penalty"&&(value<0.01||value>2))))throw Error("Invalid "+key);
 return {model,tools,instructions:prompt,modalities:nativeModalities(outputMode),...Object.fromEntries(Object.entries(numeric).filter(([,v])=>v!==null)),input_audio_format:"pcm16",output_audio_format:"pcm16",sample_rate_hz:16000,audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},...nativeTurnPolicy(overlap,eagerness,turnDetection,serverVad,smartTurn),playback_commit_policy:"ack_only",extra_body:{auto_response:false,cascade_max_tool_rounds:maxToolRounds,...(historyTurns!==null?{cascade_history_turns:historyTurns}:{}),...Object.fromEntries(Object.entries(extras).filter(([,v])=>v!==null)),...(toolTimeout!==null?{tool_result_timeout_s:toolTimeout}:{}),tts_task_type:"CustomVoice",tts_speaker:speaker,tts_language:language,tts_instruct:instruct}};
}

/** Upstream AURA_2 in the unified image: no legacy fork-only interruption fields. */
export function nativeAuraSession({model=backends.aura.model,instructions="",speaker="Vivian",language="Chinese",instruct="",temperature=null,maxTokens=null,topP=null,topK=null,minP=null,presencePenalty=0,repetitionPenalty=1,historyTurns=null,outputMode="audio",overlap="barge_in_on_speech",tools=[],toolTimeout=null,toolMode="fc",maxToolRounds=5,turnMode="auto",serverVad={},smartTurn={}}={}){
 const policy=nativeTurnPolicy(overlap,turnMode==="server_vad"?"auto":turnMode,turnMode==="server_vad"?"server_vad":"semantic_vad",serverVad,smartTurn);
 if(temperature!==null&&(!Number.isFinite(temperature)||temperature<0||temperature>2))throw Error("Invalid temperature");
 if(maxTokens!==null&&(!Number.isInteger(maxTokens)||maxTokens<1))throw Error("Invalid max_tokens");
 if(!["audio","text","audio-only"].includes(outputMode))throw Error("Unsupported AURA output mode");
 if(!Number.isInteger(maxToolRounds)||maxToolRounds<1||maxToolRounds>5)throw Error("Invalid max tool rounds");
 const prompt=instructions+nativeToolInstructions(toolMode,tools.length>0);
 if(historyTurns!==null&&(!Number.isInteger(historyTurns)||historyTurns<0||historyTurns>1000))throw Error("历史轮数须为 0–1000 的整数");
 if(presencePenalty!==0||repetitionPenalty!==1)throw Error("AURA two-token requires neutral penalties");
 const extras={top_p:topP,top_k:topK,min_p:minP};
 for(const [key,value] of Object.entries(extras))if(value!==null&&(!Number.isFinite(value)||(key==="top_p"&&(value<=0||value>1))||(key==="top_k"&&(!Number.isInteger(value)||value< -1||value===0||value>100000))||(key==="min_p"&&(value<0||value>1))))throw Error("Invalid "+key);
 return {model,instructions:prompt,modalities:nativeModalities(outputMode),tools,...(temperature!==null?{temperature}:{}),...(maxTokens!==null?{max_response_output_tokens:maxTokens}:{}),input_audio_format:"pcm16",output_audio_format:"pcm16",sample_rate_hz:16000,audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},...policy,playback_commit_policy:"ack_only",extra_body:{auto_response:false,aura_max_tool_rounds:maxToolRounds,aura_history_turns:historyTurns,...Object.fromEntries(Object.entries(extras).filter(([,v])=>v!==null)),presence_penalty:0,repetition_penalty:1,tts_task_type:"CustomVoice",tts_speaker:speaker,tts_language:language,tts_instruct:instruct,...(toolTimeout!==null?{tool_result_timeout_s:toolTimeout}:{})}};
}

/** UI surface supported by our deployed adapters, not a claim of model training capability.
 * Keep transport/session differences inside adapters rather than duplicate settings.
 */
export function nativeUiCapabilities(key,deployment=null){
 const aura=key==="aura"&&deployment?.nativeRuntime===true;
 const cascade=key==="nativecascade";
 const api=cascade&&deployment?.llmBackend==="api";
 const turnBased=aura||cascade;
 return {turnBased,sharedAsr:turnBased,sharedPrompt:turnBased||key==="minicpm",
  bufferedPlayback:turnBased||key==="pipecat",stageMetrics:turnBased,
  sampling:turnBased,extraSampling:turnBased,localSampling:turnBased&&!api,
  overlapSelection:turnBased,historyLimit:turnBased,serverMcp:turnBased,toolMode:turnBased||key==="pipecat",
  typedInput:turnBased,outputSelection:turnBased,requiresVideo:false,fusedJudge:aura};
}
