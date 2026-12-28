package cc.omniduplex.realtime;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;

/**
 * Serial PCM16 mono playback. Bounded outstanding buffer and actual playback-head-based receipts.
 * The app owns focus/routing. Callbacks execute outside player lock and must return promptly.
 * Caller must suppress stale callbacks and late audio after a response is cleared.
 */
public final class AndroidPcmPlayer implements PcmPlayback {
    public interface ProgressListener { void onPlayed(PlaybackProgress progress); }
    public interface ErrorListener { void onError(Throwable error); }

    private final ProgressListener onPlayed;
    private final ErrorListener onError;
    private final int maxBufferedBytes;
    private final Object lock = new Object();
    private boolean closed;
    private int outstandingBytes;
    private int segmentCount;
    private final ArrayDeque<Group> groups = new ArrayDeque<>();
    private final LinkedHashMap<String, Float> pendingVolumes = new LinkedHashMap<>();

    public AndroidPcmPlayer(ProgressListener onPlayed, ErrorListener onError) {
        this(onPlayed, onError, 2 * 1024 * 1024);
    }

    public AndroidPcmPlayer(ProgressListener onPlayed, ErrorListener onError, int maxBufferedBytes) {
        if (onPlayed == null || onError == null) throw new NullPointerException();
        if (maxBufferedBytes < 640 || maxBufferedBytes > 8 * 1024 * 1024)
            throw new IllegalArgumentException("Invalid buffer limit");
        this.onPlayed = onPlayed;
        this.onError = onError;
        this.maxBufferedBytes = maxBufferedBytes;
        Thread worker = new Thread(this::playbackLoop, "OmniDuplex-playback");
        worker.start();
    }

    private static final class Segment {
        final String itemId;
        final byte[] bytes;
        final long endFrame;
        int offset;
        Segment(String itemId, byte[] bytes, long endFrame) {
            this.itemId = itemId; this.bytes = bytes; this.endFrame = endFrame;
        }
    }

    private static final class Group {
        final String responseId;
        final int rate;
        final PlaybackHeadCursor cursor;
        final ArrayDeque<Segment> segments = new ArrayDeque<>();
        long receivedFrames;
        long writtenFrames;
        String lastItem;
        long lastCursorMs;
        AudioTrack track;
        float volume = 1f;
        boolean generationDone;
        Group(String responseId, int rate) {
            this.responseId = responseId; this.rate = rate; this.cursor = new PlaybackHeadCursor(rate);
        }
    }

    public boolean enqueue(String responseId, String itemId, byte[] pcm) {
        return enqueue(responseId, itemId, pcm, 24000);
    }

    /** Returns false for closed, out-of-order or excessive queues; caller must not silently drop. */
    @Override public boolean enqueue(String responseId, String itemId, byte[] pcm, int sampleRateHz) {
        if (responseId == null || responseId.trim().isEmpty() || itemId == null || itemId.trim().isEmpty()
                || pcm == null || pcm.length == 0 || pcm.length % 2 != 0
                || sampleRateHz < 8000 || sampleRateHz > 48000)
            throw new IllegalArgumentException("Invalid PCM segment");
        synchronized (lock) {
            if (closed || pcm.length > maxBufferedBytes - outstandingBytes || segmentCount >= 1024)
                return false;
            Group group = groups.peekLast();
            if (group != null && group.responseId.equals(responseId)) {
                if (group.generationDone || group.rate != sampleRateHz) return false;
            } else {
                for (Group existing : groups) if (existing.responseId.equals(responseId)) return false;
                if (groups.size() >= 16) return false;
                group = new Group(responseId, sampleRateHz);
                Float volume = pendingVolumes.remove(responseId);
                if (volume != null) group.volume = volume;
                groups.addLast(group);
            }
            group.receivedFrames += pcm.length / 2;
            group.segments.addLast(new Segment(itemId, pcm.clone(), group.receivedFrames));
            outstandingBytes += pcm.length;
            segmentCount++;
            lock.notifyAll();
            return true;
        }
    }

    public PlaybackProgress clear() { return clear(null); }

    /** Pause/flush target (null = all). Returns actual partial cursor, not queued duration. */
    @Override public PlaybackProgress clear(String responseId) {
        synchronized (lock) {
            PlaybackProgress progress = null;
            if (responseId == null) pendingVolumes.clear(); else pendingVolumes.remove(responseId);
            Iterator<Group> it = groups.iterator();
            while (it.hasNext()) {
                Group group = it.next();
                if (responseId != null && !group.responseId.equals(responseId)) continue;
                if (group.track != null) {
                    try { group.track.pause(); } catch (RuntimeException ignored) { }
                    try { observe(group); } catch (RuntimeException ignored) { }
                    long observed = group.cursor.frames();
                    Segment at = null;
                    for (Segment segment : group.segments) {
                        if (observed > segment.endFrame - segment.bytes.length / 2
                                && observed <= segment.endFrame) { at = segment; break; }
                    }
                    String item = at != null ? at.itemId : group.lastItem;
                    if (item != null && observed > 0) {
                        long cursor = at != null && at.endFrame == observed
                                ? group.cursor.roundedMs(observed) : group.cursor.floorMs(observed);
                        progress = new PlaybackProgress(group.responseId, item,
                                Math.max(group.lastCursorMs, cursor));
                    }
                }
                release(group);
                discardSegments(group);
                it.remove();
            }
            lock.notifyAll();
            return progress;
        }
    }

    @Override public void setDucked(String responseId, float volume) {
        if (Float.isNaN(volume) || Float.isInfinite(volume) || volume < 0 || volume > 1)
            throw new IllegalArgumentException("Invalid volume");
        synchronized (lock) {
            if (closed) return;
            for (Group group : groups) {
                if (group.responseId.equals(responseId)) {
                    group.volume = volume;
                    if (group.track != null) group.track.setVolume(volume);
                    return;
                }
            }
            // Speech onset can precede the first PCM frame. Never duck subsequent IDs globally.
            if (volume == 1f) pendingVolumes.remove(responseId);
            else {
                if (!pendingVolumes.containsKey(responseId) && pendingVolumes.size() >= 16)
                    pendingVolumes.remove(pendingVolumes.keySet().iterator().next());
                pendingVolumes.put(responseId, volume);
            }
        }
    }

    @Override public void restore(String responseId) { setDucked(responseId, 1f); }

    /** Generation terminal is not playback completion; drain by actual playback cursor. */
    @Override public void completed(String responseId) {
        synchronized (lock) {
            pendingVolumes.remove(responseId);
            for (Group group : groups) if (group.responseId.equals(responseId))
                group.generationDone = true;
            lock.notifyAll();
        }
    }

    private AudioTrack createTrack(int rate) {
        int minimum = AudioTrack.getMinBufferSize(
                rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
        if (minimum <= 0) throw new IllegalStateException("PCM output rate unavailable: " + rate);
        // AudioTrack(AudioAttributes, AudioFormat, ...) introduced in API 21; Builder API23+.
        AudioTrack track = new AudioTrack(new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build(),
                new AudioFormat.Builder().setSampleRate(rate)
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build(),
                Math.max(minimum, rate / 5 * 2), AudioTrack.MODE_STREAM,
                AudioManager.AUDIO_SESSION_ID_GENERATE);
        if (track.getState() != AudioTrack.STATE_INITIALIZED) {
            track.release();
            throw new IllegalStateException("AudioTrack initialization failed");
        }
        return track;
    }

    private static void observe(Group group) {
        if (group.track != null)
            group.cursor.observe(group.track.getPlaybackHeadPosition(), group.writtenFrames);
    }

    private void playbackLoop() {
        try {
            while (true) {
                List<PlaybackProgress> callbacks = new ArrayList<>();
                synchronized (lock) {
                    while (!closed && groups.isEmpty()) lock.wait();
                    if (closed) return;
                    Group group = groups.peekFirst();
                    if (group.track == null && !group.segments.isEmpty()) {
                        group.track = createTrack(group.rate);
                        group.track.setVolume(group.volume);
                        group.track.play();
                    }
                    observe(group);
                    while (true) {
                        Segment head = group.segments.peekFirst();
                        if (head == null || head.offset != head.bytes.length
                                || group.cursor.frames() < head.endFrame) break;
                        group.segments.removeFirst();
                        outstandingBytes -= head.bytes.length;
                        segmentCount--;
                        group.lastItem = head.itemId;
                        group.lastCursorMs = group.cursor.roundedMs(head.endFrame);
                        callbacks.add(new PlaybackProgress(group.responseId, head.itemId, group.lastCursorMs));
                    }
                    if (group.segments.isEmpty() && (group.generationDone || groups.size() > 1)) {
                        release(group);
                        groups.removeFirst();
                    } else if (group.segments.isEmpty()) {
                        // Retain the cumulative cursor during generation gaps without active polling.
                        if (group.track != null) group.track.pause();
                        if (callbacks.isEmpty()) lock.wait();
                    } else {
                        Segment next = null;
                        for (Segment segment : group.segments) {
                            if (segment.offset < segment.bytes.length) { next = segment; break; }
                        }
                        if (next != null) {
                            if (group.track.getPlayState() != AudioTrack.PLAYSTATE_PLAYING)
                                group.track.play();
                            int written = writeNonBlocking(group, next);
                            if (written < 0 || written % 2 != 0)
                                throw new IllegalStateException("AudioTrack write failed: " + written);
                            next.offset += written;
                            group.writtenFrames += written / 2;
                        }
                        if (callbacks.isEmpty()) lock.wait(10);
                    }
                }
                // Client may acquire its own lock in this callback. Never hold player lock.
                for (PlaybackProgress callback : callbacks) onPlayed.onPlayed(callback);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            fail(e);
        } catch (RuntimeException | Error e) {
            fail(e);
        } finally {
            synchronized (lock) { releaseAll(); }
        }
    }

    /**
     * API21 has non-blocking ByteBuffer write (byte[] mode overload is API23+).
     * Using a bounded slice gives native-order PCM bytes unchanged and does not block clear().
     */
    private static int writeNonBlocking(Group group, Segment next) {
        return group.track.write(java.nio.ByteBuffer.wrap(next.bytes, next.offset,
                next.bytes.length - next.offset), next.bytes.length - next.offset,
                AudioTrack.WRITE_NON_BLOCKING);
    }

    private void fail(Throwable e) {
        boolean report;
        synchronized (lock) {
            report = !closed;
            closed = true;
            releaseAll();
        }
        if (report) onError.onError(e);
    }

    private void discardSegments(Group group) {
        for (Segment segment : group.segments) {
            outstandingBytes -= segment.bytes.length;
            segmentCount--;
        }
        group.segments.clear();
    }

    private static void release(Group group) {
        if (group.track != null) {
            try { group.track.pause(); } catch (RuntimeException ignored) { }
            try { group.track.flush(); } catch (RuntimeException ignored) { }
            try { group.track.release(); } catch (RuntimeException ignored) { }
            group.track = null;
        }
    }

    private void releaseAll() {
        for (Group group : groups) { release(group); discardSegments(group); }
        groups.clear();
        pendingVolumes.clear();
    }

    @Override public void close() {
        synchronized (lock) {
            closed = true;
            releaseAll();
            lock.notifyAll();
        }
        // Native resources released synchronously. Do not join while caller may hold client lock.
    }
}
