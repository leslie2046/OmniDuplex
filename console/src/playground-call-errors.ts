const reasons=new Map<string,string>([
  ['audio_idle_timeout','长时间没有发送语音或文字，通话已因空闲结束。请点「开始通话」重连。'],
  ['idle_timeout','连接空闲超时，通话已结束。请点「开始通话」重连。'],
  ['capacity_exhausted','平台通话并发已满，请稍后点「开始通话」重试。'],
  ['service_maintenance','推理服务正在维护，请等维护结束后重试。'],
  ['no_healthy_instance','暂无可用的推理实例，请稍后重试；持续出现时请联系管理员。'],
  ['revoked','应用或账号的通话权限已变更，请确认权限后重新开始通话。'],
  ['lease_expired','通话连接许可已失效，请点「开始通话」重新连接。'],
  ['authorization_error','暂时无法校验通话权限，请稍后重试；持续出现时请联系管理员。'],
  ['asr_route_unconfirmed','推理服务未确认语音识别（ASR）路由，请检查应用的 ASR 配置后重连。'],
  ['llm_route_unconfirmed','推理服务未确认语言模型（LLM）路由，请检查应用的 LLM 配置后重连。'],
  ['unsupported_local_tts_instructions','当前本地 0.6B TTS 不支持语音风格指令，请清除已有风格覆盖或选择 1.7B 后重连。'],
  ['tts_route_unconfirmed','推理服务未确认语音合成（TTS）路由，请检查应用的 TTS 配置后重连。'],
  ['unsupported_turn_detection','推理服务拒绝了轮次检测参数，请确认推理服务支持该配置后重连。'],
  ['playground_turn_unconfirmed','推理服务未确认临时轮次参数，请恢复应用配置或更新推理服务后重连。'],
  ['playground_turn_unavailable','当前应用或路由不允许临时轮次调整，请恢复应用配置后重连。'],
  ['semantic_interrupt_unavailable','推理服务未确认语义打断能力，请检查推理服务或改选其他打断策略后重连。'],
  ['invalid_frame','网关拒绝了当前会话请求，请刷新页面后重新开始通话。'],
  ['upstream_error','推理服务连接异常，请重试；持续出现时请联系管理员。'],
  ['upstream_closed','推理服务关闭了连接，未提供具体原因。请点「开始通话」重连。'],
])

export function knownCallFailure(reason:unknown){
  return typeof reason==='string'?reasons.get(reason):undefined
}

export function callDisconnected(reason:unknown,offline:boolean,connected:boolean){
  return knownCallFailure(reason)??(offline
    ?'浏览器已离线，通话已断开。请恢复网络后点「开始通话」重连。'
    :connected?'连接已断开，未收到明确原因。请点「开始通话」重连；持续出现时请联系管理员。'
    :'实时连接未建立，未收到明确原因。请检查网络后点「开始通话」重试。')
}

const turnFailures=new Map<string,string>([
  ['api_asr_turn_failed','这一轮语音识别失败，通话保持连接。'],
  ['api_llm_turn_failed','这一轮语言模型请求失败，通话保持连接。'],
  ['api_tts_turn_failed','这一轮语音合成失败，通话保持连接。'],
  ['native_tts_input_stream_closed','这一轮本地语音合成提前结束，通话保持连接。'],
  ['request_context_budget_exceeded','这一轮内容超出模型上下文限制，请缩短后再试。'],
])

export function knownTurnFailure(reason:unknown){
  return typeof reason==='string'?turnFailures.get(reason):undefined
}
