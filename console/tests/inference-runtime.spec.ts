import { expect,test } from '@playwright/test'

const admin={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null}
const inventory={sampled_at:new Date().toISOString(),services:[{id:'cascade-api',configured:true,gateway_supported:true,native_model:'Qwen/Qwen3-ASR-1.7B',health:'healthy',bound_apps:2,enabled_apps:2,active_sessions:2,avg_ttfa_ms:200,p95_ttfa_ms:290,ttfa_samples:2,failed_responses:1,measured_responses:4}]}
const replica={id:'012345abcdef',state:'running',health:'healthy',restarts:0,started_at:new Date().toISOString()}
const snapshot={version:1,profile:'cascade_judge_api',sampled_at:new Date().toISOString(),docker_status:'ok',gpu_status:'ok',
  stages:['head','asr','judge','llm-api','talker','code2wav'].map(service=>({service,replicas:service==='talker'?[]:[{...replica,state:service==='asr'?'exited':'running',health:service==='head'||service==='llm-api'?'healthy':null}]})),
  gpus:[{index:0,name:'NVIDIA L20',memory_total_mib:46068,memory_used_mib:25000,utilization_percent:72,temperature_c:51,power_w:103.5}]}

test('实际 Stage 和 GPU 快照、失效与移动端展示',async({page})=>{
  let status='ok'
  let finishRefresh!:()=>void
  const refreshGate=new Promise<void>(resolve=>{finishRefresh=resolve})
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',route=>route.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade-local','cascade-api','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',async route=>{
    const sampledStatus=status
    if(sampledStatus==='stale')await refreshGate
    return route.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[
      {id:'gpu-node-a',service:'cascade-api',profile:'cascade_judge_api',status:sampledStatus,snapshot:sampledStatus==='ok'?{...snapshot,sampled_at:new Date().toISOString()}:null}
    ]}})
  })
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.goto('/#services/cascade-api')
  await expect(page.getByRole('heading',{name:'实际运行监控'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'gpu-node-a'})).toBeVisible()
  const panel=page.locator('section.panel').filter({has:page.getByRole('heading',{name:'gpu-node-a',exact:true})})
  await expect(panel.locator('.wide').getByText('未发现容器',{exact:true})).toBeVisible()
  await expect(panel.locator('.wide').getByText('已退出',{exact:true})).toBeVisible()
  // Both the Stage table and GPU table use the same responsive layout classes.
  // Scope to the GPU row/card by its actual device identity, not DOM order.
  const gpuRow=panel.locator('.wide').getByRole('row').filter({has:page.getByRole('cell',{name:'GPU 0 · NVIDIA L20',exact:true})})
  await expect(gpuRow).toBeVisible()
  await expect(gpuRow.getByRole('cell',{name:'25,000 MiB / 46,068 MiB',exact:true})).toBeVisible()
  await expect(gpuRow.getByRole('cell',{name:'72 %',exact:true})).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  const gpuCard=panel.locator('.narrow article').filter({has:page.getByText('GPU 0 · NVIDIA L20',{exact:true})})
  await expect(gpuCard).toBeVisible()
  await expect(gpuCard).toContainText('25,000 MiB / 46,068 MiB')
  await expect(gpuCard).toContainText('72 %')
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  // The Ant Design loading icon may remain during its exit animation.
  // The accessible name must stay stable both during and after loading.
  const refresh=page.getByRole('button',{name:'刷新监控',exact:true})
  await expect(refresh).toBeEnabled()
  await expect(refresh).toHaveAttribute('aria-busy','false')
  status='stale'
  try{
    await refresh.click({timeout:5000})
    await expect(refresh).toHaveAttribute('aria-busy','true')
    await expect(refresh).toBeDisabled()
  }finally{
    finishRefresh()
  }
  await expect(refresh).toBeEnabled()
  await expect(panel.getByRole('alert')).toContainText('采集数据已过期')
  await expect(panel.getByText('NVIDIA L20',{exact:false})).toHaveCount(0)
})

test('未配置采集器不推断 Stage 或 GPU 状态',async({page})=>{
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',route=>route.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade-local','cascade-api','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',route=>route.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[]}}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.goto('/#services/cascade-api')
  await expect(page.getByText('尚未配置此推理服务的主机采集器',{exact:false})).toBeVisible()
  await expect(page.getByRole('heading',{name:'GPU 资源 · 主机级'})).toHaveCount(0)
})
