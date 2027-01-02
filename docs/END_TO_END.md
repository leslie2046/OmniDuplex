# 原生端到端部署 / Native end-to-end deployment

部署与人工验收状态见 [OmniDuplex Development](https://github.com/users/leslie2046/projects/1)。以下为独立端到端部署契约，GPU 实测不应由镜像构建推断。

两种架构使用相同的 `OMNI_IMAGE`（默认 `testdify.njueai.cn:6000/leslie2046/omniduplex:0.36.0-native`），无需新增镜像。端到端复用上游 MiniCPM-o 4.5 原生 Duplex Plugin、三个内部 Stage 和 SharedMemoryConnector，不经过级联 ASR、Judge、LLM API 或 Qwen3-TTS。下列独立部署使用单容器、单 GPU、单会话。一个端到端 Head 带多机 Thinker 和语音组副本，以及与全级联同宿的部署见[原生流水线跨主机部署](NATIVE_CLUSTER.md)。

## 启动 / Start

先停止同一 GPU 上正在运行的流水线（按实际 profile 选择 stop）：

```sh
sh scripts/pipeline.sh cascade stop
# 或 / or: sh scripts/pipeline.sh cascade_judge_9b stop

sh scripts/pipeline.sh e2e config
sh scripts/pipeline.sh e2e start
sh scripts/pipeline.sh e2e ps
sh scripts/pipeline.sh e2e logs
```

首次模型未缓存时使用 `HF_HUB_OFFLINE=0 sh scripts/pipeline.sh e2e start`。现有镜像如果已经包含当前 MiniCPM 原生支持，可直接用于部署；如需最新代码构建，请使用原有 `PUSH=1 sh scripts/pipeline.sh build`，部署端按 .env.pipeline 中的仓库配置执行 pull 后重新启动。

- WebUI: 默认 http://127.0.0.1:18081
- API: 默认 http://127.0.0.1:8090
- Profile: deploy/native/minicpmo.yaml; model: openbmb/MiniCPM-o-4_5
- Realtime: /v1/realtime?duplex=1&autostart=0; WebUI 的 /e2e/v1/realtime 由 Nginx 转发至同一原生端点。
- 使用模型原生连续音频、auto_response=true、turn_detection=null；不要发送级联专用 commit/create、Judge 或 TTS 参数。
- WebUI 固定为当前部署的流水线。支持会话建立前修改提示词和参考 WAV；摄像头可选，具体以会话能力为准。独立文字输入、级联 FC/ReAct/MCP、Smart Turn/Judge、级联 Stage 瀑布图和 OTEL 指标不在本次端到端适配范围。
- Same GPU and ports require stopping the previous deployment. Browser selection does not start models or switch a live session.

## Console Gateway

原生服务保留私网部署，Console Gateway 负责授权、独立容量与公开 OD-v2。部署与监控健康不意味着 Gateway 已配置。

同一宿主机且使用默认 Compose 项目名时，保留已有 Node Agent 网络，在现有 `.env.console` 中追加：

```dotenv
# CONSOLE_OMNI_NETWORK 原值保留（已有监控/级联时不要覆盖）
CONSOLE_E2E_NETWORK=omniduplex-unified_default
OD_E2E_UPSTREAM=ws://omniduplex-unified-omni-1:8090/v1/realtime
OD_E2E_MAX_SESSIONS=1
```

若 Console 原本已连接该端到端网络，保留现有 `CONSOLE_OMNI_NETWORK`，不用重复设置第二网络。其他宿主机须使用受信任的独立私网 WSS/WS 上游，不暴露 Native 未鉴权端口，不将上游取自客户端。不能将端到端与级联配置成同一个上游。容量值不应超过 Native 实际上限（现有 Profile 默认 1）。如需将监控卡片与租约归属绑定，在已有服务为 `minicpm-o` 的 `OD_INFERENCE_MONITORS` 条目添加同一个 `gateway_upstream`；保留现有监控凭据和其他条目。

```sh
sh scripts/console.sh check
sh scripts/console.sh upgrade
docker exec omniduplex-console-api-1 python -c 'import urllib.request; print(urllib.request.urlopen("http://omniduplex-unified-omni-1:8090/health",timeout=3).status)'
```

若镜像已是最新版但仅修改了网络/环境变量，改用 `sh scripts/console.sh start` 应用配置。前提：对应新 Console API/Web 镜像已发布，Native 镜像包含现有 OD-v2 projection 与取消/播放 ACK 修复。不要重启其他模型或覆盖其配置。检查推理服务中的运行状态与 Gateway 健康，创建「端到端」应用、设置提示词（可沿用模型默认）、点击在线调试。同一会话语音连续两轮，播放时主动停止，确认旧输出不再播放且下一轮可用。应用配置和真实能力以 `session.updated` 确认；此路由没有级联 ASR final 时钟，不能把模型内部 Stage 统计冒充级联 TTFA 或瀑布图。

公开 SDK / WebSocket 协议见 [OD-v2 端到端语音](REALTIME_WIRE.md#端到端语音)。当前 Android AAR 仍使用固定 cascade 客户端，不声明端到端设备已支持。

## 验收 / Acceptance

```sh
sh scripts/pipeline.sh e2e verify
python3 -m pip install websockets
python3 scripts/e2e-smoke.py question1.wav question2.wav
```

通过 Console Gateway 测试时，为端到端应用生成独立 API Key，在私有 `.env.test` 保存 `OD_E2E_TEST_API_KEY`（不是 provider key），`OD_TEST_ENDPOINT` 使用 Console 的真实 WSS URL，不带查询参数，文件 chmod 600。仅在授权测试环境执行：

```sh
OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 ~/.venvs/omniduplex-test/bin/python scripts/e2e-smoke.py --gateway question1.wav question2.wav
```

使用两段不同的 16 kHz、单声道、PCM16 WAV。脚本在同一连接连续发送两轮音频和静音，等待不同 response ID 的完整音频输出，并使用模拟消费 ACK；不代表真实扬声器播放、语义正确率或打断通过。请额外在 WebUI 验证连续对话、播放期间聆听、取消、摄像头开启/关闭、提示词和参考音频。观察 nvidia-smi 和服务日志；当前未实测显存峰值及并发能力。

Rollback: stop e2e, then start the previously deployed cascade profile. No model files or existing cascade profiles are modified.
