"""One-command aggregate's isolated R01 coverage; never a real fault probe."""

import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]

# Execute a fixed repository test only. Report counts, never failure bodies.
# In the normal SDK-only environment use the previously documented offline
# venv if it exists. No dependency installation or provider calls.
_CHILD = """import importlib.util,io,json,unittest
deps=('httpx','uvicorn','starlette','numpy','pydantic','yaml','regex','websockets')
if any(importlib.util.find_spec(n) is None for n in deps):
 print(json.dumps({'missing_dependencies':True})); raise SystemExit(0)
suite=unittest.defaultTestLoader.discover('tests',pattern='test_api_llm_fault_fixture.py')
result=unittest.TextTestRunner(stream=io.StringIO()).run(suite)
print(json.dumps({'tests_run':result.testsRun,'failures':len(result.failures),
 'errors':len(result.errors),'skipped':len(result.skipped),
 'unexpected_successes':len(result.unexpectedSuccesses)}))
"""


def offline_python():
    candidate = Path.home() / ".venvs" / "omniduplex-offline-test" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python")
    return str(candidate) if candidate.is_file() else sys.executable


async def run_r01_offline():
    result={"id":"R01","scope":"isolated_local_http_sse_adapter_stage",
            "real_provider_verified":False}
    # No inheritance of API secrets, proxies or telemetry settings.
    env={k:os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT/"plugins"),PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1",OMNI_OTEL_ENABLED="0")
    proc=None
    try:
        proc=await asyncio.create_subprocess_exec(offline_python(),"-B","-c",_CHILD,
            cwd=ROOT,env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(20):
            out,_=await proc.communicate()
        if proc.returncode != 0 or len(out)>8192:
            return dict(result,status="BLOCKED",reason="offline_fixture_process_unavailable")
        decoded=json.loads(out.splitlines()[-1])
        if not isinstance(decoded,dict):
            return dict(result,status="BLOCKED",reason="offline_fixture_result_invalid")
        if decoded.get("missing_dependencies") is True:
            return dict(result,status="BLOCKED",reason="offline_fixture_dependencies_missing")
        fields=("tests_run","failures","errors","skipped","unexpected_successes")
        if any(type(decoded.get(k)) is not int or not 0<=decoded[k]<=1000 for k in fields):
            return dict(result,status="BLOCKED",reason="offline_fixture_result_invalid")
        counts={k:decoded[k] for k in fields}
        status=("FAIL" if counts["failures"] or counts["errors"] or counts["unexpected_successes"] else
                "BLOCKED" if counts["skipped"] or counts["tests_run"]<3 else "PASS")
        return dict(result,**counts,status=status,
                    reason="isolated_fixture_assertions_passed" if status=="PASS" else
                    "isolated_fixture_assertions_failed" if status=="FAIL" else "offline_fixture_coverage_incomplete")
    except (OSError,ValueError,IndexError,TypeError,TimeoutError):
        return dict(result,status="BLOCKED",reason="offline_fixture_process_unavailable")
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
