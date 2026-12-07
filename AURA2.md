# AURA 2.0 on a single L20 (experimental)

The default backend image is `60.171.108.62:6000/leslie2046/vllm-omni:aura-v2-106447b`. It is built on `vllm/vllm-omni:nightly-ec4b3cb5021a84a44b9f28757136262b78b43d4f`. This revision contains AURA_v2 and the orchestrator-fed ASR token delivery fix. Deployment uses the official BF16 checkpoint and a 16,384-token Thinker context. GPU budgets 0.14/0.55/0.12/0.12 are initial estimates, not measured L20 qualification.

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

首次部署时先完成镜像和模型准备，再启动服务。

```sh
sh scripts/aura-v2.sh prepare
sh scripts/aura-v2.sh start
sh scripts/aura-v2.sh logs
```

### 使用离线模型缓存

AURA 容器默认设置 `HF_HUB_OFFLINE=1`，从 `HF_CACHE` 挂载的目录加载模型、分词器和检测器。已有缓存时可直接启动。更新现有部署后，重建一次后端容器以读取新环境变量。

```sh
docker compose -p omniduplex-v2 -f docker-compose.v2.yml \
  up -d --no-deps --force-recreate --pull never aura
```

缓存缺文件时，运行 `sh scripts/aura-v2.sh prepare` 在线补齐。该脚本只在一次性的准备容器里允许访问 Hugging Face。需要让运行中的服务联网时，在 `.env` 中设置 `HF_HUB_OFFLINE=0` 后重建后端容器。

Use WEB_BIND=127.0.0.1 (default) unless public binding is intentional. Existing .env cache, ports and GPU selection are reused. Use `sh scripts/aura-v2.sh stop` to stop this deployment.

Refresh browser after health and warmup. Smart Turn uses the existing server-side semantic_vad configuration; actual compatibility on v2 must be tested. The model uses CC BY-NC 4.0; commercial deployment needs separate authorization.

Upstream: https://github.com/vllm-project/vllm-omni/blob/ec4b3cb5021a84a44b9f28757136262b78b43d4f/vllm_omni/deploy/aura_omni_v2.yaml


## 语音打断

WebUI 的「打断策略」默认是语义模式。检测到说话后，当前回复降到 30% 音量。AURA 输出 `<|silent|>` 时恢复音量并继续播放，输出 `<|respond|>` 时取消旧回复，开始新回复。持续模式需要连续检测到 500 ms 语音，即时模式在检出语音后取消，关闭模式保留正在播报的回复。手动停止适用于四种模式。

四种模式需要 `leslie2046/vllm-omni` 的 `aura-v2` 分支中包含打断实现的镜像。Compose 默认使用上面的私有仓库镜像。自行构建其他版本时可通过 `AURA_V2_IMAGE` 指定镜像。主动视觉默认关闭，可以在会话设置里启用。浏览器根据服务端的取消事件停止自动打断的回复。


## 排查多轮重复回复

单卡 L20 配置暂时关闭了 Stage 1 的跨请求前缀复用，以隔离 Thinker 的混合 KV 和 Mamba 状态缓存。AURA 的对话历史仍会传入每轮请求。历史较长时，首字延迟可能增加。

如果已在运行 AURA 2，更新后用本机已有镜像重建 `aura`，让容器读取新版 YAML。

```sh
git pull --ff-only origin main &&
docker compose -p omniduplex-v2 -f docker-compose.v2.yml \
  up -d --no-deps --force-recreate --pull never aura
```

服务就绪后新建会话，关闭主动视觉，依次说「讲个小红帽的故事」和「讲两个笑话」。如果第二轮仍输出相同的固定句子，再新建会话从文字输入发送「讲两个笑话」，用来判断语音和文字两条路径是否都会复现。服务端的 `AURA_CONTEXT` 和 `[asr2aura] vision-follow` 日志可以确认历史长度，以及 Stage 1 的语音转写是否为空。

### 对照语音和文字输入

摄像头按钮可以在同一个会话内切换输入模态。摄像头关闭或暂时没有画面时使用 `audio + text`。摄像头开始提供真实画面后，随新的音频分片发送视频，切换到 `audio + text + video`。再次关闭后，新的分片省略 `video_frames`。已经发给后端的画面仍属于原会话上下文。

主动视觉开关控制无人说话时是否主动提交画面。仅支持视频必选的旧镜像在没有画面时暂停语音上传，文字仍可发送。

在构建机更新 `vllm-omni` 的 `aura-v2` 分支，构建并上传新镜像。

```sh
git pull --ff-only origin aura-v2 &&
PUSH=1 IMAGE_REPOSITORY=localhost:6000/leslie2046/vllm-omni \
  bash scripts/build-aura-v2.sh aura-v2-audio-only
```

在 L20 的 OmniDuplex `.env` 中设置 `AURA_V2_IMAGE=60.171.108.62:6000/leslie2046/vllm-omni:aura-v2-audio-only`，更新 WebUI 后拉取并重建后端。

```sh
git pull --ff-only origin main &&
docker compose -p omniduplex-v2 -f docker-compose.v2.yml pull aura &&
docker compose -p omniduplex-v2 -f docker-compose.v2.yml \
  up -d --no-deps --force-recreate --pull never aura
```

刷新页面并重连，保持摄像头关闭。服务端 `AURA_CONTEXT` 中的 `source=speech`、非零的 `input_chars` 和 `pending_video=0` 对应纯语音轮次。先说「讲两个笑话」，再用文字输入同样的请求，比较是否都直接给出笑话。
