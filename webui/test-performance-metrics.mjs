import assert from "node:assert/strict";
import {test} from "node:test";
import {mergeStageObservations,pcmDurationMs,timelinePoints} from "./performance-metrics.js";
test("later TTS reports never overwrite first observed metric",()=>{
 const a=mergeStageObservations({},{"3":{serving_time_to_first_output_ms:500,stage_gen_time_ms:800}});
 const b=mergeStageObservations(a,{"3":{serving_time_to_first_output_ms:5628,stage_gen_time_ms:8944}});
 assert.equal(b[3].firstObservedMs,500);assert.equal(b[3].latestObservedMs,5628);assert.equal(b[3].latestGenMs,8944);assert.equal(b[3].changed,true);
 assert.equal(a[3].latestObservedMs,500);
});
test("missing and invalid metrics remain missing",()=>{const a=mergeStageObservations({},{"4":{serving_time_to_first_output_ms:-1}});assert.equal(a[4].firstObservedMs,null);assert.equal(a[4].latestGenMs,null);});
test("PCM duration accounts for padding and rate",()=>{assert.equal(pcmDurationMs(Buffer.alloc(48000).toString("base64")),1000);assert.equal(pcmDurationMs("AAA=",16000),0.0625);assert.equal(pcmDurationMs("AA=="),null);assert.equal(pcmDurationMs("bad!"),null);});
test("timeline uses only known same-clock points",()=>{const p=timelinePoints({speechEndAt:100,endpointAt:180,startedAt:200,textAt:307,audioAt:1607,playAt:1624,lastAudioAt:null});assert.deepEqual(p.map(x=>x.ms),[0,80,100,207,1507,1524]);assert.deepEqual(timelinePoints({}),[]);});
