package cc.omniduplex.realtime;

import android.content.Context;
import org.json.JSONObject;

import java.util.Collections;
import java.util.Set;

/**
 * Convenience owner for one Realtime client, microphone and playback worker. The app still
 * controls Android runtime permission, audio focus/speaker route and foreground lifecycle.
 * No microphone starts automatically on connect.
 */
public final class AndroidRealtimeSession implements AutoCloseable {
    private final Context context;
    private final RealtimeClient client;
    private final Object microphoneLock = new Object();
    private AndroidPcmCapture capture;
    private boolean closed;

    public AndroidRealtimeSession(Context context, String endpoint, RealtimeClient.Listener listener) {
        this(context, endpoint, listener, Collections.<String>emptySet());
    }
    public AndroidRealtimeSession(Context context, String endpoint, RealtimeClient.Listener listener,
                                  Set<String> diagnostics) {
        if (context == null) throw new IllegalArgumentException("Context required");
        this.context = context.getApplicationContext();
        final RealtimeClient.Listener target = listener != null ? listener : new RealtimeClient.Listener();
        AndroidPcmPlayer player = new AndroidPcmPlayer(this::played, this::playFailed);
        try {
            client = new RealtimeClient(endpoint, new RealtimeClient.Listener() {
                @Override public void onState(RealtimeClient.State state) {
                    if (state == RealtimeClient.State.CLOSED) stopMicrophone();
                    target.onState(state);
                }
                @Override public void onSession(JSONObject value) { target.onSession(value); }
                @Override public void onTranscription(String id, String text, long revision, boolean last, boolean discarded) {
                    target.onTranscription(id, text, revision, last, discarded);
                }
                @Override public void onText(String response, String item, String text, boolean audio, boolean last) {
                    target.onText(response, item, text, audio, last);
                }
                @Override public void onReasoningDelta(String response, String segment, String delta) {
                    target.onReasoningDelta(response, segment, delta);
                }
                @Override public void onReasoningDone(String response, String segment, String status, Long durationMs) {
                    target.onReasoningDone(response, segment, status, durationMs);
                }
                @Override public void onResponseDone(String response, String status, String reason) {
                    target.onResponseDone(response, status, reason);
                }
                @Override public void onFunction(String call, String response, String name, JSONObject arguments) {
                    target.onFunction(call, response, name, arguments);
                }
                @Override public void onSpeech(String request, String state, String response) {
                    target.onSpeech(request, state, response);
                }
                @Override public void onError(String code, String request, String response) {
                    target.onError(code, request, response);
                }
                @Override public void onEvent(JSONObject e) { target.onEvent(e); }
            }, player, diagnostics, false);
        } catch (RuntimeException e) {
            player.close(); throw e;
        }
    }

    public RealtimeClient client() { return client; }
    private void played(PlaybackProgress progress) { client.acknowledgePlayback(progress); }
    private void playFailed(Throwable ignored) { client.abortAudio(client.sessionEpoch(), "audio_playback_failed"); }

    /** Caller must hold microphone permission and desired audio focus. Only after confirmed READY. */
    public boolean startMicrophone() {
        synchronized (microphoneLock) {
            if (closed || capture != null || !client.canSendAudio()) return false;
            final long epoch = client.sessionEpoch();
            final AndroidPcmCapture[] owner = new AndroidPcmCapture[1];
            AndroidPcmCapture next = new AndroidPcmCapture(context, frame -> {
                if (!client.sendCapturedAudio(epoch, frame)) {
                    // Do not forward captured data to a new session or silently buffer/retry.
                    AndroidPcmCapture own = owner[0]; if (own != null) own.close();
                    synchronized (microphoneLock) { if (capture == own) capture = null; }
                }
            }, ignored -> {
                client.abortAudio(epoch, "audio_capture_failed");
                synchronized (microphoneLock) { if (capture == owner[0]) capture = null; }
            });
            owner[0] = next; capture = next;
            try { next.start(); return true; }
            catch (RuntimeException e) { capture = null; next.close(); throw e; }
        }
    }

    /** Mute emits PCM silence instead of microphone data; stopMicrophone releases hardware. */
    public void setMuted(boolean muted) {
        synchronized (microphoneLock) { if (capture != null) capture.setMuted(muted); }
    }
    public void stopMicrophone() {
        AndroidPcmCapture old;
        synchronized (microphoneLock) { old = capture; capture = null; }
        if (old != null) old.close();
    }
    public boolean disconnect() { stopMicrophone(); return client.disconnect(); }
    @Override public void close() {
        synchronized (microphoneLock) { if (closed) return; closed = true; }
        stopMicrophone(); client.close();
    }
}
