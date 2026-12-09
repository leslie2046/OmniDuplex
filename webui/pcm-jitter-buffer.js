// Per-response PCM prebuffer; audio duration, not wall-clock delay, gates playback.
export class PcmJitterBuffer {
 constructor(io){this.io=io;this.states=new Map();this.adaptiveMs=0;}
 get busy(){return [...this.states.values()].some(s=>s.chunks.length>0);}
 has(id){return this.states.has(id);}
 get first(){return this.states.keys().next().value;}
 start(id){
   if(this.states.has(id))return;
   const cfg=this.io.config();
   this.states.set(id,{id,cfg,chunks:[],queuedMs:0,target:cfg.adaptive?Math.min(600,Math.max(cfg.initial,this.adaptiveMs)):cfg.initial,started:false,done:false,timer:null,lastArrival:null,firstArrival:null,gapStart:null,intervals:[],underruns:0,gapMs:0,initialMs:null,waitMs:null,scheduledEnd:null});
 }
 append(id,chunk,ms){
   this.start(id);const s=this.states.get(id);if(s.done||!Number.isFinite(ms)||ms<=0)return;
   const now=this.io.wall();
   if(s.lastArrival!==null){s.intervals.push(Math.max(0,now-s.lastArrival));if(s.intervals.length>2048)s.intervals.shift();}
   s.lastArrival=now;if(s.firstArrival===null)s.firstArrival=now;
   // Only count starvation after previously scheduled audio really ran out.
   if(s.started&&s.gapStart===null&&s.scheduledEnd!==null&&this.io.clock()>s.scheduledEnd+.005){
     s.gapStart=s.scheduledEnd;s.underruns++;
     s.target=s.cfg.adaptive?Math.min(600,Math.max(s.cfg.rebuffer,s.target+80)):s.cfg.rebuffer;
     if(s.cfg.adaptive)this.adaptiveMs=Math.max(this.adaptiveMs,s.target);
   }
   s.chunks.push(chunk);s.queuedMs+=ms;
   this.drain(s);
 }
 drain(s,force=false){
   if(!s.chunks.length)return;
   const buffering=!s.started||s.gapStart!==null;
   if(buffering&&!force&&!s.done&&s.queuedMs<s.target){
     if(s.timer===null)s.timer=this.io.setTimer(()=>{s.timer=null;if(this.states.get(s.id)===s)this.drain(s,true);},s.cfg.maxWait);
     return;
   }
   if(s.timer!==null){this.io.clearTimer(s.timer);s.timer=null;}
   const chunks=s.chunks;s.chunks=[];
   if(!s.started){s.initialMs=s.queuedMs;s.waitMs=Math.max(0,this.io.wall()-s.firstArrival);}
   s.queuedMs=0;
   for(const chunk of chunks){
     const timing=this.io.play(chunk);
     if(!timing)continue;
     if(s.gapStart!==null){s.gapMs+=Math.max(0,(timing.start-s.gapStart)*1000);s.gapStart=null;}
     s.scheduledEnd=timing.end;s.started=true;
   }
   this.report(s);
 }
 report(s){
   const sorted=[...s.intervals].sort((a,b)=>a-b);
   this.io.report(s.id,{initial_buffer_ms:s.initialMs,initial_wait_ms:s.waitMs,underrun_count:s.underruns,underrun_ms:s.gapMs,chunk_interval_p95_ms:sorted.length?sorted[Math.ceil(sorted.length*.95)-1]:null,target_ms:s.target});
 }
 finish(id){
   const s=this.states.get(id);if(!s)return;s.done=true;this.drain(s,true);
   if(s.timer!==null)this.io.clearTimer(s.timer);
   this.report(s);this.states.delete(id);
   if(s.cfg.adaptive&&s.underruns===0&&s.started)this.adaptiveMs=Math.max(s.cfg.initial,this.adaptiveMs-20);
 }
 discard(ids){
   for(const [id,s] of this.states){if(ids&&!ids.has(id))continue;if(s.timer!==null)this.io.clearTimer(s.timer);this.states.delete(id);}
 }
 clear(){this.discard();this.adaptiveMs=0;}
}
