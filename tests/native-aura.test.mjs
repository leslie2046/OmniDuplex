import test from "node:test";
import assert from "node:assert/strict";
import {backendSocketUrl,nativeAuraSession,nativeCascadeSession,nativeSession} from "../webui/backend-adapter.js";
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
