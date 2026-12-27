import {expect,test} from '@playwright/test'

test.use({hasTouch:true})

test('离线主机仍可查看数据库历史，缺失区间与 N/A 不补零',async({page})=>{
  const admin={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null,auth_source:'oidc'}
  const inventory={sampled_at:new Date().toISOString(),services:[{id:'cascade',configured:true,gateway_supported:true,
    native_model:'Qwen/Qwen3-ASR-1.7B',health:'healthy',bound_apps:2,enabled_apps:2,active_sessions:2,
    avg_ttfa_ms:200,p95_ttfa_ms:290,ttfa_samples:2,failed_responses:1,measured_responses:4}]}
  const ref='a'.repeat(64),other='b'.repeat(64)
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false,time_zone:'UTC-08:00'}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[
    {id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',status:'unreachable',snapshot:null}]}}))
  await page.route('**/api/admin/inference/host-resources?*',r=>r.fulfill({json:{bindings:[{monitor_id:'gpu-node-a',host_ref:null,observed_at:null,current:false}],latest:null,start:new Date(Date.now()-3600000).toISOString(),end:new Date().toISOString(),step_minutes:1,points:[]}}))
  await page.route('**/api/admin/inference/host-network?*',r=>r.fulfill({json:{interfaces:[],selected_interface_ref:null,latest:null,truncated:false,start:new Date(Date.now()-3600000).toISOString(),end:new Date().toISOString(),step_minutes:1,points:[]}}))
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
  await page.goto('/services/cascade')
  await expect(page.getByText('采集器不可达',{exact:true}).first()).toBeVisible()
  expect(requests).toEqual([])
  await page.getByRole('button',{name:'查看 GPU 历史趋势',exact:true}).click()
  const panel=page.getByRole('region',{name:'GPU 历史趋势'})
  await expect(page).toHaveURL(/\/resources$/)
  await expect(page.getByText('历史样本仍可查看，不代表当前在线')).toBeVisible()
  await expect(page.getByText('采样 尚未登录',{exact:false})).toHaveCount(0)
  const memory=panel.getByLabel('显存占用图表',{exact:true})
  const util=panel.getByLabel('GPU 利用率图表',{exact:true})
  const card=panel.getByRole('region',{name:'显存占用',exact:true})
  const use=panel.getByRole('region',{name:'GPU 利用率',exact:true})
  await expect(memory).toBeVisible()
  const charts=panel.locator('.od-history-trend')
  await expect(charts).toHaveCount(4)
  await expect.poll(()=>charts.evaluateAll(nodes=>nodes.map(node=>node.getAttribute('data-variant')))).toEqual(['area', 'line', 'temperature', 'area'])
  await expect(util).toBeVisible()
  await expect(panel.getByText('该指标暂无有效历史采样',{exact:true})).toBeVisible()
  await expect(card.getByText('27.3 GiB',{exact:true})).toBeVisible()
  await expect(panel.getByText(/UTC−08:00/)).toBeVisible()
  await memory.press('End')
  await expect(card.locator('.od-history-tip')).toContainText('27.3 GiB')
  await expect(card.locator('.od-history-tip')).toContainText('UTC−08:00')
  await memory.press('ArrowLeft')
  await memory.press('ArrowLeft')
  await expect(card.locator('.od-history-tip')).toContainText('未采样')
  await expect(card.locator('.od-history-tip')).toContainText('—')
  await expect(use.locator('.od-history-tip')).toContainText('—')
  await memory.press('ArrowLeft')
  await memory.press('ArrowLeft')
  await expect(use.locator('.od-history-tip')).not.toContainText('未采样')
  await expect(use.locator('.od-history-tip')).toContainText('—')
  await memory.press('Escape')
  await expect(card.locator('.od-history-tip')).toHaveCount(0)
  const device=panel.getByRole('combobox',{name:'历史 GPU 设备'})
  await expect(panel.getByText('GPU 设备',{exact:true})).toHaveCount(0)
  await expect(device).toBeVisible()
  for(let theme=0;theme<2;theme++){
    const controls=panel.locator('.inferenceHistoryFilters')
    await expect(controls.locator(':scope > *')).toHaveCount(3)
    const ys=await controls.locator(':scope > *').evaluateAll(nodes=>nodes.map(node=>{
      const r=node.getBoundingClientRect();return r.top+r.height/2
    }))
    expect(Math.max(...ys)-Math.min(...ys)).toBeLessThanOrEqual(1)
    await page.getByRole('button',{name:'切换主题'}).click()
  }
  await device.press('ArrowDown')
  await expect(device).toHaveAttribute('aria-expanded','true')
  await page.getByRole('option',{name:'GPU 1 · NVIDIA L20',exact:true}).click()
  await expect(card.getByText('2.9 GiB',{exact:true})).toBeVisible()
  expect(requests.at(-1)).toEqual({hours:'6',device:other})
  await page.setViewportSize({width:390,height:844})
  await expect(memory).toBeVisible()
  await memory.tap()
  await expect(card.locator('.od-history-tip')).toContainText('已固定')
  await memory.tap()
  await expect(card.locator('.od-history-tip')).toHaveCount(0)
  await page.getByRole('button',{name:'切换主题'}).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark')
  await page.reload()
  await expect(page).toHaveURL(/\/resources$/)
  await expect(memory).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})
