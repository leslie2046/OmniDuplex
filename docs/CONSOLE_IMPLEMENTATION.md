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

新增管理员接口 `GET /api/admin/inference/services` 和推理管理侧栏，按当前 OIDC issuer 统计四种模式的应用绑定。仅本地级联与 AURA 2 已有网关路由，API 级联和 MiniCPM-o 标记待接入。对已配置固定上游的 HTTP(S) `/health` 发起两秒超时探测，不跟随重定向、不使用代理、不读取响应正文或返回内部地址。HTTP 200 仅表示健康端点正常，不等同于实际模型就绪；其他 HTTP 状态标记未知，连接失败标记探测失败。无新增数据库迁移。实际 Stage、GPU、活动会话、历史模式、首音及日志仍待运行时观测接口；参考架构明确标注，不提供虚假运行值。公开标识对话框不是 `/v1/models` 接口。新增权限和探测单元测试，待 CI 与实际视觉验收。OpenAPI 类型生成待同步。

## 模型供应商目录（待验证）

迁移 0006 新增 `model_providers` 和 `provider_models`，升级前备份 PostgreSQL。降级至 0005 会删除目录，不影响原有应用、密钥、会话。管理员按当前 OIDC issuer 管理供应商与 LLM/ASR 模型，支持增删改查、启停、版本检查、搜索、分页、目录发现与批量导入。写操作使用现有 CSRF 与审计机制。

凭据由部署者配置在 API 容器环境中，数据库只保存连接引用及 URL，不保存密钥。例如在私有 Compose 环境文件中配置：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
```

实际外部凭据使用私有环境文件并限制其权限，不提交仓库。Console 选择服务端连接；地址必须与该连接完全匹配。未绑定的供应商允许登记元数据，但禁止发起网络请求。目录发现只对已启用且已绑定的供应商执行固定服务端地址的 GET /models，不跟随重定向、不使用代理、限制响应大小与模型数量，不返回上游错误正文或凭据。模型类型由管理员确认，发现成功不代表推理能力测试通过。

接口前缀 `/api/admin/providers`，支持供应商 CRUD、`/{provider_id}/models` 模型 CRUD、`/{provider_id}/discover` 和 `/{provider_id}/import`。API LLM Worker 当前仍按启动环境读取单一模型配置，应用绑定与按会话路由尚未接入；目录启停不会改变现有 Worker 运行状态。独立模型凭据、推理能力验证、余额及引用统计待实现。OpenAPI TypeScript 类型生成及真实视觉验收仍待完成。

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

迁移顺序修正为 AURA 0005 → 供应商 0006 → MCP 0007，消除上一批重复 revision 0005。升级前备份 PostgreSQL；若已手工处理过重复迁移，应先核对实际表结构与版本，不要盲目 stamp。

管理员注册 MCP 服务、发现 Streamable HTTP 工具、维护白名单及启停；普通用户只能为本人应用保存工具选择。新工具默认不开放，新应用默认未授权。停用服务保留选择，取消白名单或删除工具清除关联授权。每个应用最多选择 32 个工具。应用授权更新增加配置版本，沿用当前网关的旧连接断开机制。

MCP 连接由管理员在控制台登记并加密存储，不再使用部署环境连接槽；详见本文「MCP 管理闭环」。

## MCP Executor 核心（待验证）

新增内部执行模块 `app/mcp_executor.py`，复用 Streamable HTTP 会话传输。只接受网关认证后生成的 Grant，不提供对外工具调用 HTTP 接口。实时读取账号、应用版本、API Key 或浏览器登录会话、应用授权、服务启停与工具白名单。仅为可用授权生成 Function 定义，并返回与实际公布定义相对应的不可变路由快照。执行前、MCP 初始化后发出 tools/call 之前、返回结果之前再次复核路由；过期或变更时拒绝。已发出的外部调用无法通过撤销权限回滚其副作用。限制参数、结果、目录页数与请求时长，错误仅返回原因码和内部请求 ID，不返回原始网络错误。执行结果包含耗时与状态，尚未写入会话追踪数据库。

本批未连接 Realtime relay，不能通过 Console 实际执行云端工具；后续需将上游 function_call 事件与 call_id 绑定，处理客户端 Function 共存、服务端结果所有权、打断、播放确认及续轮。新增模拟 MCP 会话的数据库授权生命周期回归测试；待 CI 验证。

## Realtime MCP 执行链路（待验证）

新部署默认启用，已有显式 false 的部署须更新并重新创建 API 容器。对 cascade-local、cascade-api 与 aura 使用现有 Realtime Function Calling 协议；不改变推理服务内部的 MCP 配置，不接受客户端提供的 MCP URL 或凭据。首次 session.update 从应用授权动态加载云端工具 Schema，与客户端 Function 合并（总计最多 32 个，名称重复拒绝连接）；后续修改工具需重连。网关只执行上游产生的已登记云端 call_id，客户端不能伪造其结果。云端与客户端工具混合时由网关负责续轮：等待所有工具结果被上游确认、response.done completed，以及已输出音频的 playback.ack 后自动发出 response.create。中间 response.done 带 `console_mcp_pending: true`；SDK 此时不要自行开启新轮次，Playground 保持等待状态。每个用户轮次最多四次自动续轮；取消、确认的新输入、输出清除与断线取消在途任务。已发出的外部调用无法撤销其副作用。

新增 `console.mcp.completed` 事件，包含 call_id、name、request_id、status、elapsed_ms，仅用于当前连接诊断，不含工具参数/结果；Playground 工具记录最多 200 条，不持久化。执行授权由 Executor 实时复核，变更后的旧工具路由需重连刷新。启用前需在真实 Native Cascade 与 AURA 上验证 Function 事件、混合调用、播放确认及打断。当前测试使用模拟上游和真实 PostgreSQL 授权，不代表实机通过；没有新增数据库迁移。

## 应用会话默认值（待验证）

迁移 0008 为 apps 增加 JSONB 配置字段，已有应用使用空配置，升级前备份 PostgreSQL。新增本人应用 `GET /api/me/apps/{app_id}/defaults` 与 `PATCH /api/me/apps/{app_id}/defaults`，后者接收 `{"version":1,"defaults":{"allow_override":true,"temperature":0.3}}`，完整替换配置（空对象重置）；版本冲突拒绝保存。审计只记应用 ID 和状态，不记提示词内容。UI 按原型呈现系统提示词、采样、音色、打断策略、是否允许客户端覆盖、参数优先级，并增加高级采样、合成语言/提示词、历史轮数、工具轮数及结果等待时间。留空表示不设应用值；0 是有效的 Temperature / history_turns / min_p 等数值。

本地级联与 AURA 使用相同配置表单；AURA 原生字段 max_response_output_tokens、aura_history_turns、aura_max_tool_rounds 在网关做模型相关映射，兼容原有 max_tokens 和 cascade_* 公共别名（同时提供冲突别名则拒绝）。AURA 两个固定惩罚参数不允许在应用默认值中配置，切换至 AURA 时清除不兼容的两项。未接入网关的模式保留兼容配置但不允许编辑或应用。

网关在认证时固定应用版本及默认值，在首次 session.update 注入缺省字段；allow_override=false 时仅锁定已设置字段，对后续热更新同样生效，未设置字段仍由客户端与 Runtime 决定。打断策略与已有 VAD interrupt_response 同步，文本模式 turn_detection=null 保持原样。Playground 读取配置供预览，空提示词继承服务端，不会将 UI 占位值覆盖应用默认值。原有固定连接地址、凭据与工具白名单限制不变；MCP 网关的独立自动续轮上限仍为 4，模型工具轮数配置不会放宽该限制。

当前应用版本变更会关闭旧连接（包括保存默认值），不同于原型的仅影响新会话；本批保留原有鉴权版本机制以避免改变撤权行为。未修改实际模型热更新能力；需要验证真实 Cascade/AURA 的采样和音色。新增 API、模拟上游 WebSocket 和浏览器回归测试，CI 通过后再合并，实际视觉验收和 OpenAPI TypeScript 声明同步仍待完成。

## 响应性能追踪（待验证）

迁移 0009 新增 realtime_responses 表与历史会话的 model、ready_at、trace_enabled 字段。已有记录保留未知值。网关对原生 response.created / response.done 按响应 ID 关联，使用单调时钟，从明确关联的文字提交或 ASR 完成事件至首文本增量/有效 PCM 首包计算 TTFT/TTFA，另记收到轮次结束事件至首音频，不是客户端 E2E 或实际首播。仅明确关联的输入去重统计，不将 MCP 续轮等响应数当作用户轮次数。没有可靠关联、缺失或逆序的时间点返回 null；取消/断线响应标注状态，不纳入已完成响应首音均值。接收上游 metadata.vllm_omni.stage_metrics 的数值白名单，保留请求独立零点，未知 Stage 名称显示编号，禁止把服务端轴和客户端轴强行拼接。真实 Token 来自 response.usage 或已完成且唯一有效的原生 LLM Stage 计数，缺失不估算，累计不等于计费 Token。

每连接有界异步队列（256 条，批次最多 32 条）写数据库，断线尝试最多 5 秒收尾；异常/过载可能丢失观测，日志仅记录丢失数量。采集不逐包写库，不保存音频、转写、提示词、工具参数、原始上游 ID 或凭据。GET /api/me/sessions/{session_id}/responses 分页返回响应性能，管理员仅当前 issuer、普通用户仅本人连接。网关新增 console.performance.response 事件供 Playground 实时展示已结束响应；SDK 应忽略未知扩展事件。仪表盘按连接开始日期/小时聚合，连接成功率仅基于已收到就绪事件或已结束的采集连接；Token 与 TTFA 展示样本数。历史数据不回填。当前未持久化 MCP 独立调用跨度、浏览器首播/播放确认耗时，未引入 OTEL 查询或跨主机时钟对齐；真实模型及长连接压力测试仍待验证。

## 全局审计日志与系统设置（待验证）

迁移 0010 增加 audit_events.result（既有成功变更回填 success）及按 OIDC issuer 隔离的 platform_settings。管理员通过 GET /api/admin/audit 分页搜索操作者、操作代码、资源标识、请求 ID，支持操作类型、成功/拒绝及 UTC 日期筛选（最多 31 天）；原有用户历史 API 保持兼容。资源目标使用已记录的原始标识，用户名称为当前账号名，并非历史快照。仅记录已提交成功的变更和已认证账号访问管理员接口时的角色拒绝（每账号每分钟最多一次）；不是全量访问、失败或安全日志，未认证请求、CSRF 失败、所有业务拒绝不在此批覆盖。审计保留脱敏状态，不保存凭据、提示词或任意站点名称。

GET/PATCH /api/admin/settings 管理站点名称和默认准入，版本冲突返回 409。没有持久化配置时使用 OmniDuplex 和 OD_AUTO_APPROVE，第一次保存后数据库记录优先于环境默认值。OIDC 注册事务按数据库生效策略决定新用户状态；不改变既有账号。管理员确认开启自动准入，实际注册仍需要合法 OIDC 认证。GET /api/branding 仅公开站点名称，登录及工作区读取名称，图标暂固定。部署摘要只返回布尔状态、连接数量和会话有效期，不返回数据库、OIDC、上游 URL 或密钥。全局共享并发限制、日志自动保留/清理、自定义图标仍待开发，当前无无效配置入口。升级前备份数据库；新增侧栏入口与 UI 1.2 的审计列表/抽屉对应，系统设置尚无正式原型页面。原有用户管理截图基线未自动替换，新增侧栏的有意视觉变化需验收。

## 全局网关并发与会话保留（待验证）

迁移 0011 新增 max_sessions、retention_days、lease_until。两项设置默认 0（不限并发 / 不自动删除），在系统设置中版本化保存，旧客户端省略字段保持原值。开启或缩短保留期限需要 confirm_retention=true；变更写入审计。并发限制作用于同一个 OIDC issuer、同一 PostgreSQL 库内所有升级后的 Console API Worker 及 Cascade/AURA 的浏览器和 SDK 连接，不包含绕过网关的直连推理请求。连接授权事务借助原有 PostgreSQL advisory transaction lock 原子检查并发与占位，满载不连接上游、不消费浏览器票据，返回 error.code=capacity_exhausted 和 WebSocket close 1013。降低上限仅阻止新连接，不主动断开现有连接。默认 30 秒租约，每 5 秒续约；仍每秒复核授权，数据库复核失败/超时关闭连接，过期租约禁止恢复。正常断线释放占位，崩溃后有效租约到期即不计入并发，后台标记 lease_expired。过期连接的结束时间是租约截止而非实际断线时间。不是严格 GPU 执行槽位或网络分区下的分布式强 fencing；模型服务仍须设置自身容量。升级时统一停掉旧版本 API Worker，不混跑旧网关。系统设置展示读取时的有效租约数。

API lifespan 后台维护每 Worker 每 60 秒尝试一次（启动时也尝试），同一时刻通过事务锁避免重复处理；单批最多回收 200 条过期租约和删除 200 条到期已结束会话，多个 Worker 可在一分钟内先后处理多个批次。按 ended_at 与 UTC 滚动天数清理，响应性能记录由外键级联删除，历史仪表盘统计会随保留范围减少。旧版未结束且没有租约的记录不自动关闭或删除；当前有效连接、其他 issuer、账号、密钥、审计日志均不删除。启用前备份数据库；修改保留期限无法恢复已删除记录。当前无自动删除审计日志。真实多 Worker 压力、断网及模型并发测试仍需实机验证。

## 初始本地超级管理员（待验证）

迁移 0012 增加用户 auth_source 和每 issuer 单个 local_admins 凭据。新部署的 `sh scripts/console.sh init` 生成用户名 admin 和 48 字符随机密码，写入权限 0600 的私有 .env.console，不向终端打印密码；已有 .env.console 不会覆盖，部署者可自行追加 OD_ADMIN_USERNAME 与 OD_ADMIN_PASSWORD（16–256 UTF-8 字节）。两者都空时不创建；只配置一个或格式不符时拒绝初始化。部署脚本在 Alembic upgrade head 后执行 app.local_admin，API startup 同样幂等初始化。数据库仅保存随机盐 scrypt 哈希，不保存密码原文。首次创建后修改环境变量不会自动覆盖密码；清空环境变量也不会删除已创建的本地账号。用户名变更须先显式重置。OIDC 仍需原有部署配置，但本地登录不访问 OIDC 服务，独立登录入口仅在已创建账号时显示。与 OIDC subject 完全隔离，不按姓名或邮箱合并；角色仍为 admin，用户管理显示超级管理员，不允许通过控制台禁用或降级。已有 OIDC 管理员不受影响。

修改私有 .env.console 中两项变量后，用 `sh scripts/console.sh reset-admin --tag v1` 显式重置（tag 应与实际镜像一致），随后按原部署参数重新 start --skip-build 更新容器环境。命令只在已有本地账号时生效；撤销全部该账号登录会话，原应用 API Key 仍有效，必要时另行吊销。保留部署文件访问权限，不提交、分享或记录密码。失败尝试由数据库统一限频（每 issuer 每分钟最多 8 次有效格式的尝试），未知用户名也计数；可能暂时影响合法应急登录，生产反代建议额外配置可信 IP 限速。登录成功、初始化、重置写脱敏审计，不记录密码或哈希。保护降级：存在本地账号时禁止直接 downgrade 0012，避免身份被误转换为 OIDC；需明确迁移计划。新增真实数据库及浏览器测试，生产 OIDC 故障演练仍待验证。

## Console API 级联应用绑定（待验证）

迁移 0013 增加 apps.provider_model_id 和 realtime_sessions.llm_model。当前阶段沿用每个 API LLM Worker 的启动时固定配置，采用部署者声明的独立 API 级联 Head 路由，不修改 Native Worker 传输或注入运行时外部凭据。一个固定实例对应一个 provider slot + 模型 ID；需要多个模型时使用隔离的独立 API 级联部署（端口、Compose 项目、通信地址、GPU 等隔离）。这不是单个 Worker 按会话动态切换模型。部署者必须核实每个 Head 的实际 Worker 模型及凭据与声明一致，当前未实现远程身份/模型版本认证。

在私有 .env.console 中配置，例如：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime"}}'
```

API Head 需事先按 cascade_judge_api 启动，Worker 使用匹配的 OMNI_LLM_API_*。Console API 与 Head 之间保持私网连通；不得直接暴露未认证 Head。Console 重建 API 容器使环境生效。管理员在供应商目录绑定 internal 连接并启用对应 LLM，普通已启用用户从 GET /api/me/apps/available-api-models 获得不含 URL/凭据的模型选项。应用创建/更新可传 provider_model_id，缺省兼容原有未绑定草稿；实际连接必须绑定有效 LLM。浏览器/SDK 通过 model=cascade-api 或省略 model 接入，网关只转发原生 Qwen/Qwen3-ASR-1.7B 及公开会话参数。禁止客户端覆盖外部模型、URL、凭据或 Top K/Min P/Repetition Penalty（通用远端协议不支持）。模型/供应商停用、删除、版本修改或应用绑定更新使已有连接在鉴权复核时关闭；不自动回退本地或其他模型。供应商管理员修改已绑定记录后新连接使用修改后的有效绑定。历史记录保存配置声明的模型 ID，不代表独立测量出的模型身份。支持会话默认值、全局并发、MCP 原有权限检查及 Playground；实际多模型、远端 SSE、工具续轮和语音压测仍需实机验收。服务页无路由显示未配置，多实例聚合健康暂显示未知，避免以单个 Head 健康代表全体。OpenAPI 类型生成与单 Worker 按会话选模型仍待开发。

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

固定模式：在私有 .env.unified 配置 OMNI_LLM_API_PROVIDER、OMNI_LLM_API_MODEL、OMNI_LLM_API_KEY；BASE_URL 可为空以使用默认值。自托管务必改为 Worker 可达的实际地址。云供应商要求 HTTPS 和非空密钥。地域/业务空间 URL 可显式覆盖（千问也支持新的 workspace 专属兼容域名）。MiniMax 使用官方推荐的 Anthropic 协议；若填入国内或国际官方 OpenAI 根 /v1，Worker 将映射到同一域名的 /anthropic，非官方自定义地址则必须明确填写 /anthropic。Console 仍可使用 OpenAI 根做目录发现（若供应商提供 /models），并不负责推理。

共享模式示例（私有文件、占位值须替换；实际模型 ID 需在账号侧可用）：

```dotenv
OMNI_LLM_API_ROUTES='{"ds":{"provider":"deepseek","connection_ref":"deepseek","model":"deepseek-flash","api_key":"<private-key>"},"mm":{"provider":"minimax","connection_ref":"minimax","model":"MiniMax-M3","api_key":"<private-key>"},"local":{"provider":"vllm","connection_ref":"vllm","base_url":"http://router:8099/v1","model":"qwen3.5-9b","api_key":"","enable_thinking":false}}'
```

Console 的 OD_PROVIDER_CONNECTIONS / OD_CASCADE_API_ROUTES 必须仍与实际 route alias、connection_ref 和 model 匹配。Provider 类型和凭据只由 Worker 部署配置决定，不接受浏览器或 Realtime 客户端修改。显式配置的 enable_thinking 可映射到各自支持的参数；模型本身必须支持对应开关。DeepSeek 默认关闭 thinking，明确开启 thinking 时暂不允许工具调用（[官方要求](https://api-docs.deepseek.com/guides/thinking_mode/)跨普通历史轮完整回放 reasoning，而 Native 目前只持久化可见会话内容及当前工具续轮上下文）。MiniMax-M3 默认按官方 Messages 协议关闭 thinking，M2.x 无法关闭；当前工具续轮保存原始有序 thinking/text/tool_use 块和签名，普通跨轮历史仍为可见文本，未承诺跨普通轮完整思考块重放。各家实际工具与流式能力取决于模型及服务端版本。SiliconFlow 不发官方 schema 未列出的 stream_options 或 presence_penalty，仍解析服务端实际 usage。MiniMax 使用 input_tokens/output_tokens，其他使用 prompt_tokens/completion_tokens。未返回的用量不造数。保留原生取消、请求隔离、工具白名单、路由签名和不自动回退的策略。

测试新增官方端点、参数和 SSE 协议 fixture，包括 MiniMax thinking/tool_use/tool_result 续轮；真实账号、GPU 流水线及弱网场景需要部署验收。无新增数据库迁移或客户端配置权限。

## 共享 API LLM Worker：按应用/会话路由（待验证）

在上一阶段固定实例路由基础上，新增兼容模式，不需要数据库迁移。多个 API 级联模型可以共享同一 Native Head、ASR、Judge、llm-api、Talker 和 Code2Wav。每条会话绑定一个模型，不在正在运行的会话中切换；修改应用绑定后重新连接。Worker 仍通过同一个 Unix Socket 接收请求，每个请求从服务端白名单选定独立的 OpenAI-compatible 配置；不创建新的 GPU stage，不把 API key 或外部 URL 放入用户消息、工具上下文或 Realtime 事件。

部署前生成随机签名密钥（例如 openssl rand -hex 32，保存在私有配置文件中，勿提交或分享）。Console 和 Native Head 使用同一个密钥，Head 不持有 Worker 的供应商密钥。下面的占位值必须替换为真正随机密钥。

Native 私有 .env.unified：
```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_ROUTE_SECRET=<same-random-secret>
OMNI_LLM_API_ROUTES='{"qwen9b":{"connection_ref":"internal","base_url":"http://127.0.0.1:8099/v1","model":"qwen3.5-9b","api_key":""},"qwen4b":{"connection_ref":"internal","base_url":"http://127.0.0.1:8099/v1","model":"qwen3.5-4b","api_key":""}}'
```

Console 私有 .env.console：
```dotenv
OD_CASCADE_API_ROUTE_SECRET=<same-random-secret>
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router.internal:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen9b":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime","worker_route":"qwen9b"},"qwen4b":{"connection_ref":"internal","model_id":"qwen3.5-4b","upstream":"ws://api-head.internal:8090/v1/realtime","worker_route":"qwen4b"}}'
```

示例地址需替换为实际各容器可达的地址；Console 与 Worker 对同一供应商的地址和凭据由部署者分别配置，当前不能自动证明两边实际指向同一服务。Head 默认 loopback 监听，必须经受控私网入口或反代连接，禁止公开 Head；跨主机必须使用受信任的加密通道（wss 或私有加密网络）。双方时钟需同步。配置中最多 16 条路由。相同 Head 的多条路由必须均声明 worker_route，且不能重复别名；原有不含 worker_route 的固定实例方式保留。共享模式的 Head 和 Worker 都需要新镜像，统一升级 Console 后端、Head 和 Worker；不能混跑旧版本。修改白名单需重建/重启 Worker，修改签名密钥需同步更新 Console 和 Head。共享模式下直接 WebUI 无签名凭证，不能生成回复，请使用 Console Playground 或应用 SDK；旧固定模式直连保持原样。

管理员启用目录模型后，用户在应用模型配置中选择；Gateway 鉴权后签发短期 HMAC 凭证（60 秒初始验证窗口，私有传输，不是一次性或通道绑定凭证），客户端不能指定内部路由字段，Head 验证并锁定路由描述，原生请求在文本、ASR/Judge 转接及工具续轮中传递同一描述。Worker 校验别名、供应商 slot 和模型 ID 一致才选择配置；缺失、不匹配或无效时失败，不回退到其他模型。签名密钥不是 API key，凭证的常见原生回显由网关过滤。现有应用版本、模型/供应商权限复核和全局并发租约仍生效。已有会话不因目录配置自动切换到新模型；更新运行环境应结束现有连接。真正的 GPU 阶段容量仍由 Native 控制。

新增 Native API transport CPU CI（真实 Unix Socket、并行路由、取消、签名与 Console/Native 互操作、工具续轮）。完整原生 vLLM-Omni runtime、ASR/Judge/Talker 的实机转接、音频并发及工具续轮需要新镜像及实际部署验证，不能仅凭 CPU CI 标为已完成。

## 推理主机实时监控（待验证）

新增独立只读采集器 `scripts/inference-monitor.py`（Python 3.10+ 标准库），不要求重建 Native 模型镜像或修改推理协议，也无需数据库迁移。支持现有分阶段部署 profile：cascade_judge_9b、cascade_judge_api、aura。MiniCPM-o 暂不支持采集。采集器必须部署在推理主机而不是 Console 容器中，读取本机 Docker Unix socket（需要既有 Docker 读取权限，docker 组等同高权限，不能将 socket 交给 Console）与宿主机 nvidia-smi。默认每 15 秒采样，HTTP 请求只读取最新内存快照，不执行命令、不读取日志/容器环境、不提供重启或控制入口。

先本地检查（以 API 级联为例）：

```sh
python3 scripts/inference-monitor.py --profile cascade_judge_api --once
```

准备独立监控密钥，保存在权限 0600 的文件，不打印或提交：

```sh
umask 077
mkdir -p "$HOME/.config/omniduplex"
openssl rand -hex 32 > "$HOME/.config/omniduplex/monitor.token"
python3 scripts/inference-monitor.py --profile cascade_judge_api \
  --token-file "$HOME/.config/omniduplex/monitor.token"
```

默认 127.0.0.1:8187。实际部署使用 systemd 等进程管理器（ExecStart 使用 Python 及脚本绝对路径、固定 profile 和私有 token 文件绝对路径）。跨主机通过受控 HTTPS 反代暴露唯一 GET /v1/monitor/snapshot，限制来源为 Console API 主机并转发 Authorization。默认不监听公网；不要将 Docker socket、采集器或明文 token 暴露给公网。仅受信任加密私网内才可显式设置 allow_http=true。不同主机需时钟同步。

Console 私有 .env.console 中加入与采集器一致的 token：

```dotenv
OD_INFERENCE_MONITORS='{"gpu-node-a":{"service":"cascade-api","profile":"cascade_judge_api","endpoint":"https://monitor.internal/v1/monitor/snapshot","token":"<random-token>"}}'
```

service/profile 对应关系：cascade-local/cascade_judge_9b、cascade-api/cascade_judge_api、aura/aura。可配置最多 8 个独立采集器，不接受重复 endpoint。重建 Console API 容器使配置生效；无配置时保持原有健康检查。采集器必须匹配真实部署（默认项目 omniduplex-stages，可用 --project 指定合法 Compose 项目）。若运行了其他 profile，明确显示不匹配；不把该部署当作目标实例。

仅管理员可 GET /api/admin/inference/runtime，固定部署端点并行读取（3 秒总超时/端点，64 KiB 响应上限，禁用代理与重定向，严格响应校验；不会返回 URL、token、容器环境或命令）。页面每 30 秒刷新，超过 120 秒的采样不显示为实时值。Docker 状态与 GPU 采集状态独立，缺失、退出、无健康检查、认证失败、过期、不匹配均明确区分。容器运行不等于模型加载/原生 membership 就绪，Head 与 Stage 按实际容器及副本显示；阶段计数包含 Head，所有副本 running 才计入，不代表健康。GPU 为主机级物理设备采样（MiB、利用率、温度、功耗），包含其他进程，N/A 显示空，不跨实例累加，也不推断每 Stage 显存。支持多个采集器按实例分别查看。

推理服务列表新增当前 issuer 的有效网关租约数量、过去滚动 24 小时已完成响应的 TTFA 均值/P95（仅有样本时）、已完成或失败响应的失败率（不含取消和未完成，非全量 HTTP/连接失败率）。旧未采集记录不推算，历史清理会影响统计。暂无逐时趋势、GPU 历史、每 Stage 实际加载模型/成员注册、进程级 GPU 归属、日志和远程维护动作。GPU 厂商扩展（昇腾等）待后续。测试使用模拟 Docker/nvidia-smi 数据和真实本地 HTTP 采集端点、PostgreSQL 指标、桌面/移动端回归；真实 GPU、跨主机部署与原生就绪语义仍需实机验证。

## 平台 MCP 调用历史与跨度（待验证）

迁移 0014 新增 realtime_mcp_calls 及 realtime_sessions.mcp_trace_enabled。仅记录 OD_MCP_EXECUTOR_ENABLED=true 时、实际由 Console 网关拥有且发起的上游 Function/MCP 调用；原生推理服务的直接 MCP、客户端自有 Function、目录发现请求不纳入这一口径。历史连接不回填，也不把未采集视为 0 次工具调用。无需修改 Native 推理镜像或新增环境变量。

完整函数参数事件触发调用任务时生成内部请求 ID（与 console.mcp.completed.request_id 一致），记录开始时间、工具公开名称、目录服务/工具 ID、连接 ID、与同一会话响应关联的 SHA-256 ID。排队耗时从任务创建至获得每连接执行信号量；执行耗时包含鉴权复核、MCP 初始化、远端调用与结果校验，不等同于纯网络/工具执行耗时；总耗时从任务创建到本地执行器终态，使用单调时钟，开始/结束时间用 UTC。取消排队任务没有执行耗时。执行器成功与否独立于之后的结果转发/模型接受状态，取消不能撤回已派发外部副作用。进程崩溃、队列溢出或数据库异常可能缺少终态；pending 显示未记录结束，不推断正在运行或失败。无终态不补估算值。

复用既有每连接异步有界性能写入队列，启动与终态以请求 ID 幂等 upsert，晚到的初始记录不会覆盖终态；不在音频转发路径同步写库。断开时先关闭 MCP 任务并记录取消，再 flush 性能队列（原有 5 秒上限）。保留策略删除会话时，MCP 记录与响应记录一起外键级联删除；不写审计事件，不存工具参数、结果、文本、音频、原始上游 call_id/response_id、服务地址、密钥或异常正文。采集失败不作为通话失败；这是尽力而为的观测数据而非事务级安全审计。

GET /api/me/sessions/{session_id}/mcp-calls?page=1 每页 10 条，当前 issuer 的管理员可查该域会话，普通已启用用户只可查本人会话；未知/越权会话返回 404，未批准用户 403。原有 responses 接口新增 mcp_trace_enabled；应用会话日志和仪表盘详情通过同一响应组件按此标志展示平台 MCP 调用、状态及排队/执行/总耗时。通过请求 ID 可关联 Playground 实时记录，通过响应关联 ID 可关联响应性能。不记录真实工具输入/输出，不跨续轮强行对齐时间轴。原有无采集标志的历史会话不请求 MCP 记录。

测试覆盖 Cascade/AURA 混合客户端 Function 与平台 MCP 的真实网关模拟、请求 ID 和响应关联、排队与执行中取消、终态幂等、权限与跨 issuer 隔离、分页、旧会话和保留清理；桌面/移动端浏览器断言。真实远端 MCP 服务、多轮音频打断、持久化负载及 Native Stage 成员就绪接口仍待实机验证；本次没有根据 Docker 容器状态推断模型就绪。

## 浏览器首播性能观测（待验证）

迁移 0015 为 realtime_responses 增加三个可空整数列。Console Playground 语音模式使用 Web Audio 的 AudioContext.getOutputTimestamp()，对输出设备时钟越过首段 AudioBufferSourceNode 计划开始点的样本，在同一 performance.now() 单调时钟域内推算首播时刻。指标为首音频包（浏览器收到 WebSocket 消息）→ 首播、ASR 完成事件（浏览器收到）→ 首播、轮次结束事件（浏览器收到）→ 首播。后两项必须通过明确 input_item_id / realtime_item_id 与响应关联，不使用“最近一轮”等推测；不使用播放段结束 ACK、网关 TTFA 或仅计划播放时间充当实际测量。输出设备时间戳本身是浏览器估计的播放位置，不等于扬声器麦克风回采或听觉感知；设备、系统缓冲、静音等仍影响真实可听延迟。时钟不支持、样本过期/不一致、挂起、首播确认前打断或连接结束时缺失，不填 0 或估计值。

实时性能保留本次本地观测，即使旧网关不支持上报。新版网关仅在浏览器连接上、观测到该响应有效音频包及终态后，通过 console.performance.response 的 playback_response_id 字段告知浏览器关联机会。浏览器以 salted response_ref 提交 console.performance.playback，三个数值字段按 0–120000 ms 整数校验、未关联锚点保持 null。每个有资格响应最多接受一条，拒绝未知、重复或无效记录，不转发 Native / MCP，也不开放给 Bearer SDK；非法可选浏览器样本忽略，不影响语音交互。已有响应异步写库队列按 session_id + response_ref 更新，终态先插入再更新，无新同步数据库调用；断线、队列溢出或旧网关可能只保留本地测量，历史缺失不代表无声。仅持久化数值与原有响应引用，保留策略沿用响应记录级联清理，不存音频、原始输入/响应 ID 或额外设备信息。浏览器上报可由客户端伪造，明确作为客户端观测，不用于服务端 TTFA/P95、计费或可信 SLO。会话详情与 Playground 分别展示客户端指标，网关 TTFA 与 Stage 瀑布图保持原有口径和独立时间轴。

新增 Cascade/AURA 模拟上游网关测试，覆盖绑定响应、未知及重复上报、未关联锚点、SDK 拒绝和数据库读取；浏览器自动化用确定性输出时钟测试首播、首播前打断、不支持时间戳和会话详情。无需重新构建 Native 推理镜像，Console 后端与前端应同时升级。真实物理扬声器延迟、不同浏览器/操作系统的输出时间戳准确度以及真实语音并发仍需实机验证。原生 Stage 成员注册和模型就绪状态仍待开发，不以容器状态替代。

## OpenAPI HTTP 接口契约同步（待验证）

Console 的 HTTP DTO 以 FastAPI 实际路由与 Pydantic 模型为源，不再手工维护供应商、MCP、仪表盘、推理监控、平台设置、审计、响应历史和会话默认值的重复结构。补齐品牌、本地登录状态、可选 API 模型的响应声明；本地登录请求沿用 4 KiB 有界读取与通用错误响应，通过同一个严格模型约束实际输入并描述 OpenAPI 请求体；OIDC 跳转契约明确 303。前端由 `src/api-contract.ts` 按接口路径/方法推导 JSON 响应和请求体类型（避免同名 Catalog 歧义），关键表单 payload 编译期检查。WebSocket 事件仍单独维护；实时响应允许晚到的浏览器测量字段缺失。不是运行时 JSON 校验或完整客户端 SDK，也不承诺 OpenAPI 表达全部动态授权、业务规则和错误分支。

从项目根目录运行（Python 3.14、Node 24 与 CI 一致，使用已有虚拟环境）：

```sh
python -m pip install -r console/backend/requirements.txt
cd console
npm ci
npm run api:types
npm run api:check
npm run verify
```

离线导出模块 `console/backend/app/export_openapi.py` 只构造应用及 OpenAPI schema，不执行 FastAPI lifespan、不连接数据库、不访问 OIDC、不读取部署环境变量与 .env。生成器使用锁定的 openapi-typescript 版本及后端 Pydantic 版本，按固定顺序输出 `src/api.d.ts`；勿手改生成文件。Windows/Unix 换行归一后精确比对。修改 HTTP 接口后重新生成并与接口修改一起提交；CI access 先执行 `npm run api:check`，若文件缺失、过期或生成失败则失败，且不自动改源码。生成不需要 PostgreSQL，但后端完整验收仍需要测试数据库。保留原有 TypeScript 构建、Playwright、视觉回归、迁移及权限检查。没有数据库迁移，也没有 Native 镜像变更。完整运行时协议和真实部署仍需按原有验收流程测试。

## Console 自有数据库 Trace（待验证）

架构约定：Console 的会话、响应性能、Token、MCP 调用、客户端首播和内部 Trace 由自身 PostgreSQL 保存和查询，不依赖 Collector、Tempo、Jaeger、Grafana 或其采样率。Native Head 的 OTEL 导出保持可选（OMNI_OTEL_ENABLED 默认 0；启用时使用标准 OTLP 向用户配置的 Collector 导出）。外部遥测与 Console 数据生命周期相互独立，不从外部 Trace 存储回读或导入，不新增 OD_TRACE_QUERY。主机 GPU/容器即时状态仍由私有只读采集器读取，历史 GPU 时序数据尚待持久化。

迁移 0016 在 realtime_responses 新增可空 trace_detail JSONB，沿用现有异步有界队列、响应关联 ID、租户权限和会话保留策略。每条已结束/停止观测的响应保存网关单调时钟事件（最早明确关联事件为零点：输入提交或 ASR 完成、轮次结束、响应创建、首文本、首音频、响应观测结束），缺失不补零。浏览器首播和网关原有 TTFT/TTFA 保持独立口径。

新 Native 镜像通过 guarded patch 在现有 vllm_omni 元数据中增加 omniduplex_request_trace，仅包含 SHA-256 原生请求引用和该 model_result 自身的数值 Stage 快照（不是上游 response 聚合快照）。不需要初始化 OTEL，不引用真实 Trace ID，不发送原始请求 ID 或文本、音频、凭据。Console 将引用再次按会话哈希，按响应内明确请求关联分组，最多 8 个请求、每请求最多 32 个 Stage；保留首值及后续观测，超过上限显式标记。每个请求时间轴独立，未收到终态/完成边界不补齐。Native 旧镜像没有独立请求引用时仍展示兼容响应汇总，明确不能保证同一请求零点。旧数据库记录 trace_detail=NULL，仍显示原有指标，不回填时间轴。多原生请求且无完整 response.usage 时不将单请求 Token 当整条响应 Token 数。

历史响应接口返回 trace_detail；GET /api/me/sessions/{session_id}/mcp-calls 可选 response_ref 过滤且先核对会话与响应归属，原分页不变。会话详情展示网关时间轴、独立原生请求瀑布图、已有浏览器首播，并按需展开响应关联 MCP（各调用独立计时，不强行对齐多个时钟）；Playground 同时使用网关实时观测。所有历史读取均来自 PostgreSQL，不需要外部遥测后端。原生请求没有对外响应或没有元数据的 Stage 不在此响应 Trace 中，不能将本功能视为全量 OTLP Span 采集器。采集失败/进程崩溃可能缺失观测，继续沿用现有尽力而为写入与保留清理。

Console API/UI 升级后即支持网关时间轴与关联工具历史；要使用新的原生独立请求轴，还需构建新 Native 镜像并按原生阶段协调流程升级。测试覆盖 OTEL 关闭时原生元数据、guarded patch、多个独立请求、数据库权限/历史兼容、响应关联工具查询和移动端。实际 pinned Native 构建与真实语音链路仍需实机验证。

## GPU 历史趋势（待验证）

Console API 在 lifespan 启动后台采集，每约 60 秒读取已有 OD_INFERENCE_MONITORS 私有采集器快照，不依赖浏览器打开、OTEL、Prometheus 或额外服务。迁移 0017 新增 gpu_history_samples，按身份域、监控实例配置指纹与 UTC 分钟去重，每主机每分钟最多一份快照，重复/并发写入保留同一分钟较新的实际采样。失败、超时、过期、无设备引用的快照不写入，不使用上次值或补零。传感器 N/A 保留 null。只存有稳定设备引用的物理 GPU 指标（显存总量/占用、利用率、温度、功耗、当时 index/name），不存容器环境、进程信息、凭据或原始硬件 UUID。每个配置实例最多 64 GPU，最多 8 个监控实例；固定 7 天保留，后台每次最多删除 1000 个本身份域过期快照，与会话留存设置独立。多 API worker 可并行探测，写入/清理由 PostgreSQL try-lock 与 UPSERT 去重，不阻塞实时音频链路。

升级时先升级 Console API/UI 及数据库，再在各推理主机更新并重启 scripts/inference-monitor.py（只读采集脚本，不需要重建/重启模型 Stage）。采集器新增 nvidia-smi uuid 查询，对物理 UUID 做 SHA-256 得到 device_ref，避免 GPU index 变化或两张同型号卡混淆。旧采集器仍能在新版 Console 实时展示 GPU，但不能产生稳定设备历史；新采集器的额外字段可能不被旧版严格校验的 Console 接受，因此按上述升级顺序。监控地址/profile/ID 变化会产生新配置指纹；仅 token 轮换不丢历史。若同一地址实际更换物理卡，以设备引用区分，不跨主机或同名卡合并。

默认启用（只有配置采集器才有采样）；可在 .env.console 设置 OD_GPU_HISTORY_ENABLED=false 并重建 API 容器，关闭新采集、保留已有历史到七天自然过期。清理仍运行。未配置、采集不可用、旧脚本、无有效观测均不会产生虚假数据。历史查询不访问采集器。

管理员可在推理服务详情的每个监控实例展开 GPU 历史趋势，即使该实例当前不可达仍可读取 PostgreSQL。支持最近 1/6/24 小时（分钟原始快照）及 7 天（每五分钟最后一条真实样本，不是均值/峰值）；返回设备选项、四类指标、实际采样时间与最新值/样本范围。查询接口 GET /api/admin/inference/gpu-history?monitor_id=host-a&hours=6&device_ref=...，仅当前身份域管理员及部署中已配置的监控实例，选项优先显示范围内最近存储的 GPU 快照，并补充近期历史设备（最多查询 128 个不同设备引用）；同名同 index 设备显示引用前缀，显式选择更早的设备仍可查询其历史。图表横轴显示浏览器本地时间；没有配置的实例不对外暴露旧数据。图表不跨缺失采样桶或 N/A 连线。即时监控与历史值明确区分。这里是主机级物理 GPU 数据，不代表单 Stage 显存归属或模型就绪状态。实际 L20/A100/H100 与长时间负载/容量需部署验证。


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

迁移 0031 继承 Provider 凭据迁移 0030。控制台 PostgreSQL 为 MCP 配置的唯一数据源：完整 Endpoint（包括 query token）与 Authorization 作为一个连接对象，使用现有 issuer 私钥卷、RSA-OAEP 和 AES-GCM 加密存储，密文绑定独立 MCP 服务 ID。数据库另存主机及是否配置 Authorization 等摘要，管理接口不回显完整 URL 或凭据。私钥不可随意删除，需与数据库分别备份并匹配恢复。已有密文而私钥丢失时拒绝解密或生成替代私钥。环境变量 OD_MCP_CONNECTIONS 不再读取。旧连接槽在数据库中没有原 URL，迁移会停用旧服务并清理工具目录、授权；升级后在页面重新填写、启用、发现、开放并授权。降级不会恢复旧槽或把私有服务变成全局服务。

管理员可在「MCP → 注册 MCP 服务」登记 HTTP(S) Streamable HTTP 连接，填写可选 Authorization；支持 query token。共享范围可选全局或同一身份域内指定的已启用用户。仅可信管理员可注册或修改连接，普通用户只能为自己的应用授权全局及本人私有工具，不向普通用户开放任意网络地址。更换地址时须明确替换或清除原 Authorization；修改地址、凭据、前缀清除旧目录和授权，改变共享范围清除旧应用授权。工具默认不开放，新应用默认无授权，应用最多 32 个工具。运行时按服务版本、用户、应用、API Key/登录会话和工具授权复核后解密执行，客户端不提供服务地址和凭据。

在 MCP 卡片选择「Schema / 测试」，先读取真实 Schema，再提供 JSON 对象参数并明确确认，实际调用远程工具。测试可能产生外部副作用，不会自动重试；请求、结果状态及目标 ID 写入审计，参数/结果正文不入审计，诊断结果有大小与时间上限，对已配置凭据执行尽力脱敏。管理员必须使用无敏感信息的测试数据。服务和单工具展示引用应用数，应用卡片展示已授权且目录可用的工具数，密钥详情显示继承的工具；这些计数不等同于在线健康检查或实际调用成功数。

连接不跟随重定向、不使用环境代理；支持内网是可信管理员的部署边界，而非 SSRF 沙箱，生产网络应限制 Console 出口到已批准 MCP 服务，禁止访问云元数据和敏感管理端点。OD_MCP_EXECUTOR_ENABLED 仅保留为可选全局紧急停用开关，新部署默认开启；已有显式 false 的环境需删除或更新并重建 Console API。独立 Native/WebUI MCP 配置不受 Console 管理。更新需升级 Console API/Web 与数据库，不需要重启推理模型。CI、视觉验收与真实远程 MCP/Native 联调待验证。

## Provider 模型级凭据与应用引用（后端已实现，待验证）

迁移 0032 增加 provider_models.credential_ciphertext 和 apps.provider_model_id 索引。现有供应商级 API Key 保持兼容；模型可选独立密钥，优先级为模型密钥 > 供应商密钥，未设置独立密钥时继承供应商。自托管无密钥仍可用。云供应商无全局密钥时，仅有模型独立密钥的 LLM 可走动态 API Head；供应商级发现仍要求供应商级凭据。模型配置接口 POST /api/admin/providers/{provider_id}/models 和 PATCH /api/admin/providers/{provider_id}/models/{model_id} 支持仅写 api_key（省略/null 保留，空串清除并恢复继承），不返回明文；旧部署连接槽不接受模型密钥。供应商 URL 改变前必须清除所有独立模型密钥，避免旧凭据被转发到新地址；变更模型 ID/类型时显式替换或清除原独立密钥。

密文绑定 issuer、provider ID 与 model 目录 ID；沿用既有 RSA-OAEP + AES-GCM 及私钥卷，Provider、模型与 MCP 统一检查已有密文并串行化初始化，已有密文而私钥缺失时不再生成替代私钥。Gateway 路由证明绑定供应商及模型版本、上游标识与密文，单模型轮换使旧描述符和会话失效，不回退到供应商密钥；兄弟模型不受单模型轮换影响。Native API LLM Stage 仍使用各官方 API，客户端不持有上游凭据。

供应商目录返回 app_count，单模型返回 app_count 与 credential_source；计数为当前身份域所有引用该模型的 API 级联应用（含停用），不代表实时健康或在线会话。被引用的模型不能删除，须先解绑/删除引用应用。降级 0032 会停用使用独立凭据的模型，不会默默切换为供应商密钥。ASR 目录可保存凭据，但不因此宣称已接通实时 ASR。

本次只实现后端、API 类型与回归测试，不修改 UI 布局、组件、交互和视觉基线。模型密钥编辑、引用展示、实际推理测试等新增 UI 需先按 AGENTS.md 提交原型稿并获得明确批准。独立的模型真实推理探测与生产联调仍待开发/验证。

## Provider 真实模型探测（后端已实现，待验证）

迁移 0033 持久化每个模型、每种探测模式的最新结果，记录模型/供应商版本、时间、状态和耗时，不保存测试 prompt、生成正文、工具参数、原始错误或凭据。管理员通过 GET/POST /api/admin/providers/{provider_id}/models/{model_id}/probes 查询或发起探测。POST 仅接受 {id: 32位小写十六进制请求标识, mode: "text" 或 "function", confirm: true}。不接受用户自定义 URL、模型、工具或 prompt。

实际调用路径为 Console → 已部署的动态 API Head → Native API LLM Stage → 官方供应商 API，沿用生产路由签名、私有凭据解析及官方协议适配器，不在 Console 复制推理客户端。仅支持已启用且具备动态路由的 LLM；旧固定路由、ASR 和未配置模型不在本次探测范围。

text 模式验证实际文本生成是否返回随机标识；function 模式验证实际生成一个名称及 JSON 参数正确的结构化工具调用，不执行外部工具、不继续下一轮。它是观测到的单次能力证据，不是永久兼容性认证；Thinking、工具结果续轮和 ASR 仍需单独验证。first_output_ms 为文本首输出或已验证函数参数完成的耗时，包含 Native 路径开销，不是纯供应商 TTFT。结果不可用、超时、错误和路由变更分别记录，不伪造成功。

为避免管理探测抢占生产会话，发起前须显式暂停 cascade-api 接入（现有维护接口），等待该服务的 Gateway 活跃租约归零；部署者还需阻止绕过 Gateway 的直连流量。与 Native 探测、Stage 操作、滚动任务共用数据库排他保护，探测期间禁止恢复接入、相关模型/供应商配置变更或删除。请求限时 30 秒，同身份域 30 秒冷却，进程中断保留限时保护并显示 unknown。最新相同请求 ID 不重复发起；路由/密钥/版本变化后旧结果显示 stale。探测完成不自动恢复接入，也不自动改变模型可用状态。

本次只实现后端、迁移、HTTP 契约及模拟 Native WebSocket/数据库回归测试。未修改任何 UI，后续先提供设计稿并取得明确批准。待 CI、部署迁移及真实供应商/Native Stage 联调；模拟测试不能代替实机生成验收。

## Provider 工具续轮与 Thinking 探测（待验证，迁移 0034）

模型目录新增可空布尔 enable_thinking，管理员通过现有模型创建/编辑 API 设置；省略保留原值，显式 null 恢复官方适配器默认行为，true/false 请求启用/禁用。字段仅适用于托管 LLM，不允许 ASR 或旧固定连接槽设置。运行时使用原有 API LLM Stage 官方协议字段转换，路由签名绑定模型版本及开关，客户端应用 API Key 不持有上游配置。模型开关变化使旧路由及测试结果失效。DeepSeek 的 thinking + tools 仍受现有历史重放约束，不支持时明确拒绝，不暗中关闭 Thinking；其他模型是否实际支持需探测。

原有 text 和 function 模式保留。新增 tool_loop：验证一个预置 Function Call 及参数，返回本地生成的不可预知随机结果，仅在相同 call_id 的工具结果被 Native 确认后发起第二轮，验证模型消费结果并输出正确标识。限制为一个工具、一轮续调，不执行外部工具/MCP，不写入参数或正文。保留原有维护排空、请求确认、超时、冷却、幂等和版本绑定规则。

新增 thinking 模式：必须先在模型目录明确启用 Thinking。使用合成算术问题，检查最终答案及当前请求的实际 Provider 协议证据。现有 OpenAI-compatible SSE 的非空 reasoning_content 或 MiniMax 的 thinking/redacted_thinking block 被转换为终态布尔 reasoning_observed，通过 API Worker、Native API Stage、请求级 trace metadata 传递，诊断不暴露思考正文或原始供应商响应；现有工具续轮所需的内部协议上下文不改变。只有答案正确且收到该请求的 true 证据才标记通过；false 为本次未观测，缺少证据为 unknown（含尚未升级的 Native）。这不是对所有模型或任务的永久能力承诺，也不验证隐藏推理过程本身。模型探测结果仍只持久化状态、版本及耗时。

此次需要 Console 迁移 0034，并使用一致版本的 Native Head 和 API LLM Worker 以识别新增的终态证据字段；建议在维护窗口更新，不混用新旧内部 Worker 协议。无任何 UI 页面、布局、交互或视觉基线修改；后续 UI 须先提交原型并获批准。CPU 协议、请求 trace、版本隔离和模拟 Realtime 续轮测试已编写，真实 Provider / Native 环境端到端验收仍待完成。

## Provider 实际用量与账户余额（待验证，迁移 0035）

迁移 0035 为 RealtimeSession 增加历史 provider_id / provider_model_id，创建 provider_usage_samples 请求级用量表；模型名称使用会话固定的 llm_model，不按当前应用配置反推历史，也不对旧记录猜测归属。Native API LLM Stage 在成功收到终止原因时标记远程请求完成，只传递供应商实际返回的 input/output token 数值（两项有效才计量）；缺失保留 null。Gateway 按会话及 Native request_ref 去重，PostgreSQL 唯一键防止重复写入。一次用户回复中的工具续轮等多个远程请求分别计数，同一请求的重复事件不重复计数。仅使用上游请求级快照，不采信客户端、聚合 response usage、重分词或 Native 本地估算。中断、失败、未收到终态、直连、管理员独立探测、旧版本未上报及写入失败的调用可能未计入；统计是本系统观察到的用量，不是完整供应商账单。无测量返回 null，不能按 0 token 或零费用解释。用量记录随原会话保留策略清理。此处未计算价格、缓存折扣或实际费用。

管理员 GET /api/admin/providers/{provider_id}/usage 支持 UTC 日期 start/end（含首尾，最长 31 天，默认当天）、历史 model_id（目录 ID）、app_id、key_id 筛选，返回会话数、观察到的完成请求数、有效用量请求数、缺失用量数、输入/输出 token 及按模型目录 ID 和历史上游模型名分组的明细。仅同一 issuer 可查，普通用户不可读取跨应用 Provider 用量。

GET /api/admin/providers/{provider_id}/balance 可选 model_id 查询独立模型密钥所对应的账户，否则查询 Provider 默认密钥；模型无独立密钥时继承 Provider 密钥。DeepSeek 使用官方只读 GET https://api.deepseek.com/user/balance（https://api-docs.deepseek.com/api/get-user-balance/），保留币种、总余额、赠金、充值余额及是否可调用，不聚合不同账户余额。固定官方地址，不跟随重定向，超时及限长，不持久化余额或原始响应，凭据轮换后旧查询结果标为 stale；只有管理员可发起。其他供应商返回 unsupported，不猜测私有接口：硅基流动于 2026-08-14 停止旧 /user/info（https://docs.siliconflow.cn/docs/release-notes/overview?release=api-service-adjustment-userinfo-endpoint-deprecation）；千问相关云账务需要独立的 RAM 授权（https://www.alibabacloud.com/help/en/user-center/developer-reference/api-bssopenapi-2017-12-14-queryaccountbalance）；未确认 MiniMax 的标准推理 Key 账户余额 API；vLLM/Xinference 自托管无统一云余额。余额不是模型可用性探测。

需先升级数据库及 Console，再同步升级 Native Head 以采集新增请求级标记；现有 API LLM Worker 保持官方推理适配器。未改 UI 页面、组件、布局、交互或视觉基线。新增界面仍需原型审核。回归测试覆盖请求去重、缺失用量、历史模型归属、租户隔离、会话清理、官方余额请求契约、模型凭据继承/隔离和轮换；真实供应商及部署验收待完成。

## Managed API ASR：应用级远程识别（待验证，迁移 0036）

新增 apps.asr_model_id（可空）及索引。仅托管的 cascade-api 应用可绑定启用的 ASR 目录模型；GET /api/me/apps/available-api-asr-models 返回可选择的模型，AppInput/AppEdit/AppView 返回/接受 asr_model_id。旧客户端省略字段保留绑定；显式 null 恢复本地 ASR，切换流水线清除不兼容绑定。模型引用统计含 ASR，Provider 计数按应用去重；禁止删除或改变已引用模型的 kind。降级 0036 停用远程 ASR 应用，防止无意切换本地识别。

运行时：客户端只持有 Application API Key。Gateway 固定 LLM 与 ASR 两个独立目录绑定和版本；每次 session.update 附加独立的短期签名 ASR proof，Native Head 验签并将绑定固定在该会话内。Gateway 等待 Native 从真实 runtime_config 返回匹配的内部 ASR 路由确认后才放行其他输入；旧版 Head 或错误配置拒绝会话，不会偷偷走本地 ASR。Proof 和确认字段不返回给客户端。密钥轮换、停用和版本变化使旧绑定/会话失效。

ASR Worker 独立 CPU 容器 asr-api，使用内部 Unix socket，独立私有解析接口 /internal/omniduplex/api-asr/resolve（不进入公开 OpenAPI、公开 nginx 不转发）及独立 resolver token；复用 Provider/Model 数据库加密凭据，模型密钥优先，无明文客户端配置。每个语音轮次重新解析精确版本。首版适配 SiliconFlow、vLLM、Xinference 的官方 multipart /audio/transcriptions；千问实时协议、MiniMax 未接入，DeepSeek 不在 ASR 支持范围。目录类型 asr 不是模型真实能力认证。

Native 在提交已归一化的 16kHz 单声道 float32 PCM 时执行整段识别，Worker 转换为 PCM16 WAV（最多 30 秒），调用供应商官方 ASR API（15 秒请求上限、最大 4 个并发、限长、无重定向/自动重试、不读取环境代理）；结果接既有 Response Judge → API LLM → TTS。文本轮次不调用 ASR。远程失败或空结果不回退本地 ASR；会话 epoch 改变、关闭或配置失效不得提交迟到结果；Worker 取消断开的内部请求。远程识别不是流式识别，本地 ASR 仍需运行以服务未绑定的应用，不承诺减少显存。现有 Stage0 GPU ASR 耗时统计不代表远程识别耗时，远程阶段端到端计时/ASR 探测及实机语音测试仍待完成。选择远程 ASR 意味着应用提交的语音发送给所配置的服务，供应商数据政策另行适用。

部署须先迁移 Console、升级匹配的 Native 镜像并排空服务。Console 配置 OD_API_ASR_ENABLED=true、OD_API_ASR_RESOLVE_TOKEN（随机 32-256 字符，与 LLM resolver token / route secret 不同），保留原 dynamic API Head 设置。同主机使用 --provider-resolver-host，私有 resolver 路径为 /internal/omniduplex/api-asr/resolve。Native .env.unified 中配置 OMNI_ASR_API_RESOLVE_URL 和 OMNI_ASR_API_RESOLVE_TOKEN（后者与 Console ASR token 相同）；执行 stages.sh 前显式 export OMNI_ASR_API_ENABLED=1，启停/重启/verify 时使用相同值。开关变更需要协调 stop/start，不得混用旧 Head。供应商 API Key 仍只在数据库管理，不进入环境变量。支持独立 restart asr-api，不重启 GPU 模型。现有 Console 的 Stage Control 未扩展 asr-api 监控/操作，暂用脚本维护。

本轮新增后端 HTTP 契约、模拟官方 multipart/私有 resolver、请求取消、路由确认、密钥轮换及生命周期回归测试。Native pinned patch/容器、真实供应商识别和语音整链路待部署验证。未调整任何 UI 页面/布局/组件/视觉基线，新增模型选择须先原型设计并审核。

## API ASR 性能与 CPU Worker 运维（待验证）

远程 ASR 识别在 Native 提交边界以 perf_counter 记录开始和完成，清除客户端可能传入的私有计时字段；只有已验证的远程语音轮次才能进入 Judge。每个请求的 StageTiming 以 ASR 开始为统一原点，Stage 0 记录 omni_api_asr_completed 与 omni_api_asr_total_ms，后续 Judge/LLM/Talker/Code2Wav 延续同一时钟基准。该耗时包括 Head→UDS Worker、私有 resolver、音频转换、供应商请求及返回，不是纯供应商推理时间；整段转录的首输出与末输出同为转录完成，不是流式首字。请求级 trace whitelist 与 Gateway 合并保留有类型且有限的观测，不保存音频或转录正文。现有 PostgreSQL JSON trace 字段直接兼容，无新迁移。失败/空识别、未形成响应的轮次可能没有响应 trace，不能据此推算成功率或完整用量。TTFT/TTFA 仍使用 Gateway 原有输入关联口径。

Monitor 的 Snapshot 新增可空 api_asr_worker（Replica 列表），仅在 cascade_judge_api 存在该独立 CPU 容器时上报；与原 GPU stage 顺序/编号和 GPU 显存归属分离，保留旧 Monitor 兼容。管理员可通过现有 Stage Operations 和 Stage Logs API 选择 service=asr-api，不新增 UI。仍要求部署配置的 Agent、维护暂停与 Gateway 排空、明确确认、当前容器 ID/启动代次和操作幂等；日志仍限长且审计，不持久化日志内容。Agent 独立重启前确认 Head 标签启用 API ASR、唯一运行中的 Worker 健康且 Head 实际能访问其 UDS；重启后须确认同一容器的新启动代次、Head 未变化且 UDS 健康。不依赖 GPU StagePool 注册日志，不重启 Head 或 GPU 模型。service_routable 在此仅代表 CPU Worker transport 就绪，不代表供应商凭据或实际识别已通过。基线不健康或容器退出仍需管理员使用主机脚本人工恢复，不盲目自动重启；不开放 API cascade 滚动重启。需同步升级 Native、Console、Monitor 和 Stage Control Agent。

新增 CPU 时钟/metadata、Gateway trace、Monitor inventory、Stage Control Agent 及维护保护测试；旧 GPU 阶段不受影响。真实 ASR 模型转录-only 探测、失败/无响应轮次独立 ASR 统计、实时流式识别及实机验收仍待完成。新增 ASR 页面、控制按钮和指标显示仍必须先提交原型获批，本次未改 UI 组件、页面、样式及视觉基线。

## API ASR 独立识别探测与响应无关统计（待验证，迁移 0037）

管理员沿用 POST /api/admin/providers/{provider_id}/models/{model_id}/probes，mode=asr、confirm=true、唯一 id、audio_pcm16（base64 的 16kHz 单声道 little-endian PCM16，0.25–10 秒、非全零）、expected_text（已知测试参考文本，1–256 字符）。只允许启用的托管 ASR 目录模型；不得把 LLM 目录项当 ASR。管理员明确确认音频会发送给所选供应商，请使用无个人隐私的已知测试短句，不上传真实生产通话。复用原 Provider probe 维护暂停/排空、共享互斥、冷却、幂等、审计及模型版本失效机制。诊断不创建 Gateway 生产会话、不产生 LLM/Judge/TTS 请求，也不计入生产用量。

Console 从固定的 managed API Head 地址派生私有 POST /internal/omniduplex/api-asr/probe，使用短期签名 ASR route proof 及独立 HMAC 域绑定精确请求正文；Head 验签、限长、单并发、短期一次性 proof、防重放、断开取消，无重定向或自动重试，再调用真实 asr-api UDS /transcribe（每次重新解析精确版本、沿用数据库加密凭据）。只接受内部配置的 Head，不能由浏览器选择任意网络地址；禁止公网反代此内部路径，跨主机使用受保护网络及 TLS。输出只含固定 code 与 total_ms，不保存或返回录音、参考文本、转录正文或原始错误。NFKC+casefold 后只保留字母/数字/组合标记做严格等值判断；ok 是单条测试成功，不是 ASR 准确率认证。asr_mismatch、asr_empty、asr_failed、timeout 明确区分，first_output_ms 为空（非流式）。结果持久化到原 provider_model_probes（每模型/能力最新记录）；凭据/版本变化旧结果 stale。Console 需可达已启用 OMNI_ASR_API_ENABLED=1 的匹配 Head 私有 HTTP 路径。

0037 在 realtime_sessions 固定 asr_provider_id / asr_provider_model_id / asr_upstream_model，新增 provider_asr_samples（会话级盐化 attempt ID，状态、可选盐化 input_ref、首次观测时间、有限毫秒耗时）。Native 在提交的远程识别边界发送无正文的内部 lifecycle observation（开始 unknown，结束 succeeded/empty/failed/cancelled）；Gateway 仅对已确认 ASR 路由的连接采信，拦截内部事件不返回客户端或 MCP，独立队列持久化，唯一键和条件 UPSERT 防重复及迟到开始覆盖终态。没有观测到结束保留 unknown，不能当成成功或失败；晚到/因 epoch 变化不再用于生成的识别成功仍属于 ASR 成功，不代表助手已回复。只统计观察到的尝试，不保证捕获所有断开、进程异常或写入失败请求。时延为真实 Head-to-Worker 识别往返，包含凭据解析/转换/供应商通信，不是供应商 GPU compute 时间。会话保留策略级联清理这些记录。

管理员 GET /api/admin/providers/{provider_id}/asr-usage 支持 UTC start/end（含首尾最多 31 天）、历史 model_id、app_id、key_id；返回各状态请求数、有效成功耗时样本数、平均成功识别时延、按历史 ASR 模型分组，以及 ended_without_response_trace（已结束会话中已知 input_ref 但没有匹配的持久化 response trace）。后者只是观测到的关联缺失，不能直接认定 Judge 拒绝、无语音回复或用户输入未识别。普通用户/管理员按原会话可见性规则 GET /api/me/sessions/{session_id}/asr-calls（分页，每页10条）查看自己的识别尝试及是否有已关联 response trace；无法关联输入的返回 null。旧数据不反推归属，缺测耗时不填 0；ASR 与 LLM Token 账本独立。升级迁移 0037 及 Native/Console 匹配版本。旧 Native 不会发此观测，旧 Console 不应接入新 Native 的内部观测；先升级 Console 再重启匹配 Head。

新增签名防重放/篡改、输入/结果限长、转录-only、权限、维护保护、幂等、凭据变化、Gateway 内部事件过滤、失败/取消/未知状态、历史模型归属、去重、跨租户及保留清理回归测试。真实录音与供应商实机探测、流式 ASR、其余供应商账务集成仍待完成。本轮未改变 UI 页面、布局、组件、样式或视觉基线，UI 必须先提交原型获批。

## Provider UI v1.8（用户审核通过，已实现待验证）

本版以 2026-12-15 用户批准的交互稿 OmniDuplex-Provider-Review-v1.8.html 为准，保留 UI 1.2 共享导航、品牌、明暗主题及组件。供应商排序 vLLM、千问、DeepSeek、硅基流动、MiniMax、Xinference。模型目录仅模型 ID、类型、启用小开关、引用应用；无别名、独立凭据、绑定状态、能力测试、模型详情操作列。启停请求保持隐藏的历史 alias、Thinking 与独立凭据，不能因界面精简覆盖。停用有引用的模型先确认。批量添加复用 discover/import；连接配置仅 URL 和 API Key，留空保留原值；不提供清除密钥复选框。无 Provider 用量统计界面，后端接口及数据保留。仅显示已接入官方余额 API 的供应商（DeepSeek）；小图标原位刷新，不弹窗不跳转，不把缺测当零余额。

新增管理员 GET /api/admin/providers/{provider_id}/models/{model_id}/apps?page=1（每页20条，同 issuer、包括停用应用、计数和列表共用引用规则）；非零引用数字弹出带应用名称、图标和类型的列表，点击进入 /apps/{app_id}/model。自己的应用进入原有可编辑模型配置；非本人引用应用通过 GET /api/admin/providers/referenced-apps/{app_id} 读取同 issuer 且仍有 Provider 引用的最小模型配置，只读、不暴露密钥、工具或会话内容，不放宽既有应用写权限。应用绑定变动刷新 Provider 引用数据。应用创建和模型配置支持独立 LLM、ASR（默认本地；远程失败不自动回退），有流水线预览。会话详情呈现独立 ASR 识别尝试及关联响应观测状态，推理运行监控独立显示辅助 CPU Worker，支持原有维护排空后的日志与重启；不混入 GPU Stage 编号。

新增权限、引用列表和只读详情后端测试；浏览器测试覆盖模型开关、确认、引用弹层、导航、余额刷新、ASR 绑定，以及 1440×920 / 390×844 双主题截图。没有新增数据库迁移，不改变既有 Provider API 的隐藏功能。原型文件及截图此前在对话中审核，仓库此次记录批准范围；原历史 UI 1.2 交互稿和其他视觉基线未重写。CI 和生产供应商联调结果待确认。
