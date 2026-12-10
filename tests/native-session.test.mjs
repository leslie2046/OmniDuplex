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
