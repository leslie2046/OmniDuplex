import test from "node:test";
import {nativeTtsUpdate,nativeTtsConfirmed} from "../webui/native-session.js";
import assert from "node:assert/strict";
import {stageWaterfall} from "../webui/performance-metrics.js";
import {backendSocketUrl,nativeAuraSession,nativeCascadeSession,nativeSession,nativeUiCapabilities} from "../webui/backend-adapter.js";
test("unified AURA disables autostart without changing legacy AURA",()=>{
 const modern=new URL(backendSocketUrl("aura","http://localhost:18081",{nativeAura:true}));
 assert.equal(modern.pathname,"/v1/realtime");
 assert.equal(modern.searchParams.get("duplex"),"1");
 assert.equal(modern.searchParams.get("autostart"),"0");
 assert.equal(modern.searchParams.get("model"),"aurateam/AURA_2");
 assert.equal(new URL(backendSocketUrl("aura","http://localhost:8080")).searchParams.has("autostart"),false);
});
test("AURA uses native turn-commit session and excludes legacy interruption extras",()=>{
 const s=nativeAuraSession({instructions:"test",speaker:"Vivian",turnMode:"low",tools:[{type:"function",name:"lookup",parameters:{type:"object"}}]});
 assert.deepEqual(s.modalities,["text","audio"]);
 assert.deepEqual(s.turn_detection,{type:"semantic_vad",create_response:true,interrupt_response:true,eagerness:"low"});
 assert.equal(s.overlap_policy,"barge_in_on_speech");
 assert.equal(s.playback_commit_policy,"ack_only");
 assert.equal(s.extra_body.auto_response,false);
 assert.equal(s.extra_body.tts_speaker,"Vivian");
 assert.equal(s.tools[0].name,"lookup");
 for(const field of ["interruption_mode","interruption_early_barge_in","interruption_duration_ms","cascade_max_tool_rounds"])assert.equal(Object.hasOwn(s.extra_body,field),false);
 const vad=nativeAuraSession({turnMode:"server_vad",serverVad:{threshold:0.6,silence_duration_ms:600}});
 assert.equal(vad.turn_detection.threshold,0.6);
 assert.equal(vad.turn_detection.silence_duration_ms,600);
 assert.equal(nativeSession().extra_body.auto_response,true);
 assert.equal(nativeCascadeSession().extra_body.auto_response,false);
});

test("AURA and Cascade share custom Smart Turn parameter validation and payload",()=>{
 const smartTurn={candidate_silence_ms:400,max_silence_ms:2500,completion_threshold:0.65};
 const a=nativeAuraSession({turnMode:"custom",smartTurn});
 const c=nativeCascadeSession({eagerness:"custom",smartTurn});
 assert.deepEqual(a.turn_detection,c.turn_detection);
 assert.deepEqual(a.turn_detection,{type:"semantic_vad",create_response:true,interrupt_response:true,eagerness:"auto",...smartTurn});
 for(const invalid of [
  {...smartTurn,candidate_silence_ms:31},
  {...smartTurn,max_silence_ms:399},
  {...smartTurn,completion_threshold:0}
 ])assert.throws(()=>nativeAuraSession({turnMode:"custom",smartTurn:invalid}));
 assert.equal(Object.hasOwn(nativeAuraSession({turnMode:"high",smartTurn}).turn_detection,"candidate_silence_ms"),false);
 assert.equal(Object.hasOwn(nativeAuraSession({turnMode:"server_vad",smartTurn}).turn_detection,"completion_threshold"),false);
});

test("shared native UI exposes common controls and preserves model boundaries",()=>{
 const aura=nativeUiCapabilities("aura",{nativeRuntime:true});
 const local=nativeUiCapabilities("nativecascade",{});
 const api=nativeUiCapabilities("nativecascade",{llmBackend:"api"});
 const e2e=nativeUiCapabilities("minicpm",{});
 const legacy=nativeUiCapabilities("aura",{});
 for(const k of ["turnBased","sharedAsr","sharedPrompt","bufferedPlayback","stageMetrics","sampling","extraSampling","localSampling","overlapSelection","historyLimit","outputSelection","typedInput","serverMcp","toolMode"]){
   assert.equal(aura[k],true,k);assert.equal(local[k],true,k);if(k!=="localSampling")assert.equal(api[k],true,k);
 }
 assert.equal(api.localSampling,false);
 assert.equal(aura.requiresVideo,false);assert.equal(aura.fusedJudge,true);
 assert.equal(local.requiresVideo,false);assert.equal(local.fusedJudge,false);
 assert.equal(e2e.sharedPrompt,true);assert.equal(e2e.sharedAsr,false);assert.equal(e2e.stageMetrics,false);
 assert.equal(legacy.stageMetrics,false);assert.equal(legacy.bufferedPlayback,false);
});
test("shared AURA sampling fields omit blank values and validate configured values",()=>{
 const blank=nativeAuraSession();
 assert.equal(Object.hasOwn(blank,"temperature"),false);
 assert.equal(Object.hasOwn(blank,"max_response_output_tokens"),false);
 const configured=nativeAuraSession({temperature:0,maxTokens:513});
 assert.equal(configured.temperature,0);
 assert.equal(configured.max_response_output_tokens,513);
 assert.throws(()=>nativeAuraSession({temperature:NaN}));
 assert.throws(()=>nativeAuraSession({maxTokens:0}));
});

test("AURA performance rows follow the four-stage topology without an independent judge",()=>{
 const metrics=Object.fromEntries([0,1,2,3].map(id=>[id,{raw:{}}]));
 const chart=stageWaterfall(metrics,false,true);
 assert.deepEqual(chart.rows.map(row=>row.name),["ASR","AURA · LLM","TTS Talker","Code2Wav"]);
 assert.deepEqual(stageWaterfall(metrics,false).rows.map(row=>row.name),["ASR","LLM","TTS Talker","Code2Wav"]);
});

test("AURA text-only, listen-only, sampling and history match shared controls",()=>{
 const a=nativeAuraSession({outputMode:"text",overlap:"listen_only",temperature:0.3,maxTokens:256,topP:0.9,topK:20,minP:0.05,historyTurns:0,turnMode:"custom",smartTurn:{candidate_silence_ms:400,max_silence_ms:2500,completion_threshold:0.6}});
 assert.deepEqual(a.modalities,["text"]);
 assert.equal(a.overlap_policy,"listen_only");
 assert.equal(a.turn_detection.interrupt_response,false);
 assert.equal(a.extra_body.aura_history_turns,0);
 assert.equal(a.extra_body.top_p,0.9);
 assert.equal(a.extra_body.top_k,20);
 assert.equal(a.extra_body.min_p,0.05);
 assert.equal(a.extra_body.presence_penalty,0);
 assert.equal(a.extra_body.repetition_penalty,1);
 for(const options of [{historyTurns:-1},{historyTurns:1.2},{topP:0},{topK:0},{minP:2},{presencePenalty:0.1},{repetitionPenalty:1.1}])assert.throws(()=>nativeAuraSession(options));
 assert.equal(nativeAuraSession().extra_body.aura_history_turns,null);
});

test("AURA supports audio-only and native FC/ReAct with server-owned MCP",()=>{
 const tools=[{type:"function",name:"local_lookup",parameters:{type:"object"}},{type:"mcp",server_label:"knowledge",server_url:"https://example.invalid/mcp"}];
 const fc=nativeAuraSession({outputMode:"audio-only",tools,maxToolRounds:2,toolMode:"fc"});
 const react=nativeAuraSession({tools,maxToolRounds:2,toolMode:"react"});
 assert.deepEqual(fc.modalities,["audio"]);
 assert.deepEqual(fc.tools,tools);
 assert.deepEqual(react.tools,tools);
 assert.equal(fc.extra_body.aura_max_tool_rounds,2);
 assert.equal(react.extra_body.aura_max_tool_rounds,2);
 assert.equal(fc.instructions.includes("原生 function_call"),true);
 assert.equal(react.instructions.includes("ReAct"),true);
 assert.throws(()=>nativeAuraSession({maxToolRounds:6}));
 assert.throws(()=>nativeAuraSession({maxToolRounds:0}));
 assert.throws(()=>nativeAuraSession({toolMode:"invalid"}));
 assert.equal(nativeAuraSession({toolMode:"react",tools:[]}).instructions,"");
});

test("TTS update changes only speech settings and requires accepted parameter echo",()=>{
 const request=nativeTtsUpdate({speaker:"Vivian",language:"Auto",instruct:""},"tts-1");
 assert.deepEqual(request,{type:"session.update",event_id:"tts-1",session:{extra_body:{tts_speaker:"Vivian",tts_language:"Auto",tts_instruct:""}}});
 assert.equal(nativeTtsConfirmed({tts_parameters:request.session.extra_body},request),true);
 assert.equal(nativeTtsConfirmed({tts_parameters:{...request.session.extra_body,tts_speaker:"Ryan"}},request),false);
 assert.equal(nativeTtsConfirmed({},request),false);
 assert.throws(()=>nativeTtsUpdate({speaker:"",language:"Auto",instruct:""},"tts-2"));
 assert.throws(()=>nativeTtsUpdate({speaker:"Vivian",language:"Auto",instruct:"a".repeat(1001)},"tts-2"));
});
