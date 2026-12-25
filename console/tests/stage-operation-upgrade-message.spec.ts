import {expect,test} from '@playwright/test'
import {request} from '../src/client'

test('Node Agent 升级前置拒绝给出明确指引，通用 HTTP 错误不冒充该拒绝',async()=>{
  const fetchBefore=globalThis.fetch
  try{
    globalThis.fetch=async()=>new Response(JSON.stringify({detail:'control_upgrade_required'}),{status:409,headers:{'Content-Type':'application/json'}})
    await expect(request('/api/admin/inference/stage-operations','csrf',{},'POST')).rejects.toMatchObject({
      status:409,detail:'control_upgrade_required',message:'此 Node Agent 版本尚不支持该 Worker 或并行重启。请更新 Node Agent 后刷新监控再试。'
    })
    globalThis.fetch=async()=>new Response('{}',{status:409,headers:{'Content-Type':'application/json'}})
    await expect(request('/api/admin/inference/stage-operations','csrf',{},'POST')).rejects.toMatchObject({
      status:409,detail:undefined,message:'请求失败，请稍后重试。'
    })
  }finally{
    globalThis.fetch=fetchBefore
  }
})
