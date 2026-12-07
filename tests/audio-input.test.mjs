import { strict as assert } from "node:assert";
import { test } from "node:test";
import { requiresVideoInput, videoFields } from "../webui/audio-input.js";

test("next append follows camera changes on an existing audio session", () => {
  let captured = 0;
  const captureFrame = () => `camera-${++captured}`;
  assert.deepEqual(videoFields(false, captureFrame), {});
  assert.deepEqual(videoFields(true, captureFrame), { video_frames: ["camera-1"] });
  assert.deepEqual(videoFields(false, captureFrame), {});
  assert.deepEqual(videoFields(true, captureFrame), { video_frames: ["camera-2"] });
  assert.equal(captured, 2);
});

test("older video-required servers never cause a placeholder to be captured", () => {
  assert.equal(requiresVideoInput({ required_input_modalities: ["video"] }), true);
  assert.equal(requiresVideoInput({ required_input_modalities: [] }), false);
  assert.equal(requiresVideoInput(undefined), false);
  assert.deepEqual(videoFields(false, () => assert.fail("placeholder captured")), {});
});
