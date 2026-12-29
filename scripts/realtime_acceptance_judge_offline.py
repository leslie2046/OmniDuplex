"""Deterministic Native judge control checks, without provider/model requests.

Run fixed named tests against repository production gate, runner bridge and
stage-port implementations. Outputs are counts only, never private prompts.
"""
import asyncio
import json
import os
from pathlib import Path
import sys

try:
    from .realtime_acceptance_aggregate import offline_python
except ImportError:
    from realtime_acceptance_aggregate import offline_python

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {
    "J01": ("text_final_rj", (
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_text_immediate_reply",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_text_keep_without_reply",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_idle_semantic_text_yes",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_idle_semantic_text_no",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_text_barge_stops_once_before_new_reply",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_text_consecutive_creates_during_playback",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_text_unknown_or_stale_verdict_cannot_stop_or_discard",
    )),
    "J02": ("speech_final_rj", (
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_yes_cancels_then_submits_one_owned_turn",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_no_restores_the_original_without_starting_llm",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_bound_api_asr_runs_once_and_only_yes_cancels",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_bound_api_asr_no_keeps_old_response_and_transcript_private",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_old_drains_during_judge_new_reply_still_never_cancels",
        "test_semantic_interrupt.HeadMailboxVerdictTest.test_no_response_after_old_finished",
        "test_semantic_interrupt.HeadMailboxVerdictTest.test_positive_after_old_finished_can_answer_without_cancelling",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_early_stop_preserves_input_and_final_judge_path",
    )),
    "J03": ("streaming_partial_ij", (
        "test_semantic_interrupt_early.EarlyInterruptionGateTest.test_keep_wait_and_rewrite",
        "test_semantic_interrupt_early.EarlyInterruptionGateTest.test_debounce_exact_duplicate_and_model_authority",
        "test_semantic_interrupt_early.EarlyInterruptionGateTest.test_overwritten_partial_and_timeout",
        "test_semantic_interrupt_early_port.EarlyPortTest.test_strict_auxiliary_request_no_observation",
        "test_semantic_interrupt_runner.RunnerSemanticInterruptTests.test_early_result_stale_or_retired_never_cancels_reply",
    )),
}
_CHILD = """import importlib.util,io,json,sys,unittest
if any(importlib.util.find_spec(n) is None for n in ('httpx','numpy','pydantic','yaml','regex','websockets')):
 print(json.dumps({'missing_dependencies':True})); raise SystemExit(0)
sys.path.insert(0,'tests')
suite=unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
result=unittest.TextTestRunner(stream=io.StringIO()).run(suite)
print(json.dumps({'tests_run':result.testsRun,'failures':len(result.failures),
 'errors':len(result.errors),'skipped':len(result.skipped),
 'unexpected_successes':len(result.unexpectedSuccesses)}))
"""


async def run_group(cid):
    scope, names = GROUPS[cid]
    result = {"id": cid, "scope": "isolated_native_" + scope,
              "real_judge_model_verified": False, "expected_tests": len(names)}
    if not (ROOT/"plugins"/"omniduplex_native").is_dir() or any(
            not (ROOT/"tests"/(name.split(".")[0]+".py")).is_file() for name in names):
        return dict(result,status="BLOCKED",reason="offline_fixture_sources_missing")
    env = {k: os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT/"plugins"), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", OMNI_OTEL_ENABLED="0")
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(offline_python(), "-B", "-c", _CHILD, *names,
            cwd=ROOT, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(20):
            out,_ = await proc.communicate()
        if proc.returncode != 0 or len(out)>8192:
            raise ValueError("process")
        decoded = json.loads(out.splitlines()[-1])
        if not isinstance(decoded, dict):
            raise ValueError("result")
        if decoded.get("missing_dependencies") is True:
            return dict(result,status="BLOCKED",reason="offline_fixture_dependencies_missing")
        fields = ("tests_run","failures","errors","skipped","unexpected_successes")
        if any(type(decoded.get(k)) is not int or not 0<=decoded[k]<=1000 for k in fields):
            raise ValueError("counts")
        counts = {k:decoded[k] for k in fields}
        failed = counts["failures"] or counts["errors"] or counts["unexpected_successes"]
        incomplete = counts["skipped"] or counts["tests_run"] != len(names)
        status = "FAIL" if failed else "BLOCKED" if incomplete else "PASS"
        return dict(result,**counts,status=status, reason={
            "FAIL":"isolated_fixture_assertions_failed", "BLOCKED":"offline_fixture_coverage_incomplete",
            "PASS":"isolated_fixture_assertions_passed"}[status])
    except (OSError, ValueError, IndexError, TypeError, TimeoutError):
        return dict(result,status="BLOCKED",reason="offline_fixture_process_unavailable")
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def run_judges():
    return [await run_group(cid) for cid in GROUPS]
