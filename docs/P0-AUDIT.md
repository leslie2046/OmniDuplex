# P0 源码审计 · 原生级联的共享边界

审计基线为 [OmniDuplex afd4509](https://github.com/leslie2046/OmniDuplex/tree/afd45098a76545753e4ea23315471f79dfae21ca)。以下本仓库源码链接固定在该审计版本，并非当前实现说明。[Dockerfile.unified](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/Dockerfile.unified#L1-L28) 默认在 v0.34.0 基础镜像上安装 [vLLM-Omni 01f5a2e](https://github.com/vllm-project/vllm-omni/tree/01f5a2e29a4b5ee3717a152122e33ae645950a97)。自备 wheel、构建参数或旧镜像可能改变实际代码。镜像标签不能证明二进制版本。

**结论**　建议验证同一原生运行时内的两种级联。现有部署无法靠开启两个 Profile 实现共享。保留模型的 Head 整体重启缺乏可依赖的恢复协议。先分离会话路由，再决定是否改变进程边界。

## 生命周期证据

| 场景 | 代码依据与边界 |
| --- | --- |
| 同代 Master 更换单个 Worker | [_stages.sh](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/scripts/_stages.sh#L267-L303) 只重建目标并检查 Head 身份。上游 [stage_runtime.py](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/vllm_omni/engine/stage_runtime.py#L1814-L1906) 接收注册并构造远端客户端。可复用这一入口。旧请求能否终止、其他副本是否继续服务仍需实测。 |
| Master 与 Worker 同时存活 | [stage_readiness.py](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/plugins/omniduplex_native/stage_readiness.py#L13-L42) 统计 attached、可用副本及心跳，限制池数量为 1–7 并检查编号。路由可见性不证明模型能生成。扩展拓扑需同步调整检查和消费者。 |
| Head 整体重启 | [部署保护](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/scripts/_stages.sh#L425-L432) 明确拒绝。上游 [分布式运行时](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/vllm_omni/engine/stage_runtime.py#L1724-L1754) 启停 Master，[Worker 初始化](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/vllm_omni/engine/stage_engine_startup.py#L1362-L1393) 注册后用返回的握手地址、Coordinator 地址及副本 ID 创建进程管理器，可选校验 deployment ID。未找到可保证存活 EngineCore 切换 Master 的闭环。禁止绕过代际检查或仅重绑端口。 |
| 跨主机拆分 | [Compose](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/docker-compose.stages.yml#L1-L30) 的 Talker → Code2Wav 使用宿主 IPC，Headless 参数使用回环地址。首期异构扩容按整个实例进行，保持该对副本同机。 |

## 共享的真正阻塞点

1. [启动脚本](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/scripts/_stages.sh#L138-L150) 在 llm 与 llm-api 之间二选一，[启动顺序](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/scripts/_stages.sh#L405-L420) 复用同一 LLM 编号。两个 Compose 项目各自拥有运行时和模型。
2. [Cascade 插件](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/plugins/omniduplex_native/cascade.py#L48-L100) 初始化时把角色映射到单个 self.llm，并配置数据路径与解析器。[API 判定](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/plugins/omniduplex_native/api_profile.py#L14-L18) 读进程环境。[运行时补丁](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/plugins/omniduplex_native/patch_api_stage.py#L43-L100) 在初始化时替换客户端和输出处理器，跳过 API Stage 的远端注册和 Coordinator 心跳。因此两个后端不能作为同质副本混入同一池随机分发。
3. [原生 StagePool](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/vllm_omni/engine/stage_pool.py#L565-L610) 已有亲和路由。[增量 TTS](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/plugins/omniduplex_native/tts_stream.py#L49-L100) 依赖来源 Stage、会话归属和终止条件。[API 客户端](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/plugins/omniduplex_native/api_native_stage.py#L49-L105) 有独立输出和取消接口。混合路径必须同时隔离请求标识、解析器、工具续推、取消和迟到输出。
4. 静态交叉检查逐一匹配 patch_api_stage.py 的七个原文锚点，在锁定上游 model_channel、stage_runtime、stage_pool 中分别为 2、4、1 处，每个锚点仅命中一次。这只验证补丁定位，未执行镜像构建或引擎。

## 接入迁移风险

[choose](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/console/backend/app/gateway_routing.py#L73-L89) 已检查维护状态，配置池内按健康与租约数选路，但 binding 存在时初始集合只有 binding.upstream。应先把模型授权与物理地址分离。[relay](https://github.com/leslie2046/OmniDuplex/blob/afd45098a76545753e4ea23315471f79dfae21ca/console/backend/app/gateway.py#L163-L282) 还负责协议转换、默认策略、路由签名、ASR 确认、MCP、播放遥测、Trace、撤权和续租。直接替换代理会丢失这些行为。迁移分工见[架构](ARCHITECTURE.md)，验证见[验收](VALIDATION.md)。

本次未接入部署主机、GPU 或实时客户端，无法给出显存节省、可承载并发或延迟收益。运行时证据按[OmniDuplex Development](https://github.com/users/leslie2046/projects/1)补齐。
