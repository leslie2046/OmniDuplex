# AURA 2.0 on a single L20 (experimental)

Upstream image: `vllm/vllm-omni:nightly-ec4b3cb5021a84a44b9f28757136262b78b43d4f`. This revision contains AURA_v2 and the orchestrator-fed ASR token delivery fix. The v0.34.0 image does not support AURA_v2. Deployment uses the official BF16 checkpoint and a reduced 8192-token context. GPU budgets 0.14/0.55/0.12/0.12 are initial estimates, not measured L20 qualification.

```sh
sh scripts/aura-v2.sh prepare
WEB_BIND=0.0.0.0 sh scripts/aura-v2.sh start
sh scripts/aura-v2.sh logs
```

Use WEB_BIND=127.0.0.1 (default) unless public binding is intentional. Existing .env cache, ports and GPU selection are reused. The old Compose project is stopped, not removed; do not use docker compose down or force-recreate on it. Roll back with `sh scripts/aura-v2.sh rollback`. If startup fails after Compose accepts the container, run rollback manually.

Refresh browser after health and warmup. Smart Turn uses the existing server-side semantic_vad configuration; actual compatibility on v2 must be tested. Tools are not wired into this WebUI. The model uses CC BY-NC 4.0; commercial deployment needs separate authorization.

Upstream: https://github.com/vllm-project/vllm-omni/blob/ec4b3cb5021a84a44b9f28757136262b78b43d4f/vllm_omni/deploy/aura_omni_v2.yaml


## 语音打断

WebUI 的「打断策略」默认是语义模式。检测到说话后，当前回复降到 30% 音量。AURA 输出 `<|silent|>` 时恢复音量并继续播放，输出 `<|respond|>` 时取消旧回复，开始新回复。持续模式需要连续检测到 500 ms 语音，即时模式在检出语音后取消，关闭模式保留正在播报的回复。手动停止适用于四种模式。

四种模式需要 `leslie2046/vllm-omni` 的 `aura-v2` 分支中包含打断实现的镜像。使用该仓库的 `scripts/build-aura-v2.sh` 构建后，将镜像地址填入 `AURA_V2_IMAGE`。WebUI 连接旧版后端时会提示当前使用旧版打断策略。
