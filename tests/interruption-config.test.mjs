import assert from "node:assert/strict";
import test from "node:test";

import { interruptionConfig } from "../webui/interruption-config.js";

test("semantic mode listens while Smart Turn detects the turn boundary", () => {
  assert.deepEqual(interruptionConfig("semantic", "auto"), {
    mode: "semantic",
    earlyBargeIn: true,
    overlap_policy: "listen_only",
    turn_detection: {
      type: "semantic_vad",
      eagerness: "auto",
      create_response: true,
      interrupt_response: false,
    },
  });
});

test("instant mode enables speech-triggered barge-in in Smart Turn", () => {
  assert.deepEqual(interruptionConfig("instant", "high"), {
    mode: "instant",
    earlyBargeIn: false,
    overlap_policy: "barge_in_on_speech",
    turn_detection: {
      type: "semantic_vad",
      eagerness: "high",
      create_response: true,
      interrupt_response: true,
    },
  });
});

test("Smart Turn keeps semantic interruption when early barge-in is disabled", () => {
  const defaults = interruptionConfig("semantic", "auto");
  assert.deepEqual(interruptionConfig("semantic", "auto", false), {
    ...defaults,
    earlyBargeIn: false,
  });
});

test("client VAD uses listen_only with no server turn detector", () => {
  assert.deepEqual(interruptionConfig("instant", "legacy"), {
    mode: "semantic",
    earlyBargeIn: false,
    overlap_policy: "listen_only",
    turn_detection: null,
  });
});

test("removed or missing preferences default to semantic mode", () => {
  const expected = interruptionConfig("semantic", "high");
  for (const mode of ["duration", "disabled", null]) {
    assert.deepEqual(interruptionConfig(mode, "high"), expected);
  }
});

test("server VAD sends its thresholds and retains the selected interruption policy", () => {
  const serverVad = {
    threshold: 0.62,
    silence_duration_ms: 750,
    prefix_padding_ms: 240,
    min_speech_duration_ms: 128,
  };
  const semantic = interruptionConfig("semantic", "server_vad", true, serverVad);
  assert.deepEqual(semantic.turn_detection, {
    type: "server_vad",
    ...serverVad,
    create_response: true,
    interrupt_response: false,
  });
  assert.equal(semantic.overlap_policy, "listen_only");
  assert.equal(semantic.earlyBargeIn, true);

  const instant = interruptionConfig("instant", "server_vad");
  assert.equal(instant.turn_detection.interrupt_response, true);
  assert.equal(instant.overlap_policy, "barge_in_on_speech");
  assert.equal(instant.earlyBargeIn, false);
});
