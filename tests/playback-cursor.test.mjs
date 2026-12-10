import test from "node:test";
import assert from "node:assert/strict";
import {completedPlaybackCursor} from "../webui/playback-cursor.js";
test("native ACK uses server cumulative cursor after playback",()=>{
 assert.equal(completedPlaybackCursor({metadata:{playback:{sent_ms:641}}},640.2),641);
 assert.equal(completedPlaybackCursor({metadata:{audio_duration_ms:1282}},1280.4,641),1282);
});
test("ACK never regresses and falls back to local PCM duration",()=>{
 assert.equal(completedPlaybackCursor({metadata:{audio_duration_ms:100}},99,120),120);
 assert.equal(completedPlaybackCursor({},160.7,0),161);
});
