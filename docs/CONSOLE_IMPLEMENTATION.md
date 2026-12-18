# OmniDuplex 控制台实施计划

## 交付边界

依据[功能规划](CONSOLE.md)、[交互稿](design/console/index.html)与[工程规范](../console/README.md)。单实例，账号分管理员和普通用户。前端 React、TypeScript、Ant Design、TanStack Query，后端 FastAPI、SQLAlchemy、Alembic、PostgreSQL。静态站点与 /api、/auth 同源，回调和凭据只由服务端处理。控制台独立部署，沿用现有推理进程。

## 里程碑与先后关系

| 顺序 | 后端工作 | 前端工作 | 完成条件 |
| --- | --- | --- | --- |
| P0A 身份 | 用户、登录事务、会话和审计迁移；Discovery、授权码、PKCE、签名和声明验证 | 登录、失败重试、帮助、加载、退出 | 无效或重放回调不建立会话，退出后旧会话不可用 |
| P0B 准入 | 首位管理员命令、默认待审批、按 issuer 和 sub 识别、服务端角色检查 | 等待审批、刷新、禁用提示、普通用户账户 | 同邮箱不同账号不合并，审批前只能查本人状态和退出 |
| P0C 用户管理 | 列表检索、分页、角色与状态变更、事务审计、撤销旧会话 | 待审批优先、组合筛选、详情、确认、准入记录 | 越权被拒绝，过期版本冲突可恢复，并发降级仍保留管理员 |
| P0D 联调 | 迁移检查，隔离测试库，签名测试身份服务；真实环境登记回调 | 桌面与手机双主题、权限、焦点和端到端联调 | 本地自动化通过后，用真实提供方验证登录与退出再上线 |
| P1A 应用与密钥 | 应用归属、配置版本、密钥摘要、有效期、轮换与吊销 | 我的应用、快速接入、API 密钥 | 仅本人可管理，原文只显示一次，并发轮换仅一次成功 |
| P1B 实时接入 | 短期票据、网关鉴权、会话记录与断连 | 快速接入完整示例、Playground | 票据不可重放，撤销权限后新旧连接均受控 |
| P2 推理与工具 | 四种推理模式、LLM/ASR 供应商、凭据保护、共享 MCP 与应用授权 | 推理服务、模型供应商、应用模型与工具配置 | 仅选择已启用的 LLM，区分云端工具与客户端函数 |
| P3 观测 | 会话、逐轮耗时、Token 统计、可见范围、审计查询与脱敏 | 仪表盘、日志、逐轮追踪、平台审计 | 管理员看全平台，普通用户只看本人，时间和应用筛选联动 |
| P4 运维 | 全局并发、清理策略、告警、备份恢复 | 系统设置、运行异常与恢复提示 | 压测与恢复演练通过，控制台可独立回滚 |

本地开发已覆盖 P0 和 P1A。真实 OIDC 提供方仍需部署联调。管理员登录先进入用户管理，已批准普通用户先进入账户页。仪表盘接入后再切换默认首页。禁用账号会同时撤销控制台会话和应用密钥。P3 前只提供单个账号的操作记录。每一阶段只显示已有真实接口的入口。

## P1A 实施边界

- 应用按所有者隔离，管理员也只能在「我的应用」管理本人资源。应用名称在本人名下唯一。更新、启停和删除检查版本号，删除同时移除关联密钥。
- 停用应用后禁止签发和轮换，仍可吊销。恢复应用保留未过期且未吊销的密钥。禁用账号则永久吊销其全部密钥。
- API 密钥支持在当前应用内按用途或前缀搜索，并按状态筛选。详情只显示前缀、权限范围和时间信息。最近使用按密钥 ID 汇总已通过网关鉴权的 SDK 会话开始时间，包含上游连接失败的会话。轮换后新旧密钥分别统计。
- 应用保存推理模式。P2 补齐服务绑定、供应商模型和工具配置。

## P1B 实施进度

已实现 Native Cascade 本地模式（`cascade-local`）和 AURA 2（`aura`）的浏览器票据签发接口和握手消费函数。票据绑定登录会话与应用版本，30 秒内仅可消费一次。同一登录会话重新申请时旧票据失效。迁移与接口说明见[后端手册](../console/backend/README.md)。

同源 WebSocket 网关已接入票据和 SDK Bearer 鉴权，按应用选择已配置的 Native Cascade 或 AURA 2 上游，支持模型映射、连接记录和周期性权限复核。「快速接入」提供[单轮 Python 文本对话示例](../console/src/quickstart.py)，复制时使用当前控制台所在域名和端口，从服务端环境变量读取密钥。示例等待会话就绪后发送用户消息，合并流式文本，仅在收到成功结束事件后打印回复。「日志」支持按会话 ID 或密钥名称搜索，按状态和接入方式筛选，并在详情中查看配置版本和结束原因。自动化测试使用本地模拟上游。

控制台内置 Playground 支持选择本人已启用的本地级联应用、临时系统提示词、语音试通话、静音、实时转写和手动重连。应用详情的「在线调试」可直达当前应用。挂断后转写保留在当前页面，重新连接、切换应用或离开页面会清空。自动化测试使用浏览器模拟麦克风和模拟 WebSocket，真实推理实例的播放、打断和多轮对话仍需联调。独立测试前端 webui/ 不属于控制台交付范围。

Playground 也支持独立的文本对话。文本模式复用同一票据接口，跳过麦克风和音频播放初始化，使用仅文本的会话配置。每条用户消息通过 conversation.item.create 写入当前会话，再发送 response.create 请求回复。测试覆盖多轮流式回复、等待期间防止重复发送、断线重新签票和清空对话。真实模型回复和跨轮上下文仍需联调。

## P0 接口与状态

- GET /auth/login 创建五分钟的一次性登录事务，绑定浏览器。GET /auth/callback 消费事务，验证身份，换发仅含随机标识的 HttpOnly Cookie。禁止在日志里记录回调查询串、Cookie、令牌和密钥。
- GET /api/me 返回当前账号及 CSRF 令牌。匿名或撤销后返回 401。POST /auth/logout 校验来源与 CSRF 并注销本地会话。身份提供方的单点登录会话独立管理。
- 管理员 GET /api/admin/users 支持 q、role、status、page。PATCH /api/admin/users/{id} 携带 version 和 action。approve 批准待审用户，disable 停用，restore 恢复，promote 和 demote 调整角色。操作与审计同事务，版本过期或最后管理员保护返回 409。GET /api/admin/audit-events?user_id=… 查询最近 50 条变更。
- pending → active 后可刷新原会话。disabled 禁止登录，恢复后需重新登录。角色变化使旧会话失效。默认关闭自动审批。部署前确认 issuer、客户端标识、密钥、回调域名、管理员 subject 与数据库连接。

## 每阶段交付顺序

先确定角色、接口、表结构和回滚范围，生成 OpenAPI 类型；前端并行对照桌面与窄屏稿实现页面与异常；联调成功、失败、无权和并发场景；最后执行迁移检查、后端测试与 npm run verify，记录未验证的外部依赖。涉及数据变更时先备份，在预发布环境演练回滚。

## UI 1.2 页面还原（待验证）

- 我的应用：模式筛选、应用卡片、首次使用引导及调试入口已接入；会话与工具统计仍待真实接口。
- 创建应用：独立路由 `/apps/create`、基本信息与接入步骤双栏，移动端单栏；外部语言模型绑定待 P2，暂禁止提交 API 级联创建表单。已有应用管理操作沿用真实接口。
- 应用管理：卡片更多按钮打开管理对话框，支持详情、编辑、启停及删除；复制应用待后端支持。
- 本批状态：待验证。尚未完成四组截图与设计稿逐像素比较，不视为视觉验收通过。

- 应用详情（待验证）：应用切换器、管理与调试入口、六个标签页、快速接入双栏和真实模型模式更新。应用默认值和工具授权仅显示未接入说明，不提供虚假保存操作。模型模式修改仍断开现有会话（实际网关行为），不同于原型示例。同步更新 OIDC 浏览器测试的独立创建与详情导航路径。

- API 密钥管理（待验证）：桌面六列表格、手机卡片、六条分页、名称与前缀搜索、状态筛选、权限详情抽屉；继续复用签发、轮换、吊销与一次性展示的真实接口。额外保留到期状态，MCP 工具授权未接入。新增移动端详情焦点和筛选测试。

- Playground（待验证）：按 UI 1.2 实现通话区、配置折叠、四个记录视图、声波与空状态；保持真实短期票据、Cascade/AURA 语音和文本连接。事件仅显示非增量事件元数据（最多 200 条），性能只展示浏览器测量的连接耗时、通话时长和转写记录数；工具记录、Function 注册、TTFT/TTFA、Stage 瀑布图尚未接入。新增空状态与配置折叠浏览器测试。

- 仪表盘（待验证）：新增 `GET /api/me/dashboard`，管理员仅查看当前 OIDC issuer 内平台数据，普通用户仅查看本人应用及历史连接。支持 UTC 日期（最多 31 日）、应用筛选、小时聚合、搜索和分页；真实统计已授权连接次数、已结束连接时长与接入方式。轮数、Token、首音、连接成功率与历史模式未采集，界面明确标记缺失。保留现有登录默认首页，待仪表盘验收后切换。新增权限隔离、日期范围与聚合浏览器测试；新增接口的 OpenAPI TypeScript 声明仍需通过生成命令同步，当前前端使用本地响应类型。侧栏新增仪表盘入口后，用户页视觉基线可能需要按设计稿复核，不自动覆盖基线。

## 推理服务只读管理（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

## 模型供应商目录（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

凭据由部署者配置在 API 容器环境中，数据库只保存连接引用及 URL，不保存密钥。例如在私有 Compose 环境文件中配置：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

### 内置供应商（待验证）

Console 默认显示硅基流动、DeepSeek、Xinference、vLLM、千问和 MiniMax 六个供应商，复用设计档案的本地品牌图标。它们是未配置的预设入口，并非已创建的数据库记录；管理员保存连接配置时才创建真实供应商。已有同名或常见别名的记录优先，升级不覆盖其地址、模型、启停状态或连接引用。未保存的预设不能导入或绑定模型；删除真实供应商后恢复未配置入口。自定义供应商功能保留。

| 供应商 | 默认 OpenAI 兼容 Base URL |
| --- | --- |
| 硅基流动 | `https://api.siliconflow.cn/v1` |
| DeepSeek | `https://api.deepseek.com` |
| Xinference | `http://127.0.0.1:9997/v1` |
| vLLM | `http://127.0.0.1:8000/v1` |
| 千问（国内百炼） | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| MiniMax（国内） | `https://api.minimaxi.com/v1` |

本地端点为示例，应替换为 Console API 容器可达的实际地址；其他地域、专属域名和私有代理也可以在配置时选择。凭据仍仅由 `OD_PROVIDER_CONNECTIONS` 管理，配置页优先建议同名 slot（siliconflow、deepseek、xinference、vllm、qwen、minimax），否则仅在默认 URL 唯一匹配时建议该 slot，保存前由管理员确认。无新增迁移、OpenAPI 或外部网络权限。模型仍支持 LLM/ASR，目录由真实上游发现或手动登记；不预造模型数量，不假定所有提供商都实现 GET /models。

## MCP 共享目录与应用授权（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

MCP 连接由管理员在控制台登记并加密存储，不再使用部署环境连接槽；详见本文「MCP 管理闭环」。

## MCP Executor 核心（待验证）

新增内部执行模块 `app/mcp_executor.py`，复用 Streamable HTTP 会话传输。只接受网关认证后生成的 Grant，不提供对外工具调用 HTTP 接口。实时读取账号、应用版本、API Key 或浏览器登录会话、应用授权、服务启停与工具白名单。仅为可用授权生成 Function 定义，并返回与实际公布定义相对应的不可变路由快照。执行前、MCP 初始化后发出 tools/call 之前、返回结果之前再次复核路由；过期或变更时拒绝。已发出的外部调用无法通过撤销权限回滚其副作用。限制参数、结果、目录页数与请求时长，错误仅返回原因码和内部请求 ID，不返回原始网络错误。执行结果包含耗时与状态，尚未写入会话追踪数据库。

本批未连接 Realtime relay，不能通过 Console 实际执行云端工具；后续需将上游 function_call 事件与 call_id 绑定，处理客户端 Function 共存、服务端结果所有权、打断、播放确认及续轮。新增模拟 MCP 会话的数据库授权生命周期回归测试；待 CI 验证。

## Realtime MCP 执行链路（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 应用会话默认值（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 响应性能追踪（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 全局审计日志与系统设置（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 全局网关并发与会话保留（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 初始本地超级管理员（待验证）

迁移 0012 增加用户 auth_source 和每 issuer 单个 local_admins 凭据。新部署的 `sh scripts/console.sh init` 生成用户名 admin 和 48 字符随机密码，写入权限 0600 的私有 .env.console，不向终端打印密码；已有 .env.console 不会覆盖，部署者可自行追加 OD_ADMIN_USERNAME 与 OD_ADMIN_PASSWORD（16–256 UTF-8 字节）。两者都空时不创建；只配置一个或格式不符时拒绝初始化。部署脚本在 Alembic upgrade head 后执行 app.local_admin，API startup 同样幂等初始化。数据库仅保存随机盐 scrypt 哈希，不保存密码原文。首次创建后修改环境变量不会自动覆盖密码；清空环境变量也不会删除已创建的本地账号。用户名变更须先显式重置。OIDC 仍需原有部署配置，但本地登录不访问 OIDC 服务，独立登录入口仅在已创建账号时显示。与 OIDC subject 完全隔离，不按姓名或邮箱合并；角色仍为 admin，用户管理显示超级管理员，不允许通过控制台禁用或降级。已有 OIDC 管理员不受影响。

详见 [console/backend/README.md](../console/backend/README.md)。

## Console API 级联应用绑定（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

在私有 .env.console 中配置，例如：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime"}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

## API LLM Stage 官方供应商适配（待验证）

真实推理在 CPU-only `llm-api` 容器中完成，不是 Console 模拟或通用代理的品牌别名。Worker 通过服务端 `provider` 选定协议；每个共享路由可以选择不同供应商。原有不声明 provider 的路由保持 openai 行为。

| provider | 默认 Worker API 根 | 官方协议 |
| --- | --- | --- |
| siliconflow | https://api.siliconflow.cn/v1 | [Chat Completions](https://docs.siliconflow.cn/cn/api-reference/chat-completions/chat-completions) |
| deepseek | https://api.deepseek.com | [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) |
| xinference | http://127.0.0.1:9997/v1 | [Chat API](https://inference.readthedocs.io/en/stable/user_guide/client_api.html) |
| vllm | http://127.0.0.1:8000/v1 | [Chat API](https://docs.vllm.ai/en/stable/serving/online_serving/openai_compatible_server/) |
| qwen | https://dashscope.aliyuncs.com/compatible-mode/v1 | [百炼 Chat API](https://www.alibabacloud.com/help/zh/model-studio/qwen-api-via-openai-chat-completions) |
| minimax | https://api.minimaxi.com/anthropic | [Messages API](https://platform.minimaxi.com/docs/api-reference/text-anthropic-api) |

固定模式：在私有 .env.pipeline 配置 OMNI_LLM_API_PROVIDER、OMNI_LLM_API_MODEL、OMNI_LLM_API_KEY；BASE_URL 可为空以使用默认值。自托管务必改为 Worker 可达的实际地址。云供应商要求 HTTPS 和非空密钥。地域/业务空间 URL 可显式覆盖（千问也支持新的 workspace 专属兼容域名）。MiniMax 使用官方推荐的 Anthropic 协议；若填入国内或国际官方 OpenAI 根 /v1，Worker 将映射到同一域名的 /anthropic，非官方自定义地址则必须明确填写 /anthropic。Console 仍可使用 OpenAI 根做目录发现（若供应商提供 /models），并不负责推理。

共享模式示例（私有文件、占位值须替换；实际模型 ID 需在账号侧可用）：

```dotenv
OMNI_LLM_API_ROUTES='{"ds":{"provider":"deepseek","connection_ref":"deepseek","model":"deepseek-flash","api_key":"<private-key>"},"mm":{"provider":"minimax","connection_ref":"minimax","model":"MiniMax-M3","api_key":"<private-key>"},"local":{"provider":"vllm","connection_ref":"vllm","base_url":"http://router:8099/v1","model":"qwen3.5-9b","api_key":"","enable_thinking":false}}'
```

Console 的 OD_PROVIDER_CONNECTIONS / OD_CASCADE_API_ROUTES 必须仍与实际 route alias、connection_ref 和 model 匹配。Provider 类型和凭据只由 Worker 部署配置决定，不接受浏览器或 Realtime 客户端修改。显式配置的 enable_thinking 可映射到各自支持的参数；模型本身必须支持对应开关。DeepSeek 默认关闭 thinking，明确开启 thinking 时暂不允许工具调用（[官方要求](https://api-docs.deepseek.com/guides/thinking_mode/)跨普通历史轮完整回放 reasoning，而 Native 目前只持久化可见会话内容及当前工具续轮上下文）。MiniMax-M3 默认按官方 Messages 协议关闭 thinking，M2.x 无法关闭；当前工具续轮保存原始有序 thinking/text/tool_use 块和签名，普通跨轮历史仍为可见文本，未承诺跨普通轮完整思考块重放。各家实际工具与流式能力取决于模型及服务端版本。SiliconFlow 不发官方 schema 未列出的 stream_options 或 presence_penalty，仍解析服务端实际 usage。MiniMax 使用 input_tokens/output_tokens，其他使用 prompt_tokens/completion_tokens。未返回的用量不造数。保留原生取消、请求隔离、工具白名单、路由签名和不自动回退的策略。

测试新增官方端点、参数和 SSE 协议 fixture，包括 MiniMax thinking/tool_use/tool_result 续轮；真实账号、GPU 流水线及弱网场景需要部署验收。无新增数据库迁移或客户端配置权限。

## 共享 API LLM Worker：按应用/会话路由（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 推理主机实时监控（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

先本地检查（以共享级联的原生 Stage 为例）：

```sh
python3 scripts/inference-monitor.py --profile cascade_judge_9b --once
```

准备独立监控密钥，保存在权限 0600 的文件，不打印或提交：

```sh
umask 077
mkdir -p "$HOME/.config/omniduplex"
openssl rand -hex 32 > "$HOME/.config/omniduplex/monitor.token"
python3 scripts/inference-monitor.py --profile cascade_judge_9b \
  --token-file "$HOME/.config/omniduplex/monitor.token"
```

详见 [console/backend/README.md](../console/backend/README.md)。

Console 私有 .env.console 中加入与采集器一致的 token：

```dotenv
OD_INFERENCE_MONITORS='{"gpu-node-a":{"service":"cascade-local","profile":"cascade_judge_9b","endpoint":"https://monitor.internal/v1/monitor/snapshot","token":"<random-token>"}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 平台 MCP 调用历史与跨度（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 浏览器首播性能观测（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## OpenAPI HTTP 接口契约同步（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

从项目根目录运行（Python 3.14、Node 24 与 CI 一致，使用已有虚拟环境）：

```sh
python -m pip install -r console/backend/requirements.txt
cd console
npm ci
npm run api:types
npm run api:check
npm run verify
```

详见 [console/backend/README.md](../console/backend/README.md)。

## Console 自有数据库 Trace（待验证）

详见 [docs/CONSOLE.md](../docs/CONSOLE.md)。

详见 [docs/CONSOLE.md](../docs/CONSOLE.md)。

详见 [docs/CONSOLE.md](../docs/CONSOLE.md)。

详见 [docs/CONSOLE.md](../docs/CONSOLE.md)。

详见 [docs/CONSOLE.md](../docs/CONSOLE.md)。

## GPU 历史趋势（待验证）

详见 [docs/INFERENCE_SERVICES.md](../docs/INFERENCE_SERVICES.md)。

详见 [docs/INFERENCE_SERVICES.md](../docs/INFERENCE_SERVICES.md)。

详见 [docs/INFERENCE_SERVICES.md](../docs/INFERENCE_SERVICES.md)。

详见 [docs/CONSOLE.md](../docs/CONSOLE.md)。

## Native Stage 就绪观测第一阶段（待验证）

在固定上游版本的 Native Head API Server 增加内部只读 GET /internal/omniduplex/stage-readiness，分阶段部署启用 OMNI_STAGE_READINESS_ENABLED=1。仅允许直接 loopback 客户端，禁止通过公网反代暴露该路径；不读取日志、不发推理请求、不返回地址、模型凭据、请求 ID 或用户数据。每 Stage 返回已附着客户端数与当前路由候选数，分布式候选须满足上游 UP+attached、未标记不可用、心跳不超过 35 秒；本地 API LLM 仅表示适配器可路由，不证明远端模型可用。warmup_pending 表示启动预热屏障尚未释放，不代表释放后通过实际推理验证。状态为瞬时观测，非容量或全链路 SLA 保证。需重新构建 Native 镜像并协调升级 Head/Stage；旧镜像没有接口。当前仅 Native 接口及 CPU 测试，采集器、Console 页面接入和真实 GPU 多副本恢复验证仍待后续。无需 OTEL 或数据库迁移。

## Native Stage 就绪监控接入 Console（待验证）

升级顺序：Console API/UI → 新 Native 镜像（协调重启）→ 主机采集器。采集器增加可选 --native-readiness，默认关闭；启用后通过当前 Compose 项目唯一 running Head 容器执行固定 Python loopback GET，不使用用户输入构造命令，不读取环境或日志内容（容器内仅使用 OMNI_PORT），不跟随重定向。旧 Head、不匹配、超时、无唯一 Head、无效计数均省略 native_readiness，不影响 Docker/GPU 采集。Console 仅当前管理员可见，过期观测隐藏。页面分别显示附着与可路由 Engine 数、预热屏障和本地适配器状态，不把容器数当 Engine 数，也不保证实际请求成功。无需数据库迁移、OTEL 或外部组件。当前实际 GPU 验证待完成。

## 推理服务历史响应性能（待验证）

服务详情新增历史响应性能面板。管理员接口 GET /api/admin/inference/performance-history 按 service、hours (1/6/24/168) 查询当前身份域历史推理模式对应的 PostgreSQL 响应数据；不访问上游或 OTEL，不新增迁移。按 ended_at 的 UTC 固定桶聚合（5/15/60/360 分钟），窗口精确为最近指定小时，首尾桶可能不完整。TTFT/TTFA 分别仅统计 completed 且有测量值的响应，返回平均、P95、样本数；失败率为 failed/(completed+failed)，无分母时空缺；响应量仅为已留存完成或失败响应计数，0 不代表服务在线或无实际流量。取消、未完成、其他模式、其他 issuer、窗口外记录排除。保留策略删除的数据不会恢复或估算。图表缺失延迟与失败率不连线，时间刻度为浏览器本地时间。新增权限、窗口、聚合及浏览器回归测试。实际生产大数据量查询性能待验证。

## Stage 级 NVIDIA 计算进程显存（待验证）

采集器新增可选 --stage-memory（默认关闭）。在已校验 Compose 项目及 profile 内，使用 docker top 的宿主机 PID 与 /proc/PID/stat starttime 在 NVIDIA compute-apps 查询前后复核容器归属，按服务及物理 GPU 汇总已知 MiB、进程数及未知显存进程数。变化或外部 PID 归入未归属，不把主机剩余显存按比例分摊；未知传感器不补零。原始 PID、UUID、进程名称和命令不对外返回。仅支持宿主机 PID 视图与 NVIDIA 物理 GPU，MIG/不支持的设备、权限不足、超过 16 个运行容器、超时或歧义时省略该可选观测，不影响原有 Docker/GPU 监控。双次 Docker 进程采样不是原子快照，仍存在极短竞争窗口；不支持精确共享分配/MPS 或图形进程归属。Console 分开显示 Stage 已知计算进程显存及未归属进程，60 秒过期隐藏，不宣称等于模型权重、独占显存或实际 GPU 总量。不新增数据库迁移或 Native 镜像改动；先升级 Console API/UI，再更新采集器并启用参数。真实 GPU/PID 命名空间和性能待验证。

## 推理服务当前异常检测（待验证）

Console 服务列表和详情使用现有管理员只读接口的当前快照，检测已配置上游不可达、采集器异常或过期、Docker 采集失败或容器缺失/退出/不健康、预热结束后零可路由副本、物理 GPU 显存水位 >=95%、近 24 小时 TTFA P95 >=2000ms、失败率 >=5%。性能规则分别要求至少 20 个有效 TTFA 样本或 20 个完成/失败响应。快照过期不推断当前故障，缺少监控不代表健康。固定阈值仅为第一版，页面刷新时重新计算；不保存告警事件、不在后台运行规则、不发送通知，无数据库迁移、OTEL 或 Native 修改。后续再做服务端持久化规则、去抖、恢复事件及通知渠道。

## 后台推理告警状态与事件（待验证）

新增迁移 0018，后台告警随 Console API 自动启动，无需额外环境变量，每 60 秒评估一次。固定阈值沿用当前异常检测，连续两次不同有效观测确认触发或恢复，缺失观测中断连续计数但不虚构恢复；按身份域、服务、监控配置及 GPU 身份区分，事务级 advisory lock 防止并行写入。当前活动告警和最近 100 条触发/恢复事件由管理员接口读取；事件保留 30 天，超过 30 天无有效观测的状态清理。多上游 API 模式不推断整体健康。页面显示最后有效观测，配置删除不会伪造恢复。本版未实现可配置阈值、通知渠道、人工确认或后台调度健康心跳；独立采集会增加一次每分钟监控请求。不依赖 OTEL，不需要重建 Native 镜像。

## 推理告警规则配置（待验证）

迁移 0019 新增按身份域与推理服务保存的阈值策略。默认 GPU 95%、TTFA P95 2000ms、失败率 5%、最低有效样本 20、连续确认 2 次；支持管理员设置整数范围 1–100%、1–600000ms、1–100%、1–10000 样本、2–10 次。GET /api/admin/inference/alert-policies 与 PATCH /api/admin/inference/alert-policies/{service} 仅管理员，修改需 CSRF、版本匹配，审计记录前后数值，与后台事务锁串行。未配置使用默认策略，不要求初始化记录。保存后下一轮评估生效，清除未确认计数但不清除活动告警。页面即时检测使用已保存阈值，策略不可读时不猜测数值告警；后台持续运行，无需新增环境变量或重启 Native。不包含规则禁用、通知渠道及逐实例规则。恢复默认值需点击保存。

## 告警引擎健康心跳（待验证）

迁移 0020 保存每身份域最后成功检测时间及本轮观测数量，心跳与告警状态、事件在同一个 PostgreSQL 事务提交。检测异常回滚、并行锁未取得或旧时间戳不更新心跳。管理员告警历史接口同时返回引擎状态：180 秒内成功为 running，超过为 stale，未检测或时间异常为 unknown。UI 明确提示历史告警可能过期；成功心跳只表示规则事务完成，不代表 GPU、Stage 或推理服务健康。无需新增环境变量。不提供 Console 自身完全离线时的外部通知。

## Webhook 告警通知（待验证）

迁移 0021 新增持久化 outbox，与告警触发/恢复事件在同一事务写入，每事件每渠道唯一；不补发历史。部署者通过 OD_ALERT_WEBHOOKS 配置最多 8 个 HTTPS 连接（endpoint、signing_secret 至少 32 字节、services 空数组表示所有服务、critical_only）。不提供客户端 URL 输入；连接及凭据不回传或写入数据库，部署者须限制网络出站访问并信任配置目标。独立 Worker 使用 PostgreSQL SKIP LOCKED 与 60 秒租约，网络调用不持有数据库事务；请求总超时 10 秒、不跟随重定向、不读取响应内容。发送失败最多 5 次（30/120/600/1800 秒退避），408/425/429/5xx 与传输异常重试，其余 HTTP 状态终止；超过 24 小时未发送或目标变更的任务失败，记录保留 30 天。每 Worker 至少间隔 5 秒，不保证多副本全局限流或严格消息顺序。JSON 包含 version、event_id（字符串）、service、subject、rule、severity、transition、created_at；X-OmniDuplex-Timestamp 为 Unix 秒，X-OmniDuplex-Signature 为 sha256=HMAC-SHA256(secret, timestamp + '.' + 原始请求体)，接收端应验证签名、时间窗口及 Idempotency-Key。网络成功但数据库确认失败可能重发，语义为至少一次尝试而非恰好一次送达。管理员只读发送历史与渠道名，不展示地址、密钥或响应正文。暂不提供第三方专用格式、SMTP、UI 渠道编辑或人工重发。无需启用告警引擎环境变量，不依赖 OTEL。

## 机器人渠道与通知偏好（待验证）

OD_ALERT_WEBHOOKS 支持 format: generic（默认）、wecom、dingtalk、feishu。企业微信使用官方机器人 HTTPS URL 的 key；钉钉使用官方机器人 URL 的 access_token 和 signing_secret 动态加签；飞书使用官方机器人 URL 和 signing_secret 动态签名。三种机器人限定官方域名，发送文本消息并校验 JSON 业务返回码（最多 16 KiB），业务拒绝不算发送成功；仅有限已知忙碌/限流码重试。通用格式保持原签名和旧任务身份兼容。机器人任务身份含格式和目标地址，变更格式或目标不转发旧任务。平台实际联调待完成，不支持国际版飞书/Lark 或未经配置的 URL。

迁移 0022 按身份域、渠道名及目标指纹保存启用状态、服务筛选、严重级别筛选及版本。管理员通过 PATCH /api/admin/inference/webhook-channels/{name} 编辑既有服务端渠道，需 CSRF 与版本匹配，操作审计；不接受连接地址或密钥。停用后停止新任务入队，待领取任务遇到停用会终止，已经领取的请求可能仍送达，重新启用不补发终止任务。修改筛选只影响未来事件。渠道凭据仍由部署者维护。无需重启 Native，未新增环境变量。

## Console 托管 API LLM 路由（待验证）

管理员启用已绑定批准连接的 LLM，即可在应用中选择；Gateway 从应用 Key 解析推理模式、模型和会话默认参数，Worker 读取精确配置版本执行官方 API 适配器。一次性配置共享 Head 与单独 resolver token，不再逐模型维护两端环境路由。已有静态路由优先；供应商页显示网关实际可绑定的 LLM，不将目录登记当作在线探测。凭据仍由服务器环境变量管理；浏览器加密凭据录入、单模型凭据、能力探测、余额与引用统计为后续事项。部署详见 [API LLM](API_LLM.md)。公开 schema 和数据库无变更，生产联调待验证。

## MCP 管理闭环（待验证，迁移 0031）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Provider 模型级凭据与应用引用（后端已实现，待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Provider 真实模型探测（后端已实现，待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Provider 工具续轮与 Thinking 探测（待验证，迁移 0034）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Provider 实际用量与账户余额（待验证，迁移 0035）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Managed API ASR：应用级远程识别（待验证，迁移 0036）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## API ASR 性能与 CPU Worker 运维（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## API ASR 独立识别探测与响应无关统计（待验证，迁移 0037）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Provider UI v1.8（用户审核通过，已实现待验证）

本版以 2026-12-15 用户批准的交互稿 OmniDuplex-Provider-Review-v1.8.html 为准，保留 UI 1.2 共享导航、品牌、明暗主题及组件。供应商排序 vLLM、千问、DeepSeek、硅基流动、MiniMax、Xinference。模型目录仅模型 ID、类型、启用小开关、引用应用；无别名、独立凭据、绑定状态、能力测试、模型详情操作列。启停请求保持隐藏的历史 alias、Thinking 与独立凭据，不能因界面精简覆盖。停用有引用的模型先确认。批量添加复用 discover/import；连接配置仅 URL 和 API Key，留空保留原值；不提供清除密钥复选框。无 Provider 用量统计界面，后端接口及数据保留。仅显示已接入官方余额 API 的供应商（DeepSeek）；小图标原位刷新，不弹窗不跳转，不把缺测当零余额。

新增管理员 GET /api/admin/providers/{provider_id}/models/{model_id}/apps?page=1（每页20条，同 issuer、包括停用应用、计数和列表共用引用规则）；非零引用数字弹出带应用名称、图标和类型的列表，点击进入 /apps/{app_id}/model。自己的应用进入原有可编辑模型配置；非本人引用应用通过 GET /api/admin/providers/referenced-apps/{app_id} 读取同 issuer 且仍有 Provider 引用的最小模型配置，只读、不暴露密钥、工具或会话内容，不放宽既有应用写权限。应用绑定变动刷新 Provider 引用数据。应用创建和模型配置支持独立 LLM、ASR（默认本地；远程失败不自动回退），有流水线预览。会话详情呈现独立 ASR 识别尝试及关联响应观测状态，推理运行监控独立显示辅助 CPU Worker，支持原有维护排空后的日志与重启；不混入 GPU Stage 编号。

新增权限、引用列表和只读详情后端测试；浏览器测试覆盖模型开关、确认、引用弹层、导航、余额刷新、ASR 绑定，以及 1440×920 / 390×844 双主题截图。没有新增数据库迁移，不改变既有 Provider API 的隐藏功能。原型文件及截图此前在对话中审核，仓库此次记录批准范围；原历史 UI 1.2 交互稿和其他视觉基线未重写。CI 和生产供应商联调结果待确认。
