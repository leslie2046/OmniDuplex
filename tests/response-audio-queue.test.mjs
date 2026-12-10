import { strict as assert } from "node:assert";
import { test } from "node:test";
import { ResponseAudioQueue } from "../webui/response-audio-queue.js";

test("an overlapping answer waits for the previous TTS stream", () => {
  const played = [];
  const queue = new ResponseAudioQueue(chunk => played.push(chunk));
  queue.start("old");
  queue.append("old", "first");
  queue.start("new");
  queue.append("new", "next answer");
  queue.finish("new");
  queue.append("old", "last");
  assert.deepEqual(played, ["first", "last"]);
  queue.finish("old");
  assert.deepEqual(played, ["first", "last", "next answer"]);
});

test("cancelling an older reply releases only the newer reply", () => {
  const played = [];
  const queue = new ResponseAudioQueue(chunk => played.push(chunk));
  queue.start("old");
  queue.start("new");
  queue.append("new", "answer");
  queue.discard(["old"]);
  queue.append("old", "late audio");
  assert.deepEqual(played, ["answer"]);
  assert.equal(queue.has("new"), true);
});

test("a silent overlapping turn leaves the active TTS stream intact", () => {
  const played = [];
  const queue = new ResponseAudioQueue(chunk => played.push(chunk));
  queue.start("speaking");
  queue.start("silent");
  queue.finish("silent");
  queue.append("speaking", "continued audio");
  assert.deepEqual(played, ["continued audio"]);
  queue.finish("speaking");
  assert.equal(queue.first, undefined);
});

test("completion callback follows ordered audio rather than arrival order", () => {
  const events = [];
  const q = new ResponseAudioQueue(chunk => events.push(chunk), id => events.push("done:" + id));
  q.start("a"); q.start("b");
  q.append("b", "b1"); q.finish("b");
  assert.deepEqual(events, []);
  q.append("a", "a1"); q.finish("a");
  assert.deepEqual(events, ["a1", "done:a", "b1", "done:b"]);
});

test("discarded responses do not flush buffered audio or completion callbacks", () => {
  const events = [];
  const q = new ResponseAudioQueue(chunk => events.push(chunk), id => events.push("done:" + id));
  q.start("a"); q.start("b"); q.append("b", "b1"); q.finish("b");
  q.discard(["b"]); q.finish("a"); q.append("b", "late");
  assert.deepEqual(events, ["done:a"]);
});
