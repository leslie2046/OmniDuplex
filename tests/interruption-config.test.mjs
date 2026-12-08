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
