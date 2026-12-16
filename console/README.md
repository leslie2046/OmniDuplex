# OmniDuplex 控制台组件与验收

Docker 构建、首次部署、接入已有推理网络及镜像升级见[根目录部署说明](../README.md#console-docker)。下文用于本地开发和验收。

本目录提供 React、TypeScript、Vite 和 Ant Design 的公共组件与验收页。默认入口接入身份服务、用户管理、我的应用、应用级 API 密钥和会话日志。先按[后端手册](backend/README.md)完成配置和迁移，再启动本地开发服务器。详见[实施计划](../docs/CONSOLE_IMPLEMENTATION.md)。产品交互参见[设计档案](../docs/design/console/index.html)和[控制台规划](../docs/CONSOLE.md)。webui/ 仅用于独立测试，控制台不依赖该目录。

## 运行

使用 Node.js 24，在本目录执行以下命令。

```sh
npm ci
npx playwright install chromium --only-shell
npm run verify
npm run dev
```

开发服务器根路径展示控制台，/samples.html 展示独立的组件示例，/samples.html?workspace 展示共享侧栏、顶栏和内容区。生产构建只输出控制台。verify 顺序执行样式检查、主题及图标生成、类型检查、构建、Playwright 测试。测试在 127.0.0.1 的 4173 端口启动本地预览，同时离线打开设计原型。端口被占用时先关闭原预览。

## Playground 语音与文本调试

按[后端手册](backend/README.md)配置 Native Cascade 或 AURA 2 上游，在 HTTPS 或本机回环地址打开控制台。选择「Playground」或从本地级联或 AURA 2 应用的「快速接入」进入「在线调试」。点击「开始通话」并允许使用麦克风。浏览器每次连接都通过同源接口申请一次性票据，无需填写 API 密钥。同一登录会话同时申请多张票据时仅最后一张有效。

点击「文本对话」可跳过麦克风授权。每条消息最多 500 个字符，按 Enter 或点击「发送」提交。助手回复期间可以起草下一条消息，收到本轮结束事件后可再次发送。等待超过 60 秒会结束连接。验收时拒绝麦克风权限，连续发送两条消息，检查流式回复和上下文。结束后可以回看，重新连接会清空记录。

语音验收时连续对话两轮，在播放中说话检查打断，静音后确认不再识别语音。挂断后检查麦克风释放、转写可回看，再重新连接并确认应用日志中出现新的会话。生产部署需允许加载构建产物中的 capture 音频工作线程脚本。

## 从设计到实现

1. 读取[项目 Skill](../.agents/skills/omniduplex-frontend-design/SKILL.md)，确认角色、页面、异常状态及[视觉规范](../docs/design/console/design-system.html)。
2. 主题值只维护在 [tokens.css](../docs/design/console/ui/tokens.css)。浅色放在根规则，深色只写覆盖值。图标路径来自 [icons.js](../docs/design/console/ui/icons.js)。开发启动和构建时 scripts/prepare.mjs 提取变量与路径，输出到本地 .generated/。修改来源后重新启动开发服务器。生成目录不提交，生产构建不读取 Skill 或设计档案。
3. 在应用根部使用 ConsoleTheme 统一驱动文档主题、Ant Design ConfigProvider 和挂载在 body 的浮层。页面从 [src/ui](src/ui/index.tsx) 引入 Button、Icon、Table、Dialog、Drawer、Trend。示例见 [src/samples.tsx](src/samples.tsx)。抽屉支持 detail、trace、performance 三种宽度。列表详情通过 returnFocus 传入触发按钮引用，确保展开期间按 Esc 也能恢复焦点。危险弹窗传入 danger，明确操作后果和确认按钮文案。
4. 交互缺失时先补公共组件和示例，再接业务。保留图表文本数据、键盘关闭和焦点返回。组件尺寸、表格列、数据点坐标与媒体查询按内容选择。颜色、间距、字号、圆角、阴影和动效使用语义变量。图标或品牌资源使用原始文件。
5. 静态原型继续直接引用共享 CSS 和原生浮层。新版页面不得新增历史散落的颜色和间距。改动设计时同步受影响的原型、设计说明和视觉基线。

## 检查范围

- npm run lint:design 检查 src 下的 CSS 颜色和间距字面量、未定义主题变量、JSX 内联样式及公共层之外直接导入 Ant Design。对历史原型的独立 CSS 只检查主题变量引用和重复定义。动态生成的样式、业务含义、文案和资源授权还需人工评审。
- npm run build 后可运行 npm test。组件示例和深色危险确认以 Windows 的 Playwright Chromium 为基准。完整原型逐页检查两套主题、四个宽度下的横向溢出及移动端按钮尺寸，另测角色限制和逐轮性能入口。
- 在 Ubuntu 24.04 运行 `npm run test:users-visual`。它构建生产入口，用固定的演示数据打开 `/users`，比对 1440 × 920 和 390 × 844 下的明暗全页截图，包含共享导航、用户列表以及手机端首屏以下的内容。[设计稿与基线核对记录](../docs/design/console/REVIEW.md)记录了设计来源和当前接入范围。两套像素测试均使用锁定版本的 Playwright Chromium 和本地 Noto Sans SC。
- 检查失败时查看 test-results 内的实际图、差异图和追踪文件。用户管理的 CI 差异包含在 console-users-visual-diffs。确认差异符合当前设计稿后，限定受影响的测试更新基线，审阅 Git 差异，再重新执行相应测试。

```sh
npm test -- --grep "视觉基线 · 390" --update-snapshots=changed
npm run test:users-visual -- --grep "mobile · dark" --update-snapshots=changed
npm run verify
```

GitHub Actions 在相关推送或拉取请求中运行组件验收和用户管理视觉回归。用户管理截图测试失败时，Console design 的 verify 作业也会失败。工作流中基线以只读方式校验。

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


生产 Console 页面使用 History 路由，支持直接访问 `/providers`、`/apps/{id}/keys` 等路径。已知旧 `/#...` 书签会自动转换；Nginx 现有 SPA fallback 不需要修改。外部代理须允许这些路径访问 Console Web。认证和 API 路径保持不变，离线设计原型仍可使用 Hash。

## 系统设置设计稿对齐（待验证）

以 `docs/design/console/console.html#settings`、`#limits`、`#retention` 及对应 previews 为页面验收依据。生产路由分别为 `/settings`、`/settings/limits`、`/settings/retention`。站点与品牌采用双栏（窄屏纵向堆叠），准入与并发、日志保留为单栏，页签独立保存且继续使用数据库版本校验。禁止增加原型未定义的运行边界及部署卡片。未实现的品牌图标切换、审计日志清理明确为只读，不伪造可保存功能；会话保留策略沿用后台周期清理与 0 表示不限的真实语义。新增测试覆盖三个页签、独立保存、权限、1440/390 明暗主题的布局并附截图，待 CI 与人工视觉对照验证。

## 登录页双入口（2026-12-15，已审核待验证）

依据[已审核原型](../docs/design/console/01-login.html)，在登录首页直接展示本地用户名和密码（仅限已初始化的本地超级管理员）；SSO 保留原 OIDC 授权码流程。未初始化本地账号或状态查询失败时保留 SSO 主操作。使用同源 `POST /auth/local/login`，不新增认证协议、数据库迁移、环境变量或模型镜像；失败清空密码并保留用户名，支持键盘和显示/隐藏密码。审批与禁用状态保持原行为。Playwright 覆盖双主题、1440/390/320 宽度、失败、限频和登录成功。实际构建、截图对照及 GitLab 联调待 CI 和部署验证。

## 模型目录 V2.1

管理员进入「推理管理 → 模型供应商」，选择已配置并启用的供应商。点击「批量添加」自动读取目录，可重新获取。服务端最多返回 500 个模型 ID，仅采用明确的 LLM 或 ASR 类型元数据。未分类的模型需在行内指定类型，已登记的模型不可重复勾选。搜索、切换分类保留选择，「全选当前结果」只处理筛选范围内的可选项，单次最多添加 100 个。提交前可用「只看已选」核对。获取目录不代表推理验证成功。

「移除」和「批量移除」仅删除本地模型登记，包括模型独立配置，保留供应商连接与上游模型。需要保留配置时请使用停用。批量移除的全选范围覆盖当前筛选结果的所有分页，更改筛选会退出移除模式。点击引用数查看关联应用，先在应用中更换模型。确认时服务端再次检查版本、引用和探测状态，任一项冲突则整批取消。刷新后重新选择。

更新时先部署控制台后端，再更新前端。原有同类型导入请求仍然有效。无需修改数据库结构或重启推理模型。
