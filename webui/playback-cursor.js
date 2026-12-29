// Native audio deltas carry the server's cumulative audio cursor. Acknowledge
// that exact cursor only once the corresponding PCM buffer actually ends.
export function completedPlaybackCursor(event, localPlayedMs, previousAckMs = 0) {
  const candidates = [event.metadata?.playback?.sent_ms, event.metadata?.audio_duration_ms,
    event.playback?.sent_ms, event.audio_duration_ms];
  const cursor = candidates.find(v => Number.isFinite(v) && v > 0);
  return Math.max(previousAckMs, Math.floor(cursor ?? localPlayedMs));
}

// Exact server-compatible cumulative PCM duration when no server cursor is
// available, including a partial buffer interrupted after actual played frames.
function gcd(a,b){while(b)[a,b]=[b,a%b];return a;}
export class PlaybackCursor {
  numerator=0n;
  denominator=1n;
  append(frames,rate){
    if(!Number.isSafeInteger(frames)||frames<0||!Number.isSafeInteger(rate)||rate<=0)
      throw new Error("Invalid PCM cursor");
    const r=BigInt(rate),g=gcd(this.denominator,r);
    this.numerator=this.numerator*(r/g)+BigInt(frames)*1000n*(this.denominator/g);
    this.denominator*=r/g;
    const reduce=gcd(this.numerator,this.denominator);
    this.numerator/=reduce;this.denominator/=reduce;
    return Number(this.numerator/this.denominator);
  }
}
