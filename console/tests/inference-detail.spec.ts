import {expect,test,type Page} from '@playwright/test'

const admin={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null,auth_source:'oidc'}
const service={id:'cascade',configured:true,gateway_supported:true,native_model:'Qwen/Qwen3-ASR-1.7B',health:'healthy',bound_apps:2,enabled_apps:1,active_sessions:0,avg_ttfa_ms:null,p95_ttfa_ms:null,ttfa_samples:0,failed_responses:0,measured_responses:0}
const stageIds=['head','asr','judge','llm','talker','code2wav']
const timestamp=()=>new Date().toISOString()
const policy={service:service.id,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}
function snapshot(partial=false){
  const sampled_at=timestamp(),now=Date.now()/1000
  return {version:1,profile:'cascade_judge_9b',sampled_at,docker_status:partial?'unavailable':'ok',gpu_status:'ok',
    stages:partial?[]:stageIds.map((name,i)=>({service:name,replicas:[{id:String(i).repeat(12),state:'running',health:i===0||i===3?'healthy':null,restarts:0,started_at:sampled_at}]})),
    native_readiness:partial?null:{version:1,sampled_at:now,warmup_pending:false,stages:stageIds.slice(1).map((_,i)=>({stage_id:i,mode:'coordinator',attached:1,routable:1}))},
    stage_memory:partial?null:{sampled_at:now,stages:[{service:'judge',gpu_index:0,known_memory_mib:9096,processes:1,unknown_processes:0}],unattributed:[{gpu_index:0,known_memory_mib:3848,processes:2,unknown_processes:0}]},
    gpus:[{index:0,name:'NVIDIA L20',memory_total_mib:46068,memory_used_mib:25103,utilization_percent:0,temperature_c:33,power_w:76.1}]}
}
async function mock(page:Page,role='admin'){
  let saved=0
  let currentPolicy=policy
  await page.route('**/api/me',r=>r.fulfill({json:{user:{...admin,role},csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:timestamp(),services:[service]}}))
  // Legacy Node Agent / unconfigured control does not expose capacity.
  await page.route('**/api/admin/inference/capacity/*',r=>r.fulfill({status:404,json:{detail:'capacity_unavailable'}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:timestamp(),monitors:[
    {id:'gpu-node-a',profile:'cascade_judge_9b',service:service.id,status:'ok',snapshot:snapshot()},
    {id:'gpu-node-b',profile:'cascade_judge_9b',service:service.id,status:'ok',snapshot:snapshot(true)}
  ]}}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:service.id,paused:false,version:0,state:'accepting',active_sessions:0,updated_at:null}]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/rolling-jobs/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/rolling-jobs',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/webhook-deliveries',r=>r.fulfill({json:{channels:[],deliveries:[]}}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[currentPolicy]}))
  await page.route('**/api/admin/inference/alert-policies/cascade',r=>{
    expect(r.request().method()).toBe('PATCH')
    expect(r.request().headers()['x-csrf-token']).toBe('test')
    expect(r.request().postDataJSON()).toMatchObject({version:0,gpu_percent:96})
    saved++
    currentPolicy={...policy,version:1,gpu_percent:96}
    return r.fulfill({json:currentPolicy})
  })
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{engine:{status:'running',last_success:timestamp(),observations:15,checked_at:timestamp(),stale_after_seconds:180},active:[{service:service.id,subject:service.id,rule:'upstream_unreachable',severity:'critical',last_evaluation:timestamp()}],events:[]}}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:timestamp(),step_minutes:60,buckets:[]}}))
  await page.route('**/api/admin/inference/host-resources?*',r=>r.fulfill({json:{bindings:[],latest:null,start:new Date(Date.now()-3600000).toISOString(),end:timestamp(),step_minutes:1,points:[]}}))
  await page.route('**/api/admin/inference/host-network?*',r=>r.fulfill({json:{interfaces:[],selected_interface_ref:null,latest:null,truncated:false,start:new Date(Date.now()-3600000).toISOString(),end:new Date().toISOString(),step_minutes:1,points:[]}}))
  await page.route('**/api/admin/inference/gpu-history?*',r=>r.fulfill({json:{enabled:true,retention_days:7,start:new Date(Date.now()-3600000).toISOString(),end:timestamp(),step_minutes:1,devices:[],selected_device_ref:null,points:[]}}))
  return ()=>saved
}

test('审核稿五个独立页签、实例观测、详情抽屉和告警编辑',async({page},testInfo)=>{
  const saved=await mock(page)
  await page.goto('/services/cascade')
  const nav=page.getByRole('navigation',{name:'服务详情'})
  const metrics=page.getByRole('region',{name:'服务核心指标'})
  const stage=page.getByRole('region',{name:'流水线与 Stage'})
  const gpu=page.getByRole('region',{name:'GPU 资源'})
  await expect(metrics).toContainText('6 / 6')
  await expect(metrics).toContainText('5 / 5')
  await expect(metrics).not.toContainText(/含 Head|Native Stage 与 API Worker/)
  await expect(metrics).toContainText('服务级 · 当前')
  await expect(stage).toContainText('8.88 GiB')
  await expect(stage.getByRole('columnheader',{name:'并发上限'})).toBeVisible()
  await expect(stage.getByRole('row').filter({hasText:'Head'}).getByRole('cell').nth(5)).toHaveText('—')
  await expect(stage.getByRole('row').filter({hasText:'Response Judge'}).getByText('健康',{exact:true})).toBeVisible()
  await expect(stage.getByText('Native 就绪',{exact:true})).toHaveCount(0)
  await expect(gpu).toContainText('24.51 GiB')
  await expect(gpu).toContainText('54.5%')
  await expect(page.getByText('1 条活动告警待确认')).toBeVisible()
  await expect(page.getByRole('region',{name:'告警规则配置'})).toHaveCount(0)
  await expect(page.getByRole('region',{name:'历史响应性能'})).toHaveCount(0)
  const detail=stage.getByRole('row').filter({hasText:'Response Judge'}).getByRole('button',{name:/详\s*情/})
  await detail.click()
  await expect(page.getByRole('dialog',{name:'Response Judge · Stage 详情'})).toContainText('重启次数')
  await page.keyboard.press('Escape')
  await expect(detail).toBeFocused()
  await testInfo.attach('overview-light',{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
  await page.getByRole('button',{name:'切换主题'}).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark')
  await testInfo.attach('overview-dark',{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
  await page.setViewportSize({width:390,height:844})
  await expect(stage.locator('.inferenceStageNarrow')).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  await testInfo.attach('overview-mobile-dark',{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
  await page.getByRole('button',{name:'切换主题'}).click()
  await testInfo.attach('overview-mobile-light',{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
  await page.getByRole('combobox',{name:'选择监控实例'}).press('ArrowDown')
  await expect(page.getByRole('combobox',{name:'选择监控实例'})).toHaveAttribute('aria-expanded','true')
  await page.getByRole('option',{name:'gpu-node-b',exact:true}).click()
  await expect(stage.getByRole('alert')).toContainText('Docker 状态采集不可用')
  await expect(gpu).toContainText('24.51 GiB')
  await expect(metrics).not.toContainText('6 / 6')
  await nav.getByRole('link',{name:'性能',exact:true}).click()
  await expect(page).toHaveURL(/\/performance$/)
  await expect(page.getByRole('region',{name:'历史响应性能'})).toBeVisible()
  await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toHaveCount(0)
  await expect(page.getByRole('combobox',{name:'选择监控实例'})).toHaveCount(0)
  await expect(page.getByRole('region',{name:'流水线与 Stage'})).toHaveCount(0)
  await nav.getByRole('link',{name:'资源',exact:true}).click()
  await expect(page).toHaveURL(/\/resources$/)
  await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toBeVisible()
  await expect(page.getByRole('region',{name:'历史响应性能'})).toHaveCount(0)
  await expect(page.getByRole('combobox',{name:'选择宿主机'})).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL(/\/performance$/)
  await page.goForward()
  await expect(page).toHaveURL(/\/resources$/)
  await nav.getByRole('link',{name:/告警/}).click()
  const detection=page.getByRole('region',{name:'当前异常检测'})
  await expect(detection).toContainText('即时预览')
  await expect(detection).not.toContainText('基于页面当前快照')
  const history=page.getByRole('region',{name:'告警记录'})
  await expect(history.getByRole('heading',{name:'历史告警'})).toBeVisible()
  await expect(history.getByRole('heading',{name:'当前告警'})).toBeVisible()
  await expect(history.getByRole('heading',{name:'告警记录',exact:true})).toHaveCount(0)
  await expect(history).not.toContainText(/后台告警引擎正常|缺失观测不会自动恢复/)
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{engine:{status:'stale',last_success:timestamp()},active:[],events:[]}}))
  await history.getByRole('button',{name:'刷新告警'}).click()
  await expect(history.getByText('后台告警引擎心跳过期')).toBeVisible()
  await page.getByRole('link',{name:'告警规则',exact:true}).click()
  const rules=page.getByRole('region',{name:'告警规则配置'})
  await expect(rules).toBeVisible()
  await rules.getByRole('button',{name:'编辑全级联'}).click()
  await page.getByRole('dialog').getByRole('spinbutton',{name:'GPU 显存水位（%）'}).fill('96')
  await page.getByRole('dialog').getByRole('button',{name:'保存规则'}).click()
  await expect(rules.getByText('96%')).toBeVisible()
  expect(saved()).toBe(1)
  await page.goBack()
  await nav.getByRole('link',{name:'运维',exact:true}).click()
  const serviceMaintenance=page.getByRole('region',{name:'服务维护'})
  await expect(serviceMaintenance).toBeVisible()
  await expect(serviceMaintenance).toContainText('网关排空不代表直连客户端或 Native 请求已结束')
  await expect(serviceMaintenance).not.toContainText('维护影响整个推理服务模式')
  await serviceMaintenance.getByRole('button',{name:'进入维护'}).click()
  const confirm=page.getByRole('dialog',{name:'确认进入维护'})
  await expect(confirm).toContainText('暂停整个服务的新 SDK 和 Playground 连接')
  await confirm.getByRole('button',{name:/取\s*消/}).click()
  await expect(confirm).not.toBeVisible()
  await expect(page.getByText('此实例未配置 Stage Control 运维入口。')).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  await page.goBack()
  await expect(page).toHaveURL(/\/alerts$/)
})

test('旧式地址允许新资源页深链接，刷新仍停留在资源页',async({page})=>{
  await mock(page)
  await page.goto('/#services/cascade/resources')
  await expect(page).toHaveURL(/\/services\/cascade\/resources$/)
  const gpu=page.getByRole('region',{name:'GPU 历史趋势'})
  await expect(gpu.getByText(/暂无历史采样/)).toBeVisible()
  await expect(gpu.getByText(/数据保留 .* 天，缺测处留空/)).toBeVisible()
  await expect(gpu.getByText(/PostgreSQL/)).toHaveCount(0)
  await expect(gpu.getByRole('button',{name:'图表操作说明'})).toHaveCount(0)
  await expect(gpu.getByRole('combobox',{name:'历史时间范围'})).toBeVisible()
  await expect(gpu.getByRole('combobox',{name:'历史 GPU 设备'})).toHaveCount(0)
  await expect(gpu.getByRole('button',{name:'刷新历史指标'})).toBeEnabled()
  const ys=await gpu.locator('.inferenceHistoryFilters > *').evaluateAll(nodes=>nodes.map(node=>{
    const r=node.getBoundingClientRect();return r.top+r.height/2
  }))
  expect(ys).toHaveLength(2)
  expect(Math.abs(ys[0]-ys[1])).toBeLessThanOrEqual(1)
  await expect(page.getByRole('region',{name:'历史响应性能'})).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toBeVisible()
})

test('普通用户不能通过新版深链接查看推理管理',async({page})=>{
  await mock(page,'user')
  await page.goto('/services/cascade/operations')
  await expect(page.getByText('无权查看推理服务')).toBeVisible()
  await expect(page.getByRole('region',{name:'服务维护'})).toHaveCount(0)
  await page.goto('/services/cascade/resources')
  await expect(page.getByText('无权查看推理服务')).toBeVisible()
  await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toHaveCount(0)
  await page.goto('/alerts/history')
  await expect(page.getByText('需要管理员权限')).toBeVisible()
})


for(const [width,theme] of [[1440,'light'],[390,'dark']] as const){
  test('推理列表数字和应用卡片同样式，详情只缩短正常健康文案 · '+width+' '+theme,async({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    await mock(page)
    await page.route('**/api/me/apps',r=>r.fulfill({json:[{id:'app_demo',name:'演示助手',owner_id:1,creator:'demo',
      enabled:true,model:'cascade',version:1,active_keys:4,mcp_tool_count:4,today_p50_ttfa_ms:840}]}))
    let health='healthy'
    await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:timestamp(),services:[{
      ...service,health,avg_ttfa_ms:2480,p95_ttfa_ms:4095,measured_responses:3,failed_responses:0
    }]}}))
    const typography=(el:Element)=>[getComputedStyle(el).fontFamily,getComputedStyle(el).fontSize,getComputedStyle(el).fontWeight]
    await page.goto('/apps')
    const sample=page.locator('.appFacts>div').filter({hasText:'P50 首音'}).locator('.od-card-metric-value')
    await expect(sample).toHaveText('840 ms')
    await expect(page.getByText(/同一登录域内已启用用户共享应用/)).toHaveCount(0)
    const expected=await sample.evaluate(typography)
    await page.goto('/services')
    const facts=page.locator('.serviceFacts')
    const figures=facts.locator('.od-card-metric-value')
    await expect(figures).toHaveCount(6)
    await expect(page.getByText(/同一推理模式可配置多个实例/)).toHaveCount(0)
    for(const n of await figures.all())expect(await n.evaluate(typography)).toEqual(expected)
    await expect(facts.getByText('2480 ms',{exact:true})).toBeVisible()
    await expect(facts.getByText('0.0%',{exact:true})).toBeVisible()
    const units=facts.locator('.serviceMetricUnit')
    await expect(units).toHaveText(['ms','ms','%'])
    for(const unit of await units.all()){
      await expect(unit).toHaveCSS('font-weight','400')
      expect(await unit.evaluate(el=>parseFloat(getComputedStyle(el).fontSize)
        <parseFloat(getComputedStyle(el.previousElementSibling!).fontSize))).toBe(true)
    }
    for(const [value,label] of [['healthy','健康'],['unknown','健康状态未知'],['unreachable','健康探测失败']] as const){
      health=value
      await page.goto('/services/cascade/alerts')
      await expect(page.locator('.inferenceDetailHeading .state')).toHaveText(label)
    }
  })
}

test('并发上限只读实际值与运维保存后重启生效',async({page})=>{
  await mock(page)
  let post:unknown, revision=0, startup=4
  const rows=()=>stageIds.map(service=>({service,startup:service==='head'?startup:1,effective:service==='head'?4:1,loaded_revision:0,maximum:1024,editable:true}))
  await page.route('**/api/admin/inference/capacity/gpu-node-a',route=>{
    if(route.request().method()==='POST'){
      expect(route.request().headers()['x-csrf-token']).toBe('test')
      post=route.request().postDataJSON();expect(post).toEqual({service:'head',value:7,revision:0});startup=7;revision++
    }
    return route.fulfill({json:{project:'node-a',profile:'cascade_judge_9b',revision,rows:rows()}})
  })
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route('**/api/admin/inference/stage-operations/page?*',r=>r.fulfill({json:{items:[],total:0,page:1,page_size:10}}))
  await page.route('**/api/admin/inference/stage-operations/active?*',r=>r.fulfill({json:{items:[],blocked:false}}))
  await page.goto('/services/cascade')
  const stage=page.getByRole('region',{name:'流水线与 Stage'})
  await expect(stage.getByRole('columnheader',{name:'并发上限'})).toBeVisible()
  await expect(stage.getByRole('row').filter({hasText:'Head'})).toContainText('4 会话')
  await page.getByRole('navigation',{name:'服务详情'}).getByRole('link',{name:'运维'}).click()
  await page.getByRole('button',{name:'设置 Head',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'设置 · Head'})
  await expect(dialog).toContainText('保存后重启生效')
  await expect(dialog.getByRole('button',{name:'Close',exact:true})).toBeVisible()
  await expect(dialog.getByRole('button',{name:'取消',exact:true})).not.toBeVisible()
  await expect(dialog).not.toContainText('仓库默认')
  await dialog.getByRole('spinbutton').fill('7')
  await dialog.getByRole('button',{name:/^保\s*存$/}).click()
  await expect(dialog).not.toBeVisible()
  expect(post).toEqual({service:'head',value:7,revision:0})
  await page.getByRole('button',{name:'设置 Head',exact:true}).click()
  await expect(dialog.getByRole('spinbutton')).toHaveValue('7')
  await expect(dialog).toContainText('4 会话')
  await dialog.getByRole('spinbutton').focus()
  await page.keyboard.press('Escape')
  await expect(dialog).not.toBeVisible()
  await page.getByRole('navigation',{name:'服务详情'}).getByRole('link',{name:'运行概览'}).click()
  await expect(stage.getByRole('row').filter({hasText:'Head'})).toContainText('4 会话')
})

test('容量写入拒绝与超时未确认提示，刷新后只显示实际启动配置',async({page})=>{
  await mock(page)
  let startup=4,revision=0,posts=0
  const rows=()=>stageIds.map(service=>({service,startup:service==='head'?startup:1,effective:service==='head'?4:1,loaded_revision:0,maximum:1024,editable:true}))
  await page.route('**/api/admin/inference/capacity/gpu-node-a',route=>{
    if(route.request().method()==='POST'){
      posts++
      expect(route.request().postDataJSON()).toEqual({service:'head',value:8,revision:0})
      if(posts===1)return route.fulfill({status:503,json:{detail:'capacity_storage_unavailable'}})
      // The Agent persisted the desired value, but Console never received confirmation.
      startup=8;revision=1
      return route.fulfill({status:502,json:{detail:'capacity_save_unconfirmed'}})
    }
    return route.fulfill({json:{project:'node-a',profile:'cascade_judge_9b',revision,rows:rows()}})
  })
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route('**/api/admin/inference/stage-operations/page?*',r=>r.fulfill({json:{items:[],total:0,page:1,page_size:10}}))
  await page.route('**/api/admin/inference/stage-operations/active?*',r=>r.fulfill({json:{items:[],blocked:false}}))
  await page.goto('/services/cascade/operations')
  const dialog=page.getByRole('dialog',{name:'设置 · Head'})
  const open=()=>page.getByRole('button',{name:'设置 Head',exact:true}).click()
  const close=async()=>{await dialog.getByRole('button',{name:'Close',exact:true}).click();await expect(dialog).not.toBeVisible()}
  const save=async()=>{await dialog.getByRole('spinbutton').fill('8');await dialog.getByRole('button',{name:/保\s*存$/}).click()}
  await open();await save()
  await expect(dialog).toContainText('并发配置目录无法写入')
  await expect(dialog.getByRole('button',{name:/保\s*存$/})).toBeDisabled()
  expect(posts).toBe(1)
  await close();await open()
  await expect(dialog.getByRole('spinbutton')).toHaveValue('4')
  await save()
  await expect(dialog).toContainText('未收到推理实例的保存确认')
  await expect(dialog.getByRole('button',{name:/保\s*存$/})).toBeDisabled()
  expect(posts).toBe(2)
  await close();await open()
  await expect(dialog.getByRole('spinbutton')).toHaveValue('8')
  await expect(dialog).toContainText('4 会话')
})
