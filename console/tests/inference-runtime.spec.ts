import { expect,test } from '@playwright/test'

const admin={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null}
const inventory={sampled_at:new Date().toISOString(),services:[{id:'cascade',configured:true,gateway_supported:true,native_model:'Qwen/Qwen3-ASR-1.7B',health:'healthy',bound_apps:2,enabled_apps:2,active_sessions:2,avg_ttfa_ms:200,p95_ttfa_ms:290,ttfa_samples:2,failed_responses:1,measured_responses:4}]}
const replica={id:'012345abcdef',state:'running',health:'healthy',restarts:0,started_at:new Date().toISOString()}
const snapshot={version:1,profile:'cascade_judge_9b',sampled_at:new Date().toISOString(),docker_status:'ok',gpu_status:'ok',
  stages:['head','asr','judge','llm','talker','code2wav'].map(service=>({service,replicas:service==='talker'?[]:[{...replica,state:service==='asr'?'exited':'running',health:service==='head'||service==='llm'?'healthy':null}]})),
  gpus:[{index:0,name:'NVIDIA L20',memory_total_mib:46068,memory_used_mib:25000,utilization_percent:72,temperature_c:51,power_w:103.5}]}

test('实际 Stage 和 GPU 快照、失效与移动端展示',async({page})=>{
  let status='ok'
  let finishRefresh!:()=>void
  const refreshGate=new Promise<void>(resolve=>{finishRefresh=resolve})
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'cascade',paused:false,version:0,active_sessions:2,updated_at:null,state:'accepting'}]}))
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/services',route=>route.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',async route=>{
    const sampledStatus=status
    if(sampledStatus==='stale')await refreshGate
    return route.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[
      {id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',status:sampledStatus,snapshot:sampledStatus==='ok'?{...snapshot,sampled_at:new Date().toISOString()}:null}
    ]}})
  })
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.goto('/services/cascade')
  const panel=page.getByRole('region',{name:'流水线与 Stage'})
  await expect(panel).toBeVisible()
  await expect(page.getByRole('combobox',{name:'选择监控实例'})).toBeVisible()
  await expect(panel.locator('.inferenceStageWide').getByText('未发现容器',{exact:true})).toBeVisible()
  await expect(panel.locator('.inferenceStageWide').getByText('已退出',{exact:true})).toBeVisible()
  const gpu=page.getByRole('region',{name:'GPU 资源'})
  await expect(gpu.getByText(/NVIDIA L20/)).toBeVisible()
  await expect(gpu).toContainText('24.41 GiB')
  await expect(gpu).toContainText('44.99 GiB')
  await expect(gpu).toContainText('72%')
  const metrics=page.getByRole('region',{name:'服务核心指标'})
  await expect(metrics.locator('strong').nth(0)).toHaveText('4 / 5')
  await expect(page.getByRole('region',{name:'历史响应性能'})).toHaveCount(0)
  await expect(page.getByRole('region',{name:'告警规则配置'})).toHaveCount(0)
  await expect(page.getByRole('region',{name:'Stage 远程运维'})).toHaveCount(0)
  await page.setViewportSize({width:390,height:844})
  await expect(panel.locator('.inferenceStageNarrow').getByText('未发现容器',{exact:true})).toBeVisible()
  await expect(gpu.getByText(/NVIDIA L20/)).toBeVisible()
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
  await expect(metrics.locator('strong').nth(0)).toHaveText('—')
  await expect(metrics.locator('strong').nth(1)).toHaveText('—')
  await expect(gpu.getByText('NVIDIA L20',{exact:false})).toHaveCount(0)
  await expect(gpu.getByText('暂无实时 GPU 数据')).toBeVisible()
})

test('全级联汇总 API Worker、Head 缺测与预热，兼容旧采集器',async({page},testInfo)=>{
  let scenario:'ready'|'missing'|'warming'|'legacy'|'stopped'|'unhealthy'|'unknown'|'replicas'='ready'
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test'}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route('**/api/admin/inference/runtime',r=>{
    const stamp=Date.now()
    const sampled_at=new Date(stamp).toISOString()
    const stopped=scenario==='stopped'||scenario==='missing'
    const ttsHealth=stopped||scenario==='unknown'?null:scenario==='unhealthy'?'unhealthy':'healthy'
    return r.fulfill({json:{shared_cascade:true,sampled_at,monitors:[{
      id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',status:'ok',snapshot:{...snapshot,sampled_at,
        stages:snapshot.stages.map((s,i)=>({...s,replicas:[{...replica,id:String(i).repeat(12),health:s.service==='head'?'healthy':null},
          ...(scenario==='replicas'&&s.service==='asr'?[{...replica,id:'d'.repeat(12),state:'exited',health:null}]:[])]})),
        native_readiness:{version:1,sampled_at:(stamp-(scenario==='missing'?60000:0))/1000,warmup_pending:scenario==='warming',
          stages:Array.from({length:5},(_,stage_id)=>({stage_id,mode:'coordinator',attached:1,routable:1}))},
        api_asr_worker:[{...replica,id:'a'.repeat(12)}],
        api_llm_worker:scenario==='legacy'?null:[{...replica,id:'b'.repeat(12),health:scenario==='missing'?'starting':'healthy'}],
        api_tts_worker:scenario==='legacy'?null:[{...replica,id:'c'.repeat(12),state:stopped?'exited':'running',health:ttsHealth}],
      }
    }]}})
  })

  await page.goto('/services')
  await expect(page.getByText('健康',{exact:true})).toBeVisible()
  await expect(page.getByText('健康端点正常',{exact:true})).toHaveCount(0)
  const listCounts=page.locator('.inferenceGrid .serviceFacts').first()
  await expect(listCounts.locator('small')).toHaveText(['会话中','运行容器','推理阶段就绪'])
  await expect(listCounts.locator('b')).toHaveText(['2','9 / 9','8 / 8'])
  await expect(page.getByRole('link',{name:'服务详情'})).toBeVisible()
  const cardPoint=(await listCounts.boundingBox())!
  await page.mouse.click(cardPoint.x+cardPoint.width/2,cardPoint.y+cardPoint.height/2)
  await expect(page).toHaveURL(/\/services\/cascade$/)
  const stages=page.getByRole('region',{name:'流水线与 Stage'})
  const workers=stages.getByRole('region',{name:'API Workers'})
  const metrics=page.getByRole('region',{name:'服务核心指标'})
  const running=metrics.locator('strong').nth(0)
  const ready=metrics.locator('strong').nth(1)
  const ttsDetails=workers.getByRole('button',{name:'API TTS Worker 详情'})
  await expect(workers.getByRole('button',{name:'API ASR Worker 详情'})).toBeVisible()
  await expect(workers.getByRole('button',{name:'API LLM Worker 详情'})).toBeVisible()
  await expect(ttsDetails).toBeVisible()
  await expect(metrics.getByText('推理阶段就绪',{exact:true})).toBeVisible()
  await expect(running).toHaveText('9 / 9')
  await expect(ready).toHaveText('8 / 8')
  await expect(stages.getByLabel('参考流水线与实际路由状态').getByRole('button')).toHaveCount(5)
  await expect(workers.getByText('Native 就绪',{exact:true})).toHaveCount(0)
  await testInfo.attach('cascade-monitored-desktop',{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
  await ttsDetails.focus()
  await page.keyboard.press('Enter')
  const drawer=page.getByRole('dialog',{name:'API TTS Worker · Stage 详情'})
  await expect(drawer.getByText('tts-api',{exact:true})).toBeVisible()
  await expect(drawer.locator('dl').first().getByText('Docker 探针',{exact:true})).toBeVisible()
  await expect(drawer.locator('dl').first().getByText('健康',{exact:true})).toBeVisible()
  await expect(drawer).toContainText('真实合成、转录或生成以应用请求验证为准')
  await expect(drawer.getByRole('button',{name:/日志/})).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(ttsDetails).toBeFocused()

  const refresh=page.getByRole('button',{name:'刷新监控',exact:true})
  for(const [state,containers,stagesReady] of [
    ['stopped','8 / 9','7 / 8'],['unhealthy','9 / 9','7 / 8'],
    ['unknown','9 / 9','—'],['replicas','9 / 10','8 / 8'],
  ] as const){
    scenario=state
    await refresh.click()
    await expect(running).toHaveText(containers)
    await expect(ready).toHaveText(stagesReady)
  }

  scenario='missing'
  await refresh.click()
  await expect(stages.getByRole('status')).toContainText('未采集到有效的 Head 就绪快照')
  await expect(stages.getByRole('table',{name:'运行容器与 Stage 状态'})).toContainText('Native 状态未知')
  await expect(workers.getByRole('row').filter({hasText:'API LLM Worker'})).toContainText('初始化中')
  await expect(workers.getByRole('row').filter({hasText:'API TTS Worker'})).toContainText('已退出')
  await expect(running).toHaveText('8 / 9')
  await expect(ready).toHaveText('—')
  await expect(page.getByRole('region',{name:'GPU 资源'})).toContainText('NVIDIA L20')

  scenario='warming'
  await refresh.click()
  await expect(stages.getByRole('status')).toContainText('Head 正在等待启动预热')
  await expect(stages.getByLabel('参考流水线与实际路由状态').getByRole('button',{name:'LLM 预热中'})).toBeVisible()
  await expect(ready).toHaveText('—')

  scenario='legacy'
  await refresh.click()
  await expect(stages.getByText('当前采集器未返回 API LLM、TTS 容器观测。')).toBeVisible()
  await expect(workers.getByRole('button',{name:'API ASR Worker 详情'})).toBeVisible()
  await expect(ttsDetails).toHaveCount(0)
  await expect(running).toHaveText('7 / 7')
  await expect(ready).toHaveText('6 / 6')

  scenario='ready'
  await refresh.click()
  await page.setViewportSize({width:390,height:844})
  await page.getByRole('button',{name:'切换主题'}).click()
  await expect(ttsDetails).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  await testInfo.attach('cascade-monitored-mobile-dark',{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
})

test('未配置采集器不推断 Stage 或 GPU 状态',async({page})=>{
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'cascade',paused:false,version:0,active_sessions:2,updated_at:null,state:'accepting'}]}))
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/services',route=>route.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/runtime',route=>route.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[]}}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.goto('/services/cascade')
  await expect(page.getByText('尚未配置此推理服务的主机采集器',{exact:false})).toBeVisible()
  await expect(page.getByText('暂无实时 GPU 数据',{exact:true})).toBeVisible()
  await page.route('**/api/admin/inference/runtime',route=>route.fulfill({json:{
    sampled_at:new Date().toISOString(),shared_cascade:true,
    monitors:[{id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',
      status:'ok',snapshot:{...snapshot,sampled_at:new Date().toISOString()}}]
  }}))
  await page.reload()
  await expect(page.locator('.inferenceStageWide').getByText('已退出',{exact:true})).toBeVisible()
})


for(const scope of ['service','instance'] as const)test('管理员 Stage 重启确认及任务历史 · '+scope,async({page})=>{
  const root='**/api/admin/inference/stage-operations'
  let operation:Record<string,unknown>|null=null
  let posts=0
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'cascade',paused:false,version:0,active_sessions:2,updated_at:null,state:'accepting'}]}))
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  const workerSamples=scope==='service'?{
    api_llm_worker:[{...replica,id:'bbbcccddd001'}],
    api_tts_worker:[{...replica,id:'bbbcccddd002'}],
  }:{}
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[{id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',status:'ok',snapshot:{...snapshot,sampled_at:new Date().toISOString(),api_asr_worker:[{...replica,id:'abcdef012345'}],...workerSamples}}]}}))
  let maintenance={service:'cascade',paused:false,version:0,active_sessions:2,updated_at:null as string|null,state:'accepting'}
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[maintenance]}))
  await page.route('**/api/admin/inference/maintenance/cascade',r=>{
    expect(r.request().method()).toBe('PATCH')
    expect(r.request().postDataJSON()).toEqual({paused:true,version:0,confirm:true})
    maintenance={...maintenance,paused:true,version:1,active_sessions:0,updated_at:new Date().toISOString(),state:'gateway_drained'}
    return r.fulfill({json:maintenance})
  })
  let instance={monitor_id:'gpu-node-a',service:'cascade',paused:false,version:0,active_sessions:1,unknown_sessions:0,service_paused:false,route_health:'healthy',state:'accepting'}
  if(scope==='instance'){
    await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[instance]}))
    await page.route('**/api/admin/inference/maintenance/instances/gpu-node-a',r=>{
      expect(r.request().method()).toBe('PATCH')
      expect(r.request().headers()['x-csrf-token']).toBe('test')
      expect(r.request().postDataJSON()).toEqual({paused:true,version:0,confirm:true})
      instance={...instance,paused:true,version:1,active_sessions:0,state:'gateway_drained'}
      return r.fulfill({json:instance})
    })
  }
  await page.route(root+'/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route(root+'/page?*',r=>r.fulfill({json:{items:operation?[operation]:[],total:operation?1:0,page:1,page_size:10}}))
  await page.route(root+'/active?*',r=>r.fulfill({json:{items:operation&&operation.state==='running'?[operation]:[],blocked:false}}))
  await page.route(root,async r=>{
    if(r.request().method()==='POST'){
      posts++
      const body=r.request().postDataJSON()
      expect(body.service).toBe('judge')
      expect(body.confirm).toBe(true)
      expect(r.request().headers()['x-csrf-token']).toBe('test')
      operation={...body,actor_id:1,state:'running',code:null,created_at:new Date().toISOString(),updated_at:new Date().toISOString(),readiness_verified:false}
      return r.fulfill({status:202,json:operation})
    }
    return r.fulfill({json:operation?[operation]:[]})
  })
  await page.route(/\/api\/admin\/inference\/stage-operations\/[0-9a-f]{32}$/,r=>{
    operation={...operation,state:'service_routable',readiness_verified:true}
    return r.fulfill({json:operation})
  })
  await page.route('**/api/admin/inference/capacity/*',r=>r.fulfill({status:404,json:{detail:'capacity_unavailable'}}))
  await page.goto('/services/cascade/operations')
  const stageTable=page.getByRole('table',{name:'Stage 独立运维'})
  const restart=stageTable.getByRole('button',{name:'重启 judge',exact:true})
  const head=stageTable.getByRole('button',{name:'重启 head',exact:true})
  const worker=stageTable.getByRole('button',{name:'重启 asr-api',exact:true})
  const reason=page.getByRole('tooltip')
  const activeModal=page.locator('.ant-modal-wrap:visible')
  const extraWorkers=[['llm-api','API LLM Worker'],['tts-api','API TTS Worker']]
  await expect(stageTable.getByRole('columnheader')).toHaveText(['Stage','操作'])
  const restartButtons=stageTable.getByRole('button',{name:/^重启 /})
  const settingsButtons=stageTable.getByRole('button',{name:/^设置 /})
  await expect(restartButtons).toHaveText(Array(scope==='service'?9:7).fill('重启'))
  await expect(settingsButtons).toHaveText(Array(scope==='service'?9:7).fill('设置'))
  for(const setting of await settingsButtons.all())await expect(setting).toBeDisabled()
  for(const [,label] of extraWorkers){
    await expect(stageTable.getByRole('rowheader',{name:label,exact:true})).toHaveCount(scope==='service'?1:0)
  }
  await expect(restart).toBeDisabled()
  await restart.focus()
  await expect(restart).toBeFocused()
  await expect(reason).toHaveText('未进入维护')
  await restart.press('Enter')
  await expect(activeModal).toHaveCount(0)
  await restart.press('Escape')
  await expect(reason).toHaveCount(0)
  if(scope==='service'){
    await page.getByRole('button',{name:'进入维护',exact:true}).click()
    await page.getByRole('dialog',{name:'确认进入维护'}).getByRole('button',{name:'暂停新连接',exact:true}).click()
    await expect(page.getByText('网关已排空',{exact:true})).toBeVisible()
  }else{
    await page.getByRole('button',{name:'进入实例维护',exact:true}).click()
    await page.getByRole('dialog',{name:'确认进入实例维护'}).getByRole('button',{name:'暂停实例新连接',exact:true}).click()
    await expect(page.getByText('实例网关已排空',{exact:true})).toBeVisible()
    await expect(page.getByText('健康 · 可参与路由',{exact:true})).toBeVisible()
    await expect(page.getByText('正常接入',{exact:true})).toBeVisible()
  }
  // Drained data can be visible before the closing maintenance modal releases focus and clicks.
  await expect(activeModal).toHaveCount(0)
  await expect(restart).toBeEnabled()
  await expect(head).toBeDisabled()
  if(scope==='instance'){
    // The backend proves this selected mapped instance is drained, even
    // when the service itself keeps accepting connections on healthy peers.
    await expect(worker).toBeEnabled()
    await worker.click()
    await expect(page.getByRole('dialog',{name:'确认重启 Stage'})).toContainText('asr-api')
    await page.getByRole('dialog',{name:'确认重启 Stage'}).getByRole('button',{name:/^取\s*消$/}).click()
    await expect(activeModal).toHaveCount(0)
    expect(posts).toBe(0)
  }else{
    await expect(worker).toBeEnabled()
    for(const [service] of extraWorkers){
      const available=stageTable.getByRole('button',{name:'重启 '+service,exact:true})
      await expect(available).toBeEnabled()
      await available.focus()
      await expect(available).toBeFocused()
      await available.press('Enter')
      const confirmWorker=page.getByRole('dialog',{name:'确认重启 Stage'})
      await expect(confirmWorker).toBeVisible()
      await expect(confirmWorker).toContainText(service)
      await confirmWorker.getByRole('button',{name:/^取\s*消$/}).click()
      await expect(activeModal).toHaveCount(0)
      expect(posts).toBe(0)
    }
  }
  await restart.click()
  const dialog=page.getByRole('dialog',{name:'确认重启 Stage'})
  await expect(dialog).toBeVisible()
  // Ant Design inserts a space between two Chinese characters in buttons.
  await dialog.getByRole('button',{name:/^取\s*消$/}).click()
  await expect(activeModal).toHaveCount(0)
  expect(posts).toBe(0)
  await restart.click()
  await dialog.getByRole('button',{name:'确认重启',exact:true}).click()
  await expect(page.getByText('Stage 已恢复可路由',{exact:true})).toBeVisible()
  await expect(activeModal).toHaveCount(0)
  expect(posts).toBe(1)
  await page.setViewportSize({width:390,height:844})
  await head.click({force:true})
  await expect(page.getByRole('tooltip',{name:'Head 重启须协调停止并启动整条 Pipeline',exact:true})).toBeVisible()
  await expect(dialog).not.toBeVisible()
  expect(posts).toBe(1)
  const targetSize=await head.boundingBox()
  expect(Math.min(targetSize!.width,targetSize!.height)).toBeGreaterThanOrEqual(44)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})


test('全级联 Stage 和全部 Worker 详情无日志界面或日志网络请求',async({page})=>{
  const logs:string[]=[]
  const root='**/api/admin/inference/stage-logs'
  page.on('request',req=>{
    const path=new URL(req.url()).pathname
    if(path.startsWith('/api/admin/inference/stage-logs'))logs.push(req.method()+' '+path)
  })
  await page.route(root+'/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route(root,r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'cascade',paused:false,version:0,active_sessions:2,updated_at:null,state:'accepting'}]}))
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/runtime',r=>{
    const sampled_at=new Date().toISOString()
    return r.fulfill({json:{sampled_at,monitors:[{id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',status:'ok',
      snapshot:{...snapshot,sampled_at,stages:snapshot.stages.map((stage,i)=>({...stage,replicas:[{...replica,id:String(i).repeat(12)}]})),
        api_asr_worker:[{...replica,id:'a'.repeat(12)}],api_llm_worker:[{...replica,id:'b'.repeat(12)}],api_tts_worker:[{...replica,id:'c'.repeat(12)}]}
    }]}})
  })
  await page.goto('/services/cascade')
  const panel=page.getByRole('region',{name:'流水线与 Stage'})
  for(const [width,height] of [[1440,920],[390,844]]){
    await page.setViewportSize({width,height})
    if(width===390)await page.getByRole('button',{name:'切换主题'}).click()
    await expect(panel.getByRole('button',{name:/查看 .* 日志/})).toHaveCount(0)
    for(const name of ['Head','ASR','Response Judge','LLM','Talker','Code2Wav','API ASR Worker','API LLM Worker','API TTS Worker']){
      const trigger=panel.getByRole('button',{name:name+' 详情',exact:true})
      await trigger.click()
      const details=page.getByRole('dialog',{name:name+' · Stage 详情'})
      await expect(details.getByText('容器副本',{exact:true})).toBeVisible()
      await expect(details.getByText('Docker 探针',{exact:true}).first()).toBeVisible()
      await expect(details.getByText('重启次数',{exact:true})).toBeVisible()
      await expect(details.getByRole('button',{name:/日志/})).toHaveCount(0)
      await expect(page.getByRole('dialog',{name:/Stage 日志/})).toHaveCount(0)
      await page.keyboard.press('Escape')
      await expect(details).not.toBeVisible()
      await expect(trigger).toBeFocused()
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
  }
  expect(logs).toEqual([])
})

test('其他服务的概览日志仍可手动获取，但阶段详情没有入口',async({page})=>{
  const root='**/api/admin/inference/stage-logs'
  let reads=0,targets=0
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{...inventory,services:[{...inventory.services[0],id:'aura'}]}}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/runtime',r=>{
    const sampled_at=new Date().toISOString()
    return r.fulfill({json:{sampled_at,monitors:[{id:'host-aura',service:'aura',profile:'aura',status:'ok',
      snapshot:{...snapshot,sampled_at,profile:'aura',stages:[{service:'llm',replicas:[replica]}]}}]}})
  })
  await page.route(root+'/targets',r=>{targets++;return r.fulfill({json:['host-aura']})})
  await page.route(root,r=>{
    reads++
    expect(r.request().method()).toBe('POST')
    expect(r.request().postDataJSON()).toEqual({monitor_id:'host-aura',service:'llm',replica:replica.id,lines:100})
    return r.fulfill({json:{version:1,service:'llm',replica:replica.id,lines:['test-only line'],truncated:false,sampled_at:new Date().toISOString()}})
  })
  await page.goto('/services/aura')
  const panel=page.getByRole('region',{name:'流水线与 Stage'})
  const shortcut=panel.getByRole('button',{name:'查看 AURA 日志',exact:true})
  await expect(shortcut).toBeVisible()
  await panel.getByRole('button',{name:'AURA 详情',exact:true}).click()
  const details=page.getByRole('dialog',{name:'AURA · Stage 详情'})
  await expect(details.getByText('容器副本',{exact:true})).toBeVisible()
  await expect(details.getByRole('button',{name:/日志/})).toHaveCount(0)
  expect(reads).toBe(0)
  expect(targets).toBe(1)
  await page.keyboard.press('Escape')
  await shortcut.click()
  const dialog=page.getByRole('dialog',{name:'AURA · Stage 日志'})
  await expect(dialog).toBeVisible()
  expect(reads).toBe(0)
  await dialog.getByRole('button',{name:'读取日志',exact:true}).click()
  await expect(dialog.getByLabel('Stage 日志内容')).toContainText('test-only line')
  expect(reads).toBe(1)
  await dialog.getByRole('button',{name:'关闭日志',exact:true}).click()
  await expect(dialog).not.toBeVisible()
})

test('Native 实际生成探测需要排空、确认并展示脱敏指标',async({page})=>{
  const root='**/api/admin/inference/native-probes'
  let result:Record<string,unknown>|null=null
  let requests=0
  let instance={monitor_id:'gpu-node-a',service:'aura',paused:false,version:0,active_sessions:0,unknown_sessions:0,service_paused:false,route_health:'healthy',state:'accepting'}
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{...inventory,services:[{...inventory.services[0],id:'aura'}]}}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'aura',paused:false,version:0,active_sessions:0,updated_at:null,state:'accepting'}]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[instance]}))
  await page.route('**/api/admin/inference/maintenance/instances/gpu-node-a',r=>{
    expect(r.request().postDataJSON()).toEqual({paused:true,version:0,confirm:true})
    instance={...instance,paused:true,version:1,state:'gateway_drained'}
    return r.fulfill({json:instance})
  })
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[{id:'gpu-node-a',service:'aura',profile:'aura',status:'ok',snapshot:{...snapshot,profile:'aura',sampled_at:new Date().toISOString()}}]}}))
  await page.route(root,r=>r.fulfill({json:result?[result]:[]}))
  await page.route(root+'/gpu-node-a',r=>{
    requests++
    expect(r.request().method()).toBe('POST')
    expect(r.request().headers()['x-csrf-token']).toBe('test')
    const body=r.request().postDataJSON()
    expect(body).toEqual({id:expect.stringMatching(/^[a-f0-9]{32}$/),mode:'text_audio',confirm:true})
    result={...body,monitor_id:'gpu-node-a',state:'passed',code:'ok',started_at:new Date().toISOString(),finished_at:new Date().toISOString(),ttft_ms:123,ttfa_ms:456,total_ms:789}
    return r.fulfill({json:result})
  })
  await page.goto('/services/aura/operations')
  const button=page.getByRole('button',{name:'文本与音频探测',exact:true})
  await expect(button).toBeDisabled()
  await page.getByRole('button',{name:'进入实例维护',exact:true}).click()
  await page.getByRole('dialog',{name:'确认进入实例维护'}).getByRole('button',{name:'暂停实例新连接',exact:true}).click()
  await expect(button).toBeEnabled()
  await button.click()
  const dialog=page.getByRole('dialog',{name:'确认实际生成探测'})
  await expect(dialog).toBeVisible()
  expect(requests).toBe(0)
  await dialog.getByRole('button',{name:'执行探测',exact:true}).click()
  await expect(page.getByText('实际生成通过',{exact:true})).toBeVisible()
  await expect(page.getByText('123 ms',{exact:true})).toBeVisible()
  await expect(page.getByText('456 ms',{exact:true})).toBeVisible()
  await expect(button).toBeDisabled()
  await expect(page.getByText('实例网关已排空',{exact:true})).toBeVisible()
  expect(requests).toBe(1)
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})


for(const release of [false,true])test('自动滚动任务展示固定实例顺序、确认及停止后续任务 · '+(release?'版本':'Stage'),async({page})=>{
  const releaseRef='a'.repeat(64)
  const releaseImage='registry.internal/omniduplex@sha256:'+'b'.repeat(64)
  const root='**/api/admin/inference/rolling-jobs'
  let job:Record<string,unknown>|null=null
  let submitted=0
  let stopped=0
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{...inventory,services:[{...inventory.services[0],id:'aura'}]}}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'aura',paused:false,version:0,active_sessions:0,updated_at:null,state:'accepting'}]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/stage-operations/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/stage-logs/targets',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:new Date(Date.now()-86400000).toISOString(),end:new Date().toISOString(),step_minutes:60,buckets:[]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[]}}))
  await page.route(root+'/targets',r=>r.fulfill({json:[{service:'aura',monitors:['node-a','node-b'],stages:release?['asr','llm','talker','code2wav','release']:['asr','llm','talker','code2wav'],release_ref:release?releaseRef:null,release_image:release?releaseImage:null}]}))
  await page.route(root,r=>{
    if(r.request().method()==='POST'){
      submitted++
      const body=r.request().postDataJSON()
      expect(body).toEqual({id:expect.stringMatching(/^[a-f0-9]{32}$/),service:'aura',stage:release?'release':'asr',confirm:true,...(release?{expected_release_ref:releaseRef}:{})})
      expect(r.request().headers()['x-csrf-token']).toBe('test')
      const stamp=new Date().toISOString()
      job={...body,actor_id:1,monitors:['node-a','node-b'],state:'draining',cursor:0,code:null,stop_requested:false,operation_id:null,probe_id:null,created_at:stamp,updated_at:stamp,deadline:stamp}
      return r.fulfill({status:202,json:job})
    }
    return r.fulfill({json:job?[job]:[]})
  })
  await page.route(root+'/*/stop',r=>{
    stopped++
    expect(r.request().postDataJSON()).toEqual({confirm:true})
    job={...job,state:'stopped',stop_requested:true}
    return r.fulfill({json:job})
  })
  await page.goto('/services/aura/operations')
  if(release){
    // Ant Design overlays the readonly combobox with its visible selected value.
    const stageSelect=page.locator('.ant-select[aria-label="滚动重启 Stage"]')
    await stageSelect.getByText('asr',{exact:true}).click({timeout:5000})
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('整实例版本发布',{exact:true}).click({timeout:5000})
    await expect(stageSelect).toContainText('整实例版本发布')
    await expect(page.getByText(releaseImage,{exact:true})).toBeVisible()
  }
  const start=page.getByRole('button',{name:release?'启动滚动版本发布':'启动滚动重启',exact:true})
  await expect(start).toBeEnabled()
  await start.click()
  const confirm=page.getByRole('dialog',{name:release?'确认启动滚动版本发布':'确认启动自动滚动重启'})
  await expect(confirm).toBeVisible()
  await expect(confirm.getByText('node-a',{exact:true})).toBeVisible()
  expect(submitted).toBe(0)
  await confirm.getByRole('button',{name:'启动任务',exact:true}).click()
  await expect(page.getByText('正在排空',{exact:true})).toBeVisible()
  await expect(start).toBeDisabled()
  await page.getByRole('button',{name:'停止后续任务',exact:true}).click()
  await page.getByRole('dialog',{name:'确认停止后续滚动任务'}).getByRole('button',{name:'停止后续任务',exact:true}).click()
  await expect(page.getByText('滚动任务已停止',{exact:true})).toBeVisible()
  expect(submitted).toBe(1)
  expect(stopped).toBe(1)
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})

for(const width of [1440,390] as const)test('Stage 并行重启、页外任务阻断与独立终态 · '+width,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  const root='**/api/admin/inference/stage-operations'
  const now=new Date().toISOString()
  const historyRows=Array.from({length:118},(_,index)=>({
    id:(index+1).toString(16).padStart(32,'0'),monitor_id:'gpu-node-a',service:'asr',replica:'demo'+index.toString(16).padStart(8,'0'),
    started_at:now,actor_id:1,state:'service_routable',code:null,created_at:new Date(Date.now()-index*60000).toISOString(),updated_at:now,readiness_verified:true
  }))
  const jobs=new Map<string,Record<string,unknown>>()
  const posts:string[]=[]
  let releaseJudge!:()=>void
  const judgeGate=new Promise<void>(resolve=>{releaseJudge=resolve})
  let delayed=true,abortNext=false
  let uncertainId:string|undefined
  const scopeRows=()=>[...Array.from(jobs.values()).reverse(),...historyRows]
  const activeRows=()=>Array.from(jobs.values()).filter(op=>['running','submitting','unknown','restart_returned'].includes(String(op.state)))
  const maintenance={service:'cascade',paused:width!==390,version:1,active_sessions:width===390?2:0,updated_at:now,state:width===390?'accepting':'gateway_drained'}
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:inventory}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:['cascade','minicpm-o','aura'].map(service=>({service,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2}))}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[maintenance]}))
  await page.route('**/api/admin/inference/maintenance/instances/list',r=>r.fulfill({json:[{monitor_id:'gpu-node-a',service:'cascade',paused:true,version:1,active_sessions:0,unknown_sessions:0,service_paused:width!==390,route_health:'healthy',state:'gateway_drained'}]}))
  await page.route('**/api/admin/inference/performance-history?*',r=>r.fulfill({json:{start:now,end:now,step_minutes:60,buckets:[]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:now,monitors:[{id:'gpu-node-a',service:'cascade',profile:'cascade_judge_9b',status:'ok',snapshot:{...snapshot,sampled_at:new Date().toISOString(),api_asr_worker:[{...replica,id:'abcdef012345'}],api_llm_worker:[{...replica,id:'bbbcccddd001'}],api_tts_worker:[{...replica,id:'bbbcccddd002'}]}}]}}))
  await page.route('**/api/admin/inference/capacity/*',r=>r.fulfill({status:404,json:{detail:'capacity_unavailable'}}))
  await page.route(root+'/targets',r=>r.fulfill({json:['gpu-node-a']}))
  await page.route(root+'/active?*',r=>{
    expect(new URL(r.request().url()).searchParams.get('monitor_id')).toBe('gpu-node-a')
    const items=activeRows()
    return r.fulfill({json:{items,blocked:items.some(op=>op.state==='unknown'||op.state==='restart_returned')}})
  })
  await page.route(root+'/page?*',r=>{
    const q=new URL(r.request().url()).searchParams
    expect(q.get('monitor_id')).toBe('gpu-node-a')
    const rows=scopeRows(),number=Number(q.get('page'))
    return r.fulfill({json:{items:rows.slice((number-1)*10,number*10),total:rows.length,page:number,page_size:10}})
  })
  await page.route(root,async r=>{
    expect(r.request().method()).toBe('POST')
    const body=r.request().postDataJSON()
    posts.push(body.service)
    if(body.service==='llm')return r.fulfill({status:409,json:{detail:'stale_target'}})
    if(body.service==='llm-api'){
      if(abortNext){abortNext=false;uncertainId=body.id;return width===390?r.fulfill({status:409,json:{}}):r.abort('connectionreset')}
      expect(body.id).toBe(uncertainId)
    }
    const op={...body,state:'running',actor_id:1,code:null,created_at:now,updated_at:now,readiness_verified:false}
    jobs.set(body.id,op)
    if(body.service==='judge'&&delayed)await judgeGate
    return r.fulfill({status:202,json:op})
  })
  await page.route(/\/api\/admin\/inference\/stage-operations\/[0-9a-f]{32}$/,r=>{
    const op=jobs.get(r.request().url().split('/').pop()!)
    return op?r.fulfill({json:op}):r.fulfill({status:404,json:{detail:'operation_not_found'}})
  })
  await page.goto('/services/cascade/operations')
  if(width===390)await page.getByRole('button',{name:'切换主题'}).click()
  const table=page.getByRole('table',{name:'Stage 独立运维'})
  const record=page.getByRole('region',{name:'Stage 操作记录'})
  const restart=(service:string)=>table.getByRole('button',{name:'重启 '+service,exact:true})
  async function confirm(service:string){await restart(service).click();await page.getByRole('dialog',{name:'确认重启 Stage'}).getByRole('button',{name:'确认重启'}).click();await expect(page.getByRole('dialog',{name:'确认重启 Stage'})).toHaveCount(0)}
  await expect(record).toContainText('共 118 条 · 第 1 / 12 页')
  await expect(record.locator('article')).toHaveCount(10)
  await expect(restart('head')).toBeDisabled()
  try{
    await confirm('judge')
    const restartingJudge=table.getByRole('button',{name:'重启中 judge'})
    await expect(restartingJudge).toBeDisabled()
    await expect(restart('tts-api')).toBeEnabled()
    // A second, different Worker starts before the first POST response returns.
    await confirm('tts-api')
    await expect(table.getByRole('button',{name:'重启中 tts-api'})).toBeDisabled()
    await expect(restartingJudge).toBeDisabled()
    await expect.poll(()=>posts).toEqual(['judge','tts-api'])
    if(width!==390)await expect(page.getByRole('button',{name:'恢复服务接入'})).toBeDisabled()
    await expect(page.getByRole('button',{name:'恢复实例接入'})).toBeDisabled()
    await expect(restart('llm-api')).toBeEnabled()
  }finally{delayed=false;releaseJudge()}
  await expect(record).toContainText('共 120 条')
  // History pagination is real; active controls and records remain on every page.
  await record.locator('.ant-pagination-item').filter({hasText:/^12$/}).click()
  await expect(record).toContainText('第 12 / 12 页')
  await expect(record.getByRole('region',{name:'页外未结束任务'}).locator('article')).toHaveCount(2)
  const find=(service:string)=>Array.from(jobs.values()).find(op=>op.service===service)!
  Object.assign(find('judge'),{state:'service_routable',readiness_verified:true,updated_at:new Date().toISOString()})
  await record.getByRole('button',{name:'刷新操作记录'}).click()
  await expect(restart('judge')).toBeEnabled()
  await expect(table.getByRole('button',{name:'重启中 tts-api'})).toBeDisabled()
  await expect(record).toContainText('第 12 / 12 页')
  Object.assign(find('tts-api'),{state:'unknown',code:'agent_result_unavailable',updated_at:new Date().toISOString()})
  await record.getByRole('button',{name:'刷新操作记录'}).click()
  await expect(table.getByRole('button',{name:'结果不确定 tts-api'})).toBeDisabled()
  await expect(restart('llm-api')).toBeDisabled()
  if(width!==390)await expect(page.getByRole('button',{name:'恢复服务接入'})).toBeDisabled()
  await expect(record).toContainText('第 12 / 12 页')
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  expect(posts).toEqual(['judge','tts-api'])
  // Reload cannot release an unknown task (nor re-send a restart).
  await page.reload()
  await expect(table.getByRole('button',{name:'结果不确定 tts-api'})).toBeDisabled()
  await expect(restart('judge')).toBeDisabled()
  expect(posts).toEqual(['judge','tts-api'])
  // Losing the HTTP response with no confirmed operation record leaves a local
  // uncertainty guard even after reload; explicit reconfirmation reuses the ID.
  Object.assign(find('tts-api'),{state:'manually_resolved',updated_at:new Date().toISOString()})
  await record.getByRole('button',{name:'刷新操作记录'}).click()
  await expect(restart('llm-api')).toBeEnabled()
  abortNext=true
  await confirm('llm-api')
  await expect(table.getByRole('button',{name:'结果不确定 llm-api'})).toBeDisabled()
  expect(uncertainId).toMatch(/^[0-9a-f]{32}$/)
  await page.reload()
  await expect(table.getByRole('button',{name:'结果不确定 llm-api'})).toBeDisabled()
  await expect(restart('judge')).toBeDisabled()
  if(width!==390)await expect(page.getByRole('button',{name:'恢复服务接入'})).toBeDisabled()
  await record.getByRole('button',{name:'再次确认（同一操作 ID）'}).click()
  await page.getByRole('dialog',{name:'确认重启 Stage'}).getByRole('button',{name:'确认重启'}).click()
  await expect(table.getByRole('button',{name:'重启中 llm-api'})).toBeDisabled()
  expect(posts).toEqual(['judge','tts-api','llm-api','llm-api'])
  // A genuine application preflight rejection is different from generic
  // HTTP failure: its target can be retried after a fresh observation.
  await confirm('llm')
  await expect(page.getByText('目标运行状态或容器代际已变化，请刷新监控后重新确认。',{exact:true})).toBeVisible()
  await expect(restart('llm')).toBeEnabled()
  await expect(table.getByRole('button',{name:'重启中 llm-api'})).toBeDisabled()
  expect(posts).toEqual(['judge','tts-api','llm-api','llm-api','llm'])
})
