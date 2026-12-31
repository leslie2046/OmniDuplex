# OmniDuplex 控制台功能设计

控制台视觉与交互示例见 [OmniDuplex 界面规范](design/console/design-system.html)，可离线查看双主题和下载专属图标。

[控制台设计档案](design/console/index.html) 收录登录与准入、控制台页面与通用状态、普通用户与首次使用对照稿和双主题桌面／手机截图。下载仓库后用浏览器打开该文件即可离线查看。前五页的独立方案保存在[早期档案](design/console/archive-01-05.html)。

打开[完整控制台原型](design/console/console.html)后可通过头像切换角色。[现行 API 密钥原型](design/console/api-key-manual-save-approved.html)在「应用 → 选择应用 → API 密钥」内创建、启停或删除。应用所有者可直接在「应用」停用或恢复应用。原型使用模拟数据，修改在刷新后重置。登录页可模拟成功并进入仪表盘，不会向身份服务提交请求。

登录、准入、应用、密钥管理及浏览器语音/文本调试已实现；开发和现场验收状态见 [OmniDuplex Development](https://github.com/users/leslie2046/projects/1)，配置与验证见[后端手册](../console/backend/README.md)。单实例部署，只有管理员和普通用户。无需租户、组织、成员关系、空间切换或自定义角色。

用户登录获批后可以直接试通话，开发者可以用应用密钥接入 SDK，管理员可以查清谁在使用服务并撤销访问。

## 工程入口

控制台开发按[项目规则](../AGENTS.md)执行。[公共组件与验收手册](../console/README.md)说明 React 示例、主题生成、样式检查及截图回归。设计变量只在 [tokens.css](design/console/ui/tokens.css) 维护。React 入口接入 OIDC 和用户准入，组件验收独立在 samples.html。设计档案包含现行交互、历史方案与演示状态，不作为开发状态依据。

## 应用和 MCP 权限

同一身份域（OIDC issuer）内，所有已审批且启用用户对全部已有及新建应用拥有同等管理权限：编辑基本信息、模型、会话配置及工具授权，启停、删除，管理 API Key，并调试启用且可用的应用，查看已留存的会话正文及 Trace、Stage/Tool IO。创建者只用于历史归属和审计，不是权限边界；审计记录实际操作人。停用创建者仅撤销其个人登录、票据与浏览器会话，应用与有效 Key 不连带停用或吊销；其他成员和 SDK 会话仍按各自实时认证及应用/Key 状态、版本继续。旧版本已吊销的 Key 不自动恢复。跨身份域、未审批或停用账号、系统管理员权限和供应商凭据权限不变。不需要数据库迁移或新增环境变量，升级时同步更新 Console API/Web 及全部 Gateway 副本。普通用户通过 `/api/me/mcp` 查看目录、修改显示名称和开放工具，连接凭据、工具前缀及网络操作由管理员维护。关闭工具会移除所有应用对该工具的授权。 应用详情的「工具」仅在当前应用可见的完整目录中按工具名称或来源搜索，搜索后每页显示 6 项。切页、搜索及清除搜索不改授权草稿，也不会重新发现 MCP 服务；确认保存提交完整授权集合。

应用详情默认进入「快速接入」。左侧提供当前同源 Realtime WebSocket 地址，地址复制、管理密钥和接入文档在同一操作组，右侧保留应用信息；窄屏先显示接入操作。已准入的同域用户可在其可用的应用上在线调试连接。

## 应用参数与服务默认值

[已审核交互原型](design/console/cascade-defaults-review.html) 覆盖模型参数、会话、工具与监控。配置示例见 [.env.console.example](../.env.console.example)。同域已启用用户可读取这些应用配置，提示词只填写可公开给应用用户的内容。

- `OD_SESSION_DEFAULTS` 为按服务模式分组的 JSON。配置空对象或省略的模式均沿用原生服务透传；只下发显式配置字段，不用 Console 参考默认值覆盖实际部署采样。页面未上报的模型参数保持未知，模型 Schema 推荐值仅用于编辑参考。应用覆盖值优先，允许客户端覆盖时客户端显式参数优先。关闭参数开关或在会话、工具页面恢复默认后保存，后续新会话继承服务配置。工具页只重置调用限制，保留 MCP 授权。未限制历史轮数时按上下文容量裁剪。API 模式按绑定模型过滤采样字段并限制到供应商范围。
- 本地 ASR 和 Judge 的 Console 配置参考值分别由 `OD_ASR_DEFAULTS`、`OD_JUDGE_DEFAULTS` 提供。在 Console 和推理主机的 Compose 环境中同步设置相同 JSON，使用包含新启动逻辑的推理镜像并重建受影响容器。模型身份取自部署配置；当前 Head 未上报实际加载的采样参数，Console 配置参考值不代表其已生效。远程 ASR 由供应商执行；声明支持的本地 Qwen3-ASR-0.6B/1.7B 可按应用模型 Schema 配置温度和最大输出 Token，Judge 仍只读。
- 全级联服务下按真实端点配置实例，每个共享 Head 只配置一个采集器；独立端点分别配置。Stage 就绪状态不代替外部供应商的调用结果。

## 入口与页面

[设计验收记录](design/console/REVIEW.md)列出交互检查及演示边界，[业务异常](design/console/design-system.html#business)提供可恢复示例。下表记录当前产品功能及权限边界；开发、部署和人工验收状态以 [OmniDuplex Development](https://github.com/users/leslie2046/projects/1) 为准。

以[应用](APPS.md)为配置和授权单位。每个应用绑定一种推理模式，拥有自己的密钥、默认会话参数与云端工具。

普通用户、管理员和本地超级管理员登录成功或已登录访问根路径时进入仪表盘。直接访问其他页面仍按原路径和权限打开。个人导航依次为仪表盘、Playground、应用、MCP。仪表盘提供创建应用和在线调试入口，首次使用时引导创建应用。管理员另有「推理管理」和「系统管理」分组，无需切换身份。尚未交付的页面隐藏。

| 分组与页面 | 操作和信息 |
| --- | --- |
| 个人 · 应用 | 创建、停用和恢复应用，绑定服务和模型、设置会话默认值、管理应用密钥和工具。详情默认打开快速接入，日志只读展示当前应用的会话记录和 Trace，可按用户、状态和关键词组合筛选。用户下拉覆盖当前应用全部分页中有可见用户名的会话参与者，选择「全部用户」也可查看没有显示名称的记录。监测按控制台时区展示今天、近 7 天或近 30 天的用量、性能、每小时发起会话和对话轮数；同一身份域内已启用账号均可查看 |
| 个人 · 仪表盘 | 管理员与普通用户均可按同域应用和日期筛选平台用量，查看可交互的趋势与用量分布。搜索会话记录时保留汇总、滚动位置和输入焦点。两种角色均可只读查看当前身份域的会话记录和已采集 Trace。 |
| 推理管理 · 告警中心 | 当前未恢复告警、已恢复历史告警、通知投递记录及详情；配置统一在系统设置 · 告警通知 |
| 推理管理 · 模型供应商 | 管理员管理连接和模型、导入 LLM/ASR、查看应用引用和引用保护、管理 TTS 音色；已支持 DeepSeek 和 MiniMax 按量账户余额查询 |
| 推理管理 · 推理服务 | 查看已配置的实例、公开标识、接入地址、健康、会话和首音延迟。详情分运行概览、性能、资源、告警和运维；可查看 GPU 历史及受支持的维护操作 |
| 系统管理 · 用户 | 待审批优先，按状态和角色筛选，查看账号详情、批准、禁用、恢复、调整角色 |
| 系统管理 · 审计 | 按操作者、操作、目标、结果和时间查询，详情展示脱敏变更和请求 ID |
| 个人 · MCP | 已准入用户可编辑服务名称和开放工具；管理员维护连接、注册、发现、启停与删除服务。应用工具支持搜索和分页 |
| 系统管理 · 系统设置 | 可编辑站点名称、时区、默认准入、网关会话数上限和会话记录保留天数；告警通知支持配置规则和渠道。品牌图标固定；审计记录保留策略只读 |
| 个人 · Playground | 同域已准入用户调试启用且可用的应用，无需填写密钥。支持语音＋文本或仅文本输入、受支持路由的输出热切换、会话参数、客户端设置、工具、事件和逐轮性能 |

应用和推理服务的卡片主体可直接打开详情，卡片内的管理、停用和调试操作独立触发。用户管理与审计日志整行可打开详情抽屉，关闭后保留列表筛选并将键盘焦点返回该行的操作入口。 [已审核交互原型](design/console/card-row-entry-review.html)

右上角账号入口显示登录用户名（`/api/me.user.username`）与角色，头像使用通用用户图标。「我的账户」展示用户名、邮箱和平台角色，保留账号菜单中的退出登录入口。GitLab OIDC 优先使用验证后的 ID Token 中的 `preferred_username`，兼容旧版 GitLab 的 `nickname`；缺失时使用同源且主体匹配的 Discovery UserInfo，按相同优先级解析用户名并补充缺失姓名；用户名只用于展示，不改变 `(issuer, sub)` 和数据库用户 ID 的身份关联。旧 OIDC 账号在升级后需重新登录以同步，未获取用户名时明确显示未同步，不从邮箱或姓名猜测。本地管理员显示本地登录用户名。没有应用时显示创建引导，模型不可用时禁用试通话并显示原因。监控数据缺失显示「暂无数据」。未接入的指标不填零。

## 推理管理

管理员侧栏包含「推理服务」「模型供应商」和「告警中心」。统一网关按公开 `model` 和当前配置路由；可配置多个监控实例，而监控实例不等于 Agent 进程、Pipeline 模式或 Stage 副本。性能页展示服务级响应统计，资源页按实例和 GPU 设备展示历史，两个页签独立筛选，可悬停、点按和用方向键读点；缺测不补零。Stage 详情和副本不提供日志入口，有限的概览入口与受控运维 API 不变。详见[推理服务设计](INFERENCE_SERVICES.md)。

资源页已提供宿主机 CPU、系统内存、存储与网络 I/O 的实际采样及历史查询，详见 [宿主机资源监控](#宿主机资源监控) 和 [宿主机网络 I/O](#宿主机网络-io)；系统设置中的网关会话上限不是 Native Head、Stage 或 API Worker 上限。已有告警通知、审计和会话 Trace 不是跨节点运行日志检索。跨节点实例声明、调度与注册范围及实施进度以 [项目记录](https://github.com/users/leslie2046/projects/1) 为准。

## 三条关键流程

### 1. 登录与准入

1. 登录页提供用户名密码（仅已初始化的本地超级管理员）和 SSO 登录；未配置本地账号时只提供 SSO。SSO 底层使用 OIDC。控制台地址和身份提供方由部署环境配置。FastAPI 通过 Discovery 和授权码流程配合 PKCE 处理回调，验证签名、issuer、audience、过期时间、state 和 nonce。用 `(issuer, sub)` 唯一识别账号，邮箱仅用于展示。参见 [OIDC Core §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)。
2. 建议部署时用一次性初始化命令指定首位管理员的 issuer 和 sub。重复执行不得覆盖已有管理员。其他新身份建立 `pending` 用户，仅可查看审批状态和退出。管理员批准后成为 `active` 普通用户。禁止自动提升首位访客。
3. 管理员可禁用账号或修改角色。事务内检查至少保留一位启用的管理员，并写入审计。禁用时撤销登录会话、票据和密钥，通知网关断开连接。恢复账号后需重新登录并创建新密钥。角色变化后使旧登录会话失效。
4. 浏览器使用同源、服务端可撤销的会话，Cookie 设置 Secure、HttpOnly 和 SameSite=Lax，写操作校验 CSRF。退出使本地会话失效。FastAPI 对每次请求校验状态、角色和资源归属。参见 [OWASP 会话管理](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)及[授权指南](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)。

### 2. 试通话与 SDK 接入

从侧栏「API 文档」进入 `/guide`，或从应用「快速接入」打开 `/guide/{app_id}`。按章节搜索事件和参数，复制章节链接或示例。输入模态与打断章节依据当前全级联应用的覆盖权限和能力生成首帧预览，不修改应用。仅应用所有者可管理密钥。详见 [Realtime API 正文](../console/src/realtime-api.md) 和[交互原型](design/console/realtime-api-review.html)。

有已配置的 Native Cascade 路由时，应用的「会话配置 → 轮次与打断」可选语义VAD或普通 VAD。语义VAD 使用 Silero 检测停顿，Smart Turn 判定是否说完；应用可选更快、均衡、更耐心或自定义；在「轮次判停参数」实际改动预设值时自动切到自定义，原档位的另外两个值保持不变。新选档位使用 Console 自己的参数（首次/最大静音：更快 300/900 ms、均衡 500/1500 ms、更耐心 1000/3000 ms，完成概率均为 0.5），不改变独立 WebUI。新建且使用语义VAD的受支持 Cascade 应用默认采用均衡；已保存的旧档位（300/2000、500/3000、1500/8000 ms）保留原参数，只有明确重选并保存才用新值。未配置时上一版应用的 `silence_ms`、原生默认与客户端覆盖权限保持不变；无可证数值显示由推理服务决定。普通 VAD 继续按原静音时长判停。Console 保存应用配置会使当前连接失效，重新连接后读取新配置。非级联和未配置的路由不提供这组高级设置；推理镜像须支持对应 Native 会话字段，控制台不以健康状态推断镜像版本。新选择包含应用级标记 `preset_version: console_v1`，该标记不发给 Native；无数据库迁移。先升级全部 Console API，再允许选择并保存新版档位。若要回滚到不识别标记的 Console API，应先用当前版本把采用新版档位的应用（包括新建应用）保存成数值相同的「自定义」，否则旧 API 无法读取带新标记的配置。

Playground「会话参数 → 调整」可为允许客户端覆盖的全级联语音会话临时指定普通 VAD 静音时长或语义VAD 三档／自定义判停参数。未调整时沿用应用（包括旧档位）；恢复应用轮次设置可清除临时覆盖。参数仅用于下一次连接，连接后锁定；不写入应用或本地存储。仅文本输入不发送临时轮次参数。应用配置预览仅说明路由结构，实际建连时 Gateway 校验认证票据、应用覆盖权限及完整数值，Native Head 对已提交的实际 detector 配置提供关联确认；确认前不允许客户端发送语音，老 Head、实验流式 ASR、未确认路由和不匹配的参数不能静默降级。支持本地 ASR 和标准受管 API ASR，语义VAD判停发生在 Head，HTTP ASR 在其后提交，流式 ASR 的持续音频发送与 Head 判停分离，详见 [API ASR](API_ASR.md)；不改变打断策略或输出热切语义。部署此功能须同步升级 Console Web、API/Gateway 和 Native Head；不涉及数据库迁移。实际 Silero／Smart Turn 模型加载和推理仍取决于运行时部署。

新建应用在有效全级联语音路由、服务默认输出包含语音时初始保存「语义打断」策略；已有应用（含未设置策略）不迁移，仍保留原有策略/服务继承。应用的「会话配置 → 轮次与打断」可手动改选立即打断或播放期间聆听，恢复默认值仍清除应用覆盖并继承服务设置。非级联、未配置、实验流式等不支持路由及默认纯文本服务继续继承旧策略。旧 Head 未确认语义打断能力时明确拒绝相关建连，不静默切换策略。只在配置有效的全级联语音路由提供；支持本地 ASR 和标准受管 API ASR，连接时必须由实际 Native Head 确认 Judge 能力及绑定路由。应用不保存降音比例。Playground 在「客户端设置」保存本地音量，锁定应用参数不影响浏览器本地音量。没有显式覆盖时，当前 Realtime API Key 客户端也继承应用策略：首次 `session.update` 后等待 `session.updated.session.omniduplex_semantic_interrupt` 为 true 再送入音频，按已有 `ack_only` 约定确认实际播放，需实现降音的客户端可消费同一响应、同一输入的发声/恢复及取消事件。全级联的文字输入与语音输入默认沿用应用打断策略。允许客户端覆盖时，两种输入模式均可在连接前通过「会话参数 → 调整」选择本次调试策略，不改应用默认值。仅文本输入关闭麦克风和语音判停。生成、播放、语义判断和排队期间均可用发送按钮或 Enter 连续发送普通文字，逐条显示，仍在等待的消息由最新请求一起处理。语义模式下普通完整文字只经最终 RJ（不再调用 IJ）；RJ NO 时保留旧回复（若有）且无需回答，在对应用户文字下方显示「已忽略」，空闲及两种输入模式一致。详见[文字打断时序](REALTIME_WIRE.md#文字打断)。已确认输出专用能力且允许客户端覆盖的全级联 Playground 会话中，语音＋文本输入或仅文本输入均可在同一连接切换语音＋文本输出／文本输出。确认后只影响下一条新回复，不清空旧音频、不重置判停，也不中止正在判定的语义打断。切到文本后不请求 TTS、不发送播放回执，麦克风与 ASR、VAD/Smart Turn、Response Judge 仍按原会话工作。旧 Head 对既有非语义模式保留原协商，不为语义打断声明新能力；非级联、实验流式 ASR、未确认能力或应用禁止覆盖的会话不会开放此切换。切换成功通知在会话中居中显示，等待、拒绝和切换超时提示留在输入区。通话错误在对话流中以红字显示；仅按服务端确认原因分类，无明确原因时不推断为空闲或网络错误，手动结束不显示错误。路由未确认不自动切换为其他打断策略。

「立即打断」仍对应 `barge_in_on_speech`。全级联 Head 启用服务端普通 VAD 或语义VAD 时，在旧回复仍生成或有待播放音频期间，需累计同一段连续有效发声的 10 个真实 Silero 评分帧（512 samples / 16 kHz each = 32 ms，共 320 ms）才按既有取消流程中止该回复；不将前置 padding、静音、未评分残帧或包间时间计入，低概率帧断开连续计数。新输入起始音频在既有有界 PCM buffer 中保留；不足门槛且仍是同一旧回复的短促插话不触发新的回复，旧回复先自然结束时按正常轮次处理；按旧 response/epoch/config generation 防止跨轮误取消。320 ms 是音频门槛而非网络端到端停播 SLA。该门槛只影响自动发声触发的立即打断，不修改 VAD 判停、Judge、语义打断或播放期间聆听；明确的客户端主动取消、未启用服务端 detector 的旧协议路径及非全级联模型仍遵循现有契约。支持同一 Head 下本地与标准 API ASR，无新增可配置环境变量或界面参数。升级须更新 Native Head 与 Console API；应用配置 JSON 兼容，无数据库迁移。

试通话由控制台内置 Playground 承载。`webui/` 仅作为独立测试前端，不依赖它部署或运行控制台。已准入用户在 Playground 选择当前身份域内已启用的可用应用，开始通话时向 Gateway 申请一次性短期票据；语音输入需要麦克风许可。然后通过同源 HttpOnly Cookie 完成原生 `/v1/realtime` 握手，校验 Origin 并消费票据。断线重连重新申请。用户无需手动生成密钥。当前已接入 Native Cascade 全级联语音和文本，以及 [MiniCPM-o 端到端](END_TO_END.md) 原生纯语音 Playground；各模式仅开放实际支持的能力。

Playground 的品牌声纹在对话卡片顶部应用名称与通话状态之间，语音连接时跟随浏览器麦克风输入强度。无活跃发声时静止，麦克风停用时淡化，未连接或仅文本输入时不显示，不受语音输出按钮影响。声纹仅用于界面反馈，并不是服务端轮次判停结果。

在支持热切换且未被应用权限锁定的 Native Cascade 连接中，小喇叭切换文字／语音＋文字输出，收到服务端确认后只影响下一条新回复。气泡截断图标是「打断回复」，清除当前回复的播放并请求中断，不等同于静音、关闭后续语音输出或结束当前通话。已识别且可恢复的供应商单轮失败在对话中提示，连接保留，可以继续下一轮；无法识别或真正导致断连的错误仍走各自的结束流程。

同域已启用成员在「应用 → API 密钥」填写名称和到期时间（控制台时区）。创建成功后一次性展示完整密钥，手动选取并保存；列表和详情只显示前缀。控制台不提供复制或重置入口，已有鉴权重置接口保留兼容。停用后网关复核会断开使用该密钥的连接，重新启用只能建立新连接。已过期或已吊销的密钥只能删除。

仪表盘的「全部应用」是当前身份域汇总。会话记录的抽屉及独立详情不再单列 ASR 识别尝试；回复性能详情中的 ASR 阶段、转写与后台采集和 API 均保留。

仪表盘、应用监测和应用卡的活跃用户按所选范围内发起会话的连接开始时间统计，应用卡固定当前控制台时区的今日。浏览器按实际登录账号去重；SDK 按已认证应用范围内的 `user_id` 去重，未传或传 `defaultUser` 每个应用计一个默认用户组（含历史缺失），不代表一个真实自然人。两个渠道没有身份映射，不自动合并。已准入的同域用户可以使用启用且可用的应用 Playground，按既有客户端配置和工具授权调试；应用密钥和已留存正文按共享应用权限管理。

推理服务列表点击整张卡片进入详情。告警页依次展示当前异常检测、当前告警和历史告警，并保留后台状态过期或未知提示。服务详情和告警中心均按最近 100 条事件关联恢复记录，每页展示 5 条，缺少触发事件时不估算时长。

MCP 服务标识在同一身份域中唯一，用于拼接工具名。新增或更换时仅接受 1 至 24 个小写字母、数字、下划线和连字符。旧标识原样保留时可继续编辑其他字段。

仪表盘的会话卡统计所选范围内发起的连接。有效网关租约表示进行中，已有结束记录的连接计入已完成，其余标为状态未知。每小时会话数按连接开始时间显示已完成的连接。每小时对话轮数按明确关联的用户输入去重，优先以记录的输入时间归属小时，缺少输入时间时取该轮第一条关联响应的开始时间。Token 卡汇总已上报的输入、输出和总量，以 K、M、B 缩写，口径说明可查看精确值。音频 Token 暂无独立计数。[仪表盘审核原型](design/console/dashboard-live-review.html)

仪表盘的会话数、对话轮数、Token 总量、通话时长、平均首音延迟、连接成功率、活跃用户数可展示环比；仅 Token 总量环比在卡片标题右侧，其余六项环比仍在主值旁；会话与 Token 分项、用量分布、趋势图及应用监测不增加环比。上一周期为所选日期范围之前紧邻的等长自然日范围（站点时区）；包含今日时按上一周期最后一天相同当地时刻截断，日期和有效截止时间由服务端统一返回。两期复用原有同域/应用筛选和指标归属口径，记录搜索、分页不影响环比。按连接开始时间归属的已记录时长、Token 和就绪状态沿用既有汇总语义；今日未结束时，上一周期不包含截止之后完成的会话、就绪或响应终态，首音统计先按历史截止过滤观测再聚合。既有本期口径与已完整历史周期不变，不模拟过去时刻的网关租约。连接成功率使用百分点变化，其余使用相对百分比；TTFA 下降方向不反转但视为改善。任何一期为零、缺测、应用此前尚不存在或历史保留范围不足时，不显示该项环比。保留历史已缩短后再延长/取消也不能恢复已删除记录。有效非零相等显示 0.0%，趋势图标采用右上/右下细线折线，环比图标与数值统一为共享主题绿色（不改变真实方向及符号），卡内不重复对比文案。旧 Console API 不返回比较字段时仍显示原指标。无新增数据库迁移或环境变量，需要匹配 Console API/Web。\n\n仪表盘提供手动刷新，默认每 30 秒刷新，可切换频率或关闭定时刷新。趋势支持悬停、触屏、方向键查看以及固定某个小时，两张趋势同步显示选中的小时。会话记录以所选日期和搜索词查询。仪表盘和应用日志的「用户」列显示 Console 测试的登录用户名，同域已启用成员可查看会话相关用户名，不开放其他系统用户管理权限。SDK 缺失标识或传入保留的 `defaultUser` 时，用户列仅显示 `defaultUser`；其他 SDK 标识不公开。

管理员在「系统设置 → 站点与品牌」为当前 OIDC 身份域选择时区。城市和地区名称以中文显示，可按中文名称、UTC 偏移或 IANA 标识搜索；偏移以当前日期为准，仅为显示，保存的是地区标识。目录取中文资料、服务端 Python、PostgreSQL 和当前浏览器支持的交集。旧固定时区（含新站点原默认 UTC+08:00）继续生效，但不在这项设置中回显或列为可选项；只有选择城市并保存才会覆盖。保存其他设置不会改变时区。

控制台时间显示、仪表盘与应用监测的自然日、应用用量趋势、供应商用量和审计的日期边界按该地区规则计算；小时统计以筛选起点为原点按实际经过时间分桶，不会漏计非整点偏移地区或合并夏令时重复的一小时。新建 API Key 的到期时间按地区转换为绝对时间：不存在的当地时刻会被拒绝，重复当地时刻取第一次。历史时间戳、已签发密钥的过期时刻、推理/宿主机时区和实际持续时间不变。

不需要数据库迁移。启用地区时区后，不要直接回滚到只接受四个旧值的 Console API 镜像；该旧版本不能处理已保存的新地区标识，应先检查站点时区并准备与旧版本兼容的配置或已验证备份。

服务端按登录身份限定应用选项、统计及会话详情的可见范围。时间筛选提供今天、近 7 天、近 30 天和自定义起止日期。服务健康可在推理服务查看。仪表盘不显示密钥名称；应用日志允许同域已启用成员按密钥名称检索；已签发密钥只显示前缀，不重复提供完整值。[会话详情](design/console/session-turns-review.html)共用只读抽屉和独立深链接视图，展示连接参数和已采集的响应、ASR、MCP Trace。同域已启用成员均可查看已留存的会话正文，实际消息归属仍按记录的会话发起者区分。不提供录音。系统提示词和已采集的平台 MCP 工具输入、输出由同域已启用成员按需展开对应明细；跨域、未审批及停用账号不可读。日志只读，仍不赋予任意历史会话控制或平台管理权限。

### 3. 工具授权与排障

管理员在「MCP」注册服务、测试连接。所有已启用用户均可编辑服务显示名称和工具白名单，并在「应用 → 工具」中从共享目录勾选具体工具，无需配置地址和凭证。新应用默认未授权。停用服务立即阻止调用并保留应用选择，恢复后原授权继续生效。移出白名单会清除所有应用对该工具的授权。浏览器和 SDK 均可通过首次 session.update 注册仅本次连接可用的客户端 Function。

执行前由 MCP Executor 复核账号、应用、调用凭证、应用工具授权、启停状态和工具白名单。拒绝时返回可检索的原因码与请求 ID。当前 Native Cascade 由 Head 直接访问 MCP 服务。平台模式需改由 Executor 执行，禁止客户端指定未经授权的地址。推理 Head 和 Executor 只暴露在内部网络。

Console Gateway 管理的 MCP 工具在同一 Realtime 连接内复用已完成工具发现的 Streamable HTTP 会话和连接池；不同连接、服务或凭据版本不共享。每次调用仍复核实时授权，续租时复核已打开的工具连接，空闲 60 秒、撤权、失败或断线时释放资源。服务端未提供 Session ID 时仍先初始化；有 Session ID 时按已协商的版本使用该会话，失效后下一次合法调用重新初始化，不自动重发可能已执行的工具。无工具结果缓存，独立 Native/WebUI 直连路径不在此优化范围。

Playground 工具耗时是整个 Executor 的执行耗时（不是供应商 HTTP 耗时），不含等待执行信号量的排队时间。Console API 日志的 `mcp_tool_queue`、`mcp_handshake`、`mcp_tool`（`warm`、`auth_ms`、`acquire_ms`、`tools_call_ms`、`elapsed_ms`）和 `mcp_session_close` 分别用于排查排队、握手、执行和关闭；不记录凭据、请求或响应内容。

## 技术选型与接口边界

**前端选 React + TypeScript + Vite + Ant Design。** 主要页面是筛选表格、详情抽屉、授权表单与确认弹窗，适合共用组件。使用浏览器 History API 管理同源页面路由（无额外路由依赖），TanStack Query 管理查询和失效刷新，基于 FastAPI OpenAPI 生成请求类型。仪表盘、应用监测及推理服务图表由当前 Console 组件实现，支持共享交互，不依赖 ECharts。登录后使用的单页应用可以静态部署，无需额外的服务端渲染进程。

**后端选 FastAPI + SQLAlchemy + Alembic + PostgreSQL。** 同一域名下分别路由到控制台静态资源、Admin API 和 Gateway。初期用 PostgreSQL 存储会话和授权，按实际并发需求再引入 Redis。控制台发布独立于推理容器。

| 调用方 | 主要接口（完整契约见 Console OpenAPI） | 责任 |
| --- | --- | --- |
| 登录页与账号菜单 | `GET /auth/login`、`GET /auth/callback`、`POST /auth/logout`、`GET /api/me` | FastAPI 管理身份和会话 |
| 个人页面 | `GET/POST /api/me/apps`、`GET/POST /api/me/apps/{app_id}/keys`、`POST /api/me/apps/{app_id}/keys/{id}/rotate`、`POST /api/me/apps/{app_id}/keys/{id}/revoke`、`GET /api/me/sessions` | 从登录会话取得所有者，忽略客户端指定的归属 |
| 系统管理 | `GET /api/admin/users`、`PATCH /api/admin/users/{id}`、`GET /api/admin/audit-events` | 仅管理员可访问，记录变更前后值 |
| 语音客户端 | `POST /v1/realtime/tickets`、`WSS /v1/realtime` | Gateway 校验浏览器会话或 SDK 密钥，代理实时流 |
| 工具授权页 | `PUT /api/me/apps/{app_id}/grants` | 校验应用归属和可用工具，整体替换授权并返回生效清单 |

### PostgreSQL 数据与责任边界

- 身份与审计： `users`、`login_sessions`、`audit_events`。用户表包含唯一身份对、展示信息、角色、状态、最后登录时间。角色仅 `admin/user`，状态仅 `pending/active/disabled`。
- 应用、密钥与会话： `apps`、`api_keys`、`realtime_tickets`、`realtime_sessions`。密钥保存所属应用、前缀、哈希、有效期和吊销时间。实时连接记录关联用户、应用、配置版本和可选密钥，区分浏览器与 SDK。票据原子消费并清理过期记录。
- MCP 目录与授权： `mcp_servers`、`mcp_tools`、`app_tool_grants`。服务统一注册，连接配置仅管理员写入；同域已启用用户可编辑显示名称与工具开放。授权按应用和工具关联。凭证加密，解密密钥与数据库分离。
- 观测：使用现有会话内标识及原生请求元数据关联 Trace。单独标记客户端首音延迟与服务端阶段耗时，按数据来源分别统计。

## 发布验收

| 验收类别 | 必须通过的场景 |
| --- | --- |
| 账号闭环 | 更换 OIDC 提供方后可登录。同邮箱不同身份不会合并。待审批账号和普通用户直接请求管理接口均遭拒绝。并发降级不能移除最后一个管理员。 |
| 接通语音 | 两个用户不能互查密钥或会话正文；同域可见的会话元数据按原授权隔离。浏览器无需长期密钥可通话和重连。票据不可重放。吊销后已有连接断开，新连接被拒绝。验证打断及音频播放回归。 |
| 工具 | 同一应用的两把密钥共享授权，跨应用隔离。验证客户端函数隔离、重名拒绝、撤销和全局停用。拒绝访问未授权的内部地址。 |
| 观测 | 从失败会话定位对应 Trace，确认运行日志、审计和遥测均无密钥、对话正文或工具参数。 |
| 运维 | 验证并发限制、故障告警、备份恢复和控制台独立回滚，确认 GPU 模型持续运行。 |

## 全局审计日志与系统设置

详见 [console/backend/README.md](../console/backend/README.md)。

## 全局网关并发与会话保留

详见 [console/backend/README.md](../console/backend/README.md)。

## 初始本地超级管理员

迁移 0012 增加用户 auth_source 和每 issuer 单个 local_admins 凭据。新部署的 `sh scripts/console.sh init` 生成用户名 admin 和 48 字符随机密码，写入权限 0600 的私有 .env.console，不向终端打印密码；已有 .env.console 不会覆盖，部署者可自行追加 OD_ADMIN_USERNAME 与 OD_ADMIN_PASSWORD（16–256 UTF-8 字节）。两者都空时不创建；只配置一个或格式不符时拒绝初始化。部署脚本在 Alembic upgrade head 后执行 app.local_admin，API startup 同样幂等初始化。数据库仅保存随机盐 scrypt 哈希，不保存密码原文。首次创建后修改环境变量不会自动覆盖密码；清空环境变量也不会删除已创建的本地账号。用户名变更须先显式重置。OIDC 仍需原有部署配置，但本地登录不访问 OIDC 服务，本地用户名密码表单仅在已创建账号时直接显示。与 OIDC subject 完全隔离，不按姓名或邮箱合并；角色仍为 admin，用户管理显示超级管理员，不允许通过控制台禁用或降级。已有 OIDC 管理员不受影响。

详见 [console/backend/README.md](../console/backend/README.md)。

## 推理主机实时监控

详见 [console/backend/README.md](../console/backend/README.md)。

先本地检查（以全级联使用托管 LLM 为例）：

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

默认 127.0.0.1:8187。推荐使用独立容器化部署（见下文），直接运行 Python 仅用于本地诊断。跨主机通过受控 HTTPS 反代暴露唯一 GET /v1/monitor/snapshot，限制来源为 Console API 主机并转发 Authorization。默认不监听公网；不要将 Docker socket、采集器或明文 token 暴露给公网。仅受信任加密私网内才可显式设置 allow_http=true。不同主机需时钟同步。

Console 私有 .env.console 中加入与采集器一致的 token：

```dotenv
OD_INFERENCE_MONITORS='{"gpu-node-a":{"service":"cascade","profile":"cascade_judge_9b","endpoint":"https://monitor.internal/v1/monitor/snapshot","token":"<random-token>"}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

## 平台 MCP 调用历史与跨度

详见 [console/backend/README.md](../console/backend/README.md)。

## 浏览器首播性能观测

详见 [console/backend/README.md](../console/backend/README.md)。

## OpenAPI HTTP 接口契约同步

详见 [console/backend/README.md](../console/backend/README.md)。

生成、检查契约和运行前端回归命令统一见 [Console 工程手册](../console/README.md#openapi-http-接口契约同步)。

## Console 自有数据库 Trace

架构约定：Console 的会话、响应性能、Token、MCP 调用、客户端首播和内部 Trace 由自身 PostgreSQL 保存和查询，不依赖 Collector、Tempo、Jaeger、Grafana 或其采样率。Native 的 OTEL 出口仅为可选的安全 Logs（OMNI_OTEL_ENABLED 默认0，开启后使用标准 OTLP/HTTP 向用户配置的 Collector 导出；不导出外部 Trace/Metrics）。外部遥测与 Console 数据生命周期相互独立，不从外部 Trace 存储回读或导入，不新增 OD_TRACE_QUERY。主机 GPU/容器即时状态仍由私有只读采集器读取，GPU 历史沿用独立后台采集入库。

迁移 0016 在 realtime_responses 新增可空 trace_detail JSONB，沿用现有异步有界队列、响应关联 ID、租户权限和会话保留策略。每条已结束/停止观测的响应保存网关单调时钟事件（最早明确关联事件为零点：输入提交或 ASR 完成、轮次结束、响应创建、首文本、首音频、响应观测结束），缺失不补零。浏览器首播和网关原有 TTFT/TTFA 保持独立口径。

新 Native 镜像通过 guarded patch 在现有 vllm_omni 元数据中增加 omniduplex_request_trace，仅包含 SHA-256 原生请求引用和该 model_result 自身的数值 Stage 快照（不是上游 response 聚合快照）。不需要初始化 OTEL，不引用真实 Trace ID，不发送原始请求 ID 或文本、音频、凭据。Console 将引用再次按会话哈希，按响应内明确请求关联分组，最多 8 个请求、每请求最多 32 个 Stage；保留首值及后续观测，超过上限显式标记。每个请求时间轴独立，未收到终态/完成边界不补齐。Native 旧镜像没有独立请求引用时仍展示兼容响应汇总，明确不能保证同一请求零点。旧数据库记录 trace_detail=NULL，仍显示原有指标，不回填时间轴。

语义打断预检的 ASR 与 Judge 是独立的辅助请求，已通过判定且仍拥有该输入时，Head 将它们各自实际提交至完成的单调时钟观测通过内部事件交给 Gateway；Gateway 仅在已确认语义打断/路由的连接内消费，按明确的 ASR 输入 ID 一次性关联被接受的新响应。各辅助请求保留自身零点；API ASR 记录 Head 至 Worker 往返的真实耗时而不是供应商内核耗时。未接受、空转写、超时、过期结果与缺测不关联其他响应；旧历史不回填。辅助观测不会参与 LLM Token 计量或改写网关 TTFT/TTFA。整轮瀑布以最终转写/文字提交为零点；确有负偏移且跨零点的响应只绘制可见交集，右侧耗时仍为完整观测。除独立辅助观测外，多个实际生成请求且无完整 response.usage 时不将单请求 Token 当整条响应 Token 数。

会话记录和 Playground 在每个真实原生请求的 Stage 行按需展开输入输出详情，普通性能 REST、Trace 与对外 WebSocket 不携带该正文。只对通过现有网关与 Native 共享路由签名密钥认证的新全级联会话采集：ASR 输入为「[音频]」，输出为实际转写；Judge 显示实际传入系统提示词、已提交上下文和判定；LLM 显示实际裁剪后的逻辑输入、系统提示词、上下文、最终回答或工具名称；本地 Talker/API TTS 显示真实提交文本及实际产出音频时的「[音频]」。Code2Wav 内部编码不记录、未观察到原生请求归属的记录不补造。Stage 正文不采集工具参数、结果内容、供应商凭据、原始音频和内部推理；识别出的敏感字符串另作脱敏，不能保证任意业务文本没有敏感事实。

独立 GET /api/me/sessions/{session_id}/stage-io/{request_ref}/{stage_id} 同域已审批且启用用户可读取，按精确会话与请求引用隔离，审计保留实际读取人。独立有界异步队列将采集结果加密写入 PostgreSQL；每字段最多 12 KiB、单 Stage 正文上限 48 KiB（传输封装上限 64 KiB）、每会话 512 KiB 或 128 条，以先到上限为准，旧记录、缺测、超限或失败时显示不可用，部分观测显示已记录内容，回溯范围与会话记录保留和删除一致。密钥存放于既有 provider keys 持久卷的 stage_io 子目录；备份还原须同时保留该卷。 Stage IO 写入仅在进程内有界复用经过当前私钥 PEM 校验派生的公钥（最多 64 个目录/issuer 身份）；每次仍重新读取安全权限文件、校验内容摘要并检查读写期间的文件版本，轮换、缺失或不安全文件不会复用旧公钥。私钥、正文及解密结果不缓存；原有加密格式与身份域隔离保持不变。外部密钥轮换仍需协调历史密文及持久化过程。输入关联 ID 在整轮层级、响应关联 ID 在对应请求标题下方，标签采用普通字重，不重复显示「关联 ID」总标题；原生请求 ID 不在底部常驻，在对应瀑布图中展开诊断时按需显示，Playground 展开对应 Stage 时可查看。点击 ID 本身复制完整引用；显示缩短不改变协议 ID。

平台网关托管 MCP 调用的独立正文详情使用 GET /api/me/sessions/{session_id}/tool-io/{request_id}，与 Stage 正文相同的身份域及准入权限，按精确会话和本次工具执行请求读取及审计，仅展示实际观测的参数及执行器返回（含实际工具错误），不代表结果已转发/被模型接受。取消、未授权、未记录、已删除及超限按真实状态区分，不补造结果。历史和 Playground 不在普通 Trace 或工具耗时列表附带正文。既有经过认证的 Playground 实时工具事件协议不改变。SDK 自有函数及未通过网关执行的工具不纳入此存档。独立有界异步队列、每次正文 64 KiB、每会话工具正文 512 KiB 或 128 条；识别的凭据、敏感内容、原始音频及二进制载荷不得保留，超限显示已保留部分，不承诺任意业务文本自动无敏感事实。工具正文在 PostgreSQL 加密、随会话删除及保留策略清理。复用既有 provider keys 持久卷的 stage_io/tool_io 子目录，备份恢复应同时保留数据库与该卷。0052 迁移需与 Console API/Web 配套升级；不要求更新 Native 模型镜像，不增环境变量；旧记录不可回填，不重新调用工具修复缺测。

升级时先排空并更新匹配的 Native Head（模型 Stage 镜像跟随现有统一部署规范），再迁移 Console 数据库到 0051、更新 Console API/Web。旧 API 不发送捕获授权；新版 API 与旧 Head 混跑不属于验证范围。无新的环境变量，复用已配置的签名密钥；未配置有效共享签名密钥时仍可使用普通 Trace，Stage 正文不可用。实际 GPU 与供应商需另行现场验证；拒绝/取消、未绑定的历史和采集故障不推测具体 Stage 输入输出。

历史响应接口返回 trace_detail；GET /api/me/sessions/{session_id}/mcp-calls 可选 response_ref 过滤且先核对会话与响应归属，原分页不变。[会话记录的整轮性能](design/console/session-input-waterfall-review.html)在仪表盘、应用日志和独立会话详情使用同一规则。以会话内的 input_ref 归组，以 response_ref 绑定工具。每次输入只显示一个助手区域及一个性能入口，按输入顺序翻轮。无输入关联的响应独立查看，不分配轮号。当独立分页拆散当前已展示轮次时，按该轮真实 input_ref（无关联响应则按 response_ref）调用 GET /api/me/sessions/{session_id}/history-round，仅补齐当前可见组的已关联响应、工具和允许读取的正文，不自动拉取整个历史。极端超限组（64 个响应或 256 个调用以上）和查询失败不伪装完整，仍由原分页补齐。明确 Judge NO 且同一响应 ID、输入唯一、终态成功并无实际内容/音频/工具/错误的预创建生命周期空壳不写入响应历史或生成统计；保留用户输入/判定，旧无可靠关联的历史不删除、不猜配。悬停、聚焦或轻点气泡查看时间。

语音以网关收到 ASR 完成事件为起点，文字以提交为起点。首字、首音分别取本轮最早的有效观测。整轮结束取各次响应结束相对同一输入的最晚偏移。工具位置按服务端开始时间估算，并行耗时取整批跨度。取消保留已观测的首包，工具等待期间被打断时单独标明估算时刻。缺少时间锚点的阶段只显示已知耗时。历史会话性能详情不常驻显示整轮瀑布图，保留首字、首音及整轮结束与独立请求明细；展开各请求可查看网关时间轴、Token 和独立原生请求瀑布图；对应响应的实际工具调用单独展示状态及排队、执行和总耗时，按需展开原始参数与实际执行器返回内容，不把工具视作 Native Stage。对话气泡上方不显示轮次序号，内部轮次关联、前后轮导航和计算口径不变。全级联 Stage 3/4 按拓扑命名 Talker/Code2Wav；仅观察到 Code2Wav 提交、无输出或完成时保留原时间锚点，在默认折叠诊断中显示未观测到输出，不推断未执行模型或补造耗时。

升级 Console API 前先执行数据库迁移 0047，再更新 Web。两类会话消息表新增可空的 ignored_judge，仅对有明确输入标识的 Judge 忽略事件记录判定及可用耗时，沿用消息阅读权限，不生成虚构的响应或首包样本。已有明确关联的历史回复可直接归组，旧记录缺失的标识与判定不补猜。浏览器首播仅用于原有观测，不在该面板展示。Playground 继续使用网关实时观测。所有历史读取均来自 PostgreSQL，不需要外部遥测后端。原生请求没有对外响应或没有元数据的 Stage 不在此响应 Trace 中，不能将本功能视为全部原生内部请求的完整采集。采集失败/进程崩溃可能缺失观测，继续沿用现有尽力而为写入与保留清理。

Console API/UI 升级后即支持网关时间轴与关联工具历史；要使用新的原生独立请求轴，还需构建新 Native 镜像并按原生阶段协调流程升级。原生元数据及浏览器模拟测试不能代替真实语音链路和 GPU 验收。

## GPU 历史趋势

采集、保存、查询和升级边界统一维护在 [推理服务与统一入口](INFERENCE_SERVICES.md#gpu-历史趋势)。

### Node Agent 部署

每台推理宿主机运行一个 `omniduplex-node-agent`，按已配置的 Compose project 提供独立 Monitor 和 Control 路径。安装、配置和迁移参见 [部署指南](DEPLOYMENT.md#node-agent)；Console 的每个实例保持自己的监控与控制连接及不同 token，旧 URL 仍可读写旧版 Agent。Monitor token 无权执行控制。GPU 指标属于宿主机，多条流水线的 GPU 数据不可直接相加。


### PostgreSQL 备份与恢复

在 Console 部署主机执行，数据库容器必须已运行。使用容器内 PostgreSQL 17 的 pg_dump/pg_restore，不安装宿主机数据库客户端，不影响 Native/Monitor 容器。

```sh
sh scripts/console.sh backup
sh scripts/console.sh backup-list
sh scripts/console.sh backup-check --file backups/console/<archive>.dump
sh scripts/console.sh restore --file backups/console/<archive>.dump --confirm
# 检查恢复结果、环境配置和镜像兼容性后，执行原来的部署命令，例如：
sh scripts/console.sh start
```

默认目录 backups/console（相对仓库根目录），可用 --backup-dir 指定私有目录，目录必须归运行用户所有且权限 0700。备份为一致性快照、自定义归档格式、文件权限 0600；先写临时文件并验证可解码，再原子发布。backup-check 检查格式和完整解码，不等于真实试恢复。恢复仅接受可信运维者自己生成的 Console 归档：归档含可执行 SQL，严禁恢复来自不可信来源的文件。恢复停止 web/API 并生成 pre-restore 安全备份；在数据库容器临时目录生成 SQL，在单事务内重建 public schema 并导入，执行失败回滚。恢复期间 Console Gateway 不可用，恢复成功或失败都不自动启动 Console。恢复时需要额外容器磁盘空间容纳归档及解码 SQL。当前只覆盖 Console 使用的 public schema，不支持自定义扩展/外部 schema 的通用数据库迁移。备份、恢复使用目录锁；不得与其他部署、迁移或手工数据库操作并发执行。

归档包含数据库中的敏感记录及凭据散列，默认没有加密，不通过 HTTP 提供下载，不上传到外部服务。请另行加密后异地存储，并妥善保存与备份匹配的 .env.console、服务端连接密钥和镜像版本（这些不在数据库备份中）。恢复可能重新引入历史账号权限、会话及待发送通知，恢复后须审查权限及凭据，必要时撤销并轮换。自动定时备份与保留策略见下节；异地复制暂未实现。

### 容器化定时备份

独立 Backup Worker 与 API 共用 `omniduplex-console-api` 镜像，通过独立容器入口运行备份程序（不启动 API），使用 PostgreSQL 17 客户端经 Compose 内网连接 db，不挂载 Docker Socket、不使用宿主机 systemd 或 crontab。按需独立启动，不影响正常 Console 部署。默认每 24 小时成功备份一次，首次无备份时立即执行，失败 5 分钟后重试，正常每分钟检查是否到期。备份名称 scheduled-*.dump，使用与手动备份相同的目录锁、私有文件权限、归档校验及原子发布。默认保留 7 天且至少保留最近 3 份定时备份，只有成功完成新备份才清理；不自动删除手动或恢复前备份。保留策略按文件名时间判断，不等于异地灾备或加密。

```sh
sh scripts/console.sh build
sh scripts/console.sh push
# 部署端
sh scripts/console.sh pull
sh scripts/console.sh backup-start
sh scripts/console.sh backup-status
sh scripts/console.sh backup-logs
sh scripts/console.sh backup-now
sh scripts/console.sh backup-stop
```

备份与 Console API 使用同一个已发布镜像。先启动 db，使用同一 Linux 运维用户执行上述命令及备份/恢复；默认目录 backups/console，可指定 --backup-dir，所有操作须使用同一目录。Worker 以当前运维 UID/GID 运行，要求目录 0700 且归该用户所有。修改 .env.console 中 CONSOLE_BACKUP_INTERVAL_HOURS（1–168）、CONSOLE_BACKUP_RETENTION_DAYS（1–365）、CONSOLE_BACKUP_MIN_KEEP（1–100）后重新 backup-start 生效。backup-status 可查看容器健康，判断依据为最近成功归档时间，不代表真实试恢复。普通 Console 启停命令不管理独立 Worker；完整维护或恢复前先 backup-stop，确认恢复后再启动。Console stop 直接按实际容器的 Compose project 标签发现所有普通服务，兼容无项目标签且名称精确为 omniduplex-console-stage-relay 的旧代理，不依赖启动时的 overlay 参数，不停止其他项目、备份 Worker 或一次性维护任务；先停止非数据库服务再停止 db，保留容器、镜像和数据卷。真实宿主机验收待完成。旧版本迁移：先 `backup-stop`，拉取新 API 镜像后以相同标签、运维用户和备份目录执行 `backup-start`，Compose 会重新创建备份容器，既有备份文件保留；无需单独构建/发布 backup 镜像。旧 backup-build/push/pull 命令兼容保留，均只操作 API 镜像。升级 API 镜像后须单独执行 backup-start 以更新备份容器；它不会重启 API 或 Web。备份仍是本地未加密敏感文件，需自行加密异地复制，监控磁盘余量。

### Node Agent 的 Stage Control

控制协议仍为 `GET /v1/control/health`、`POST /v1/control/restart` 和 `GET /v1/control/operations/{id}`，新版 Agent 在这些路径前加 `/projects/<compose-project>`。独立随机 Control token 不复用 Monitor token。任务幂等、单阶段目标检查和重启后验证继续由原来的模块负责。完整部署与权限边界见 [部署指南](DEPLOYMENT.md#node-agent)。

#### Stage 重启后可路由验证

新 Agent 在发送 restart 前必须取得 Head 内部 stage-readiness 的新鲜快照，目标 Stage 必须恰有一个已挂载且可路由副本，warmup 已结束。要求 Native Head 已启用 OMNI_STAGE_READINESS_ENABLED=1。重启后最多等待约 1200 秒，核对 Head 容器 ID 与启动时间不变、目标容器 ID 不变且启动时间更新、该 Stage 出现新代际之后的 MembershipController attachment 日志、当前快照再次显示恰好一个 attached/routable 副本。满足时记 service_routable / readiness_verified=true；超时、代际变化等记 unknown，绝不自动重放。旧 restart_returned 记录仍保留且未验证。不将可路由观测等同于端到端推理成功或精确 native replica 与 Docker PID 身份证明。使用下述宿主机共享维护锁，仍禁止手工 Docker 并发操作；仍须先断开会话，实际 GPU 验证前不开放生产 Console 重启入口。

#### 本地与远程 Stage 维护互斥

从同一个推理主机仓库路径执行 pipeline.sh 和 pipeline.sh agent。两者默认共用仓库根目录 .omniduplex-stage.lock；如需跨工作目录使用，必须在两侧设置同一个绝对路径 OMNI_STAGE_LOCK_FILE。Agent 启动脚本预先创建该普通文件，Compose 以只读单文件 bind mount 传入 /run/stage-maintenance.lock。独立 Stage/Worker 重启在调用 Docker 前申请非阻塞共享 flock，持有到就绪与适用容量读回结束；同一项目的持久 Journal/目标级执行门禁止重复目标，两项不同目标可并行。同一 Head 代际内，容量核验只容许当前并行批次已明确调度的同容器代际变化；未授权的代际/拓扑变更仍失败。容量保存、整条 Pipeline 启停升级、Head/整实例发布以及原有本地维护命令均继续排他；已有排他维护操作则 rejected / maintenance_in_progress，缺失锁则拒绝操作。不要删除、替换、移动锁文件或在 Agent 运行中改用另一锁路径，否则 inode 不同会使互斥失效。升级 Agent 镜像并重新执行 pipeline.sh agent start（不是仅 restart），确保挂载生效。Linux 本地文件系统部署；手工 docker 命令不受此锁保护。Agent 被强制终止时内核释放锁，但已发出的 Docker 操作可能仍在执行，须先人工确认状态再继续维护。共享锁不是会话排空机制，实际 GPU 环境验证仍需完成。

#### Console Stage 运维 API

可选配置 OD_STAGE_CONTROLS='{"host-a":{"endpoint":"https://control.internal/v1/control","token":"<independent-control-token>"}}'，键必须对应 OD_INFERENCE_MONITORS 中同一推理实例，凭据不得相同。默认未配置，不开放目标；仅受信任加密私网可明确设置 allow_http=true。重建 Console API 使配置生效；数据库迁移 0023。仅管理员可读取/提交，写入受 CSRF 保护。POST /api/admin/inference/stage-operations 接收操作 ID、monitor_id、service、replica、started_at、confirm；先重新检查监控快照与目标代际，持久化提交意图和审计，再发送固定 Agent 请求。相同 ID 不自动重发；同一目标有提交中或运行中任务则拒绝新任务。GET 同路径保留最近100条旧客户端兼容；运维页使用 GET /page?monitor_id=…&page=…，按实例、身份域和创建时间／操作 ID 稳定排序，每页10条并返回总数；GET /active?monitor_id=… 独立读取所有未终态任务及安全阻塞标记，不受历史页限制。GET /targets 返回可运维监控 ID；GET /{id} 查询并保存远端状态，失败时保留已知 running 或标记 unknown。已知终态不重新查询，目标配置变更不向新端点查询旧任务。操作与状态变更记录写入 PostgreSQL 审计，凭据与端点不出现在 API 返回。不自动恢复/重试。前端使用现有服务或实例维护排空流程，分别显示目标重启状态；实际 GPU 验证之前仅供受控测试。

#### Stage 日志预览 Agent 协议

独立 Control Agent 增加 GET /v1/control/logs/{service}/{replica}/{lines}，独立 Bearer 认证。允许当前 profile 的 Head 和模型 Stage（包括 LLM API），仅接受12位容器 ID 前缀、50/100/200 行三个固定档位，重新检查 Compose project、profile、service 及完整容器身份，支持已退出容器。不接受任意命令、follow 或自定义 Docker flags。Docker 日志读取限制约4秒、32KiB原始输出，单行最多2048字符，超限明确 truncated；匹配常见凭据、URL、对话、工具调用等关键词的整行抑制，清除 ANSI 控制字符。此为尽力脱敏，无法保证日志不含隐私、患者信息或未识别凭据；仅可信运维者在受控私网访问，生产日志源本身必须禁止记录敏感内容。日志不写入 Agent SQLite 或 Console PostgreSQL；不提供下载、流式追踪及历史归档。Console 管理员代理、查询审计和界面下一阶段接入。升级 Agent 镜像无需重启模型。

#### Console Stage 日志预览

在现有 OD_STAGE_CONTROLS 的相应实例中显式设置 "allow_logs":true，默认关闭；沿用独立 Control Token 和匹配的 OD_INFERENCE_MONITORS。示例（使用实际私网地址和真实独立凭据替换占位符）：

```dotenv
OD_STAGE_CONTROLS='{"host-a":{"endpoint":"https://control.internal/v1/control","token":"<independent-control-token>","allow_logs":true}}'
```

先升级独立 Agent 再重建 Console API/Web；不需要重启模型，不新增数据库迁移。管理员通过 GET /api/admin/inference/stage-logs/targets 获得启用的实例 ID；POST /api/admin/inference/stage-logs 使用 CSRF 保护，提交 monitor_id、service、replica、lines（50/100/200）。Console 重新检查当前监控清单，使用固定部署端点和 Bearer 代理请求，不跟随重定向、不使用环境代理，限制响应字节数并验证目标身份、时间、行数和格式。每次获准的读取尝试先写 PostgreSQL 审计 inference.stage_logs.request，随后记录观察结果 inference.stage_logs.observe；关联请求 ID，不保存日志正文、凭据、URL 或上游错误原文。关闭浏览器弹窗清除内存中的显示内容并取消未完成请求；服务端已发出的读取可能继续完成。仅手动读取/刷新，不自动轮询，不下载归档，不通过 React Query 缓存日志正文。

Stage 详情及其容器副本区域不提供日志入口。全级联运行概览不显示 Head、Native Stage 和 API ASR Worker 的行级日志入口；其他服务已有的概览入口及受控运维 API 不变。未启用实例不显示入口；无容器或快照过期时不允许读取。截断、空内容、读取失败均有明确反馈。日志仅供可信管理员受控诊断，关键词过滤不能保证彻底脱敏；真实部署应在日志源禁止记录敏感数据。允许同一容器的历史日志（不限定当前启动代际），不是实时流。Agent 接口、Console 后端权限/审计/边界校验及桌面、窄屏交互均增加回归用例，实际 Docker/GPU 与完整视觉验收待验证。

#### 推理服务维护与会话排空

迁移 0024 增加 PostgreSQL 持久化 service_maintenance，默认允许连接。管理员 GET /api/admin/inference/maintenance 查看 已配置服务的维护状态、有效网关租约数、版本和更新时间；PATCH /api/admin/inference/maintenance/{service} 提交 {"paused":true,"version":0,"confirm":true} 暂停新连接，paused=false 恢复，须管理员与 CSRF 校验、版本匹配；修改写入审计。状态 accepting、draining、gateway_drained 分别表示允许接入、暂停且尚有有效租约、暂停且无有效租约。通过原有 PostgreSQL access advisory lock 串行化浏览器票据、SDK/Bearer WebSocket 与维护状态变更；已签发票据在暂停期间也不能建立连接，拒绝不消耗票据。新票据返回 503 service_maintenance，已认证 WebSocket 返回同名错误事件后 1013 关闭，不连接上游。已有会话继续续租，不强制踢出。维护状态持久化，重启 Console 不自动恢复，管理员明确恢复。

服务级维护作用域为当前 Console 身份域的整个服务模式（包括 cascade 的多个路由）；针对已明确绑定的实例维护及 route_ref 归属规则见下文。gateway_drained 只表示无有效 Console 网关租约，不证明 Native 无活跃请求、直连 WebUI/其他网关已排空或 GPU 空闲。实际运维仍须阻断绕过 Console 的入口并确认 Native 状态。本阶段不改变现有 Stage 重启 API、不自动执行或解除维护；后续接入管理员界面、重启前置检查及异常恢复策略。升级须先迁移再同时升级所有 Console Gateway 实例，旧进程不会执行新准入检查。新增真实 WebSocket 模拟上游测试覆盖已连接会话保留、新 SDK/浏览器拒绝、票据回滚、恢复及权限审计，CI 和实机待验证。

#### 维护与 Stage 重启联动

推理服务详情新增服务维护面板，显示正常接入、会话排空中、网关已排空，5秒刷新有效租约；管理员确认进入维护或恢复接入。Stage 重启在未排空时禁用，后端在共享 access 锁内再次校验服务暂停且有效租约归零，写入任务后保持准入关闭。同一服务已提交、运行中的不同且可准确归属目标允许并行重启；相同目标、发布、未确认结果（unknown、restart_returned）或不明确的部署身份阻止新增任务。任何未解决任务（submitting、running、unknown、restart_returned）仍阻止恢复接入；配置中已消失的实例的未解决任务保守阻止恢复。Agent service_routable 证明本次目标容器新代已就绪，并完成适用的有效容量读回，但不替代真实端到端推理。恢复接入前服务端继续检查全部未解决任务；对本次维护期间成功执行的非池目标另核新鲜监控、同一目标容器及其重启后的时间区间和就绪状态，不以旧历史成功冒充当前健康。路由池原有健康和实际生成探测要求不变。管理员仍须确认直连和真实推理并手动恢复；明确 rejected 表示未执行命令，不代表模型验证成功。旧任务不自动重发；未解决任务不自动强制解除；人工核查解除必须遵循现有操作时限、审计、无其他相关在途任务及宿主机核查。无需新增数据库迁移；新页和活跃查询及 Worker 请求字段需要匹配的新 Console API/Web 与 Node Agent。直连 Native、其他网关及本地维护命令不受 Console 准入约束。部署需同步升级 Console API/Web，真实 GPU 和完整 CI 待验证。

#### 运维异常恢复与路由归属

新增 POST /api/admin/inference/stage-operations/{operation_id}/resolve，管理员和 CSRF 校验，提交 confirm=true、expected_updated_at（当前任务更新时间）、reason（agent_stopped_and_host_verified 或 operation_finished_and_host_verified）。仅允许未确认结果的任务、至少25分钟无状态变化、服务暂停且网关有效租约归零。操作前必须确认远端 Agent 已停止执行且无残留 Docker 命令，人工检查宿主机和实际推理；时间限制不是远端任务结束的证明。解除状态 manually_resolved 不代表 readiness_verified，不发送新命令、不自动恢复接入；审计保存操作者、原状态、任务与固定原因。原任务的晚到状态不能覆盖人工终态。配置移除的实例要求所有服务暂停且排空。Console 历史提供人工解除确认入口，移除实例的历史可通过管理员 API 查询并解除。恢复接入仍由管理员明确执行。

迁移 0025 增加 realtime_sessions.route_ref，实际授权时记录选中 WebSocket 上游地址的 SHA256 标识，不记录地址明文，不回填旧会话。OD_INFERENCE_MONITORS 可选 gateway_upstream，必须与当前服务部署配置的实际上游地址精确匹配且唯一；不根据主机名、IP 或 GPU 推断。该关联仅代表网关路由端点，反向代理后的物理主机不一定唯一。历史旧版本租约无归属，仍依赖服务级排空。当前仅提供内部归属统计基础，未改变实际路由选择或服务级重启约束，未实现实例级独立准入、负载均衡、故障摘除或实际推理探测。升级需迁移数据库并更新所有 Console API 实例，原生模型无需重启。实际 Docker/GPU 与视觉验收待验证。

#### 实例级维护与 Stage 运维联动

迁移 0026 扩展 service_maintenance.service 字段以容纳 r: 加 64 位路由哈希；暂停状态持久化且与服务级门控独立。数据库降级前必须解除所有实例暂停，否则拒绝降级。Console 管理员 GET /api/admin/inference/maintenance/instances/list 读取显式绑定 gateway_upstream 的 Monitor；PATCH /api/admin/inference/maintenance/instances/{monitor_id} 采用与服务级一致的 paused/version/confirm，并写 inference.instance.pause/resume 审计。实例面板每5秒刷新当前端点有效租约和本服务未归属租约数。只有端点暂停且两项均归零时显示实例网关排空。未配置绑定不提供实例控制；必须配置直接、独占的实际 Head 端点，不能把负载均衡器地址当成物理主机。服务暂停仍优先，恢复某实例不会恢复整个服务。SDK 与浏览器票据/连接均执行端点门控，已有连接保持续租，拒绝不消耗已有票据。Stage 新重启或人工解除允许服务整体排空或实例独立排空；只在同一明确排空的实例或已证实隔离的其他实例允许不同目标并行；未确认结果阻止进一步提交，任何未解决任务阻止恢复，配置身份发生变化仍保守阻止所有服务恢复。真实模型运行、直连客户端及其他网关需管理员独立核实。修改绑定前先结束维护任务和解除旧实例暂停；否则旧路由暂停记录会保留，需恢复原绑定处理。当前仍使用固定路由，暂未实现同模式多实例负载均衡或自动摘除，暂停唯一可用路由会拒绝其新连接。前后端及真实 WebSocket 模拟上游回归用例已添加，生产 GPU 和完整 CI 待验证。

#### 多实例路由池及自动摘除

可选 OD_GATEWAY_ROUTE_POOLS='{"cascade":["cascade-a","cascade-b"]}'。每个 ID 须对应 OD_INFERENCE_MONITORS 中相同服务及 profile 的专属直连 Head WebSocket gateway_upstream；全局最多 8 个 monitor。未配置池保持原固定路由（不增加强制健康门控），已有 OD_CASCADE_UPSTREAM 若仍设置则必须为对应池成员；选择托管模型的全级联应用仍按绑定及签名 Worker 路由，不跨模型负载均衡。实例地址仅服务端配置，不由客户端传入。迁移 0027 创建 gateway_route_health，全部 Gateway 副本共享 PostgreSQL 样本，使用数据库时间、拒绝旧结果覆盖新结果，监控身份变更不复用健康记录。后台约每5秒（另加请求耗时）并发采集固定 /health 和已校验 Monitor Native readiness；无可路由 Stage、预热未完成、任一必需容器不可用、监控不可达或无 Native 就绪快照均不可分配。单次失败立即摘除，至少间隔5秒的连续成功观察恢复；样本超过20秒视作未知并拒绝分配。每次选路在 access advisory lock 内排除服务/实例维护及不可用端点，以有效网关租约最少者优先，平局按路由哈希稳定排序；票据不预留实例，连接时重新选择并写入租约。无可用健康实例返回 no_healthy_instance，关闭码1013。既有会话不会自动迁移、重放或被健康采样强制关闭。实例面板展示健康/摘除/恢复观察/未知/固定路由。HTTP + Native 注册观测不是实际模型推理；生产升级仍需管理员确认真实生成。所有 Gateway 副本须同步升级并使用相同配置。实际 GPU 流量分配、故障切换与性能待验证。

#### Native 实际生成探测

管理员可在已明确绑定独占 gateway_upstream 的 cascade 实例进入维护并排空后，从实例面板发起文本或文本与音频探测。服务端固定使用部署 Native model、随机合成测试标识和无工具会话，不接受用户自定义 prompt、目标 URL、模型或凭证，不跟随重定向，不使用环境代理。POST /api/admin/inference/native-probes/{monitor_id} 使用 CSRF、confirm=true、32位随机 id 和 mode（text / text_audio）；GET /api/admin/inference/native-probes 返回每个当前配置实例最近一次探测。迁移 0028 持久化最新结果、探测状态、直连探测端收到首个有效文本／音频包的延迟、总耗时及有限错误码（字段名保留兼容，不计入网关 TTFT/TTFA），不保存生成文本、音频、提示词或原始上游报错。会话最多约30秒，限制事件、文本、音频及帧大小；必须完成回复且包含随机标识，音频模式还须收到有效 PCM16 音频。请求提交与观察分别写入审计。全平台身份域同一时刻最多一个手动探测，同实例30秒冷却；先在 access 锁内确认排空并提交持久 guard 再访问 Native，探测执行时阻止恢复接入及新的 Stage 重启。异常中断最多保守阻塞180秒后显示 unknown，不能视为成功；必须人工确认残留请求已结束。探测结果不自动改变路由池健康状态、不自动恢复接入、不等同 ASR/全双工/语义正确率验证。仅有签名托管路由的专用 Head 不开放该探测，避免绕开模型和 Worker 签名绑定。正常生产会话不触发周期性生成探测。实际模型及音频播放验收待验证。

#### 路由池滚动维护安全前置

启用 route pool 的服务，在实例独立维护而全服务未暂停时，Stage 重启前必须至少有一个其他未暂停、健康且样本未过期的池成员；无健康备用实例时拒绝在线重启，管理员仍可明确进入整服务维护后执行停机维护。该检查不代表备用实例具有足够算力，也不能保证重启期间不发生新的故障。路由池内本次维护期间已恢复可路由或人工解除的 Stage 重启，需要更新的健康观测以及重启后通过的 text_audio 实际生成探测才可恢复对应接入；全服务恢复时也检查本次维护内重启且未独立暂停的池成员。没有重启的普通暂停/恢复不需要生成探测。非池固定路由不新增此恢复前置。禁止在实际生成探测运行中恢复接入或开始新 Stage 重启。当前为受控的逐实例、逐 Stage 手动滚动流程（暂停、排空、重启、确认健康、生成探测、恢复），未实现自动多实例批量编排或更换镜像版本。

#### 自动滚动 Stage 重启

迁移 0029 增加 rolling_jobs。管理员在服务详情选择一个 Stage，确认后按 OD_GATEWAY_ROUTE_POOLS 服务端顺序处理整个池，至少两个实例、所有成员均须配置独占 Head 端点与 Control Agent，启动时全池健康且无暂停、未解决运维或运行中探测。POST /api/admin/inference/rolling-jobs（202，id、service、stage、confirm=true）只创建任务；GET 同路径及 /targets 查看历史及可操作范围；POST /{job_id}/stop 提交停止后续任务意图。持久化记录计划身份、当前游标、阶段、门控版本、子操作 ID、超时和审计。后台每5秒推进一个步骤（另加请求耗时），PostgreSQL session advisory lock 串行化多 API 副本；每次暂停/恢复和命令意图在 access 锁内校验，子命令与阶段意图同事务提交。Console 重启后观察既有重启任务，不自动重发；探测中断等待其 guard 到期后失败，不自动重复探测。逐实例暂停并等待有效会话及未归属会话排空（最长10分钟），确认健康备用实例，重启单一 Stage（最长25分钟），等待新健康观测（最长120秒），执行一次文本+音频实际探测（30秒请求、210秒状态阶段上限），再校验门控版本、健康及实际生成通过后恢复。任务失败、超时、配置变更、发起管理员失权或管理员停止时不进入后续实例，不自动解除当前暂停；已发出的重启/探测不强制取消，原运维 guard 仍生效。同一身份域只允许一个活跃任务，执行期间拒绝手动门控修改、发起重启、人工解除及探测，允许查看记录及停止任务。结束后可使用现有手动流程核查恢复。支持 cascade，不跨模型、不中断活跃会话、不自动扩容，不保证健康备用实例有足够资源或未来不故障。当前 Agent 仅支持 Docker restart 原容器，不支持替换镜像、Head 重建或新版本回滚；镜像升级需独立受控部署能力，本功能不得称为滚动镜像升级。真实双机 GPU、故障恢复及部署验证待完成。

Stage Control 与本地主机维护使用同一个空锁文件，保留 inode；修复旧部署的 0600 锁文件为其他用户可读，避免已移除 CAP_DAC_OVERRIDE 的容器无法以只读方式打开它。仅锁文件放宽读取权限，不改变 token、环境文件或目录的凭据权限。部署目录及锁文件应由可信部署者控制。

#### 宿主机受控镜像升级原语

固定命令 `OMNI_CONFIRM_DRAINED=1 sh scripts/pipeline.sh cascade_judge_9b upgrade`。管理员须先在 Console 暂停并排空实例、阻断直连入口、确认备用实例仍可承接流量；宿主机命令不会自行访问 Console 或解除门控。部署者先将 .env.pipeline 中唯一 OMNI_IMAGE= 设置为可信的 `registry/repo@sha256:<64位摘要>`（拒绝可变 tag 和冲突环境覆盖），保存旧部署配置和 release digest 用于人工回退。命令持有宿主机维护锁，校验当前 profile、单副本运行基线；先拉取固定镜像并取得实际 image ID，再停止 Head 与全部 Native Stage，确认旧进程全部停止，保留数据卷，使用 Compose 固定版本整组重建（不构建、不再次 pull），验证新 Head 代际、所有 Native 容器实际 image ID、运行状态及新的 Native 路由就绪状态。任何不确定结果都返回失败，不自动降级或恢复网关接入。运维人员仍须在 Console 执行实际文本+音频探测后手动恢复，再升级下一台。本命令不是远程自动镜像发布。托管 LLM 路径、跨版本配置兼容及真实 GPU 待验证。若在停止前失败，应恢复原持久部署配置再做其他运维；停止后失败须人工核查，不应混用不同版本 Head/Stage。

#### Console 自动滚动版本发布

在原滚动任务状态机增加整实例 release 操作；普通单 Stage 重启保持兼容，无需新增数据库迁移（0029 的计划 JSONB 保存已批准发布指纹，Stage 操作复用原有持久化日志）。默认禁用。配置流程：

1. 部署者在每台目标宿主机备份原 .env.pipeline 和部署配置，明确批准新镜像的不可变 digest，将每台 .env.pipeline 唯一 OMNI_IMAGE= 设置为同一镜像引用，并先在宿主机 docker pull 该固定引用。模型、部署 YAML、GPU、缓存、网络、协议兼容由部署者提前验证；不由 Console 修改。不要在发布期间编辑配置或执行其他本地维护。
2. 构建/拉取新版 Stage Control 镜像，确认没有未结束操作，再在各部署目录执行 CONTROL_RELEASE_ENABLED=1 sh scripts/pipeline.sh agent start（项目映射须为 cascade_judge_9b）。这是显式主机 opt-in；使用只读部署目录 bind mount、相同绝对宿主机路径和 DAC_READ_SEARCH（仅为读取非 root 所有的 0600 部署配置，不修改凭据权限）。Agent 已持有 Docker socket 等价宿主机 root 权限，必须仅部署在可信专用网络；不提供通用 shell 或 Docker API 代理。镜像预拉取避免挂载宿主机 Registry 凭据。正常 Stage Control 不挂载部署目录。关闭该能力前确保没有未完成发布，再以原命令（不带 opt-in）重新创建 Agent。
3. Console 设置 OD_ROLLING_RELEASES（如 {"cascade":"registry.internal/omniduplex@sha256:<64位小写十六进制摘要>"}），并在每个池成员 OD_STAGE_CONTROLS 条目设置 allow_release=true。至少两个成员、专属 Head 端点、可用 Monitor 和 Control Agent。重启 Console API 载入配置；同一身份域所有 API 副本必须使用一致配置和代码。默认无 release 入口。
4. 推理服务详情的自动滚动任务选择「整实例版本发布」，界面显示部署者批准的固定引用及执行顺序。请求只含 service、stage=release、expected_release_ref（发布引用指纹）、id、confirm，不允许任意镜像地址、命令或参数。任务入队后、暂停任何实例前，后台验证每个 Agent 的 profile、已批准指纹、预拉取镜像及单实例基线；每轮切换前重复全池预检。预检失败在任务记录显示 failed，不关闭未开始实例。慢速远程观测在接入事务锁外执行，进入事务后重新核对任务、租约、门控、健康及身份；配置身份改变使任务停止。每个实例排空后再核对旧 Head 代际，先持久化命令意图，再 POST /v1/control/upgrade。Agent 固定脚本在宿主机维护锁下使用已有预拉取镜像、重建整组 Head/Native Stage、检查实际 image ID 及新 Head 就绪，读取 POST 同 ID 不重复执行。Console 只 GET 原任务 ID 观察结果；升级最长40分钟状态等待，不确定结果人工核查解除至少40分钟。实际生成探测前后均交叉核对 Agent 与 Monitor 的新 Head 代际、批准镜像和健康状态，确认探测后没有更换 Head，才恢复流量并进入下一实例。失败、停止、超时或身份变化时保留目标暂停；不自动回滚、重发、删除数据卷或切换镜像。重新启动发布任务可能重建已经处于批准版本的实例，需管理员确认。
5. 失败后先停发后续任务、核查宿主机，依据旧 digest 与备份配置手动回退，确认所有 Native 容器一致且生成探测通过后再恢复。真实多机 GPU、私有仓库访问、跨版本兼容、只读挂载/文件权限及故障恢复须部署验收。该发布只更新 Native Head/Stage 容器，不负责 Console、WebUI 或其他外部服务的版本升级。

### 纯工具调用的原生请求 Trace

在 Native Cascade 的 function call 发布路径上，将产生该 call 的 model_result 自身的 Stage 快照附加到现有 `response.function_call_arguments.done` 的可选 metadata。纯工具调用响应及带播报前缀的工具调用都使用明确的请求引用，不借用最近的文本或音频请求。旧版上游、没有有效 Stage 快照时保持原有事件；不在工具参数、历史消息中写入 Trace，不导出原始请求 ID、工具参数或结果。Console 继续通过 response ID 将工具记录与对应响应关联，数据库按请求引用分别保存 Stage 快照；多请求响应不合并 Token 计数。本批不新增数据库迁移、不依赖 OTEL 或外部监控，也不宣称建立了 MCP 与原生 Request 的精确工具续接关系。固定上游两处发布路径的守卫检查和数据库采集回归覆盖本批；真实模型工具调用与镜像构建待验证。

## Console History 路由

生产控制台采用无 Hash 的真实路径，例如 `/providers`、`/services/cascade`、`/apps/{id}/keys`、`/playground/{id}`。侧栏、应用详情、下拉切换等使用同源 History API，支持前进、后退、直接访问和刷新；链接保留真实 href，浏览器可正常在新标签打开。已知旧书签（`/#providers`、`/#apps/{id}/keys` 等）在入口使用 replaceState 转换，不新增历史记录，不把任意 Hash 转成请求路径。根路径的登录、准入与默认页面保持原行为，OIDC 回调及退出不变。Nginx 现有 `try_files $uri /index.html` 支持深链接；外部反代需将这些页面路径原样转发到 Console Web，不能只转发根路径。API、认证、Realtime WebSocket 和静态资源路径保持原状，无数据库或 Native 镜像变更。离线设计原型和组件示例保留原有 Hash 锚点。外部反向代理部署需验证深链接及认证回调。

## MCP 管理闭环

详见 [console/backend/README.md](../console/backend/README.md)。

## 用户名同步

迁移 0038 增加可空 `users.username`，本地管理员从已有凭据表安全回填，OIDC 账号保留原身份和姓名，重新登录后更新。UserInfo 可选读取限制为 issuer 同源且不跟随重定向，校验 `sub` 与已验证的 ID Token 一致；异常不阻断已有 OIDC 认证流程，也不持久化访问令牌。诊断日志仅输出固定原因码或 HTTP 状态，不输出身份资料、访问令牌或响应正文。此字段不用于鉴权或用户合并。升级需同步 Console API、Web 和数据库迁移，Native 镜像不变。

## 统一账号展示

用户管理列表、详情标题、操作确认、待审批提示、审计操作者与账号目标、仪表盘应用及会话所有人统一使用已同步的登录用户名。用户详情分别展示用户名和姓名，保留邮箱、登录方式、角色及状态。用户目录支持用户名/姓名/邮箱搜索；审计及会话搜索同时支持用户名和原姓名。未知用户名显示「未同步」，涉及审计或所有人识别时附内部 ID 以便追溯，不以姓名或邮箱前缀猜测。审计 API 保留原 actor_name/user_name 字段，新增可选 actor_username/user_username；账号历史记录新增 actor_username，所有标签为查询时的当前资料，不是历史快照。用户 ID、issuer、subject、角色、应用归属、密钥及既有事件不变。无数据库迁移。

<a id="mcp-v3-卡片目录与统一凭据预览"></a>

## MCP 卡片目录与统一凭据预览

迁移 0039 为 MCP 服务增加图标及成功更新目录时间，为工具增加脱敏说明和参数 Schema。既有工具 ID、应用授权与服务启停保留；旧全局工具白名单不再由 UI 管理，迁移使已发现工具可供应用选择，新发现工具默认可选择，但新应用仍无授权。保留旧 allowlist/inspect API 兼容现有客户端。目录更新保留同名工具 ID 与授权、删除消失工具及相关授权，连接或命名前缀变化仍清空旧目录。注册及连接变化后 UI 尝试更新，失败保留已保存配置并提示重试。已有服务点击更新即可补齐元数据；无记录不伪造更新时间。工具详情只读，不发起工具执行。

配置详情和预览不向浏览器交付原始图标 URL，不接受 SVG；具体图标发现顺序及网络约束见下文。配置仍在数据库加密存储；管理员响应仅包含 MCP URL scheme/host、遮挡后的 path/query，以及 Authorization 和 Provider API Key 脱敏摘要。普通供应商 URL 保持现有公开 API 根地址约束。前端回显掩码，原值不变不发出凭据字段；替换输入完整新值、清空可选凭据表示删除。后端拒绝掩码作为新凭据，保留原有地址变更时防止复用旧凭据的校验。工具描述和 Schema 受大小限制并对已配置凭据执行尽力脱敏。升级只重建 Console API/Web 并迁移数据库，不要求重建或重启推理模型。

工具 Schema 解析 JSON 后格式化显示，详情只读。图标统一自动发现，不内置服务品牌映射。优先 MCP initialize.serverInfo.icons、同源 favicon 和首页 icon/Apple touch icon；再使用离线 PSL 提取 ICANN 注册域名，尝试 HTTPS 主域名及 www 官网；最后参考 [Dify 自动图标获取](https://github.com/langgenius/dify/blob/c904bb1e4e05a7b4ffd99e5fd4b527b4aa6b4435/web/app/components/tools/mcp/hooks/use-mcp-modal-form.ts)，向 Google Favicon 索引发送注册域名（不发送子域名、端口、路径、query、Authorization），仅允许固定 HTTPS 图标索引/CDN 主机重定向。IP、未知后缀、私有 PSL 域名仅查询自身服务 origin。每阶段有耗时及响应大小上限，不接受远端 SVG/HTML 作为图标，不允许任意跨域跳转；成功获取的 raster data URI 使用已有 icon_data 数据库字段持久化。网络失败不影响工具发现；默认标志与左侧导航统一使用官方 MCP 标志的共享矢量路径，按 Console 主题继承颜色。已有服务点击「更新」即可重新获取，无需重新注册。没有新增 API 字段或数据库迁移；图标索引可能因部署网络不可达而失败，继续显示默认 MCP 图标。

<a id="推理控制台-v5"></a>

## 推理控制台

布局及交互参考[已审核原型](design/console/inference-review-v5.html)；原型使用演示数据，运行指标使用实际观测。服务列表每张卡汇总有效网关会话、运行容器阶段（含 Head，全部副本运行才计入）、可路由 Native Stage、近 24 小时平均 TTFA / P95 / 响应失败率；公开标识弹窗包含统一接入地址与已配置 model，不等同于实际授权。运行指标不重复展示。服务详情仍支持实例选择、部署与日志。

Native Stage 没有独立 HTTP Docker 探针时，使用 Head 的真实 readiness 观测：监控快照 120 秒、Native 45 秒新鲜度；区分无可路由、部分可路由、启动预热与未知，容器运行不能推断模型已就绪。Docker 探针与阶段级 readiness 分开标注。LLM API 本地适配器就绪不代表远端生成正常。历史响应性能、GPU 趋势各自独立全宽面板，双列图表，移动端单列；平均与 P95 实线/虚线、GPU 显存 GiB，缺测不填零，真实零保留。

Stage 运维表保留「Stage」和「操作」两列；确认后仅目标行显示置灰「重启中」，服务器独立跟踪状态，其他满足排空和健康要求的不同 Stage/Worker 可真正并行。相同目标不重复提交，结果不确定的任务保持保护；操作记录服务端按实例每页10条，刷新保留当前页，活跃任务独立查询且不受分页影响。原生 ASR/Judge/LLM/Talker/Code2Wav 与 API ASR/LLM/TTS Worker 各自独立；API Worker 校验实际单容器代际、Docker health、Head 到对应 Worker 的私有通信以及运行进程并发读回，不把 Head-local Stage5 当作独立 GPU 容器或把通信就绪当真实供应商推理。Head 独立重启仍禁用，须整条 Pipeline 排他停启。未进入维护、排空中、观测缺失、不支持重启等禁用原因可悬停、聚焦或点按查看。网关排空后仍需核对直连及 Native 在途请求。仅展示采集器实际返回的 Worker，旧采集器缺少字段时省略该行。 [Stage 重启操作审核稿](design/console/stage-restart-actions-review.html)

管理员「推理管理 → 告警中心」：当前告警为未恢复状态；历史告警为已恢复生命周期，通过既有持久化 alert_key 关联触发及恢复事件，缺失触发时不估算时间或持续时长。返回最近 100 条事件及最多 500 当前状态；保留 30 天。通知记录单独查看投递状态、错误码、累计尝试次数、时间与详情，无完整逐次请求日志或密钥。系统设置 → 告警通知提供规则及管控通知渠道，支持显式测试通知和脱敏投递详情；配置、协议及安全规则见 [管理员告警通知设置](console-alert-settings.md)。MCP 在个人分组提供受身份域隔离的目录和授权配置，连接、发现、启停和删除仍仅管理员。

无新增数据库迁移；升级 Console API 与 Web，推理模型无需重启。现场操作前须核实实际监控和运维能力，不以模拟数据替代。

### Playground 文字播报

[已批准的直接发送入口](design/console/playground-speech-review.html)位于原发送按钮左侧。已连接且确认[文字播报能力](REALTIME_WIRE.md#文字播报)后，在普通消息输入框输入最多 500 字，点击文字播报图标直接提交朗读，无需弹窗，不调用 LLM；普通发送按钮和 Enter 仍发送普通消息。Playground 使用默认忙时拒绝策略；API 仍可显式选择忙时排队。提交后清空输入框，响应开始前明确拒绝且输入框未被编辑时恢复原文；已有新草稿则不覆盖。播报按助手消息单独显示状态和取消操作。票据仅授权当前连接。API 示例见[文档原型](design/console/realtime-api-review.html#speech)。

### Playground 逐轮数据归属

[整轮性能瀑布图](design/console/playground-waterfall-review.html)以一次用户输入为一轮。同一输入的多次模型请求、各批工具及续答共用一个性能入口。每批按调用逐行显示，并行耗时取最早开始至最晚结束的跨度。工具执行期间可打开查看进度，续答到达后原位更新。

平台普通 TTFT/TTFA 统一由 Gateway 使用同一网关单调时钟计算：从收到非空 ASR 最终转写（文字输入从网关接收有效文字提交）到收到首个非空有效文本回复／有效 PCM16 音频包。工具参数和空白文本不计首字；无首包显示 —。Gateway 向 Console 浏览器实时发送 console.performance.first_packet（同连接 response_id、ttft_ms、ttfa_ms），终态沿用 console.performance.response。Console Playground 仅显示网关提供的普通指标，缺数据不使用客户端读数冒充。独立 WebUI 不在本次维护范围。E2E 仍保留现有客户端估算，不新增服务端 E2E。

[Playground 整轮瀑布图](design/console/playground-waterfall-alignment-review.html)按输入共用一条时间轴。语音以客户端估算的发声结束为 0，文字以本轮提交为 0。语音 TTFT、TTFA 两条从客户端收到该输入的 ASR 最终转写事件处开始，文字从 0 开始。条长和读数保留网关原值，E2E 仍从 0 画到客户端实际收到首包。只看首包按各条平移后的最晚终点裁切。切换视图不改变原始读数。

[首包指标释义](design/console/playground-metric-help-approved.html)位于瀑布图顶部四项指标名旁。点击圆形感叹号查看当前输入方式的计时起止点。首音按收到首个有效回复音频包计，不包含随后播放前的缓冲。图下方有输入 ID 时直接显示。

每轮展示实际观测到的 Stage。普通语音首请求按 ASR 完成事件对齐。语义打断的辅助 ASR 和回复判断（RJ）可分属不同请求，按各自相对输入的偏移定位。语音预判可能先于最终转写事件完成。文字 RJ 无论空闲或播放中都归属实际提交的文字，判定无需回复时只展示本次判定。文字生成、预判后生成和工具续答按网关观测的响应创建时间相对本轮输入的偏移估算位置。工具可并行，各行耗时不累加。缺少定位依据、存在多个无法区分的生成请求或记录截断时，保留可确认的读数，不将未知位置画在零点。位置估算及耗时估算标记为 ≈，观测下限标记为 ≥。需同步升级 Native Head、Console Gateway 和 Web，历史缺测不回填。

Playground 逐轮性能瀑布图的轴、选中阶段读数及耗时在时间超过 1,000 ms 时显示 s，未超过时显示 ms，缩放与指标计算仍使用原有时间值。选中阶段的字段和值起始边线对齐。 默认将整轮时间轴适配到视口宽度，可切到仅首包并放大指定阶段，比例不改；已知拓扑以语音识别、回复判断、语言模型和语音合成等阶段名称显示，未知拓扑保留技术标识。

Playground 右侧按「模型配置」「会话参数」「客户端设置」「会话工具」分区，首次进入或刷新时选中「模型配置」。收起后再展开保留手动选择。系统提示词只在会话参数主面板编辑；调整弹窗保留打断策略，生成与上下文、语音合成和轮次参数默认收起。仅支持模型声明的 Temperature、最大输出及合成参数临时覆盖，未开放 Smart Turn、历史轮数和其余采样项临时覆盖；后者随应用配置展示。模型配置展示实际应用绑定的型号，不提供修改；未知型号不猜测。会话工具的授权列表默认收起，数量计全部已授权项（含暂不可用），加载和失败不当作零，调用限制另行展开。「播放缓冲」仅保存在当前浏览器，下次语音连接生效，不写入应用配置或会话协议。选择「不缓冲」沿用原浏览器排程；「均衡」默认按 240/240/400 ms，「更稳」按 320/400/600 ms（初次攒包、续播攒包、单次最长攒包等待），出现可观察的续播欠载时在上限内自适应。三档参数默认折叠，展开仅展示，首包到达计时、服务端首音和内部测量保留；不再显示播放诊断。语义打断有效时才显示「降低音量至」，初始为 30%，仅当前浏览器保存并在下次语音连接使用。成功结束的短回复立即排程，只有音频源自然播完才确认；清除、打断和断连放弃未播缓存。

云端工具的输入与输出仅在当前授权的 Playground 连接里供调试，历史 MCP Trace 继续使用执行元数据。

工具调用与其关联的回答共用该轮的助手消息区域。展开调用可使用对话列的可用宽度。Realtime 事件对话框在宽屏最大 1120 px，显示和导出的事件时间使用控制台时区。事件历史仅保存在浏览器内存，并使用有界且去除媒体正文和思考摘要正文的预览；限制及导出格式见 [Console 工程手册](../console/README.md)。

Native 级联在确定单个语音或文字输入时传出该输入的会话内标识，纯工具响应和后续工具续答沿用这一标识。Judge 明确忽略的输入保留原轮次和已观测的判定耗时，不产生首包样本。实际输出拒答文字的回复仍计首字。新输入使用自己的标识。打断后，迟到的工具结果、输出和取消确认不能覆盖新输入，迟到的性能记录仍按原标识匹配。多个来源或标识冲突时保留独立回复，不按轮次顺序推断归属。

Console 网关只持久化会话域内的标识摘要，实时性能事件另带本连接的响应标识供浏览器关联。普通首包统计按同一会话、同一输入组成轮次，取该轮所有已观测响应的最早首包（包含取消的前缀，不以续答替代），按最后已知终态判断完成资格并以轮次完成时间归属统计窗口。新记录明确工具待续答时不算已完成；旧无关联记录保留独立历史样本，不能重建归属。响应量、失败率和 Token 仍按响应累计。应用会话列表不返回未使用的最后一次响应 TTFT/TTFA；逐轮 Trace 接口保留。实时整轮瀑布图（#183）需一同更新 Native 镜像（含运行时补丁）、Console API 和 Web；新会话开始采集，该项没有新增数据库迁移。

独立的历史会话与统计按显式输入归并（#184）需应用数据库迁移 `0047`，用于保存明确的 Judge 无回复元数据。历史记录缺少可靠输入关联时，保留独立回复，不猜测也不回填轮次 ID。

## 应用详情与 Provider 参数定义（V6）

模型配置、快速接入、创建／编辑应用和 Playground 的 API 模型标签统一用「模型供应商 / 模型名」；本地模型使用「本地ASR/型号」「本地LLM/型号」「本地TTS/型号」「本地Judge/型号」，非重复的仓库命名空间保留，不使用技术绑定 ID。本地型号来自实际启动的 Native Head 配置，不用仓库示例猜测。连接前读取当前身份域中与网关上游明确关联的 Node Agent（`gateway_upstream`）快照；多实例不一致、未配置监控或型号未知时明确显示型号未上报（旧历史仍为型号未记录），不显示假型号。API 绑定只展示已有目录名称，不用内部绑定 ID 替代。连接历史只使用该连接初次确认时保存的模型身份，旧会话未记录的型号不会回填，当时已记录的旧型号仍可查看。需升级 Native、Node Agent 和 Console；无需新增数据库迁移。

应用详情保留快速接入、模型配置、会话配置、工具、API 密钥和日志。推理模式从管理 → 编辑应用修改。全级联可绑定已授权的 LLM、ASR 和 TTS。本地模型由服务指定，Judge 仅查看。本地 Cascade ASR/TTS 默认 0.6B，部署可独立选择 1.7B（见 [部署指南](DEPLOYMENT.md)）；0.6B TTS 不支持风格提示词。已有风格覆盖须手动清除或保留 1.7B，不自动删除。模型配置通过右侧图标打开参数，每个可选推理参数使用统一的覆盖开关：关闭即移除应用覆盖并沿用服务/模型默认值，开启后才可编辑实际值（布尔与枚举为下拉、数值为滑块及数值输入，文本为输入框；无合法有限范围的数值保留输入框）。明确设置 false 与未设置不同。Playground 对现有允许临时覆盖的参数同理，不扩大原授权。参见[已审核统一参数原型](design/console/model-parameter-overrides-approved.html)。切换模型后清空该阶段不适用的参数覆盖。ASR 参数按实际模型 YAML 动态设置：火山引擎流式模型及声明支持的本地 Qwen3-ASR-0.6B/1.7B 可配置对应字段；无支持字段的模型如实显示。流式模型名称旁显示 STREAM-ASR，Playground 在同一用户气泡持续更新临时文本，最终结果才进入历史。详见 [API ASR](API_ASR.md)。工具只配置授权、调用轮数和结果等待时间。 [托管 API TTS 配置](API_TTS.md)

<a id="qianwen-audio-4"></a>

**千问 Audio 4 连接配置**

在「模型供应商 → 千问 → 连接配置」填写北京地域的服务器 URL 和同一平台、同一地域的 API Key。千问预置共用一条连接。已有下列地址的用户升级 Console API 和 Native 后可保留原配置。

| 平台 | 服务器 URL |
| --- | --- |
| [千问 AI 平台](https://platform.qianwenai.com/docs/developer-guides/getting-started/regions) | `https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1` 或 `https://maas.qianwenaiapi.com/compatible-mode/v1` |
| [阿里云百炼](https://help.aliyun.com/zh/model-studio/regions)北京业务空间 | `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，将 `{WorkspaceId}` 换成实际的 [业务空间 ID](https://help.aliyun.com/zh/model-studio/obtain-the-app-id-and-workspace-id)（`llm-…` 或 `ws-…`） |
| 百炼旧版通用域名 | `https://dashscope.aliyuncs.com/compatible-mode/v1` |

语音请求只发往所配置主机的 `wss://<主机>/api-ws/v1/inference`，不跟随重定向或自动更换域名。百炼将旧域名用于存量业务兼容，并说明自 2026 年 9 月 30 日起不再支持新特性。OmniDuplex 可按旧地址直连，模型是否可用仍取决于该接入点和账号授权。新配置优先使用业务空间专属域名。切换前须核对其他模型的依赖、清除模型专属密钥并重新填写供应商凭据。

从「预置 ASR 模型」启用 [流式 ASR](API_ASR.md#千问-audio-4-流式识别)，从「预置 TTS 模型」启用 [TTS](API_TTS.md#千问-audio-4)。这两个入口独立于「批量添加」返回的模型列表。然后在「应用 → 模型配置」选择、编辑并保存，新会话生效。

ASR 和 TTS 分别由 `qwen/qwen-audio-4-asr-streaming.yaml` 和 `qwen/tts/qwen-audio-4-tts.yaml` 声明。`platforms` 限制可用接入点，Console 和 Worker 使用同一校验规则。TTS 继承 `tts_providers.yaml` 中的适配器公共规则。

后端从 `console/backend/app/providers/models.yaml` 读取公共参数规则和各阶段的默认配置。每个预置模型在 `console/backend/app/providers/<preset_id>/` 下有独立的 YAML。千问、DeepSeek、MiniMax、硅基流动、vLLM 和 Xinference 均有语言模型定义，千问、硅基流动、vLLM 和 Xinference 也有 ASR 模型。预置文件只描述模型能力与 Console 支持的参数，不会注册连接、授予访问权限或自动部署模型。

例如，vLLM 的 `qwen-qwen3.5-9b.yaml` 使用上游 ID `Qwen/Qwen3.5-9B`，并声明短名 `Qwen3.5-9B`。匹配使用供应商 preset ID、阶段和不区分大小写的完整模型 ID 或显式别名。应用中的显示名称不参与匹配。未命中时依次使用供应商、阶段通用配置，自定义名称不会被模糊匹配。DeepSeek 开启思考时按网关支持范围收窄参数；后端同时提供有效开启和关闭时的采样规则，应用编辑器按应用的有效思考设置即时切换，而非只用 Provider 默认值。旧覆盖若变得不适用，编辑器保留该行并阻止确定，需用户关闭该覆盖或恢复原思考设置，不静默删除。

模型文件参考 [Dify 官方模型插件](https://github.com/langgenius/dify-official-plugins/tree/8b9ca9462ca4654c2f807a1c1a99ee761d53d32b/models) 的结构及部分参数数据，按 OmniDuplex 的协议和网关限制改写。文件中的 `reference` 为该版本下的相对路径，只用于溯源。千问对应 tongyi，vLLM 参考 openai_api_compatible，Xinference 参考动态规则。无对应条目的模型使用项目定义。运行时不访问插件仓库。

- `model`、`aliases` 和双语 `label` 分别用于上游 ID、别名和展示。语言模型使用 `model_type: llm`，语音识别使用 `speech2text`。能力标识 `features` 由后端转换为界面标签。
- `model_properties` 记录模式、上下文长度或转写文件属性。自托管模型的上下文为 null 时由部署配置决定。文件属性只用于描述上游，实时音频仍遵守网关协议。
- `parameter_rules` 中 `scope: session` 声明可配置参数。名称通过 `use_template` 映射到会话字段，例如千问的 max_completion_tokens 对应 max_tokens。范围取模型、网关和已知上下文上限的交集，推荐默认值超出范围时取最近边界。浮层关闭开关后仍由服务决定实际值。
- 语言模型的 `scope: upstream` 保留不开放给应用的上游选项，例如回复格式。流式 ASR 的同类规则由适配器校验并生成独立的 `asr_parameters`，应用只能覆盖模型声明的字段。
- `model_properties.app_thinking` 与 `scope: thinking` 共同声明可配置深度思考能力。通过共享的模型规则、应用配置（`llm_thinking_parameters`）、签名会话授权和 Worker 逐请求真实 Provider 校验；不改变未配置时的原 wire 行为。详见 [API LLM](API_LLM.md)。
- 以 `qwen/qwen-plus.yaml` 为例，温度默认 0.3，Top P 为 0.1–0.9。重复别名、错误类型、越界默认值和无交集的范围均会触发校验错误。修改后运行 `python -m pytest tests/test_provider_model_schema.py`（位于 console/backend），重建并重启 API。

`GET /api/me/apps/model-schema` 返回配置元数据。可用模型接口的 `profile` 与保存应用时的校验共用同一套匹配规则。能力标签来自静态声明，实际可用性取决于上游服务和部署配置。

同一应用内切换页签保留内存草稿，离开应用、刷新页面会丢弃未保存修改。PATCH /api/me/apps/{app_id}/configuration 使用 version 校验，单事务写入绑定、会话默认值及可选 tool_ids，版本只递增一次。旧版本返回 409。保存后现有连接会因版本变化失效，在线调试使用已保存配置。界面「语义VAD」使用 semantic_vad（Smart Turn），「VAD」使用 server_vad。视频帧由支持的客户端采集，控制台不会自动打开摄像头。仅文本会话保留 turn_detection=null。

吊销保留密钥记录。DELETE /api/me/apps/{app_id}/keys/{key_id} 经所有权校验后立即删除密钥，并记录 key.delete 审计事件。此操作独立于应用草稿。历史会话仍可查询，删除后不再显示密钥名称。

### 推理实例并发上限（Node Agent、Native 同步升级）

运行概览的流水线与 Stage 表中，「并发上限」是运行进程已加载的配置上限：Head 为会话、Native Stage 为序列、API Worker 为在途请求。不是 Gateway 共享 admission cap、平台总会话数或可承载实时语音路数，不能跨 Stage 相加。旧镜像、旧 Agent、无可靠独占项目对应关系、缺测或多副本不显示猜测值，也不能提交设置。仅管理员可在该实例「运维」的单 Stage 行打开设置。保存只原子写入该 Node Agent 对应 Compose 项目/profile 的类型化配置（`deploy/native/capacity-state` 专用目录），不修改供应商、模型、环境变量或原始 YAML，不自动重启，不改变运行中的会话。Native 启动独立于 Console 数据库，缺失或损坏配置记录时使用原始部署基线；系统不把就绪或重新挂载当成生效凭据。

若保存请求未收到确认，不自动重试：刷新并重新打开设置核对启动配置是否已变更，当前生效仍以运行进程读回；确认本地配置目录无法写入时，按部署手册准备容量目录后再提交。

保存后重启生效。在现有维护入口暂停接入、确认排空（包括直连和 Native 在途请求）。Head 会话数上限仍需对应 **整条 Pipeline** 协调 stop/start。全级联的 Native Stage（ASR、Judge、LLM、Talker、Code2Wav）在 Head、Stage 和 Node Agent 均具备独立容量协商能力时，可独立重启目标 Stage；其它待生效 Stage 或 Head 配置不由该操作应用。旧版本及尚未验证协商的实例保留协调重启保护。Head 保持同一代际；目标 Worker 启动时通过现有 Native master deployment-id 查询继承该 Head 已加载的模型会话状态容量（不是仍待应用的 Head 配置，也不是 YAML 默认），并验证所属 project/profile/deployment。重新注册时只接受本机已保存、目标 Stage 私有启动身份匹配的 max_num_seqs，不采用远端模型/拓扑/其它配置；实际 worker scheduler 值和 Head client/StagePool 容量契约均经读回验证；并行时，只允许当前受控批次准确匹配的其他目标代际变化，禁止未授权变化。API Worker 通过独立容器重启、健康、Head 私有通信及实际并发读回验证；保存、整条 Pipeline 及发布保持排他。若拒绝、无法证明容量、实际启动失败或状态不确定，保持维护并依原操作记录人工核查，不自动回滚或恢复接入。若启动失败，运维人员可在拥有本机 Docker 权限的部署终端运行 `sh scripts/pipeline.sh agent capacity-rollback PROJECT STAGE`（仅恢复指定 Stage 先前已读回的启动值，输出前后数值，不回退其他已成功配置，不重启），再按既有维护流程协调重启。原始部署 YAML/.env.pipeline 不被改写。该 bind mount 在同一部署目录重建容器时保留；迁移主机或 checkout 时须随部署备份/恢复 `deploy/native/capacity-state/`，Console 数据库单独备份不包含该目录。API Worker 单独修改不阻塞 Native Stage 重启；Head 与其他 Stage 的待应用配置只在各自受支持的操作中生效。升级并行运维时先排空且结束既有任务，更新 Console API/Web、Node Agent 与带并行 Head 容量报告保护的兼容 Native 镜像；不混用新旧控制组件。新版 Agent 在既有鉴权 health 返回明确的并行及 API Worker 能力，旧 Agent 缺失所需能力时 Console 在写入意图和发送重启前明确拒绝新的并行或 Worker 远程操作，不制造结果不确定；旧单目标 Native/ASR 路径仍按原条件。多 Pipeline 必须以各自明确配置的 project 路径和 monitor/control 独立凭据建立关系；未完成的动态注册和跨节点调度不在此功能范围。

### 宿主机资源监控

资源页按认证的 Node Agent 主机身份去重（同宿多 Pipeline 不重复），CPU 采用两次宿主机采样差值、内存为 MemTotal−MemAvailable，存储为一个显式配置的文件系统而非各盘合计。仅管理员可访问当前身份域。历史每分钟至多一个实际样本，保留七天，7天视图使用每5分钟最后实际样本。旧 Agent、过期或缺测以 — 显示；运行概览保留原有 Pipeline/Stage。GPU 历史查询仍按明确选中的监控实例（不同别名可能有不同历史数据）；从运行概览进入资源时延续当前选择，宿主机去重不会把 GPU 查询悄悄切换为另一实例。


### 宿主机网络 I/O

「推理服务 → 资源 → 宿主机资源」按单张网卡显示最新接收（RX）、发送（TX）速率及各 UTC 分钟内有效秒级速率样本的独立峰值，单位为十进制 Mbps。当前分钟可能尚未结束；历史图不把 RX/TX 或多网卡相加，不把物理链路速率当成公网带宽，也不计算未知限速的利用率。默认按可用网卡选择，历史设备在所选范围内仍可查看；同名不同设备显示引用前缀。物理／硬件支持的虚拟机网卡由宿主机 sysfs 链接证明，排除回环以及 virtual/net 下的 veth、容器/软件网桥、bond、VLAN 和隧道，bond/VLAN 等逻辑接口不与物理成员混加；无可辨认硬件网卡时显示缺测。

Node Agent 使用同一宿主机身份和一个共享网络采样器；只读宿主机 PID 1 的 /proc/1/net/dev 及 /sys/class/net 显式绑定，约每秒以单调时钟和累计字节差分计算 Mbps = Δbytes × 8 / Δseconds / 1,000,000。首次、计数下降、接口变更、超过 3 秒的采样间隔及缺失均不展示为零；实际有效零照常保留。Agent 不进入其他网络命名空间，不抓包、不开测速连接、不请求新的 capability；最近四个分钟桶及最多 16 张可辨认网卡有界保存并上报，超限有提示。每个有效采样按其结束时间计入 UTC 分钟；两个方向的峰值不保证发生于同一瞬间。

独立 Monitor token 端点 /v1/monitor/host-network；Console 每分钟拉取并按已有认证 host_ref 去重，保存每主机/网卡/分钟峰值以及最新快照；多项目重复取样、同一窗口重放或分钟内 Agent 重启不重复计量或降低已有峰值。历史保留 7 天，7 天范围显示每 5 分钟最后一个有实际采样的分钟峰值，并非 5 分钟合计或平均。采样失效显示 —，历史缺测不填零，不跨失联区间连接。仅当前身份域管理员经 /api/admin/inference/host-network 查询配置的监控实例；Monitor token 无控制权限，旧 Agent 404 不影响 CPU/内存/GPU 采集。运行概览、推理模型与 Stage 数据不变。实际云厂商公网限速、链路方向及账号流量需结合外部云监控核实。[批准原型](design/console/inference-host-network-approved.html)。
