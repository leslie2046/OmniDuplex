# OmniDuplex 控制台组件与验收

Docker 构建、首次部署、接入已有推理网络及镜像升级见[部署指南](../docs/DEPLOYMENT.md)。下文用于本地开发和验收。

本目录提供 React、TypeScript、Vite 和 Ant Design 的公共组件与验收页。默认入口接入身份服务、用户管理、我的应用、应用级 API 密钥和会话日志。先按[后端手册](backend/README.md)完成配置和迁移，再启动本地开发服务器。详见[OmniDuplex Development](https://github.com/users/leslie2046/projects/1)。产品交互参见[设计档案](../docs/design/console/index.html)和[控制台规划](../docs/CONSOLE.md)。webui/ 仅用于独立测试，控制台不依赖该目录。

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

按[后端手册](backend/README.md)配置 Native Cascade 或 MiniCPM-o 上游，在 HTTPS 或本机回环地址打开控制台。选择「Playground」或从已接入的全级联或端到端应用的「快速接入」进入「在线调试」。选定输入模式后点击「开始通话」，语音输入需要麦克风权限；MiniCPM-o 只支持语音输入。浏览器每次连接都通过同源接口申请一次性票据，无需填写 API 密钥。同一登录会话同时申请多张票据时仅最后一张有效。

全级联默认语音＋文本输入，可在连接前选「仅文本输入」；MiniCPM-o 端到端仅开放原生语音交互。草稿不会自动建连或发送。连接后每条普通文本最多 500 个字符，Enter 发送、Shift + Enter 换行，生成或播放期间仍可继续发送，服务器按当前打断策略处理。支持文字播报的语音连接也可直接朗读输入，不经过 LLM。工具调用默认折叠。支持的模型若经实际 Provider 返回公开思考摘要，Playground 独立展示该摘要，不计入普通回答或合成内容；未收到公开摘要不证明模型未思考。

用连续两轮语音验证转写、打断和静音。顶部声纹在连接后显示。点击助手回复下方的性能指标，验证 TTFT、TTFA、E2E-TTFT、E2E-TTFA 和瀑布图。挂断后可回看对话，重新连接会清空当前记录。生产部署需允许加载构建产物中的 capture 音频工作线程脚本。

点击对话右上角的终端图标查看 Realtime 事件。「批量导出」会将当前记录按顺序下载为一个 JSON 文件，包含时间、收发方向、事件类型和经过处理的载荷预览。音频、图像和视频等媒体字段只保留占位及可知长度；公开思考摘要和识别到的 reasoning/thinking 正文也从事件预览及导出省略；超长事件、非法 JSON 和二进制帧也仅保留可用的诊断元数据。浏览器内存中最多保留最近 5,000 条且记录的 JSON 大小合计不超过 2 MiB，先达到哪个上限就从最旧记录开始移除。可按方向和事件类型组合筛选，筛选不移除历史。导出包含全部仍保留的事件，不受显示筛选影响；普通文本仍可能含敏感内容，不宜直接分享。此限制不改变 WebSocket 实时传输、播放、服务端或 Trace。「清空」经确认后清除本次记录，后续事件继续记录。

本地 TTS 编辑器可选择「自然平稳」「专业客服」「冷静理性」，选中后可继续修改提示词。未配置时预填「自然平稳」，应用设置优先沿用服务提供的提示词，Playground 优先沿用应用配置。

## 从设计到实现

1. 读取[项目 Skill](../.agents/skills/omniduplex-frontend-design/SKILL.md)，确认角色、页面、异常状态及[视觉规范](../docs/design/console/design-system.html)。
2. 主题值只维护在 [tokens.css](../docs/design/console/ui/tokens.css)。浅色放在根规则，深色只写覆盖值。图标路径来自 [icons.js](../docs/design/console/ui/icons.js)。开发启动和构建时 scripts/prepare.mjs 提取变量与路径，输出到本地 .generated/。修改来源后重新启动开发服务器。生成目录不提交，生产构建不读取 Skill 或设计档案。
3. 在应用根部使用 ConsoleTheme 统一驱动文档主题、Ant Design ConfigProvider 和挂载在 body 的浮层。页面从 [src/ui](src/ui/index.tsx) 引入 Button、Icon、Table、Dialog、Drawer、Trend。示例见 [src/samples.tsx](src/samples.tsx)。抽屉支持 detail、trace、performance 三种宽度。列表详情通过 returnFocus 传入触发按钮引用，确保展开期间按 Esc 也能恢复焦点。危险弹窗传入 danger，明确操作后果和确认按钮文案。
4. 交互缺失时先补公共组件和示例，再接业务。保留图表文本数据、键盘关闭和焦点返回。组件尺寸、表格列、数据点坐标与媒体查询按内容选择。颜色、间距、字号、圆角、阴影和动效使用语义变量。图标或品牌资源使用原始文件。
5. 静态原型继续直接引用共享 CSS 和原生浮层。新版页面不得新增历史散落的颜色和间距。改动设计时同步受影响的原型、设计说明和视觉基线。

## 检查范围

- npm run lint:design 检查 src 下的 CSS 颜色和间距字面量、未定义主题变量、JSX 内联样式及公共层之外直接导入 Ant Design。对历史原型的独立 CSS 只检查主题变量引用和重复定义。动态生成的样式、业务含义、文案和资源授权还需人工评审。
- npm run build 后可运行 npm test。组件示例以 Windows 的 Playwright Chromium 截图为通用基线。在 Linux，390px 明暗两套示例页和 1440px、390px 的深色「清空示例」弹窗单独使用 `tests/baselines/linux/` 下对应截图，避免系统文字栅格化差异；布局、截图范围和 0.30% 容差均不变。Ubuntu 24.04 CI 同样检查两种宽度下的全部示例截图。完整原型逐页检查两套主题、四个宽度下的横向溢出及移动端按钮尺寸，另测角色限制和逐轮性能入口。
- 在 Ubuntu 24.04 运行 `npm run test:users-visual`。它构建生产入口，用固定的演示数据打开 `/users`，比对 1440 × 920 和 390 × 844 下的明暗全页截图，包含共享导航、用户列表以及手机端首屏以下的内容。[设计稿与基线核对记录](../docs/design/console/REVIEW.md)记录了设计来源和当前接入范围。两套像素测试均使用锁定版本的 Playwright Chromium 和本地 Noto Sans SC。
- 检查失败时查看 test-results 内的实际图、差异图和追踪文件。Linux 示例、Windows 全量以及用户管理的 CI 差异分别保存在 console-linux-sample-diffs、console-design-diffs 和 console-users-visual-diffs。确认差异符合当前设计稿后，限定受影响的测试更新基线，审阅 Git 差异，再重新执行相应测试。

```sh
npm test -- --grep "视觉基线 · 390" --update-snapshots=changed
npm run test:users-visual -- --grep "mobile · dark" --update-snapshots=changed
npm run verify
```

GitHub Actions 在相关推送或拉取请求中运行组件验收和用户管理视觉回归。用户管理截图测试失败时，Console design 的 verify 作业也会失败。工作流中基线以只读方式校验。

## OpenAPI HTTP 接口契约同步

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

## 页面路由

生产 Console 页面使用 History 路由，支持直接访问 `/providers`、`/apps/{id}/keys` 等路径。已知旧 `/#...` 书签会自动转换；Nginx 现有 SPA fallback 不需要修改。外部代理须允许这些路径访问 Console Web。认证和 API 路径保持不变，离线设计原型仍可使用 Hash。

## 系统设置设计稿对齐

以 `docs/design/console/console.html#settings`、`#limits`、`#retention` 及对应 previews 为页面验收依据。生产路由分别为 `/settings`、`/settings/limits`、`/settings/retention`。站点与品牌采用双栏（窄屏纵向堆叠），准入与并发、日志保留为单栏，页签独立保存且继续使用数据库版本校验。禁止增加原型未定义的运行边界及部署卡片。未实现的品牌图标切换、审计日志清理明确为只读，不伪造可保存功能；会话保留策略沿用后台周期清理与 0 表示不限的真实语义。回归测试覆盖三个页签、独立保存、权限和 1440/390 明暗布局；现场验收状态见项目记录。

## 登录页双入口

依据[已审核原型](../docs/design/console/01-login.html)，在登录首页直接展示本地用户名和密码（仅限已初始化的本地超级管理员）；SSO 保留原 OIDC 授权码流程。未初始化本地账号或状态查询失败时保留 SSO 主操作。使用同源 `POST /auth/local/login`，不新增认证协议、数据库迁移、环境变量或模型镜像；失败清空密码并保留用户名，支持键盘和显示/隐藏密码。审批与禁用状态保持原行为。Playwright 覆盖双主题、1440/390/320 宽度、失败、限频和登录成功。实际 GitLab 联调和部署验收见项目记录。

## 模型目录 V2.1

管理员进入「推理管理 → 模型供应商」，选择已配置并启用的供应商。点击「批量添加」自动读取目录，可重新获取。服务端最多返回 500 个已自动识别的 LLM / ASR 模型，类别为只读标签；不支持的类型及缺少可信能力元数据的模型不展示。已登记的模型不可重复勾选。没有模型列表接口的连接保留手动添加。搜索、切换分类保留选择，「全选当前结果」只处理筛选范围内的可选项，单次最多添加 100 个。提交前可用「只看已选」核对。获取目录不代表推理验证成功。连接配置中 API Key 默认隐藏；显示仅针对输入的新值或脱敏摘要，清空输入不删除已存密钥，需点击「清除 API Key」并保存。

「移除」和「批量移除」仅删除本地模型登记，包括模型独立配置，保留供应商连接与上游模型。需要保留配置时请使用停用。批量移除的全选范围覆盖当前筛选结果的所有分页，更改筛选会退出移除模式。点击引用数查看关联应用，先在应用中更换模型。确认时服务端再次检查版本、引用和探测状态，任一项冲突则整批取消。刷新后重新选择。

更新时先部署控制台后端，再更新前端。原有同类型导入请求仍兼容，但服务端会再次获取目录验证每个 ID 与类别。已有模型登记不会自动修改类别。无需修改数据库结构或重启推理模型。
