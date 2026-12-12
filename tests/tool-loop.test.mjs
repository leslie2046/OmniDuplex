import assert from "node:assert/strict";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
import {ToolLoop} from "../webui/tool-loop.js";

function setup(options={}){
 const sent=[],records=[],pending={};
 const loop=new ToolLoop({send:e=>Boolean(sent.push(e)),current:id=>id==="resp",canFollow:()=>true,
   turn:()=>options.turn||"turn",status:()=>{},record:x=>records.push(x),
   concurrency:()=>2,timeoutMs:()=>30000,nativeProtocol:()=>!!options.native,
   continuation:()=>options.continuation||"client_response_create",
   serverOwned:()=>!!options.serverOwned,
   execute:(name,args,signal)=>new Promise((resolve,reject)=>{pending[name]={resolve,reject,signal};})});
 return {loop,sent,records,pending};
}
test("execute before response.done, wait for all native acknowledgements",async()=>{
 const {loop,sent,records,pending}=setup();
 for(const name of ["slow","fast"])loop.call({response_id:"resp",item:{call_id:name,name,arguments:"{}"}});
 await setImmediate();
 pending.fast.resolve('{"ok":true}');await setImmediate();
 assert.deepEqual(sent.map(e=>e.item?.call_id),["fast"]);
 loop.done({response:{id:"resp",status:"completed"}});
 loop.settle("slow","timed_out");
 assert.equal(pending.slow.signal.aborted,true);
 loop.settle("fast","accepted");
 assert.equal(sent.some(e=>e.type==="response.create"),false,"no follow-up after one failed tool");
 assert.equal(records.at(-1).type,"tool.finish");
});
test("acknowledged batch continues exactly once",async()=>{
 const {loop,sent,pending}=setup();
 loop.call({response_id:"resp",item:{call_id:"c1",name:"lookup",arguments:"{}"}});
 await setImmediate();pending.lookup.resolve('{"ok":true}');await setImmediate();
 loop.done({response:{id:"resp",status:"completed"}});
 loop.settle("c1","accepted");loop.settle("c1","accepted");
 assert.deepEqual(sent.map(e=>e.type),["conversation.item.create","response.create"]);
 assert.equal(loop.takeFollowup(),"turn");
});
test("response.done may arrive before call event",async()=>{
 const {loop,sent,pending}=setup();
 loop.done({response:{id:"resp",status:"completed"}});
 loop.call({response_id:"resp",item:{call_id:"c1",name:"lookup",arguments:"{}"}});
 await setImmediate();pending.lookup.resolve("{}");await setImmediate();loop.settle("c1","accepted");
 assert.equal(sent.at(-1).type,"response.create");
});
test("automatic native continuation waits for the server and keeps the original turn",async()=>{
 const {loop,sent,pending}=setup({native:true,continuation:"automatic"});
 loop.call({response_id:"resp",item:{call_id:"c1",name:"lookup",arguments:"{}"}});
 await setImmediate();pending.lookup.resolve("{}");await setImmediate();loop.done({response:{id:"resp",status:"completed"}});loop.settle("c1","accepted");
 assert.deepEqual(sent.map(e=>e.type),["conversation.item.create"]);
 assert.equal(loop.busy,true);
 assert.equal(loop.takeFollowup("next-response"),"turn");
 assert.equal(loop.busy,false);
});

function settleRemoteBatch(loop){
 loop.call({response_id:"resp",item:{call_id:"c1",name:"mcp__lookup",arguments:"{}"}});
 loop.done({response:{id:"resp",status:"completed"}});
 loop.settle("c1","accepted","{}");
}

function appFunctions(...names){
 const app=readFileSync(new URL("../webui/app.js",import.meta.url),"utf8");
 return names.map(name=>{
   const definition=app.match(new RegExp("^function "+name+"\\([^\\n]*\\)\\{\\n[\\s\\S]*?^\\}|^function "+name+"\\([^\\n]*\\)\\{[^\\n]*\\}$","m"))?.[0];
   assert.ok(definition,name);
   return definition;
 }).join("\n");
}

test("a server MCP reply closes the original text turn without creating a voice turn",()=>{
 const turn={id:"typed-input",typed:true,response:"resp",finished:false,latency:{}};
 const {loop,sent}=setup({native:true,continuation:"automatic",serverOwned:true,turn});
 loop.call({response_id:"resp",item:{call_id:"c1",name:"mcp__lookup",arguments:"{}"}});
 const chatResponses=new Map([["resp",turn]]);
 runInNewContext(appFunctions("chatBindResponse","finishText","receive")+`
   let responseId="resp";
   let responsePending=true;
   let textPending={turn,response:"resp"};
   const beginResponse=e=>Boolean(responseId=eventId(e));
   const currentEvent=e=>eventId(e)===responseId;
   receive({type:"response.done",response:{id:"resp",status:"completed"}});
   assert.ok(textPending);
   receive({type:"duplex.function_call.settled",event:{call_id:"c1",state:"accepted"}});
   receive({type:"input_audio_buffer.committed"});
   receive({type:"response.created",response:{id:"mcp-reply"}});
   assert.equal(textPending.response,"mcp-reply");
   receive({type:"response.output_text.delta",response_id:"mcp-reply",delta:"最终回复"});
   receive({type:"response.done",response:{id:"mcp-reply",status:"completed"}});
   assert.equal(textPending,null);
 `,{
   assert,turn,chatResponses,chatTurns:[turn],toolLoop:loop,visionAwait:null,visionResponses:new Map(),
   nativeCommitted:[],voicePending:false,retired:new Set(),sessionConfigured:true,
   performance,eventId:e=>e.response_id||e.response?.id,chatInputId:e=>e.item_id,
   nativeCascade:()=>true,native:()=>true,cascade:()=>false,playbackBusy:()=>false,
   $:()=>({value:"text"}),bindNativeEndpoint:()=>{},renderTurnLatency:()=>{},
   clearTimeout:()=>{},setTimeout:()=>Symbol("timer"),chatNewTurn:()=>assert.fail("Unexpected voice turn"),
   setPhase:()=>{},log:()=>{},callCollector:{take:()=>null},finishVision:()=>{},
   syncTextControls:()=>{},chatFinish:id=>{chatResponses.get(id).finished=true;},
   responseAudio:{finish:()=>{}},releaseOutputGain:()=>{},
   chatDelta:e=>{chatResponses.get(e.response_id).reply=e.delta;},
 });
 assert.equal(chatResponses.get("mcp-reply"),turn);
 assert.equal(turn.reply,"最终回复");
 assert.equal(turn.finished,true);
 assert.deepEqual(sent,[]);
});

test("a delayed reply can finish the outstanding text question after the tool wait expires",()=>{
 const turn={id:"typed-input",typed:true,response:"resp"};
 const textPending={turn,response:"resp"};
 const chatResponses=new Map([["resp",turn]]);
 runInNewContext(appFunctions("chatBindResponse")+'\nchatBindResponse({response:{id:"late-reply"}});',{
   chatResponses,chatTurns:[turn],visionAwait:null,textPending,
   nativeCascade:()=>true,cascade:()=>false,native:()=>true,eventId:e=>e.response.id,
   toolLoop:{takeFollowup:()=>null,newTurn:()=>{}},
   $:()=>({value:"text"}),bindNativeEndpoint:()=>{},renderTurnLatency:()=>{},
   clearTimeout:()=>{},setTimeout:()=>Symbol("timer"),chatNewTurn:()=>assert.fail("Unexpected new turn"),
 });
 assert.equal(chatResponses.get("late-reply"),turn);
 assert.equal(textPending.response,"late-reply");
});

test("an unassociated response in text-only mode renders as an assistant reply",()=>{
 const chatResponses=new Map();
 runInNewContext(appFunctions("chatBindResponse")+'\nchatBindResponse({response:{id:"reply"}});',{
   chatResponses,chatTurns:[],nativeCommitted:[],visionAwait:null,textPending:null,
   nativeCascade:()=>true,cascade:()=>false,native:()=>true,eventId:e=>e.response.id,
   toolLoop:{takeFollowup:()=>null,newTurn:()=>{}},
   $:id=>{assert.equal(id,"cascadeInputMode");return {value:"text"};},
   bindNativeEndpoint:()=>{},renderTurnLatency:()=>{},
   chatNewTurn:(_event,_visual,_receivedAt,{assistantOnly})=>({assistantOnly}),
 });
 assert.equal(chatResponses.get("reply").assistantOnly,true);
});

test("a fresh input discards the pending server MCP continuation",()=>{
 const options={native:true,continuation:"automatic",serverOwned:true,turn:{id:"previous-input"}};
 const first=setup(options).loop;
 settleRemoteBatch(first);
 assert.equal(first.takeFollowup("new-response","new-input"),null);
 assert.equal(first.busy,false);
 const second=setup(options).loop;
 settleRemoteBatch(second);
 second.cancelAutomaticFollowup();
 assert.equal(second.takeFollowup("new-response"),null);
 assert.equal(second.busy,false);
});

test("a missing server MCP reply times out without cancelling the finished response",()=>{
 const {loop,sent}=setup({native:true,continuation:"automatic",serverOwned:true});
 settleRemoteBatch(loop);
 loop.expireChain();
 assert.equal(loop.busy,false);
 assert.deepEqual(sent,[]);
});
test("failed native tool uses function_call.cancel instead of fabricated output",async()=>{
 const {loop,sent,pending}=setup({native:true});
 loop.call({response_id:"resp",item:{call_id:"c1",name:"lookup",arguments:"{}"}});
 await setImmediate();pending.lookup.reject(Error("unavailable"));await setImmediate();
 loop.done({response:{id:"resp",status:"completed"}});
 assert.deepEqual(sent,[{type:"function_call.cancel",call_id:"c1",reason:"failed"}]);
});
test("round counter is reset for a fresh user turn",()=>{
 const {loop}=setup();loop.newTurn({id:"1"});loop.rounds=4;loop.newTurn({id:"2"});assert.equal(loop.rounds,0);
});

test("successive batches share one user turn and execute independent tools concurrently",async()=>{
 const sent=[],pending=new Map(),turn={id:"u"};let rid="r1";
 const loop=new ToolLoop({send:e=>Boolean(sent.push(e)),current:id=>id===rid,canFollow:()=>true,
   turn:()=>turn,status:()=>{},record:()=>{},concurrency:()=>2,maxRounds:()=>2,
   execute:(name,args,signal)=>new Promise(resolve=>pending.set(name,{resolve,signal}))});
 loop.newTurn(turn);
 const call=(name)=>loop.call({response_id:rid,item:{call_id:name,name,arguments:"{}"}});
 const finish=()=>loop.done({response:{id:rid,status:"completed"}});
 call("weather");call("oil");call("third");await setImmediate();
 assert.deepEqual([...pending.keys()],["weather","oil"]);
 pending.get("oil").resolve("{}");await setImmediate();loop.settle("oil","accepted");
 await setImmediate();assert.ok(pending.has("third"));
 finish();pending.get("third").resolve("{}");pending.get("weather").resolve("{}");await setImmediate();
 loop.settle("third","accepted");assert.equal(sent.filter(e=>e.type==="response.create").length,0);
 loop.settle("weather","accepted");assert.equal(sent.filter(e=>e.type==="response.create").length,1);
 rid="r2";assert.equal(loop.takeFollowup(rid),turn);call("dependent");await setImmediate();
 pending.get("dependent").resolve("{}");await setImmediate();finish();loop.settle("dependent","accepted");
 assert.equal(sent.filter(e=>e.type==="response.create").length,2,"last tool batch still gets final model response");
 rid="r3";assert.equal(loop.takeFollowup(rid),turn);finish();
 assert.equal(loop.rounds,2);assert.equal(loop.busy,false);
});
test("new response cannot consume a followup that has not been sent",async()=>{
 const {loop,sent,pending}=setup();loop.io.canFollow=()=>false;
 loop.call({response_id:"resp",item:{call_id:"c1",name:"lookup",arguments:"{}"}});
 await setImmediate();pending.lookup.resolve("{}");await setImmediate();
 loop.done({response:{id:"resp",status:"completed"}});loop.settle("c1","accepted");
 assert.equal(loop.takeFollowup("new"),null);
 assert.equal(sent.some(e=>e.type==="response.create"),false);assert.equal(loop.busy,false);
});
test("chain expiry cancels both running and queued calls and ignores late results",async()=>{
 const {loop,sent,pending,records}=setup({native:true});loop.io.concurrency=()=>1;loop.io.chainTimeoutMs=()=>10000;
 for(const name of ["a","b"])loop.call({response_id:"resp",item:{call_id:name,name,arguments:"{}"}});
 await setImmediate();loop.expireChain();
 assert.equal(pending.a.signal.aborted,true);assert.equal(pending.b,undefined);
 assert.deepEqual(sent.filter(e=>e.type==="function_call.cancel").map(e=>e.call_id),["a","b"]);
 assert.equal(records.filter(e=>e.type==="tool.timeout").length,2);
 pending.a.resolve("{}");await setImmediate();assert.equal(sent.some(e=>e.type==="conversation.item.create"),false);
 assert.equal(loop.busy,false);
});
