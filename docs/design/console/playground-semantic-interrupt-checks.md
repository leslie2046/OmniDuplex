# Playground 语义打断验收

- Playground 保留「立即打断」「语义打断」「播放期间聆听」三项。只影响选择了「语义打断」后的新语音连接，不改应用默认值、SDK 或 `listen_only` 的行为。音量仅在浏览器使用，不上传或保存在服务端；默认降至 30%，0% 只是临时无声。
- 首版支持全级联本地 ASR、`chat_yes_no` Response Judge 和正常语音输出。旧 Head 未确认、远程 ASR、实验流式 ASR、AURA、应用禁止覆盖或未启用音频输出均不会隐式切换到「播放期间聆听」。
- 把正在播放的回复说到一半，用户开口后确认原回复继续低音量播放。说完至 Judge 返回这段时间，不应乍然恢复原音。
- Judge 为 NO：原回复不断开、不会从头播，不开新回复、不取消同一轮已有的工具。Judge 为 YES：先取消原回复，再开始新回复；新回复音量正常。同一输入仅决策一次，不重新调用 ASR 或 Judge。未播的旧音频不能上报 ACK，已播 ACK 不变。
- 覆盖旧回复先自然结束、清空输入、主动打断、断线、迟到结果及网络抖动。No、异常或超时不会误停旧回复；若已经结束，也不会重播。调试语义依赖经过服务端的 VAD 和 Judge，耳机或回声强的设备上请验证实际误触率。
- Judge 沿用原有文本上下文策略，不把还没播放并提交的助手全文塞进提示词；对于仍在播、尚未提交的回复，Judge 可能读取更早一对有效历史。

离线核验：运行根目录 `PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_semantic_interrupt*.py'`；在 `console/backend` 运行 `python -m unittest tests.test_semantic_gateway tests.test_shared_cascade`；在 `console` 运行 `npm test -- tests/semantic-playground.spec.ts tests/browser-playback.spec.ts tests/playground.spec.ts`。合成音频和模拟 StagePort/网关测试不等同于实际 Native GPU、麦克风或供应商验收。
