import {expect,test} from '@playwright/test'

test('当前异常检测区分严重、低样本和陈旧观测',async({page})=>{
  const now=Date.now()
  const stamp=new Date(now).toISOString()
  const service=(id:string,samples:number)=>({id,configured:true,gateway_supported:true,native_model:'demo',health:'healthy',bound_apps:1,enabled_apps:1,ttfa_samples:samples,p95_ttfa_ms:2500,failed_responses:2,measured_responses:samples})
  const replica={id:'012345abcdef',state:'running',health:null,restarts:0,started_at:stamp}
  const snapshot={version:1,profile:'cascade_judge_api',sampled_at:stamp,docker_status:'ok',gpu_status:'ok',
    stages:['head','asr','judge','llm-api','talker','code2wav'].map((service,i)=>({service,replicas:[{...replica,id:String(i).repeat(12)}]})),
    gpus:[{index:0,name:'L20',memory_total_mib:100,memory_used_mib:96,utilization_percent:null,temperature_c:null,power_w:null}],
    native_readiness:{version:1,sampled_at:now/1000,warmup_pending:false,stages:[0,1,2,3,4].map(stage_id=>({stage_id,mode:stage_id===2?'local':'coordinator',attached:1,routable:stage_id===3?0:1}))}}
  await page.route('**/api/me',r=>r.fulfill({json:{user:{id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null},csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:stamp,services:[service('cascade-api',20),service('aura',2)]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:stamp,monitors:[
    {id:'node-a',service:'cascade-api',profile:'cascade_judge_api',status:'ok',snapshot},
    {id:'node-b',service:'aura',profile:'aura',status:'stale',snapshot:null}]}}))
  await page.goto('/#services')
  const panel=page.getByRole('region',{name:'当前异常检测'})
  await expect(panel.getByText('5 条异常',{exact:true})).toBeVisible()
  await expect(panel.getByText('node-a · talker 无可路由副本',{exact:true})).toBeVisible()
  await expect(panel.getByText('node-a · GPU 0 显存水位 96.0%（阈值 95%）',{exact:true})).toBeVisible()
  await expect(panel.getByText('近 24 小时 TTFA P95 2500 ms（阈值 2,000 ms）',{exact:true})).toHaveCount(1)
  await expect(panel.getByText('近 24 小时响应失败率 10.0%（阈值 5%）',{exact:true})).toBeVisible()
  await expect(panel.getByText('node-b · 采集数据不可用或过期',{exact:true})).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})
