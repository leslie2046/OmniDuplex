import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Notice, Pagination, Spin } from './ui'
import { formatTime, request } from './client'

import type { ApiResponse } from './api-contract'

type Page=ApiResponse<'/api/me/sessions/{session_id}/mcp-calls'>
const labels:Record<string,string>={
  pending:'未记录结束',completed:'调用成功',cancelled:'已取消',invalid_tool_call:'调用格式无效',
  invalid_tool_arguments:'工具参数无效',tool_not_authorized:'工具未授权',tool_invalid_result:'结果无效',
  tool_result_too_large:'结果超限',tool_error:'工具返回错误',tool_execution_failed:'执行失败'
}
const ms=(n:number|null)=>n==null?'—':n+' ms'

export default function McpTraces({sessionId,responseRef}:{sessionId:string;responseRef?:string}){
  const [page,setPage]=useState(1)
  const query=useQuery({queryKey:['session-mcp-calls',sessionId,responseRef,page],queryFn:()=>request<Page>('/api/me/sessions/'+encodeURIComponent(sessionId)+'/mcp-calls?page='+page+(responseRef?'&response_ref='+encodeURIComponent(responseRef):'')),refetchInterval:15000})
  return <section className="perfSection" aria-label={responseRef?"响应关联 MCP 调用":"平台 MCP 调用记录"}><div className="title"><h3>{responseRef?"响应关联 MCP 调用":"平台 MCP 调用记录"}</h3><Button type="link" onClick={()=>query.refetch()}>刷新调用</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取 MCP 调用记录"/>:query.data&&<>
      {!query.data.items.length?<Empty description={query.data.trace_enabled?'暂无平台 MCP 调用记录':'此连接未启用平台 MCP 调用采集'}/>:query.data.items.map(row=>
        <details className="perfResponse" key={row.id}><summary><span>{row.tool_name} · {labels[row.status]||'未知状态'}</span><small>{formatTime(row.started_at)} · 总耗时 {ms(row.total_ms)}</small></summary>
          <dl><dt>请求 ID</dt><dd><code>{row.id}</code></dd><dt>关联响应</dt><dd>{row.response_ref?<code title={row.response_ref}>{row.response_ref.slice(0,12)}…</code>:'未关联'}</dd>
            <dt>开始时间</dt><dd>{formatTime(row.started_at)}</dd><dt>结束时间</dt><dd>{row.ended_at?formatTime(row.ended_at):'未记录'}</dd>
            <dt>排队耗时</dt><dd>{ms(row.queue_ms)}</dd><dt>执行耗时</dt><dd>{ms(row.execution_ms)}</dd><dt>总耗时</dt><dd>{ms(row.total_ms)}</dd></dl>
        </details>)}
      <div className="title"><small>共 {query.data.total} 条</small><Pagination simple current={page} total={query.data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
      <Notice>仅记录平台网关实际发起的 MCP 调用，未记录结束不代表仍在执行。调用成功不代表结果已被模型接受；取消不保证撤销已发出的远端操作。不保存工具参数、结果、对话正文或凭据。</Notice>
    </>}
  </section>
}
