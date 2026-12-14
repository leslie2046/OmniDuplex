import {expect,test} from '@playwright/test'

test('离线主机仍可查看数据库历史，缺失区间与 N/A 不补零',async({page})=>{
  const admin={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null,auth_source:'oidc'}
  const inventory={sampled_at:new Date().toISOString(),services:[{id:'cascade-api',configured:true,gateway_supported:true,
    native_model:'Qwen/Qwen3-ASR-1.7B',health:'healthy',bound_apps:2,enabled_apps:2,active_sessions:2,
    avg_ttfa_ms:200,p95_ttfa_ms:290,ttfa_samples:2,failed_responses:1,measured_responses:4}]}
  const ref='a'.repeat(64),other='b'.repeat(64)
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade-local','cascade-api','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[
    {id:'gpu-node-a',service:'cascade-api',profile:'cascade_judge_api',status:'unreachable',snapshot:null}]}}))
  const requests:{hours:string|null;device:string|null}[]=[]
  await page.route('**/api/admin/inference/gpu-history?*',r=>{
    const params=new URL(r.request().url()).searchParams,hours=params.get('hours'),device=params.get('device_ref')
    requests.push({hours,device})
    expect(params.get('monitor_id')).toBe('gpu-node-a')
    const end=Math.floor(Date.now()/60000)*60000,start=end-Number(hours)*3600000
    const points=[0,1,4,5].map((offset,i)=>({bucket:new Date(end-(6-offset)*60000).toISOString(),
      sampled_at:new Date(end-(6-offset)*60000+5000).toISOString(),index:device===other?1:0,
      memory_total_mib:46068,memory_used_mib:device===other?3000:25000+i*1000,
      utilization_percent:i===1?null:72,temperature_c:null,power_w:103.5}))
    return r.fulfill({json:{enabled:true,retention_days:7,start:new Date(start).toISOString(),end:new Date(end).toISOString(),
      step_minutes:1,devices:[{device_ref:ref,index:0,name:'NVIDIA L20'},{device_ref:other,index:1,name:'NVIDIA L20'}],
      selected_device_ref:device||ref,points}})
  })
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.goto('/#services/cascade-api')
  await expect(page.getByText('采集器不可达',{exact:true}).first()).toBeVisible()
  expect(requests).toEqual([])
  await page.getByRole('button',{name:'查看 GPU 历史趋势',exact:true}).click()
  const panel=page.getByRole('region',{name:'GPU 历史趋势'})
  const memory=panel.getByRole('img',{name:'显存占用历史趋势'})
  const util=panel.getByRole('img',{name:'GPU 利用率历史趋势'})
  await expect(memory).toBeVisible()
  await expect(memory.locator('path.gpuLine')).toHaveCount(2)
  await expect(memory.locator('[data-time-tick]')).toHaveCount(3)
  await expect(util.locator('path.gpuLine')).toHaveCount(1)
  await expect(util.locator('circle.gpuPoint')).toHaveCount(1)
  await expect(panel.getByText('该指标暂无有效历史采样',{exact:true})).toBeVisible()
  await expect(panel.getByText('最近有效采样：28,000 MiB',{exact:false})).toBeVisible()
  const device=panel.getByRole('combobox',{name:'历史 GPU 设备'})
  await device.press('ArrowDown')
  await expect(device).toHaveAttribute('aria-expanded','true')
  await page.getByRole('option',{name:'GPU 1 · NVIDIA L20',exact:true}).click()
  await expect(panel.getByText('最近有效采样：3,000 MiB',{exact:false})).toBeVisible()
  expect(requests.at(-1)).toEqual({hours:'6',device:other})
  await page.setViewportSize({width:390,height:844})
  await expect(memory).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})
