# 推理验收与会话行为

### 会话设置

Native Cascade 设置页支持原生 Semantic VAD 灵敏度及语音打断策略，设置在重新连接后生效。构建时对固定上游版本应用最小 listen_only 兼容补丁（turn_detection.py、session/runner.py、session/emitter.py），支持 semantic_vad + interrupt_response=false + overlap_policy=listen_only。原生 Smart Turn 继续自动提交；播放期间的语音保留，待当前播报完成和最终 playback.ack 后处理。WebUI 按已播完音频包对应的服务端累计时长确认 ACK；延迟提交前保留上一轮 assistant 历史位置，避免 ACK 被判定过期；生成结束不等于播放结束。手动取消仍可用。该实现不是未经修改的官方 Runtime，尚待真实 GPU 回归。更新此功能必须重建后端镜像。WebUI 不再展示业务上下文与初始历史 JSON 输入框；保留底层协议能力。Streaming ASR 仍待原生增量音频模型接口，不将提交后转写标记为已实现。

### 原生流式 ASR 独立验证（实验性）

新增 [Qwen3ASRRealtimeGeneration 验证与实验性集成](../REALTIME_ASR.md)。正式 unified/stages Compose 强制 OMNI_STREAMING_ASR=0，避免旧 .env.pipeline 或 shell 中的 1 意外启动实验路径。此前实验集成访问 Headless OmniStageModelConfig.hf_config 导致 Head 初始化失败；该集成冻结，独立 ASR 测试脚本保留。

### 自动化验收

本地前端和 Python 语法检查：

```sh
sh scripts/_test-native.sh --frontend-only
```

使用已构建镜像执行后端单元测试（无 GPU）：

```sh
OMNI_TEST_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native sh scripts/_test-native.sh
```

真实 GPU 服务启动后，用独立 Realtime 客户端验证文本轮次和会话更新（需安装 Python websockets）：

```sh
python3 scripts/native-smoke.py
# 测试音频、首包延迟及提交前 ASR 转写
python3 scripts/native-smoke.py --wav sample-16k.wav --require-streaming-asr
```

第二条严格流式 ASR 验收目前预期尚不能通过；不得用提交后的转写替代。当前上游固定版本的 Cascade 是 turn-commit-only，Qwen3-ASR 尚未接入该 Runtime 的实时增量音频/转写通道。需要上游原生支持或明确设计新的模型适配，不能伪造 partial 事件。

### 验证标准

- 单卡 L20 上 native4 的 Qwen3.5-9B BF16 搭配 1.7B Judge 曾报告成功启动，Code2Wav 显存预算为 3%。升级到 Qwen3.5-4B Judge 后需重新实测。
- 启动和导入检查不能代替真实语音、协议及模型兼容性测试。
- 记录 TTFT、TTFA、ASR partial/final 延迟、打断至停止播放延迟、工具成功率、音频连续性，区分收到首音频包与实际首播。
- 实现后将对应部分移入已有功能；实测通过后再标记验收完成。
