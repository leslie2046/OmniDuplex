package cc.omniduplex.realtime;

/** Pure, device-independent arithmetic for the unsigned AudioTrack frame counter. */
final class PlaybackHeadCursor {
    private final int rate;
    private long wraps;
    private long previousHead;
    private long frames;

    PlaybackHeadCursor(int rate) {
        if (rate <= 0) throw new IllegalArgumentException("Invalid output rate");
        this.rate = rate;
    }

    long frames() { return frames; }

    long observe(int rawHead, long writtenFrames) {
        if (writtenFrames < 0) throw new IllegalArgumentException("Invalid written frames");
        long head = ((long) rawHead) & 0xffffffffL;
        // A backward adjustment is not automatically a wrap.
        boolean wrapped = previousHead > 0xf0000000L && head < 0x10000000L;
        if (wrapped) wraps += 1L << 32;
        if (head >= previousHead || wrapped) previousHead = head;
        frames = Math.max(frames, Math.min(wraps + head, writtenFrames));
        return frames;
    }

    long roundedMs(long frames) { return (frames * 1000L + rate / 2L) / rate; }
    long floorMs(long frames) { return frames * 1000L / rate; }
}
