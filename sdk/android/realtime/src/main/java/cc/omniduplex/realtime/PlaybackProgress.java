package cc.omniduplex.realtime;

/** Cumulative playback-head-confirmed cursor in milliseconds, not queued audio. */
public final class PlaybackProgress {
    public final String responseId;
    public final String itemId;
    public final long playedMs;

    public PlaybackProgress(String responseId, String itemId, long playedMs) {
        if (responseId == null || itemId == null || playedMs < 0) throw new IllegalArgumentException("Invalid cursor");
        this.responseId = responseId;
        this.itemId = itemId;
        this.playedMs = playedMs;
    }
}
