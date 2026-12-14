"""Run from console/backend with OD_TEST_DATABASE_URL and Chromium installed."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from threading import Thread
from urllib.request import ProxyHandler, build_opener
from urllib.error import URLError
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from websockets.sync.server import serve

root = Path(__file__).resolve().parents[2]
db = make_url(os.environ['OD_TEST_DATABASE_URL'])
engine = create_engine(db)
schema = 'browser_' + uuid4().hex
servers = []
provider_keys = tempfile.TemporaryDirectory(prefix='omniduplex-browser-keys-')
env = dict(os.environ, OD_PROVIDER_KEY_DIR=provider_keys.name, NO_PROXY="127.0.0.1,localhost", OD_ORIGIN='http://127.0.0.1:5173', OD_ALLOW_LOCAL_HTTP='true',
           OD_OIDC_CLIENT_ID='test', OD_OIDC_CLIENT_SECRET='test-only', OD_AUTO_APPROVE='false',
           OD_OIDC_ISSUER='http://127.0.0.1:8146',
           OD_DATABASE_URL=db.update_query_dict({'options': '-csearch_path='+schema}).render_as_string(hide_password=False))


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


with engine.begin() as conn:
    conn.execute(text('CREATE SCHEMA '+schema))
def echo(ws):
    for payload in ws:
        ws.send(payload)


upstream = serve(echo, '127.0.0.1', 0)
env['OD_CASCADE_UPSTREAM'] = f'ws://127.0.0.1:{upstream.socket.getsockname()[1]}/v1/realtime'
Thread(target=upstream.serve_forever, daemon=True).start()
try:
    for args in (['alembic', 'upgrade', 'head'], ['alembic','check'], ['app.access','--subject','owner']):
        subprocess.run([sys.executable, '-m', *args], check=True, env=env)
    for role, port in [('tests.provider:app',8146),('app.main:create_app',8145)]:
        launch([sys.executable, '-m','uvicorn',role,'--port',str(port),'--no-access-log']+
               (['--factory'] if port==8145 else []), root/'backend')
    subprocess.run(['node','scripts/prepare.mjs'],cwd=root,check=True)
    launch(['node','node_modules/vite/bin/vite.js','--port','5173'],root)
    wait('http://127.0.0.1:8146/keys')
    wait('http://127.0.0.1:8145/openapi.json')
    wait('http://127.0.0.1:5173/')
    subprocess.run(['node','scripts/access.mjs'],cwd=root,check=True)
finally:
    upstream.shutdown()
    for server in servers:
        server.terminate()
        server.wait(timeout=10)
    with engine.begin() as conn:
        conn.execute(text('DROP SCHEMA '+schema+' CASCADE'))
    engine.dispose()
    provider_keys.cleanup()
