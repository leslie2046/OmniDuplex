"""Run one local/API/local voice sequence via the deployed Console Gateway."""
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


async def turn(data):
    from websockets.asyncio.client import connect
    model = data["model"]
    async with connect("ws://127.0.0.1:8145/v1/realtime?model=" + model,
                       additional_headers={"Authorization": "Bearer " + data["key"]},
                       proxy=None, max_size=16 << 20, close_timeout=3) as ws:
        async def send(kind, **fields):
            await ws.send(json.dumps({"type": kind, **fields}))

        async def receive():
            event = json.loads(await ws.recv())
            if event["type"] == "error":
                raise RuntimeError("Gateway 返回 error，请检查 Head 和 Console 日志")
            return event

        await send("session.update", session={
            "model": model, "modalities": ["text", "audio"], "input_audio_format": "pcm16",
            "output_audio_format": "pcm16", "sample_rate_hz": 16000,
            "turn_detection": None, "extra_body": {"auto_response": False}})
        async with asyncio.timeout(25):
            while (await receive())["type"] not in ("session.created", "session.updated"):
                pass
        if data["pcm"]:
            pcm = base64.b64decode(data["pcm"])
            for start in range(0, len(pcm), 3200):
                await send("input_audio_buffer.append",
                           audio=base64.b64encode(pcm[start:start+3200]).decode())
                await asyncio.sleep(.1)
            await send("input_audio_buffer.commit")
        else:
            await send("conversation.item.create", item={
                "id": "item_" + secrets.token_hex(12), "type": "message", "role": "user",
                "content": [{"type": "input_text", "text":
                             "请原样朗读以下问题，无需回答，也不要添加其他内容。北京有哪些著名的旅游景点？请简短回答。"}]})
        await send("response.create")
        rows, audio, rate, transcript = {}, bytearray(), None, []
        async with asyncio.timeout(120):
            while True:
                e = await receive()
                observe(e, rows)
                kind = e["type"]
                if kind == "response.output_audio_transcript.delta":
                    transcript.append(e.get("delta", ""))
                if kind == "response.listen":
                    return {"status": "listening", "rows": rows,
                            "transcript": "".join(transcript),
                            "judge_decision": e}
                if kind in ("response.audio.delta", "response.output_audio.delta"):
                    hz = e.get("sample_rate_hz") or 24000
                    if rate and hz != rate:
                        raise RuntimeError("音频采样率改变")
                    rate = hz
                    audio.extend(base64.b64decode(e.get("delta") or e.get("audio") or "", validate=True))
                    if len(audio) > MAX_AUDIO:
                        raise RuntimeError("回复过长")
                if kind == "response.done":
                    if e["response"].get("status") != "completed" or not audio or len(audio) % 2:
                        raise RuntimeError("回复未完成或没有有效 PCM")
                    return {"status": "completed", "rows": rows, "hz": rate,
                            "transcript": "".join(transcript),
                            "audio": base64.b64encode(audio).decode()}

def run(*args, stdin=None):
    return subprocess.run(args, input=stdin, text=True, stdout=subprocess.PIPE,
                          timeout=210, check=True).stdout.strip()


def request(model, key, pcm=b""):
    # Only the program goes in argv. Credentials and audio travel on stdin.
    payload = json.dumps(dict(model=model, key=key, pcm=base64.b64encode(pcm).decode()))
    return json.loads(run("docker", "exec", "-i", "omniduplex-console-api-1", "python",
                          "-c", Path(__file__).read_text(), "--inside", stdin=payload))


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


def assess(before, after, rows, api):
    errors = []
    if not check_snapshot(after):
        errors.append("副本数量、预热或 Worker 空闲状态异常")
    if before["identity"] != after["identity"] or before["models"] != after["models"]:
        errors.append("容器或 GPU PID 发生变化")
    if not all(after["models"].values()):
        errors.append("部分 Stage 未匹配到 GPU PID")
    delta = after["accepted"] - before["accepted"]
    if delta != int(api):
        errors.append(f"API accepted 增量 {delta}，预期 {int(api)}")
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
    sample = request("cascade-local", key)
    raw = base64.b64decode(sample["audio"])
    hz = sample["hz"]
    if hz not in (16000, 22050, 24000, 32000, 44100, 48000):
        raise RuntimeError("无法识别合成采样率，请指定 WAV")
    return b"".join(raw[j:j+2] for j in
                    (2*(i*hz//16000) for i in range(len(raw)*8000//hz)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", nargs="?", type=Path, help="可选，16 kHz 单声道 PCM16")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise RuntimeError("请在交互终端输入应用 Key")
    local = getpass.getpass("本地应用 Key: ").strip()
    remote = getpass.getpass("API 应用 Key: ").strip()
    if local == remote or not all(k.startswith("od_sk_") for k in (local, remote)):
        raise RuntimeError("需要两个不同的应用 Key")
    directory = Path(tempfile.mkdtemp(prefix="od-shared-"))
    print("测试报告和回复 WAV 保存在", directory, flush=True)
    pcm = question(args.wav, local)
    if not 0 < len(pcm) <= 30*32000:
        raise RuntimeError("测试问题为空或超过 30 秒")
    # Persist the exact 16 kHz PCM sent to all three routes, even if Judge
    # rejects the first turn. This makes audio/VAD failures reproducible.
    with wave.open(str(directory / "question.wav"), "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(pcm)
    report = {"input": {"file": "question.wav", "sample_rate_hz": 16000,
                        "channels": 1, "sample_width_bytes": 2,
                        "frames": len(pcm) // 2,
                        "duration_s": round(len(pcm) / 32000, 3)}}
    (directory / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    before = snapshot()
    if not check_snapshot(before):
        raise RuntimeError("请等预热完成且 Worker 空闲后再测")
    report["baseline"] = before
    (directory / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print("GPU PID", before["models"])
    passed = True
    for name, api in (("local_1", False), ("api_1", True), ("local_2", False)):
        print(name, "发送相同语音…", flush=True)
        result = request("cascade-api" if api else "cascade-local", remote if api else local, pcm)
        if result.get("status") == "listening":
            report[name] = {
                "status": "listening",
                "transcript": result.get("transcript", ""),
                "judge_decision": result.get("judge_decision"),
                "stage_metrics": result.get("rows", {}),
                "issues": ["Judge 选择聆听；未生成回复 WAV，已保留 question.wav 和诊断报告"],
            }
            (directory / "report.json").write_text(
                json.dumps(report, indent=2, ensure_ascii=False))
            print(name, "CHECK: Judge 选择聆听")
            print("ASR/文本线索:", result.get("transcript") or "<无 transcript delta>")
            print("诊断材料:", directory / "question.wav", directory / "report.json")
            return 1
        with wave.open(str(directory / (name + ".wav")), "wb") as w:
            w.setparams((1, 2, result["hz"], 0, "NONE", ""))
            w.writeframes(base64.b64decode(result.pop("audio")))
        after = snapshot()
        errors = assess(before, after, result["rows"], api)
        delta = after["accepted"] - before["accepted"]
        report[name] = dict(result, snapshot=after, delta=delta, issues=errors)
        (directory / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
        print(name, "CHECK" if errors else "PASS", "API accepted 增量", delta,
              "Stage", sorted(result["rows"]), *errors, flush=True)
        passed &= not errors
        before = after
    print("PASS 三轮共享证据齐全" if passed else "CHECK 未通过完整验收，查看 report.json")
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--inside"]:
            print(json.dumps(asyncio.run(turn(json.load(sys.stdin)))))
        else:
            sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, wave.Error) as exc:
        sys.exit(str(exc) if isinstance(exc, RuntimeError) else
                 f"{type(exc).__name__}，请检查 WAV、容器和 Gateway 日志")
    except Exception as exc:
        sys.exit(type(exc).__name__ + "，请核对应用 Key、Pipeline 和服务日志")
