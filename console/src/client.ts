import { QueryClient } from '@tanstack/react-query'
import type { Schema } from './api-contract'
import { defaultConsoleZone, zonedStamp } from './console-time'

export type Account = Schema['Profile']
export type Session = Schema['Me']
export type Action = Schema['Change']['action']
export type Users = Schema['UserList']
export type Event = Schema['Event']

// A missing login name is not a personal name or an internal ID.
export const accountLabel=(user:Pick<Account,'username'>)=>user.username||'未同步'
export const auditActorLabel=(id:number|null,username?:string|null)=>id==null?'系统':username||'未同步 (#'+id+')'

export const queries = new QueryClient({defaultOptions:{queries:{retry:false}}})

export class ApiError extends Error {
  constructor(message:string, readonly status:number, readonly detail?:string){super(message)}
}

export async function request<T>(url: string, csrf?: string, change?: object, method?: 'POST'|'DELETE'|'PATCH', signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, {
    signal,
    method: method ?? (change ? 'PATCH' : csrf ? 'POST' : 'GET'),
    credentials: 'same-origin',
    cache: 'no-store',
    headers: csrf ? {'X-CSRF-Token':csrf, 'Content-Type':'application/json'} : {},
    body: change && JSON.stringify(change)
  })
  if (response.status === 401 && url !== '/api/me') {
    queries.clear()
    window.location.replace('/?auth=expired')
    throw Error('会话已过期')
  }
  if (!response.ok) {
    const data = await response.json().catch(()=>({}))
    if (response.status === 403 && url !== '/api/me') void queries.invalidateQueries({queryKey:['me']})
    const messages: Record<string,string> = {
      invalid_webhook_configuration:'Webhook 地址、签名或渠道参数无效，请检查配置。',
      channel_name_conflict:'渠道名称已存在，请使用其他名称。',
      channel_limit:'通知渠道最多8个。',
      webhook_credential_unavailable:'签名或目标凭据不可用，请检查服务端密钥。',
      webhook_test_rate_limited:'已有测试任务或刚刚发起过测试，请稍后重试。',
      invalid_console_time_zone:'该时区已不可用，请刷新后重新选择。',
      service_maintenance:'推理服务正在维护，请稍后连接。',
      recovery_cooldown:'任务最后状态变化不足25分钟，暂不能人工解除。',
      operation_stale:'任务状态已变化，请刷新后重新核查。',
      capacity_storage_unavailable:'推理实例的并发配置目录无法写入。请检查 Node Agent 挂载与属主，并刷新确认启动配置后重新打开设置。',
      capacity_save_unconfirmed:'未收到推理实例的保存确认。请刷新检查启动配置并重新打开设置，不要重复提交或立即重启。',
      capacity_unavailable:'无法读取推理实例并发配置，请检查 Node Agent 状态。',
      capacity_project_mismatch:'监控与运维端点未指向同一推理项目，请检查配置。',
      stale_capacity_revision:'并发配置已变更，请关闭弹窗并重新打开。',
      capacity_readback_unavailable:'当前无法验证该 Stage 的生效值，请刷新后重试。',
      maintenance_in_progress:'推理实例正在进行维护，请等待当前操作结束。',
      maintenance_lock_unavailable:'无法获取推理实例维护锁，请检查 Node Agent 配置。',
      operation_not_recoverable:'当前任务状态不允许人工解除。',
      rolling_in_progress:'已有自动滚动任务，请先停止后续任务并确认状态。',
      rolling_maintenance_conflict:'有未结束的维护、重启或探测，请先处理。',
      rolling_all_healthy_required:'启动滚动任务前，路由池所有实例均须健康且允许接入。',
      rolling_not_configured:'此服务没有配置支持自动滚动重启的路由池。',
      release_identity_changed:'批准的发布版本已变更，请刷新后重新确认。',
      release_not_prepared:'至少一台宿主机未启用发布、未预拉取批准的镜像或运行基线不可用。',
      invalid_release:'发布参数与所选任务类型不一致。',
      release_precondition_failed:'发布前置条件未满足，实例保持维护状态。',
      rolling_peer_required:'滚动重启需要同服务至少一个未暂停的健康实例；否则请明确进入整服务维护。',
      rolling_health_required:'重启后的最新健康状态尚未通过，请等待路由健康恢复。',
      rolling_probe_required:'恢复路由池实例前，请完成重启后的文本与音频实际生成探测。',
      probe_unconfigured:'此实例未配置支持实际生成探测的专属端点。',
      probe_in_progress:'正在执行 Native 探测，请等待结果或检查异常状态。',
      probe_cooldown:'探测间隔不足30秒，请稍后刷新。',
      instance_route_unconfigured:'实例未绑定专属网关端点，请检查服务器配置。',
      no_healthy_instance:'暂时没有健康的推理实例，请稍后重试。',
      maintenance_required:'请先进入服务维护。',
      maintenance_draining:'仍有有效网关会话，请等待排空。',
      maintenance_stale:'维护状态已变更，请关闭弹窗并刷新。',
      maintenance_operation_unresolved:'仍有未解决的 Stage 运维任务，暂不能恢复接入或再次重启。',
      maintenance_readiness_unverified:'重启后目标尚无新的、有效的运行及就绪观测，请刷新监控并完成核查后再恢复接入。',
      maintenance_operation_target_changed:'维护期间实例或目标身份已变更，请先核查当前部署及运维记录。',
      operation_in_progress:'目标已有未结束的运维任务，请刷新任务状态。',
      stale_target:'目标运行状态或容器代际已变化，请刷新监控后重新确认。',
      control_not_configured:'此实例未配置目标 Stage 的远程运维。',
      control_upgrade_required:'此 Node Agent 版本尚不支持该 Worker 或并行重启。请更新 Node Agent 后刷新监控再试。',
      invalid_generation:'目标容器代际无效，请刷新监控后重新确认。',
      provider_duplicate:'供应商名称、模型别名或模型标识重复。',
      provider_stale:'配置已变更，请刷新后重试。',
      provider_unconfigured:'请先配置并启用供应商。',
      provider_connection_mismatch:'连接引用与服务端地址不匹配。',
      provider_discovery_failed:'无法读取供应商模型目录，请检查服务端连接。',
      provider_model_category_mismatch:'模型已不可用或类别已变化，请重新获取模型列表。',
      unsupported_tts_model:'此供应商尚未登记该 TTS 模型的协议。',
      api_tts_model_unavailable:'此应用的 TTS 模型或音色暂不可用。',
      duplicate_voice_id:'该模型中已经存在相同的音色 ID。',
      voice_in_use:'请先更换模型或应用正在使用的音色。',
      unknown_voice:'音色已变更，请刷新目录后重试。',
      provider_model_category_conflict:'已有登记与上游模型类别冲突，请先解除引用并移除旧登记。',
      provider_discovery_unsupported:'此连接不支持自动获取目录，请手动添加模型。',
      provider_model_limit:'每个供应商最多登记 500 个模型。',
      mcp_conflict:'服务名称或服务标识重复。',mcp_invalid_label:'服务标识格式不正确。',mcp_duplicate_label:'该服务标识已被使用。',
      mcp_stale:'授权或服务已变更，请刷新后重试。',
      mcp_connection_missing:'服务端连接未配置或服务已停用。',
      mcp_discovery_failed:'MCP 工具发现失败，请检查服务端配置。',
      mcp_invalid_tools:'工具已变更或不可用，请刷新后重试。',
      mcp_unsupported:'该推理模式暂不支持 MCP。',
      duplicate_app:'应用名称已被占用，请换一个名称。',
      unsupported_session_defaults:'该模式不支持当前会话参数。',
      retention_confirmation_required:'开启或缩短日志保留期限需要确认删除风险。',
      settings_stale:'系统设置已被其他管理员修改，请刷新后重试。',
      app_stale:'应用已变更，请关闭并刷新后重试。',
      app_disabled:'应用已停用，请先启用。',
      api_asr_model_unavailable:'API ASR 模型未启用、配置失效或当前 Head 不支持，请在模型配置中重新选择。',
      provider_model_keys_must_be_cleared:'存在独立模型凭据，不能直接改变供应商地址。请先由管理员安全迁移凭据。',
      provider_model_in_use:'该模型仍被应用引用，不能移除。',
      api_model_unavailable:'托管 LLM 绑定已停用或无可用实例，请检查模型配置。',
      aura_unavailable:'AURA 2 上游尚未配置，请联系管理员。',
      e2e_unavailable:'端到端网关上游尚未配置，请联系管理员。',
      key_inactive:'密钥已失效，请刷新列表。',
      invalid_expiry:'到期时间必须晚于当前时间。',
      protected_super_admin:'本地超级管理员只能由部署者管理。',
      last_admin:'至少保留一位已启用的管理员。',
      stale:'此用户已被其他管理员修改。请关闭窗口并刷新列表后重试。',
      invalid_transition:'账号状态已变更，请刷新列表。',
      csrf:'会话已更新，请刷新后重试。',
      admin_required:'当前账号没有管理权限。'
    }
    throw new ApiError(messages[data.detail] || '请求失败，请稍后重试。',response.status,typeof data.detail==='string'?data.detail:undefined)
  }
  return response.status === 204 ? undefined as T : response.json()
}

export async function loadSession(): Promise<Session|null> {
  const response=await fetch('/api/me',{cache:'no-store'})
  if (response.status===401) return null
  if (!response.ok) throw Error('暂时无法获取账号状态，请确认控制台服务可用。')
  return response.json()
}

export const statusNames = {active:'已启用',pending:'待审批',disabled:'已禁用'}
export const roleNames = {user:'普通用户',admin:'管理员'}
export const actionNames: Record<Action,string> = {
  approve:'批准', disable:'禁用', restore:'恢复', promote:'设为管理员', demote:'设为普通用户'
}
export const currentConsoleZone=()=>queries.getQueryData<Session|null>(['me'])?.time_zone??defaultConsoleZone
export const formatTime = (v:string|null)=>v ? zonedStamp(v,currentConsoleZone()) : '尚未登录'
