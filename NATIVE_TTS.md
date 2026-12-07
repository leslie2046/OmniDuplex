# Experimental native incremental AURA v2 TTS

Pinned to vLLM-Omni ec4b3cb5021a84a44b9f28757136262b78b43d4f. Opt-in, not GPU-qualified. Existing four-stage graph, CustomVoice, TTS instruct and client Realtime protocol remain unchanged. Start on first punctuation with at least 8 characters, or 80 characters if no punctuation; then use upstream exact streaming tokenizer and native Talker input append, ending with final=True. Markup is withheld; after a committed prefix, a changed final prefix is not replayed. Short/silent/tool-only replies and tokenizer initialization failures use the existing path. Once native submission begins, errors abort rather than replay speech. No early release of concurrent turns before Thinker finishes. Patch uses a non-resumable native Talker request, not resumable prompt updates.

Enable:
```sh
git pull --ff-only
sh scripts/aura-v2.sh native-tts
```
Disable:
```sh
sh scripts/aura-v2.sh native-tts-off
```
Both restart the same container, preserving existing text/context patches. Container recreation loses installed patches; reapply as needed. The disable marker restores legacy routing but leaves the import/bridge code installed. For complete rollback, recreate the pinned image and reapply the other patches. No image pull is required.

Inspect:
```sh
docker compose -p omniduplex-v2 -f docker-compose.v2.yml logs -f aura | grep --line-buffered -E 'AURA_NATIVE_TTS|ERROR|Traceback'
```
Expected start thinker_finished=false, append final=False (may be absent for short replies), append final=True. Verify first PCM arrives before final thinker text on long replies; verify no truncation, no duplicate audio, tool calls, silent turns, interruptions, reconnect and multiple sequential turns. Compare TTFT/TTFA and audio continuity with feature off/on. Current Talker max_tokens 1024 can still truncate long audio; native input capacity is bounded by model/request limits. No actual GPU integration or browser playback validation performed.
