# External Thinker transport (development component)

This is the first independent component, **not yet a runnable external
Realtime backend**. The default AURA deployment remains unchanged.
No Response Judge is added.

Environment settings for the future server-side integration:

```dotenv
THINKER_BACKEND=external
THINKER_BASE_URL=http://127.0.0.1:8099/v1
THINKER_MODEL=qwen3.8-27b-int4
THINKER_API_KEY=
THINKER_TEMPERATURE=0.3
THINKER_MAX_TOKENS=2049
THINKER_TIMEOUT=120
```

For cloud APIs use the provider's OpenAI-compatible API root and model ID.
Keep keys server-side. For a bridge-network container use a reachable host
address instead of localhost. The adapter requires httpx for HTTP calls.
The standalone parser tests use only the Python standard library:

```bash
python3 -m unittest discover -s tests -p test_thinker_transport.py
```

The transport emits text, tool argument fragments and finish events; it
does not execute tools or expose reasoning_content as speech. The caller
must close the async iterator on cancellation. Pending: stage scheduling,
history and tool-call accumulation, native incremental TTS routing, turn
cancellation, and avoiding AURA weight loading in external mode.
