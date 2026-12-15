import {expect,test} from '@playwright/test'

test('服务历史性能独立查询、缺失延迟不补零与时间切换',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{user:{id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null},csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),services:[{id:'cascade-api',configured:true,gateway_supported:true,native_model:'demo',health:'healthy',bound_apps:1,enabled_apps:1}]}}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade-local','cascade-api','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[]}}))
  const requests:string[]=[]
  await page.route('**/api/admin/inference/performance-history?*',r=>{
    const params=new URL(r.request().url()).searchParams
    expect(params.get('service')).toBe('cascade-api')
    const hours=params.get('hours')!
    requests.push(hours)
    const end=Date.now(),step=hours==='1'?5:60,start=end-Number(hours)*3600000
    const buckets=Array.from({length:Number(hours)*60/step},(_,i)=>({start:new Date(start+i*step*60000).toISOString(),
      ttft_avg_ms:i===0||i===2?200:null,ttft_p95_ms:i===0||i===2?290:null,ttft_samples:i===0||i===2?2:0,
      ttfa_avg_ms:null,ttfa_p95_ms:null,ttfa_samples:0,failed:i===0?1:0,measured:i===0?4:i===2?2:0}))
    return r.fulfill({json:{start:new Date(start).toISOString(),end:new Date(end).toISOString(),step_minutes:step,buckets}})
  })
  await page.goto('/services/cascade-api/performance')
  const panel=page.getByRole('region',{name:'历史响应性能'})
  const ttft=panel.getByRole('img',{name:'TTFT趋势'})
  await expect(ttft).toBeVisible()
  await expect(ttft.locator('circle')).toHaveCount(4)
  await expect(ttft.locator('path.gpuLine')).toHaveCount(0)
  await expect(panel.getByRole('img',{name:'TTFA趋势'})).toHaveCount(0)
  await expect(panel.getByText('TTFT 有效样本 4 · TTFA 有效样本 0 · 失败 1 / 6')).toBeVisible()
  const range=panel.getByRole('combobox',{name:'性能时间范围'})
  await range.press('ArrowDown')
  await page.getByRole('option',{name:'最近 1 小时',exact:true}).click()
  await expect.poll(()=>requests.at(-1)).toBe('1')
  await expect(ttft).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  await expect(panel.getByRole('combobox',{name:'性能时间范围'})).toBeVisible()
  await expect(panel.getByRole('button',{name:'刷新性能'})).toBeVisible()
})
