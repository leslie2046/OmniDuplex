"""Read-only IAM voice directories and model-specific speech authorization."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
from urllib.parse import urlsplit
from uuid import uuid4

from .tts_catalog import credential_fields

from .tts_catalog import VoiceView

LIST_URL = "https://open.volcengineapi.com/?Action=BatchListMegaTTSTrainStatus&Version=2025-05-21"
SYSTEM_LIST_URL = "https://open.volcengineapi.com/?Action=ListSpeakers&Version=2025-05-20"
VOICE_URL = "https://voice.cn-beijing.volces.com/api/v3/tts/get_voice"
ICL2_VOICE_URL = "https://openspeech.bytedance.com/api/v3/tts/get_voice"
PAGE_SIZE = 100
MAX_PAGES = 100
MAX_VOICES = 2000


SEED3_MODEL = "doubao-seed-tts-3.0"
SEED3_RESOURCE = "volc.seedtts3.default"
ICL2_MODEL = "seed-icl-2.0"
ICL2_SUPPORTED = frozenset({"seed-tts-2.0-standard", "seed-tts-2.0-omni"})
# Actual clone detail confirms volc.seedtts3.default; allow the official
# wire-model identifier if a newer public directory uses it as ResourceID.
SEED3_RESOURCES = frozenset({SEED3_RESOURCE, SEED3_MODEL, "seed-tts-3.0"})
OPENAPI_HOST = "open.volcengineapi.com"


def sign_openapi(url, credentials, body, *, now=None):
    """Sign only the two fixed read-only actions; never expose AK/SK to speech."""
    if url not in {LIST_URL, SYSTEM_LIST_URL}:
        raise ValueError("Unsupported voice management action")
    data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    date = stamp[:8]
    digest = hashlib.sha256(data).hexdigest()
    signed_headers = "host;x-content-sha256;x-date"
    canonical = "\n".join(("POST", "/", urlsplit(url).query,
        f"host:{OPENAPI_HOST}\nx-content-sha256:{digest}\nx-date:{stamp}\n",
        signed_headers, digest))
    scope = date + "/cn-beijing/speech_saas_prod/request"
    sign_text = "\n".join(("HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()))
    secret = credentials["sk"].encode()
    for part in (date,"cn-beijing","speech_saas_prod","request"):
        secret = hmac.digest(secret, part.encode(), "sha256")
    signature = hmac.new(secret, sign_text.encode(), hashlib.sha256).hexdigest()
    return data, {"Host":OPENAPI_HOST,"Content-Type":"application/json; charset=UTF-8",
                  "X-Date":stamp,"X-Content-Sha256":digest,
                  "Authorization":f"HMAC-SHA256 Credential={credentials['ak']}/{scope}, SignedHeaders={signed_headers}, Signature={signature}"}


async def openapi_request(client, credentials, url, body):
    data, headers = sign_openapi(url, credentials, body)
    return await client.post(url, content=data, headers=headers, follow_redirects=False)


def clone_supports_model(row, model):
    """ModelType alone is ambiguous: both 2.0 and 3.0 return ModelType=5.

    The top-level SpeakerID is the canonical trained voice ID. The nested
    IclSpeakerId is a backend variant, not a second user-visible clone.
    A missing model-details list is the older response shape; 3.0 may still
    be checked against the model-specific get_voice endpoint separately.
    """
    if model not in {SEED3_MODEL, ICL2_MODEL}:
        raise ValueError("Unsupported Volcengine clone model")
    if "ModelTypeDetails" not in row:
        # No evidence of ICL2 compatibility from this older shape.
        return None
    details = row["ModelTypeDetails"]
    if not isinstance(details, list):
        raise ValueError("Invalid clone model details")
    resource = SEED3_RESOURCE if model == SEED3_MODEL else ICL2_MODEL
    supported = {SEED3_MODEL} if model == SEED3_MODEL else ICL2_SUPPORTED
    matched = False
    for detail in details:
        if not isinstance(detail, dict):
            raise ValueError("Invalid clone model detail")
        detail_resource = detail.get("ResourceID")
        model_type = detail.get("ModelType")
        entries = detail.get("SupportedModels")
        if not isinstance(detail_resource, str):
            raise ValueError("Invalid clone model compatibility")
        if detail_resource != resource:
            continue
        if type(model_type) is not int or not isinstance(entries, list):
            raise ValueError("Invalid clone model compatibility")
        names = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("Model"), str):
                raise ValueError("Invalid clone supported model")
            names.append(entry["Model"])
        if model_type == 5 and supported.intersection(names):
            matched = True
    return matched


def voice_catalog_entry(row, resource):
    """Return a verified public preset from the exact requested model resource."""
    if not isinstance(row, dict) or row.get("ResourceID") != resource:
        raise ValueError("Unexpected system voice resource")
    voice = row.get("VoiceType")
    name = row.get("Name")
    if (not isinstance(voice, str) or not voice.strip() or len(voice) > 128 or not voice.isprintable()
            or not isinstance(name, str) or not name.strip()):
        raise ValueError("Invalid system voice")
    return VoiceView(id=voice, name=name[:100], preset=True, source="system")


async def list_system_voices(request, *, page_size=30):
    """Explorer accepts no model filter: enumerate, then scope to 3.0."""
    voices, seen = {}, set()
    expected_total = None
    for page in range(1, MAX_PAGES + 1):
        response = await request(SYSTEM_LIST_URL, {"ResourceIDs":[], "Page":page,"Limit":page_size})
        response.raise_for_status()
        payload = response.json()
        if payload["ResponseMetadata"].get("Error"):
            raise ValueError("System directory failed")
        result = payload["Result"]
        rows, count = result.get("Speakers"), result.get("Total")
        if (not isinstance(rows, list) or type(count) is not int or not 0 < count <= MAX_VOICES
                or expected_total is not None and count != expected_total):
            raise ValueError("Invalid system voice page")
        expected_total = count
        remaining = count - len(seen)
        if remaining < 0 or len(rows) != min(page_size, remaining):
            raise ValueError("Incomplete system voice page")
        for row in rows:
            resource = row.get("ResourceID")
            vid = row.get("VoiceType")
            if not isinstance(resource, str) or not isinstance(vid, str) or not vid:
                raise ValueError("Invalid system voice")
            identity = (resource, vid)
            if identity in seen:
                raise ValueError("Repeated system voice")
            seen.add(identity)
            if resource in SEED3_RESOURCES:
                voice = voice_catalog_entry(row, resource)
                voices.setdefault(voice.id, voice)
        if len(seen) == expected_total:
            if not voices:
                raise ValueError("No verified Seed TTS 3.0 system voices")
            return list(voices.values())
    raise ValueError("System voice page limit")


async def list_clone_candidates(request, project, model):
    if not isinstance(project, str) or not project.strip() or not project.isprintable():
        raise ValueError("Invalid project")
    if model not in {SEED3_MODEL, ICL2_MODEL}:
        raise ValueError("Unsupported clone model")
    candidates = {}
    for state in ("Success", "Active"):
        state_ids = set()
        expected_total = None
        effective_size = None
        # Select page-number pagination exclusively. The provider rejects
        # MaxResults without NextToken, even on its own Explorer's first page.
        for page in range(1, MAX_PAGES + 1):
            body = {"ProjectName": project, "SpeakerIDs": [], "State": state,
                    "PageNumber": page, "PageSize": PAGE_SIZE}
            response = await request(LIST_URL, body)
            response.raise_for_status()
            payload = response.json()
            if payload["ResponseMetadata"].get("Error"):
                raise ValueError("Voice directory request failed")
            result = payload["Result"]
            if result.get("ProjectName", project) != project:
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
                        not voice.isprintable() or row["State"] != state or row.get("ProjectName", project) != project):
                    raise ValueError("Invalid directory voice")
                if voice in state_ids:
                    raise ValueError("Repeated directory voice")
                state_ids.add(voice)
                label = row.get("Alias") or voice
                if not isinstance(label, str):
                    raise ValueError("Invalid voice name")
                compatible = clone_supports_model(row, model)
                # Older responses lack details. Use the speech model endpoint
                # for a second check on these, as on all positive candidates.
                if compatible is not False:
                    candidates[voice] = label[:100]
                if len(candidates) > MAX_VOICES:
                    raise ValueError("Voice directory limit")
            if len(state_ids) == expected_total:
                break
        else:
            raise ValueError("Voice directory page limit")
    return candidates


async def query_clone(client, key, speaker_id, name=None, *, model=SEED3_MODEL):
    if model not in {SEED3_MODEL, ICL2_MODEL}:
        raise ValueError("Unsupported Volcengine clone model")
    if not key:
        raise ValueError("Clone query requires speech credential")
    headers = {"X-Api-Request-Id": str(uuid4())}
    if key.lstrip().startswith("{"):
        if model != ICL2_MODEL:
            raise ValueError("Seed3 requires API Key")
        legacy = credential_fields(key, {"app_id", "key"})
        headers.update({"X-Api-App-Key": legacy["app_id"], "X-Api-Access-Key": legacy["key"],
                        "X-Api-Resource-Id": ICL2_MODEL})
    else:
        headers["X-Api-Key"] = key
    endpoint = VOICE_URL if model == SEED3_MODEL else ICL2_VOICE_URL
    response = await client.post(endpoint, json={"speaker_id": speaker_id}, headers=headers,
                                 follow_redirects=False)
    response.raise_for_status()
    body = response.json()
    if body.get("code") not in (None, 0):
        raise ValueError("Voice query failed")
    status = body["status"]
    if type(status) is not int or status not in (0, 2, 4):
        raise ValueError("Invalid clone voice status")
    if status == 0:
        return None
    if body["speaker_id"] != speaker_id or not isinstance(body["speaker_status"], list):
        raise ValueError("Invalid clone voice identity")
    models = [item["model_type"] for item in body["speaker_status"]]
    if not all(type(value) is int for value in models):
        raise ValueError("Invalid clone voice model")
    if 5 not in models:
        return None
    return VoiceView(id=speaker_id, name=name or speaker_id, preset=False, source="clone")
