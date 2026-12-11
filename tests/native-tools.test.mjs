import assert from "node:assert/strict";
import test from "node:test";
import {FunctionCallCollector} from "../webui/function-calls.js";
import {nativeToolInstructions} from "../webui/native-tool-mode.js";
import {nativeCascadeSession} from "../webui/backend-adapter.js";

test("native FC and ReAct share standard session.tools wire schema",()=>{
 const tools=[{type:"function",name:"lookup",parameters:{type:"object",properties:{query:{type:"string"}}}}];
 const fc=nativeCascadeSession({instructions:"机器人",tools,toolMode:"fc"});
 const react=nativeCascadeSession({instructions:"机器人",tools,toolMode:"react"});
 assert.deepEqual(fc.tools,tools);assert.deepEqual(react.tools,tools);
 assert.match(react.instructions,/ReAct/);
 assert.match(react.instructions,/function_call/);
 for(const session of [fc,react]){assert.match(session.instructions,/并发调用/);assert.match(session.instructions,/继续调用/);assert.doesNotMatch(session.instructions,/一次只调用一个/);assert.equal(session.extra_body.cascade_max_tool_rounds,5);}
 assert.equal(nativeCascadeSession({maxToolRounds:3}).extra_body.cascade_max_tool_rounds,3);
 assert.throws(()=>nativeCascadeSession({maxToolRounds:0}),/Invalid max tool rounds/);
 assert.doesNotMatch(fc.instructions,/ReAct/);
 assert.equal(fc.extra_body.auto_response,false);
 // Explicit empty array clears previously declared tools on session.update.
 const disabled=nativeCascadeSession({tools:[],toolMode:"react"});
 assert.deepEqual(disabled.tools,[]);
 assert.doesNotMatch(disabled.instructions,/ReAct/);
 assert.throws(()=>nativeToolInstructions("other",true),/Unsupported/);
});
test("function-call collector joins tool name and argument fragments",()=>{
 const c=new FunctionCallCollector();
 assert.equal(c.take({type:"response.output_item.added",response_id:"r1",item:{type:"function_call",call_id:"c1",name:"lookup"}}),null);
 assert.equal(c.take({type:"response.function_call_arguments.delta",response_id:"r1",call_id:"c1",delta:'{"query":'}),null);
 const call=c.take({type:"response.function_call_arguments.done",response_id:"r1",call_id:"c1",arguments:'{"query":"a"}'});
 assert.equal(call.item.name,"lookup");
 assert.equal(call.item.arguments,'{"query":"a"}');
 assert.equal(c.take({type:"response.output_item.done",response_id:"r1",item:{type:"function_call",call_id:"c1",name:"lookup",arguments:'{"query":"a"}'}}).item.call_id,"c1");
});
test("function-call collector does not run before complete arguments",()=>{
 const c=new FunctionCallCollector();
 assert.equal(c.take({type:"response.output_item.done",response_id:"r",item:{type:"function_call",call_id:"c",name:"lookup"}}),null);
 const result=c.take({type:"response.function_call_arguments.done",response_id:"r",call_id:"c",arguments:"{}"});
 assert.equal(result.item.arguments,"{}");
 c.reset();assert.equal(c.entries.size,0);
});
