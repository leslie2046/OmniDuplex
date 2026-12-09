export class ToolLoop {
 constructor(io){this.io=io;this.reset();}
 reset(){this.cancel();this.seen=new Set();this.rounds=0;}
 cancel(){
   const b=this.batch;
   this.batch=null;
   this.follow=null;
   this.rounds=0;
   clearTimeout(this.timer);
   for(const c of b?.calls||[]){
     if(c.settled)continue;
     c.controller.abort();
     this.record(b,c,"tool.cancel");
   }
 }
 record(batch,call,type,fields={}){
   this.io.record({
     type,name:call.name,call_id:call.id,response_id:batch.id,
     elapsed_ms:Math.round(performance.now()-call.started),...fields,
   });
 }
 settle(callId,state){
   const b=this.batch;
   const c=b?.calls.find(c=>c.id===callId);
   if(!c||c.settled)return;
   if(state==="cancelled"){this.cancel();return;}
   if(state==="timed_out"){
     c.settled=true;
     c.controller.abort();
     this.record(b,c,"tool.timeout");
     this.io.status("服务端等待工具结果超时");
   }else if(state==="accepted"&&c.output!==null){
     c.settled=true;
     let ok=true;
     try{const result=JSON.parse(c.output);ok=result?.ok!==false&&!result?.isError;}catch{}
     let timedOut=false;try{timedOut=JSON.parse(c.output)?.timed_out===true;}catch{}
     this.record(b,c,timedOut?"tool.timeout":"tool.finish",{ok,output:c.output});
   }
   this.drain();this.advance();
 }
 get busy(){return Boolean(this.batch||this.follow);}
 takeFollowup(){const t=this.follow;this.follow=null;return t?.turn||null;}
 call(e){
   const i=e.item,id=e.response_id;
   if(!id||!i?.call_id||!i.name||this.seen.has(i.call_id)||!this.io.current(id))return;
   if(this.batch&&this.batch.id!==id)this.cancel();
   if(!this.batch)this.batch={id,calls:[],done:false,turn:this.io.turn(id)};
   const b=this.batch;this.seen.add(i.call_id);
   const c={id:i.call_id,name:i.name,args:i.arguments,output:null,settled:false,running:false,controller:new AbortController(),started:performance.now()};b.calls.push(c);
   this.io.record({type:"tool.start",name:i.name,call_id:i.call_id,response_id:id,arguments:i.arguments,queued:true});
 }
 drain(){
   const b=this.batch;if(!b||!b.done)return;
   const limit=this.io.concurrency?.()||4;
   let running=b.calls.filter(c=>c.running&&!c.settled).length;
   for(const c of b.calls){if(running>=limit)break;if(c.running||c.settled)continue;running++;this.run(b,c);}
 }
 run(b,c){
   const id=b.id;c.running=true;
   this.io.status("正在调用 "+c.name);this.record(b,c,"tool.running");
   const timeout=this.io.timeoutMs?.()||30000;
   const timer=setTimeout(()=>c.controller.abort("timeout"),timeout);
   const abort=new Promise((_,reject)=>c.controller.signal.addEventListener("abort",()=>reject(Error(c.controller.signal.reason==="timeout"?"Tool execution timeout":"Tool cancelled")),{once:true}));
   Promise.race([abort,Promise.resolve().then(()=>{
     if(c.controller.signal.aborted)throw Error("Tool cancelled");
     if(this.rounds>=5)throw Error("Tool round limit reached");
     const args=typeof c.args==="string"?JSON.parse(c.args||"{}"):c.args||{};
     if(!args||typeof args!=="object"||Array.isArray(args))throw Error("Invalid arguments");
     return this.io.execute(c.name,args,c.controller.signal);
   })]).catch(err=>JSON.stringify({ok:false,error:String(err.message||err),...(c.controller.signal.reason==="timeout"?{timed_out:true}:{})})).then(output=>{
     if(this.batch!==b||c.settled)return;
     c.output=output;
     if(!this.io.current(id)||!this.io.send({type:"conversation.item.create",item:{type:"function_call_output",call_id:c.id,output}})){
       this.cancel();
       return;
     }
   }).finally(()=>clearTimeout(timer));
 }
 done(e){
   const id=e.response?.id||e.response_id;
   if(!this.batch||this.batch.id!==id)return;
   if(e.response?.status!=="completed"){this.cancel();return;}
   this.batch.done=true;this.drain();this.advance();
 }
 advance(){
   const b=this.batch;if(!b||!b.done||b.calls.some(c=>!c.settled))return;
   if(!this.io.current(b.id)){this.cancel();return;}
   if(!this.io.canFollow()){clearTimeout(this.timer);this.timer=setTimeout(()=>this.advance(),50);return;}
   this.batch=null;
   if(this.rounds++>=6){this.io.status("工具轮次已达上限，请重新提问");this.cancel();return;}
   this.follow=b;
   this.io.status("工具调用已结算，等待模型回答");
   if(!this.io.send({type:"response.create"}))this.cancel();
 }
}
