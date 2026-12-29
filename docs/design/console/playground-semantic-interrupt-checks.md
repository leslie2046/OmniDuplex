# Playground 语义打断验收

- Playground 保留「立即打断」「语义打断」「播放期间聆听」三项。「立即打断」仍映射 `barge_in_on_speech`，对正在生成或仍有待播放音频的旧回复，在 Head 连续有效发声达到 320 ms 时中止，不计前置音频和静音，不等待 Judge；「语义打断」是受支持新建语音 Cascade 应用的默认策略，也可由应用明确保存或 Playground 临时选择，在新的语音连接应用；`listen_only` 的行为不变。音量仅在浏览器使用，不上传或保存在服务端；默认降至 30%，0% 只是临时无声。
- 全级联支持本地 ASR 和标准 API ASR（受管路由），均需 `chat_yes_no` Response Judge 和语音输出。API ASR 只有已鉴权的语音 Playground 才能申请使用；Native 同时确认实际 ASR 路由和语义打断能力后才转发音频。旧 Head 能力不匹配时明确拒绝，实验流式 ASR、AURA、应用禁止覆盖或未启用语音输出也不自动启用，更不会隐式切换到「播放期间聆听」。
- 把正在播放的回复说到一半，用户开口后确认原回复继续低音量播放。说完至 Judge 返回这段时间，不应乍然恢复原音。
- 完整文字及非流式 ASR 最终转写使用最终 Response Judge（RJ）：NO 不主动取消旧回复或生成新回复，YES 取消旧回复并回答。流式 ASR 的增量可先由 Interruption Judge（IJ）提前停止旧回复，但最终 RJ 仍独立决定是否回复；提前停止后 RJ NO 不恢复已经取消的旧回复。未播的旧音频不能上报 ACK，已播 ACK 不变。普通文字不经过 ASR/VAD/IJ。详见 [文字打断时序](../../REALTIME_WIRE.md#文字打断)。
- 覆盖旧回复先自然结束、清空输入、主动打断、断线、迟到结果及网络抖动。判定 NO、异常或超时本身不主动取消旧回复；若旧回复已结束或被之前的 IJ 取消，也不会重播。调试语义依赖经过服务端的 VAD 和 Judge，耳机或回声强的设备上请验证实际误触率。
- Judge 沿用原有文本上下文策略，不把还没播放并提交的助手全文塞进提示词；对于仍在播、尚未提交的回复，Judge 可能读取更早一对有效历史。

离线核验：运行根目录 `PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_semantic_interrupt*.py'`；在 `console/backend` 运行 `python -m unittest tests.test_semantic_gateway tests.test_shared_cascade`；在 `console` 运行 `npm test -- tests/semantic-playground.spec.ts tests/browser-playback.spec.ts tests/playground.spec.ts`。合成音频和模拟 StagePort/网关测试不等同于实际 Native GPU、麦克风或供应商验收。
