package cc.omniduplex.realtime;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import okio.ByteString;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * One socket at a time, only the public OD-v2 Gateway. No auto-replay, no credential persistence.
 * All inputs return acceptance for local send/queueing, never a server-success guarantee.
 */
public final class RealtimeClient implements AutoCloseable {
    public enum Input { TEXT, VOICE_AND_TEXT }
    public enum Output {
        TEXT("text"), AUDIO("audio");
        final String wire; Output(String wire) { this.wire = wire; }
    }
    public enum Overlap {
        IMMEDIATE("barge_in_on_speech"), LISTEN_ONLY("listen_only"), SEMANTIC("semantic_interrupt");
        final String wire; Overlap(String wire) { this.wire = wire; }
    }
    public enum Busy {
        REJECT("reject"), WAIT("wait");
        final String wire; Busy(String wire) { this.wire = wire; }
    }
    public enum State { IDLE, CONNECTING, CONFIGURING, READY, CLOSING, CLOSED }

    public static final class FunctionSpec {
        public final String name, description;
        private final JSONObject schema;
        public FunctionSpec(String name, String description, JSONObject schema) {
            require(name != null && name.matches("[A-Za-z0-9_-]{1,64}") && description != null
                    && schema != null && "object".equals(str(schema, "type")), "Invalid function schema");
            this.name = name; this.description = description; this.schema = parse(schema.toString());
        }
    }
    /** Null input or overlap inherits application policy. Use Builder for explicit options. */
    public static final class SessionOptions {
        public final Input input;
        public final Output output;
        public final Overlap overlap;
        public final boolean manualVoiceTurns;
        public final String instructions;
        public final Integer maxOutputTokens;
        public final Double temperature;
        public final float duckVolume;
        public final List<FunctionSpec> functions;
        private SessionOptions(Builder b) {
            input = b.input; output = b.output; overlap = b.overlap; manualVoiceTurns = b.manualVoiceTurns;
            instructions = b.instructions; maxOutputTokens = b.maxOutputTokens; temperature = b.temperature;
            duckVolume = b.duckVolume; functions = Collections.unmodifiableList(new ArrayList<>(b.functions));
            require(output != null && duckVolume >= 0 && duckVolume <= 1, "Invalid options");
            require(input != Input.TEXT || overlap == null, "Text input has no overlap");
            require(!manualVoiceTurns || input == Input.VOICE_AND_TEXT, "Manual voice requires explicit voice input");
            require(overlap != Overlap.SEMANTIC || (input != Input.TEXT && output == Output.AUDIO && !manualVoiceTurns),
                    "Semantic interruption requires automatic voice and audio output");
            require(maxOutputTokens == null || maxOutputTokens > 0, "Invalid max tokens");
            require(temperature == null || (!temperature.isNaN() && !temperature.isInfinite()), "Invalid temperature");
            Set<String> names = new HashSet<>();
            for (FunctionSpec spec : functions) require(spec != null && names.add(spec.name), "Duplicate function");
            require(functions.size() <= 32, "Too many functions");
        }
        public static final class Builder {
            private Input input;
            private Output output = Output.AUDIO;
            private Overlap overlap;
            private boolean manualVoiceTurns;
            private String instructions;
            private Integer maxOutputTokens;
            private Double temperature;
            private float duckVolume = 0.25f;
            private final List<FunctionSpec> functions = new ArrayList<>();
            public Builder input(Input v) { input = v; return this; }
            public Builder output(Output v) { output = v; return this; }
            public Builder overlap(Overlap v) { overlap = v; return this; }
            public Builder manualVoiceTurns(boolean v) { manualVoiceTurns = v; return this; }
            public Builder instructions(String v) { instructions = v; return this; }
            public Builder maxOutputTokens(int v) { maxOutputTokens = v; return this; }
            public Builder temperature(double v) { temperature = v; return this; }
            public Builder duckVolume(float v) { duckVolume = v; return this; }
            public Builder function(FunctionSpec v) { functions.add(v); return this; }
            public SessionOptions build() { return new SessionOptions(this); }
        }
    }

    /**
     * Callbacks are ordered on a bounded background executor; marshal UI changes to main.
     * onText delta is incremental; final text replaces the accumulated draft.
     * onTranscription partial is a revisable snapshot, never concatenate revisions.
     * onEvent omits raw audio delta bytes; use onAudio only when no player is supplied.
     */
    public static class Listener {
        public void onState(State state) {}
        public void onSession(JSONObject session) {}
        public void onTranscription(String itemId, String text, long revision, boolean finalValue, boolean discarded) {}
        public void onText(String responseId, String itemId, String text, boolean audioTranscript, boolean finalValue) {}
        /** Explicitly subscribed provider-public summary, never ordinary reply text. */
        public void onReasoningDelta(String responseId, String segmentId, String delta) {}
        /** Terminal for an observed summary segment. Duration absent for lifecycle fallback. */
        public void onReasoningDone(String responseId, String segmentId, String status, Long durationMs) {}
        public void onAudio(String responseId, String itemId, byte[] pcm, int sampleRateHz) {}
        public void onResponseDone(String responseId, String status, String reason) {}
        /** Validate arguments against your registered schema and enforce local authorization before executing. */
        public void onFunction(String callId, String responseId, String name, JSONObject arguments) {}
        public void onSpeech(String requestId, String state, String responseId) {}
        public void onError(String code, String requestId, String responseId) {}
        public void onEvent(JSONObject event) {}
    }

    private static final int MAX_IDS = 4096;
    private static final int MAX_FRAME_CHARS = 2 * 1024 * 1024;
    private static final long MAX_SEND_QUEUE = 512 * 1024;
    private static final Set<String> TURN_ERRORS = new HashSet<>(Arrays.asList(
            "api_asr_turn_failed", "api_llm_turn_failed", "api_tts_turn_failed",
            "native_tts_input_stream_closed", "request_context_budget_exceeded"));
    private final Object lock = new Object();
    private final String url;
    private final boolean reasoningSubscribed;
    private final Listener listener;
    private final PcmPlayback player;
    private final OkHttpClient network = new OkHttpClient.Builder().followRedirects(false)
            .followSslRedirects(false).retryOnConnectionFailure(false).connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.SECONDS).build();
    private final ScheduledThreadPoolExecutor timer = new ScheduledThreadPoolExecutor(1);
    private final ThreadPoolExecutor callbacks = new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS,
            new ArrayBlockingQueue<Runnable>(64), new ThreadPoolExecutor.AbortPolicy());

    private volatile State state = State.IDLE;
    private volatile long generation;
    private boolean disposed;
    private WebSocket socket;
    private ScheduledFuture<?> timeout, heartbeat, textTimeout;
    private SessionOptions options;
    private String sessionId, overlap, speechCapability, pendingText, waitingText, activeResponse, duckInput, duckResponse;
    private List<String> input;
    private Output output, pendingOutput;
    private boolean ackOnly, inputPcm, pendingResponse, manualVoiceConfirmed;
    private long inputSamples;
    private final Set<String> seenResponses = new LinkedHashSet<>(), retiredInputs = new LinkedHashSet<>(), usedCalls = new LinkedHashSet<>(), acceptedSpeechIds = new LinkedHashSet<>();
    private final Map<String, Reply> replies = new LinkedHashMap<>();
    private final Map<String, Long> partials = new HashMap<>();
    private final Map<String, Call> calls = new HashMap<>();
    private Speech speech;
    private int speechCount;

    private static final class Reply {
        final Output output;
        final boolean ackOnly;
        String terminal, item;
        boolean rejected, continued, serverContinues, speech;
        int reasoningBytes, reasoningChunks;
        final Map<String, Boolean> reasoning = new LinkedHashMap<>();
        int rate;
        long samples, sentAck, receivedAck;
        final Map<String, StringBuilder> text = new HashMap<>();
        final Set<String> textDone = new HashSet<>(), callIds = new HashSet<>();
        Reply(Output output, boolean ackOnly) { this.output = output; this.ackOnly = ackOnly; }
        long expectedMs() { return rate > 0 ? Math.round(samples * 1000.0 / rate) : 0L; }
    }
    private static final class Call {
        final String responseId;
        String item;
        boolean finished, ack;
        ScheduledFuture<?> expiry;
        Call(String id) { responseId = id; }
    }
    private static final class Speech {
        final String id = newId(), busy;
        final ArrayDeque<String> queue = new ArrayDeque<>();
        int sent, accepted, chars;
        boolean commitWanted, commitSent, cancelling;
        String responseId;
        ScheduledFuture<?> expiry;
        Speech(Busy v) { busy = v.wire; }
    }

    public RealtimeClient(String endpoint, Listener listener, PcmPlayback player) {
        this(endpoint, listener, player, Collections.<String>emptySet(), false);
    }
    /** Insecure transport may only be enabled explicitly for loopback offline tests. */
    public RealtimeClient(String endpoint, Listener listener, PcmPlayback player, Set<String> diagnostics,
                          boolean allowInsecureLoopbackForTests) {
        URI u = URI.create(endpoint);
        String scheme = u.getScheme(), host = u.getHost(), path = u.getPath();
        boolean local = Arrays.asList("127.0.0.1", "localhost", "::1", "[::1]").contains(host);
        require(("wss".equals(scheme) || (allowInsecureLoopbackForTests && local && "ws".equals(scheme)))
                && host != null && u.getUserInfo() == null && u.getRawQuery() == null && u.getFragment() == null
                && (path == null || path.isEmpty() || "/".equals(path) || "/v1/realtime".equals(path)),
                "Use a trusted WSS Gateway endpoint without query or credentials");
        require(diagnostics != null, "Diagnostics required");
        List<String> subscriptions = new ArrayList<>(diagnostics);
        for (String s : subscriptions) require("performance".equals(s) || "mcp".equals(s) || "reasoning".equals(s), "Invalid subscription");
        reasoningSubscribed = diagnostics.contains("reasoning");
        Collections.sort(subscriptions);
        String suffix = "";
        for (String s : subscriptions) suffix += suffix.isEmpty() ? "&diagnostics=" + s : "," + s;
        url = scheme + "://" + u.getRawAuthority() + "/v1/realtime?model=cascade&protocol=od-v2" + suffix;
        this.listener = listener != null ? listener : new Listener(); this.player = player;
        // removeOnCancelPolicy was added to Android later than API21. Explicit purge is portable.
    }

    public State getState() { return state; }
    public boolean canSendAudio() {
        synchronized (lock) { return ready() && inputPcm && input != null && input.contains("audio"); }
    }
    long sessionEpoch() { return generation; }
    boolean sendCapturedAudio(long epoch, byte[] pcm) {
        synchronized (lock) { return epoch == generation && sendAudio(pcm); }
    }
    void abortAudio(long epoch, String code) {
        synchronized (lock) { if (current(epoch)) fail(code); }
    }

    public boolean connect(String apiKey, String userId, SessionOptions session) {
        synchronized (lock) {
            if (disposed || (state != State.IDLE && state != State.CLOSED)) return false;
            require(apiKey != null && apiKey.matches("[!-~]{1,8192}"), "Invalid application key");
            require(userId == null || userId.matches("[A-Za-z0-9_.:-]{1,128}"), "Invalid user id");
            require(session != null, "Session options required");
            options = session; resetSession(); final long token = ++generation;
            Request.Builder request = new Request.Builder().url(url).header("Authorization", "Bearer " + apiKey);
            if (userId != null) request.header("X-OmniDuplex-User-Id", userId);
            changeState(State.CONNECTING);
            socket = network.newWebSocket(request.build(), new WebSocketListener() {
                @Override public void onOpen(WebSocket ws, Response response) {
                    synchronized (lock) {
                        if (!current(token)) { ws.cancel(); return; }
                        changeState(State.CONFIGURING);
                        send(obj("type", "session.update", "session", config(session)));
                    }
                }
                @Override public void onMessage(WebSocket ws, String text) {
                    synchronized (lock) {
                        if (!current(token)) return;
                        try { require(text.length() <= MAX_FRAME_CHARS, "Frame limit"); receive(parse(text)); }
                        catch (RuntimeException e) { fail("invalid_realtime_event"); }
                    }
                }
                @Override public void onMessage(WebSocket ws, ByteString bytes) {
                    synchronized (lock) { if (current(token)) fail("unexpected_binary_frame"); }
                }
                @Override public void onClosing(WebSocket ws, int code, String reason) {
                    synchronized (lock) {
                        if (!current(token)) return;
                        ws.close(code, null);
                        boolean unexpected = state != State.CLOSING;
                        finish();
                        if (unexpected) report("socket_closed_" + code, null, null);
                    }
                }
                @Override public void onClosed(WebSocket ws, int code, String reason) {
                    synchronized (lock) { if (current(token)) finish(); }
                }
                @Override public void onFailure(WebSocket ws, Throwable t, Response response) {
                    synchronized (lock) {
                        // Never expose the exception message, handshake URL, headers or body.
                        if (current(token)) fail(response != null ? "handshake_http_" + response.code() : "socket_failure");
                    }
                }
            });
            armTimeout(15, "session_configuration_timeout");
            return true;
        }
    }

    private JSONObject config(SessionOptions o) {
        JSONObject s = obj("type", "realtime", "output_modalities", array(o.output.wire));
        if (o.input != Input.TEXT || o.output == Output.AUDIO)
            put(s, "audio", obj("input", obj("format", pcmFormat(16000)), "output", obj("format", pcmFormat(24000))));
        if (o.input != null) put(s, "input_modalities", o.input == Input.TEXT ? array("text") : array("text", "audio"));
        if (o.output == Output.AUDIO) put(s, "playback_commit_policy", "ack_only");
        if (o.overlap != null) put(s, "overlap_policy", o.overlap.wire);
        if (o.input == Input.TEXT || o.manualVoiceTurns) {
            put(s, "turn_detection", JSONObject.NULL); put(s, "extra_body", obj("auto_response", false));
        }
        if (o.instructions != null) put(s, "instructions", o.instructions);
        if (o.maxOutputTokens != null) put(s, "max_output_tokens", o.maxOutputTokens);
        if (o.temperature != null) put(s, "temperature", o.temperature);
        if (!o.functions.isEmpty()) {
            JSONArray a = new JSONArray();
            for (FunctionSpec f : o.functions) a.put(obj("type", "function", "name", f.name,
                    "description", f.description, "parameters", f.schema));
            put(s, "tools", a);
        }
        return s;
    }

    /** Exactly 640 bytes = 20 ms, mono PCM16LE 16 kHz. False means stop, not retry or buffer. */
    public boolean sendAudio(byte[] pcm) {
        synchronized (lock) {
            if (!ready() || !inputPcm || input == null || !input.contains("audio") ||
                    pcm == null || pcm.length != 640) return false;
            long next = inputSamples + 320;
            if (!send(obj("type", "input_audio_buffer.append", "audio", ByteString.of(pcm).base64(),
                    "format", "pcm16", "sample_rate_hz", 16000, "duration_ms", 20, "audio_end_ms", next / 16))) return false;
            inputSamples = next; return true;
        }
    }
    public boolean commitAudio() {
        synchronized (lock) { return ready() && manualVoiceConfirmed && send(obj("type", "input_audio_buffer.commit")); }
    }
    public boolean clearInput() {
        synchronized (lock) { return ready() && inputPcm && send(obj("type", "input_audio_buffer.clear")); }
    }
    public String sendText(String text) { return sendText(text, true); }
    /** Waits for same-item added acknowledgement before explicit response.create. */
    public String sendText(String text, boolean requestResponse) {
        synchronized (lock) {
            if (!ready() || input != null && !input.contains("text") || blank(text) || text.length() > 24576 ||
                    pendingText != null || pendingResponse || activeResponse != null || pendingOutput != null ||
                    speech != null || outstandingPlayback() || outstandingFunctions()) return null;
            String id = "item_" + newId();
            pendingText = id; waitingText = requestResponse ? id : null; pendingResponse = requestResponse;
            if (!send(obj("type", "conversation.item.create", "item", obj("id", id, "type", "message", "role", "user",
                    "content", array(obj("type", "input_text", "text", text)))))) return null;
            armTextTimeout(); return id;
        }
    }
    public boolean requestResponse() {
        synchronized (lock) {
            if (!ready() || pendingText != null || pendingResponse || activeResponse != null ||
                    pendingOutput != null || speech != null || outstandingPlayback() || outstandingFunctions()) return false;
            pendingResponse = true;
            if (!send(obj("type", "response.create"))) return false;
            armTextTimeout(); return true;
        }
    }

    /** Keep old output until confirmed. Input/overlap changes require a new connection. */
    public boolean updateOutput(Output value) {
        synchronized (lock) {
            if (!ready() || value == null || pendingOutput != null || value == output ||
                    (Overlap.SEMANTIC.wire.equals(overlap) && value != Output.AUDIO)) return false;
            pendingOutput = value;
            JSONObject s = obj("type", "realtime", "output_modalities", array(value.wire));
            if (value == Output.AUDIO) {
                put(s, "playback_commit_policy", "ack_only");
                put(s, "audio", obj("output", obj("format", pcmFormat(24000))));
            }
            if (!send(obj("type", "session.update", "session", s))) return false;
            armTimeout(10, "output_update_unconfirmed"); return true;
        }
    }

    /** Only call after actual playback; cumulative progress cannot exceed received audio. */
    public boolean acknowledgePlayback(PlaybackProgress progress) {
        synchronized (lock) {
            if (progress == null) return false;
            String rid = progress.responseId;
            if (player != null) {
                String prefix = generation + ":";
                if (!rid.startsWith(prefix)) return false;
                rid = rid.substring(prefix.length());
            }
            Reply r = replies.get(rid);
            if (!ready() || r == null || !r.ackOnly || r.rejected || !progress.itemId.equals(r.item) ||
                    progress.playedMs <= r.sentAck || progress.playedMs > r.expectedMs()) return false;
            if (!send(obj("type", "playback.ack", "response_id", rid, "item_id", progress.itemId,
                    "played_ms", progress.playedMs, "committed_ms", progress.playedMs))) return false;
            r.sentAck = progress.playedMs; return true;
        }
    }
    /** Stop local sound and clear output. response.cancel is separate if caller needs generation cancellation. */
    public boolean interrupt(String responseId) { return stopResponse(responseId, false); }
    public boolean cancelResponse(String responseId) { return stopResponse(responseId, true); }
    private boolean stopResponse(String id, boolean cancel) {
        synchronized (lock) {
            Reply r = replies.get(id);
            if (!ready() || r == null || r.rejected || cancel && r.terminal != null) return false;
            if (player != null) acknowledgePlayback(player.clear(playerId(id)));
            reject(id);
            return send(obj("type", cancel ? "response.cancel" : "output_audio_buffer.clear", "response_id", id));
        }
    }

    /** Send a registered tool result exactly once. No automatic execution or arbitrary function dispatch. */
    public boolean completeFunction(String callId, String output) {
        synchronized (lock) {
            Call c = calls.get(callId);
            if (!ready() || c == null || c.finished || output == null || output.length() > 65536) return false;
            Reply r = replies.get(c.responseId);
            if (r == null || r.rejected) return false;
            c.finished = true; cancel(c.expiry); c.item = "item_" + newId();
            return send(obj("type", "conversation.item.create", "item", obj("id", c.item,
                    "type", "function_call_output", "call_id", callId, "output", output)));
        }
    }
    /** Manual continuation only after all function result ACKs and terminal success. */
    public boolean continueAfterFunctions(String id) {
        synchronized (lock) {
            Reply r = replies.get(id);
            if (!ready() || r == null || r.rejected || !"completed".equals(r.terminal) || r.continued ||
                    r.serverContinues || activeResponse != null || pendingResponse || outstandingPlayback() || r.callIds.isEmpty()) return false;
            for (String c : r.callIds) if (calls.get(c) == null || !calls.get(c).ack) return false;
            r.continued = true; pendingResponse = true;
            for (String c : r.callIds) calls.remove(c);
            retireIfDone(id, r);
            if (!send(obj("type", "response.create"))) return false;
            armTextTimeout(); return true;
        }
    }

    public String beginSpeech(Busy busy) {
        synchronized (lock) {
            if (!ready() || busy == null || pendingOutput != null || output != Output.AUDIO || !ackOnly ||
                    (!"buffered".equals(speechCapability) && !"incremental".equals(speechCapability)) ||
                    speech != null || speechCount >= MAX_IDS) return null;
            Speech task = new Speech(busy); speech = task; armSpeech(task, 30); return task.id;
        }
    }
    public boolean appendSpeech(String id, String text) {
        synchronized (lock) {
            Speech s = speech;
            if (s == null || !s.id.equals(id) || s.commitWanted || s.cancelling || blank(text)) return false;
            int count = text.codePointCount(0, text.length());
            if (count > 512 || s.chars + count > 2048 || s.sent + s.queue.size() >= 64) return false;
            s.chars += count; s.queue.add(text); return pumpSpeech(s);
        }
    }
    public boolean commitSpeech(String id) {
        synchronized (lock) {
            Speech s = speech;
            if (s == null || !s.id.equals(id) || s.commitWanted || s.cancelling || s.chars == 0) return false;
            s.commitWanted = true; return pumpSpeech(s);
        }
    }
    public String speak(String text) { return speak(text, Busy.REJECT); }
    /** Whole-text convenience, still uses append+commit and awaits fragment ACKs. */
    public String speak(String text, Busy busy) {
        synchronized (lock) {
            if (blank(text) || text.codePointCount(0, text.length()) > 2048) return null;
            List<String> pieces = new ArrayList<>();
            for (int start = 0; start < text.length();) {
                int end = text.offsetByCodePoints(start, Math.min(512, text.codePointCount(start, text.length())));
                String part = text.substring(start, end); if (blank(part)) return null;
                pieces.add(part); start = end;
            }
            String id = beginSpeech(busy); if (id == null) return null;
            for (String piece : pieces) if (!appendSpeech(id, piece)) { cancelSpeech(id); return null; }
            if (!commitSpeech(id)) { cancelSpeech(id); return null; }
            return id;
        }
    }
    public boolean cancelSpeech(String id) {
        synchronized (lock) {
            Speech s = speech; if (!ready() || s == null || !s.id.equals(id) || s.cancelling) return false;
            s.cancelling = true; s.queue.clear();
            if (s.sent == 0) { endSpeech(s, "cleared"); return true; }
            if (s.responseId != null) {
                if (player != null) acknowledgePlayback(player.clear(playerId(s.responseId)));
                reject(s.responseId);
                return send(obj("type", "output_audio_buffer.clear", "response_id", s.responseId));
            }
            return send(obj("type", "speech_text_buffer.clear", "request_id", s.id));
        }
    }
    private boolean pumpSpeech(Speech s) {
        if (speech != s || !ready() || s.cancelling) return false;
        if (s.sent != s.accepted || s.commitSent) return true;
        if (!s.queue.isEmpty()) {
            JSONObject e = obj("type", "speech_text_buffer.append", "request_id", s.id,
                    "seq", s.sent, "text", s.queue.remove());
            if (s.sent == 0) { put(e, "busy", s.busy); speechCount++; acceptedSpeechIds.add(s.id); }
            s.sent++; return send(e);
        }
        if (s.commitWanted && s.sent > 0) {
            s.commitSent = true; armSpeech(s, 90);
            return send(obj("type", "speech_text_buffer.commit", "request_id", s.id, "seq", s.sent));
        }
        return true;
    }

    /** Explicit close and bounded fallback, no reconnect/replay. Call connect again with a fresh key. */
    public boolean disconnect() {
        synchronized (lock) {
            if (disposed || state == State.IDLE || state == State.CLOSING || state == State.CLOSED) return false;
            if (!ready()) { if (socket != null) socket.cancel(); finish(); return true; }
            if (player != null) acknowledgePlayback(player.clear(null));
            changeState(State.CLOSING); cancel(heartbeat);
            if (!send(obj("type", "session.close"))) return false;
            armTimeout(5, "session_close_timeout"); return true;
        }
    }

    private void receive(JSONObject e) {
        String type = str(e, "type"); require(type != null && type.length() <= 128, "Missing event type");
        require(!"conversation.item.created".equals(type) && !"response.audio.delta".equals(type), "Legacy wire");
        // Never include display-only summaries in the generic JSON event callback.
        // An unsolicited, unknown, malformed or retired reasoning event is dropped.
        if (type.startsWith("response.reasoning")) {
            if (reasoningSubscribed && ready()) handleReasoning(e, type);
            return;
        }
        if ("session.closed".equals(type) || "session.expired".equals(type)) {
            if (socket != null) socket.close(1000, null);
            finish(); emit(() -> listener.onEvent(e)); return;
        }
        if ("session.created".equals(type)) {
            require(state == State.CONFIGURING && sessionId == null, "Unexpected session");
            sessionId = id(e.optJSONObject("session"), "id"); require(sessionId != null, "Session identity");
        } else if ("session.updated".equals(type)) {
            confirmSession(e.optJSONObject("session"));
        } else if ("error".equals(type)) {
            handleError(e.optJSONObject("error"));
        } else if (ready()) {
            JSONObject response = e.optJSONObject("response");
            String rid = id(e, "response_id"); if (rid == null) rid = id(response, "id");
            switch (type) {
                case "conversation.item.added": handleItem(e); break;
                case "conversation.item.input_audio_transcription.partial": handleAsr(e, false); break;
                case "conversation.item.input_audio_transcription.completed":
                case "conversation.item.input_audio_transcription.failed": handleAsr(e, true); break;
                case "response.created": createReply(rid, response); break;
                case "response.output_audio.delta": handleAudio(rid, e); break;
                case "response.output_text.delta": case "response.output_text.done":
                case "response.output_audio_transcript.delta": case "response.output_audio_transcript.done":
                    handleText(rid, e, type); break;
                case "response.function_call_arguments.done": handleCall(rid, e); break;
                case "response.done": finishResponse(rid, response, e.optBoolean("console_mcp_pending")); break;
                case "output_audio_buffer.cleared":
                    if (rid != null) reject(rid); else if (activeResponse != null) reject(activeResponse);
                    if (speech != null && rid != null && rid.equals(speech.responseId)) endSpeech(speech, "cleared");
                    break;
                case "playback.acknowledged": receipt(e); break;
                case "response.listen": {
                    String associated = inputReference(e, response);
                    if (associated != null && (associated.equals(waitingText) ||
                            waitingText == null && pendingResponse && activeResponse == null)) {
                        waitingText = null; pendingResponse = false; cancel(textTimeout);
                    }
                    break;
                }
                case "input_audio_buffer.speech_started": duck(e); break;
                case "input_audio_buffer.committed":
                    // New committed input terminates old client function ownership.
                    for (Call call : calls.values()) cancel(call.expiry);
                    calls.clear();
                    for (Map.Entry<String, Reply> prior : new ArrayList<>(replies.entrySet())) {
                        if (!prior.getValue().callIds.isEmpty()) {
                            prior.getValue().serverContinues = true;
                            retireIfDone(prior.getKey(), prior.getValue());
                        }
                    }
                    break;
                case "overlap.decision": {
                    JSONObject m = e.optJSONObject("metadata");
                    String reason = str(e, "reason");
                    if (("text_listen".equals(reason) || "text_cancelled".equals(reason))
                            && waitingText != null && waitingText.equals(id(m, "input_item_id"))) {
                        waitingText = null; pendingResponse = false; cancel(textTimeout);
                    }
                    if ("semantic_interrupt_restore".equals(str(e, "reason")) && duckInput != null && duckResponse != null
                            && duckInput.equals(id(m, "input_item_id")) && duckResponse.equals(id(m, "response_id"))) {
                        if (player != null) player.restore(playerId(duckResponse)); duckInput = duckResponse = null;
                    }
                    break;
                }
                case "input_audio_buffer.cleared":
                    retiredInputs.addAll(partials.keySet()); partials.clear(); require(retiredInputs.size() <= MAX_IDS, "Input limit");
                    if (player != null && duckResponse != null) player.restore(playerId(duckResponse));
                    duckInput = duckResponse = null; break;
                case "speech_text_buffer.updated": handleSpeech(e); break;
                default: break;
            }
        }
        if (state != State.CLOSED) {
            if ("response.output_audio.delta".equals(type)) e.remove("delta");
            emit(() -> listener.onEvent(e));
        }
    }

    private void confirmSession(JSONObject s) {
        require(s != null && sessionId != null && sessionId.equals(id(s, "id"))
                && "realtime".equals(str(s, "type")) && (str(s, "model") == null || "cascade".equals(str(s, "model"))),
                "Invalid session confirmation");
        boolean first = state == State.CONFIGURING;
        require(first || ready(), "Unexpected update");
        Output next = null;
        List<String> modes = strings(s, "output_modalities");
        for (Output m : Output.values()) if (Collections.singletonList(m.wire).equals(modes)) next = m;
        require(next != null && next == (first ? options.output : pendingOutput != null ? pendingOutput : output), "Output mismatch");
        List<String> actual = strings(s, "input_modalities");
        String policy = Boolean.TRUE.equals(s.opt("omniduplex_semantic_interrupt")) ?
                Overlap.SEMANTIC.wire : str(s, "overlap_policy");
        if (first) {
            if (options.input != null) require((options.input == Input.TEXT ? Collections.singletonList("text") :
                    Arrays.asList("text", "audio")).equals(actual), "Input mismatch");
            if (options.overlap != null) require(options.overlap.wire.equals(policy), "Overlap mismatch");
            JSONObject inputFormat = child(child(child(s, "audio"), "input"), "format");
            inputPcm = isPcm(inputFormat, 16000);
            if (actual != null && actual.contains("audio")) require(inputPcm, "Input PCM unconfirmed");
            // When Gateway did not receive an explicit input restriction, an explicit PCM/VAD
            // confirmation permits microphone input; a null turn requires deliberate manual mode.
            if (actual == null) actual = inputPcm && (!s.has("turn_detection") || !s.isNull("turn_detection"))
                    ? Arrays.asList("text", "audio") : Collections.singletonList("text");
            input = actual; overlap = policy;
            JSONObject extra = child(s, "extra_body");
            manualVoiceConfirmed = options.manualVoiceTurns && s.has("turn_detection") && s.isNull("turn_detection")
                    && extra != null && Boolean.FALSE.equals(extra.opt("auto_response"));
            if (options.manualVoiceTurns) require(manualVoiceConfirmed, "Manual input unconfirmed");
            if (options.input == Input.TEXT) require(s.isNull("turn_detection") &&
                    (extra == null || !Boolean.TRUE.equals(extra.opt("auto_response"))), "Text turn mismatch");
            if (options.overlap == Overlap.SEMANTIC || Overlap.SEMANTIC.wire.equals(policy))
                require(Boolean.TRUE.equals(s.opt("omniduplex_semantic_interrupt")) && next == Output.AUDIO,
                        "Semantic interruption unconfirmed");
            if (!options.functions.isEmpty()) {
                JSONArray tools = s.optJSONArray("tools");
                require(tools != null, "Tool registration unconfirmed");
                for (FunctionSpec f : options.functions) {
                    boolean found = false;
                    for (int i = 0; i < tools.length(); i++) {
                        JSONObject t = tools.optJSONObject(i);
                        if ("function".equals(str(t, "type")) && f.name.equals(str(t, "name"))) found = true;
                    }
                    require(found, "Tool registration unconfirmed");
                }
            }
        } else {
            require(actual == null || actual.equals(input), "Locked input changed");
            require(policy == null || policy.equals(overlap), "Locked overlap changed");
        }
        if (next == Output.AUDIO) require("ack_only".equals(str(s, "playback_commit_policy"))
                && isPcm(child(child(child(s, "audio"), "output"), "format"), 24000), "Output PCM/ACK unconfirmed");
        output = next; ackOnly = "ack_only".equals(str(s, "playback_commit_policy"));
        speechCapability = str(s, "omniduplex_speech");
        if (next == Output.TEXT && speech != null) endSpeech(speech, "cleared");
        cancel(timeout); timeout = null; pendingOutput = null;
        if (first) {
            changeState(State.READY); final long token = generation;
            heartbeat = timer.scheduleWithFixedDelay(() -> {
                synchronized (lock) { if (current(token) && ready()) send(obj("type", "session.heartbeat")); }
            }, 30, 30, TimeUnit.SECONDS);
        }
        emit(() -> listener.onSession(s));
    }

    private void handleItem(JSONObject e) {
        JSONObject item = e.optJSONObject("item");
        String itemId = id(item, "id");
        if (itemId != null && itemId.equals(pendingText)) {
            pendingText = null;
            if (pendingResponse) send(obj("type", "response.create")); else cancel(textTimeout);
        }
        String cid = id(item, "call_id");
        Call c = calls.get(cid);
        if (c != null && itemId != null && itemId.equals(c.item) && "function_call_output".equals(str(item, "type"))) c.ack = true;
    }
    private void handleAsr(JSONObject e, boolean terminal) {
        String item = id(e, "item_id"); if (item == null || retiredInputs.contains(item)) return;
        boolean discarded = e.optBoolean("discarded") || "conversation.item.input_audio_transcription.failed".equals(str(e, "type"));
        if (terminal || discarded) {
            partials.remove(item); retiredInputs.add(item); require(retiredInputs.size() <= MAX_IDS, "Input limit");
            String text = discarded ? "" : e.optString("transcript", "");
            emit(() -> listener.onTranscription(item, text, 0, terminal, discarded)); return;
        }
        long revision = integer(e, "revision", -1);
        Long previous = partials.get(item);
        String text = str(e, "partial_transcript");
        if (revision <= (previous == null ? 0 : previous) || text == null) return;
        require(text.length() <= 65536 && (previous != null || partials.size() < 64), "Partial limit");
        partials.put(item, revision);
        emit(() -> listener.onTranscription(item, text, revision, false, false));
    }

    private void createReply(String rid, JSONObject response) {
        require(rid != null && seenResponses.add(rid) && seenResponses.size() <= MAX_IDS && replies.size() < 64,
                "Response identity/limit");
        for (Map.Entry<String, Reply> entry : new ArrayList<>(replies.entrySet())) {
            Reply prior = entry.getValue();
            // If the service starts another response without our explicit continuation,
            // do not permit duplicate continuation for the old completed tool batch.
            if ("completed".equals(prior.terminal) && !prior.callIds.isEmpty() && !prior.continued)
                { prior.serverContinues = true; retireIfDone(entry.getKey(), prior); }
        }
        Reply r = new Reply(output, ackOnly); replies.put(rid, r); activeResponse = rid;
        pendingResponse = false; waitingText = null; cancel(textTimeout);
        List<String> reported = response == null ? null : strings(response, "output_modalities");
        require(reported == null || Collections.singletonList(r.output.wire).equals(reported), "Response modality mismatch");
        JSONObject m = child(response, "metadata");
        if ("speech".equals(str(m, "source"))) {
            r.speech = true;
            Speech s = speech;
            String request = id(m, "request_id");
            if (s == null || !s.id.equals(request)) {
                require(acceptedSpeechIds.contains(request), "Speech ownership");
                reject(rid);
                send(obj("type", "output_audio_buffer.clear", "response_id", rid));
                return;
            }
            require(s.responseId == null || rid.equals(s.responseId), "Speech ownership");
            s.responseId = rid;
            if (s.cancelling) { reject(rid); send(obj("type", "output_audio_buffer.clear", "response_id", rid)); }
            else speechState(s, "synthesizing");
        }
    }
    private void handleAudio(String rid, JSONObject e) {
        Reply r = replies.get(rid); if (r == null || r.rejected || r.terminal != null) return;
        require(r.output == Output.AUDIO, "Audio in text response");
        String item = id(e, "item_id");
        long reportedRate = integer(e, "sample_rate_hz", e.has("sample_rate_hz") ? -1 : 24000);
        require(reportedRate >= 8000 && reportedRate <= 48000, "Invalid sample rate");
        int rate = (int) reportedRate;
        require(item != null && (r.item == null || r.item.equals(item)) && rate >= 8000 && rate <= 48000
                && (r.rate == 0 || r.rate == rate), "Invalid PCM identity");
        String delta = str(e, "delta"); ByteString decoded = delta == null ? null : ByteString.decodeBase64(delta);
        require(decoded != null && decoded.size() > 0 && decoded.size() <= 1024 * 1024 && decoded.size() % 2 == 0, "Invalid PCM");
        byte[] bytes = decoded.toByteArray();
        r.item = item; r.rate = rate; r.samples += bytes.length / 2;
        if (player != null) { if (!player.enqueue(playerId(rid), item, bytes, rate)) fail("playback_backpressure"); }
        else emit(() -> {
            // No stale audio callback after response cancellation/connection replacement.
            synchronized (lock) { Reply live = replies.get(rid); if (live != r || live.rejected) return; }
            listener.onAudio(rid, item, bytes, rate);
        });
    }
    private void handleText(String rid, JSONObject e, String type) {
        Reply r = replies.get(rid); if (r == null || r.rejected || r.terminal != null) return;
        String item = id(e, "item_id"); if (item == null) return;
        boolean audio = type.contains("audio_transcript"), done = type.endsWith(".done");
        require((r.output == Output.AUDIO) == audio, "Media mismatch");
        String key = item + ":" + e.optInt("content_index", 0) + ":" + audio;
        if (r.textDone.contains(key)) return;
        if (done) {
            StringBuilder previous = r.text.remove(key);
            String value = str(e, audio ? "transcript" : "text");
            final String text = value != null ? value : previous != null ? previous.toString() : "";
            r.textDone.add(key);
            emit(() -> { synchronized (lock) { if (r.rejected) return; } listener.onText(rid, item, text, audio, true); });
        } else {
            String delta = str(e, "delta"); if (delta == null) return;
            StringBuilder b = r.text.get(key);
            if (b == null) { require(r.text.size() < 64, "Content limit"); b = new StringBuilder(); r.text.put(key, b); }
            require(b.length() + delta.length() <= 65536, "Text limit"); b.append(delta);
            emit(() -> { synchronized (lock) { if (r.rejected) return; } listener.onText(rid, item, delta, audio, false); });
        }
    }
    private void handleReasoning(JSONObject e, String type) {
        String rid = id(e, "response_id"), sid = id(e, "segment_id");
        Reply r = replies.get(rid);
        if (r == null || r.rejected || r.terminal != null || r.speech || !rid.equals(activeResponse)
                || rid.length() > 128 || sid == null || !sid.matches("[0-9a-f]{32}")) return;
        boolean deltaEvent = "response.reasoning_summary_text.delta".equals(type);
        boolean doneEvent = "response.reasoning_summary_text.done".equals(type);
        if (!deltaEvent && !doneEvent) return;
        Set<String> allowed = new HashSet<>(Arrays.asList("type", "response_id", "segment_id", "event_id", "server_event_seq"));
        if (deltaEvent) allowed.add("delta"); else allowed.addAll(Arrays.asList("status", "duration_ms"));
        java.util.Iterator<String> keys = e.keys();
        while (keys.hasNext()) if (!allowed.contains(keys.next())) return;
        Boolean ended = r.reasoning.get(sid);
        if (deltaEvent) {
            String delta = str(e, "delta");
            if (delta == null || delta.isEmpty() || Boolean.TRUE.equals(ended)
                    || (ended == null && (delta.trim().isEmpty() || r.reasoning.size() >= 16))) return;
            int size = delta.getBytes(StandardCharsets.UTF_8).length;
            if (size > 4096 || r.reasoningBytes + size > 65536 || r.reasoningChunks >= 1024) return;
            r.reasoning.put(sid, false); r.reasoningBytes += size; r.reasoningChunks++;
            emit(() -> { synchronized (lock) { if (r.rejected) return; }
                listener.onReasoningDelta(rid, sid, delta); });
        } else {
            String status = str(e, "status");
            long duration = integer(e, "duration_ms", -1);
            if (!Boolean.FALSE.equals(ended) || !Arrays.asList("completed", "cancelled", "failed").contains(status)
                    || (e.has("duration_ms") && (duration < 0 || duration >= 86400000))) return;
            r.reasoning.put(sid, true);
            emit(() -> listener.onReasoningDone(rid, sid, status, duration >= 0 ? duration : null));
        }
    }
    private void finishReasoning(String rid, Reply r, String status) {
        for (Map.Entry<String, Boolean> e : r.reasoning.entrySet()) {
            if (e.getValue()) continue;
            e.setValue(true);
            String segment = e.getKey();
            emit(() -> listener.onReasoningDone(rid, segment, status, null));
        }
    }
    private void handleCall(String rid, JSONObject e) {
        Reply r = replies.get(rid); if (r == null || r.rejected || r.terminal != null) return;
        String cid = id(e, "call_id"), name = str(e, "name"), raw = str(e, "arguments");
        if (cid == null || name == null || raw == null || usedCalls.contains(cid)) return;
        boolean registered = false;
        for (FunctionSpec f : options.functions) if (f.name.equals(name)) registered = true;
        if (!registered) return;
        require(raw.length() <= 65536 && calls.size() < 32 && usedCalls.size() < MAX_IDS, "Function limit");
        JSONObject args = parse(raw);
        usedCalls.add(cid); r.callIds.add(cid);
        Call c = new Call(rid); calls.put(cid, c); final long token = generation;
        c.expiry = timer.schedule(() -> {
            synchronized (lock) {
                if (current(token) && calls.get(cid) == c && !c.finished) {
                    calls.remove(cid); fail("function_timeout");
                }
            }
        }, 15, TimeUnit.SECONDS);
        emit(() -> {
            synchronized (lock) { if (calls.get(cid) != c || r.rejected) return; }
            listener.onFunction(cid, rid, name, args);
        });
    }
    private void finishResponse(String rid, JSONObject response, boolean serverContinues) {
        Reply r = replies.get(rid); if (r == null || r.terminal != null) return;
        String status = str(response, "status"); require(status != null, "Missing response status");
        String reason = str(child(response, "status_details"), "reason");
        finishReasoning(rid, r, "completed".equals(status) ? "completed" :
                "cancelled".equals(status) ? "cancelled" : "failed");
        r.terminal = status; r.serverContinues = serverContinues;
        if (rid.equals(activeResponse)) activeResponse = null;
        if (!"completed".equals(status)) reject(rid);
        else if (player != null && r.output == Output.AUDIO) player.completed(playerId(rid));
        if (speech != null && rid.equals(speech.responseId)) {
            if (!"completed".equals(status) || speech.cancelling)
                endSpeech(speech, "failed".equals(status) ? "failed" : "cleared");
            else if (r.samples > 0 && r.receivedAck >= r.expectedMs()) endSpeech(speech, "played");
            else speechState(speech, "awaiting_playback");
        }
        emit(() -> listener.onResponseDone(rid, status, reason)); retireIfDone(rid, r);
    }
    private void receipt(JSONObject e) {
        JSONObject d = e.optJSONObject("event");
        if (d == null || sessionId == null || !sessionId.equals(id(d, "session_id"))) return;
        String item = id(d, "item_id"); if (item == null) return;
        String rid = null; Reply r = null;
        for (Map.Entry<String, Reply> entry : replies.entrySet()) {
            if (item.equals(entry.getValue().item)) {
                if (r != null) return;
                rid = entry.getKey(); r = entry.getValue();
            }
        }
        if (r == null) return;
        String explicit = id(d, "response_id"); if (explicit == null) explicit = id(e, "response_id");
        if (explicit != null && !explicit.equals(rid)) return;
        long committed = integer(d, "committed_ms", -1);
        long played = integer(d, "played_ms", -1);
        if (committed < r.receivedAck || committed > r.sentAck || played < committed || played > r.sentAck) return;
        r.receivedAck = committed;
        if (speech != null && rid.equals(speech.responseId) && !speech.cancelling &&
                "completed".equals(r.terminal) && r.samples > 0 && committed >= r.expectedMs())
            endSpeech(speech, "played");
        retireIfDone(rid, r);
    }
    private boolean outstandingPlayback() {
        for (Reply r : replies.values()) if (!r.rejected && r.receivedAck < r.expectedMs()) return true;
        return false;
    }
    private boolean outstandingFunctions() {
        for (Reply r : replies.values()) if (!r.rejected && !r.continued && !r.serverContinues && !r.callIds.isEmpty()) return true;
        return false;
    }
    private void retireIfDone(String id, Reply r) {
        if (r.terminal != null && (r.rejected || r.receivedAck >= r.expectedMs())
                && (r.callIds.isEmpty() || r.continued || r.rejected || r.serverContinues)) {
            if (player != null) player.clear(playerId(id));
            for (String c : r.callIds) { Call call = calls.remove(c); if (call != null) cancel(call.expiry); }
            replies.remove(id);
        }
    }
    private void reject(String id) {
        Reply r = replies.get(id); if (r == null) return;
        finishReasoning(id, r, "cancelled");
        r.rejected = true;
        if (player != null) player.clear(playerId(id));
        if (id.equals(duckResponse)) duckInput = duckResponse = null;
        for (String c : r.callIds) { Call call = calls.remove(c); if (call != null) cancel(call.expiry); }
    }
    private void duck(JSONObject e) {
        if (!Overlap.SEMANTIC.wire.equals(overlap) || player == null) return;
        String inputId = id(e, "item_id"); if (inputId == null) inputId = id(e, "input_item_id");
        String target = activeResponse;
        for (Map.Entry<String, Reply> entry : replies.entrySet()) {
            Reply r = entry.getValue();
            if (!r.rejected && r.rate > 0 && r.receivedAck < r.expectedMs()) target = entry.getKey();
        }
        if (target != null && inputId != null) {
            duckInput = inputId; duckResponse = target; player.setDucked(playerId(target), options.duckVolume);
        }
    }
    private void handleSpeech(JSONObject e) {
        Speech s = speech; if (s == null || !s.id.equals(id(e, "request_id"))) return;
        String status = str(e, "state");
        if ("cleared".equals(status)) { endSpeech(s, "cleared"); return; }
        long next = integer(e, "next_seq", -1); require(next >= s.accepted && next <= s.sent, "Speech seq");
        s.accepted = (int) next;
        String responseId = id(e, "response_id");
        if (responseId != null) {
            require(s.responseId == null || responseId.equals(s.responseId), "Speech response mismatch");
            s.responseId = responseId;
        }
        if (!s.cancelling) { speechState(s, status != null ? status : "buffering"); pumpSpeech(s); }
    }
    private void speechState(Speech s, String status) {
        final String rid = s.responseId; emit(() -> listener.onSpeech(s.id, status, rid));
    }
    private void endSpeech(Speech s, String status) {
        if (speech != s) return; cancel(s.expiry); speechState(s, status); speech = null;
    }
    private void handleError(JSONObject e) {
        String code = str(e, "code"); if (code == null) code = "unknown_server_error";
        String request = id(e, "request_id");
        if (code.startsWith("speech_")) {
            if (speech != null && speech.id.equals(request)) {
                Speech task = speech;
                if (task.responseId != null) {
                    reject(task.responseId);
                    send(obj("type", "output_audio_buffer.clear", "response_id", task.responseId));
                }
                endSpeech(task, "failed");
            }
            report(code, request, null); return;
        }
        if (ready() && pendingOutput == null && TURN_ERRORS.contains(code)) {
            pendingText = waitingText = null; pendingResponse = false; cancel(textTimeout); report(code, null, activeResponse); return;
        }
        fail(code);
    }

    // Adapter receives an opaque session-qualified playback identity; only the server wire id
    // is emitted in playback.ack. An old Android audio-thread callback cannot acknowledge a
    // new session even if the server reuses a response/item id.
    private String playerId(String responseId) { return generation + ":" + responseId; }
    private boolean ready() { return state == State.READY && !disposed; }
    private boolean current(long token) { return token == generation && !disposed && state != State.CLOSED; }
    private boolean send(JSONObject value) {
        String raw = value.toString();
        if (socket == null || raw.length() > MAX_FRAME_CHARS || socket.queueSize() + raw.length() * 3L > MAX_SEND_QUEUE
                || !socket.send(raw)) { fail("send_backpressure"); return false; }
        return true;
    }
    private void armTimeout(int seconds, String code) {
        cancel(timeout); final long token = generation;
        timeout = timer.schedule(() -> { synchronized (lock) { if (current(token)) fail(code); } }, seconds, TimeUnit.SECONDS);
    }
    private void armTextTimeout() {
        cancel(textTimeout); final long token = generation;
        textTimeout = timer.schedule(() -> {
            synchronized (lock) { if (current(token) && (pendingText != null || pendingResponse)) fail("text_reply_timeout"); }
        }, 60, TimeUnit.SECONDS);
    }
    private void armSpeech(Speech s, int seconds) {
        cancel(s.expiry); final long token = generation;
        s.expiry = timer.schedule(() -> {
            synchronized (lock) {
                if (current(token) && speech == s) {
                    cancelSpeech(s.id);
                    // Cannot release ownership and accept another task until its terminal event is known.
                    if (speech == s) fail("speech_local_timeout");
                }
            }
        }, seconds, TimeUnit.SECONDS);
    }
    private void cancel(ScheduledFuture<?> future) {
        if (future != null) { future.cancel(false); timer.purge(); }
    }
    private void changeState(State s) { state = s; emit(() -> listener.onState(s)); }
    private void emit(Runnable task) {
        if (disposed) return;
        final long token = generation;
        try { callbacks.execute(() -> {
            if (generation == token) try { task.run(); } catch (RuntimeException ignored) { /* caller owns callback exceptions */ }
        }); }
        catch (RejectedExecutionException e) {
            // No unbounded callback backlog. Disconnect instead of silently dropping PCM/events.
            callbacks.getQueue().clear();
            if (socket != null) socket.cancel();
            socket = null; resetSession(); ++generation; state = State.CLOSED;
            try { callbacks.execute(() -> { listener.onError("callback_backpressure", null, null); listener.onState(State.CLOSED); }); }
            catch (RejectedExecutionException ignored) {}
        }
    }
    private void report(String code, String requestId, String responseId) {
        final String safe = code.matches("[A-Za-z0-9_.:-]{1,128}") ? code : "unknown_server_error";
        emit(() -> listener.onError(safe, requestId, responseId));
    }
    private void fail(String code) {
        if (socket != null) socket.cancel();
        finish();
        // Queue the error after finish changes generation, so it is not discarded as stale.
        report(code, null, null);
    }
    private void resetSession() {
        cancel(timeout); cancel(heartbeat); cancel(textTimeout); timeout = heartbeat = textTimeout = null;
        if (player != null) player.clear(null);
        if (speech != null) cancel(speech.expiry); speech = null; speechCount = 0;
        for (Call c : calls.values()) cancel(c.expiry);
        calls.clear(); usedCalls.clear(); acceptedSpeechIds.clear(); seenResponses.clear(); replies.clear(); partials.clear(); retiredInputs.clear();
        sessionId = overlap = speechCapability = pendingText = waitingText = activeResponse = duckInput = duckResponse = null;
        input = null; output = pendingOutput = null; inputPcm = ackOnly = pendingResponse = manualVoiceConfirmed = false;
        inputSamples = 0;
    }
    private void finish() {
        if (state == State.CLOSED) return;
        ++generation; socket = null; resetSession(); changeState(State.CLOSED);
    }
    @Override public void close() {
        synchronized (lock) {
            if (disposed) return;
            if (socket != null) socket.cancel(); finish(); disposed = true;
            timer.shutdownNow(); callbacks.shutdown();
            network.dispatcher().executorService().shutdown(); network.connectionPool().evictAll();
        }
        if (player != null) player.close();
    }

    private static boolean blank(String text) {
        if (text == null || text.isEmpty()) return true;
        for (int i = 0; i < text.length();) {
            int c = text.codePointAt(i);
            if (!Character.isWhitespace(c) && !Character.isSpaceChar(c)) return false;
            i += Character.charCount(c);
        }
        return true;
    }
    private static String newId() { return UUID.randomUUID().toString().replace("-", ""); }
    private static void require(boolean condition, String message) { if (!condition) throw new IllegalArgumentException(message); }
    private static JSONObject parse(String raw) {
        try { return new JSONObject(raw); } catch (JSONException e) { throw new IllegalArgumentException("Invalid JSON"); }
    }
    private static JSONObject obj(Object... pairs) {
        JSONObject o = new JSONObject();
        for (int i = 0; i < pairs.length; i += 2) put(o, (String) pairs[i], pairs[i + 1]); return o;
    }
    private static JSONArray array(Object... values) { JSONArray a = new JSONArray(); for (Object x : values) a.put(x); return a; }
    private static void put(JSONObject o, String key, Object value) {
        try { o.put(key, value == null ? JSONObject.NULL : value); }
        catch (JSONException e) { throw new IllegalArgumentException("Invalid JSON field"); }
    }
    private static JSONObject child(JSONObject o, String key) { return o == null ? null : o.optJSONObject(key); }
    private static String str(JSONObject o, String key) {
        Object v = o == null ? null : o.opt(key); return v instanceof String ? (String) v : null;
    }
    private static String id(JSONObject o, String key) {
        String v = str(o, key); return v != null && !v.isEmpty() && v.length() <= 256 ? v : null;
    }
    private static long integer(JSONObject o, String key, long fallback) {
        Object v = o == null ? null : o.opt(key);
        return v instanceof Integer || v instanceof Long ? ((Number) v).longValue() : fallback;
    }
    private static List<String> strings(JSONObject o, String key) {
        JSONArray a = o.optJSONArray(key); if (a == null) return null; List<String> r = new ArrayList<>();
        for (int i = 0; i < a.length(); i++) { Object v = a.opt(i); if (!(v instanceof String)) return null; r.add((String) v); }
        return r;
    }
    private static String inputReference(JSONObject event, JSONObject response) {
        JSONObject metadata = child(response, "metadata"), duplex = child(metadata, "duplex_event");
        Set<String> ids = new HashSet<>();
        String[] values = {id(event, "input_item_id"), id(duplex, "input_item_id"), id(duplex, "realtime_item_id"),
                id(child(event, "vllm_omni"), "omniduplex_input_item_id"),
                id(child(child(event, "metadata"), "vllm_omni"), "omniduplex_input_item_id"),
                id(child(metadata, "vllm_omni"), "omniduplex_input_item_id"),
                id(child(duplex, "vllm_omni"), "omniduplex_input_item_id")};
        for (String value : values) if (value != null) ids.add(value);
        return ids.size() == 1 ? ids.iterator().next() : null;
    }
    private static JSONObject pcmFormat(int rate) { return obj("type", "audio/pcm", "rate", rate); }
    private static boolean isPcm(JSONObject format, int rate) {
        return "audio/pcm".equals(str(format, "type")) && integer(format, "rate", -1) == rate;
    }
}
