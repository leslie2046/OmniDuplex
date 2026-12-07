export class ToolLoop {
 constructor(io){this.io=io;this.reset();}
 reset(){this.cancel();this.seen=new Set();this.rounds=0;}
 cancel(){if(this.batch){for(const c of this.batch.calls)if(c.output===null)this.io.record({type:"tool.cancel",name:c.name,call_id:c.id,response_id:this.batch.id,elapsed_ms:Math.round(performance.now()-c.started)});}this.batch?.controller.abort();this.batch=null;this.follow=null;this.rounds=0;clearTimeout(this.timer);}
 get busy(){return Boolean(this.batch||this.follow);}
 takeFollowup(){const t=this.follow;this.follow=null;return t?.turn||null;}
 call(e){
   const i=e.item,id=e.response_id;
   if(!id||!i?.call_id||!i.name||this.seen.has(i.call_id)||!this.io.current(id))return;
   if(this.batch&&this.batch.id!==id)this.cancel();
   if(!this.batch)this.batch={id,controller:new AbortController(),calls:[],done:false,turn:this.io.turn(id)};
   const b=this.batch;this.seen.add(i.call_id);
   const c={id:i.call_id,name:i.name,output:null,started:performance.now()};b.calls.push(c);
   this.io.status("正在调用 "+i.name);this.io.record({type:"tool.start",name:i.name,call_id:i.call_id,response_id:id,arguments:i.arguments});
   const start=performance.now();
   Promise.resolve().then(()=>{
     if(this.rounds>=5)throw Error("Tool round limit reached");
     const args=typeof i.arguments==="string"?JSON.parse(i.arguments||"{}"):i.arguments||{};
     if(!args||typeof args!=="object"||Array.isArray(args))throw Error("Invalid arguments");
     return this.io.execute(i.name,args,b.controller.signal);
   }).catch(err=>JSON.stringify({ok:false,error:String(err.message||err)})).then(output=>{
     if(this.batch!==b)return;
     c.output=output;
     let ok=true;try{const result=JSON.parse(output);ok=result?.ok!==false&&!result?.isError;}catch{}this.io.record({type:"tool.finish",name:c.name,call_id:c.id,response_id:id,elapsed_ms:Math.round(performance.now()-start),ok,output});
     this.advance();
   });
 }
 done(e){
   const id=e.response?.id||e.response_id;
   if(!this.batch||this.batch.id!==id)return;
   if(e.response?.status!=="completed"){this.cancel();return;}
   this.batch.done=true;this.advance();
 }
 advance(){
   const b=this.batch;if(!b||!b.done||b.calls.some(c=>c.output===null))return;
   if(!this.io.current(b.id)){this.cancel();return;}
   if(!this.io.canFollow()){clearTimeout(this.timer);this.timer=setTimeout(()=>this.advance(),50);return;}
   this.batch=null;
   for(const c of b.calls)if(!this.io.send({type:"conversation.item.create",item:{type:"function_call_output",call_id:c.id,output:c.output}})){this.cancel();return;}
   if(this.rounds++>=6){this.io.status("工具轮次已达上限，请重新提问");this.cancel();return;}
   this.follow={turn:b.turn};
   this.io.status("工具结果已返回，等待模型回答");
   if(!this.io.send({type:"response.create"}))this.cancel();
 }
}
