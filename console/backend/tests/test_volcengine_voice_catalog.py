import asyncio
from functools import wraps
import json
from unittest.mock import patch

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
            assert "MaxResults" not in body and "NextToken" not in body
            page = body["PageNumber"]
            assert body["PageSize"] == 1
            rows = [{"SpeakerID":"S_1","Alias":"One","State":state}] if state=="Success" and page==1 else (
                   [{"SpeakerID":"S_2","Alias":"Two","State":state}] if state=="Success" else
                   [{"SpeakerID":"S_3","Alias":"Three","State":state}])
            total = 2 if state == "Success" else 1
            return httpx.Response(200,json={"ResponseMetadata":{},"Result":{
                "Statuses":rows,"PageNumber":page,"PageSize":1,"TotalCount":total,
                "NextToken":"ignored" if page==1 and state=="Success" else ""}})
        assert req.url.host == "voice.cn-beijing.volces.com"
        assert req.headers["X-Api-Key"] == "fixture-tts"
        assert "Authorization" not in req.headers
        vid = body["speaker_id"]
        return httpx.Response(200,json={"speaker_id":vid,"status":2,"speaker_status":[{"model_type":5 if vid=="S_1" else 4,"demo_audio":"do not fetch"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch("app.volcengine_voice_catalog.PAGE_SIZE",1):
            candidates = await list_clone_candidates(client,"fixture-tts")
        assert candidates == {"S_1":"One","S_2":"Two","S_3":"Three"}
        assert (await query_clone(client,"fixture-tts","S_1","One")).source == "clone"
        assert await query_clone(client,"fixture-tts","S_2","Two") is None
    assert len(calls)==5
    assert [(body["State"],body["PageNumber"]) for host,body in calls if host=="open.volcengineapi.com"] == [
        ("Success",1),("Success",2),("Active",1)]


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


@run_async
async def test_page_number_mode_avoids_explorer_invalid_parameter():
    requests = []
    def handler(req):
        body = json.loads(req.content)
        requests.append(body)
        if "MaxResults" in body and "NextToken" not in body:
            # Actual API Explorer error observed by the user.
            return httpx.Response(400,json={"ResponseMetadata":{"Action":"BatchListMegaTTSTrainStatus",
                "Version":"2025-05-21","Error":{"Code":"InvalidParameter",
                "Message":"Invalid parameter: Request.TokenRequest.MaxResults MaxResults must be used together with NextToken and be in range [0, 100], got 10"}}})
        return httpx.Response(200,json={"ResponseMetadata":{},"Result":{
            "PageNumber":1,"PageSize":100,"TotalCount":0,"Statuses":[],
            "NextToken":None if body["State"]=="Active" else ""}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await list_clone_candidates(client,"fixture-tts") == {}
    assert [body["State"] for body in requests] == ["Success","Active"]
    assert all(set(body) == {"ProjectName","SpeakerIDs","State","PageNumber","PageSize"} for body in requests)


@run_async
async def test_partial_or_repeated_pages_rejected():
    for reason in ("short","duplicate","wrong_page","changed_total"):
        def handler(req):
            body = json.loads(req.content)
            page = body["PageNumber"]
            row = {"SpeakerID":"S_1" if page==1 or reason=="duplicate" else "S_2",
                   "State":"Success"}
            return httpx.Response(200,json={"ResponseMetadata":{},"Result":{
                "PageNumber":1 if reason=="wrong_page" else page,
                "PageSize":1,"TotalCount":3 if reason=="changed_total" and page==2 else 2,
                "Statuses":[] if reason=="short" and page==2 else [row],
                "NextToken":"ignored"}})
        with patch("app.volcengine_voice_catalog.PAGE_SIZE",1):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with pytest.raises(ValueError):
                    await list_clone_candidates(client,"fixture-tts")
