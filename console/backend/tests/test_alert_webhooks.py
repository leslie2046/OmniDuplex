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
