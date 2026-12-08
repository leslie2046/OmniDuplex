export function interruptionConfig(mode, turnMode, allowEarlyBargeIn = true) {
  const smartTurn = turnMode !== "legacy";
  const instant = smartTurn && mode === "instant";
  return {
    mode: instant ? "instant" : "semantic",
    earlyBargeIn: smartTurn && !instant && allowEarlyBargeIn,
    overlap_policy: instant ? "barge_in_on_speech" : "listen_only",
    turn_detection: smartTurn ? {
      type: "semantic_vad",
      eagerness: turnMode,
      create_response: true,
      interrupt_response: instant,
    } : null,
  };
}
