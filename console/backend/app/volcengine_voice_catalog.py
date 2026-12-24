"""Read-only default-project voice listing and Seed 3.0 validation."""
from uuid import uuid4

from .tts_catalog import VoiceView

LIST_URL = "https://open.volcengineapi.com/?Action=BatchListMegaTTSTrainStatus&Version=2025-05-21"
VOICE_URL = "https://voice.cn-beijing.volces.com/api/v3/tts/get_voice"
# The documented default project, not a guessed project or a cross-project scan.
PROJECT = "default"
PAGE_SIZE = 100
MAX_PAGES = 100
MAX_VOICES = 2000


async def list_clone_candidates(client, key):
    if not key or key.lstrip().startswith("{"):
        raise ValueError("Seed TTS 3.0 requires API Key")
    candidates = {}
    for state in ("Success", "Active"):
        state_ids = set()
        expected_total = None
        effective_size = None
        # Select page-number pagination exclusively. The provider rejects
        # MaxResults without NextToken, even on its own Explorer's first page.
        for page in range(1, MAX_PAGES + 1):
            body = {"ProjectName": PROJECT, "SpeakerIDs": [], "State": state,
                    "PageNumber": page, "PageSize": PAGE_SIZE}
            # The public API Key usage guide advertises x-api-key for all
            # speech APIs. The listing reference itself still shows IAM signing;
            # a rejected key is an explicit refresh error, never an empty catalog.
            response = await client.post(LIST_URL, json=body, headers={"X-Api-Key": key},
                                         follow_redirects=False)
            response.raise_for_status()
            payload = response.json()
            if payload["ResponseMetadata"].get("Error"):
                raise ValueError("Voice directory request failed")
            result = payload["Result"]
            if result.get("ProjectName", PROJECT) != PROJECT:
                raise ValueError("Unexpected directory project")
            rows = result["Statuses"]
            # The API may return a cursor even in page-number mode. Never
            # send it back or use it to decide completeness in this mode.
            number = result.get("PageNumber", page)
            size = result.get("PageSize", PAGE_SIZE)
            count = result.get("TotalCount")
            if (not isinstance(rows, list) or
                    type(number) is not int or number != page or
                    type(size) is not int or not 1 <= size <= PAGE_SIZE or
                    (effective_size is not None and size != effective_size) or
                    type(count) is not int or not 0 <= count <= MAX_VOICES or
                    (expected_total is not None and count != expected_total)):
                raise ValueError("Invalid directory page")
            effective_size, expected_total = size, count
            # Reject short intermediary pages and premature exhaustion rather
            # than replacing a good directory with a partial result.
            remaining = count - len(state_ids)
            if remaining < 0 or len(rows) != min(size, remaining):
                raise ValueError("Incomplete directory page sequence")
            for row in rows:
                voice = row["SpeakerID"]
                if (not isinstance(voice, str) or not voice or len(voice) > 128 or
                        not voice.isprintable() or row["State"] != state or row.get("ProjectName", PROJECT) != PROJECT):
                    raise ValueError("Invalid directory voice")
                if voice in state_ids:
                    raise ValueError("Repeated directory voice")
                state_ids.add(voice)
                label = row.get("Alias") or voice
                if not isinstance(label, str):
                    raise ValueError("Invalid voice name")
                candidates[voice] = label[:100]
                if len(candidates) > MAX_VOICES:
                    raise ValueError("Voice directory limit")
            if len(state_ids) == expected_total:
                break
        else:
            raise ValueError("Voice directory page limit")
    return candidates


async def query_clone(client, key, speaker_id, name=None):
    response = await client.post(VOICE_URL, json={"speaker_id": speaker_id},
                                 headers={"X-Api-Key": key, "X-Api-Request-Id": str(uuid4())},
                                 follow_redirects=False)
    response.raise_for_status()
    body = response.json()
    if body.get("code") not in (None, 0):
        raise ValueError("Voice query failed")
    status = body["status"]
    if type(status) is not int or status not in (0, 2, 4):
        raise ValueError("Invalid Seed TTS 3.0 voice status")
    if status == 0:
        return None
    if body["speaker_id"] != speaker_id or not isinstance(body["speaker_status"], list):
        raise ValueError("Invalid Seed TTS 3.0 voice identity")
    models = [item["model_type"] for item in body["speaker_status"]]
    if not all(type(value) is int for value in models):
        raise ValueError("Invalid Seed TTS 3.0 voice model")
    if 5 not in models:
        return None
    return VoiceView(id=speaker_id, name=name or speaker_id, preset=False, source="clone")
