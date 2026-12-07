# AURA 2.0 on a single L20 (experimental)

The default backend image is `60.171.108.62:6000/leslie2046/vllm-omni:aura-v2-106447b`. It is built on `vllm/vllm-omni:nightly-ec4b3cb5021a84a44b9f28757136262b78b43d4f`. This revision contains AURA_v2 and the orchestrator-fed ASR token delivery fix. The v0.34.0 image does not support AURA_v2. Deployment uses the official BF16 checkpoint and a reduced 8192-token context. GPU budgets 0.14/0.55/0.12/0.12 are initial estimates, not measured L20 qualification.

## 部署到 L20

在 L20 上将下面的字段合并到 `/etc/docker/daemon.json`，保留已有的镜像源、`data-root` 和其他设置。已有 `insecure-registries` 数组时追加这个地址。

```json
{
  "insecure-registries": ["60.171.108.62:6000"]
}
```

应用 Docker 配置会重启 Docker 服务。已有推理容器时请安排维护窗口。

```sh
sudo dockerd --validate --config-file=/etc/docker/daemon.json
sudo systemctl restart docker
```

更新 OmniDuplex 后，在项目目录确认 Compose 解析到的镜像。已有 `.env` 中的 `AURA_V2_IMAGE` 或 shell 环境变量会覆盖默认地址。

```sh
git pull --ff-only origin main
docker compose -p omniduplex-v2 -f docker-compose.v2.yml config --images
```

如果 L20 已经在运行 AURA v2，只拉取和重建后端。已有模型缓存继续由 `HF_CACHE` 挂载。

```sh
docker compose -p omniduplex-v2 -f docker-compose.v2.yml pull aura
docker compose -p omniduplex-v2 -f docker-compose.v2.yml up -d --no-deps --pull never aura
sh scripts/aura-v2.sh logs
```

如果首次部署 AURA v2，或从 v1 切换，先完成镜像和模型准备，再启动服务。

```sh
sh scripts/aura-v2.sh prepare
sh scripts/aura-v2.sh start
sh scripts/aura-v2.sh logs
```

Use WEB_BIND=127.0.0.1 (default) unless public binding is intentional. Existing .env cache, ports and GPU selection are reused. The old Compose project is stopped, not removed; do not use docker compose down or force-recreate on it. Roll back with `sh scripts/aura-v2.sh rollback`. If startup fails after Compose accepts the container, run rollback manually.

Refresh browser after health and warmup. Smart Turn uses the existing server-side semantic_vad configuration; actual compatibility on v2 must be tested. Tools are not wired into this WebUI. The model uses CC BY-NC 4.0; commercial deployment needs separate authorization.

Upstream: https://github.com/vllm-project/vllm-omni/blob/ec4b3cb5021a84a44b9f28757136262b78b43d4f/vllm_omni/deploy/aura_omni_v2.yaml


## 语音打断

WebUI 的「打断策略」默认是语义模式。检测到说话后，当前回复降到 30% 音量。AURA 输出 `<|silent|>` 时恢复音量并继续播放，输出 `<|respond|>` 时取消旧回复，开始新回复。持续模式需要连续检测到 500 ms 语音，即时模式在检出语音后取消，关闭模式保留正在播报的回复。手动停止适用于四种模式。

四种模式需要 `leslie2046/vllm-omni` 的 `aura-v2` 分支中包含打断实现的镜像。Compose 默认使用上面的私有仓库镜像。自行构建其他版本时可通过 `AURA_V2_IMAGE` 指定镜像。WebUI 连接旧版后端时会提示当前使用旧版打断策略。
