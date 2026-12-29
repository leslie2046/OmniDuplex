import test from "node:test";
import {nativeTtsUpdate,nativeTtsConfirmed} from "../webui/native-session.js";
import assert from "node:assert/strict";
import {nativeCascadeSession,nativeUiCapabilities} from "../webui/backend-adapter.js";
test("native Cascade preserves custom Smart Turn parameter validation and payload",()=>{
 const smartTurn={candidate_silence_ms:400,max_silence_ms:2500,completion_threshold:0.65};
 const c=nativeCascadeSession({eagerness:"custom",smartTurn});
 assert.deepEqual(c.turn_detection,{type:"semantic_vad",create_response:true,interrupt_response:true,eagerness:"auto",...smartTurn});
 for(const invalid of [{...smartTurn,candidate_silence_ms:31},{...smartTurn,max_silence_ms:399},{...smartTurn,completion_threshold:0}])
   assert.throws(()=>nativeCascadeSession({eagerness:"custom",smartTurn:invalid}));
 assert.equal(Object.hasOwn(nativeCascadeSession({eagerness:"high",smartTurn}).turn_detection,"candidate_silence_ms"),false);
 assert.equal(Object.hasOwn(nativeCascadeSession({turnDetection:"server_vad",smartTurn}).turn_detection,"completion_threshold"),false);
});

test("native UI exposes Cascade controls and preserves MiniCPM-o model boundaries",()=>{
 const local=nativeUiCapabilities("nativecascade",{});
 const api=nativeUiCapabilities("nativecascade",{llmBackend:"api"});
 const e2e=nativeUiCapabilities("minicpm",{});
 for(const k of ["turnBased","sharedAsr","sharedPrompt","bufferedPlayback","stageMetrics","sampling","extraSampling","localSampling","overlapSelection","historyLimit","outputSelection","typedInput","serverMcp","toolMode"]){
   assert.equal(local[k],true,k);if(k!=="localSampling")assert.equal(api[k],true,k);
 }
 assert.equal(api.localSampling,false);
 assert.equal(local.requiresVideo,false);
 assert.equal(e2e.sharedPrompt,true);assert.equal(e2e.sharedAsr,false);assert.equal(e2e.stageMetrics,false);
});

test("native Cascade sampling and history preserve unset values and reject invalid parameters",()=>{
 const a=nativeCascadeSession({outputMode:"text",overlap:"listen_only",temperature:0,maxTokens:256,topP:0.9,topK:20,minP:0.05,historyTurns:0,eagerness:"custom",smartTurn:{candidate_silence_ms:400,max_silence_ms:2500,completion_threshold:0.6}});
 assert.deepEqual(a.modalities,["text"]);
 assert.equal(a.overlap_policy,"listen_only");
 assert.equal(a.turn_detection.interrupt_response,false);
 assert.equal(a.extra_body.cascade_history_turns,0);
 assert.equal(a.extra_body.top_p,0.9);
 assert.equal(a.extra_body.top_k,20);
 assert.equal(a.extra_body.min_p,0.05);
 for(const options of [{historyTurns:-1},{historyTurns:1.2},{topP:0},{topK:0},{minP:2},{temperature:NaN},{maxTokens:0}])assert.throws(()=>nativeCascadeSession(options));
 assert.equal(Object.hasOwn(nativeCascadeSession().extra_body,"cascade_history_turns"),false);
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
