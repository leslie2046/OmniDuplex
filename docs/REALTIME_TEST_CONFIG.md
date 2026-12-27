# Realtime 自动测试：共享配置与单命令入口

两个独立测试程序共享仓库根目录的本地 `.env.test`，配置一次后无需重复传参。两者仅使用统一 Realtime od-v2 协议，自动拼接受限的协议和诊断参数，不新增部署环境变量；扩展验收套件仅新增下表中本地测试进程配置。必须同步升级服务端及测试脚本，旧协议不受支持。报告 v2 新增按方向/事件类型的 JSON 消息数和 UTF-8 字节（上行发送尝试，不含 WS/TLS），不记录原始内容。前者验证功能及协议，后者对比性能；通过一个不能代替另一个。

## 首次配置

Python 3.11+，安装 `python -m pip install 'websockets==16.0'`。在仓库根目录：

```sh
cp .env.test.example .env.test
chmod 600 .env.test
```

Windows 可手动复制文件，并在本地限制文件访问权限。请在本地编辑 `.env.test`：

| 配置 | 含义 |
| --- | --- |
| `OD_TEST_ENDPOINT` | 专用测试 Gateway 的完整 Realtime URL，如 `wss://test.example.invalid/v1/realtime`；替换为自己的已授权测试目标。 |
| `OD_PERF_LOCAL_KEY` / `OD_PERF_API_KEY` | 两个不同的测试应用 SDK API Key，分别绑定本地和 API 模型。默认双组性能测试需要两把；`OD_PERF_PROFILE=api` / `local` 只需所选 Key。 |
| `OD_ACCEPTANCE_VOICE_API_KEY` | 可选专用语音 App SDK Key（P04/V01/V03）；未配置沿用功能验收 Key。应用须开放语音输出/16k输入。 |
| `OD_ACCEPTANCE_STREAMING_API_KEY` / `OD_ACCEPTANCE_BATCH_API_KEY` | V02 必填、不同的已配置流式/非流式 ASR 专用应用 SDK Key；根据实际 partial 行为判断，不由 Key 推断模型身份。 |
| `OD_ACCEPTANCE_VOICE_WAV` / `OD_ACCEPTANCE_VOICE_EXPECTED_ASR` | V01/V02：操作者授权的非敏感、固定 16kHz 单声道 PCM16 WAV 0.3–10秒及标准识别文本，单句，裁掉多余静音；脚本加入3.5秒尾静音。缺少 fixture 或路由 Key 时实测预检阻塞，零网络请求。 |
| `OD_ACCEPTANCE_TOOL_API_KEY` | 可选 F01 专用客户端 Function Calling App SDK Key；无外部 MCP；未设置使用主功能 Key。 |
| `OD_REALTIME_TEST_API_KEY` | 功能验收使用的测试应用 Key；留空时使用 `OD_PERF_LOCAL_KEY`。只做功能验收时一把即可。 |
| `OD_PERF_PROFILE` | 性能测试范围：`both`（默认，两组分别测试）、`local` 或 `api`（只测试所选应用）。不改验收 runner；进程环境覆盖 `.env.test`。 |
| `OD_PERF_WAV` / `OD_PERF_SPEECH_END_SAMPLE` | 性能测试 WAV 路径、最后语音采样点的后一采样索引；按实际音频标注填写，不能猜测。16kHz mono PCM16。 |
| `OD_TEST_RUN` / `OD_TEST_CONFIRM_TARGET` | 默认均为 0，**不发出网络请求**。确认专用应用、目标和可能费用后，同时改为 1 才实际运行。 |
| `OD_TEST_MODE` | 功能验收报告的环境声明（staging 或 live）；仅声明，不会自动部署测试后端。 |
| `OD_TEST_REPORT_DIR` | 两个程序的报告父目录，默认 `test-results`。不把环境或凭据写入报告。 |

其余的功能套件、并发、轮数、超时等参数见模板注释。模板中的功能 smoke 仍预计 4 轮、8连接；`protocol` 0 次主动生成、11连接（含静音 50 帧）；`voice` 5轮4连接，`tools` 2轮1连接；默认并发2的 `full` 11轮19连接，需显式提高预算。`capacity` 专用单槽不能混入 full。
性能对照默认并发 1、2，各应用每连接 1 轮，合计 6 轮，不自动预热；可自行调节。沿用各个测试程序的边界预检及退出码。真实模型测试可能收费，客户端预算不是供应商账单上限。

## 执行

```sh
python scripts/realtime-acceptance.py
```

```sh
python scripts/realtime-performance.py
```

脚本从自身所在的仓库根目录查找 `.env.test`，相对 WAV 和报告路径也以仓库根目录为基准，不受当前工作目录影响。默认 dry-run 只输出计划；确保没有在未明确授权的实际目标上运行。确认计划后将两个运行开关置 1，再执行同样的命令。想再次只看计划，可在文件将 `OD_TEST_RUN=0`，也可以通过进程环境覆盖该值。

完整 `full` 在全局安全和预算满足后，会独立标记仅因缺样本、专用凭据或应用前置能力而阻塞的用例，并在确认会话已关闭时继续其他无依赖用例；整套依然 BLOCKED，不自动重试，也不会吞掉真实失败。默认 smoke 及其他专项保留 fail-fast。

每次实测生成独立输出目录，不覆盖旧报告：功能验收 `test-results/acceptance/run-*/report.json`；性能测试 `test-results/performance/run-*/` 包含 report.json、turns.csv、stages.csv、summary.csv。

## 安全与高级用法

- `.env.test` 是字面量配置，不是 shell 文件。支持空行、整行注释和可选成对引号；不支持内联注释、`export`、多行值、命令替换或变量展开。不要 `source`。重复/未知配置、不可读文件、非法值或缺失必要配置会返回阻塞，不发送实际请求。POSIX 下包含 Key 的文件必须没有 group/other 权限（例如 0600）。
- 已忽略 `.env.test`、`.env.test.*` 和默认报告目录；仅提交空 Key 的示例。不要把真实 Key、Provider 凭据或管理员令牌发到聊天、命令行、URL、报告或 git。仅向已授权的专用测试 Gateway 发送 SDK Key。
- 同名进程环境变量优先于文件，适合 CI secret 注入。若通过进程变量把文件配置的目标 URL 改到另一处，真实运行必须同时在进程环境提供运行开关、目标确认和本次用到的 Key，避免用文件中的旧 Key 和确认访问新目标。完全通过进程变量配置时同理。此规则不是自动的真实测试授权。
- **显式 CLI 模式保持兼容且独立**。提供任意命令行参数时沿用原来的独立 CLI，完全不读 `.env.test`。尤其 `--list`、`--dry-run` 不会借用文件中的运行开关或密钥。若需要在高级模式运行，显式传入目标及各自确认选项，并仅通过原来的测试 Key 进程环境变量读取凭据；不混用文件里的确认与命令行新目标。
- 仍仅允许 WSS（数字环回 WS 除外），禁代理/重定向，报告不记录原始报文和凭据。CI 只运行离线 fixture，无真实模型调用。

更细的可选用例、实际覆盖限制与退出码见 [Realtime 系统级验收](VALIDATION.md#realtime-系统级黑盒自动验收) 及 [性能对照](REALTIME_PERFORMANCE.md)。
