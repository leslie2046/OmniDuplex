# OmniDuplex 控制台功能设计

控制台视觉与交互示例见 [OmniDuplex 界面规范](design/console/design-system.html)，可离线查看双主题和下载专属图标。

[控制台设计档案](design/console/index.html) 收录登录与准入、34 个控制台视图（含 8 个通用状态）和普通用户与首次使用对照稿、双主题桌面与手机截图及 44 张操作快照。下载仓库后用浏览器打开该文件即可离线查看。前五页的独立方案保存在[早期档案](design/console/archive-01-05.html)。

打开[完整控制台原型](design/console/console.html)后可通过头像切换角色。API 密钥仅在「我的应用 → 选择应用 → API 密钥」内创建、轮换或吊销。应用所有者可直接在「我的应用」停用或恢复应用。原型使用模拟数据，修改在刷新后重置。登录页可模拟成功并进入仪表盘，不会向身份服务提交请求。

本地已实现登录、准入、应用和密钥管理，本地级联网关已接入，浏览器试通话待完成。详见[前后端实施计划](CONSOLE_IMPLEMENTATION.md)和[部署与验证](../console/backend/README.md)。对应 [README](../README.md) 中的 Platform Roadmap。单实例部署，只有管理员和普通用户。无需租户、组织、成员关系、空间切换或自定义角色。

首个可用版本覆盖 P0 和 P1。用户登录获批后可以直接试通话，开发者可以用应用密钥接入 SDK，管理员可以查清谁在使用服务并撤销访问。

## 工程入口

控制台开发按[项目规则](../AGENTS.md)执行。[公共组件与验收手册](../console/README.md)说明 React 示例、主题生成、样式检查及截图回归。设计变量只在 [tokens.css](design/console/ui/tokens.css) 维护。React 入口接入 OIDC 和用户准入，组件验收独立在 samples.html。尚未开发的业务页面见设计档案。

## 入口与页面

UI 1.2 设计稿已归档。[验收记录](design/console/REVIEW.md)列出交互检查及演示边界，[业务异常](design/console/design-system.html#business)提供 9 个可恢复的示例。下表阶段指开发计划。

以[应用](APPS.md)为配置和授权单位。每个应用绑定一种推理模式，拥有自己的密钥、默认会话参数与云端工具。

登录后进入仪表盘。个人导航依次为仪表盘、Playground、我的应用；管理员额外可见 MCP。仪表盘提供创建应用和在线调试入口，首次使用时引导创建应用。管理员另有「推理管理」和「系统管理」分组，无需切换身份。尚未交付的页面隐藏。

| 分组与页面 | 主要操作和信息 | 阶段 |
| --- | --- | --- |
| 个人 · 我的应用 | 创建、停用和恢复应用，绑定服务和模型、设置会话默认值、管理应用密钥和工具。详情默认打开快速接入，日志仅展示当前应用的会话记录 | P1 |
| 个人 · 仪表盘 | 管理员直接查看全平台，普通用户仅查看本人。应用及时间范围筛选同步更新会话数、轮次数、Token 用量、通话时长、平均首音延迟、连接成功率、两张小时趋势图、分布和会话明细 | P1 记录，P3 统计 |
| 推理管理 · 告警中心 | 当前未恢复告警、已恢复历史告警、通知投递记录及详情；配置统一在系统设置 · 告警通知 | 待验证 |
| 推理管理 · 模型供应商 | 管理员搜索供应商与模型，管理凭据、批量添加和移除 LLM 与 ASR、查看引用保护状态、测试、启停、查询余额和查看应用引用 | 待排期 |
| 推理管理 · 推理服务 | 查看三个已部署实例、公开标识、接入地址、健康状态、会话数与首音延迟。服务详情展示加载模型、只读 Stage 结构、资源、阶段耗时与日志 | 待排期 |
| 系统管理 · 用户 | 待审批优先，按状态和角色筛选，查看账号详情、批准、禁用、恢复、调整角色 | P0 |
| 系统管理 · 审计 | 按操作者、操作、目标、结果和时间查询，详情展示脱敏变更和请求 ID | P0 |
| 个人 · MCP（仅管理员） | 维护共享连接和工具白名单，紧急停用异常服务 | P2 |
| 系统管理 · 系统设置 | 站点名称与品牌图标、默认准入、全局共享的并发上限和日志保留 | 规划 |
| 个人 · Playground | 选择应用并载入配置，无需填写密钥。可折叠参数面板，临时调整提示词、温度、最大输出和音色。 模拟语音与文本、会话参数、转写、工具调用、事件、逐轮生成指标与性能瀑布图、打断与重连 | 规划 |

右上角账号入口显示登录用户名（`/api/me.user.username`）与角色，头像使用通用用户图标。「我的账户」展示用户名、邮箱和平台角色，保留账号菜单中的退出登录入口。GitLab OIDC 优先使用验证后的 ID Token 中的 `preferred_username`，兼容旧版 GitLab 的 `nickname`；缺失时使用同源且主体匹配的 Discovery UserInfo，按相同优先级解析用户名并补充缺失姓名；用户名只用于展示，不改变 `(issuer, sub)` 和数据库用户 ID 的身份关联。旧 OIDC 账号在升级后需重新登录以同步，未获取用户名时明确显示未同步，不从邮箱或姓名猜测。本地管理员显示本地登录用户名。没有应用时显示创建引导，模型不可用时禁用试通话并显示原因。监控数据缺失显示「暂无数据」。未接入的指标不填零。

## 推理管理

管理员侧栏并列「推理服务」和「模型供应商」。每种模式部署一个实例，统一网关按公开 `model` 路由。Playground 只列出本人应用，SDK 通过同一域名和端口接入。详见[推理服务设计](INFERENCE_SERVICES.md)。

## 三条关键流程

### 1. 登录与准入

1. 登录页提供用户名密码（仅已初始化的本地超级管理员）和 SSO 登录；未配置本地账号时只提供 SSO。SSO 底层使用 OIDC。控制台地址和身份提供方由部署环境配置。FastAPI 通过 Discovery 和授权码流程配合 PKCE 处理回调，验证签名、issuer、audience、过期时间、state 和 nonce。用 `(issuer, sub)` 唯一识别账号，邮箱仅用于展示。参见 [OIDC Core §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)。
2. 建议部署时用一次性初始化命令指定首位管理员的 issuer 和 sub。重复执行不得覆盖已有管理员。其他新身份建立 `pending` 用户，仅可查看审批状态和退出。管理员批准后成为 `active` 普通用户。禁止自动提升首位访客。
3. 管理员可禁用账号或修改角色。事务内检查至少保留一位启用的管理员，并写入审计。禁用时撤销登录会话、票据和密钥，通知网关断开连接。恢复账号后需重新登录并创建新密钥。角色变化后使旧登录会话失效。
4. 浏览器使用同源、服务端可撤销的会话，Cookie 设置 Secure、HttpOnly 和 SameSite=Lax，写操作校验 CSRF。退出使本地会话失效。FastAPI 对每次请求校验状态、角色和资源归属。参见 [OWASP 会话管理](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)及[授权指南](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)。

### 2. 试通话与 SDK 接入

试通话由控制台内置 Playground 承载。`webui/` 仅作为独立测试前端，不依赖它部署或运行控制台。用户在 Playground 选择自己的应用，获得麦克风许可后向 Gateway 申请一次性短期票据，通过同源 HttpOnly Cookie 完成原生 `/v1/realtime` 握手，校验 Origin 并消费票据。断线重连重新申请。用户无需手动生成密钥。当前已接入 Native Cascade 本地级联和 AURA 2 的语音与文本 Playground。

SDK 用户在「我的应用 → API 密钥」填写用途和到期时间，密钥继承应用授权。创建成功后一次性展示原文及使用环境变量的连接示例。关闭弹窗后仅能查看前缀。轮换时立即吊销旧密钥，仅显示其前缀和吊销时间，新密钥原文仅展示一次。泄露时直接吊销并断开关联连接。

每小时会话数按连接开始时间计，每小时轮次数按用户输入开始时间计。每轮包含一次用户输入及其响应，超时计入轮次，工具调用和模型续答不另计。Token 用量按轮归集输入和输出，原型使用模拟值。实际未上报的用量应标为未知。

服务端按登录身份限定应用选项、统计及会话详情的可见范围。时间筛选提供今天、近 7 天、近 30 天和自定义起止日期。服务健康可在推理服务查看。列表隐藏密钥名称。会话详情并列展示多轮对话与连接信息，下方保留事件时间线。每轮关联独立追踪 ID、阶段耗时、工具调用及事件。原型使用虚构转写。实际展示须有已授权保存的文本，未留存时仅展示追踪和元数据。密钥操作仅限应用所有者。所有密钥均无控制台管理权限。默认不保存音频、转写、提示词或工具参数。

### 3. 工具授权与排障

管理员在「MCP」注册服务，测试连接并维护工具白名单。应用所有者在「我的应用 → 工具」中从共享目录勾选具体工具，无需配置地址和凭证。新应用默认未授权。停用服务立即阻止调用并保留应用选择，恢复后原授权继续生效。移出白名单会清除所有应用对该工具的授权。浏览器和 SDK 均可通过首次 session.update 注册仅本次连接可用的客户端 Function。

执行前由 MCP Executor 复核账号、应用、调用凭证、应用工具授权、启停状态和工具白名单。拒绝时返回可检索的原因码与请求 ID。当前 Native Cascade 由 Head 直接访问 MCP 服务。平台模式需改由 Executor 执行，禁止客户端指定未经授权的地址。推理 Head 和 Executor 只暴露在内部网络。

## 技术选型与接口边界

**前端选 React + TypeScript + Vite + Ant Design。** 主要页面是筛选表格、详情抽屉、授权表单与确认弹窗，适合共用组件。使用浏览器 History API 管理同源页面路由（无额外路由依赖），TanStack Query 管理查询和失效刷新，基于 FastAPI OpenAPI 生成请求类型。P3 再引入 ECharts。登录后使用的单页应用可以静态部署，无需额外的服务端渲染进程。

**后端选 FastAPI + SQLAlchemy + Alembic + PostgreSQL。** 同一域名下分别路由到控制台静态资源、Admin API 和 Gateway。初期用 PostgreSQL 存储会话和授权，按实际并发需求再引入 Redis。控制台发布独立于推理容器。

| 调用方 | 拟定接口 | 责任 |
| --- | --- | --- |
| 登录页与账号菜单 | `GET /auth/login`、`GET /auth/callback`、`POST /auth/logout`、`GET /api/me` | FastAPI 管理身份和会话 |
| 个人页面 | `GET/POST /api/me/apps`、`GET/POST /api/me/apps/{app_id}/keys`、`POST /api/me/apps/{app_id}/keys/{id}/rotate`、`POST /api/me/apps/{app_id}/keys/{id}/revoke`、`GET /api/me/sessions` | 从登录会话取得所有者，忽略客户端指定的归属 |
| 系统管理 | `GET /api/admin/users`、`PATCH /api/admin/users/{id}`、`GET /api/admin/audit-events` | 仅管理员可访问，记录变更前后值 |
| 语音客户端 | `POST /v1/realtime/tickets`、`WSS /v1/realtime` | Gateway 校验浏览器会话或 SDK 密钥，代理实时流 |
| 工具授权页 | `PUT /api/me/apps/{app_id}/grants` | 校验应用归属和可用工具，整体替换授权并返回生效清单 |

### PostgreSQL 数据分期

- P0 建立 `users`、`login_sessions`、`audit_events`。用户表包含唯一身份对、展示信息、角色、状态、最后登录时间。角色仅 `admin/user`，状态仅 `pending/active/disabled`。
- P1 增加 `apps`、`api_keys`、`realtime_tickets`、`realtime_sessions`。密钥保存所属应用、前缀、哈希、有效期和吊销时间。实时连接记录关联用户、应用、配置版本和可选密钥，区分浏览器与 SDK。票据原子消费并清理过期记录。
- P2 增加 `mcp_servers`、`mcp_tools`、`app_tool_grants`。服务统一全局注册，仅管理员可写。授权按应用和工具关联。凭证加密，解密密钥与数据库分离。
- P3 使用 OpenTelemetry 关联会话和 Trace。单独标记客户端首音延迟与服务端阶段耗时，按数据来源分别统计。

## 发布验收

| 阶段 | 必须通过的场景 |
| --- | --- |
| P0 账号闭环 | 更换 OIDC 提供方后可登录。同邮箱不同身份不会合并。待审批账号和普通用户直接请求管理接口均遭拒绝。并发降级不能移除最后一个管理员。 |
| P1 接通语音 | 两个用户不能互查密钥或连接。浏览器无需长期密钥可通话和重连。票据不可重放。吊销后已有连接断开，新连接被拒绝。验证打断及音频播放回归。 |
| P2 工具 | 同一应用的两把密钥共享授权，跨应用隔离。验证客户端函数隔离、重名拒绝、撤销和全局停用。拒绝访问未授权的内部地址。 |
| P3 观测 | 从失败会话定位对应 Trace，确认日志、审计和遥测均无密钥、对话正文或工具参数。 |
| P4 运维 | 验证并发限制、故障告警、备份恢复和控制台独立回滚，确认 GPU 模型持续运行。 |

## 全局审计日志与系统设置（待验证）

迁移 0010 增加 audit_events.result（既有成功变更回填 success）及按 OIDC issuer 隔离的 platform_settings。管理员通过 GET /api/admin/audit 分页搜索操作者、操作代码、资源标识、请求 ID，支持操作类型、成功/拒绝及 UTC 日期筛选（最多 31 天）；原有用户历史 API 保持兼容。资源目标使用已记录的原始标识，用户名称为当前账号名，并非历史快照。仅记录已提交成功的变更和已认证账号访问管理员接口时的角色拒绝（每账号每分钟最多一次）；不是全量访问、失败或安全日志，未认证请求、CSRF 失败、所有业务拒绝不在此批覆盖。审计保留脱敏状态，不保存凭据、提示词或任意站点名称。

GET/PATCH /api/admin/settings 管理站点名称和默认准入，版本冲突返回 409。没有持久化配置时使用 OmniDuplex 和 OD_AUTO_APPROVE，第一次保存后数据库记录优先于环境默认值。OIDC 注册事务按数据库生效策略决定新用户状态；不改变既有账号。管理员确认开启自动准入，实际注册仍需要合法 OIDC 认证。GET /api/branding 仅公开站点名称，登录及工作区读取名称，图标暂固定。部署摘要只返回布尔状态、连接数量和会话有效期，不返回数据库、OIDC、上游 URL 或密钥。全局共享并发限制、日志自动保留/清理、自定义图标仍待开发，当前无无效配置入口。升级前备份数据库；新增侧栏入口与 UI 1.2 的审计列表/抽屉对应，系统设置尚无正式原型页面。原有用户管理截图基线未自动替换，新增侧栏的有意视觉变化需验收。

## 全局网关并发与会话保留（待验证）

迁移 0011 新增 max_sessions、retention_days、lease_until。两项设置默认 0（不限并发 / 不自动删除），在系统设置中版本化保存，旧客户端省略字段保持原值。开启或缩短保留期限需要 confirm_retention=true；变更写入审计。并发限制作用于同一个 OIDC issuer、同一 PostgreSQL 库内所有升级后的 Console API Worker 及 Cascade/AURA 的浏览器和 SDK 连接，不包含绕过网关的直连推理请求。连接授权事务借助原有 PostgreSQL advisory transaction lock 原子检查并发与占位，满载不连接上游、不消费浏览器票据，返回 error.code=capacity_exhausted 和 WebSocket close 1013。降低上限仅阻止新连接，不主动断开现有连接。默认 30 秒租约，每 5 秒续约；仍每秒复核授权，数据库复核失败/超时关闭连接，过期租约禁止恢复。正常断线释放占位，崩溃后有效租约到期即不计入并发，后台标记 lease_expired。过期连接的结束时间是租约截止而非实际断线时间。不是严格 GPU 执行槽位或网络分区下的分布式强 fencing；模型服务仍须设置自身容量。升级时统一停掉旧版本 API Worker，不混跑旧网关。系统设置展示读取时的有效租约数。

API lifespan 后台维护每 Worker 每 60 秒尝试一次（启动时也尝试），同一时刻通过事务锁避免重复处理；单批最多回收 200 条过期租约和删除 200 条到期已结束会话，多个 Worker 可在一分钟内先后处理多个批次。按 ended_at 与 UTC 滚动天数清理，响应性能记录由外键级联删除，历史仪表盘统计会随保留范围减少。旧版未结束且没有租约的记录不自动关闭或删除；当前有效连接、其他 issuer、账号、密钥、审计日志均不删除。启用前备份数据库；修改保留期限无法恢复已删除记录。当前无自动删除审计日志。真实多 Worker 压力、断网及模型并发测试仍需实机验证。

## 初始本地超级管理员（待验证）

迁移 0012 增加用户 auth_source 和每 issuer 单个 local_admins 凭据。新部署的 `sh scripts/console.sh init` 生成用户名 admin 和 48 字符随机密码，写入权限 0600 的私有 .env.console，不向终端打印密码；已有 .env.console 不会覆盖，部署者可自行追加 OD_ADMIN_USERNAME 与 OD_ADMIN_PASSWORD（16–256 UTF-8 字节）。两者都空时不创建；只配置一个或格式不符时拒绝初始化。部署脚本在 Alembic upgrade head 后执行 app.local_admin，API startup 同样幂等初始化。数据库仅保存随机盐 scrypt 哈希，不保存密码原文。首次创建后修改环境变量不会自动覆盖密码；清空环境变量也不会删除已创建的本地账号。用户名变更须先显式重置。OIDC 仍需原有部署配置，但本地登录不访问 OIDC 服务，本地用户名密码表单仅在已创建账号时直接显示。与 OIDC subject 完全隔离，不按姓名或邮箱合并；角色仍为 admin，用户管理显示超级管理员，不允许通过控制台禁用或降级。已有 OIDC 管理员不受影响。

修改私有 .env.console 中两项变量后，用 `sh scripts/console.sh reset-admin --tag v1` 显式重置（tag 应与实际镜像一致），随后按原部署参数重新 start --skip-build 更新容器环境。命令只在已有本地账号时生效；撤销全部该账号登录会话，原应用 API Key 仍有效，必要时另行吊销。保留部署文件访问权限，不提交、分享或记录密码。失败尝试由数据库统一限频（每 issuer 每分钟最多 8 次有效格式的尝试），未知用户名也计数；可能暂时影响合法应急登录，生产反代建议额外配置可信 IP 限速。登录成功、初始化、重置写脱敏审计，不记录密码或哈希。保护降级：存在本地账号时禁止直接 downgrade 0012，避免身份被误转换为 OIDC；需明确迁移计划。新增真实数据库及浏览器测试，生产 OIDC 故障演练仍待验证。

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

默认 127.0.0.1:8187。推荐使用独立容器化部署（见下文），直接运行 Python 仅用于本地诊断。跨主机通过受控 HTTPS 反代暴露唯一 GET /v1/monitor/snapshot，限制来源为 Console API 主机并转发 Authorization。默认不监听公网；不要将 Docker socket、采集器或明文 token 暴露给公网。仅受信任加密私网内才可显式设置 allow_http=true。不同主机需时钟同步。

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


### 独立 Monitor 容器部署（待验证）

在推理主机执行：

```sh
sh scripts/monitor.sh init
sh scripts/monitor.sh build
sh scripts/monitor.sh start aura
sh scripts/monitor.sh ps
sh scripts/monitor.sh token
```

支持 aura、cascade_judge_9b、cascade_judge_api。长期配置写入 .env.monitor（MONITOR_PROFILE、MONITOR_PROJECT、MONITOR_BIND、MONITOR_PORT、MONITOR_INTERVAL）；start 的 profile 参数仅覆盖当次 Compose 调用，升级时保留一致的 profile。镜像可通过 build/push/pull 分发，默认 omniduplex-monitor:local（与 Console 相同默认私有仓库前缀，可调整 MONITOR_IMAGE_PREFIX 和 MONITOR_TAG）。需要 Docker Compose 支持 gpus 字段（2.30+）及 NVIDIA Container Toolkit。容器使用 host PID namespace 使 GPU PID 与 Docker top 对齐，仅请求 NVIDIA utility 能力、不加载模型。启用只读根文件系统、禁用提权、删除 capabilities、独立 token volume。token 命令仅用于管理员私下复制到 OD_INFERENCE_MONITORS，不写日志，不共享到 Console 容器。

默认只发布宿主机 127.0.0.1:8187，跨服务器/容器访问经受控 HTTPS 反代；不要直接公开明文 HTTP。Docker socket 即使 :ro 也有宿主机等价权限，现有固定采样命令需要 ps/inspect/top/exec；此版本未部署 Docker API 授权代理，不能把采集器视为宿主机权限隔离边界。只允许可信运维者构建/部署镜像，HTTP API 不暴露控制接口。可通过 MONITOR_NATIVE_READINESS=0 或 MONITOR_STAGE_MEMORY=0 关闭对应采样；如宿主 /proc 权限不允许读取，Stage 显存归属缺失而非推断。restart: unless-stopped；healthcheck 检查真实快照新鲜度（不代表全部指标可用）。Docker 不会仅因 unhealthy 自动重启。stop/restart/down 只操作 Monitor 项目，down 保留 token volume，升级无需重启模型。没有 systemd 或宿主机 Python 依赖。


### PostgreSQL 备份与恢复（待验证）

在 Console 部署主机执行，数据库容器必须已运行。使用容器内 PostgreSQL 17 的 pg_dump/pg_restore，不安装宿主机数据库客户端，不影响 Native/Monitor 容器。

```sh
sh scripts/console.sh backup
sh scripts/console.sh backup-list
sh scripts/console.sh backup-check --file backups/console/<archive>.dump
sh scripts/console.sh restore --file backups/console/<archive>.dump --confirm
# 检查恢复结果、环境配置和镜像兼容性后，执行原来的部署命令，例如：
sh scripts/console.sh start --tag v1 --skip-build
```

默认目录 backups/console（相对仓库根目录），可用 --backup-dir 指定私有目录，目录必须归运行用户所有且权限 0700。备份为一致性快照、自定义归档格式、文件权限 0600；先写临时文件并验证可解码，再原子发布。backup-check 检查格式和完整解码，不等于真实试恢复。恢复仅接受可信运维者自己生成的 Console 归档：归档含可执行 SQL，严禁恢复来自不可信来源的文件。恢复停止 web/API 并生成 pre-restore 安全备份；在数据库容器临时目录生成 SQL，在单事务内重建 public schema 并导入，执行失败回滚。恢复期间 Console Gateway 不可用，恢复成功或失败都不自动启动 Console。恢复时需要额外容器磁盘空间容纳归档及解码 SQL。当前只覆盖 Console 使用的 public schema，不支持自定义扩展/外部 schema 的通用数据库迁移。备份、恢复使用目录锁；不得与其他部署、迁移或手工数据库操作并发执行。

归档包含数据库中的敏感记录及凭据散列，默认没有加密，不通过 HTTP 提供下载，不上传到外部服务。请另行加密后异地存储，并妥善保存与备份匹配的 .env.console、服务端连接密钥和镜像版本（这些不在数据库备份中）。恢复可能重新引入历史账号权限、会话及待发送通知，恢复后须审查权限及凭据，必要时撤销并轮换。定时备份、异地复制和自动保留策略暂未实现。


### 容器化定时备份（待验证）

独立 Backup Worker 使用 PostgreSQL 客户端经 Compose 内网连接 db，不挂载 Docker Socket、不使用宿主机 systemd 或 crontab。按需独立启动，不影响正常 Console 部署。默认每 24 小时成功备份一次，首次无备份时立即执行，失败 5 分钟后重试，正常每分钟检查是否到期。备份名称 scheduled-*.dump，使用与手动备份相同的目录锁、私有文件权限、归档校验及原子发布。默认保留 7 天且至少保留最近 3 份定时备份，只有成功完成新备份才清理；不自动删除手动或恢复前备份。保留策略按文件名时间判断，不等于异地灾备或加密。

```sh
sh scripts/console.sh backup-build --tag v1
sh scripts/console.sh backup-push --tag v1
# 部署端
sh scripts/console.sh backup-pull --tag v1
sh scripts/console.sh backup-start --tag v1 --skip-build
sh scripts/console.sh backup-status --tag v1
sh scripts/console.sh backup-logs --tag v1
sh scripts/console.sh backup-now --tag v1
sh scripts/console.sh backup-stop --tag v1
```

本地构建可直接 backup-start --tag v1。先启动 db，使用同一 Linux 运维用户执行上述命令及备份/恢复；默认目录 backups/console，可指定 --backup-dir，所有操作须使用同一目录。Worker 以当前运维 UID/GID 运行，要求目录 0700 且归该用户所有。修改 .env.console 中 CONSOLE_BACKUP_INTERVAL_HOURS（1–168）、CONSOLE_BACKUP_RETENTION_DAYS（1–365）、CONSOLE_BACKUP_MIN_KEEP（1–100）后重新 backup-start 生效。backup-status 可查看容器健康，判断依据为最近成功归档时间，不代表真实试恢复。普通 Console 启停命令不管理独立 Worker；完整维护或恢复前先 backup-stop，确认恢复后再启动。Console stop 直接按实际容器的 Compose project 标签发现所有普通服务（含可选 AURA 代理），兼容无项目标签且名称精确为 omniduplex-console-stage-relay 的旧代理，不依赖启动时的 overlay 参数，不停止其他项目、备份 Worker 或一次性维护任务；先停止非数据库服务再停止 db，保留容器、镜像和数据卷。真实宿主机验收待完成。备份镜像需独立构建/发布，正常 API/Web 镜像不变。备份仍是本地未加密敏感文件，需自行加密异地复制，监控磁盘余量。


### 独立 Stage Control Agent（待验证）

与只读 Monitor 独立部署，默认不启动、不由 Console 自动启用。当前仅用于受信任运维者验证控制协议，不包含 Console 管理员接口或界面。

```sh
sh scripts/stage-control.sh init
sh scripts/stage-control.sh build
sh scripts/stage-control.sh start aura
sh scripts/stage-control.sh ps
sh scripts/stage-control.sh token
```

支持 aura、cascade_judge_9b、cascade_judge_api。持久配置写入 .env.stage-control；start 的 profile 参数仅覆盖当次启动。独立镜像支持 build/push/pull；stop、restart、down 只管理 Agent 容器。down 保留 control-state volume（凭据及任务记录）。

默认回环监听 8188，独立随机 Bearer Token，不复用 Monitor Token。跨主机只允许受控 HTTPS 反代，限制来源，严禁公网暴露。Docker socket 即使 :ro 也有宿主机等价权限；只允许可信管理员部署镜像，不给 Console 容器挂载 socket。当前没有 Docker API 授权代理。

协议：GET /v1/control/health，POST /v1/control/restart（JSON: id 为32位小写十六进制随机操作 ID，service 为当前 profile 的固定 worker 名，replica 为 Monitor 返回的12位 ID，started_at 为该副本启动时间，confirm 必须为 true），GET /v1/control/operations/{id}。所有接口要求独立 Bearer 认证。不允许 head、webui、llm-api 或 external-runtime，不支持多副本重启。只操作完整容器 ID，拒绝过期启动时间及 profile 不匹配。

异步任务持久化状态 running/rejected/unknown/restart_returned；重复同 ID 同内容查询已有记录，不重放；同 ID 不同内容拒绝；同时最多一个运行任务，达到10000条记录后拒绝新任务而不是删除幂等历史。Agent 重启后将运行中任务标记 unknown，不自动重试。restart_returned 只表示 Docker restart 命令成功返回，readiness_verified 永远为 false，不代表 Native membership 或模型就绪。当前采用原容器 restart，不重建容器，与 stages.sh force-recreate 语义不同，尚未验证 Native 动态重新注册。此阶段禁止用于生产会话；测试前断开会话，不与本机 stages.sh 或其他运维命令并发操作。下一阶段需要共享维护锁、原生重新注册确认、Console 管理员授权/审计和 UI；Agent 日志及记录不是完整用户身份审计。


#### Stage 重启后可路由验证（待验证）

新 Agent 在发送 restart 前必须取得 Head 内部 stage-readiness 的新鲜快照，目标 Stage 必须恰有一个已挂载且可路由副本，warmup 已结束。要求 Native Head 已启用 OMNI_STAGE_READINESS_ENABLED=1。重启后最多等待约 1200 秒，核对 Head 容器 ID 与启动时间不变、目标容器 ID 不变且启动时间更新、该 Stage 出现新代际之后的 MembershipController attachment 日志、当前快照再次显示恰好一个 attached/routable 副本。满足时记 service_routable / readiness_verified=true；超时、代际变化等记 unknown，绝不自动重放。旧 restart_returned 记录仍保留且未验证。不将可路由观测等同于端到端推理成功或精确 native replica 与 Docker PID 身份证明。尚未共享宿主机维护锁，禁止与 stages.sh 并发操作；仍须先断开会话，实际 GPU 验证前不开放生产 Console 重启入口。


#### 本地与远程 Stage 维护互斥（待验证）

从同一个推理主机仓库路径执行 stages.sh 和 stage-control.sh。两者默认共用仓库根目录 .omniduplex-stage.lock；如需跨工作目录使用，必须在两侧设置同一个绝对路径 OMNI_STAGE_LOCK_FILE。Agent 启动脚本预先创建该普通文件，Compose 以只读单文件 bind mount 传入 /run/stage-maintenance.lock。Agent 在调用 Docker 前申请非阻塞排他 flock，持有到就绪验证结束；已有本地维护操作则 rejected / maintenance_in_progress，缺失锁则拒绝操作。不要删除、替换、移动锁文件或在 Agent 运行中改用另一锁路径，否则 inode 不同会使互斥失效。升级 Agent 镜像并重新执行 stage-control.sh start（不是仅 restart），确保挂载生效。Linux 本地文件系统部署；手工 docker 命令不受此锁保护。Agent 被强制终止时内核释放锁，但已发出的 Docker 操作可能仍在执行，须先人工确认状态再继续维护。共享锁不是会话排空机制，实际 GPU 环境验证仍需完成。


#### Console Stage 运维 API（待验证）

可选配置 OD_STAGE_CONTROLS='{"host-a":{"endpoint":"https://control.internal/v1/control","token":"<independent-control-token>"}}'，键必须对应 OD_INFERENCE_MONITORS 中同一推理实例，凭据不得相同。默认未配置，不开放目标；仅受信任加密私网可明确设置 allow_http=true。重建 Console API 使配置生效；数据库迁移 0023。仅管理员可读取/提交，写入受 CSRF 保护。POST /api/admin/inference/stage-operations 接收操作 ID、monitor_id、service、replica、started_at、confirm；先重新检查监控快照与目标代际，持久化提交意图和审计，再发送固定 Agent 请求。相同 ID 不自动重发；同一目标有提交中或运行中任务则拒绝新任务。GET 同路径返回最近100条；GET /targets 返回可运维监控 ID；GET /{id} 查询并保存远端状态，失败时保留已知 running 或标记 unknown。已知终态不重新查询，目标配置变更不向新端点查询旧任务。操作与状态变更记录写入 PostgreSQL 审计，凭据与端点不出现在 API 返回。没有自动恢复/重试或会话排空，尚未接入前端；实际 GPU 验证之前仅供受控测试。


#### Stage 日志预览 Agent 协议（待验证）

独立 Control Agent 增加 GET /v1/control/logs/{service}/{replica}/{lines}，独立 Bearer 认证。允许当前 profile 的 Head 和模型 Stage（包括 LLM API），仅接受12位容器 ID 前缀、50/100/200 行三个固定档位，重新检查 Compose project、profile、service 及完整容器身份，支持已退出容器。不接受任意命令、follow 或自定义 Docker flags。Docker 日志读取限制约4秒、32KiB原始输出，单行最多2048字符，超限明确 truncated；匹配常见凭据、URL、对话、工具调用等关键词的整行抑制，清除 ANSI 控制字符。此为尽力脱敏，无法保证日志不含隐私、患者信息或未识别凭据；仅可信运维者在受控私网访问，生产日志源本身必须禁止记录敏感内容。日志不写入 Agent SQLite 或 Console PostgreSQL；不提供下载、流式追踪及历史归档。Console 管理员代理、查询审计和界面下一阶段接入。升级 Agent 镜像无需重启模型。


#### Console Stage 日志预览（待验证）

在现有 OD_STAGE_CONTROLS 的相应实例中显式设置 "allow_logs":true，默认关闭；沿用独立 Control Token 和匹配的 OD_INFERENCE_MONITORS。示例（使用实际私网地址和真实独立凭据替换占位符）：

```dotenv
OD_STAGE_CONTROLS='{"host-a":{"endpoint":"https://control.internal/v1/control","token":"<independent-control-token>","allow_logs":true}}'
```

先升级独立 Agent 再重建 Console API/Web；不需要重启模型，不新增数据库迁移。管理员通过 GET /api/admin/inference/stage-logs/targets 获得启用的实例 ID；POST /api/admin/inference/stage-logs 使用 CSRF 保护，提交 monitor_id、service、replica、lines（50/100/200）。Console 重新检查当前监控清单，使用固定部署端点和 Bearer 代理请求，不跟随重定向、不使用环境代理，限制响应字节数并验证目标身份、时间、行数和格式。每次获准的读取尝试先写 PostgreSQL 审计 inference.stage_logs.request，随后记录观察结果 inference.stage_logs.observe；关联请求 ID，不保存日志正文、凭据、URL 或上游错误原文。关闭浏览器弹窗清除内存中的显示内容并取消未完成请求；服务端已发出的读取可能继续完成。仅手动读取/刷新，不自动轮询，不下载归档，不通过 React Query 缓存日志正文。

管理员在推理服务详情的 Head 与 Stage 容器列表中逐容器查看日志（移动端在相应卡片）。未启用实例不显示入口；无容器或快照过期时不允许读取。截断、空内容、读取失败均有明确反馈。日志仅供可信管理员受控诊断，关键词过滤不能保证彻底脱敏；真实部署应在日志源禁止记录敏感数据。允许同一容器的历史日志（不限定当前启动代际），不是实时流。Agent 接口、Console 后端权限/审计/边界校验及桌面、窄屏交互均增加回归用例，实际 Docker/GPU 与完整视觉验收待验证。


#### 推理服务维护与会话排空（第一阶段，待验证）

迁移 0024 增加 PostgreSQL 持久化 service_maintenance，默认允许连接。管理员 GET /api/admin/inference/maintenance 查看 cascade-local、cascade-api、aura 的维护状态、有效网关租约数、版本和更新时间；PATCH /api/admin/inference/maintenance/{service} 提交 {"paused":true,"version":0,"confirm":true} 暂停新连接，paused=false 恢复，须管理员与 CSRF 校验、版本匹配；修改写入审计。状态 accepting、draining、gateway_drained 分别表示允许接入、暂停且尚有有效租约、暂停且无有效租约。通过原有 PostgreSQL access advisory lock 串行化浏览器票据、SDK/Bearer WebSocket 与维护状态变更；已签发票据在暂停期间也不能建立连接，拒绝不消耗票据。新票据返回 503 service_maintenance，已认证 WebSocket 返回同名错误事件后 1013 关闭，不连接上游。已有会话继续续租，不强制踢出。维护状态持久化，重启 Console 不自动恢复，管理员明确恢复。

当前会话记录只关联推理服务模式，不记录实际 GPU 主机，因此维护作用域是当前 Console 身份域的整个服务模式（包括 cascade-api 的多个路由），不是某个 Monitor 实例。gateway_drained 只表示无有效 Console 网关租约，不证明 Native 无活跃请求、直连 WebUI/其他网关已排空或 GPU 空闲。实际运维仍须阻断绕过 Console 的入口并确认 Native 状态。本阶段不改变现有 Stage 重启 API、不自动执行或解除维护；后续接入管理员界面、重启前置检查及异常恢复策略。升级须先迁移再同时升级所有 Console Gateway 实例，旧进程不会执行新准入检查。新增真实 WebSocket 模拟上游测试覆盖已连接会话保留、新 SDK/浏览器拒绝、票据回滚、恢复及权限审计，CI 和实机待验证。


#### 维护与 Stage 重启联动（待验证）

推理服务详情新增服务维护面板，显示正常接入、会话排空中、网关已排空，5秒刷新有效租约；管理员确认进入维护或恢复接入。Stage 重启在未排空时禁用，后端在共享 access 锁内再次校验服务暂停且有效租约归零，写入任务后保持准入关闭。同一服务未解决任务（submitting、running、unknown、restart_returned）阻止新重启及恢复接入；配置中已消失的实例的未解决任务保守阻止恢复。Agent service_routable 仅代表服务级注册观测，管理员仍需验证实际推理后手动恢复；rejected 表示未执行，允许恢复。旧任务不自动重发；未解决任务无自动强制解除，本阶段需继续查询并人工核查，后续增加受审计的恢复机制。无新增迁移或 HTTP schema 变更。直连 Native、其他网关及本地维护命令不受 Console 准入约束。部署需同步升级 Console API/Web，真实 GPU 和完整 CI 待验证。


#### 运维异常恢复与路由归属（待验证）

新增 POST /api/admin/inference/stage-operations/{operation_id}/resolve，管理员和 CSRF 校验，提交 confirm=true、expected_updated_at（当前任务更新时间）、reason（agent_stopped_and_host_verified 或 operation_finished_and_host_verified）。仅允许未确认结果的任务、至少25分钟无状态变化、服务暂停且网关有效租约归零。操作前必须确认远端 Agent 已停止执行且无残留 Docker 命令，人工检查宿主机和实际推理；时间限制不是远端任务结束的证明。解除状态 manually_resolved 不代表 readiness_verified，不发送新命令、不自动恢复接入；审计保存操作者、原状态、任务与固定原因。原任务的晚到状态不能覆盖人工终态。配置移除的实例要求所有服务暂停且排空。Console 历史提供人工解除确认入口，移除实例的历史可通过管理员 API 查询并解除。恢复接入仍由管理员明确执行。

迁移 0025 增加 realtime_sessions.route_ref，实际授权时记录选中 WebSocket 上游地址的 SHA256 标识，不记录地址明文，不回填旧会话。OD_INFERENCE_MONITORS 可选 gateway_upstream，必须与当前服务部署配置的实际上游地址精确匹配且唯一；不根据主机名、IP 或 GPU 推断。该关联仅代表网关路由端点，反向代理后的物理主机不一定唯一。历史旧版本租约无归属，仍依赖服务级排空。当前仅提供内部归属统计基础，未改变实际路由选择或服务级重启约束，未实现实例级独立准入、负载均衡、故障摘除或实际推理探测。升级需迁移数据库并更新所有 Console API 实例，原生模型无需重启。实际 Docker/GPU 与视觉验收待验证。


#### 实例级维护与 Stage 运维联动（待验证）

迁移 0026 扩展 service_maintenance.service 字段以容纳 r: 加 64 位路由哈希；暂停状态持久化且与服务级门控独立。数据库降级前必须解除所有实例暂停，否则拒绝降级。Console 管理员 GET /api/admin/inference/maintenance/instances/list 读取显式绑定 gateway_upstream 的 Monitor；PATCH /api/admin/inference/maintenance/instances/{monitor_id} 采用与服务级一致的 paused/version/confirm，并写 inference.instance.pause/resume 审计。实例面板每5秒刷新当前端点有效租约和本服务未归属租约数。只有端点暂停且两项均归零时显示实例网关排空。未配置绑定不提供实例控制；必须配置直接、独占的实际 Head 端点，不能把负载均衡器地址当成物理主机。服务暂停仍优先，恢复某实例不会恢复整个服务。SDK 与浏览器票据/连接均执行端点门控，已有连接保持续租，拒绝不消耗已有票据。Stage 新重启或人工解除允许服务整体排空或实例独立排空；同服务未解决任务继续阻止新重启及恢复，配置身份发生变化时保守阻止所有服务恢复。真实模型运行、直连客户端及其他网关需管理员独立核实。修改绑定前先结束维护任务和解除旧实例暂停；否则旧路由暂停记录会保留，需恢复原绑定处理。当前仍使用固定路由，暂未实现同模式多实例负载均衡或自动摘除，暂停唯一可用路由会拒绝其新连接。前后端及真实 WebSocket 模拟上游回归用例已添加，生产 GPU 和完整 CI 待验证。


#### 多实例路由池及自动摘除（待验证）

可选 OD_GATEWAY_ROUTE_POOLS='{"aura":["aura-a","aura-b"],"cascade-local":["cascade-a","cascade-b"]}'。每个 ID 须对应 OD_INFERENCE_MONITORS 中相同服务及 profile 的专属直连 Head WebSocket gateway_upstream；全局最多 8 个 monitor。未配置池保持原固定路由（不增加强制健康门控），已有 OD_AURA_UPSTREAM/OD_CASCADE_UPSTREAM 若仍设置则必须为对应池成员；cascade-api 继续按应用绑定的模型及签名 Worker 路由，不跨模型负载均衡。实例地址仅服务端配置，不由客户端传入。迁移 0027 创建 gateway_route_health，全部 Gateway 副本共享 PostgreSQL 样本，使用数据库时间、拒绝旧结果覆盖新结果，监控身份变更不复用健康记录。后台约每5秒（另加请求耗时）并发采集固定 /health 和已校验 Monitor Native readiness；无可路由 Stage、预热未完成、任一必需容器不可用、监控不可达或无 Native 就绪快照均不可分配。单次失败立即摘除，至少间隔5秒的连续成功观察恢复；样本超过20秒视作未知并拒绝分配。每次选路在 access advisory lock 内排除服务/实例维护及不可用端点，以有效网关租约最少者优先，平局按路由哈希稳定排序；票据不预留实例，连接时重新选择并写入租约。无可用健康实例返回 no_healthy_instance，关闭码1013。既有会话不会自动迁移、重放或被健康采样强制关闭。实例面板展示健康/摘除/恢复观察/未知/固定路由。HTTP + Native 注册观测不是实际模型推理；生产升级仍需管理员确认真实生成。所有 Gateway 副本须同步升级并使用相同配置。实际 GPU 流量分配、故障切换与性能待验证。


#### Native 实际生成探测（待验证）

管理员可在已明确绑定独占 gateway_upstream 的 cascade-local / aura 实例进入维护并排空后，从实例面板发起文本或文本与音频探测。服务端固定使用部署 Native model、随机合成测试标识和无工具会话，不接受用户自定义 prompt、目标 URL、模型或凭证，不跟随重定向，不使用环境代理。POST /api/admin/inference/native-probes/{monitor_id} 使用 CSRF、confirm=true、32位随机 id 和 mode（text / text_audio）；GET /api/admin/inference/native-probes 返回每个当前配置实例最近一次探测。迁移 0028 持久化最新结果、探测状态、TTFT、TTFA、总耗时及有限错误码，不保存生成文本、音频、提示词或原始上游报错。会话最多约30秒，限制事件、文本、音频及帧大小；必须完成回复且包含随机标识，音频模式还须收到有效 PCM16 音频。请求提交与观察分别写入审计。全平台身份域同一时刻最多一个手动探测，同实例30秒冷却；先在 access 锁内确认排空并提交持久 guard 再访问 Native，探测执行时阻止恢复接入及新的 Stage 重启。异常中断最多保守阻塞180秒后显示 unknown，不能视为成功；必须人工确认残留请求已结束。探测结果不自动改变路由池健康状态、不自动恢复接入、不等同 ASR/全双工/语义正确率验证。API 级联暂不开放该探测，避免绕开模型和 Worker 签名绑定。正常生产会话不触发周期性生成探测。实际模型及音频播放验收待验证。


#### 路由池滚动维护安全前置（待验证）

启用 route pool 的服务，在实例独立维护而全服务未暂停时，Stage 重启前必须至少有一个其他未暂停、健康且样本未过期的池成员；无健康备用实例时拒绝在线重启，管理员仍可明确进入整服务维护后执行停机维护。该检查不代表备用实例具有足够算力，也不能保证重启期间不发生新的故障。路由池内本次维护期间已恢复可路由或人工解除的 Stage 重启，需要更新的健康观测以及重启后通过的 text_audio 实际生成探测才可恢复对应接入；全服务恢复时也检查本次维护内重启且未独立暂停的池成员。没有重启的普通暂停/恢复不需要生成探测。非池固定路由不新增此恢复前置。禁止在实际生成探测运行中恢复接入或开始新 Stage 重启。当前为受控的逐实例、逐 Stage 手动滚动流程（暂停、排空、重启、确认健康、生成探测、恢复），未实现自动多实例批量编排或更换镜像版本。

#### 自动滚动 Stage 重启（待验证）

迁移 0029 增加 rolling_jobs。管理员在服务详情选择一个 Stage，确认后按 OD_GATEWAY_ROUTE_POOLS 服务端顺序处理整个池，至少两个实例、所有成员均须配置独占 Head 端点与 Control Agent，启动时全池健康且无暂停、未解决运维或运行中探测。POST /api/admin/inference/rolling-jobs（202，id、service、stage、confirm=true）只创建任务；GET 同路径及 /targets 查看历史及可操作范围；POST /{job_id}/stop 提交停止后续任务意图。持久化记录计划身份、当前游标、阶段、门控版本、子操作 ID、超时和审计。后台每5秒推进一个步骤（另加请求耗时），PostgreSQL session advisory lock 串行化多 API 副本；每次暂停/恢复和命令意图在 access 锁内校验，子命令与阶段意图同事务提交。Console 重启后观察既有重启任务，不自动重发；探测中断等待其 guard 到期后失败，不自动重复探测。逐实例暂停并等待有效会话及未归属会话排空（最长10分钟），确认健康备用实例，重启单一 Stage（最长25分钟），等待新健康观测（最长120秒），执行一次文本+音频实际探测（30秒请求、210秒状态阶段上限），再校验门控版本、健康及实际生成通过后恢复。任务失败、超时、配置变更、发起管理员失权或管理员停止时不进入后续实例，不自动解除当前暂停；已发出的重启/探测不强制取消，原运维 guard 仍生效。同一身份域只允许一个活跃任务，执行期间拒绝手动门控修改、发起重启、人工解除及探测，允许查看记录及停止任务。结束后可使用现有手动流程核查恢复。支持 cascade-local / aura，不跨模型、不中断活跃会话、不自动扩容，不保证健康备用实例有足够资源或未来不故障。当前 Agent 仅支持 Docker restart 原容器，不支持替换镜像、Head 重建或新版本回滚；镜像升级需独立受控部署能力，本功能不得称为滚动镜像升级。真实双机 GPU、故障恢复及部署验证待完成。


Stage Control 与本地主机维护使用同一个空锁文件，保留 inode；修复旧部署的 0600 锁文件为其他用户可读，避免已移除 CAP_DAC_OVERRIDE 的容器无法以只读方式打开它。仅锁文件放宽读取权限，不改变 token、环境文件或目录的凭据权限。部署目录及锁文件应由可信部署者控制。


#### 宿主机受控镜像升级原语（待验证）

固定命令 `OMNI_CONFIRM_DRAINED=1 sh scripts/stages.sh aura upgrade`（也支持 cascade_judge_9b）。管理员须先在 Console 暂停并排空实例、阻断直连入口、确认备用实例仍可承接流量；宿主机命令不会自行访问 Console 或解除门控。部署者先将 .env.unified 中唯一 OMNI_IMAGE= 设置为可信的 `registry/repo@sha256:<64位摘要>`（拒绝可变 tag 和冲突环境覆盖），保存旧部署配置和 release digest 用于人工回退。命令持有宿主机维护锁，校验当前 profile、单副本运行基线；先拉取固定镜像并取得实际 image ID，再停止 Head 与全部 Native Stage，确认旧进程全部停止，保留数据卷，使用 Compose 固定版本整组重建（不构建、不再次 pull），验证新 Head 代际、所有 Native 容器实际 image ID、运行状态及新的 Native 路由就绪状态。任何不确定结果都返回失败，不自动降级或恢复网关接入。运维人员仍须在 Console 执行实际文本+音频探测后手动恢复，再升级下一台。本命令不是远程自动镜像发布。API 级联、跨版本配置兼容及真实 GPU 待验证。若在停止前失败，应恢复原持久部署配置再做其他运维；停止后失败须人工核查，不应混用不同版本 Head/Stage。


#### Console 自动滚动版本发布（待验证）

在原滚动任务状态机增加整实例 release 操作；普通单 Stage 重启保持兼容，无需新增数据库迁移（0029 的计划 JSONB 保存已批准发布指纹，Stage 操作复用原有持久化日志）。默认禁用。配置流程：

1. 部署者在每台目标宿主机备份原 .env.unified 和部署配置，明确批准新镜像的不可变 digest，将每台 .env.unified 唯一 OMNI_IMAGE= 设置为同一镜像引用，并先在宿主机 docker pull 该固定引用。模型、部署 YAML、GPU、缓存、网络、协议兼容由部署者提前验证；不由 Console 修改。不要在发布期间编辑配置或执行其他本地维护。
2. 构建/拉取新版 Stage Control 镜像，确认没有未结束操作，再在各部署目录执行 CONTROL_RELEASE_ENABLED=1 sh scripts/stage-control.sh start aura（或 cascade_judge_9b）。这是显式主机 opt-in；使用只读部署目录 bind mount、相同绝对宿主机路径和 DAC_READ_SEARCH（仅为读取非 root 所有的 0600 部署配置，不修改凭据权限）。Agent 已持有 Docker socket 等价宿主机 root 权限，必须仅部署在可信专用网络；不提供通用 shell 或 Docker API 代理。镜像预拉取避免挂载宿主机 Registry 凭据。正常 Stage Control 不挂载部署目录。关闭该能力前确保没有未完成发布，再以原命令（不带 opt-in）重新创建 Agent。
3. Console 设置 OD_ROLLING_RELEASES（如 {"aura":"registry.internal/omniduplex@sha256:<64位小写十六进制摘要>"}），并在每个池成员 OD_STAGE_CONTROLS 条目设置 allow_release=true。至少两个成员、专属 Head 端点、可用 Monitor 和 Control Agent。重启 Console API 载入配置；同一身份域所有 API 副本必须使用一致配置和代码。默认无 release 入口。
4. 推理服务详情的自动滚动任务选择「整实例版本发布」，界面显示部署者批准的固定引用及执行顺序。请求只含 service、stage=release、expected_release_ref（发布引用指纹）、id、confirm，不允许任意镜像地址、命令或参数。任务入队后、暂停任何实例前，后台验证每个 Agent 的 profile、已批准指纹、预拉取镜像及单实例基线；每轮切换前重复全池预检。预检失败在任务记录显示 failed，不关闭未开始实例。慢速远程观测在接入事务锁外执行，进入事务后重新核对任务、租约、门控、健康及身份；配置身份改变使任务停止。每个实例排空后再核对旧 Head 代际，先持久化命令意图，再 POST /v1/control/upgrade。Agent 固定脚本在宿主机维护锁下使用已有预拉取镜像、重建整组 Head/Native Stage、检查实际 image ID 及新 Head 就绪，读取 POST 同 ID 不重复执行。Console 只 GET 原任务 ID 观察结果；升级最长40分钟状态等待，不确定结果人工核查解除至少40分钟。实际生成探测前后均交叉核对 Agent 与 Monitor 的新 Head 代际、批准镜像和健康状态，确认探测后没有更换 Head，才恢复流量并进入下一实例。失败、停止、超时或身份变化时保留目标暂停；不自动回滚、重发、删除数据卷或切换镜像。重新启动发布任务可能重建已经处于批准版本的实例，需管理员确认。
5. 失败后先停发后续任务、核查宿主机，依据旧 digest 与备份配置手动回退，确认所有 Native 容器一致且生成探测通过后再恢复。真实多机 GPU、私有仓库访问、跨版本兼容、只读挂载/文件权限及故障恢复须部署验收。该发布只更新 Native Head/Stage 容器，不负责 Console、WebUI 或其他外部服务的版本升级。


### 纯工具调用的原生请求 Trace（待验证）

在 Native Cascade / AURA 的 function call 发布路径上，将产生该 call 的 model_result 自身的 Stage 快照附加到现有 `response.function_call_arguments.done` 的可选 metadata。纯工具调用响应及带播报前缀的工具调用都使用明确的请求引用，不借用最近的文本或音频请求。旧版上游、没有有效 Stage 快照时保持原有事件；不在工具参数、历史消息中写入 Trace，不导出原始请求 ID、工具参数或结果。Console 继续通过 response ID 将工具记录与对应响应关联，数据库按请求引用分别保存 Stage 快照；多请求响应不合并 Token 计数。本批不新增数据库迁移、不依赖 OTEL 或外部监控，也不宣称建立了 MCP 与原生 Request 的 OTEL 父子 Span 或精确工具续接关系。固定上游两处发布路径的守卫检查和数据库采集回归覆盖本批；真实模型工具调用与镜像构建待验证。


## Console History 路由（待验证）

生产控制台采用无 Hash 的真实路径，例如 `/providers`、`/services/aura`、`/apps/{id}/keys`、`/playground/{id}`。侧栏、应用详情、下拉切换等使用同源 History API，支持前进、后退、直接访问和刷新；链接保留真实 href，浏览器可正常在新标签打开。已知旧书签（`/#providers`、`/#apps/{id}/keys` 等）在入口使用 replaceState 转换，不新增历史记录，不把任意 Hash 转成请求路径。根路径的登录、准入与默认页面保持原行为，OIDC 回调及退出不变。Nginx 现有 `try_files $uri /index.html` 支持深链接；外部反代需将这些页面路径原样转发到 Console Web，不能只转发根路径。API、认证、Realtime WebSocket 和静态资源路径保持原状，无数据库或 Native 镜像变更。离线设计原型和组件示例保留原有 Hash 锚点。CI 与实际反向代理部署待验证。

## MCP 管理闭环（待验证，迁移 0031）

迁移 0031 继承 Provider 凭据迁移 0030。控制台 PostgreSQL 为 MCP 配置的唯一数据源：完整 Endpoint（包括 query token）与 Authorization 作为一个连接对象，使用现有 issuer 私钥卷、RSA-OAEP 和 AES-GCM 加密存储，密文绑定独立 MCP 服务 ID。数据库另存主机及是否配置 Authorization 等摘要，管理接口不回显完整 URL 或凭据。私钥不可随意删除，需与数据库分别备份并匹配恢复。已有密文而私钥丢失时拒绝解密或生成替代私钥。环境变量 OD_MCP_CONNECTIONS 不再读取。旧连接槽在数据库中没有原 URL，迁移会停用旧服务并清理工具目录、授权；升级后在页面重新填写、启用、发现、开放并授权。降级不会恢复旧槽或把私有服务变成全局服务。

管理员可在「MCP → 注册 MCP 服务」登记 HTTP(S) Streamable HTTP 连接，填写可选 Authorization；支持 query token。共享范围可选全局或同一身份域内指定的已启用用户。仅可信管理员可注册或修改连接，普通用户只能为自己的应用授权全局及本人私有工具，不向普通用户开放任意网络地址。更换地址时须明确替换或清除原 Authorization；修改地址、凭据、前缀清除旧目录和授权，改变共享范围清除旧应用授权。工具默认不开放，新应用默认无授权，应用最多 32 个工具。运行时按服务版本、用户、应用、API Key/登录会话和工具授权复核后解密执行，客户端不提供服务地址和凭据。

在 MCP 卡片选择「Schema / 测试」，先读取真实 Schema，再提供 JSON 对象参数并明确确认，实际调用远程工具。测试可能产生外部副作用，不会自动重试；请求、结果状态及目标 ID 写入审计，参数/结果正文不入审计，诊断结果有大小与时间上限，对已配置凭据执行尽力脱敏。管理员必须使用无敏感信息的测试数据。服务和单工具展示引用应用数，应用卡片展示已授权且目录可用的工具数，密钥详情显示继承的工具；这些计数不等同于在线健康检查或实际调用成功数。

连接不跟随重定向、不使用环境代理；支持内网是可信管理员的部署边界，而非 SSRF 沙箱，生产网络应限制 Console 出口到已批准 MCP 服务，禁止访问云元数据和敏感管理端点。OD_MCP_EXECUTOR_ENABLED 仅保留为可选全局紧急停用开关，新部署默认开启；已有显式 false 的环境需删除或更新并重建 Console API。独立 Native/WebUI MCP 配置不受 Console 管理。更新需升级 Console API/Web 与数据库，不需要重启推理模型。CI、视觉验收与真实远程 MCP/Native 联调待验证。


迁移 0038 增加可空 `users.username`，本地管理员从已有凭据表安全回填，OIDC 账号保留原身份和姓名，重新登录后更新。UserInfo 可选读取限制为 issuer 同源且不跟随重定向，校验 `sub` 与已验证的 ID Token 一致；异常不阻断已有 OIDC 认证流程，也不持久化访问令牌。诊断日志仅输出固定原因码或 HTTP 状态，不输出身份资料、访问令牌或响应正文。此字段不用于鉴权或用户合并。升级需同步 Console API、Web 和数据库迁移，Native 镜像不变。

## 统一账号展示（待验证）

用户管理列表、详情标题、操作确认、待审批提示、审计操作者与账号目标、仪表盘应用及会话所有人统一使用已同步的登录用户名。用户详情分别展示用户名和姓名，保留邮箱、登录方式、角色及状态。用户目录支持用户名/姓名/邮箱搜索；审计及会话搜索同时支持用户名和原姓名。未知用户名显示「未同步」，涉及审计或所有人识别时附内部 ID 以便追溯，不以姓名或邮箱前缀猜测。审计 API 保留原 actor_name/user_name 字段，新增可选 actor_username/user_username；账号历史记录新增 actor_username，所有标签为查询时的当前资料，不是历史快照。用户 ID、issuer、subject、角色、应用归属、密钥及既有事件不变。无数据库迁移。

## MCP V3 卡片目录与统一凭据预览（待验证）

迁移 0039 为 MCP 服务增加图标及成功更新目录时间，为工具增加脱敏说明和参数 Schema。既有工具 ID、应用授权与服务启停保留；旧全局工具白名单不再由 UI 管理，迁移使已发现工具可供应用选择，新发现工具默认可选择，但新应用仍无授权。保留旧 allowlist/inspect API 兼容现有客户端。目录更新保留同名工具 ID 与授权、删除消失工具及相关授权，连接或命名前缀变化仍清空旧目录。注册及连接变化后 UI 尝试更新，失败保留已保存配置并提示重试。已有服务点击更新即可补齐元数据；无记录不伪造更新时间。工具详情只读，不发起工具执行。
 
服务端优先读取 MCP initialize.serverInfo.icons，接受有界 raster data URI 或同源图标 URL；否则尝试同源 /favicon.ico。禁用重定向及环境代理，不发送 Endpoint query/Authorization，不将远端 URL 交给浏览器，不支持 SVG；失败回退通用图标，网络失败不影响成功的工具发现。配置仍在数据库加密存储；管理员响应仅包含 MCP URL scheme/host、遮挡后的 path/query，以及 Authorization 和 Provider API Key 脱敏摘要。普通供应商 URL 保持现有公开 API 根地址约束。前端回显掩码，原值不变不发出凭据字段；替换输入完整新值、清空可选凭据表示删除。后端拒绝掩码作为新凭据，保留原有地址变更时防止复用旧凭据的校验。工具描述和 Schema 受大小限制并对已配置凭据执行尽力脱敏。升级只重建 Console API/Web 并迁移数据库，不要求重建或重启推理模型。

MCP V3 展示修复：原始 Schema 解析 JSON 后格式化，显示可读中文；去除详情底部重复提示，不改变只读语义。图标统一自动发现，不内置服务品牌映射。优先 MCP initialize.serverInfo.icons、同源 favicon 和首页 icon/Apple touch icon；再使用离线 PSL 提取 ICANN 注册域名，尝试 HTTPS 主域名及 www 官网；最后参考 [Dify 自动图标获取](https://github.com/langgenius/dify/blob/c904bb1e4e05a7b4ffd99e5fd4b527b4aa6b4435/web/app/components/tools/mcp/hooks/use-mcp-modal-form.ts)，向 Google Favicon 索引发送注册域名（不发送子域名、端口、路径、query、Authorization），仅允许固定 HTTPS 图标索引/CDN 主机重定向。IP、未知后缀、私有 PSL 域名仅查询自身服务 origin。每阶段有耗时及响应大小上限，不接受远端 SVG/HTML 作为图标，不允许任意跨域跳转；成功获取的 raster data URI 使用已有 icon_data 数据库字段持久化。网络失败不影响工具发现；默认标志与左侧导航统一使用官方 MCP 标志的共享矢量路径，按 Console 主题继承颜色。已有服务点击「更新」即可重新获取，无需重新注册。没有新增 API 字段或数据库迁移；图标索引可能因部署网络不可达而失败，继续显示默认 MCP 图标。



## 推理控制台 V5（待验证）

依据已审核的 [V5 原型](design/console/inference-review-v5.html) 实施（仅演示数据）。服务列表每张卡汇总有效网关会话、运行容器阶段（含 Head，全部副本运行才计入）、可路由 Native Stage、近 24 小时平均 TTFA / P95 / 响应失败率；公开标识弹窗包含统一接入地址与已配置 model，不等同于实际授权。运行指标不重复展示。服务详情仍支持实例选择、部署与日志。

Native Stage 没有独立 HTTP Docker 探针时，使用 Head 的真实 readiness 观测：监控快照 120 秒、Native 45 秒新鲜度；区分无可路由、部分可路由、启动预热与未知，容器运行不能推断模型已就绪。Docker 探针与阶段级 readiness 分开标注。LLM API 本地适配器就绪不代表远端生成正常。历史响应性能、GPU 趋势各自独立全宽面板，双列图表，移动端单列；平均与 P95 实线/虚线、GPU 显存 GiB，缺测不填零，真实零保留。

Stage 运维明确显示未进入维护、会话排空中及剩余路数、网关已排空、未知或不支持。排空仅意味着暂停网关新接入并等待既有有效连接结束，不代表直连或原生请求全部结束；API ASR Worker 仍必须整服务排空，保留独立运维安全门槛。

新增管理员独立菜单「推理管理 → 告警中心」：当前告警为未恢复状态；历史告警为已恢复生命周期，通过既有持久化 alert_key 关联触发及恢复事件，缺失触发时不估算时间或持续时长。返回最近 100 条事件及最多 500 当前状态；保留 30 天。通知记录单独查看投递状态、错误码、累计尝试次数、时间与详情，无完整逐次请求日志或密钥。系统设置 → 告警通知仅提供规则和 Webhook 渠道配置；MCP 调整到个人分组但仍仅管理员，后端角色与身份域隔离不变。

无新增数据库迁移；升级 Console API 与 Web，推理模型无需重启。真实监控采集、线上运维及部署视觉验收待验证。
