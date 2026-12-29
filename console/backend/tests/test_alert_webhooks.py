import asyncio
from datetime import timedelta
import hashlib
import hmac

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.access import now
from app.alert_webhooks import claim, deliver, finish, enqueue
from app.config import AlertWebhook
from app.gpu_history import digest
from app.inference_alerts import persist, observe
from app.models import InferenceAlertDelivery, InferenceAlertEvent
from tests.test_access import setup, signin


def test_webhook_outbox_and_retry(setup):
    admin, member=signin(setup,"owner"),signin(setup,"member")
    secret="a"*40
    endpoint="https://webhook.example.test/private?token=hidden"
    setup.alert_webhooks={"ops":AlertWebhook(endpoint=endpoint,signing_secret=secret,critical_only=True)}
    engine=create_engine(setup.database_url.get_secret_value())
    issuer=digest(setup.oidc_issuer)
    start=now()-timedelta(minutes=10)
    try:
        for offset in range(3):
            at=start+timedelta(minutes=offset)
            o=observe("fixture","cascade","node:talker","no_routable_replica","critical",True,at)
            persist(engine,setup,[],at,[o])
        with Session(engine) as db:
            rows=db.scalars(select(InferenceAlertDelivery)).all()
            assert len(rows)==1 and rows[0].status=="pending"
        first=claim(engine,setup)
        assert first and claim(engine,setup) is None
        job, token, payload, channel=first
        assert payload["transition"]=="firing"
        def receiver(req):
            stamp=req.headers["X-OmniDuplex-Timestamp"]
            signature=hmac.new(secret.encode(),stamp.encode()+b"."+req.content,hashlib.sha256).hexdigest()
            assert req.headers["X-OmniDuplex-Signature"]=="sha256="+signature
            assert req.headers["Idempotency-Key"]=="omniduplex-alert-"+str(job)
            assert secret.encode() not in req.content
            return httpx.Response(503)
        async def send():
            async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
                return await deliver(client,job,payload,channel)
        error,retry=asyncio.run(send())
        assert (error,retry)==("http_503",True)
        finish(engine,setup,job,token,error,retry)
        assert claim(engine,setup) is None
        with Session(engine) as db,db.begin():
            row=db.get(InferenceAlertDelivery,job)
            assert row.status=="pending" and row.attempts==1
            row.next_attempt=now()-timedelta(seconds=1)
        second=claim(engine,setup)
        assert second[0]==job and second[1]!=token
        finish(engine,setup,job,token,None,False)
        with Session(engine) as db,db.begin():
            row=db.get(InferenceAlertDelivery,job)
            assert row.status=="sending"
            row.lease_until=now()-timedelta(seconds=1)
        third=claim(engine,setup)
        assert third[0]==job and third[1]!=second[1]
        finish(engine,setup,job,third[1],None,False)
        for offset in (3,4):
            at=start+timedelta(minutes=offset)
            persist(engine,setup,[],at,[observe("fixture","cascade","node:talker","no_routable_replica","critical",False,at)])
        setup.alert_webhooks={"ops":AlertWebhook(endpoint="https://other.example.test/alerts",signing_secret=secret)}
        assert claim(engine,setup) is None
        path="/api/admin/inference/webhook-deliveries"
        assert member.get(path).status_code==403
        response=admin.get(path)
        assert response.is_success,response.text
        assert secret not in response.text and "hidden" not in response.text and "example.test" not in response.text
        data=response.json()
        assert [d["status"] for d in data["deliveries"]]==["failed","sent"]
        assert data["deliveries"][0]["error_code"]=="channel_changed"
    finally:
        engine.dispose()


def test_webhook_configuration():
    with pytest.raises(ValueError):
        AlertWebhook(endpoint="http://example.test",signing_secret="a"*40)
    with pytest.raises(ValueError):
        AlertWebhook(endpoint="https://user:password@example.test",signing_secret="a"*40)
    with pytest.raises(ValueError):
        AlertWebhook(endpoint="https://example.test",signing_secret="short")


def test_robot_formats():
    import base64
    import json
    from app.alert_webhooks import prepare_request
    payload={"version":1,"event_id":"42","service":"minicpm-o","subject":"node:talker","rule":"no_routable_replica","severity":"critical","transition":"resolved","created_at":"2026-12-14T00:00:00+00:00"}
    secret="robot-secret"
    endpoints={"wecom":"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test",
               "dingtalk":"https://oapi.dingtalk.com/robot/send?access_token=test",
               "feishu":"https://open.feishu.cn/open-apis/bot/v2/hook/test"}
    for fmt,endpoint in endpoints.items():
        channel=AlertWebhook(format=fmt,endpoint=endpoint,signing_secret=secret if fmt!="wecom" else "")
        url,body,headers=prepare_request(10,payload,channel,1700000000)
        data=json.loads(body)
        if fmt=="feishu":
            assert data["msg_type"]=="text"
            expected=base64.b64encode(hmac.new(("1700000000\\n"+secret).replace("\\n","\n").encode(),b"",hashlib.sha256).digest()).decode()
            assert data["sign"]==expected and data["timestamp"]=="1700000000"
            message=data["content"]["text"]
        else:
            assert data["msgtype"]=="text"
            message=data["text"]["content"]
            if fmt=="dingtalk":
                expected=base64.b64encode(hmac.new(secret.encode(),("1700000000000\n"+secret).encode(),hashlib.sha256).digest()).decode()
                assert url.params["timestamp"]=="1700000000000" and url.params["sign"]==expected
                assert url.params["access_token"]=="test"
        assert "恢复" in message and "42" in message and secret not in message
        async def send(response):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:response)) as client:
                return await deliver(client,10,payload,channel)
        key="code" if fmt=="feishu" else "errcode"
        assert asyncio.run(send(httpx.Response(200,json={key:0})))==(None,False)
        assert asyncio.run(send(httpx.Response(200,json={key:9999})))==("robot_rejected",False)
        assert asyncio.run(send(httpx.Response(200,content=b"x"*20000)))==("robot_response_invalid",True)
        assert asyncio.run(send(httpx.Response(200,json={key:"0"})))==("robot_response_invalid",True)
    with pytest.raises(ValueError):
        AlertWebhook(format="wecom",endpoint="https://example.test/send")


def test_channel_controls(setup):
    admin, member=signin(setup,"owner"),signin(setup,"member")
    setup.alert_webhooks={"ops":AlertWebhook(endpoint="https://example.test/alerts",signing_secret="a"*40)}
    engine=create_engine(setup.database_url.get_secret_value())
    start=now()-timedelta(minutes=20)
    path="/api/admin/inference/webhook-channels/ops"
    body={"version":0,"enabled":False,"services":["minicpm-o"],"critical_only":True}
    try:
        for i in range(2):
            at=start+timedelta(minutes=i)
            persist(engine,setup,[],at,[observe("fixture","minicpm-o","node","container_abnormal","warning",True,at)])
        assert member.patch(path,json=body).status_code==403
        assert admin.patch(path,json={**body,"endpoint":"https://other.test"}).status_code==422
        assert admin.patch(path,json=body,headers={"x-csrf-token":"bad"}).status_code==403
        response=admin.patch(path,json=body)
        assert response.is_success,response.text
        assert response.json()["version"]==1 and not response.json()["enabled"]
        assert admin.patch(path,json=body).status_code==409
        assert claim(engine,setup) is None
        with Session(engine) as db:
            assert db.scalar(select(InferenceAlertDelivery)).error_code=="channel_disabled"
        for i in range(2,4):
            at=start+timedelta(minutes=i)
            persist(engine,setup,[],at,[observe("fixture","minicpm-o","node","container_abnormal","warning",False,at)])
        with Session(engine) as db:
            assert len(db.scalars(select(InferenceAlertDelivery)).all())==1
        setup.alert_webhooks={"ops":AlertWebhook(endpoint="https://other.test/alerts",signing_secret="a"*40)}
        channels=admin.get("/api/admin/inference/webhook-deliveries").json()["channels"]
        assert channels[0]["version"]==0 and channels[0]["enabled"]
    finally:
        engine.dispose()


def test_managed_channel_and_test_isolation(setup):
    from app.models import ManagedAlertWebhook, InferenceAlertEvent
    from app.provider_credentials import decrypt
    from sqlalchemy import func
    admin,member=signin(setup,"owner"),signin(setup,"member")
    root="/api/admin/inference/webhook-managed-channels"
    history="/api/admin/inference/webhook-deliveries"
    body={"version":0,"name":"managed","format":"generic","enabled":True,"services":[],
        "critical_only":False,"endpoint":"https://alerts.example.test/private?token=unprintable",
        "signing_secret":"private-key"*4}
    assert member.post(root,json=body).status_code==403
    invalid=admin.post(root,json={**body,"endpoint":["private-data"]})
    assert invalid.status_code==422 and "private-data" not in invalid.text
    assert admin.post(root,json={**body,"endpoint":"https://127.0.0.1/alerts"}).status_code==422
    malformed=admin.post(root,json={**body,"endpoint":"https://bad.example.test:NOT_A_PORT/private?token=unprintable"})
    assert malformed.status_code==422 and "unprintable" not in malformed.text
    created=admin.post(root,json=body)
    assert created.status_code==201,created.text
    c=created.json()
    assert not c["enabled"] and c["host"]=="alerts.example.test" and c["source"]=="console"
    assert "unprintable" not in created.text and "private-key" not in created.text
    cid=c["managed_id"]
    path=root+"/"+cid
    engine=create_engine(setup.database_url.get_secret_value())
    issuer=digest(setup.oidc_issuer)
    try:
        with Session(engine) as db:
            row=db.get(ManagedAlertWebhook,cid)
            assert "unprintable" not in row.credential_ciphertext and "private-key" not in row.credential_ciphertext
            assert "unprintable" in decrypt(setup.provider_key_dir,setup.oidc_issuer,"alert-webhook:"+cid,row.credential_ciphertext)
        test_path="/api/admin/inference/webhook-channels/managed/test"
        assert member.post(test_path,json={"version":c["version"],"managed_id":cid}).status_code==403
        queued=admin.post(test_path,json={"version":c["version"],"managed_id":cid})
        assert queued.status_code==202,queued.text
        assert queued.json()["kind"]=="test" and queued.json()["event_id"] is None
        assert admin.post(test_path,json={"version":c["version"],"managed_id":cid}).status_code==429
        job=claim(engine,setup)
        assert job and job[2]["kind"]=="test" and job[2]["_managed_destination"]
        finish(engine,setup,job[0],job[1],"http_503",True)
        with Session(engine) as db:
            assert db.get(InferenceAlertDelivery,job[0]).status=="failed"
            assert db.scalar(select(func.count()).select_from(InferenceAlertEvent))==0
        edit={"name":c["name"],"format":c["format"],"version":c["version"],"enabled":True,
            "services":[],"critical_only":False}
        enabled=admin.patch(path,json=edit)
        assert enabled.is_success,enabled.text
        assert enabled.json()["enabled"]
        now_stamp=now()
        with Session(engine) as db,db.begin():
            event=InferenceAlertEvent(issuer_ref=issuer,alert_key="test-managed",service="cascade",subject="fixture",
                rule="no_routable_replica",severity="critical",transition="firing",created_at=now_stamp)
            db.add(event);enqueue(db,setup,issuer,[event],now_stamp)
        # Disable then enable before worker claims: queued old generation must
        # never revive, even though credentials and enabled value match again.
        disabled=admin.patch(path,json={**edit,"version":enabled.json()["version"],"enabled":False}).json()
        enabled=admin.patch(path,json={**edit,"version":disabled["version"]})
        assert enabled.is_success
        assert claim(engine,setup) is None
        old=admin.get(history).json()["deliveries"][0]
        assert old["kind"]=="alert" and old["status"]=="failed" and old["error_code"]=="channel_changed"
        # A -> B -> A target transitions also rotate generation and require explicit new credentials.
        ev=enabled.json()
        assert admin.patch(path,json={**edit,"version":ev["version"],"endpoint":"https://other.example.test"}).status_code==422
        changed=admin.patch(path,json={**edit,"version":ev["version"],"endpoint":"https://other.example.test",
            "signing_secret":"other-key"*4}).json()
        assert changed["enabled"] is False
        restored=admin.patch(path,json={**edit,"version":changed["version"],"endpoint":body["endpoint"],
            "signing_secret":body["signing_secret"]})
        assert restored.is_success and not restored.json()["enabled"]
        assert "private-key" not in admin.get(history).text and "unprintable" not in admin.get(history).text
        assert admin.request("DELETE",path,json={"version":restored.json()["version"]}).is_success
        assert not admin.get(history).json()["channels"]
    finally:
        engine.dispose()


@pytest.mark.parametrize("port",[443,8443])
def test_managed_destination_dns_pinning(monkeypatch,port):
    from app.webhook_network import pinned_url, UnsafeWebhookTarget
    from app import alert_webhooks
    import socket
    payload={"version":1,"event_id":"test-123","kind":"test","service":"test","subject":"test",
        "rule":"test_notification","severity":"test","transition":"test","created_at":"2026-12-24T00:00:00+00:00",
        "_managed_destination":True}
    channel=AlertWebhook(endpoint=f"https://alerts.example.test:{port}/hook?token=mock-secret",signing_secret="a"*40)
    async def exercise():
        loop=asyncio.get_running_loop()
        async def mixed(*args,**kwargs):
            assert args[1]==port
            return [(socket.AF_INET,socket.SOCK_STREAM,6,"",("8.8.8.8",port)),
                (socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",port))]
        monkeypatch.setattr(loop,"getaddrinfo",mixed)
        with pytest.raises(UnsafeWebhookTarget):
            await pinned_url(httpx.URL(f"https://alerts.example.test:{port}/hook"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:pytest.fail("unexpected network"))) as client:
            assert await deliver(client,1,payload,channel)==("unsafe_webhook_target",False)
        async def unavailable(*args,**kwargs):
            raise socket.gaierror("mock DNS temporarily unavailable")
        monkeypatch.setattr(loop,"getaddrinfo",unavailable)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:pytest.fail("unexpected network"))) as client:
            assert await deliver(client,1,payload,channel)==("transport_error",True)
        async def public(*args,**kwargs):
            assert args[1]==port
            return [(socket.AF_INET,socket.SOCK_STREAM,6,"",("8.8.8.8",port))]
        monkeypatch.setattr(loop,"getaddrinfo",public)
        def receiver(req):
            assert req.url.host=="8.8.8.8"
            assert (req.url.port or 443)==port
            assert req.headers["host"]==("alerts.example.test" if port==443 else f"alerts.example.test:{port}")
            assert req.extensions["sni_hostname"]=="alerts.example.test"
            assert b"_managed_destination" not in req.content
            assert "mock-secret" not in req.content.decode()
            return httpx.Response(302,headers={"location":"https://127.0.0.1"})
        monkeypatch.setattr(alert_webhooks.httpx,"AsyncHTTPTransport",lambda **kwargs:httpx.MockTransport(receiver))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:pytest.fail("legacy client used"))) as client:
            assert await deliver(client,1,payload,channel)==("http_302",False)
    asyncio.run(exercise())


def test_deployment_generation_and_managed_name_shadow(setup):
    from app.alert_webhooks import sync_bindings
    from app.models import ManagedAlertWebhook
    admin=signin(setup,"owner")
    secret="a"*40
    endpoint="https://legacy.example.test/hook"
    setup.alert_webhooks={"ops":AlertWebhook(endpoint=endpoint,signing_secret=secret)}
    engine=create_engine(setup.database_url.get_secret_value())
    issuer=digest(setup.oidc_issuer)
    try:
        stamp=now()
        with Session(engine) as db,db.begin():
            ev=InferenceAlertEvent(issuer_ref=issuer,alert_key="deployment-aba",service="cascade",subject="fixture",
                rule="no_routable_replica",severity="critical",transition="firing",created_at=stamp)
            db.add(ev);enqueue(db,setup,issuer,[ev],stamp)
        setup.alert_webhooks={"ops":AlertWebhook(endpoint="https://other.example.test/hook",signing_secret=secret)}
        with Session(engine) as db,db.begin():
            sync_bindings(db,setup,issuer)
        setup.alert_webhooks={"ops":AlertWebhook(endpoint=endpoint,signing_secret=secret)}
        assert claim(engine,setup) is None
        assert admin.get("/api/admin/inference/webhook-deliveries").json()["deliveries"][0]["error_code"]=="channel_changed"

        root="/api/admin/inference/webhook-managed-channels"
        body={"version":0,"name":"managed","format":"generic","enabled":False,"services":[],
            "critical_only":False,"endpoint":"https://managed.example.test","signing_secret":secret}
        c=admin.post(root,json=body).json()
        test_path="/api/admin/inference/webhook-channels/managed/test"
        assert admin.post(test_path,json={"version":c["version"],"managed_id":"old-id"}).status_code==409
        assert admin.post(test_path,json={"version":c["version"],"managed_id":c["managed_id"]}).status_code==202
        # Observe a temporary deployment collision without dispatch; the
        # managed channel's old test must not revive after collision removal.
        setup.alert_webhooks["managed"]=AlertWebhook(endpoint=endpoint,signing_secret=secret)
        with Session(engine) as db,db.begin():
            sync_bindings(db,setup,issuer)
        setup.alert_webhooks.pop("managed")
        assert claim(engine,setup) is None
        with Session(engine) as db:
            assert not db.get(ManagedAlertWebhook,c["managed_id"]).enabled
        assert admin.get("/api/admin/inference/webhook-deliveries").json()["deliveries"][0]["error_code"]=="channel_changed"
    finally:
        engine.dispose()


@pytest.mark.parametrize("address",["127.0.0.1","169.254.169.254","10.0.0.2","100.64.0.1","224.0.0.1",
    "::1","::ffff:127.0.0.1","64:ff9b::7f00:1","64:ff9b:1::a00:1","fe80::1","fc00::1"])
def test_managed_webhook_rejects_special_networks(address):
    from app.webhook_network import public_address,UnsafeWebhookTarget
    with pytest.raises(UnsafeWebhookTarget):
        public_address(address)


@pytest.mark.parametrize("fmt,endpoint",[
    ("generic","https://alerts.example.test:8443/hook"),
    ("wecom","https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fixture"),
    ("dingtalk","https://oapi.dingtalk.com/robot/send?access_token=fixture"),
    ("feishu","https://open.feishu.cn/open-apis/bot/v2/hook/fixture")])
def test_unsigned_webhook_contract(fmt,endpoint):
    import json
    from app.alert_webhooks import prepare_request
    channel=AlertWebhook(endpoint=endpoint,format=fmt)
    payload={"version":1,"event_id":"42","service":"cascade","subject":"fixture",
        "rule":"no_routable_replica","severity":"critical","transition":"firing","created_at":"2026-12-24T00:00:00Z"}
    url,body,headers=prepare_request(10,payload,channel,1700000000)
    data=json.loads(body)
    assert not any(key.lower() in ("x-omniduplex-timestamp","x-omniduplex-signature") for key in headers)
    assert "timestamp" not in url.params and "sign" not in url.params
    assert "timestamp" not in data and "sign" not in data
    assert headers["Idempotency-Key"]=="omniduplex-alert-10"
    if fmt=="generic":
        assert data==payload and url.port==8443
    elif fmt=="feishu":
        assert data["msg_type"]=="text" and "触发" in data["content"]["text"]
    else:
        assert data["msgtype"]=="text" and "触发" in data["text"]["content"]
    async def send():
        def recv(req):
            assert req.url==url and req.content==body
            return httpx.Response(200,json={"code":0} if fmt=="feishu" else {"errcode":0})
        async with httpx.AsyncClient(transport=httpx.MockTransport(recv)) as client:
            return await deliver(client,10,payload,channel)
    assert asyncio.run(send())==(None,False)


def test_optional_signature_save_preserve_clear_and_target_change(setup):
    admin=signin(setup,"owner")
    root="/api/admin/inference/webhook-managed-channels"
    body={"version":0,"name":"optional","format":"generic","enabled":False,"services":[],
        "critical_only":False,"endpoint":"https://alerts.example.test:8443/private"}
    created=admin.post(root,json=body)
    assert created.status_code==201,created.text
    c=created.json()
    assert not c["signed"] and not c["enabled"]
    path=root+"/"+c["managed_id"]
    fields={k:body[k] for k in ("name","format","enabled","services","critical_only")}
    changed=admin.patch(path,json={**fields,"version":c["version"],"endpoint":"https://other.example.test:9443/hook"})
    assert changed.is_success and not changed.json()["signed"]
    signed=admin.patch(path,json={**fields,"version":changed.json()["version"],"signing_secret":"mock-signing-key-"*3})
    assert signed.is_success and signed.json()["signed"]
    kept=admin.patch(path,json={**fields,"version":signed.json()["version"],"enabled":True})
    assert kept.is_success and kept.json()["signed"] and kept.json()["enabled"]
    assert admin.patch(path,json={**fields,"version":kept.json()["version"],"endpoint":"https://other.example.test:8443/hook"}).status_code==422
    test=admin.post("/api/admin/inference/webhook-channels/optional/test",json={"version":kept.json()["version"],"managed_id":c["managed_id"]})
    assert test.status_code==202
    unsigned=admin.patch(path,json={**fields,"version":kept.json()["version"],"enabled":True,"signing_secret":""})
    assert unsigned.is_success and not unsigned.json()["signed"] and not unsigned.json()["enabled"]
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        assert claim(engine,setup) is None
        with Session(engine) as db:
            row=db.get(InferenceAlertDelivery,test.json()["id"])
            assert row.status=="failed" and row.error_code=="channel_changed"
    finally:
        engine.dispose()
    assert admin.patch(path,json={**fields,"version":unsigned.json()["version"],"endpoint":"https://other.example.test:0/hook"}).status_code==422
    assert admin.patch(path,json={**fields,"version":unsigned.json()["version"],"endpoint":"http://other.example.test:8443/hook"}).status_code==422


@pytest.mark.parametrize("endpoint",[
    "https://example.test:0/hook","https://example.test:65536/hook",
    "https://example.test:-1/hook","https://127.0.0.1:8443/hook",
    "https://[::1]:8443/hook","http://example.test:8443/hook"])
def test_managed_webhook_port_validation_does_not_relax_ssrf(endpoint):
    from app.webhook_network import validate_url,UnsafeWebhookTarget
    with pytest.raises(UnsafeWebhookTarget):
        validate_url(endpoint)
