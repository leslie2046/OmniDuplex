import test from "node:test";
import assert from "node:assert/strict";
import {completedPlaybackCursor,PlaybackCursor} from "../webui/playback-cursor.js";
test("native ACK uses server cumulative cursor after playback",()=>{
 assert.equal(completedPlaybackCursor({metadata:{playback:{sent_ms:641}}},640.2),641);
 assert.equal(completedPlaybackCursor({metadata:{audio_duration_ms:1282}},1280.4,641),1282);
});
test("ACK never regresses and falls back to local PCM duration",()=>{
 assert.equal(completedPlaybackCursor({metadata:{audio_duration_ms:100}},99,120),120);
 assert.equal(completedPlaybackCursor({},160.7,0),160);
});

test("cumulative PCM floor preserves fractional frames and rate changes",()=>{
 const c=new PlaybackCursor();
 assert.deepEqual([c.append(31,24000),c.append(31,24000),c.append(31,24000)],[1,2,3]);
 assert.equal(new PlaybackCursor().append(297277,24000),12386);
 const mix=new PlaybackCursor();
 assert.equal(mix.append(24,24000),1);
 assert.equal(mix.append(44,44100),1);
 assert.equal(mix.append(1,44100),2);
});
