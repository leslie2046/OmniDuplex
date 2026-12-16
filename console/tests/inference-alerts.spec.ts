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
  let policies=['cascade-local','cascade-api','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:policies}))
  await page.route('**/api/admin/inference/alert-policies/*',async r=>{
    expect(r.request().method()).toBe('PATCH')
    expect(r.request().headers()['x-csrf-token']).toBe('test')
    const body=r.request().postDataJSON()
    expect(body.version).toBe(0)
    expect(body.gpu_percent).toBe(99)
    const updated={...body,service:'cascade-api',version:1}
    policies=policies.map(p=>p.service===updated.service?updated:p)
    return r.fulfill({json:updated})
  })
  let engineStatus='running'
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{engine:{status:engineStatus,last_success:stamp,observations:5,checked_at:stamp,stale_after_seconds:180},active:[],events:[]}}))
  let channel={name:'ops',format:'wecom',version:0,enabled:true,services:[] as string[],critical_only:true}
  await page.route('**/api/admin/inference/webhook-channels/ops',r=>{expect(r.request().method()).toBe('PATCH');expect(r.request().headers()['x-csrf-token']).toBe('test');expect(r.request().postDataJSON()).toEqual({version:0,enabled:false,services:[],critical_only:true});channel={...channel,enabled:false,version:1};return r.fulfill({json:channel})})
  await page.route('**/api/admin/inference/webhook-deliveries',r=>r.fulfill({json:{channels:[channel],deliveries:[{id:1,event_id:2,channel:'ops',status:'sent',attempts:1,created_at:stamp,next_attempt:stamp,finished_at:stamp,error_code:null}]}}))
  await page.goto('/settings/alerts')
  const webhook=page.getByRole('region',{name:'Webhook 通知'})
  await expect(webhook.getByText('ops · 企业微信')).toBeVisible()
  await expect(webhook.getByRole('checkbox',{name:'仅严重告警'})).toBeChecked()
  await webhook.getByRole('checkbox',{name:'启用渠道'}).uncheck()
  await webhook.getByRole('button',{name:'保存渠道'}).click()
  await expect(webhook.getByText('已停用',{exact:true})).toBeVisible()
  await expect(webhook.getByText('已送达')).toHaveCount(0)
  await page.goto('/services')
  const panel=page.getByRole('region',{name:'当前异常检测'})
  await expect(panel.getByText('5 条异常',{exact:true})).toBeVisible()
  await expect(panel.getByText('node-a · talker 无可路由副本',{exact:true})).toBeVisible()
  await expect(panel.getByText('node-a · GPU 0 显存水位 96.0%（阈值 95%）',{exact:true})).toBeVisible()
  await expect(panel.getByText('近 24 小时 TTFA P95 2500 ms（阈值 2,000 ms）',{exact:true})).toHaveCount(1)
  await expect(panel.getByText('近 24 小时响应失败率 10.0%（阈值 5%）',{exact:true})).toBeVisible()
  await expect(panel.getByText('node-b · 采集数据不可用或过期',{exact:true})).toBeVisible()
  await page.goto('/settings/alerts')
  const editor=page.getByRole('region',{name:'告警规则配置'})
  await editor.getByRole('combobox',{name:'规则推理服务'}).press('ArrowDown')
  await page.getByRole('option',{name:/API/}).first().click()
  await editor.getByRole('spinbutton',{name:'GPU 显存水位（%）'}).fill('99')
  await editor.getByRole('button',{name:'保存规则'}).click()
  await expect(editor.getByText('规则已保存')).toBeVisible()
  await page.goto('/services')
  await expect(panel.getByText('4 条异常',{exact:true})).toBeVisible()
  await expect(panel.getByText(/显存水位 96/)).toHaveCount(0)
  await page.goto('/alerts')
  const history=page.locator('.alertCenter')
  await expect(history.getByText('正常',{exact:true})).toBeVisible()
  engineStatus='stale'
  await history.getByRole('button',{name:'刷新告警'}).click()
  await expect(history.getByText('后台告警引擎心跳过期')).toBeVisible()
  await page.getByRole('link',{name:'通知记录',exact:true}).click()
  await expect(page.getByRole('region',{name:'通知记录'}).getByText('已送达',{exact:true}).first()).toBeVisible()
  await page.getByRole('region',{name:'通知记录'}).getByRole('button',{name:/^详\s*情$/}).first().click()
  await expect(page.getByRole('dialog',{name:'通知详情'})).toContainText('事件')
  await page.keyboard.press('Escape')
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})


test('当前和历史告警可点击查看详情，缺失触发点不猜测',async({page})=>{
  const timestamp=(min:number)=>new Date(Date.now()+min*60000).toISOString()
  const base={service:'cascade-api',subject:'node:GPU 0',rule:'gpu_memory_high',severity:'warning'}
  const event=(id:number,alert_key:string,transition:string,min:number)=>({...base,id,alert_key,transition,created_at:timestamp(min)})
  await page.route('**/api/me',r=>r.fulfill({json:{user:{id:1,role:'admin',name:'管理员',status:'active'},csrf:'test'}}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{
    engine:{status:'running',last_success:timestamp(0),observations:3,checked_at:timestamp(0),stale_after_seconds:180},
    active:[{...base,alert_key:'one',last_evaluation:timestamp(0)}],
    events:[event(4,'one','firing',-1),event(3,'three','resolved',-2),event(2,'two','resolved',-3),event(1,'two','firing',-5)]
  }}))
  await page.goto('/alerts')
  const active=page.getByRole('region',{name:'当前告警'})
  const activeRow=active.getByRole('row').filter({hasText:'GPU 显存水位过高'})
  await activeRow.click()
  const drawer=page.getByRole('dialog',{name:'告警详情'})
  await expect(drawer).toContainText('未恢复')
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveCount(0)
  await expect(activeRow.getByRole('button',{name:/详\s*情/})).toBeFocused()
  await page.getByRole('link',{name:'历史告警',exact:true}).click()
  const history=page.getByRole('region',{name:'历史告警'})
  await expect(history.getByRole('row').filter({hasText:'2 分 0 秒'})).toHaveCount(1)
  await history.getByRole('row').filter({hasText:'2 分 0 秒'}).click()
  await expect(drawer).toContainText('触发 · #1')
  await expect(drawer).toContainText('恢复 · #2')
  await page.keyboard.press('Escape')
  await page.setViewportSize({width:390,height:844})
  const narrow=history.locator('.alertRecordNarrow')
  await narrow.getByRole('button',{name:/详\s*情/}).first().click()
  await expect(drawer).toContainText('触发事件不在返回的历史窗口内')
  await page.keyboard.press('Escape')
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
})
