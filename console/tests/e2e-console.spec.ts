import {test,expect} from '@playwright/test'
const app={id:'native',name:'端到端语音助手',owner_id:3,model:'minicpm-o',enabled:true,version:1,active_keys:1}
const model='openbmb/MiniCPM-o-4_5'
test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
test.beforeEach(async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:3,name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'minicpm-o',service_defaults:{allow_override:true},defaults:{allow_override:true},inherits_override:true}}))
  await page.route('**/api/me/apps/model-schema',r=>r.fulfill({json:{profiles:{'minicpm-o':{models:[model],features:['原生 Duplex','连续语音','流式音频输出'],parameters:[]}},rules:{},providers:{}}}))
  await page.route('**/api/me/apps/available-api*-models*',r=>r.fulfill({json:[]}))
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
})
test('端到端模型固定部署，只允许系统提示词和客户端覆盖设置',async({page})=>{
  let saved:Record<string,any>|undefined
  const updated={...app,version:2}
  await page.route('**/api/me/apps/native/configuration',async r=>{saved=r.request().postDataJSON(); await r.fulfill({json:updated})})
  await page.route('**/api/me/apps',r=>r.fulfill({json:[saved?updated:app]}))
  await page.route('**/api/me/apps/native/defaults',r=>r.fulfill({json:{version:saved?2:1,model:'minicpm-o',service_defaults:{allow_override:true},defaults:saved?{allow_override:true,...saved.defaults}:{allow_override:true},inherits_override:true}}))
  await page.goto('/apps/native/model')
  await expect(page.getByText('本地 / '+model)).toBeVisible()
  await expect(page.getByText('没有独立 ASR、LLM、TTS 或 Judge 模型选项。',{exact:true})).toHaveCount(0)
  await expect(page.getByText('推理服务固定部署',{exact:true})).toBeVisible()
  await expect(page.getByRole('heading',{name:'音色',exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'配置语音合成'})).toHaveCount(0)
  await page.getByRole('link',{name:'会话配置'}).click()
  const prompt=page.getByRole('textbox',{name:'系统提示词'})
  await expect(prompt).toBeDisabled()
  await expect(page.getByText('原生连续语音由模型处理，无独立 VAD、IJ/RJ、生成或语音合成参数。',{exact:true})).toHaveCount(0)
  await expect(page.getByRole('switch',{name:'允许客户端覆盖默认值'})).toBeVisible()
  await expect(page.getByRole('button',{name:'恢复默认值'})).toBeVisible()
  await page.getByRole('switch',{name:'自定义系统提示词'}).click()
  await expect(prompt).toBeEnabled()
  await prompt.fill('你好')
  await expect(prompt).toHaveValue('你好')
  await expect(page.getByRole('button',{name:'保存配置'})).toBeVisible()
  await expect(page.getByLabel('打断策略')).toHaveCount(0)
  await page.getByRole('button',{name:'保存配置'}).click()
  await page.getByRole('button',{name:'确认保存'}).click()
  await expect.poll(()=>saved?.defaults).toEqual({instructions:'你好'})
  await expect(prompt).toHaveValue('你好')
  await page.getByRole('link',{name:'工具',exact:true}).click()
  await expect(page.getByText('当前端到端模型未开放 MCP/FC 工具。')).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  await page.getByLabel('切换主题').click()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
})
test('端到端 Playground 仅发送原生语音会话配置，可播放并停止当前响应',async({page})=>{
  const sent:Record<string,any>[]=[]
  let emit=(event:object)=>{}
  await page.routeWebSocket('**/v1/realtime?model=minicpm-o&protocol=od-v2&diagnostics=performance',ws=>{
    emit=e=>ws.send(JSON.stringify(e))
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw));sent.push(e)
      if(e.type==='session.update')emit({type:'session.updated',session:e.session})
    })
  })
  await page.goto('/playground/native')
  await expect(page.getByRole('textbox',{name:'输入消息'})).toHaveCount(0)
  await expect(page.getByRole('combobox',{name:'输入模式'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'文字播报'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'开始通话'})).toBeEnabled()
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByRole('button',{name:'结束通话'})).toBeVisible()
  await expect.poll(()=>sent.find(e=>e.type==='session.update')?.session).toEqual({
    model:'minicpm-o',modalities:['audio','text'],input_audio_format:'pcm16',output_audio_format:'pcm16',
    turn_detection:null,overlap_policy:'listen_only',playback_commit_policy:'ack_only',extra_body:{auto_response:true,force_listen_count:0}
  })
  await expect.poll(()=>sent.filter(e=>e.type==='input_audio_buffer.append').length).toBeGreaterThan(0)
  emit({type:'response.created',response:{id:'native-1'}})
  emit({type:'response.output_audio.delta',response_id:'native-1',item_id:'item-1',sample_rate_hz:24000,delta:Buffer.alloc(24000).toString('base64')})
  const stop=page.getByRole('button',{name:'停止当前回复'})
  await expect(stop).toBeEnabled()
  await stop.click()
  await expect.poll(()=>sent.filter(e=>e.type==='response.cancel').length).toBe(1)
  await expect.poll(()=>sent.filter(e=>e.type==='output_audio_buffer.clear').length).toBe(1)
  expect(sent.some(e=>e.type==='response.create'||e.type==='input_audio_buffer.commit')).toBe(false)
  await page.getByRole('button',{name:'结束通话'}).click()
})

test('端到端网关未配置时提示明确错误，不发起模型连接',async({page})=>{
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:503,json:{detail:'e2e_unavailable'}}))
  const connections:string[]=[]
  page.on('websocket',ws=>connections.push(ws.url()))
  await page.goto('/playground/native')
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByText('端到端网关上游尚未配置，请联系管理员。',{exact:true})).toBeVisible()
  expect(connections).toEqual([])
})

test('端到端监控状态独立于网关健康，不展示不支持的 Stage 操作',async({page})=>{
  const stamp=()=>new Date().toISOString()
  let health='unconfigured'
  let runtime='running'
  let probeRequests=0
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:3,name:'管理员',role:'admin',status:'active'}}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:stamp(),services:[{id:'minicpm-o',native_model:model,configured:health==='healthy',gateway_supported:true,health,bound_apps:1,enabled_apps:1,active_sessions:0,avg_ttfa_ms:null,p95_ttfa_ms:null,ttfa_samples:0,failed_responses:0,measured_responses:0}]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:stamp(),monitors:[{id:'e2e',service:'minicpm-o',profile:'e2e',status:'ok',snapshot:{version:1,profile:'e2e',sampled_at:stamp(),docker_status:'ok',gpu_status:'ok',stages:[{service:'omni',replicas:[{id:'a'.repeat(12),state:runtime,health:runtime==='running'?'healthy':null,restarts:0,started_at:stamp()}]}],gpus:[]}}]}}))
  await page.route('**/api/admin/inference/maintenance',r=>r.fulfill({json:[{service:'minicpm-o',paused:false,version:0,state:'accepting',active_sessions:0,updated_at:null}]}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  await page.route('**/api/admin/inference/capacity/*',r=>{probeRequests++;return r.fulfill({status:404})})
  await page.goto('/services')
  await expect(page.getByText('模型运行：在线')).toBeVisible()
  await expect(page.getByText('Gateway：')).toContainText('未配置')
  health='healthy'
  runtime='exited'
  await page.getByRole('button',{name:'刷新'}).click()
  await expect(page.getByText('模型运行：离线')).toBeVisible()
  await expect(page.getByText('Gateway：')).toContainText('健康')
  await page.setViewportSize({width:390,height:844})
  await page.getByLabel('切换主题').click()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  await page.getByRole('link',{name:'端到端服务详情'}).click()
  await page.getByRole('link',{name:'运维',exact:true}).click()
  await expect(page.getByRole('heading',{name:'原生端到端运维'})).toBeVisible()
  await expect(page.getByRole('region',{name:'Stage 远程运维'})).toHaveCount(0)
  expect(probeRequests).toBe(0)
})
