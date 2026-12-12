import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const app=readFileSync(new URL("../webui/app.js",import.meta.url),"utf8");
const handler=app.match(/^function stopPlayback\(\)\{[\s\S]*?^\}/m)?.[0];
const binding=app.match(/\$\("stop"\)\.onclick=[^;]+;/)?.[0];
assert.ok(handler&&binding);

function clickStop({pending=false,playing=false,tools=false,isNative=true,textPending=null,alreadyStopped=false}={}){
 const button={};
 const actions=[];
 runInNewContext(handler+"\n"+binding+"\n$().onclick();",{
   $:()=>button,
   native:()=>isNative,
   responseId:"resp_1",
   responsePending:pending,
   playbackBusy:()=>playing,
   toolLoop:{busy:tools},
   retired:new Set(alreadyStopped?["resp_1"]:[]),
   textPending,
   interruptPlayback:reason=>actions.push(reason),
   send:event=>actions.push({...event}),
 });
 return actions;
}

test("native stop clears both active generation and audio queued after response.done",()=>{
 const expected=["manual_stop",{type:"output_audio_buffer.clear",response_id:"resp_1"}];
 assert.deepEqual(clickStop({pending:true}),expected);
 assert.deepEqual(clickStop({playing:true}),expected);
 assert.deepEqual(clickStop({tools:true}),expected);
});

test("native stop is a no-op once playback and generation have ended",()=>{
 assert.deepEqual(clickStop(),[]);
 assert.deepEqual(clickStop({alreadyStopped:true}),[]);
});

test("stop preserves the server-selected response when a new text turn has no response ID",()=>{
 assert.deepEqual(clickStop({pending:true,textPending:{response:null}}),[
   "manual_stop",{type:"output_audio_buffer.clear"},
 ]);
});

test("other backends continue to receive an unscoped buffer clear",()=>{
 assert.deepEqual(clickStop({isNative:false,playing:true}),[
   "manual_stop",{type:"output_audio_buffer.clear"},
 ]);
});
