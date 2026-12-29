import test from "node:test";
import assert from "node:assert/strict";
import {backends,nativeSession,nativeFrameBoundary,backendSocketUrl,NativeLatencyClock,nativeCascadeSession} from "../webui/backend-adapter.js";
test("native config preserves end-to-end fields",()=>{const s=nativeSession();assert.equal(s.model,"openbmb/MiniCPM-o-4_5");assert.equal(s.turn_detection,null);assert.equal(s.overlap_policy,"listen_only");assert.equal(s.playback_commit_policy,"ack_only");assert.equal(Object.hasOwn(s,"instructions"),false);assert.deepEqual(s.extra_body,{auto_response:true,force_listen_count:0});assert.equal(backends.nativecascade.path,"/v1/realtime");});
test("camera frames align to 1s model units",()=>{assert.equal(nativeFrameBoundary(3200),false);assert.equal(nativeFrameBoundary(16000),true);assert.equal(nativeFrameBoundary(32000),true);});

test("supported native handshakes disable URL autostart",()=>{const n=new URL(backendSocketUrl("minicpm","https://localhost"));assert.equal(n.protocol,"wss:");assert.equal(n.pathname,"/e2e/v1/realtime");assert.equal(n.searchParams.get("autostart"),"0");assert.equal(n.searchParams.get("model"),backends.minicpm.model);const a=new URL(backendSocketUrl("nativecascade","http://localhost"));assert.equal(a.protocol,"ws:");assert.equal(a.searchParams.get("autostart"),"0");assert.throws(()=>backendSocketUrl("aura","http://localhost"),/Unsupported backend/);});
test("native prompt is optional and language is expressed in instructions",()=>{assert.equal(nativeSession().instructions,undefined);assert.equal(nativeSession({language:"en"}).instructions,"Streaming Omni Conversation.\nPlease respond in English.");assert.equal(nativeSession({language:"zh",instructions:"机器人"}).instructions,"机器人\n请使用中文回复。");assert.equal(nativeSession({instructions:"Test"}).instructions,"Test");});

test("reference audio is optional and sent only with native session",()=>{assert.equal(nativeSession().ref_audio,undefined);assert.equal(nativeSession({refAudio:"data:audio/wav;base64,AAAA"}).ref_audio,"data:audio/wav;base64,AAAA");});
test("latency clock ignores noise bursts and consumes one measured endpoint",()=>{const c=new NativeLatencyClock();c.observe(.02,0);assert.equal(c.take(20),null);for(let i=0;i<5;i++)c.observe(.02,100+i*20);assert.deepEqual(c.take(500),{at:180,source:"rms"});assert.equal(c.take(600),null);c.serverEnd(700);assert.deepEqual(c.take(800),{at:700,source:"server"});});

test("native cascade session forwards model settings and text-only output",()=>{const s=nativeCascadeSession({speaker:"Serena",language:"English",instruct:"calm",outputMode:"text",temperature:0.3,maxTokens:128,topP:0.8,topK:20});assert.deepEqual(s.modalities,["text"]);assert.equal(s.temperature,0.3);assert.equal(s.max_tokens,128);assert.equal(s.extra_body.top_p,0.8);assert.equal(s.extra_body.top_k,20);assert.equal(s.extra_body.tts_speaker,"Serena");assert.equal(s.extra_body.tts_language,"English");assert.equal(s.extra_body.tts_instruct,"calm");assert.deepEqual(s.tools,[]);});
test("native cascade leaves unset sampling defaults alone",()=>{const s=nativeCascadeSession();assert.equal(s.temperature,undefined);assert.equal(s.extra_body.top_p,undefined);assert.throws(()=>nativeCascadeSession({topP:0}));});
test("native API session sends its sampling controls and the history limit",()=>{
 const session=nativeCascadeSession({llmBackend:"api",temperature:0,maxTokens:128,topP:0.8,topK:20,minP:0.1,presencePenalty:0,repetitionPenalty:1.2,historyTurns:0});
 assert.equal(session.temperature,0);
 assert.equal(session.max_tokens,128);
 assert.equal(session.extra_body.top_p,0.8);
 assert.equal(session.extra_body.presence_penalty,0);
 for(const key of ["top_k","min_p","repetition_penalty"])assert.equal(session.extra_body[key],undefined);
 assert.equal(session.extra_body.cascade_history_turns,0);
 assert.equal(nativeCascadeSession().extra_body.cascade_history_turns,undefined);
 assert.throws(()=>nativeCascadeSession({historyTurns:1.5}),/历史轮数/);
});
