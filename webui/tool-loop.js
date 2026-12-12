// Realtime function calls are executed by the client. The backend only admits results.
export class ToolLoop {
 constructor(io){this.io=io;this.reset();}
 reset(){this.cancel();this.seen=new Set();this.completed=new Set();this.turnRef=null;this.rounds=0;}
 newTurn(turn){if(turn&&turn!==this.turnRef){this.cancel();this.turnRef=turn;this.rounds=0;}}
 maxRounds(){return Math.max(1,Math.min(6,Number(this.io.maxRounds?.()||6)));}
 clearChain(){clearTimeout(this.chainTimer);this.chainTimer=null;this.deadline=null;this.chainResponse=null;}
 armChain(id){
   this.chainResponse=id;
   const timeout=Number(this.io.chainTimeoutMs?.()||0);
   if(!(timeout>0))return true;
   this.deadline??=performance.now()+timeout;
   clearTimeout(this.chainTimer);
   const remaining=this.deadline-performance.now();
   if(remaining<=0)return false;
   this.chainTimer=setTimeout(()=>this.expireChain(),remaining);
   return true;
 }
 answering(id){if(id===this.chainResponse&&!this.batch&&!this.follow){clearTimeout(this.chainTimer);this.chainTimer=null;}}
 expireChain(){
   const b=this.batch, id=this.chainResponse;
   const waitingForReply=this.follow?.sent;
   // Cancel every unsettled native ledger entry, including queued tools.
   for(const c of b?.calls||[])if(!c.settled){
     c.settled=true;c.controller.abort("timeout");this.record(b,c,"tool.timeout",{error:"Tool chain timeout"});
     if(this.io.nativeProtocol?.())this.io.send({type:"function_call.cancel",call_id:c.id,reason:"failed"});
   }
   this.cancel();
   if(!waitingForReply&&id&&this.io.current(id))this.io.send({type:"response.cancel",response_id:id});
   this.io.status("工具调用链总超时");
 }
 cancel(){
   const b=this.batch;this.batch=null;this.follow=null;
   clearTimeout(this.timer);this.clearChain();
   for(const c of b?.calls||[]){
     if(c.settled)continue;
     c.controller.abort("cancelled");
     this.record(b,c,"tool.cancel");
   }
 }
 record(batch,call,type,fields={}){
   this.io.record({type,name:call.name,call_id:call.id,response_id:batch.id,
     elapsed_ms:Math.round(performance.now()-call.started),...fields});
 }
 settle(callId,state,output){
   const b=this.batch,c=b?.calls.find(c=>c.id===callId);
   if(!c||c.settled)return;
   if(state==="timed_out"||state==="cancelled"){
     c.settled=true;b.failed=true;c.controller.abort(state);
     this.record(b,c,state==="timed_out"?"tool.timeout":"tool.cancel");
     this.io.status(state==="timed_out"?"服务端等待工具结果超时":"工具调用已取消");
   }else if(state==="accepted"){
     if(c.remote&&typeof output==='string')c.output=output;
     if(c.output===null&&!c.remote)return;
     c.settled=true;
     let ok=true;try{const result=JSON.parse(c.output);ok=result?.ok!==false&&!result?.isError;}catch{}
     this.record(b,c,"tool.finish",{ok,output:c.output});
   }else return;
   this.drain();this.advance();
 }
 get busy(){return Boolean(this.batch||this.follow);}
 cancelAutomaticFollowup(){
   if(this.follow?.automatic)this.cancel();
 }
 takeFollowup(id,inputId){
   const pending=this.follow;
   if(!pending)return null;
   if(!pending.sent||(pending.automatic&&inputId&&pending.turn?.id&&inputId!==pending.turn.id)){
     this.cancel();
     return null;
   }
   this.follow=null;
   clearTimeout(this.timer);
   if(id&&!this.armChain(id))this.expireChain();
   return pending.turn||null;
 }
 call(e){
   const i=e.item,id=e.response_id;
   if(!id||!i?.call_id||!i.name||this.seen.has(i.call_id)||!this.io.current(id))return;
   if(this.batch&&this.batch.id!==id)this.cancel();
   if(!this.batch)this.batch={id,calls:[],done:this.completed.has(id),turn:this.io.turn(id),failed:false};
   const b=this.batch;this.seen.add(i.call_id);
   const c={id:i.call_id,name:i.name,args:i.arguments,output:null,settled:false,running:false,
     controller:new AbortController(),started:performance.now(),remote:Boolean(this.io.serverOwned?.(i.name))};
   b.calls.push(c);
   this.io.record({type:"tool.start",name:i.name,call_id:i.call_id,response_id:id,arguments:i.arguments,queued:true});
   // The official duplex protocol accepts a result as soon as a call is published.
   // Start execution now, including when response.done arrives after the tool call.
   if(!this.armChain(id)){this.expireChain();return;}
   this.drain();
 }
 drain(){
   const b=this.batch;if(!b)return;
   const limit=Math.max(1,Math.min(8,Number(this.io.concurrency?.()||4)));
   let running=b.calls.filter(c=>c.running&&!c.settled).length;
   for(const c of b.calls){if(running>=limit)break;if(c.running||c.settled)continue;if(c.remote){c.running=true;this.record(b,c,'tool.running');continue;}running++;this.run(b,c);}
 }
 run(b,c){
   c.running=true;this.io.status("正在调用 "+c.name);this.record(b,c,"tool.running");
   const timeout=Math.max(1000,Number(this.io.timeoutMs?.()||30000));
   const timer=setTimeout(()=>c.controller.abort("timeout"),timeout);
   const abort=new Promise((_,reject)=>c.controller.signal.addEventListener("abort",()=>reject(Error(c.controller.signal.reason==="timeout"?"Tool execution timeout":"Tool cancelled")),{once:true}));
   const execute=Promise.resolve().then(()=>{
     if(c.controller.signal.aborted)throw Error("Tool cancelled");
     if(this.rounds>=this.maxRounds())throw Error("Tool round limit reached");
     const args=typeof c.args==="string"?JSON.parse(c.args||"{}"):c.args||{};
     if(!args||typeof args!=="object"||Array.isArray(args))throw Error("Invalid arguments");
     return this.io.execute(c.name,args,c.controller.signal);
   });
   Promise.race([abort,execute]).then(result=>{
     if(typeof result!=="string")return JSON.stringify(result);
     return result;
   }).then(output=>{
     if(this.batch!==b||c.settled)return;
     c.output=output;
     if(!this.io.current(b.id)||!this.io.send({type:"conversation.item.create",item:{type:"function_call_output",call_id:c.id,output}}))this.cancel();
   }).catch(err=>{
     if(this.batch!==b||c.settled)return;
     const message=String(err?.message||err);
     if(this.io.nativeProtocol?.()){
       // Native duplex contract: report execution failures by cancellation,
       // never disguise an error as a successful function_call_output.
       c.settled=true;b.failed=true;
       this.record(b,c,c.controller.signal.reason==="timeout"?"tool.timeout":"tool.finish",{ok:false,error:message});
       if(!this.io.send({type:"function_call.cancel",call_id:c.id,reason:"failed"}))this.cancel();
       this.drain();this.advance();
     }else{
       const output=JSON.stringify({ok:false,error:message,...(c.controller.signal.reason==="timeout"?{timed_out:true}:{})});
       c.output=output;
       if(!this.io.current(b.id)||!this.io.send({type:"conversation.item.create",item:{type:"function_call_output",call_id:c.id,output}}))this.cancel();
     }
   }).finally(()=>clearTimeout(timer));
 }
 done(e){
   const id=e.response?.id||e.response_id;
   if(!id)return;
   if(e.response?.status!=="completed"){
     if(this.batch?.id===id)this.cancel();
     return;
   }
   this.completed.add(id);
   if(this.completed.size>128)this.completed.delete(this.completed.values().next().value);
   if(!this.batch||this.batch.id!==id){if(this.chainResponse===id&&!this.follow)this.clearChain();return;}
   this.batch.done=true;this.drain();this.advance();
 }
 advance(){
   const b=this.batch;if(!b||!b.done||b.calls.some(c=>!c.settled))return;
   if(!this.io.current(b.id)){this.cancel();return;}
   this.batch=null;
   if(b.failed){this.clearChain();this.io.status("工具调用失败或超时，本轮已停止自动续答");return;}
   if(this.rounds++>=this.maxRounds()){this.clearChain();this.io.status("工具轮次已达上限，请重新提问");return;}
   const continuation=this.io.continuation?.()||"client_response_create";
   if(continuation==="automatic"){
     this.follow=b;
     b.automatic=true;
     b.sent=true;
     if(!this.chainTimer)this.timer=setTimeout(()=>this.expireChain(),120000);
     this.io.status("工具结果已接受，模型将自动继续");
     return;
   }
   if(continuation!=="client_response_create"){
     this.clearChain();this.io.status("服务端未声明支持工具续答："+continuation);return;
   }
   this.follow=b;b.sent=false;
   const follow=()=>{
     if(this.follow!==b||b.sent)return;
     if(!this.io.current(b.id)){this.cancel();return;}
     if(!this.io.canFollow()){clearTimeout(this.timer);this.timer=setTimeout(follow,50);return;}
     this.io.status("工具调用已结算，等待模型回答");
     b.sent=true;
     if(!this.io.send({type:"response.create"}))this.cancel();
   };
   follow();
 }
}
