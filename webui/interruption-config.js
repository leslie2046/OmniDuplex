const defaultServerVad = {
  threshold: 0.5,
  silence_duration_ms: 500,
  prefix_padding_ms: 300,
  min_speech_duration_ms: 96,
};

export function interruptionConfig(mode, turnMode, allowEarlyBargeIn = true, serverVad = defaultServerVad) {
  const serverDetection = turnMode !== "legacy";
  const instant = serverDetection && mode === "instant";
  const detector = turnMode === "server_vad"
    ? { type: "server_vad", ...serverVad }
    : { type: "semantic_vad", eagerness: turnMode };
  return {
    mode: instant ? "instant" : "semantic",
    earlyBargeIn: serverDetection && !instant && allowEarlyBargeIn,
    overlap_policy: instant ? "barge_in_on_speech" : "listen_only",
    turn_detection: serverDetection ? {
      ...detector,
      create_response: true,
      interrupt_response: instant,
    } : null,
  };
}
