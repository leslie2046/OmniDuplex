package cc.omniduplex.example;

import android.content.Context;
import cc.omniduplex.realtime.AndroidRealtimeSession;
import cc.omniduplex.realtime.RealtimeClient;

/**
 * Minimal non-UI Java consumer. Host obtains RECORD_AUDIO permission and audio focus
 * before calling connect from a trusted foreground user action. No keys are stored.
 * This source is compiled with the SDK's JVM test sources, not packaged into the AAR.
 */
public final class VoiceExample implements AutoCloseable {
    private final AndroidRealtimeSession session;

    public VoiceExample(Context context, String endpoint) {
        session = new AndroidRealtimeSession(context, endpoint, new RealtimeClient.Listener() {
            @Override public void onState(RealtimeClient.State state) {
                // connect() returns before READY. Only this confirmed callback may start capture.
                if (state == RealtimeClient.State.READY) {
                    try {
                        if (!session.client().canSendAudio() || !session.startMicrophone()) {
                            session.disconnect();
                        }
                    } catch (RuntimeException e) {
                        // E.g. audio permission revoked, focus or recording hardware unavailable.
                        // Host should report a sanitized capture failure, not re-send audio.
                        session.disconnect();
                    }
                }
            }
            @Override public void onTranscription(String item, String text, long revision,
                                                   boolean last, boolean discarded) {
                // Replace the item draft with each revision; use last to finalize.
            }
            @Override public void onText(String response, String item, String text,
                                         boolean audioTranscript, boolean last) {
                // Append delta until last; final text replaces the draft.
            }
        });
    }

    public boolean connect(String applicationKey, String userId) {
        return session.client().connect(applicationKey, userId,
                new RealtimeClient.SessionOptions.Builder()
                        .input(RealtimeClient.Input.VOICE_AND_TEXT)
                        .output(RealtimeClient.Output.AUDIO)
                        .overlap(RealtimeClient.Overlap.SEMANTIC)
                        .build());
    }

    /** Invoke after READY; busy or unsupported returns null, without automatic replay. */
    public String sendText(String text) { return session.client().sendText(text); }
    public String speak(String text) { return session.client().speak(text); }

    /** Explicit host hangup: stops capture then waits for bounded session close. */
    public void disconnect() { session.disconnect(); }

    /** Host destruction: permanently release resources, then relinquish audio focus. */
    @Override public void close() { session.close(); }
}
