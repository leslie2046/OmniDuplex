package cc.omniduplex.realtime;

/** Implementations must bound queued bytes and report actual played progress separately.
 * The response ID supplied by RealtimeClient is an opaque session-qualified playback token;
 * return it unchanged in PlaybackProgress. Never use it directly as a wire response ID. */
public interface PcmPlayback extends AutoCloseable {
    boolean enqueue(String responseId, String itemId, byte[] pcm, int sampleRateHz);
    PlaybackProgress clear(String responseId);
    void setDucked(String responseId, float volume);
    void restore(String responseId);
    void completed(String responseId);
    @Override void close();
}
