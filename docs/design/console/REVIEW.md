# OmniDuplex 控制台设计档案

2026-12-13 · 交互设计稿 · UI 1.2

[声纹 · 界面规范](design-system.html) 提供双主题色板、排版、布局、控件、列表、图表与 81 枚可下载 SVG。原型与规范页共用 [主题变量](ui/tokens.css) 和 [图标源文件](ui/icons.js)。登录与准入也加载共享主题和浮层样式，请保留 ui 目录。

解压后直接打开 [index.html](index.html)。页面可按分组、关键词、主题和屏幕宽度浏览。点击页面封面打开交互稿，操作快照为静态图片。浏览器刷新后恢复示例数据。历史探索和前五页独立稿保留在 [早期档案](archive-01-05.html)，综合交互以 [控制台](console.html) 为参考；已更新的专项以各专项审核稿为准。仪表盘用量口径以 [D-06 / D-07 审核稿](dashboard-usage-approved.html) 为准。

## UI 1.2 验收

- [业务异常与恢复](design-system.html#business)包含仪表盘、Playground、供应商、MCP、推理服务、应用密钥、应用日志、用户审批与审计日志 9 个交互场景。异常通过 issue 参数在预览页触发，不增加正式导航入口。重试只模拟恢复。测试覆盖 1440、1001、390、320 px 的深浅主题。
- [用户管理](console.html#users)可组合角色、状态和姓名或邮箱查询。选择管理员与待审批验证空结果，再清除筛选。
- [审计日志](console.html#audit)支持今天、近 7 天、近 30 天和自定义起止日期。时间范围包含首尾两天。选择 2026-12-12 当天可检查角色变化；选择今天并筛选拒绝可检查未变更提示。历史记录仅展示示例摘要。

- 在[弹窗与抽屉](design-system.html#layers)试用普通确认、表单、危险确认、用户详情和轮次追踪。对话框共享 [odDialog](ui/components.js)，[控件](ui/controls.css)与[浮层](ui/components.css)使用同一组主题变量。
- 在[反馈与状态](design-system.html#states)检查提示、弹出菜单、分页边界、加载骨架与七种通用状态。示例仅修改当前网页中的模拟数据。
- 桌面常规操作高 40 px，紧凑操作高 34 px。粗指针设备或宽度不超过 1000 px 时，按钮目标至少 44 × 44 px。原生表单、图表数据点与文字链接按各自交互方式验证。
- 离线 Chrome 检查五种浮层在 1440、1001、390、320 px 下的双主题、表单校验、取消焦点、Esc 关闭和焦点返回。截图关闭过渡动画。历史稿件不计入当前验收范围。

## 推荐走查路径

| 场景 | 操作与预期 |
| --- | --- |
| 登录与权限 | [登录](01-login.html) → 模拟认证 → 进入仪表盘。[首次使用](console.html?role=user&new#sessions)引导创建应用。登录帮助可选超时和取消。头像可切换普通用户与管理员。[普通用户直达系统设置](console.html?role=user#settings)显示 403。 |
| 创建与接入 | [创建应用](console.html#create) → 选择本地级联、API 级联、端到端或 AURA 2。只有 API 级联选择外部 LLM。在[应用列表](app-session-settings-review.html?view=list)按名称或 App ID 搜索应用，在[快速接入](console-marked-layout-approved.html)复制地址、管理密钥或打开接入文档。从[日志](console.html#usage)按状态筛选当前应用的会话并查看详情。在「我的应用」卡片上停用或启用应用。 |
| 逐轮性能 | 点击助手回复下方的性能图标，切换首包视图和完整瀑布图，查看 TTFT、TTFA、E2E-TTFT、E2E-TTFA。[Playground 审核稿](playground-conversation-review.html) |
| 调试与异常 | 从底部输入框开始通话，也可开启文本输入直接发消息。连接后顶部出现声纹。展开对话内的工具行，检查成功、失败与调用输入输出。[Playground 审核稿](playground-conversation-review.html) |
| 模型供应商 | [供应商](console.html#providers) → 连接配置或批量导入 → 获取模型列表 → 筛选 LLM 或 ASR 并选择 → 保存。也可手动添加模型、设置独立凭据、测试、启停、查看余额。已绑定模型不能移除。验证、余额和导入均为本地模拟，请勿输入真实密钥。 |
| MCP | 管理员进入[MCP](console.html#global) → 管理服务 → 查看 Schema 与测试。保留默认 JSON 预览成功响应，输入空对象查看字段校验。普通用户在[应用工具](console.html#tools)勾选已开放的工具。 |
| 小时趋势 | 在任意一张小时图上移动指针、拖动或使用方向键，对照同一小时的会话数和轮次数。会话按连接时间、轮次按输入时间归属。Token 为模拟输入和输出合计，可在连接信息和逐轮追踪查看。 |
| 对话追踪 | [会话详情](console.html#trace)展示多轮示例转写和连接信息。点击任一轮查看耗时、工具调用与事件，抽屉内可切换轮次。时间线可按轮次筛选，连接事件始终保留。 |
| 用量范围 | 在 [D-06 / D-07 仪表盘用量稿](dashboard-usage-approved.html) 切换普通用户和管理员：同一身份域的平台汇总、应用筛选和饼图完全相同；应用级会话明细单独筛选，权限与入口以[平台会话和 Trace 审核稿](platform-session-trace-approved.html)为准。历史综合交互稿保留原有演示，不作为此项验收依据。 |
| 推理运维 | [推理服务](console.html#services) → [服务详情](console.html#instance/0) → 模型与 Stage → [阶段和容器副本详情](stage-details-no-logs-approved.html)，详情不提供日志入口。切换实例和阶段，暂停和继续。部署模型在这里只读。 |
| 管理策略 | [系统设置](console.html#settings) → 站点与品牌、准入与并发、日志保留。缩短保留期限或开放自动准入需确认。 |
| 通用状态 | 档案单列首次使用、加载中、加载失败、403、404、500、登录过期和维护。加载中保留静态骨架，可手动完成加载。 |

## 覆盖范围

- 3 个登录与准入视图、26 个控制台业务视图、7 个通用状态，另含普通用户与首次使用对照稿。每个视图提供桌面和手机、浅色和深色四份截图。另附 44 张操作快照。
- 使用离线 Chrome 检查 34 个控制台视图和普通用户与首次使用对照稿在 1440、1001、390、320 像素宽度下的渲染与横向溢出。检查档案 83 张卡片和 327 个本地链接。
- 走查应用创建、编辑及删除确认，密钥轮换与吊销，服务和模型配置，用户审批与角色切换。新增操作在 1440、390、320 像素下检查。另测深色登录跳转、调试重连、跨应用清理与管理页访问限制。
- 此稿只在浏览器内模拟，不连接 OIDC、推理服务、真实工具或数据库，不采集声音。页面上的能力、性能、配额和保留期限为演示值。自动启用普通用户是可选设计，默认仍需审批。部署和接口能力需在实现阶段验证。

## 用户管理实现的视觉验收

生产路由 `/users` 的像素基线覆盖 [1440 浅色](previews/users-1440-light.png)、[1440 深色](previews/users-1440-dark.png)、[390 浅色](previews/users-390-light.png)和 [390 深色](previews/users-390-dark.png)四份设计稿。核对桌面左侧分组导航、顶部面包屑、账号入口、审批人数、筛选、列表和审批提示。手机端核对折叠导航入口、纵向筛选和卡片顺序。通知和其他未接入的模块入口按当前交付范围隐藏，表格显示接口提供的最近登录时间。

[生产页面截图基线](../../../console/tests/baselines/users)使用固定的管理员和用户列表数据，由 [CI 工作流](../../../.github/workflows/console-design.yml)校验。视觉差异需要与对应设计稿复核后再更新基线。

## Provider UI v1.8（用户审核通过，已实现待验证）

本版以 2026-12-15 用户批准的交互稿 OmniDuplex-Provider-Review-v1.8.html 为准，保留 UI 1.2 共享导航、品牌、明暗主题及组件。供应商排序 vLLM、千问、DeepSeek、硅基流动、MiniMax、Xinference。模型目录仅模型 ID、类型、启用小开关、引用应用；无别名、独立凭据、绑定状态、能力测试、模型详情操作列。启停请求保持隐藏的历史 alias、Thinking 与独立凭据，不能因界面精简覆盖。停用有引用的模型先确认。批量添加复用 discover/import；连接配置仅 URL 和 API Key，留空保留原值；不提供清除密钥复选框。无 Provider 用量统计界面，后端接口及数据保留。仅显示已接入官方余额 API 的供应商（DeepSeek）；小图标原位刷新，不弹窗不跳转，不把缺测当零余额。

新增管理员 GET /api/admin/providers/{provider_id}/models/{model_id}/apps?page=1（每页20条，同 issuer、包括停用应用、计数和列表共用引用规则）；非零引用数字弹出带应用名称、图标和类型的列表，点击进入 /apps/{app_id}/model。自己的应用进入原有可编辑模型配置；非本人引用应用通过 GET /api/admin/providers/referenced-apps/{app_id} 读取同 issuer 且仍有 Provider 引用的最小模型配置，只读、不暴露密钥、工具或会话内容，不放宽既有应用写权限。应用绑定变动刷新 Provider 引用数据。应用创建和模型配置支持独立 LLM、ASR（默认本地；远程失败不自动回退），有流水线预览。会话详情呈现独立 ASR 识别尝试及关联响应观测状态，推理运行监控独立显示辅助 CPU Worker，支持原有维护排空后的日志与重启；不混入 GPU Stage 编号。

新增权限、引用列表和只读详情后端测试；浏览器测试覆盖模型开关、确认、引用弹层、导航、余额刷新、ASR 绑定，以及 1440×920 / 390×844 双主题截图。没有新增数据库迁移，不改变既有 Provider API 的隐藏功能。原型文件及截图此前在对话中审核，仓库此次记录批准范围；原历史 UI 1.2 交互稿和其他视觉基线未重写。CI 和生产供应商联调结果待确认。


## 推理服务详情重构（2026-12-15 用户审核通过，已实现待验证）

以[用户批准的独立交互原型](inference-detail-approved.html)为验收依据。保留原共享导航、明暗主题和服务列表。详情顶部四个核心指标区分服务级与选中实例；运行概览合并 Docker、Native 可路由及 Stage 进程显存，GPU 主机资源右侧展示，小屏改为纵向卡片；容器 ID、健康检查、启动时间、重启次数进入详情抽屉。随后批准的[阶段详情修改](stage-details-no-logs-approved.html)移除阶段和容器副本详情的日志按钮及面板；其它已有入口及运维 API 不变。单个 Stage 多副本不重复累加显存；API ASR 独立 CPU Worker 不计入 Native Stage 编号。性能与资源、告警、运维独立 URL，实例切换不重启模型，保留现有深链接与全部服务入口。告警规则复用版本校验与确认策略，移入 Dialog；旧地址的历史活动告警仍按后端原语义展示为待确认，不伪造恢复事件。维护排空、Stage 重启、实际探测及滚动任务仍使用原权限和后端保护。未配置、陈旧和部分采样失败均不填造数；无 Healthcheck 不代表故障。本次没有修改后端、数据库或 Native 模型镜像。

新增 Playwright 响应式、明暗主题、实例选择、部分采集、抽屉焦点、规则保存及普通用户深链接权限回归；保留历史性能、日志、重启及滚动任务业务断言并调整入口。新测试附截图用于与审核稿人工比对，未自动覆盖历史像素基线。独立审核稿以当时的共享主题和浮层样式快照归档，旧完整原型及其旧截图仍为历史记录。环境无法直接 clone GitHub 或安装依赖，本地 npm run verify 和生产页面渲染未执行，待 Console design CI、截图复核及部署验收。


## 登录用户名展示（2026-12-15）

沿用现有账号菜单和「我的账户」布局，仅将两处平台用户 ID 替换为真实登录用户名。原型使用虚构的 demo_admin / demo_user；生产值由已验证 OIDC 或本地凭据同步。既有 OIDC 未同步时显示「未同步」，账户详情提示重新登录；不把邮箱、姓名或 subject 当作用户名。姓名、角色、权限及数据库 ID 保持原含义。更新共享原型与前端验收，受影响的用户管理截图需实际检查后才更新。

## 登录页双入口（2026-12-15 用户审核通过，已实现待验证）

以[更新后的交互原型](01-login.html)为验收依据。保留 54% / 46% 品牌声波与表单双栏、暖白及石墨主题、390 px 表单、9 px 控件圆角。首屏直接显示本地用户名和密码、52 px 主要登录按钮、分隔线及次级「通过 SSO 登录」；密码显示切换支持键盘，错误清空密码保留用户名。未初始化本地超级管理员时[仅显示 SSO](01-login.html?local=disabled)，[错误状态](01-login.html?state=error)可直接预览，[深色](01-login.html?dark)与 900 px 以下隐藏声波布局同生产。原型只模拟认证，不发送凭据。历史静态登录缩略图仍保留并标明历史版本；真实页面新截图由 Playwright 测试附带，待 CI 和人工比对，不覆盖旧像素基线。底层 OIDC、本地管理员 scrypt 认证和审批逻辑保持原样。无新增数据库迁移或 Native 镜像变更。本地环境不能 clone 仓库或安装依赖，未执行完整 npm run verify。

## 统一账号展示（2026-12-15 用户确认，已实现待验证）

以登录用户名替代用户目录、详情、确认弹窗、待审批及审计中的姓名主标识，保持原布局；详情明确分列用户名和姓名。用户名缺失显示未同步，审计保留内部 ID。目录搜索支持用户名、姓名及邮箱。原型使用虚构用户名，配套真实 API 字段，不改变认证授权。受影响的用户管理明暗主题、桌面与窄屏截图按实际差异验收，不改其他基线。

## MCP V3（2026-12-15 用户审核通过，已实现待验证）

以用户批准的 OmniDuplex-MCP-Review-v3.html 为验收依据。MCP 主页面三列服务卡片，响应式两列/单列；仅名称、自动获取图标、标识符、工具总数、服务级去重应用引用、上次目录更新时间与启停状态，不在卡片展示 URL。点击打开共享 Drawer，显示脱敏 Endpoint/Authorization、服务级启停、管理及更新。目录每行名称和说明，点击共享 Dialog 展示参数名、类型、必填、描述和可展开 JSON Schema，不实际执行工具。去除单工具开关、工具白名单和 Schema/测试独立入口。应用仍按工具逐项选择，既有调用授权不自动扩大。管理弹窗名称旁放图标，Endpoint 和 Authorization 脱敏回显后直接编辑，保持原值则不提交，清空 Authorization 可移除；禁止把修改过的掩码作为真实凭据。Provider URL 和脱敏 API Key 在摘要及配置弹窗展示，API Key 使用相同直接编辑规则。明暗主题与窄屏沿用共享规范。旧接口为兼容保留；现有工具在迁移时变为应用可选择，新应用仍默认无授权。真实图标获取、后端测试、生产浏览器及截图待 CI 和部署验证，不改历史视觉基线。

### MCP V3 部署验收修复

按用户标注恢复既有审核稿的可读中文 Schema 和精简工具详情：JSON 重新格式化而非直接显示转义文本，删除底部重复提示。所有服务图标动态发现，不预置品牌和域名映射；未获取图标时、注册弹窗默认图标及左侧 MCP 导航统一采用用户指定的 MCP 协议标志，路径取自 [MCP 官方 favicon](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/favicon.svg)（blob a280d7fdb5bd14d93d1289838f0b23850f3f8d01），按共享 24 单位画布和 currentColor 适配明暗主题。其余导航、服务卡片、抽屉和弹窗布局保持 V3 批准稿不变。同步共享原型导航及图标库，新增回归测试覆盖自动发现、转义中文、默认标志与动态品牌图标；不批量覆盖视觉基线。真实远端图标发现和部署验收待验证。


## Playground 对话与会话配置

当前走查使用已审核的对话、应用列表与会话配置原型，页面以模拟数据演示。逐轮先后顺序和延迟口径见控制台规划。 [Playground 对话](playground-conversation-review.html) · [应用详情和列表](app-session-settings-review.html) · [逐轮数据归属](../../CONSOLE.md#playground-逐轮数据归属)

[会话可读性审核稿](session-readability-review.html)中的 Realtime 事件宽度、工具详情与同轮展示、会话表格、用量饼图和固定 UTC+08:00 默认时区已获批准。此后加入的[应用监测](session-readability-review.html?view=monitor)、仪表盘活跃用户数、日志去图表及 [API Key 操作](session-readability-review.html?view=keys)以及[推理服务与历史告警](alert-pagination-review.html)、[MCP 服务标识](mcp-service-id-review.html)均已获用户批准。

此前的 D-22 逐轮转写与性能稿归档。 [此前审核稿](playground-review-approved.html#debug)

[Realtime 事件筛选审核稿](playground-realtime-event-filters-approved.html)沿用同一对话框，可按方向和事件类型组合筛选，显示可见与保留数量。最近 5,000 条或 2 MiB 上限与淘汰数量分别展示。筛选仅影响浏览；清空和导出作用于全部保留记录。音视频等媒体正文不进入事件历史。

## 仪表盘 D-06 / D-07（2026-12-19 用户确认）

[仪表盘用量与筛选](dashboard-usage-approved.html)记录用量页的本次基准，保留其他历史设计。管理员和普通用户看到同一身份域平台汇总，可以按应用筛选并用饼图查看浏览器 / SDK 分布。仅用应用 ID／名称作汇总筛选；此历史稿的“普通用户只见本人明细”已由下述专项审核替代。会话明细筛选独立，时间同时约束两者；首次使用提示按个人应用判断。

## 平台会话与 Trace（用户确认）

[平台会话和 Trace 审核稿](platform-session-trace-approved.html)为用户明确确认的原始互动 HTML（v1 原文件，保留评审批注）。两种角色均可通过仪表盘明细或应用详情「日志」查看当前身份域的会话与 Trace。本次只放开只读入口；其他所有人的密钥名称不显示也不可搜索，密钥、内容载荷、调试票据、管理操作与跨身份域权限不变。

## 登录与访问状态同步（D-01、D-02、D-04、D-05、D-50～D-52）

[登录与准入当前原型](access-runtime-sync.html)作为这七个状态的现行参考，支持本地账号＋SSO、仅 SSO、待审批、停用、会话过期、加载失败及加载中，原 01/02 审核稿不改。原型只模拟状态；不提交账号密码或认证请求。

## 逐项裁决后的现行视觉基准

[现行视觉基准](runtime-reference-current.html)为本次“改原型”条目的对照入口，46 项可切换桌面、手机、浅色及深色，按批准逻辑使用生产构建和本地合成场景。它是离线视觉基准，不等于完整可交互业务页。[现行交互预览](runtime-reference-launcher.html)用同一份合成夹具提供可操作的现行视图；登录准入和 [Playground](playground-runtime-sync.html#debug)另有完整离线交互稿。D-55 全站维护经用户确认不做，已经从现行原型、导航和预览索引移除；未改历史批准稿，也未移除单个服务的维护。Stage 日志、告警、凭据和讲话均为受控模拟，不代表线上 Node Agent、真实通知或声卡验收。

复现：在 `console/` 执行 `npm run build`，再用已安装 Playwright Chromium 的环境运行 `node scripts/capture-design-reference.mjs /tmp/omniduplex-design`；使用 Python/Pillow 运行 `python scripts/render-design-reference.py /tmp/omniduplex-design ../docs/design/console/runtime-reference-current.html`。不要以新图覆盖历史视觉测试基线。条目映射见 [清单源文件](runtime-reference-manifest.json)。启动只读交互预览：在 `console/` 下运行 `node scripts/preview-design-reference.mjs`，进入本机 `http://127.0.0.1:4199/_prototype/`；生产写入一律拦截，个别演示操作只返回预设合成结果。

## D-09、D-19、D-56 最新审核裁决

[现行交互稿](session-log-notice-current.html)对应独立会话详情、应用趋势和通知快捷入口。会话表保留详情抽屉，可从两个入口打开同域只读详情页；只显示现有连接事件与 Trace 元数据。应用日志可查看当前应用的浏览器/SDK UTC 日趋势，默认最近 7 天，另可选 30 天；与日志筛选独立。顶栏通知按钮只转到告警中心，无提醒点、消息、订阅或投递。告警中心权限不变。

## 全级联模式合并

[审核通过的交互稿](cascade-unified-approved.html)：统一模式、原模型来源与实例范围。原样归档，不覆盖历史批准稿。

过去的双级联命名仅保留在历史审核稿与快照中。全级联模式、SDK 标识和模型来源选择以 [本轮审核通过稿](cascade-unified-approved.html) 为准；历史图不再用于这几项的验收。

### 推理实例并发上限

以[用户批准 v3 交互稿](inference-capacity-approved.html)的运行概览并发列、运维每 Stage 设置按钮、单保存动作和重启生效提示为准（2026-12-24）。原型为模拟数据，真实实现保留旧版未上报时的缺值与权限限制；没有独立应用动作或自动重启。

## 宿主机资源

以[用户批准 v3](inference-host-resources-approved.html)为准。资源页只展示整机 CPU、内存、选定文件系统及物理 GPU；运行概览保留 Pipeline / Stage。缺测不填零。
