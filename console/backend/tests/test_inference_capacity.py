from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from app.inference_capacity import CapacityView, connection
from tests.test_access import setup, signin, profile, change


def test_monitor_control_must_be_same_project_and_origin():
    monitor=SimpleNamespace(endpoint='https://agent.test/projects/a/v1/monitor/snapshot',profile='cascade_judge_9b')
    control=SimpleNamespace(endpoint='https://agent.test/projects/b/v1/control')
    cfg=SimpleNamespace(inference_monitors={'a':monitor},stage_controls={'a':control})
    with pytest.raises(HTTPException) as exc: connection(cfg,'a')
    assert exc.value.status_code==409
    control.endpoint='https://agent.test/projects/a/v1/control'
    assert connection(cfg,'a')[2]=='a'
    control.endpoint='https://foreign.test/projects/a/v1/control'
    with pytest.raises(HTTPException): connection(cfg,'a')


def test_capacity_admin_only_save_audit_and_cas(setup,monkeypatch):
    admin,member=signin(setup,'owner'),signin(setup,'member')
    assert change(admin,profile(member),'approve').is_success
    result=CapacityView(project='a',profile='cascade_shared',revision=1,rows=[{
        'service':'head','startup':7,'effective':4,'loaded_revision':0,'maximum':1024,'editable':True}])
    remote=AsyncMock(return_value=result)
    monkeypatch.setattr('app.inference_capacity.remote',remote)
    url='/api/admin/inference/capacity/a'
    assert member.get(url).status_code==403
    assert member.post(url,json={'service':'head','value':7,'revision':0}).status_code==403
    assert remote.await_count==0
    assert admin.post(url,json={'service':'head','value':True,'revision':0}).status_code==422
    assert admin.get(url).json()['rows'][0]['effective']==4
    saved=admin.post(url,json={'service':'head','value':7,'revision':0})
    assert saved.is_success,saved.text
    assert saved.json()['rows'][0]['startup']==7 and saved.json()['rows'][0]['effective']==4
    assert remote.await_args.args[2].revision==0
