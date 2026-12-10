import assert from "node:assert/strict";
import {test} from "node:test";
import {nativeModalities,nativeTurnPolicy,nativeInstructions,nativeHistoryItems,nativeHotPatch} from "../webui/native-session.js";
test("native modalities and overlap policy",()=>{
 assert.deepEqual(nativeModalities("audio-only"),["audio"]);
 assert.deepEqual(nativeModalities("text"),["text"]);
 assert.deepEqual(nativeTurnPolicy("barge_in_on_speech","low"),{overlap_policy:"barge_in_on_speech",turn_detection:{type:"semantic_vad",eagerness:"low",create_response:true,interrupt_response:true}});
 assert.deepEqual(nativeTurnPolicy("listen_only","low"),{overlap_policy:"listen_only",turn_detection:{type:"semantic_vad",eagerness:"low",create_response:true,interrupt_response:false}});
 assert.throws(()=>nativeModalities("video"));
 assert.throws(()=>nativeTurnPolicy("custom","auto"));
});
test("history items use standard native messages",()=>{
 let i=0;
 const items=nativeHistoryItems('[{"role":"user","content":"hello"},{"role":"assistant","content":"hi"}]',()=>String(++i));
 assert.deepEqual(items,[{id:"1",type:"message",role:"user",content:[{type:"input_text",text:"hello"}]},{id:"2",type:"message",role:"assistant",content:[{type:"output_text",text:"hi"}]}]);
 assert.throws(()=>nativeHistoryItems('[{"role":"system","content":"bad"}]',()=>"x"));
});
test("business context and safe hot patch",()=>{
 assert.match(nativeInstructions("prompt",'{"battery":85}',"zh"),/"battery":85/);
 assert.throws(()=>nativeInstructions("prompt","[]"));
 assert.deepEqual(nativeHotPatch({model:"x",instructions:"p",modalities:["audio"],temperature:0.3,tools:[],extra_body:{tts_speaker:"Serena",top_p:0.9,auto_response:false,tool_result_timeout_s:5}}),{instructions:"p",modalities:["audio"],temperature:0.3,extra_body:{tts_speaker:"Serena",top_p:0.9}});
});

test("server VAD uses only native server fields for both overlap modes",()=>{
 for(const overlap of ["listen_only","barge_in_on_speech"]){
  const policy=nativeTurnPolicy(overlap,"auto","server_vad",{threshold:0.6,prefix_padding_ms:200,silence_duration_ms:400,min_speech_duration_ms:128});
  assert.deepEqual(policy,{overlap_policy:overlap,turn_detection:{type:"server_vad",create_response:true,interrupt_response:overlap==="barge_in_on_speech",threshold:0.6,prefix_padding_ms:200,silence_duration_ms:400,min_speech_duration_ms:128}});
 }
 assert.throws(()=>nativeTurnPolicy("listen_only","auto","server_vad",{threshold:0}));
 assert.throws(()=>nativeTurnPolicy("listen_only","auto","server_vad",{silence_duration_ms:-1}));
 assert.throws(()=>nativeTurnPolicy("listen_only","auto","custom"));
});

test("custom Smart Turn is validated and isolated from server VAD",()=>{
 for(const overlap of ["listen_only","barge_in_on_speech"]){
  const smart={candidate_silence_ms:500,max_silence_ms:3000,completion_threshold:0.7};
  const policy=nativeTurnPolicy(overlap,"custom","semantic_vad",{},smart);
  assert.deepEqual(policy.turn_detection,{type:"semantic_vad",create_response:true,interrupt_response:overlap==="barge_in_on_speech",eagerness:"auto",...smart});
  assert.equal(nativeTurnPolicy(overlap,"medium","semantic_vad",{},smart).turn_detection.candidate_silence_ms,undefined);
  assert.equal(nativeTurnPolicy(overlap,"custom","server_vad",{},smart).turn_detection.completion_threshold,undefined);
 }
 assert.throws(()=>nativeTurnPolicy("listen_only","custom","semantic_vad",{},{candidate_silence_ms:500,max_silence_ms:100}));
 assert.throws(()=>nativeTurnPolicy("listen_only","custom","semantic_vad",{},{completion_threshold:0}));
 assert.throws(()=>nativeTurnPolicy("listen_only","custom","semantic_vad",{},{candidate_silence_ms:32.5}));
});
