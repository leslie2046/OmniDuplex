package cc.omniduplex.realtime;

import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import okhttp3.mockwebserver.RecordedRequest;
import okio.ByteString;
import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import java.util.Arrays;
import java.util.Collections;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

import static org.junit.Assert.*;

public class RealtimeClientTest {
    private MockWebServer server;
    private SocketPeer peer;
    private RealtimeClient client;
    private Observer observer;

    static JSONObject json(Object... entries) {
        JSONObject value = new JSONObject();
        try { for (int i = 0; i < entries.length; i += 2) value.put((String) entries[i], entries[i + 1]); }
        catch (Exception e) { throw new AssertionError(e); }
        return value;
    }
    static JSONArray array(Object... values) { JSONArray a = new JSONArray(); for (Object v : values) a.put(v); return a; }
    static JSONObject parse(String v) { try { return new JSONObject(v); } catch (Exception e) { throw new AssertionError(e); } }

    static final class SocketPeer extends WebSocketListener {
        volatile WebSocket socket;
        final LinkedBlockingQueue<JSONObject> incoming = new LinkedBlockingQueue<>();
        @Override public void onOpen(WebSocket s, Response r) { socket = s; }
        @Override public void onMessage(WebSocket s, String text) { incoming.add(parse(text)); }
        @Override public void onClosing(WebSocket s, int code, String reason) { s.close(code, null); }
        void send(JSONObject frame) { assertNotNull(socket); assertTrue(socket.send(frame.toString())); }
        JSONObject take(String type) throws Exception {
            JSONObject e = incoming.poll(5, TimeUnit.SECONDS); assertNotNull("expected " + type, e);
            assertEquals(type, e.getString("type")); return e;
        }
        void noFrame() throws Exception { assertNull(incoming.poll(200, TimeUnit.MILLISECONDS)); }
    }
    static final class Observer extends RealtimeClient.Listener {
        final LinkedBlockingQueue<RealtimeClient.State> states = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> errors = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> text = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> reasoning = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> asr = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> speech = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> function = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<byte[]> audio = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> done = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> events = new LinkedBlockingQueue<>();
        @Override public void onState(RealtimeClient.State s) { states.add(s); }
        @Override public void onError(String code, String request, String response) { errors.add(code); }
        @Override public void onReasoningDelta(String r,String s,String d) { reasoning.add(r+":"+s+":"+d); }
        @Override public void onReasoningDone(String r,String s,String status,Long duration) { reasoning.add(r+":"+s+":"+status+":"+duration); }
        @Override public void onText(String r, String i, String t, boolean audio, boolean end) { text.add(t + ":" + end); }
        @Override public void onTranscription(String i,String t,long rev,boolean end,boolean discard) { asr.add(t + ":" + rev + ":" + end); }
        @Override public void onSpeech(String id,String state,String r) { speech.add(state); }
        @Override public void onFunction(String id,String rid,String name,JSONObject arguments) { function.add(id + ":" + name); }
        @Override public void onAudio(String r,String i,byte[] pcm,int rate) { audio.add(pcm); }
        @Override public void onResponseDone(String id,String status,String reason) { done.add(id + ":" + status); }
        @Override public void onEvent(JSONObject event) { events.add(event.optString("type")); }
        void state(RealtimeClient.State expected) throws Exception {
            long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
            while (System.nanoTime() < end) {
                RealtimeClient.State s = states.poll(100, TimeUnit.MILLISECONDS);
                if (s == expected) return;
            }
            fail("missing state " + expected);
        }
        void event(String expected) throws Exception {
            long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
            while (System.nanoTime() < end) if (expected.equals(events.poll(100, TimeUnit.MILLISECONDS))) return;
            fail("missing event " + expected);
        }
    }

    @Before public void setup() throws Exception {
        server = new MockWebServer(); peer = new SocketPeer(); observer = new Observer();
        server.enqueue(new MockResponse().withWebSocketUpgrade(peer)); server.start();
    }
    @After public void cleanup() throws Exception {
        if (client != null) client.close();
        server.shutdown();
    }
    private void start(RealtimeClient.SessionOptions options) throws Exception {
        client = new RealtimeClient("ws://127.0.0.1:" + server.getPort(), observer, null,
                Collections.<String>emptySet(), true);
        assertTrue(client.connect("test_fixture_only", "device_1", options));
        RecordedRequest request = server.takeRequest(5, TimeUnit.SECONDS);
        assertNotNull(request); assertEquals("/v1/realtime?model=cascade&protocol=od-v2", request.getPath());
        assertEquals("Bearer test_fixture_only", request.getHeader("Authorization"));
        assertEquals("device_1", request.getHeader("X-OmniDuplex-User-Id"));
        assertNull(request.getHeader("Origin"));
    }
    private JSONObject config() throws Exception {
        JSONObject request = peer.take("session.update").getJSONObject("session");
        peer.send(json("type", "session.created", "session", json("id", "session1")));
        request.put("id", "session1"); request.put("model", "cascade");
        return request;
    }
    private void confirm(JSONObject cfg) throws Exception {
        peer.send(json("type", "session.updated", "session", cfg)); observer.state(RealtimeClient.State.READY);
    }
    private void created(String rid, JSONObject metadata) {
        peer.send(json("type", "response.created", "response", json("id", rid, "status", "in_progress", "metadata", metadata)));
    }
    private void terminal(String rid,String status) {
        peer.send(json("type", "response.done", "response", json("id", rid, "status", status)));
    }
    private void audio(String rid, byte[] bytes) {
        peer.send(json("type","response.output_audio.delta","response_id",rid,"item_id","item_" + rid,
                "sample_rate_hz",24000,"delta",ByteString.of(bytes).base64()));
    }
    private void playbackReceipt(String rid,long ms) {
        peer.send(json("type","playback.acknowledged","event",json("type","playback.acknowledged",
                "session_id","session1","item_id","item_" + rid,"played_ms",ms,"committed_ms",ms)));
    }
    private RealtimeClient.SessionOptions textOptions() {
        return new RealtimeClient.SessionOptions.Builder().input(RealtimeClient.Input.TEXT)
                .output(RealtimeClient.Output.TEXT).build();
    }
    private RealtimeClient.SessionOptions voiceOptions() {
        return new RealtimeClient.SessionOptions.Builder().input(RealtimeClient.Input.VOICE_AND_TEXT)
                .output(RealtimeClient.Output.AUDIO).build();
    }

    @Test public void reasoningOptInIsSeparateAndBoundedByResponse() throws Exception {
        client = new RealtimeClient("ws://127.0.0.1:" + server.getPort(), observer, null,
                Collections.singleton("reasoning"), true);
        assertTrue(client.connect("test_fixture_only", "device_1", textOptions()));
        RecordedRequest request = server.takeRequest(5, TimeUnit.SECONDS);
        assertEquals("/v1/realtime?model=cascade&protocol=od-v2&diagnostics=reasoning", request.getPath());
        confirm(config());
        created("r",json());
        peer.send(json("type","response.reasoning_summary_text.delta","response_id","other","segment_id","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","delta","wrong"));
        peer.send(json("type","response.reasoning_summary_text.delta","response_id","r","segment_id","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","delta","opaque","signature","private"));
        peer.send(json("type","response.reasoning_summary_text.delta","response_id","r","segment_id","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","delta","public"));
        assertEquals("r:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:public",observer.reasoning.poll(5,TimeUnit.SECONDS));
        peer.send(json("type","response.reasoning_summary_text.done","response_id","r","segment_id","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status","completed","duration_ms",9));
        assertEquals("r:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:completed:9",observer.reasoning.poll(5,TimeUnit.SECONDS));
        peer.send(json("type","response.reasoning_summary_text.delta","response_id","r","segment_id","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","delta","late"));
        terminal("r","completed");
        assertEquals("r:completed",observer.done.poll(5,TimeUnit.SECONDS));
        assertNull(observer.reasoning.poll(200,TimeUnit.MILLISECONDS));
        assertNull(observer.text.poll(200,TimeUnit.MILLISECONDS));
        assertFalse(observer.events.contains("response.reasoning_summary_text.delta"));
    }

    @Test public void reasoningUnsubscribedNeverCallsAnyCallback() throws Exception {
        start(textOptions()); confirm(config()); created("r",json());
        peer.send(json("type","response.reasoning_summary_text.delta","response_id","r","segment_id","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","delta","public"));
        terminal("r","completed");
        assertEquals("r:completed",observer.done.poll(5,TimeUnit.SECONDS));
        assertNull(observer.reasoning.poll(200,TimeUnit.MILLISECONDS));
        assertFalse(observer.events.contains("response.reasoning_summary_text.delta"));
    }

    @Test public void textAckBeforeCreateAndFinalTextReplacesDelta() throws Exception {
        start(textOptions());
        JSONObject cfg = config(); assertEquals("text",cfg.getJSONArray("output_modalities").getString(0));
        assertNull(client.sendText("too early"));
        confirm(cfg);
        assertFalse(client.sendAudio(new byte[640]));
        String item = client.sendText("17+25"); assertNotNull(item);
        JSONObject sent = peer.take("conversation.item.create").getJSONObject("item");
        assertEquals(item,sent.getString("id")); peer.noFrame();
        peer.send(json("type","conversation.item.added","item",sent));
        peer.take("response.create"); created("r1",json());
        peer.send(json("type","response.output_text.delta","response_id","r1","item_id","item_r1","delta","42"));
        peer.send(json("type","response.output_text.done","response_id","r1","item_id","item_r1","text","42"));
        terminal("r1","completed");
        assertEquals("42:false",observer.text.poll(5,TimeUnit.SECONDS));
        assertEquals("42:true",observer.text.poll(5,TimeUnit.SECONDS));
        assertEquals("r1:completed",observer.done.poll(5,TimeUnit.SECONDS));
        assertTrue(client.disconnect()); peer.take("session.close");
        peer.send(json("type","session.closed")); observer.state(RealtimeClient.State.CLOSED);
    }

    @Test public void finalTextJudgeNoReleasesOnlyMatchingInput() throws Exception {
        start(textOptions()); JSONObject cfg = config(); confirm(cfg);
        String item = client.sendText("嗯"); assertNotNull(item);
        JSONObject sent = peer.take("conversation.item.create").getJSONObject("item");
        peer.send(json("type","conversation.item.added","item",sent));
        peer.take("response.create");
        peer.send(json("type","overlap.decision","reason","text_listen",
                "metadata",json("input_item_id","unrelated")));
        observer.event("overlap.decision");
        assertNull(client.sendText("too early"));
        peer.send(json("type","overlap.decision","reason","text_listen",
                "metadata",json("input_item_id",item)));
        observer.event("overlap.decision");
        assertNotNull(client.sendText("下一问"));
        peer.take("conversation.item.create");
        assertNull(observer.errors.poll(100,TimeUnit.MILLISECONDS));
    }

    @Test public void voiceClockPartialRevisionAndActualReceipt() throws Exception {
        start(voiceOptions()); JSONObject cfg = config(); confirm(cfg);
        assertTrue(client.sendAudio(new byte[640])); assertTrue(client.sendAudio(new byte[640]));
        JSONObject first = peer.take("input_audio_buffer.append"), second = peer.take("input_audio_buffer.append");
        assertEquals(20,first.getInt("audio_end_ms")); assertEquals(40,second.getInt("audio_end_ms"));
        assertEquals(640,ByteString.decodeBase64(first.getString("audio")).size());
        assertFalse(client.commitAudio());
        peer.send(json("type","conversation.item.input_audio_transcription.partial","item_id","input1","revision",1,"partial_transcript","你"));
        peer.send(json("type","conversation.item.input_audio_transcription.partial","item_id","input1","revision",2,"partial_transcript","你好"));
        peer.send(json("type","conversation.item.input_audio_transcription.partial","item_id","input1","revision",1,"partial_transcript","旧"));
        peer.send(json("type","conversation.item.input_audio_transcription.completed","item_id","input1","transcript","您好"));
        assertEquals("你:1:false",observer.asr.poll(5,TimeUnit.SECONDS));
        assertEquals("你好:2:false",observer.asr.poll(5,TimeUnit.SECONDS));
        assertEquals("您好:0:true",observer.asr.poll(5,TimeUnit.SECONDS));
        created("voice1",json()); audio("voice1",new byte[960]);
        assertEquals(960,observer.audio.poll(5,TimeUnit.SECONDS).length);
        peer.noFrame(); // receiving audio never ACKs it.
        assertFalse(client.acknowledgePlayback(new PlaybackProgress("voice1","wrong",20)));
        assertFalse(client.acknowledgePlayback(new PlaybackProgress("voice1","item_voice1",21)));
        assertTrue(client.acknowledgePlayback(new PlaybackProgress("voice1","item_voice1",20)));
        assertEquals(20,peer.take("playback.ack").getLong("committed_ms"));
        terminal("voice1","completed"); assertEquals("voice1:completed",observer.done.poll(5,TimeUnit.SECONDS));
        assertNull(client.sendText("not drained"));
        playbackReceipt("voice1",20); observer.event("playback.acknowledged");
        assertNotNull(client.sendText("next"));
    }

    @Test public void fractionalPcmAckUsesCumulativeFloor() throws Exception {
        start(voiceOptions()); confirm(config());
        created("fractional",json()); audio("fractional",new byte[62]);
        assertEquals(62,observer.audio.poll(5,TimeUnit.SECONDS).length);
        audio("fractional",new byte[62]);
        assertEquals(62,observer.audio.poll(5,TimeUnit.SECONDS).length);
        assertFalse(client.acknowledgePlayback(new PlaybackProgress("fractional","item_fractional",3)));
        assertTrue(client.acknowledgePlayback(new PlaybackProgress("fractional","item_fractional",2)));
        assertEquals(2,peer.take("playback.ack").getLong("committed_ms"));
        terminal("fractional","completed");
        assertEquals("fractional:completed",observer.done.poll(5,TimeUnit.SECONDS));
        playbackReceipt("fractional",2); observer.event("playback.acknowledged");
        assertNotNull(client.sendText("next"));
    }

    @Test public void speechHasOwnSequenceAndPlaybackCompletion() throws Exception {
        start(voiceOptions()); JSONObject cfg = config().put("omniduplex_speech","incremental"); confirm(cfg);
        String id = client.speak("通知"); assertNotNull(id);
        JSONObject append = peer.take("speech_text_buffer.append");
        assertEquals(id,append.getString("request_id")); assertEquals(0,append.getInt("seq"));
        peer.noFrame();
        peer.send(json("type","speech_text_buffer.updated","request_id",id,"next_seq",1,"state","buffering","committed",false));
        assertEquals(1,peer.take("speech_text_buffer.commit").getInt("seq"));
        created("speech_r",json("source","speech","request_id",id));
        audio("speech_r",new byte[960]); assertNotNull(observer.audio.poll(5,TimeUnit.SECONDS));
        terminal("speech_r","completed"); assertEquals("speech_r:completed",observer.done.poll(5,TimeUnit.SECONDS));
        assertNull(client.speak("still playing"));
        assertTrue(client.acknowledgePlayback(new PlaybackProgress("speech_r","item_speech_r",20)));
        peer.take("playback.ack");
        playbackReceipt("speech_r",20);
        String state = null;
        for (int i = 0; i < 4; i++) {
            state = observer.speech.poll(5,TimeUnit.SECONDS); if ("played".equals(state)) break;
        }
        assertEquals("played",state);
        assertNotNull(client.speak("next"));
    }

    @Test public void cancelDropsLateAudioAndDoesNotReplay() throws Exception {
        start(voiceOptions()); confirm(config());
        created("old",json()); audio("old",new byte[960]); assertNotNull(observer.audio.poll(5,TimeUnit.SECONDS));
        assertTrue(client.cancelResponse("old")); assertEquals("old",peer.take("response.cancel").getString("response_id"));
        audio("old",new byte[960]); terminal("old","cancelled");
        assertEquals("old:cancelled",observer.done.poll(5,TimeUnit.SECONDS));
        assertNull(observer.audio.poll(200,TimeUnit.MILLISECONDS));
        assertFalse(client.acknowledgePlayback(new PlaybackProgress("old","item_old",20)));
        created("new",json()); audio("new",new byte[960]); assertNotNull(observer.audio.poll(5,TimeUnit.SECONDS));
        peer.socket.close(1011,"fixture");
        observer.state(RealtimeClient.State.CLOSED);
        assertFalse(client.sendAudio(new byte[640]));
    }

    @Test public void functionExactlyOnceAndContinuationAfterAck() throws Exception {
        RealtimeClient.FunctionSpec f = new RealtimeClient.FunctionSpec("read_volume","fixture",json("type","object"));
        start(new RealtimeClient.SessionOptions.Builder().input(RealtimeClient.Input.TEXT)
                .output(RealtimeClient.Output.TEXT).function(f).build());
        confirm(config()); created("function_r",json());
        JSONObject call = json("type","response.function_call_arguments.done","response_id","function_r",
                "call_id","call1","name","read_volume","arguments","{}");
        peer.send(call); peer.send(call);
        assertEquals("call1:read_volume",observer.function.poll(5,TimeUnit.SECONDS));
        assertNull(observer.function.poll(200,TimeUnit.MILLISECONDS));
        assertTrue(client.completeFunction("call1","35")); assertFalse(client.completeFunction("call1","35"));
        JSONObject result = peer.take("conversation.item.create").getJSONObject("item");
        assertEquals("call1",result.getString("call_id"));
        assertFalse(client.continueAfterFunctions("function_r"));
        terminal("function_r","completed");
        assertEquals("function_r:completed",observer.done.poll(5,TimeUnit.SECONDS));
        peer.send(json("type","conversation.item.added","item",result)); observer.event("conversation.item.added");
        assertTrue(client.continueAfterFunctions("function_r")); peer.take("response.create");
        assertFalse(client.continueAfterFunctions("function_r"));
    }

    @Test public void rejectsWrongReadbackAndDoesNotSendPcm() throws Exception {
        start(voiceOptions());
        JSONObject cfg = config(); cfg.put("input_modalities",array("text"));
        peer.send(json("type","session.updated","session",cfg));
        observer.state(RealtimeClient.State.CLOSED);
        assertEquals("invalid_realtime_event",observer.errors.poll(5,TimeUnit.SECONDS));
        assertFalse(client.sendAudio(new byte[640]));
    }

    @Test public void outputChangeConfirmedAndRecoverableTurnError() throws Exception {
        start(voiceOptions()); JSONObject cfg = config(); confirm(cfg);
        assertTrue(client.updateOutput(RealtimeClient.Output.TEXT));
        JSONObject update = peer.take("session.update").getJSONObject("session");
        assertEquals("text",update.getJSONArray("output_modalities").getString(0));
        cfg.put("output_modalities",array("text"));
        peer.send(json("type","session.updated","session",cfg));
        observer.event("session.updated"); observer.event("session.updated");
        assertNull(client.speak("not in audio mode"));
        peer.send(json("type","error","error",json("code","api_llm_turn_failed")));
        assertEquals("api_llm_turn_failed",observer.errors.poll(5,TimeUnit.SECONDS));
        assertEquals(RealtimeClient.State.READY,client.getState());
    }


    static final class Sink implements PcmPlayback {
        final LinkedBlockingQueue<String> tokens = new LinkedBlockingQueue<>();
        final LinkedBlockingQueue<String> ducks = new LinkedBlockingQueue<>();
        @Override public boolean enqueue(String id, String item, byte[] pcm, int rate) { tokens.add(id); return true; }
        @Override public PlaybackProgress clear(String id) { return null; }
        @Override public void setDucked(String id, float volume) { ducks.add("duck:" + id); }
        @Override public void restore(String id) { ducks.add("restore:" + id); }
        @Override public void completed(String id) {}
        @Override public void close() {}
    }

    @Test public void playbackEpochAndSemanticRestoreIsolation() throws Exception {
        Sink sink = new Sink();
        client = new RealtimeClient("ws://127.0.0.1:" + server.getPort(), observer, sink,
                Collections.<String>emptySet(), true);
        RealtimeClient.SessionOptions options = new RealtimeClient.SessionOptions.Builder()
                .input(RealtimeClient.Input.VOICE_AND_TEXT).output(RealtimeClient.Output.AUDIO)
                .overlap(RealtimeClient.Overlap.SEMANTIC).build();
        assertTrue(client.connect("fixture",null,options));
        confirm(config().put("omniduplex_semantic_interrupt",true));
        created("same_id",json()); audio("same_id",new byte[960]);
        String old = sink.tokens.poll(5,TimeUnit.SECONDS); assertNotNull(old);
        peer.send(json("type","input_audio_buffer.speech_started","item_id","input1"));
        assertEquals("duck:" + old,sink.ducks.poll(5,TimeUnit.SECONDS));
        peer.send(json("type","overlap.decision","reason","semantic_interrupt_restore",
                "metadata",json("input_item_id","wrong","response_id","same_id")));
        assertNull(sink.ducks.poll(200,TimeUnit.MILLISECONDS));
        peer.send(json("type","overlap.decision","reason","semantic_interrupt_restore",
                "metadata",json("input_item_id","input1","response_id","same_id")));
        assertEquals("restore:" + old,sink.ducks.poll(5,TimeUnit.SECONDS));
        assertTrue(client.acknowledgePlayback(new PlaybackProgress(old,"item_same_id",20)));
        assertEquals("same_id",peer.take("playback.ack").getString("response_id"));
        peer.socket.close(1011,"fixture"); observer.state(RealtimeClient.State.CLOSED);
        peer = new SocketPeer(); server.enqueue(new MockResponse().withWebSocketUpgrade(peer));
        assertTrue(client.connect("fixture",null,options)); confirm(config().put("omniduplex_semantic_interrupt",true));
        created("same_id",json()); audio("same_id",new byte[960]);
        String current = sink.tokens.poll(5,TimeUnit.SECONDS);
        assertNotNull(current); assertNotEquals(old,current);
        assertFalse(client.acknowledgePlayback(new PlaybackProgress(old,"item_same_id",20)));
        peer.noFrame();
        assertTrue(client.acknowledgePlayback(new PlaybackProgress(current,"item_same_id",20)));
        peer.take("playback.ack");
    }

    @Test public void authenticationFailureClosesWithoutRetry() throws Exception {
        server.shutdown();
        server = new MockWebServer();
        server.enqueue(new MockResponse().setResponseCode(401)); server.start();
        client = new RealtimeClient("ws://127.0.0.1:" + server.getPort(), observer, null,
                Collections.<String>emptySet(), true);
        assertTrue(client.connect("invalid_fixture",null,textOptions()));
        observer.state(RealtimeClient.State.CLOSED);
        assertEquals("handshake_http_401",observer.errors.poll(5,TimeUnit.SECONDS));
        assertEquals(1,server.getRequestCount());
        assertNull(client.sendText("never sent"));
    }

    @Test public void speechErrorIsScopedAndDoesNotReplay() throws Exception {
        start(voiceOptions()); confirm(config().put("omniduplex_speech","buffered"));
        String first = client.speak("通知"); assertNotNull(first);
        peer.take("speech_text_buffer.append");
        peer.send(json("type","error","error",json("code","speech_busy","request_id",first)));
        assertEquals("speech_busy",observer.errors.poll(5,TimeUnit.SECONDS));
        assertEquals(RealtimeClient.State.READY,client.getState());
        peer.noFrame();
        String second = client.speak("新的通知");
        assertNotNull(second); assertNotEquals(first,second);
        assertEquals(second,peer.take("speech_text_buffer.append").getString("request_id"));
    }

    @Test public void endpointRejectsExternalPlaintextAndUrlSecrets() {
        try { new RealtimeClient("ws://example.com",observer,null); fail(); } catch (IllegalArgumentException expected) {}
        try { new RealtimeClient("wss://example.com?key=bad",observer,null); fail(); } catch (IllegalArgumentException expected) {}
    }
}
