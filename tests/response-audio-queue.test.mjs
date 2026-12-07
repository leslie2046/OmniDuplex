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
