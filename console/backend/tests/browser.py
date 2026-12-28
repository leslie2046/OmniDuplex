"""Run from console/backend with OD_TEST_DATABASE_URL and Chromium installed."""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from threading import Thread
from urllib.request import ProxyHandler, build_opener
from urllib.error import URLError
from uuid import uuid4

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.access import now
from app.models import ApiKey, Application, ProviderAsrSample, RealtimeMcpCall, RealtimeResponse, RealtimeSession, User
from app.playground_modes import NATIVE_CAPABLE, NATIVE_ID
from app.session_defaults import TEXT_POLICY

root = Path(__file__).resolve().parents[2]
history_only = sys.argv[1:] == ["--platform-history"]
db = make_url(os.environ['OD_TEST_DATABASE_URL'])
engine = create_engine(db)
schema = 'browser_' + uuid4().hex
servers = []
provider_keys = tempfile.TemporaryDirectory(prefix='omniduplex-browser-keys-')
env = dict(os.environ, OD_PROVIDER_KEY_DIR=provider_keys.name, NO_PROXY="127.0.0.1,localhost", OD_ORIGIN='http://127.0.0.1:5173', OD_ALLOW_LOCAL_HTTP='true',
           OD_OIDC_CLIENT_ID='test', OD_OIDC_CLIENT_SECRET='test-only', OD_AUTO_APPROVE='false',
           OD_OIDC_ISSUER='http://127.0.0.1:8146',
           OD_DATABASE_URL=db.update_query_dict({'options': '-csearch_path='+schema}).render_as_string(hide_password=False))
if history_only:
    # This scenario talks only to loopback and must not initialize ambient proxies.
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env.pop(name, None)
        env.pop(name.lower(), None)


def launch(args, directory):
    servers.append(subprocess.Popen(args, cwd=directory, env=env))


def wait(url):
    for _ in range(100):
        if any(server.poll() is not None for server in servers):
            raise RuntimeError('Failed to launch test servers')
        try:
            with build_opener(ProxyHandler({})).open(url, timeout=2):
                return
        except (URLError, TimeoutError):
            time.sleep(.25)
    raise TimeoutError(url)


def seed_platform_history():
    scoped = create_engine(env["OD_DATABASE_URL"])
    stamp = now()
    try:
        with Session(scoped) as session, session.begin():
            issuer = env["OD_OIDC_ISSUER"]
            admin = session.scalar(select(User).where(User.issuer == issuer, User.subject == "owner"))
            member = User(issuer=issuer, subject="member", name="Member", role="user", status="active")
            foreign = User(issuer="https://foreign.invalid", subject="foreign-fixture", name="Foreign",
                           role="user", status="active")
            session.add_all([member, foreign])
            session.flush()
            for i, owner, name in [(1, admin, "团队测试应用"), (2, member, "成员测试应用"),
                                    (3, foreign, "域外测试应用")]:
                app_id, session_id, ref = f"app_platform_{i}", f"ses_platform_{i}", f"{i:064x}"
                session.add(Application(id=app_id, owner_id=owner.id, name=name, description="",
                                        model="cascade"))
                session.flush()
                key = None
                if i == 1:
                    key = ApiKey(id="fixture_key", app_id=app_id, name="私有密钥标签",
                                 prefix="fixture_prefix", digest="f"*64)
                    session.add(key)
                session.add(RealtimeSession(id=session_id, user_id=owner.id, app_id=app_id, app_version=1,
                                            source="sdk" if key else "browser", key_id=key.id if key else None,
                                            started_at=stamp, ready_at=stamp, ended_at=stamp + timedelta(seconds=1),
                                            model="cascade", trace_enabled=True, mcp_trace_enabled=True))
                session.flush()
                session.add_all([
                    RealtimeResponse(id=ref, session_id=session_id, origin="asr", started_at=stamp,
                                     ended_at=stamp, status="completed", ttft_ms=180, ttfa_ms=310),
                    ProviderAsrSample(id=ref, session_id=session_id, observed_at=stamp,
                                      status="succeeded", total_ms=67),
                    RealtimeMcpCall(id=f"{i:032x}", session_id=session_id, response_ref=ref, tool_name="fixture__lookup",
                                    server_id="fixture_server", tool_id="fixture_tool", started_at=stamp,
                                    ended_at=stamp, status="completed", total_ms=32),
                ])
    finally:
        scoped.dispose()


with engine.begin() as conn:
    conn.execute(text('CREATE SCHEMA '+schema))
def realtime_fixture(ws):
    input_id = None
    for payload in ws:
        event = json.loads(payload)
        if event['type'] == 'session.update':
            session = event['session']
            if NATIVE_ID in session.get('metadata', {}):
                session[NATIVE_CAPABLE] = True
            if policy := session.get('extra_body', {}).get(TEXT_POLICY):
                session['text_overlap_policy'] = policy
            ws.send(json.dumps({'type': 'session.updated', 'session': session}))
        elif event['type'] == 'conversation.item.create':
            input_id = event['item']['id']
        elif event['type'] == 'response.create':
            response = {'id': 'browser-fixture-response', 'metadata': {'duplex_event': {'input_item_id': input_id}}}
            ws.send(json.dumps({'type': 'response.created', 'response': response}))
            for delta in ('**浏览器', '联调通过**'):
                ws.send(json.dumps({'type': 'response.output_text.delta', 'response_id': response['id'], 'delta': delta}))
            ws.send(json.dumps({'type': 'response.done', 'response': {**response, 'status': 'completed'}}))


upstream = serve(realtime_fixture, '127.0.0.1', 0)
env['OD_CASCADE_UPSTREAM'] = f'ws://127.0.0.1:{upstream.socket.getsockname()[1]}/v1/realtime'
Thread(target=upstream.serve_forever, daemon=True).start()
try:
    for args in (['alembic', 'upgrade', 'head'], ['alembic','check'], ['app.access','--subject','owner']):
        subprocess.run([sys.executable, '-m', *args], check=True, env=env)
    if history_only:
        seed_platform_history()
    for role, port in [('tests.provider:app',8146),('app.main:create_app',8145)]:
        launch([sys.executable, '-m','uvicorn',role,'--port',str(port),'--no-access-log']+
               (['--factory'] if port==8145 else []), root/'backend')
    subprocess.run(['node','scripts/prepare.mjs'],cwd=root,check=True)
    launch(['node','node_modules/vite/bin/vite.js','--port','5173'],root)
    wait('http://127.0.0.1:8146/keys')
    wait('http://127.0.0.1:8145/openapi.json')
    wait('http://127.0.0.1:5173/')
    subprocess.run(['node','scripts/platform-history.mjs' if history_only else 'scripts/access.mjs'],cwd=root,check=True)
finally:
    upstream.shutdown()
    for server in servers:
        server.terminate()
        server.wait(timeout=10)
    with engine.begin() as conn:
        conn.execute(text('DROP SCHEMA '+schema+' CASCADE'))
    engine.dispose()
    provider_keys.cleanup()
