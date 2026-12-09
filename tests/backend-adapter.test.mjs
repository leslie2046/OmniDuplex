import test from "node:test";
import assert from "node:assert/strict";
import {backends,nativeSession,nativeFrameBoundary} from "../webui/backend-adapter.js";
test("native config avoids AURA-specific fields",()=>{const s=nativeSession();assert.equal(s.model,"openbmb/MiniCPM-o-4_5");assert.equal(s.turn_detection,null);assert.equal(s.overlap_policy,"listen_only");assert.equal(s.playback_commit_policy,"ack_only");assert.equal(Object.hasOwn(s,"instructions"),false);assert.deepEqual(s.extra_body,{auto_response:true,force_listen_count:0});assert.equal(backends.aura.path,"/v1/realtime");});
test("camera frames align to 1s model units",()=>{assert.equal(nativeFrameBoundary(3200),false);assert.equal(nativeFrameBoundary(16000),true);assert.equal(nativeFrameBoundary(32000),true);});
