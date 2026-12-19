"""Run sequential or mixed-session checks via the deployed Console Gateway."""
import argparse
import asyncio
import base64
import getpass
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import wave

STAGES = ("ASR", "Judge", "LLM", "Talker", "Code2Wav")
SERVICES = ("head", "asr", "judge", "llm", "llm-api", "talker", "code2wav")
MAX_AUDIO = 4_000_000


def observe(event, rows):
    for obj in ((event.get("response") or {}).get("metadata"), event.get("metadata"), event):
        omni = (obj or {}).get("vllm_omni") or {}
        trace = omni.get("omniduplex_request_trace") or {}
        for snapshot in (omni.get("stage_metrics"), trace.get("stages")):
            for sid, row in (snapshot or {}).items():
                if sid in map(str, range(5)) and isinstance(row, dict):
                    rows.setdefault(sid, {}).update({
                        k: v for k, v in row.items()
                        if isinstance(v, (int, float)) and k.startswith(("omni_", "stage_gen_"))
                    })


async def tool_turn(send, receive, barrier, proof, failure, rows):
    """Only execute a local no-argument probe. Never dispatch external functions."""
    await send("conversation.item.create", item={
        "id": "item_" + secrets.token_hex(12), "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": "调用 isolation_probe 获取校验码，只回复工具返回的校验码。"}]})
    rounds = []
    response_ids = []
    async with asyncio.timeout(140):
        for index in range(2):
            rows.clear()
            await send("response.create")
            calls, text = set(), []
            current = None
            while True:
                event = await receive()
                kind = event.get("type", "")
                response = event.get("response") or {}
                rid = event.get("response_id") or response.get("id")
                if kind == "error":
                    return failure("gateway_error", event)
                if kind == "response.created":
                    if not rid or rid in response_ids or current:
                        return failure("ambiguous_response", event)
                    current = rid
                    response_ids.append(rid)
                elif kind.startswith("response.") and rid and rid != current:
                    return failure("foreign_response", event)
                if kind in ("response.audio.delta", "response.output_audio.delta"):
                    return failure("unexpected_audio", {"response_id": rid})
                if kind in ("response.text.delta", "response.output_text.delta"):
                    text.append(event.get("delta", ""))
                item = event.get("item") or {}
                if kind == "response.function_call_arguments.done" or (
                        kind == "response.output_item.done" and item.get("type") == "function_call"):
                    name = event.get("name") or item.get("name")
                    cid = event.get("call_id") or item.get("call_id")
                    if name and name != "isolation_probe":
                        return failure("unexpected_tool", {"name": name})
                    if cid and name:
                        calls.add(cid)
                if kind == "response.done":
                    if not current or rid != current or response.get("status") != "completed":
                        return failure("incomplete_response", event)
                    for output in response.get("output") or []:
                        if output.get("type") == "function_call":
                            if output.get("name") != "isolation_probe" or not output.get("call_id"):
                                return failure("unexpected_tool", output)
                            calls.add(output["call_id"])
                    break
            rounds.append(dict(rows))
            if index == 0:
                if len(calls) != 1:
                    return failure("expected_one_call", {"count": len(calls)})
                # Both sessions must have a pending call before either gets a result.
                await barrier.wait()
                await send("conversation.item.create", item={
                    "type": "function_call_output", "call_id": calls.pop(),
                    "output": json.dumps({"code": proof})})
            elif calls or "".join(text).strip() != proof:
                return failure("wrong_continuation", {"text": "".join(text), "calls": len(calls)})
    return {"status": "completed", "rounds": rounds, "response_ids": response_ids,
            "proof_matched": True}


async def observe_tail(receive):
    # A short observation window is diagnostic only. The Gateway owns filtering.
    try:
        async with asyncio.timeout(.5):
            while True:
                event = await receive()
                if event.get("type") in ("response.audio.delta", "response.output_audio.delta",
                                         "response.function_call_arguments.done", "error"):
                    return {"type": event["type"], "response_id": event.get("response_id")}
    except TimeoutError:
        return None


async def turn(data, barrier=None, cancel=False):
    clock = {}
    def mark(name):
        clock.setdefault(name, time.monotonic_ns())

    def timing():
        origin = clock.get("final_transcript")
        result = dict(clock)
        for key, metric in (("first_text", "ttft_ms"), ("first_audio", "ttfa_ms")):
            if origin is not None and key in clock and clock[key] >= origin:
                result[metric] = round((clock[key] - origin) / 1e6, 3)
        return result

    from websockets.asyncio.client import connect
    model = "cascade"
    phase, sent, received = "connect", [], []
    rows, audio, rate, transcript = {}, bytearray(), None, []

    def failure(status, detail):
        return {"status": status, "client": timing(), "phase": phase, "error": detail,
                "sent_events": sent, "received_events": received, "rows": rows,
                "transcript": "".join(transcript), "hz": rate,
                "partial_audio": base64.b64encode(audio).decode() if audio else ""}

    try:
        async with connect("ws://127.0.0.1:8145/v1/realtime?model=" + model,
                           additional_headers={"Authorization": "Bearer " + data["key"]},
                           proxy=None, max_size=16 << 20, close_timeout=3) as ws:
            async def send(kind, **fields):
                sent.append(kind)
                await ws.send(json.dumps({"type": kind, **fields}))
            received_at = None

            async def receive():
                nonlocal received_at
                raw = await ws.recv()
                received_at = time.monotonic_ns()
                event = json.loads(raw)
                received.append(event.get("type", "<missing>"))
                observe(event, rows)
                return event

            phase = "session.update"
            session = {
                "model": model, "modalities": ["text", "audio"], "input_audio_format": "pcm16",
                "output_audio_format": "pcm16", "sample_rate_hz": 16000,
                "turn_detection": None, "extra_body": {"auto_response": False}}
            if data.get("proof"):
                session.update(modalities=["text"], tools=[{
                    "name": "isolation_probe", "type": "function",
                    "description": "读取当前会话的校验码，必须调用一次。",
                    "parameters": {"type": "object", "properties": {}}}])
            elif data.get("p3"):
                local = data["source"] == "local"
                session["extra_body"]["tts_speaker"] = "Vivian" if local else "Ryan"
                session["instructions"] = ("用中文介绍本地景点，分三点回答。" if local else
                                           "用中文介绍景点，分四点回答。")
                session["overlap_policy"] = data["policy"]
            await send("session.update", session=session)
            async with asyncio.timeout(25):
                while True:
                    event = await receive()
                    if event.get("type") == "error":
                        return failure("gateway_error", event)
                    if event.get("type") in ("session.created", "session.updated"):
                        break
            if barrier is not None:
                phase = "pair_ready"
                async with asyncio.timeout(30):
                    await barrier.wait()
            if data.get("proof"):
                phase = "tool_continuation"
                return await tool_turn(send, receive, barrier, data["proof"], failure, rows)
            if data["pcm"]:
                phase = "input_audio"
                pcm = base64.b64decode(data["pcm"])
                for offset in range(0, len(pcm), 3200):
                    await send("input_audio_buffer.append",
                               audio=base64.b64encode(pcm[offset:offset+3200]).decode())
                    await asyncio.sleep(.1)
                await send("input_audio_buffer.commit")
            else:
                phase = "question_prompt"
                await send("conversation.item.create", item={
                    "id": "item_" + secrets.token_hex(12), "type": "message", "role": "user",
                    "content": [{"type": "input_text", "text":
                                 "请原样朗读以下问题，无需回答，也不要添加其他内容。北京有哪些著名的旅游景点？请简短回答。"}]})
            phase = "response.create"
            mark("create")
            await send("response.create")
            phase = "response"
            async with asyncio.timeout(120):
                while True:
                    event = await receive()
                    kind = event.get("type")
                    if kind == "error":
                        return failure("gateway_error", event)
                    if kind == "conversation.item.input_audio_transcription.completed":
                        clock.setdefault("final_transcript", received_at)
                    if kind in ("response.text.delta", "response.output_text.delta",
                                "response.audio_transcript.delta", "response.output_audio_transcript.delta") and event.get("delta"):
                        clock.setdefault("first_text", received_at)
                    if kind == "response.output_audio_transcript.delta":
                        transcript.append(event.get("delta", ""))
                    if kind == "response.listen":
                        result = failure("listening", event)
                        result["judge_decision"] = event
                        return result
                    if kind in ("response.audio.delta", "response.output_audio.delta"):
                        hz = event.get("sample_rate_hz") or 24000
                        if rate and hz != rate:
                            return failure("protocol_error", {"message": "音频采样率改变", "observed_hz": hz})
                        rate = hz
                        audio.extend(base64.b64decode(
                            event.get("delta") or event.get("audio") or "", validate=True))
                        if audio and (event.get("delta") or event.get("audio")):
                            clock.setdefault("first_audio", received_at)
                            clock["last_audio"] = received_at
                            if cancel and "cancel" not in clock:
                                mark("cancel")
                                await send("response.cancel")
                        if len(audio) > MAX_AUDIO:
                            return failure("protocol_error", {"message": "回复过长"})
                    if kind == "response.done":
                        clock.setdefault("done", received_at)
                        if data.get("p3"):
                            late = await observe_tail(receive)
                            if late:
                                return failure("late_output", late)
                        if cancel and "cancel" in clock and event.get("response", {}).get("status") in ("cancelled", "canceled"):
                            return {"status": "cancelled", "client": timing(), "rows": rows,
                                    "hz": rate, "partial_audio": base64.b64encode(audio).decode(),
                                    "sent_events": sent, "received_events": received}
                        if event.get("response", {}).get("status") != "completed" or not audio or len(audio) % 2:
                            return failure("incomplete_response", {
                                "message": "回复未完成或没有有效 PCM",
                                "response": event.get("response")})
                        return {"status": "completed", "client": timing(), "rows": rows, "hz": rate,
                                "transcript": "".join(transcript),
                                "audio": base64.b64encode(audio).decode(),
                                "sent_events": sent, "received_events": received}
    except TimeoutError:
        return failure("timeout", {"message": "WebSocket 阶段超时"})
    except Exception as exc:
        if type(exc).__name__.startswith("ConnectionClosed"):
            return failure("websocket_closed", {
                "close_code": getattr(exc, "code", None),
                "close_reason": getattr(exc, "reason", "") or ""})
        return failure("client_exception", {"type": type(exc).__name__, "message": str(exc)})


async def single_slot(keys):
    """Exercise admission and release with an idle, one-slot shared Head."""
    from websockets.asyncio.client import connect

    def open_socket(name):
        return connect("ws://127.0.0.1:8145/v1/realtime?model=cascade",
                       additional_headers={"Authorization": "Bearer " + keys[name]},
                       proxy=None, close_timeout=3, open_timeout=5)

    evidence = []
    readmitted = []
    # The second holder proves local released its slot; the final connection
    # proves API released its slot too. An idle connection never generates.
    async with asyncio.timeout(65):
        for holder, challenger in (("local", "api"), ("api", "local"), ("local", None)):
            async with open_socket(holder) as ws:
                await ws.send(json.dumps({"type": "session.update", "session": {
                    "model": "cascade", "modalities": ["text"], "turn_detection": None}}))
                while True:
                    event = json.loads(await ws.recv())
                    if event.get("type") == "error":
                        return {"status": "holder_failed", "holder": holder, "error": event,
                                "checks": evidence, "readmitted": readmitted}
                    if event.get("type") in ("session.created", "session.updated"):
                        break
                if evidence:
                    readmitted.append(holder)
                if challenger is None:
                    break
                async with open_socket(challenger) as other:
                    rejected = json.loads(await other.recv())
                    if (rejected.get("type") != "error" or
                            (rejected.get("error") or {}).get("code") != "capacity_exhausted"):
                        return {"status": "unexpected_admission", "holder": holder,
                                "event_type": rejected.get("type")}
                    await other.wait_closed()
                    if other.close_code != 1013:
                        return {"status": "unexpected_close", "code": other.close_code}
                    evidence.append({"held": holder, "rejected": challenger, "code": other.close_code})
            # Gateway closes the upstream before releasing the database lease.
            await asyncio.sleep(1.5)
    return {"status": "passed", "checks": evidence, "readmitted": readmitted}


async def dispatch(data):
    if "single_slot" in data:
        return await single_slot(data["single_slot"])
    if "pair" not in data:
        return await turn(data)
    barrier = asyncio.Barrier(2)

    async def member(name):
        result = await turn(data["pair"][name], barrier, data["cancel"] == name)
        if result.get("status") not in ("completed", "cancelled"):
            await barrier.abort()
        return result

    names = ("local", "api")
    results = await asyncio.gather(*(member(name) for name in names))
    return dict(zip(names, results))


def run(*args, stdin=None):
    result = subprocess.run(args, input=stdin, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=210, check=False)
    if result.returncode:
        return {"status": "child_process_error",
                "error": {"returncode": result.returncode,
                          "stderr": result.stderr[-12000:], "stdout": result.stdout[-4000:]}}
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"status": "invalid_child_response",
                "error": {"stdout": result.stdout[-4000:], "stderr": result.stderr[-12000:]}}


def request(key, pcm=b""):
    payload = json.dumps(dict(key=key, pcm=base64.b64encode(pcm).decode()))
    return run("docker", "exec", "-i", "omniduplex-console-api-1", "python",
               "-c", Path(__file__).read_text(), "--inside", stdin=payload)

def snapshot():
    prefix = os.getenv("OMNI_PROJECT", "omniduplex-stages") + "-"
    names = [prefix + s + "-1" for s in SERVICES]
    identity = run("docker", "inspect", "--format",
                   "{{.Id}} {{.State.StartedAt}} {{.State.Pid}} {{.RestartCount}}", *names)
    ready = json.loads(run("docker", "exec", names[0], "python", "-c",
        'import urllib.request,os; print(urllib.request.urlopen("http://127.0.0.1:"'
        '+os.environ["OMNI_PORT"]+"/internal/omniduplex/stage-readiness",timeout=5).read().decode())'))
    worker = json.loads(run("docker", "exec", names[4], "python", "-m",
                            "omniduplex_native.api_worker", "--status"))
    gpu = run("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits")
    pids = {x.strip() for x in gpu.splitlines() if x.strip().isdigit()}
    models = {}
    for service, name in zip(SERVICES, names):
        if service not in ("head", "llm-api"):
            models[service] = sorted(pids.intersection(run("docker", "top", name, "-eo", "pid").split()))
    return dict(identity=identity.splitlines(), models=models, stages=ready["stages"],
                warmup=ready["warmup_pending"], accepted=worker["accepted"], active=worker["active"])


def check_snapshot(s):
    return (not s["warmup"] and s["active"] == 0 and len(s["stages"]) == 5
            and all(row["stage_id"] == i and row["mode"] == "coordinator"
                    and row["attached"] == row["routable"] == 1 for i, row in enumerate(s["stages"])))


def assess(before, after, rows, api, expected_delta=None):
    errors = []
    if not check_snapshot(after):
        errors.append("副本数量、预热或 Worker 空闲状态异常")
    if before["identity"] != after["identity"] or before["models"] != after["models"]:
        errors.append("容器或 GPU PID 发生变化")
    if not all(after["models"].values()):
        errors.append("部分 Stage 未匹配到 GPU PID")
    delta = after["accepted"] - before["accepted"]
    expected_delta = int(api) if expected_delta is None else expected_delta
    if delta != expected_delta:
        errors.append(f"API accepted 增量 {delta}，预期 {expected_delta}")
    for i, name in enumerate(STAGES):
        row = rows.get(str(i), {})
        if not any(type(row.get(k)) in (float, int) and row[k] >= 0 for k in (
                "omni_observed_first_ms", "omni_observed_last_ms", "omni_observed_finish_ms",
                "omni_observed_raw_terminal_ms", "omni_codec_first_ms", "stage_gen_time_ms")):
            errors.append(name + " 缺少执行指标")
    if rows.get("0", {}).get("omni_api_asr_completed"):
        errors.append("使用了远程 ASR")
    if bool(rows.get("2", {}).get("omni_api_request_completed")) != api:
        errors.append("API 完成标记缺失或路由不匹配")
    return errors


def question(path, key):
    if path:
        with wave.open(str(path), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, 16000):
                raise RuntimeError("请使用单声道 16 kHz PCM16 WAV")
            return w.readframes(16000 * 31)
    print("用本地应用合成一次测试问题，生成过程不计入三轮测试。", flush=True)
    sample = request(key)
    if sample.get("status") != "completed":
        raise SmokeFailure("本地应用合成测试问题失败", sample)
    raw, hz = base64.b64decode(sample["audio"]), sample["hz"]
    if hz not in (16000, 22050, 24000, 32000, 44100, 48000):
        raise SmokeFailure("无法识别合成采样率，请指定 WAV",
                           {"status": "invalid_audio_format", "hz": hz,
                            "transcript": sample.get("transcript", ""),
                            "received_events": sample.get("received_events", [])})
    return b"".join(raw[j:j+2] for j in
                    (2*(i*hz//16000) for i in range(len(raw)*8000//hz)))


class SmokeFailure(RuntimeError):
    def __init__(self, message, detail):
        super().__init__(message)
        self.detail = detail


def write_report(directory, report):
    temp = directory / "report.json.tmp"
    temp.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    temp.replace(directory / "report.json")


def redact(value, hidden):
    text = json.dumps(value, ensure_ascii=False)
    for secret in hidden:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return json.loads(text)


def save_partial_audio(directory, detail, filename="question_partial.wav"):
    encoded, hz = detail.get("partial_audio") or detail.get("audio"), detail.get("hz")
    if not encoded or not hz:
        return None
    raw = base64.b64decode(encoded)
    if not raw or len(raw) % 2:
        return None
    with wave.open(str(directory / filename), "wb") as w:
        w.setparams((1, 2, hz, 0, "NONE", ""))
        w.writeframes(raw)
    return filename


def pair_issues(results, cancel, before, after):
    # A cancelled API generation need not publish completion metrics.
    # Check its admission via the pair-wide worker counter instead.
    survivor = "local" if cancel == "api" else "api"
    peer, target = results[survivor], results[cancel]
    errors = assess(before, after, peer.get("rows", {}), survivor == "api", expected_delta=1)
    if target.get("status") != "cancelled" or peer.get("status") != "completed":
        errors.append("取消未确认或另一会话未完成")
    if cancel == "local" and target.get("rows", {}).get("2", {}).get("omni_api_request_completed"):
        errors.append("本地会话出现 API 完成标记")
    a, b = target.get("client", {}), peer.get("client", {})
    when = a.get("cancel")
    if not (when and a.get("first_audio", 0) and a["first_audio"] <= when < a.get("done", 0)
            and 0 < b.get("create", 0) < when < b.get("last_audio", 0)):
        errors.append("未观察到取消时另一请求在途且随后仍有音频")
    return errors


def tool_issues(results, before, after):
    issues = []
    if (not check_snapshot(after) or before["identity"] != after["identity"]
            or before["models"] != after["models"] or not all(after["models"].values())):
        issues.append("共享副本、预热或 Worker 状态异常")
    if after["accepted"] - before["accepted"] != 2:
        issues.append("工具初轮和续轮应合计两次 API 请求")
    for name in ("local", "api"):
        result = results[name]
        rounds = result.get("rounds", [])
        if (result.get("status") != "completed" or not result.get("proof_matched")
                or len(rounds) != 2):
            issues.append(name + " 工具结果未通过会话校验")
        elif any(not r.get("2") or bool(r["2"].get("omni_api_request_completed")) != (name == "api")
                 for r in rounds):
            issues.append(name + " 工具续轮路由证据缺失或不匹配")
    return issues


def run_pairs(directory, report, hidden, pcm, before, *, p3=False):
    for cancel in (("tools", "local", "api") if p3 else ("local", "api")):
        phase = "tools" if cancel == "tools" else "cancel_" + cancel
        print(phase, "并发检查本地与 API 会话…", flush=True)
        report["phase"] = phase
        write_report(directory, report)
        try:
            pair = {name: dict(source=name, key=key, pcm=base64.b64encode(pcm).decode())
                    for name, key in zip(("local", "api"), hidden)}
            if cancel == "tools":
                for data in pair.values():
                    data.update(pcm="", proof=secrets.token_hex(8))
            elif p3:
                for name, data in pair.items():
                    data.update(p3=True, policy="listen_only" if name == cancel else "barge_in_on_speech")
            results = run("docker", "exec", "-i", "omniduplex-console-api-1", "python",
                          "-c", Path(__file__).read_text(), "--inside",
                          stdin=json.dumps(dict(pair=pair, cancel=cancel)))
            report[phase] = detail = {}
            if not all(name in results for name in pair):
                detail["error"] = redact(results, hidden)
                raise RuntimeError("missing pair")
            for name in pair:
                result = results[name]
                detail[name] = redact({k: v for k, v in result.items()
                                       if k not in ("audio", "partial_audio")}, hidden)
                filename = save_partial_audio(directory, result, phase + "_" + name + ".wav")
                if filename:
                    report["artifacts"].append(filename)
            after = snapshot()
            detail["snapshot"] = after
            detail["issues"] = (tool_issues(results, before, after) if cancel == "tools"
                                else pair_issues(results, cancel, before, after))
            before = after
        except Exception as exc:
            report.setdefault(phase, {})["issues"] = [type(exc).__name__]
        if report[phase]["issues"]:
            report["status"] = "check"
            write_report(directory, report)
            print("CHECK", report[phase]["issues"], directory / "report.json")
            return 1
        write_report(directory, report)
    report.update(status="passed", phase="complete")
    write_report(directory, report)
    print("PASS 双向取消与对端音频检查通过")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", nargs="?", type=Path, help="可选，16 kHz 单声道 PCM16")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--isolation", action="store_true", help="双路并发并交换取消方，需两路容量，可能产生两次 API 费用")
    mode.add_argument("--p3", action="store_true", help="增加纯文本工具续推、音色与迟到音频检查，预计四次 API 调用")
    mode.add_argument("--single-slot", action="store_true", help="只验证单槽位双向拒绝和释放，不发送推理请求")
    args = parser.parse_args()
    if args.single_slot and args.wav:
        parser.error("--single-slot 不使用 WAV")
    if not sys.stdin.isatty():
        raise RuntimeError("请在交互终端输入应用 Key")
    local = getpass.getpass("本地应用 Key: ").strip()
    remote = getpass.getpass("API 应用 Key: ").strip()
    if local == remote or not all(k.startswith("od_sk_") for k in (local, remote)):
        raise RuntimeError("需要两个不同的应用 Key")

    directory = Path(tempfile.mkdtemp(prefix="od-shared-"))
    if args.single_slot:
        result = run("docker", "exec", "-i", "omniduplex-console-api-1", "python",
                     "-c", Path(__file__).read_text(), "--inside",
                     stdin=json.dumps({"single_slot": {"local": local, "api": remote}}))
        write_report(directory, redact(result, (local, remote)))
        print("单槽位检查", result.get("status"), directory / "report.json")
        return 0 if result.get("status") == "passed" else 1
    print("测试报告和诊断材料保存在", directory, flush=True)
    report = {"status": "running", "phase": "question_generation", "artifacts": []}
    write_report(directory, report)
    hidden = (local, remote)
    try:
        pcm = question(args.wav, local)
    except SmokeFailure as exc:
        detail = redact(exc.detail, hidden)
        partial = save_partial_audio(directory, detail)
        report.update(status="failed", phase="question_generation", error=str(exc),
                      detail={k: v for k, v in detail.items() if k not in ("audio", "partial_audio")})
        if partial:
            report["artifacts"].append(partial)
        write_report(directory, report)
        print("测试问题生成失败；原始 Gateway/WS 诊断已保存:", directory / "report.json")
        print(json.dumps(report["detail"], ensure_ascii=False, indent=2))
        return 1
    except Exception as exc:
        report.update(status="failed", phase="question_generation",
                      error={"type": type(exc).__name__, "message": str(exc)})
        write_report(directory, report)
        print("测试问题生成失败；诊断已保存:", directory / "report.json")
        return 1

    if not 0 < len(pcm) <= 30*32000:
        report.update(status="failed", phase="question_validation", error="测试问题为空或超过 30 秒")
        write_report(directory, report)
        print(report["error"], "诊断:", directory / "report.json")
        return 1
    with wave.open(str(directory / "question.wav"), "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(pcm)
    report["artifacts"].append("question.wav")
    report["input"] = {"file": "question.wav", "sample_rate_hz": 16000,
                       "channels": 1, "sample_width_bytes": 2,
                       "frames": len(pcm)//2, "duration_s": round(len(pcm)/32000, 3)}
    report["phase"] = "baseline_snapshot"
    write_report(directory, report)
    try:
        before = snapshot()
    except Exception as exc:
        report.update(status="failed", phase="baseline_snapshot",
                      error={"type": type(exc).__name__, "message": str(exc)})
        write_report(directory, report)
        print("无法读取共享 Stage 基线；诊断:", directory / "report.json")
        return 1
    if not check_snapshot(before):
        report.update(status="failed", phase="baseline_validation",
                      error="请等预热完成且 Worker 空闲后再测", baseline=before)
        write_report(directory, report)
        print(report["error"], "诊断:", directory / "report.json")
        return 1
    report.update(status="running", baseline=before)
    write_report(directory, report)
    print("GPU PID", before["models"])
    if args.isolation or args.p3:
        return run_pairs(directory, report, hidden, pcm, before, p3=args.p3)
    passed = True
    for name, api in (("local_1", False), ("api_1", True), ("local_2", False)):
        print(name, "发送相同语音…", flush=True)
        report["phase"] = name
        write_report(directory, report)
        result = request(remote if api else local, pcm)
        safe = redact({k: v for k, v in result.items() if k not in ("audio", "partial_audio")}, hidden)
        if result.get("status") != "completed":
            partial = save_partial_audio(directory, result, name + "_partial.wav")
            report[name] = safe
            if partial:
                report["artifacts"].append(partial)
            report.update(status="failed", phase=name)
            write_report(directory, report)
            print(name, "失败；诊断已保存:", directory / "report.json")
            print(json.dumps(safe, ensure_ascii=False, indent=2))
            return 1
        reply_name = name + ".wav"
        with wave.open(str(directory / reply_name), "wb") as w:
            w.setparams((1, 2, result["hz"], 0, "NONE", ""))
            w.writeframes(base64.b64decode(result["audio"]))
        report["artifacts"].append(reply_name)
        after = snapshot()
        errors = assess(before, after, result["rows"], api)
        delta = after["accepted"] - before["accepted"]
        report[name] = dict(safe, snapshot=after, delta=delta, issues=errors)
        write_report(directory, report)
        print(name, "CHECK" if errors else "PASS", "API accepted 增量", delta,
              "Stage", sorted(result["rows"]), *errors, flush=True)
        passed &= not errors
        before = after
    report.update(status="passed" if passed else "check", phase="complete")
    write_report(directory, report)
    print("PASS 三轮共享证据齐全" if passed else "CHECK 未通过完整验收，查看 report.json")
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--inside"]:
            try:
                result = asyncio.run(dispatch(json.load(sys.stdin)))
            except Exception as exc:
                result = {"status": "client_exception",
                          "error": {"type": type(exc).__name__, "message": str(exc)}}
            print(json.dumps(result, ensure_ascii=False))
        else:
            sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, wave.Error) as exc:
        sys.exit(str(exc) if isinstance(exc, RuntimeError) else
                 f"{type(exc).__name__}，请检查 WAV、容器和 Gateway 日志")
    except Exception as exc:
        sys.exit(type(exc).__name__ + "，请核对应用 Key、Pipeline 和服务日志")
