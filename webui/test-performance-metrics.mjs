import assert from "node:assert/strict";
import {test} from "node:test";
import {mergeStageObservations,pcmDurationMs,timelinePoints,clientWaterfall,latencyWaterfall,stageWaterfall,combinedWaterfall,llmPerformance,codecHandoffMs,audioReceiveRtf} from "./performance-metrics.js";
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
 const c=stageWaterfall({"0":{raw:{omni_observed_submit_ms:0,omni_observed_first_ms:63,omni_observed_finish_ms:63}},"3":{raw:{serving_time_to_first_output_ms:1893}},"4":{raw:{omni_observed_submit_ms:0,omni_codec_recv_ms:1,omni_observed_first_ms:746,omni_observed_last_ms:2772}}},true);
 assert.equal(c.rows[0].end,63);assert.equal(c.rows[3].start,null);assert.equal(c.rows[4].start,1);assert.equal(c.rows[4].end,2772);assert.equal(c.rows[4].complete,false);
 assert.equal(stageWaterfall({},false).rows[1].name,"LLM");
});

test("combined waterfall aligns single voice response at ASR completion",()=>{
 const c=combinedWaterfall({speechEndAt:100,startedAt:900,textAt:980,audioAt:1367,judge:true,nativeStageMetrics:new Map([["r",{"0":{raw:{omni_observed_submit_ms:0,omni_observed_first_ms:68.4,omni_observed_finish_ms:68.4}}}]])});
 assert.equal(c.aligned,true);
 assert.ok(Math.abs(c.stages[0].rows[0].start-731.6)<1e-9);
 assert.equal(c.stages[0].rows[0].first,800);
 assert.equal(c.stages[0].rows[0].end,800);
 assert.ok(Math.abs(c.stages[0].rows[0].end-c.stages[0].rows[0].start-68.4)<1e-9);
 assert.equal(c.latency.rows[0].start,800);
 assert.equal(c.latency.rows[3].end,1267);
 assert.ok(c.scale>=1267);assert.ok(Number.isInteger(c.step));
 assert.ok(Number.isInteger(combinedWaterfall({}).step));
});

test("alignment preserves unknowns and refuses multi-response or invalid anchors",()=>{
 const metrics={"0":{raw:{omni_observed_submit_ms:0,omni_observed_first_ms:60,omni_observed_finish_ms:60}},"2":{raw:{omni_observed_submit_ms:80,omni_observed_first_ms:150,omni_observed_finish_ms:300}}};
 const l={speechEndAt:100,endpointAt:800,startedAt:900,textAt:1000,judge:true,nativeStageMetrics:new Map([["a",metrics]])};
 const c=combinedWaterfall(l);
 assert.equal(c.turnRows[0].end,700);
 assert.equal(c.stages[0].rows[2].start,820);
 assert.equal(c.stages[0].rows[2].end,1040);
 assert.equal(c.stages[0].rows[3].start,null);
 assert.equal(combinedWaterfall(l,true).aligned,false);
 assert.equal(combinedWaterfall({...l,startedAt:120}).aligned,false);
 assert.equal(combinedWaterfall({...l,nativeStageMetrics:new Map([["a",metrics],["b",metrics]])}).aligned,false);
 assert.equal(combinedWaterfall({...l,nativeStageMetrics:new Map([["a",{}]])}).aligned,false);
});

test("LLM metrics preserve server token counts and missing data",()=>{
 const raw={omni_llm_input_tokens:80,omni_llm_output_tokens:22,omni_llm_decode_ms:400,omni_llm_tps:50,omni_llm_tpot_ms:20,omni_observed_finish_ms:500};
 const expected={input:80,output:22,decode:400,tps:50,tpot:20,complete:true};
 assert.deepEqual(llmPerformance({2:{raw}},true),expected);
 assert.deepEqual(llmPerformance({1:{raw}},false),expected);
 assert.deepEqual(llmPerformance({2:{raw}},undefined),expected);
 assert.equal(llmPerformance({},true).tps,null);
 assert.equal(llmPerformance({2:{raw:{...raw,omni_llm_token_count_invalid:true}}},true).tps,null);
});

test("raw Talker terminal remains visible without first output",()=>{
 const chart=stageWaterfall({3:{raw:{omni_observed_submit_ms:100,omni_observed_finish_ms:500}}},true);
 assert.equal(chart.rows[3].start,100);
 assert.equal(chart.rows[3].first,null);
 assert.equal(chart.rows[3].end,500);
 assert.equal(chart.rows[3].complete,true);
});
test("Talker output semantics are preserved",()=>{
 const chart=stageWaterfall({3:{raw:{omni_observed_submit_ms:100,omni_observed_first_ms:150,omni_observed_last_ms:300,omni_observed_output_kind:"upstream_nonempty"}}},true);
 assert.equal(chart.rows[3].outputKind,"codec_frame");
 assert.equal(chart.rows[3].first,null);
});

test("codec timeline uses measured frame and receive boundaries",()=>{
 const c=stageWaterfall({3:{raw:{omni_observed_submit_ms:310,omni_observed_first_ms:1293,omni_codec_first_ms:390,omni_codec_last_ms:900,omni_observed_finish_ms:1000}},4:{raw:{omni_observed_submit_ms:0,omni_codec_recv_ms:420,omni_observed_first_ms:518,omni_observed_finish_ms:1100}}},true);
 assert.equal(c.rows[3].first,390);assert.equal(c.rows[3].last,900);assert.equal(c.rows[4].start,420);assert.equal(c.rows[4].first,518);
});

test("codec handoff uses measured same-response boundaries only",()=>{
 const metrics={3:{raw:{omni_codec_first_ms:261}},4:{raw:{omni_codec_recv_ms:424}}};
 assert.equal(codecHandoffMs(metrics,true),163);
 assert.equal(codecHandoffMs({2:metrics[3],3:metrics[4]},false),163);
 assert.equal(codecHandoffMs(metrics,undefined),null);
 assert.equal(codecHandoffMs({3:metrics[3]},true),null);
 assert.equal(codecHandoffMs({...metrics,4:{raw:{omni_codec_recv_ms:200}}},true),null);
});
test("receive RTF requires complete multi-packet PCM response",()=>{
 const l={audioAt:100,lastAudioAt:208,receivedAudioMs:1000,audioPackets:2,completedAudio:true};
 assert.equal(audioReceiveRtf(l),0.108);
 for(const change of [{completedAudio:false},{audioPackets:1},{receivedAudioMs:0},{lastAudioAt:99},{audioAt:null}])
   assert.equal(audioReceiveRtf({...l,...change}),null);
});
