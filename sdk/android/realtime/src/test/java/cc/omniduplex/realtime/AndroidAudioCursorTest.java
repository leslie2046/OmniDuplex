package cc.omniduplex.realtime;

import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class AndroidAudioCursorTest {
    @Test public void onlyPlaybackHeadCountsNotBufferedOrWritten() {
        PlaybackHeadCursor cursor = new PlaybackHeadCursor(24000);
        assertEquals(0, cursor.observe(0, 4800));
        assertEquals(1200, cursor.observe(1200, 4800));
        assertEquals(50, cursor.floorMs(cursor.frames()));
        assertEquals(4800, cursor.observe(9999, 4800));
        assertEquals(4800, cursor.observe(4200, 4800));
    }

    @Test public void floorCumulativeBoundaryNotEachFragment() {
        PlaybackHeadCursor cursor = new PlaybackHeadCursor(24000);
        assertEquals(1, cursor.floorMs(31));
        assertEquals(2, cursor.floorMs(62));
        assertEquals(3, cursor.floorMs(93));
        assertEquals(12386, cursor.floorMs(297277));
    }

    @Test public void wrapsUnsignedHeadWithoutRegressing() {
        PlaybackHeadCursor cursor = new PlaybackHeadCursor(24000);
        long before = 0xfffffff0L;
        long written = (1L << 32) + 32L;
        assertEquals(before, cursor.observe((int) before, written));
        assertEquals((1L << 32) + 16, cursor.observe(16, written));
        assertEquals((1L << 32) + 16, cursor.observe(12, written));
        assertEquals(written, cursor.observe(35, written));
    }
}
