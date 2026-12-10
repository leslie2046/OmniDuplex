// Native audio deltas carry the server's cumulative audio cursor. Acknowledge
// that exact cursor only once the corresponding PCM buffer actually ends.
export function completedPlaybackCursor(event, localPlayedMs, previousAckMs = 0) {
  const candidates = [event.metadata?.playback?.sent_ms, event.metadata?.audio_duration_ms,
    event.playback?.sent_ms, event.audio_duration_ms];
  const cursor = candidates.find(v => Number.isFinite(v) && v > 0);
  return Math.max(previousAckMs, Math.round(cursor ?? localPlayedMs));
}
