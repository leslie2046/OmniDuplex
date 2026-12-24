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
        cursor = ""
        seen = set()
        state_ids = set()
        expected_total = None
        for _ in range(MAX_PAGES):
            body = {"ProjectName": PROJECT, "SpeakerIDs": [], "State": state,
                    "PageNumber": 1, "PageSize": PAGE_SIZE, "MaxResults": PAGE_SIZE}
            if cursor:
                body["NextToken"] = cursor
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
            cursor = result["NextToken"]
            if not isinstance(rows, list) or not isinstance(cursor, str):
                raise ValueError("Invalid directory response")
            if "TotalCount" in result:
                count = result["TotalCount"]
                if type(count) is not int or count < 0 or (expected_total is not None and count != expected_total):
                    raise ValueError("Invalid directory total")
                expected_total = count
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
            if not cursor:
                if expected_total is not None and len(state_ids) != expected_total:
                    raise ValueError("Incomplete directory page sequence")
                break
            if cursor in seen:
                raise ValueError("Repeated directory cursor")
            seen.add(cursor)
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
