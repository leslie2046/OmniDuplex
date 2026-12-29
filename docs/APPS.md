# 应用与会话工具

第 05 页[我的应用](design/console/05-apps.html)为交互设计稿。所有修改只在预览页内存中保存。

## 应用配置

一个用户可创建多个应用，一个应用绑定一种[推理模式](INFERENCE_SERVICES.md)，可创建多把独立轮换和吊销的密钥。应用隐藏上游地址和凭证。同一身份域已启用用户均可编辑应用基本信息、模型、默认值和工具授权；启停、删除及密钥管理仅应用所有者。

- 全级联（`cascade`）允许应用分别选择本地 ASR / LLM / TTS 或管理员开放的对应供应商模型；默认使用服务端本地配置，具体选项取决于部署能力。AURA 2 和端到端使用部署固定模型。MiniCPM-o 端到端只开放实际支持的系统提示词及是否允许覆盖，不支持独立 ASR、LLM、TTS、级联 IJ/RJ、文字输入、文字播报、参考音频上传或工具；模型默认音色。
- SDK 通过应用密钥连接统一端口，浏览器通过登录后签发的应用短期票据连接。网关从凭证解析应用，拒绝跨应用指定服务或凭证。密钥继承应用授权，无需逐把配置工具。
- 建连时固定应用配置版本、推理模式及模型。客户端可覆盖允许的会话参数，缺省取应用默认值，再回退到 Runtime 默认。保存模式、模型和默认参数递增应用配置版本，旧连接在网关复核时失效；新连接读取已保存的配置。撤销工具权限立即阻止后续调用。停用应用或吊销密钥断开相应连接。

## 两种执行位置

| | 云端 MCP | 客户端 Function |
| --- | --- | --- |
| 配置 | 管理员在 Console 注册、启用 MCP 服务并开放工具。同一身份域已启用用户仅勾选具体工具，默认空集 | 应用密钥客户端仅可通过首次 `session.update` 的 `session.tools` [声明 Function](../console/src/realtime-api.md#function) |
| 生命周期 | 应用持久化工具授权，新增在新会话生效 | 只属于当前连接，断线后重新注册，不写入 App 工具清单 |
| 执行 | 平台按已授权的服务端路由执行，逐次检查授权 | 客户端本地处理，使用同一 `call_id` 回传 `function_call_output` |
| 示例 | `orders__lookup` 查询订单 | `open_ticket` 打开当前设备的工单页面 |

客户端示例仅注册本地函数。云端工具由平台补入，客户端无需提交 MCP 地址和凭证。

```json
{
  "type": "session.update",
  "session": {
    "tools": [
      {
        "type": "function",
        "name": "open_ticket",
        "description": "打开工单页面",
        "parameters": {"type": "object", "properties": {}, "required": []}
      }
    ]
  }
}
```

### 路由和验收

1. 验证当前部署和模型是否支持工具。未验证的端到端模式不开放工具。全级联使用 API LLM 时也须验收真实工具续接。
2. 合并两类声明，保持来源到执行方的映射。沿用原生 `服务标签__工具名` 命名。重名、非法 Schema、超过部署上限或客户端自行提交 MCP 接入信息时，明确拒绝注册，禁止静默覆盖。
3. 每次调用按会话内的工具路由和 `call_id` 确认归属。云端调用不交给客户端执行，不接受客户端代交云端结果。客户端返回时检查连接、调用 ID 和未完成状态，防止重复回传。混合调用完成后按协议协商的续接方式仅续答一次。
4. 同一应用同时连接两个客户端，验证共享 MCP 授权、各自独立的 Function 列表和重连清理。另测超时、打断、撤权和同名冲突。日志按应用、会话、工具来源和结果关联，避免记录敏感参数。

Console Gateway 按应用授权管理云端 MCP，并保留客户端 Function 路径；独立 [WebUI](../webui/app.js) 的 Native 直连测试不等同于 Console 应用授权。

## 应用会话默认值

迁移 0008 为 apps 增加 JSONB 配置字段，已有应用使用空配置，升级前备份 PostgreSQL。同域应用使用 `GET /api/me/apps/{app_id}/defaults` 与 `PATCH /api/me/apps/{app_id}/defaults`，后者接收 `{"version":1,"defaults":{"allow_override":true,"temperature":0.3}}`，完整替换配置（空对象重置）；版本冲突拒绝保存。审计只记应用 ID 和状态，不记提示词内容。UI 按原型呈现系统提示词、采样、音色、打断策略、是否允许客户端覆盖、参数优先级，并增加高级采样、合成语言/提示词、历史轮数、工具轮数及结果等待时间。可选模型参数关闭覆盖开关表示不设应用值；显式 false 与未设置不同，0 仅在相应模型 Schema 允许时有效。界面合并绑定、默认参数和工具授权使用 `PATCH /api/me/apps/{app_id}/configuration`。详见 [配置与模型规则](CONSOLE.md#应用详情与-provider-参数定义v6)。

全级联与 AURA 使用相同配置表单，供应商 LLM 的可用参数按模型能力显示；AURA 原生字段 max_response_output_tokens、aura_history_turns、aura_max_tool_rounds 在网关做模型相关映射，兼容原有 max_tokens 和 cascade_* 公共别名（同时提供冲突别名则拒绝）。AURA 两个固定惩罚参数不允许在应用默认值中配置，切换至 AURA 时清除不兼容的两项。未接入网关的模式保留兼容配置但不允许编辑或应用。

网关在认证时固定应用版本及默认值，在首次 session.update 注入缺省字段；allow_override=false 时仅锁定已设置字段，对后续热更新同样生效，未设置字段仍由客户端与 Runtime 决定。打断策略与已有 VAD interrupt_response 同步，文本模式 turn_detection=null 保持原样。Playground 读取配置供预览，空提示词继承服务端，不会将 UI 占位值覆盖应用默认值。原有固定连接地址、凭据与工具白名单限制不变；MCP 网关的独立自动续轮上限仍为 4，模型工具轮数配置不会放宽该限制。

应用版本失效机制与客户端允许覆盖的会话热更新是两回事；模型、供应商及设备的实际支持以 [项目验收记录](https://github.com/users/leslie2046/projects/1) 为准。

## 全级联应用使用托管 LLM

客户端仅使用应用 API Key，可省略连接及 session.update 的 model。Gateway 解析应用绑定的 Pipeline、LLM 和默认会话参数。多个应用可共享一个 API LLM Stage；启用绑定了批准连接的 LLM 即可供应用选择。部署和版本撤销详见 [API LLM](API_LLM.md)。
