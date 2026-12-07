# Text turns (AURA v2 experimental)

WebUI has a text composer with user text and a clearly labeled business-event simulation (still a user-role message, not privileged trusted metadata). Enter sends; Shift+Enter inserts a newline. Text uses conversation.item.create + response.create on the existing session. It waits for idle playback, VAD and tool state; visual ticks are suppressed while the text turn is pending. Server VAD remains authoritative; races are possible.

Pinned nightly ec4b3cb advertises text-only turns but routes conversation-only payloads to tool followups. Apply the compatibility patch to the running container before testing:
```sh
docker compose -p omniduplex-v2 -f docker-compose.v2.yml exec -T aura python - < scripts/patch-aura-text.py
docker compose -p omniduplex-v2 -f docker-compose.v2.yml restart aura
```
The patch checks unique source anchors and compiles modified modules before writing. It extracts pending user text using source IDs, forwards it via additional_information, and uses a silent ASR pad (discarding ASR text). Tool followup remains unchanged. The patch persists on container restart but must be reapplied after recreation. No model download required. Not tested on GPU; verify health and text/voice/tool turns. Backups are saved next to patched files with .omniduplex-text.bak suffix.
