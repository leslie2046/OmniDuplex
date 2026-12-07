// Pure scheduling gate. The browser cannot atomically inspect server VAD state.
export function visionEligible(s) {
  return s.enabled && s.configured && s.ready && s.camera && s.smartTurn
    && !s.voicePending && !s.busy && !s.inFlight
    && s.quietMs >= 800 && s.sinceCommitMs >= s.intervalMs
    && s.sincePlaybackMs >= s.cooldownMs && s.bufferedFrame;
}
