# 推理服务与统一入口

第 04 页[交互原型](design/console/04-services.html)。[控制台网关](../console/backend/README.md)提供现有统一入口；Node Agent 已接入 Stage 观测。部署及验收状态见 [OmniDuplex Development](https://github.com/users/leslie2046/projects/1)。

| 服务 | 服务标识 | 部署模式 | 原生上游 model |
| --- | --- | --- | --- |
| 全级联 | `cascade` | `cascade_judge_9b` 或 `cascade` | `Qwen/Qwen3-ASR-1.7B` |
| 端到端 | `minicpm-o` | MiniCPM-o 4.5 | `openbmb/MiniCPM-o-4_5` |
| AURA 2 | `aura` | `aura` 独立 Stage | `aurateam/AURA_2` |

全级联是唯一的公开级联模式。纯本地部署使用 `cascade_judge_9b` 命令，支持本地和托管来源的共享部署使用 `cascade` 命令。两套部署共用 `cascade` 服务标识，Native Stage 监控 profile 仍为 `cascade_judge_9b`。应用独立选择本地或 API ASR、LLM 与 TTS，实际选择受部署能力约束。Provider 绑定只约束可用模型与授权范围，调度时还需匹配实例能力。

## 对外协议

使用单一 OD-v2 公开协议，完整事件和媒体规格以 [REALTIME_WIRE](REALTIME_WIRE.md) 为准。端到端 `minicpm-o` 保持独立部署，可通过 [独立私网路由](END_TO_END.md#console-gateway) 接入 Console Gateway；未配置或实际模型未确认时拒绝会话。

1. 同一域名通过 HTTPS/WSS 共用 443。调用 `GET /v1/models` 获取当前用户或 API Key 有权访问且已启用的公开标识。只返回服务级信息。
2. 建连示例为 `wss://voice.example.com/v1/realtime?model=cascade&protocol=od-v2`。网关校验凭证和服务授权，通过[应用](APPS.md)密钥或绑定应用的短期票据解析推理服务，可省略 model。显式传入时，拒绝重复、未知或与应用不符的标识。实例不可用时报告失败，禁止自动把本地请求改送外部 API。
3. 建连时按白名单映射到固定上游地址及上游 model。全级联的本地和 API 路径使用同一原生标识，不能据此反推目标实例。按[原生客户端适配器](../webui/backend-adapter.js)为这些目标补充 `duplex=1` 和 `autostart=0`，保留首次会话初始化。
4. 一个 WebSocket 固定一个服务。若 `session.update.model` 存在，须与公开标识一致，转发时改为该实例的原生值；缺省时沿用握手选择。会话事件中回传的模型标识对外保持一致，不修改工具参数和对话文本。切换服务重新建立连接。
5. 客户端按部署能力提交提示词、采样、音色及轮次策略。部分字段仅建连时有效。外部模型名、上游 URL 和凭证由服务端管理，不允许客户端覆盖。公开服务标识与供应商的模型 ID 分开记录。


### SDK 终端用户标识（可选）

建连时将客户端的 `user_id` 放到 `X-OmniDuplex-User-Id` 握手请求头，不放入 URL，也不在 `session.update` 中传。示例（Python 服务端 SDK／客户端）：

```python
import os
from websockets.asyncio.client import connect

async def open_realtime(user_id: str):
    async with connect(
        "wss://voice.example.com/v1/realtime?model=cascade&protocol=od-v2",
        additional_headers={
            "Authorization": f"Bearer {os.environ['OMNIDUPLEX_API_KEY']}",
            "X-OmniDuplex-User-Id": user_id,
        },
    ) as ws:
        # 按 Realtime 协议发送 session.update 并消费事件。
        ...
```

使用 1–128 个 ASCII 字符（字母、数字、`_`、`-`、`.`、`:`），区分大小写；用不含手机号、邮箱等个人信息的稳定业务标识。空、重复或非法值拒绝，不能当成“未传”。省略或传保留字面值 `defaultUser` 共用同一应用的默认用户组。相同应用、不同密钥的相同标识合并，其他应用和 Console 登录账号不会自动合并。该声明只做统计，不用于鉴权、会话访问、越权修改或转发，也不存原值。反向代理应避免记录此头。浏览器原生 WebSocket 不支持自定义握手头；Console 使用同源短票据和可信登录账号，不应把应用密钥放进客户端网页。

## 控制台边界

- 推理服务页按模式展示实例健康、连接数、首音延迟、连接示例、实际运行结构和能力。管理员查看全级联引用的供应商。从服务卡片进入详情，按实例查看模型与 Stage、资源、耗时和可用的概览日志入口（Stage 详情不提供日志入口）。切换实例只改变查看对象，不重启或重新配置服务。
- 模型供应商页维护连接和可选模型。预设目录和管理流程参考 [PrismLab 的供应商管理](https://github.com/leslie2046/PrismLab/blob/main/frontend/src/components/ProviderManager.tsx)与[余额说明](https://github.com/leslie2046/PrismLab/blob/main/docs/provider-balances.md)。供应商和模型分别控制启用状态。模型可沿用供应商凭据或单独设置。外部 LLM 下拉仅列出已配置且双方均已启用的 LLM。供应商支持 LLM、ASR 与托管 TTS。ASR 登记不改变当前部署的语音识别阶段。批量获取不保存连接，确认导入后一起保存，跳过已添加项及其他类型。别名在同一供应商内唯一。
- 在托管模式，[API LLM Worker](API_LLM.md) 按请求解析应用已绑定的模型和服务器凭据；旧静态模式沿用部署配置。注册供应商不会产生新的对外 model。
- 普通用户试通话可选择同一身份域已启用且可用的应用。每把 API 密钥归属于一个应用，继承该应用绑定的服务。会话、用量、审计按公开标识关联，后台记录实际部署及模型版本。

## 部署与验收

[分阶段部署](../docker-compose.stages.yml)与[统一部署](../docker-compose.unified.yml)默认都可能占用宿主机 8090。多实例同机时需隔离监听端口、主控通信端口、Compose 项目与套接字、GPU 资源和共享目录。不同主机或网络命名空间可复用内部端口。仅对外暴露统一入口。

验收时同时建立三条连接，核对两个全级联请求按各自应用的绑定分别到达本地 LLM 及 API Worker，端到端使用自身的初始化参数。覆盖错误标识、跨服务越权、会话中途改 model、目标离线和身份过滤。当前 WebUI 的直连 URL 仍按原配置工作，设计稿不改变运行行为。

## 供应商与监控配置

- 新部署使用 [托管 API 模型](API_LLM.md)，在 Console 配置模型和授权，按 [共享级联部署](DEPLOYMENT.md#cascade_shared)启用私有解析接口。旧固定路由只用于已部署的兼容场景。
- 主机监控统一运行 [Node Agent](DEPLOYMENT.md#node-agent)，不再单独启动旧 Monitor 或 Stage Control 服务。Console 按实际实例显示健康、GPU 和 Stage，不以 Docker 进程存在代替生成探测。

## GPU 历史趋势

Console API 在 lifespan 启动后台采集，每约 60 秒读取已有 OD_INFERENCE_MONITORS 私有采集器快照，不依赖浏览器打开、OTEL、Prometheus 或额外服务。迁移 0017 新增 gpu_history_samples，按身份域、监控实例配置指纹与 UTC 分钟去重，每主机每分钟最多一份快照，重复/并发写入保留同一分钟较新的实际采样。失败、超时、过期、无设备引用的快照不写入，不使用上次值或补零。传感器 N/A 保留 null。只存有稳定设备引用的物理 GPU 指标（显存总量/占用、利用率、温度、功耗、当时 index/name），不存容器环境、进程信息、凭据或原始硬件 UUID。每个配置实例最多 64 GPU，最多 8 个监控实例；固定 7 天保留，后台每次最多删除 1000 个本身份域过期快照，与会话留存设置独立。多 API worker 可并行探测，写入/清理由 PostgreSQL try-lock 与 UPSERT 去重，不阻塞实时音频链路。

升级时先升级 Console API/UI 及数据库，再在各推理主机更新 Node Agent（不需要重建或重启模型 Stage）。采集器新增 nvidia-smi uuid 查询，对物理 UUID 做 SHA-256 得到 device_ref，避免 GPU index 变化或两张同型号卡混淆。旧采集器仍能在新版 Console 实时展示 GPU，但不能产生稳定设备历史；新采集器的额外字段可能不被旧版严格校验的 Console 接受，因此按上述升级顺序。监控地址/profile/ID 变化会产生新配置指纹；仅 token 轮换不丢历史。若同一地址实际更换物理卡，以设备引用区分，不跨主机或同名卡合并。

默认启用（只有配置采集器才有采样）；可在 .env.console 设置 OD_GPU_HISTORY_ENABLED=false 并重建 API 容器，关闭新采集、保留已有历史到七天自然过期。清理仍运行。未配置、采集不可用、旧脚本、无有效观测均不会产生虚假数据。历史查询不访问采集器。

管理员可在推理服务详情的「资源」页选择监控实例查看 GPU 历史趋势，即使该实例当前不可达仍可读取 PostgreSQL。支持最近 1/6/24 小时（分钟原始快照）及 7 天（每五分钟最后一条真实样本，不是均值/峰值）；返回设备选项、四类指标、实际采样时间与最新值/样本范围。查询接口 GET /api/admin/inference/gpu-history?monitor_id=host-a&hours=6&device_ref=...，仅当前身份域管理员及部署中已配置的监控实例，选项优先显示范围内最近存储的 GPU 快照，并补充近期历史设备（最多查询 128 个不同设备引用）；同名同 index 设备显示引用前缀，显式选择更早的设备仍可查询其历史；没有配置的实例不对外暴露旧数据。图表横轴、悬浮读数及时间范围使用控制台配置的统计时区，不跨缺失采样桶或 N/A 连线。宿主机 CPU、内存、存储和网络 I/O 的口径见 [宿主机资源监控](CONSOLE.md#宿主机资源监控)。即时监控与历史值明确区分。这里是主机级物理 GPU 数据，不代表单 Stage 显存归属或模型就绪状态。实际 L20/A100/H100 与长时间负载/容量需部署验证。

## 推理服务详情新版

[审核通过的原型](design/console/inference-detail-approved.html)为当前详情设计。/services/{service} 默认运行概览；其下 /performance、/alerts、/operations 分别展示性能资源、告警与运维。页面顶部指标注明当前实例或服务级口径，采集器可切换；部署信息、容器详情与日志按需打开，告警规则使用弹窗。保留原 API、权限、日志读取、排空与运维确认，不把 Docker 运行、Native 可路由或 API 适配器就绪当作实际模型健康。缺失或过期采样不补零。

全级联运行概览将 API ASR、API LLM 和 API TTS 列在流水线表下方的 API Worker 分组。每个 Worker 展示实际容器状态与 Docker 探针，详情列出 Compose 服务名和副本。Native 路由来自 Head 的 ASR、Judge、LLM、Talker 和 Code2Wav 就绪快照。Head 预热与采样缺失分别提示，旧采集器只展示它返回的 Worker。[Node Agent 部署](DEPLOYMENT.md#node-agent) · [全级联运行监控审核稿](design/console/cascade-monitor-workers-review.html)

推理服务列表按服务汇总各监控实例，详情按选中的实例展示。运行容器统计采集到的 Head、Native Stage 和 API Worker 容器副本中处于运行状态的数量。推理阶段就绪统计至少有一个可路由副本的 Native 阶段，以及至少有一个正在运行且 Docker 探针健康的 API Worker 服务。共享全级联单副本部署全部就绪时，两个指标分别为 `9 / 9` 和 `8 / 8`。容器采样缺失或过期时两个指标均显示 `—`。Head 快照缺失、预热中或 Worker 的探针结果不足以确定就绪时，推理阶段就绪显示 `—`。旧采集器的汇总按已采集范围展示。[计数审核原型](design/console/cascade-monitor-counts-review.html)
