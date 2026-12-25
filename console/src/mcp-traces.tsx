import {useState} from 'react'
import {ToolIODetail} from './stage-io'
import {CorrelationId} from './correlation-id-view'
import {Icon} from './ui'
import {formatTime} from './client'
import type {Schema} from './api-contract'

const labels:Record<string,string>={
  pending:'未记录结束',completed:'成功',cancelled:'已取消',invalid_tool_call:'调用格式无效',
  invalid_tool_arguments:'工具参数无效',tool_not_authorized:'工具未授权',tool_invalid_result:'结果无效',
  tool_result_too_large:'结果超限',tool_error:'工具返回错误',tool_execution_failed:'执行失败'
}
const ms=(n:number|null)=>n==null?'—':n+' ms'

export default function McpTraces({calls,sessionId,canRead,showBody=false}:{calls:Schema['McpCallTrace'][];sessionId?:string;canRead?:boolean;showBody?:boolean}){
  if(!calls.length)return null
  return <div className="sessionCalls">{calls.map(row=><McpRow key={row.id} row={row} calls={calls} sessionId={sessionId} canRead={canRead} showBody={showBody}/>)}</div>
}
function McpRow({row,calls,sessionId,canRead,showBody}:{row:Schema["McpCallTrace"];calls:Schema["McpCallTrace"][];sessionId?:string;canRead?:boolean;showBody:boolean}){
 const [open,setOpen]=useState(false)
 return <details className="sessionTool" onToggle={e=>setOpen(e.currentTarget.open)}>
      <summary><Icon name="Wrench" size={16}/><code>{row.tool_name}</code>
        <span className={row.status==='completed'?'active':'pending'}>
          <Icon name={row.status==='completed'?'Check':'Clock3'} size={16}/>{labels[row.status]||'未知'}</span>
        <small>{ms(row.total_ms)}</small><Icon name="ChevronDown" size={16}/></summary>
      <dl><dt>MCP 服务</dt><dd>{row.server_id}</dd>
        <dt>开始时间</dt><dd>{formatTime(row.started_at)}</dd>
        <dt>排队</dt><dd>{ms(row.queue_ms)}</dd><dt>执行</dt><dd>{ms(row.execution_ms)}</dd>
        <dt>总耗时</dt><dd>{ms(row.total_ms)}</dd>
        <dt>请求 ID</dt><dd><CorrelationId kind="req" value={row.id} peers={calls.map(c=>c.id)} copyLabel="复制请求 ID" clickToCopy={showBody}/></dd>
        <dt>关联响应</dt><dd>{row.response_ref?<CorrelationId kind="res" value={row.response_ref} peers={calls.map(c=>c.response_ref)} copyLabel="复制关联响应 ID" clickToCopy={showBody}/>:'未关联'}</dd>
      </dl>
      {showBody&&open&&<ToolIODetail sessionId={sessionId} requestRef={row.id} canRead={!!canRead} status={row.status}/>}
    </details>
}
