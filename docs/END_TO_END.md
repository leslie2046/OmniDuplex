# 原生端到端部署 / Native end-to-end deployment

部署与人工验收状态见 [OmniDuplex Development](https://github.com/users/leslie2046/projects/1)。以下为独立端到端部署契约，GPU 实测不应由镜像构建推断。

四种流水线使用相同的 `OMNI_IMAGE`（默认 `testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native`），无需新增镜像。端到端复用上游 MiniCPM-o 4.5 原生 Duplex Plugin、三个内部 Stage 和 SharedMemoryConnector，不经过级联 ASR、Judge、LLM API 或 Qwen3-TTS。当前部署为单容器、单 GPU、单会话；不是四种流水线同时运行。

## 启动 / Start

先停止同一 GPU 上正在运行的流水线（按实际 profile 选择 stop）：

```sh
sh scripts/pipeline.sh cascade stop
# 或 / or: sh scripts/pipeline.sh cascade_judge_9b stop
# 或 / or: sh scripts/pipeline.sh aura stop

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

## 验收 / Acceptance

```sh
sh scripts/pipeline.sh e2e verify
python3 -m pip install websockets
python3 scripts/e2e-smoke.py question1.wav question2.wav
```

使用两段不同的 16 kHz、单声道、PCM16 WAV。脚本在同一连接连续发送两轮音频和静音，等待不同 response ID 的完整音频输出，并使用模拟消费 ACK；不代表真实扬声器播放、语义正确率或打断通过。请额外在 WebUI 验证连续对话、播放期间聆听、取消、摄像头开启/关闭、提示词和参考音频。观察 nvidia-smi 和服务日志；当前未实测显存峰值及并发能力。

Rollback: stop e2e, then start the previously deployed cascade profile. No model files or existing cascade profiles are modified.
