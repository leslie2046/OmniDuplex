import asyncio
from functools import wraps
import json
from unittest.mock import patch

import httpx
import pytest
from app.volcengine_voice_catalog import (list_clone_candidates, query_clone, openapi_request, SEED3_MODEL, ICL2_MODEL)


async def fetch_clones(client, model=SEED3_MODEL):
    async def request(url, body):
        return await openapi_request(client, {"ak":"fixture-ak","sk":"fixture-sk"},url,body)
    return await list_clone_candidates(request,"project-fixture",model)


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
            assert "fixture-ak/" in req.headers["Authorization"]
            assert "X-Api-Key" not in req.headers and "fixture-sk" not in str(req.headers)
            assert body["ProjectName"] == "project-fixture"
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
            candidates = await fetch_clones(client)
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
                await fetch_clones(client)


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
        assert await fetch_clones(client) == {}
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
                    await fetch_clones(client)


def test_actual_model_details_distinguish_icl2_and_seed3():
    from app.volcengine_voice_catalog import clone_supports_model, ICL2_MODEL, SEED3_MODEL
    # Sanitized structure from user's HTTP 200 response; no account IDs,
    # signed audio URLs, avatar URLs, or personal names from the attachment.
    icl = {"ModelType":5,"IclSpeakerId":"ICL_fixture_2","ResourceID":"seed-icl-2.0",
           "SupportedModels":[{"Model":"seed-tts-2.0-standard","SupportedLanguages":["zh-cn"]},
                              {"Model":"seed-tts-2.0-omni","SupportedLanguages":["zh-cn"]}]}
    seed3 = {"ModelType":5,"IclSpeakerId":"ICL_fixture_3","ResourceID":"volc.seedtts3.default",
             "SupportedModels":[{"Model":"doubao-seed-tts-3.0","SupportedLanguages":["zh-cn"]}]}
    old = {"ModelType":1,"IclSpeakerId":"ICL_fixture_1","ResourceID":"seed-icl-1.0",
           "SupportedModels":[{"Model":"","SupportedLanguages":["zh-cn"]}]}
    def row(*models):
        return {"SpeakerID":"S_fixture","ResourceID":"seed-icl-2.0","State":"Success",
                "Alias":"fixture","ModelTypeDetails":list(models)}
    assert clone_supports_model(row(icl,seed3,old),ICL2_MODEL) is True
    assert clone_supports_model(row(icl,seed3,old),SEED3_MODEL) is True
    assert clone_supports_model(row(icl),SEED3_MODEL) is False
    assert clone_supports_model(row(seed3),ICL2_MODEL) is False
    assert clone_supports_model(row(old),ICL2_MODEL) is False
    assert clone_supports_model(row(),SEED3_MODEL) is False
    assert clone_supports_model({"SpeakerID":"S_fixture"},SEED3_MODEL) is None
    with pytest.raises(ValueError):
        clone_supports_model(row({"ModelType":5,"ResourceID":"seed-icl-2.0"}),ICL2_MODEL)


def test_system_catalog_requires_exact_resource():
    from app.volcengine_voice_catalog import voice_catalog_entry
    row = {"VoiceType":"multi_fixture_v3_uranus_bigtts","Name":"fixture","ResourceID":"volc.seedtts3.default"}
    voice = voice_catalog_entry(row,"volc.seedtts3.default")
    assert voice.source == "system" and voice.preset and voice.name == "fixture"
    with pytest.raises(ValueError):
        voice_catalog_entry(row,"seed-icl-2.0")


@run_async
async def test_icl2_independent_voice_validation_uses_legacy_speech_domain_not_openapi():
    from app.volcengine_voice_catalog import ICL2_MODEL, SEED3_MODEL
    hosts = []
    def handler(req):
        hosts.append(req.url.host)
        assert req.headers["X-Api-Key"] == "fixture-tts"
        assert "Authorization" not in req.headers
        value = json.loads(req.content)
        assert value["speaker_id"] == "S_fixture"
        return httpx.Response(200,json={"speaker_id":"S_fixture","status":2,
            "speaker_status":[{"model_type":5 if req.url.host=="openspeech.bytedance.com" else 1}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (await query_clone(client,"fixture-tts","S_fixture",model=ICL2_MODEL)).source == "clone"
        assert await query_clone(client,"fixture-tts","S_fixture",model=SEED3_MODEL) is None
        with pytest.raises(ValueError):
            await query_clone(client,'{"app_id":"fixture","key":"secret"}',"S_fixture",model=SEED3_MODEL)
    assert hosts == ["openspeech.bytedance.com","voice.cn-beijing.volces.com"]


@run_async
async def test_system_pagination_uses_requested_resource_and_never_fetches_audio():
    from app.volcengine_voice_catalog import list_system_voices
    calls = []
    async def request(url, body):
        calls.append((url, body))
        assert url.endswith("Action=ListSpeakers&Version=2025-05-20")
        resource = "volc.seedtts3.default"
        page = body["Page"]
        assert body == {"ResourceIDs":[],"Page":page,"Limit":1}
        return httpx.Response(200,request=httpx.Request("POST",url),json={"ResponseMetadata":{},
            "Result":{"Total":2,"Speakers":[{"VoiceType":f"multi_fixture{page}","Name":f"Voice {page}",
                                              "ResourceID":resource,"TrialURL":"never fetched"}]}})
    voices = await list_system_voices(request,page_size=1)
    assert [v.id for v in voices] == ["multi_fixture1","multi_fixture2"]
    assert [v.source for v in voices] == ["system","system"]
    assert len(calls) == 2


@run_async
async def test_system_directory_rejects_incomplete_or_unauthorized_results():
    from app.volcengine_voice_catalog import CatalogResponseError, list_system_voices
    for status, payload, expected in (
        (200, {"ResponseMetadata":{}, "Result":{"Total":2,"Speakers":[]}}, CatalogResponseError),
        (200, {"ResponseMetadata":{}, "Result":{"Total":2,"Speakers":None}}, CatalogResponseError),
        (200, {"ResponseMetadata":{}, "Result":{"Total":0}}, CatalogResponseError),
        (200, {"ResponseMetadata":{"Error":{"Code":"InvalidAccessKey"}}, "Result":{"Total":0,"Speakers":[]}}, CatalogResponseError),
        (401, {"ResponseMetadata":{"Error":{"Code":"InvalidAccessKey"}}}, httpx.HTTPStatusError)):
        async def request(url, body):
            return httpx.Response(status,request=httpx.Request("POST",url),json=payload)
        with pytest.raises(expected):
            await list_system_voices(request)


@run_async
async def test_complete_system_directory_without_3_0_coverage_returns_empty_subset():
    from app.volcengine_voice_catalog import list_system_voices
    for result in ({"Total":0,"Speakers":[]},{"Total":0,"Speakers":None},
                   {"Total":1,"Speakers":[{"VoiceType":"old","Name":"old","ResourceID":"seed-tts-2.0"}]}):
        async def request(url, body):
            return httpx.Response(200,request=httpx.Request("POST",url),json={"ResponseMetadata":{},"Result":result})
        assert await list_system_voices(request) == []


@run_async
async def test_successful_explicit_zero_count_clone_null_or_omitted_is_valid_but_partial_is_not():
    from app.volcengine_voice_catalog import CatalogResponseError, list_clone_candidates
    for result, accepted in (
        ({"Statuses":None,"TotalCount":0,"PageNumber":1,"PageSize":100}, True),
        ({"Statuses":[],"TotalCount":0,"PageNumber":1,"PageSize":100}, True),
        ({"TotalCount":0,"PageNumber":1,"PageSize":100}, True),
        ({"TotalCount":1,"PageNumber":1,"PageSize":100}, False),
        ({"Statuses":None,"TotalCount":1,"PageNumber":1,"PageSize":100}, False),
        ({"Statuses":None,"TotalCount":0,"PageNumber":2,"PageSize":100}, False),
        ({"Statuses":None,"TotalCount":0,"PageSize":100}, False),
        ({"TotalCount":0,"PageNumber":1}, False),
        ({"TotalCount":False,"PageNumber":1,"PageSize":100}, False)):
        async def request(url, body):
            return httpx.Response(200,request=httpx.Request("POST",url),json={"ResponseMetadata":{},"Result":result})
        if accepted:
            assert await list_clone_candidates(request,"fixture",SEED3_MODEL) == {}
        else:
            with pytest.raises(CatalogResponseError, match="invalid_clone_page"):
                await list_clone_candidates(request,"fixture",SEED3_MODEL)


@run_async
async def test_system_directory_filters_mixed_resources_without_following_media():
    from app.volcengine_voice_catalog import list_system_voices
    async def request(url, body):
        assert body["ResourceIDs"] == []
        rows = [{"VoiceType":"old","Name":"旧","ResourceID":"seed-tts-2.0"},
                {"VoiceType":"v3","Name":"新","ResourceID":"volc.seedtts3.default"},
                {"VoiceType":"private","Name":"旧复刻","ResourceID":"seed-icl-2.0"}]
        return httpx.Response(200,request=httpx.Request("POST",url),
                              json={"ResponseMetadata":{},"Result":{"Total":len(rows),"Speakers":rows}})
    assert [v.id for v in await list_system_voices(request)] == ["v3"]


@run_async
async def test_legacy_icl_query_has_separate_documented_headers():
    def handler(req):
        assert req.url.host == "openspeech.bytedance.com"
        assert req.headers["X-Api-App-Key"] == "fixture-app"
        assert req.headers["X-Api-Access-Key"] == "fixture-token"
        assert req.headers["X-Api-Resource-Id"] == ICL2_MODEL
        assert "X-Api-Key" not in req.headers and "Authorization" not in req.headers
        return httpx.Response(200,json={"speaker_id":"S_fixture","status":4,"speaker_status":[{"model_type":5}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await query_clone(client,'{"app_id":"fixture-app","key":"fixture-token"}',"S_fixture",model=ICL2_MODEL)


@pytest.mark.parametrize("secret", ["fixture-legacy_+/=", "fixture.opaque!:@#%", "fixture?&{}[]|", "x" * 256])
def test_iam_secret_accepts_opaque_visible_ascii_without_normalization(secret):
    from app.providers import VoiceCatalogCredentials
    value = VoiceCatalogCredentials(project="fixture", access_key_id="fixture-ak", secret_access_key=secret)
    assert value.secret_access_key.get_secret_value() == secret


@pytest.mark.parametrize("secret", ["", "x" * 257, "has space", " leading", "trailing ", "line\nfeed",
                                     "carriage\rreturn", "tab\tstop", "nul\x00", "delete\x7f", "非 ASCII", "********"])
def test_iam_secret_rejects_invalid_input(secret):
    from app.providers import VoiceCatalogCredentials
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        VoiceCatalogCredentials(project="fixture", access_key_id="fixture-ak", secret_access_key=secret)


@pytest.mark.parametrize("ak", ["fixture,ak", "fixture.ak", "fixture:ak", "fixture ak", "line\nfeed", "********"])
def test_iam_access_key_id_retains_header_delimiter_restrictions(ak):
    from app.providers import VoiceCatalogCredentials
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        VoiceCatalogCredentials(project="fixture", access_key_id=ak, secret_access_key="fixture-sk.!:@")


def test_iam_punctuation_is_signed_as_exact_opaque_bytes():
    from datetime import datetime, timezone
    import hashlib
    import hmac
    from app.volcengine_voice_catalog import LIST_URL, sign_openapi
    from app.providers import VoiceCatalogCredentials
    secret = "fixture-sk.!:@#%"
    value = VoiceCatalogCredentials(project="fixture", access_key_id="fixture-ak", secret_access_key=secret)
    data, headers = sign_openapi(LIST_URL, {"ak":value.access_key_id.get_secret_value(),
        "sk":value.secret_access_key.get_secret_value()}, {"ProjectName":"fixture"},
        now=datetime(2026,1,1,tzinfo=timezone.utc))
    digest = hashlib.sha256(data).hexdigest()
    scope = "20260101/cn-beijing/speech_saas_prod/request"
    canonical = ("POST\n/\nAction=BatchListMegaTTSTrainStatus&Version=2025-05-21\n"
                 "host:open.volcengineapi.com\nx-content-sha256:" + digest +
                 "\nx-date:20260101T000000Z\n\nhost;x-content-sha256;x-date\n" + digest)
    signing_key = secret.encode("ascii")
    for part in ("20260101", "cn-beijing", "speech_saas_prod", "request"):
        signing_key = hmac.new(signing_key, part.encode("ascii"), hashlib.sha256).digest()
    message = "HMAC-SHA256\n20260101T000000Z\n" + scope + "\n" + hashlib.sha256(canonical.encode()).hexdigest()
    expected = hmac.new(signing_key, message.encode(), hashlib.sha256).hexdigest()
    assert headers["Authorization"].endswith("Signature=" + expected)
    assert secret not in str(headers)


@run_async
async def test_system_catalog_supports_observed_3050_records_with_bounded_serial_pages():
    from app.volcengine_voice_catalog import list_system_voices, SYSTEM_PAGE_SIZE
    pages = []
    total = 3050
    async def request(url,body):
        assert body["ResourceIDs"] == [] and body["Limit"] == SYSTEM_PAGE_SIZE == 30
        page = body["Page"]
        assert page == len(pages) + 1
        pages.append(page)
        rows = [{"ResourceID":"seed-tts-3.0" if i == 1502 else "volc.seedtts3.default" if i < 3000 else "seed-tts-2.0",
                 "VoiceType":f"fixture_{1499 if i in (1500,1501,1502) else i}","Name":f"Fixture {i}"}
                for i in range((page-1)*30,min(page*30,total))]
        return httpx.Response(200,request=httpx.Request("POST",url),
            json={"ResponseMetadata":{},"Result":{"Total":total,"Speakers":rows}})
    voices = await list_system_voices(request)
    assert len(pages) == 102
    assert len(voices) == 2997
    assert [v.id for v in voices] == [f"fixture_{i}" for i in range(3000) if i not in (1500,1501,1502)]
    assert next(v.name for v in voices if v.id == "fixture_1499") == "Fixture 1499"


@run_async
async def test_system_catalog_rejects_over_budget_without_fetching_more_pages():
    from app.volcengine_voice_catalog import CatalogResponseError, list_system_voices, MAX_SYSTEM_VOICES
    calls = []
    async def request(url,body):
        calls.append(body)
        return httpx.Response(200,request=httpx.Request("POST",url),
            json={"ResponseMetadata":{},"Result":{"Total":MAX_SYSTEM_VOICES+1,"Speakers":[]}})
    with pytest.raises(CatalogResponseError,match="system_catalog_limit"):
        await list_system_voices(request)
    assert len(calls) == 1


@run_async
async def test_observed_success_eight_and_active_null_returns_all_compatible_clones():
    from app.volcengine_voice_catalog import list_clone_candidates
    async def request(url,body):
        assert body["PageNumber"] == 1 and body["PageSize"] == 100
        active = body["State"] == "Active"
        rows = None if active else [{"SpeakerID":f"S_fixture{i}","State":"Success","ModelTypeDetails":[
            {"ModelType":5,"ResourceID":"volc.seedtts3.default","SupportedModels":[{"Model":"doubao-seed-tts-3.0"}]},
            {"ModelType":5,"ResourceID":"seed-icl-2.0","SupportedModels":[{"Model":"seed-tts-2.0-standard"}]}
        ]} for i in range(8)]
        return httpx.Response(200,request=httpx.Request("POST",url),json={"ResponseMetadata":{},
            "Result":{"Statuses":rows,"TotalCount":0 if active else 8,"PageNumber":1,"PageSize":100}})
    for model in (SEED3_MODEL,ICL2_MODEL):
        assert set(await list_clone_candidates(request,"fixture-project",model)) == {f"S_fixture{i}" for i in range(8)}


@run_async
async def test_system_directory_deduplicates_late_short_page_and_rejects_malformed_duplicate():
    from app.volcengine_voice_catalog import CatalogResponseError, list_system_voices
    def voice(vid, name="valid", resource="volc.seedtts3.default"):
        return {"ResourceID":resource,"VoiceType":vid,"Name":name}
    async def request(url,body):
        rows = [voice("one"),voice("two")] if body["Page"] == 1 else [voice("one")]
        return httpx.Response(200,request=httpx.Request("POST",url),
            json={"ResponseMetadata":{},"Result":{"Total":3,"Speakers":rows}})
    assert [v.id for v in await list_system_voices(request,page_size=2)] == ["one","two"]
    async def malformed(url,body):
        rows = [voice("one"),voice("one",name="")]
        return httpx.Response(200,request=httpx.Request("POST",url),
            json={"ResponseMetadata":{},"Result":{"Total":2,"Speakers":rows}})
    with pytest.raises(CatalogResponseError,match="invalid_system_voice"):
        await list_system_voices(malformed,page_size=2)


@run_async
async def test_system_directory_rejects_replayed_or_stalled_full_page():
    from app.volcengine_voice_catalog import CatalogResponseError, list_system_voices
    def row(vid):
        return {"ResourceID":"volc.seedtts3.default","VoiceType":vid,"Name":"valid"}
    for second,expected in ((["two","one"],"repeated_system_page"),(["one","one"],"system_page_no_progress")):
        calls=[]
        async def request(url,body):
            calls.append(body["Page"])
            rows = ["one","two"] if body["Page"] == 1 else second
            return httpx.Response(200,request=httpx.Request("POST",url),
                json={"ResponseMetadata":{},"Result":{"Total":6,"Speakers":[row(x) for x in rows]}})
        with pytest.raises(CatalogResponseError,match=expected):
            await list_system_voices(request,page_size=2)
        assert calls == [1,2]

    # A non-adjacent replay must also be rejected, even if reordered.
    calls=[]
    async def nonadjacent(url,body):
        calls.append(body["Page"])
        rows = {1:["one","two"],2:["three","four"],3:["two","one"]}[body["Page"]]
        return httpx.Response(200,request=httpx.Request("POST",url),
            json={"ResponseMetadata":{},"Result":{"Total":8,"Speakers":[row(x) for x in rows]}})
    with pytest.raises(CatalogResponseError,match="repeated_system_page"):
        await list_system_voices(nonadjacent,page_size=2)
    assert calls == [1,2,3]
