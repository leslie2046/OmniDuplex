import asyncio
from functools import wraps
import json

import httpx
import pytest
from app.volcengine_voice_catalog import list_clone_candidates, query_clone


def run_async(fn):
    @wraps(fn)
    def test():
        return asyncio.run(fn())
    return test


@run_async
async def test_paginated_read_only_discovery_and_distinct_account_key():
    calls = []
    def handler(req):
        body = json.loads(req.content)
        calls.append((req.url.host, body))
        if req.url.host == "open.volcengineapi.com":
            assert req.headers["X-Api-Key"] == "fixture-tts"
            assert "Authorization" not in req.headers
            assert body["ProjectName"] == "default"
            state = body["State"]
            n = body.get("NextToken")
            rows = [{"SpeakerID":"S_1","Alias":"One","State":state}] if state=="Success" and not n else (
                   [{"SpeakerID":"S_2","Alias":"Two","State":state}] if state=="Success" else [])
            return httpx.Response(200,json={"ResponseMetadata":{},"Result":{"Statuses":rows,"NextToken":"next" if state=="Success" and not n else ""}})
        assert req.url.host == "voice.cn-beijing.volces.com"
        assert req.headers["X-Api-Key"] == "fixture-tts"
        assert "Authorization" not in req.headers
        vid = body["speaker_id"]
        return httpx.Response(200,json={"speaker_id":vid,"status":2,"speaker_status":[{"model_type":5 if vid=="S_1" else 4,"demo_audio":"do not fetch"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        candidates = await list_clone_candidates(client,"fixture-tts")
        assert candidates == {"S_1":"One","S_2":"Two"}
        assert (await query_clone(client,"fixture-tts","S_1","One")).source == "clone"
        assert await query_clone(client,"fixture-tts","S_2","Two") is None
    assert len(calls)==5


@run_async
async def test_invalid_or_unavailable_directory_is_not_empty_success():
    for status, payload in [(403, {}), (200,{"ResponseMetadata":{"Error":{"Code":"Forbidden"}}}),
                            (200,{"ResponseMetadata":{},"Result":{"Statuses":[],"NextToken":None}}),
                            (200,{"ResponseMetadata":{},"Result":{"ProjectName":"other","Statuses":[],"NextToken":""}})]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(status,json=payload))) as client:
            with pytest.raises((httpx.HTTPError,ValueError)):
                await list_clone_candidates(client,"fixture-tts")


@run_async
async def test_wrong_returned_voice_does_not_validate():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={
        "speaker_id":"S_other","status":2,"speaker_status":[{"model_type":5}]}))) as client:
        with pytest.raises(ValueError):
            await query_clone(client,"fixture-key","S_1")
