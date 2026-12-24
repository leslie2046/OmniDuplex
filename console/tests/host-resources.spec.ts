import {expect,test} from '@playwright/test'

test('宿主机去重、当前及缺测、历史和窄屏',async({page})=>{
  const ts=()=>new Date().toISOString(),hostA='a'.repeat(64),hostB='b'.repeat(64)
  const user={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null,auth_source:'oidc'}
  await page.route('**/api/me',r=>r.fulfill({json:{user,csrf:'test',auto_approve:false,time_zone:'UTC+08:00'}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:ts(),services:[{id:'cascade',configured:true,gateway_supported:true,native_model:'cascade',health:'healthy',bound_apps:1,enabled_apps:1,active_sessions:0,avg_ttfa_ms:null,p95_ttfa_ms:null,ttfa_samples:0,failed_responses:0,measured_responses:0}]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:ts(),monitors:['node-a','node-a2','node-b'].map(id=>({id,service:'cascade',profile:'cascade_judge_9b',status:'unreachable',snapshot:null}))}}))
  const sample={version:1,host_ref:hostA,sampled_at:ts(),cpu_percent:24,cpu_threads:32,cpu_cores:16,memory_total_bytes:64*1024**3,memory_used_bytes:16*1024**3,storage_total_bytes:800*1024**3,storage_used_bytes:100*1024**3}
  await page.route('**/api/admin/inference/host-resources?*',r=>{
    const name=new URL(r.request().url()).searchParams.get('monitor_id')
    return r.fulfill({json:{bindings:[
      {monitor_id:'node-a',host_ref:hostA,observed_at:ts(),current:true},
      {monitor_id:'node-a2',host_ref:hostA,observed_at:ts(),current:true},
      {monitor_id:'node-b',host_ref:hostB,observed_at:ts(),current:false}],
      latest:name==='node-b'?null:sample,points:[{...sample,host_ref:name==='node-b'?hostB:hostA}],start:new Date(Date.now()-3600000).toISOString(),end:ts(),step_minutes:1}})
  })
  await page.route('**/api/admin/inference/gpu-history?*',r=>r.fulfill({json:{enabled:true,retention_days:7,start:new Date(Date.now()-3600000).toISOString(),end:ts(),step_minutes:1,devices:[],selected_device_ref:null,points:[]}}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.goto('/services/cascade/resources')
  const panel=page.getByRole('region',{name:'宿主机资源',exact:true})
  await expect(panel).toContainText('24%')
  await expect(panel).toContainText('16 GiB')
  await expect(panel).toContainText('100 GiB')
  await expect(page.getByRole('region',{name:'流水线与 Stage'})).toHaveCount(0)
  const select=page.getByRole('combobox',{name:'选择宿主机'})
  await select.press('ArrowDown')
  await expect(page.getByRole('option',{name:'node-a / node-a2',exact:true})).toBeVisible()
  await expect(page.getByRole('option',{name:'node-b',exact:true})).toBeVisible()
  await page.getByRole('option',{name:'node-b',exact:true}).click()
  await expect(panel).toContainText('—')
  await expect(page.getByText('采样缺失或过期',{exact:true})).toBeVisible()
  for(const width of [1440,390,320]){
    await page.setViewportSize({width,height:844})
    for(let i=0;i<2;i++){
      await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
      await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toBeVisible()
      await page.getByRole('button',{name:'切换主题'}).click()
    }
  }
})
