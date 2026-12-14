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
            o=observe("fixture","cascade-api","node:talker","no_routable_replica","critical",True,at)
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
            persist(engine,setup,[],at,[observe("fixture","cascade-api","node:talker","no_routable_replica","critical",False,at)])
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
    payload={"version":1,"event_id":"42","service":"aura","subject":"node:talker","rule":"no_routable_replica","severity":"critical","transition":"resolved","created_at":"2026-12-14T00:00:00+00:00"}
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
    body={"version":0,"enabled":False,"services":["aura"],"critical_only":True}
    try:
        for i in range(2):
            at=start+timedelta(minutes=i)
            persist(engine,setup,[],at,[observe("fixture","aura","node","container_abnormal","warning",True,at)])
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
            persist(engine,setup,[],at,[observe("fixture","aura","node","container_abnormal","warning",False,at)])
        with Session(engine) as db:
            assert len(db.scalars(select(InferenceAlertDelivery)).all())==1
        setup.alert_webhooks={"ops":AlertWebhook(endpoint="https://other.test/alerts",signing_secret="a"*40)}
        channels=admin.get("/api/admin/inference/webhook-deliveries").json()["channels"]
        assert channels[0]["version"]==0 and channels[0]["enabled"]
    finally:
        engine.dispose()
