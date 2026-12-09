// Merge native duplex function call events. The name and final arguments may
// arrive in different events (output_item.added / arguments.done / item.done).
export class FunctionCallCollector {
 constructor(){this.reset();}
 reset(){this.entries=new Map();}
 take(event){
   const type=event?.type||"";
   if(!["response.output_item.added","response.output_item.done",
       "response.function_call_arguments.delta","response.function_call_arguments.done"].includes(type))return null;
   const item=event.item||{};
   if(type.startsWith("response.output_item")&&item.type!=="function_call")return null;
   const response_id=event.response_id||event.response?.id;
   const call_id=event.call_id||item.call_id;
   if(!response_id||!call_id)return null;
   const key=response_id+":"+call_id;
   const record=this.entries.get(key)||{response_id,call_id,parts:"",arguments:undefined,name:"",done:false};
   record.name=event.name||item.name||record.name;
   if(typeof item.arguments==="string")record.arguments=item.arguments;
   if(typeof event.arguments==="string")record.arguments=event.arguments;
   if(type.endsWith(".delta")&&typeof event.delta==="string")record.parts+=event.delta;
   if(type==="response.function_call_arguments.done"){
     record.done=true;
     record.arguments??=record.parts;
   }else if(type==="response.output_item.done")record.done=true;
   this.entries.set(key,record);
   if(this.entries.size>128)this.entries.delete(this.entries.keys().next().value);
   if(!record.done||!record.name||record.arguments===undefined)return null;
   this.entries.delete(key);
   return {response_id,item:{type:"function_call",call_id,name:record.name,arguments:record.arguments}};
 }
}
