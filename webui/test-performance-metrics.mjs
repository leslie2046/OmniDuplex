import assert from "node:assert/strict";
import {test} from "node:test";
import {mergeStageObservations,pcmDurationMs,timelinePoints,clientWaterfall,latencyWaterfall,stageWaterfall,combinedWaterfall} from "./performance-metrics.js";
test("later TTS reports never overwrite first observed metric",()=>{
 const a=mergeStageObservations({},{"3":{serving_time_to_first_output_ms:500,stage_gen_time_ms:800}});
 const b=mergeStageObservations(a,{"3":{serving_time_to_first_output_ms:5628,stage_gen_time_ms:8944}});
 assert.equal(b[3].firstObservedMs,500);assert.equal(b[3].latestObservedMs,5628);assert.equal(b[3].latestGenMs,8944);assert.equal(b[3].changed,true);
 assert.equal(a[3].latestObservedMs,500);
});
test("missing and invalid metrics remain missing",()=>{const a=mergeStageObservations({},{"4":{serving_time_to_first_output_ms:-1}});assert.equal(a[4].firstObservedMs,null);assert.equal(a[4].latestGenMs,null);});
test("PCM duration accounts for padding and rate",()=>{assert.equal(pcmDurationMs(Buffer.alloc(48000).toString("base64")),1000);assert.equal(pcmDurationMs("AAA=",16000),0.0625);assert.equal(pcmDurationMs("AA=="),null);assert.equal(pcmDurationMs("bad!"),null);});
test("timeline uses only known same-clock points",()=>{const p=timelinePoints({speechEndAt:100,endpointAt:180,startedAt:200,textAt:307,audioAt:1607,playAt:1624,lastAudioAt:null});assert.deepEqual(p.map(x=>x.ms),[0,80,100,207,1507,1524]);assert.deepEqual(timelinePoints({}),[]);});

test("waterfall preserves overlapping intervals and true offsets",()=>{
 const c=clientWaterfall({speechEndAt:100,endpointAt:887,startedAt:970,textAt:1090,audioAt:1444,playAt:1444,lastAudioAt:1920});
 assert.deepEqual(c.rows.map(r=>[r.start,r.end]),[[0,787],[787,870],[870,990],[870,1344],[1344,1344],[1344,1820]]);
 assert.ok(c.scale>=1820);assert.equal(c.estimatedOrigin,true);
});
test("waterfall fallback and unknown or reversed points",()=>{
 const c=clientWaterfall({endpointAt:100,startedAt:180,audioAt:300,playAt:290});
 assert.equal(c.originLabel,"轮次结束事件");assert.equal(c.rows[0].start,null);assert.equal(c.rows[4].end,null);assert.equal(c.rows[5].end,null);
 const typed=clientWaterfall({startedAt:0,textAt:25},true);
 assert.equal(typed.rows.length,4);assert.equal(typed.rows[0].end,25);
 assert.equal(clientWaterfall({}).available,false);
});

test("headline latency intervals share client origin but preserve ASR start",()=>{
 const c=latencyWaterfall({speechEndAt:100,startedAt:1036,textAt:1133,audioAt:1722});
 assert.deepEqual(c.rows.map(r=>[r.start,r.end]),[[936,1033],[936,1622],[0,1033],[0,1622]]);
 assert.equal(latencyWaterfall({startedAt:10,textAt:20}).rows[2].end,null);
 assert.equal(latencyWaterfall({startedAt:10,textAt:20},true).rows[2].end,10);
});
test("stage waterfall preserves request offsets and never uses upstream fallback",()=>{
 const c=stageWaterfall({"0":{raw:{omni_observed_submit_ms:0,omni_observed_first_ms:63,omni_observed_finish_ms:63}},"3":{raw:{serving_time_to_first_output_ms:1893}},"4":{raw:{omni_observed_submit_ms:1,omni_observed_first_ms:746,omni_observed_last_ms:2772}}},true);
 assert.equal(c.rows[0].end,63);assert.equal(c.rows[3].start,null);assert.equal(c.rows[4].start,1);assert.equal(c.rows[4].end,2772);assert.equal(c.rows[4].complete,false);
 assert.equal(stageWaterfall({},false).rows[1].name,"LLM");
});

test("combined waterfall shares integer scale without shifting independent origins",()=>{
 const c=combinedWaterfall({speechEndAt:100,startedAt:900,textAt:980,audioAt:1367,judge:true,nativeStageMetrics:new Map([["r",{"0":{raw:{omni_observed_submit_ms:0,omni_observed_first_ms:68.4,omni_observed_finish_ms:68.4}}}]])});
 assert.equal(c.stages[0].rows[0].start,0);
 assert.equal(c.stages[0].rows[0].first,68.4);
 assert.equal(c.latency.rows[0].start,800);
 assert.equal(c.latency.rows[3].end,1267);
 assert.ok(c.scale>=1267);assert.ok(Number.isInteger(c.step));
 assert.ok(Number.isInteger(combinedWaterfall({}).step));
});
