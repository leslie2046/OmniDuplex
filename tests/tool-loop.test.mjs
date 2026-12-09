import assert from "node:assert/strict";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {ToolLoop} from "../webui/tool-loop.js";

function setup(options={}){
 const sent=[],records=[],pending={};
 const loop=new ToolLoop({send:e=>Boolean(sent.push(e)),current:id=>id==="resp",canFollow:()=>true,
   turn:()=>options.turn||"turn",status:()=>{},record:x=>records.push(x),
   concurrency:()=>2,timeoutMs:()=>30000,nativeProtocol:()=>!!options.native,
   continuation:()=>options.continuation||"client_response_create",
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
test("automatic native continuation does not send response.create",async()=>{
 const {loop,sent,pending}=setup({native:true,continuation:"automatic"});
 loop.call({response_id:"resp",item:{call_id:"c1",name:"lookup",arguments:"{}"}});
 await setImmediate();pending.lookup.resolve("{}");await setImmediate();loop.done({response:{id:"resp",status:"completed"}});loop.settle("c1","accepted");
 assert.deepEqual(sent.map(e=>e.type),["conversation.item.create"]);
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
