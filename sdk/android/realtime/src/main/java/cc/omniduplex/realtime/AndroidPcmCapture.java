package cc.omniduplex.realtime;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.media.audiofx.AudioEffect;
import android.media.audiofx.AutomaticGainControl;
import android.media.audiofx.NoiseSuppressor;
import android.os.Process;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Foreground microphone capture: 16 kHz mono PCM16LE, exactly 640 bytes per 20 ms frame.
 * The app owns RECORD_AUDIO permission, foreground lifecycle, audio focus/routing.
 * Callbacks run on the capture worker and must return promptly.
 * Mute emits silence to preserve the audio clock without sending microphone samples.
 */
public final class AndroidPcmCapture implements AutoCloseable {
    public interface FrameListener { void onFrame(byte[] pcm); }
    public interface ErrorListener { void onError(Throwable error); }

    private final Context context;
    private final FrameListener onFrame;
    private final ErrorListener onError;
    private final Object lock = new Object();
    // Low bit is mute state; higher bits detect a mute/unmute while a read blocks.
    private final AtomicLong muteEpoch = new AtomicLong();
    private boolean closed;
    private Capture capture;

    private static final class Capture {
        final AudioRecord record;
        final AtomicBoolean running = new AtomicBoolean(true);
        final List<AudioEffect> effects = new ArrayList<>();
        Thread thread;
        Capture(AudioRecord record) { this.record = record; }
    }

    public AndroidPcmCapture(Context context, FrameListener onFrame, ErrorListener onError) {
        if (context == null || onFrame == null || onError == null) throw new NullPointerException();
        this.context = context.getApplicationContext();
        this.onFrame = onFrame;
        this.onError = onError;
    }

    @SuppressWarnings("deprecation") // AudioRecord.Builder is API 23+, constructor supports API 21.
    public void start() {
        synchronized (lock) {
            require(!closed, "Capture is closed");
            if (capture != null) {
                require(capture.running.get(), "Previous capture is still stopping");
                return;
            }
            require(context.checkPermission(Manifest.permission.RECORD_AUDIO,
                    Process.myPid(), Process.myUid()) == PackageManager.PERMISSION_GRANTED,
                    "RECORD_AUDIO permission required");
            int minimum = AudioRecord.getMinBufferSize(
                    16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
            require(minimum > 0, "16 kHz mono PCM16 capture is unavailable");
            AudioRecord record = new AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                    16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                    Math.max(minimum, 640 * 4));
            Capture state = new Capture(record);
            try {
                require(record.getState() == AudioRecord.STATE_INITIALIZED,
                        "AudioRecord initialization failed");
                // Hardware-dependent effects are best effort, not guaranteed active.
                try {
                    if (AcousticEchoCanceler.isAvailable())
                        addEffect(state, AcousticEchoCanceler.create(record.getAudioSessionId()));
                } catch (RuntimeException ignored) { }
                try {
                    if (NoiseSuppressor.isAvailable())
                        addEffect(state, NoiseSuppressor.create(record.getAudioSessionId()));
                } catch (RuntimeException ignored) { }
                try {
                    if (AutomaticGainControl.isAvailable())
                        addEffect(state, AutomaticGainControl.create(record.getAudioSessionId()));
                } catch (RuntimeException ignored) { }
                record.startRecording();
                require(record.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING,
                        "AudioRecord did not start");
                state.thread = new Thread(() -> captureLoop(state), "OmniDuplex-capture");
                capture = state;
                state.thread.start();
            } catch (RuntimeException | Error e) {
                capture = null;
                releaseCapture(state);
                throw e;
            }
        }
    }

    private static void require(boolean value, String message) {
        if (!value) throw new IllegalStateException(message);
    }

    private static void addEffect(Capture state, AudioEffect effect) {
        if (effect == null) return;
        state.effects.add(effect);
        effect.setEnabled(true);
    }

    private void captureLoop(Capture state) {
        short[] samples = new short[320];
        int filled = 0;
        Throwable failure = null;
        try {
            while (state.running.get()) {
                long muteBefore = muteEpoch.get();
                // API21 blocking overload. Some devices return fewer samples; accumulate.
                int read = state.record.read(samples, filled, samples.length - filled);
                if (!state.running.get()) break;
                require(read > 0, "AudioRecord read failed: " + read);
                long muteAfter = muteEpoch.get();
                if ((muteBefore & 1L) != 0L || muteBefore != muteAfter)
                    Arrays.fill(samples, filled, filled + read, (short) 0);
                filled += read;
                if (filled == samples.length) {
                    byte[] frame = new byte[640];
                    if ((muteEpoch.get() & 1L) == 0L) {
                        for (int i = 0; i < samples.length; ++i) {
                            int sample = samples[i];
                            frame[2 * i] = (byte) sample;
                            frame[2 * i + 1] = (byte) (sample >> 8);
                        }
                    }
                    if (state.running.get()) onFrame.onFrame(frame);
                    filled = 0;
                }
            }
        } catch (RuntimeException | Error e) {
            if (state.running.getAndSet(false)) failure = e;
        } finally {
            state.running.set(false);
            releaseCapture(state);
            synchronized (lock) { if (capture == state) capture = null; }
        }
        if (failure != null) onError.onError(failure);
    }

    public void setMuted(boolean value) {
        for (;;) {
            long old = muteEpoch.get();
            if (((old & 1L) != 0L) == value || muteEpoch.compareAndSet(old, old + 1L)) return;
        }
    }

    public void stop() {
        Capture state;
        synchronized (lock) { state = capture; }
        if (state == null) return;
        state.running.set(false);
        // stop unblocks a blocking AudioRecord.read; worker owns release.
        try { state.record.stop(); } catch (RuntimeException ignored) { }
        if (Thread.currentThread() != state.thread) {
            try { state.thread.join(2000); }
            catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        }
    }

    private static void releaseCapture(Capture state) {
        try { state.record.stop(); } catch (RuntimeException ignored) { }
        for (AudioEffect effect : state.effects) {
            try { effect.release(); } catch (RuntimeException ignored) { }
        }
        try { state.record.release(); } catch (RuntimeException ignored) { }
    }

    @Override public void close() {
        synchronized (lock) { closed = true; }
        stop();
    }
}
