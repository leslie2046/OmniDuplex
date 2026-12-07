import { strict as assert } from "node:assert";
import { test } from "node:test";
import { supportsAudioOnly, videoFields } from "../webui/audio-input.js";

test("camera-off sessions omit video when the backend advertises optional video", () => {
  const audioOnlySupported = supportsAudioOnly({
    required_input_modalities: [],
    optional_input_modalities: ["audio", "video"],
  });
  assert.equal(audioOnlySupported, true);
  assert.deepEqual(videoFields({
    cameraReady: false,
    audioOnlySupported,
    captureFrame: () => assert.fail("a placeholder frame was generated"),
  }), {});
});

test("sessions keep real camera frames and support older video-required images", () => {
  assert.deepEqual(videoFields({
    cameraReady: true,
    audioOnlySupported: true,
    captureFrame: () => "camera",
  }), { video_frames: ["camera"] });
  assert.equal(supportsAudioOnly(undefined), false);
  assert.equal(supportsAudioOnly({
    required_input_modalities: ["video"],
    optional_input_modalities: ["audio"],
  }), false);
  assert.deepEqual(videoFields({
    cameraReady: false,
    audioOnlySupported: false,
    captureFrame: () => "placeholder",
  }), { video_frames: ["placeholder"] });
});
