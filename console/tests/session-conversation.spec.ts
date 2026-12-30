import {expect,test,type Page} from '@playwright/test'
import {visibleInterval} from '../src/history-turns'

const time=(s:number)=>'2026-12-22T03:57:'+String(s).padStart(2,'0')+'Z'
const detail={id:'ses_demo',app_id:'app_fixture',app_name:'出行助手',source:'browser',status:'ended',
  started_at:time(3),ready_at:time(4),ended_at:time(30),duration_seconds:27,app_version:34,
  end_reason:'client_closed',model:'cascade',user_username:'demo',can_read_messages:true,
  parameters:{asr:'Paraformer',llm:'Qwen3-32B',tts:'Qwen3-TTS',speaker:'Vivian',temperature:0,
    max_tokens:1024,overlap:'barge_in_on_speech',detection:'semantic_vad',modalities:['audio','text']}}
const messages=[
  ['帮我查一下明天杭州的天气，适合去西湖骑车吗？','明天杭州多云，气温 8 到 15°C，偏北风 2 级。午后比较暖和，建议下午 1 点到 3 点去骑车，傍晚记得加件外套。'],
  ['那西湖附近的空气质量怎么样？','西湖附近目前的空气质量指数是 42，等级为优，适合户外活动。明天出发前可以再查一次实时数据。'],
  ['附近有共享单车吗？','暂时没查到实时车辆分布。你可以打开单车应用，在地图上查看附近的可用车辆。']
].flatMap(([input,answer],i)=>[
  {id:'u'+i,role:'user',observed_at:time(5+i*10),content:input},
  {id:'r'+i,role:'assistant',observed_at:time(6+i*10),content:answer}
])
const traces=[0,1,2].map(i=>({id:'r'+i,input_ref:'u'+i,origin:'asr',started_at:time(5+i*10),ended_at:time(9+i*10),
  status:'completed',ttft_ms:624+i,ttfa_ms:908+i,endpoint_to_audio_ms:966+i,input_tokens:595,output_tokens:48,
  token_source:'native_stage',stages:{0:{omni_observed_submit_ms:0,omni_observed_first_ms:25,omni_observed_finish_ms:45}},trace_detail:{native_requests:[],gateway:{
    input_ms:0,endpoint_ms:null,response_created_ms:58,first_text_ms:624+i,first_audio_ms:908+i,response_end_ms:4312}}}))
const tools=['get_weather','find_station','get_air_quality','find_bikes'].map((tool_name,i)=>({
  tool_name,id:'call'+i,response_ref:['r0','r1','r1','r2'][i],server_id:'weather-service',started_at:time(5),
  status:i===3?'tool_error':'completed',queue_ms:8,execution_ms:176,total_ms:184
}))

async function fixture(page:Page){
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'demo',username:'demo',role:'admin',status:'active'}}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{session_history_scope:'issuer',apps:[],platform_apps:[],
    start:'2026-12-22',end:'2026-12-22',rows:[detail],total:1,hours:[],sessions:1,browser_sessions:1,sdk_sessions:0,closed_duration_seconds:27}}))
  const root='**/api/me/sessions/ses_demo'
  await page.route(root,r=>r.fulfill({json:detail}))
  await page.route(root+'/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:true,items:traces,total:3}}))
  await page.route(root+'/messages?*',r=>r.fulfill({json:{items:messages,total:6}}))
  await page.route(root+'/mcp-calls?*',r=>r.fulfill({json:{items:tools,total:4}}))
  const asrReads:string[]=[]
  await page.route(root+'/asr-calls?*',r=>{
    asrReads.push(r.request().url())
    return r.fulfill({json:{items:[],total:0}})
  })
  return asrReads
}

for(const mobile of [false,true])test.describe(mobile?'触屏':'鼠标',()=>{
  test.use({viewport:mobile?{width:390,height:844}:{width:1440,height:920},hasTouch:mobile})
  for(const drawer of [true,false])for(const theme of ['light','dark'])test('对话消息、悬停信息与独立性能 '+(drawer?'抽屉':'页面')+' · '+theme,async({page,context})=>{
    await context.grantPermissions(['clipboard-read','clipboard-write'])
    const asrReads=await fixture(page)
    await page.goto(drawer?'/dashboard':'/sessions/ses_demo')
    if(theme==='dark')await page.getByLabel('切换主题').click()
    if(drawer)await page.getByRole('button',{name:'详情',exact:true}).click()
    const chat=page.locator('.sessionChat')
    await expect(chat.locator('.historyBubble')).toHaveCount(6)
    await expect(chat.getByText('ASR 识别记录',{exact:true})).toHaveCount(0)
    await expect(chat.locator('.historyTurn')).toHaveCount(3)
    await expect(chat.locator('.historyTurn').nth(1)).toHaveCSS('border-top-width','0px')
    await expect(chat.locator('.historyHeading')).toHaveCSS('border-bottom-width','1px')
    await expect(chat.locator('.historyTurn > .title').filter({hasText:/第\s*\d+\s*轮/})).toHaveCount(0)
    await expect(chat.locator('.historyTurn > .title small')).toHaveCount(3)
    if(drawer||mobile)await page.locator('.sessionBrief summary').click()
    await expect(page.locator('.sessionParameters:visible')).toContainText('Vivian')
    await expect(page.locator('.sessionParameters:visible dd').filter({hasText:/^0$/})).toBeVisible()
    if(drawer||mobile)await page.locator('.sessionBrief summary').click()
    const reply=chat.locator('.historyResponse').nth(1)
    await expect(reply.locator('summary')).toHaveCount(2)
    await expect(reply).toContainText('get_air_quality')
    const bubble=reply.locator('.historyBubble'),info=reply.locator('.historyFootnote')
    await expect(reply.locator('time')).toHaveCSS('opacity','0')
    if(mobile)await bubble.tap()
    else await bubble.hover()
    await expect(reply.locator('time')).toHaveCSS('opacity','1')
    await expect(info).toContainText('首字 625 ms')
    await expect(reply.locator('time')).toHaveAttribute('datetime',time(16))
    const perf=info.getByRole('button',{name:'性能详情'})
    await expect(perf).toHaveText('')
    await expect(perf).toHaveAttribute('title','整轮性能')
    await expect(perf.locator('svg')).toHaveCount(1)
    await expect(perf.locator('svg')).toBeVisible()
    await expect(info).toContainText('首音 909 ms')
    if(mobile)await perf.tap()
    else await perf.press('Enter')
    const panel=page.locator('.sessionPerformance')
    await expect(info.locator('button[aria-label="性能详情"]')).toHaveAttribute('aria-expanded','true')
    await expect(panel).toContainText('625')
    await expect(panel.locator('.perfRequest')).toHaveCount(1)
    await expect(panel.locator('.historyChart')).toHaveCount(0)
    await expect(panel.locator('.perfTools')).toContainText('find_station')
    await expect(panel.locator('.perfTools')).toContainText('get_air_quality')
    await expect(panel).not.toContainText('浏览器首播')
    await expect(panel.getByText('关联 ID',{exact:true})).toHaveCount(0)
    const input=panel.getByRole('region',{name:'输入关联标识',exact:true}).locator('.traceId').filter({has:page.getByText('输入关联 ID',{exact:true})})
    await expect(input.locator('code')).toHaveText('input_u1')
    await expect(panel.locator('details.perfGateway')).toHaveCount(1)
    await expect(panel.locator('details[open]')).toHaveCount(0)
    await input.getByRole('button',{name:'复制输入关联 ID'}).press('Enter')
    await expect(input.getByRole('status')).toHaveText('已复制')
    expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe('u1')
    await expect(panel.getByText('Token 来源',{exact:true})).toHaveCount(0)
    await expect(panel.getByText('响应关联 ID',{exact:true})).toBeVisible()
    await expect(panel.getByText('语音识别（ASR）',{exact:true})).toBeVisible()
    expect(asrReads).toEqual([])
    await expect(panel.getByRole('button',{name:'下一轮'})).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    await page.keyboard.press('Escape')
    await expect(panel).toHaveCount(0)
    await expect(perf).toBeFocused()
    if(drawer){
      await page.keyboard.press('Escape')
      await expect(page.getByRole('button',{name:'详情',exact:true})).toBeFocused()
    }
  })
})

test('同一输入的多个响应不重复用户气泡，分页后按 ID 绑定工具',async({page})=>{
  await fixture(page)
  const root='**/api/me/sessions/ses_demo'
  const responsePages:string[]=[]
  await page.route(root+'/responses?*',r=>{
    responsePages.push(new URL(r.request().url()).searchParams.get('page')??'')
    const first=r.request().url().endsWith('page=1')
    return r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:true,total:2,
      items:first?[traces[0]]:[{...traces[1],input_ref:'u0'}]}})
  })
  const groupReads:string[]=[]
  await page.route(root+'/history-round?*',r=>{
    const url=new URL(r.request().url());groupReads.push(url.search)
    return r.fulfill({json:{group_id:'input:u0',complete:true,responses:[traces[0],{...traces[1],input_ref:'u0'}],
      messages:[messages[0],messages[1],messages[3]],calls:tools.slice(0,3)}})
  })
  await page.route(root+'/messages?*',r=>r.fulfill({json:{items:[messages[0],messages[1],messages[3]],total:3}}))
  await page.goto('/sessions/ses_demo')
  await expect(page.getByText('首字 624 ms')).toBeVisible()
  await expect(page.getByText('整轮指标待加载')).toHaveCount(0)
  expect(groupReads.length).toBeGreaterThan(0)
  expect(responsePages).toEqual(['1'])
  await page.getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance')
  await expect(panel.locator('.perfRequest')).toHaveCount(2)
  await expect(panel.locator('.historyChart')).toHaveCount(0)
  // Tool name and status are separate labels in the approved independent
  // detail section. Assert exact per-response rows, not a concatenated label.
  const first=panel.getByRole('region',{name:'请求 1',exact:true}).getByRole('region',{name:'工具调用'})
  const second=panel.getByRole('region',{name:'请求 2',exact:true}).getByRole('region',{name:'工具调用'})
  await expect(first.locator('.sessionTool')).toHaveCount(1)
  await expect(second.locator('.sessionTool')).toHaveCount(2)
  for(const [section,name] of [[first,'get_weather'],[second,'find_station'],[second,'get_air_quality']] as const){
    const summary=section.locator('.sessionTool summary').filter({has:page.getByText(name,{exact:true})})
    await expect(summary).toHaveCount(1)
    await expect(summary.getByText('成功',{exact:true})).toBeVisible()
  }
  await expect(first.getByText('find_station',{exact:true})).toHaveCount(0)
  await expect(first.getByText('get_air_quality',{exact:true})).toHaveCount(0)
  await expect(second.getByText('get_weather',{exact:true})).toHaveCount(0)
  await page.keyboard.press('Escape')
  await page.getByRole('button',{name:'加载更多'}).click()
  await expect.poll(()=>responsePages).toEqual(['1','2'])
  const chat=page.locator('.sessionChat')
  await expect(chat.locator('.historyMessage.right')).toHaveCount(1)
  await expect(chat.locator('.historyResponse')).toHaveCount(1)
  await expect(chat.locator('.historyFootnote')).toHaveCount(1)
  await expect(chat.locator('.historyResponse').last().locator('summary')).toHaveCount(3)
  await expect(chat.getByText('未关联回复的调用')).toBeVisible()
  await expect(chat.locator('.historyResponse').getByText('find_bikes')).toHaveCount(0)
})

test('服务端明确限制正文时不请求正文，保留性能入口及键盘焦点',async({page})=>{
  await fixture(page)
  const reads:string[]=[]
  page.on('request',request=>{if(request.url().includes('/messages?'))reads.push(request.url())})
  await page.route('**/api/me/sessions/ses_demo',r=>r.fulfill({json:{...detail,can_read_messages:false,parameters:null}}))
  await page.goto('/sessions/ses_demo')
  await expect(page.getByText(/对话正文不可见/)).toBeVisible()
  const answer=page.locator('.historyResponse').first()
  await answer.locator('.historyBubble').focus()
  await page.keyboard.press('Tab')
  await expect(answer.locator('.historyFootnote')).toHaveCSS('opacity','1')
  await page.keyboard.press('Enter')
  await expect(page.locator('.sessionPerformance')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(answer.getByRole('button')).toBeFocused()
  expect(reads).toEqual([])
})


for(const profile of ['cascade',null] as const){
  test(`历史兼容瀑布图不跨流水线套用编号 · ${profile??'未知流水线'}`,async({page})=>{
    await fixture(page)
    const base={omni_observed_submit_ms:12,omni_observed_first_ms:16,omni_observed_finish_ms:20}
    await page.route('**/api/me/sessions/ses_demo/responses?*',r=>r.fulfill({json:{
      model:profile,trace_enabled:true,mcp_trace_enabled:false,total:1,items:[{
        ...traces[0],stages:{'1':base,'2':base,'5':base}}]}}))
    await page.goto('/sessions/ses_demo')
    const reply=page.locator('.historyResponse').first()
    await reply.locator('.historyBubble').hover()
    await reply.getByRole('button',{name:'性能详情'}).click()
    const legend=page.locator('.sessionPerformance .perfLegend')
    const stage=(id:number)=>legend.locator(`[data-stage-id="${id}"]`)
    await expect(stage(1).locator('b')).toHaveText(profile==='cascade'?'响应判定（Judge）':'Stage 1')
    await expect(stage(2).locator('b')).toHaveText(profile==='cascade'?'LLM':'Stage 2')
    await expect(stage(5).locator('b')).toHaveText(profile==='cascade'?'API 语音合成':'Stage 5')
    await expect(stage(1).locator('b')).toHaveAttribute('title','Stage 1')
    await expect(stage(5).locator('.perfDuration')).toHaveText('8 ms')
    await stage(5).locator('summary').press('Enter')
    await expect(stage(5)).toContainText('提交 12 ms · 首输出 16 ms · 完成 20 ms · 耗时 8 ms')
  })
}

test('两批工具、已取消续答、忽略后的文字和未关联回复独立计时',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  await fixture(page)
  const root='**/api/me/sessions/ses_demo'
  const rows=traces.map((trace,i)=>({...trace,input_ref:'u0',status:i===2?'cancelled':'completed',
    ttft_ms:i===2?1607:null,ttfa_ms:i===2?1998:null,trace_detail:{native_requests:i===0?[{request_ref:'a'.repeat(64),stages:trace.stages},{request_ref:'b'.repeat(64),stages:trace.stages}]:i===2?[{request_ref:'c'.repeat(64),stages:trace.stages}]:[],gateway:{
      input_ms:200,response_created_ms:[200,1200,1700][i],response_end_ms:[700,1500,8500][i]}}}))
  const typed={...traces[0],id:'typed',input_ref:'new',origin:'text',started_at:time(34),ttfa_ms:null}
  const orphan={...traces[0],id:'unknown',input_ref:null,started_at:time(14)}
  const records=[messages[0],messages[5],{id:'ignored',role:'user',observed_at:time(31),content:'嗯',ignored_judge:{duration_ms:72}},
    {id:'new',role:'user',observed_at:time(33),content:'下一问'}]
  await page.route(root+'/responses?*',r=>r.fulfill({json:{model:'cascade',mcp_trace_enabled:true,total:5,items:[typed,orphan,...rows.reverse()]}}))
  await page.route(root+'/messages?*',r=>r.fulfill({json:{items:records,total:4}}))
  await page.route(root+'/mcp-calls?*',r=>r.fulfill({json:{total:3,items:tools.slice(0,3).map((c,i)=>({...c,
    response_ref:i<2?'r0':'r1',started_at:i<2?time(5):time(15)}))}}))
  await page.goto('/sessions/ses_demo')
  const turn=page.locator('.historyTurn').first()
  await expect(turn.locator('.historySpeaker')).toHaveCount(2)
  await expect(turn.locator('.sessionTool')).toHaveCount(3)
  await expect(turn.locator('.historyFootnote')).toHaveCount(1)
  await turn.getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance')
  await expect(panel).toContainText('第 1 轮')
  await expect(panel.getByText('整轮性能瀑布图',{exact:true})).toHaveCount(0)
  await expect(panel.locator('.historyChart')).toHaveCount(0)
  await expect(panel.locator('.perfRequest')).toHaveCount(3)
  const ids=panel.getByRole('region',{name:'输入关联标识',exact:true})
  await expect(panel.getByText('关联 ID',{exact:true})).toHaveCount(0)
  const responses=panel.locator('.perfRequest > .traceId')
  await expect(responses.locator('code')).toHaveText(['res_r0','res_r1','res_r2'])
  for(const [i,expected] of [['res_r0'],['res_r1'],['res_r2']].entries())
    await expect(panel.getByRole('region',{name:'请求 '+(i+1),exact:true}).locator(':scope > .traceId code')).toHaveText(expected)
  await expect(panel.getByRole('button',{name:'复制原生请求 ID'})).toHaveCount(0)
  await expect(panel.locator('.traceId')).toHaveCount(7)
  await expect(panel.locator('.perfNativeId:not([open])')).toHaveCount(3)
  await expect(panel.locator('details.perfGateway')).toHaveCount(3)
  await expect(panel.locator('details.perfStage')).toHaveCount(4)
  await expect(panel.locator('details[open]')).toHaveCount(0)
  for(const id of ['r0','r1','r2']){
    await responses.filter({has:page.locator('code[title="'+id+'"]')}).getByRole('button',{name:'复制响应关联 ID'}).press('Enter')
    expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(id)
  }
  const request1=panel.getByRole('region',{name:'请求 1',exact:true})
  const request2=panel.getByRole('region',{name:'请求 2',exact:true})
  await request1.locator('.perfGateway summary').click()
  await expect(request1.getByRole('region',{name:'工具调用'})).toBeVisible()
  await expect(request1.getByText('get_weather',{exact:true})).toBeVisible()
  await request2.locator('.perfGateway summary').click()
  await expect(request2.getByText('get_air_quality',{exact:true})).toBeVisible()
  await expect(panel.locator('.sessionMetrics b')).toHaveText(['1.607 s','1.998 s','8.3 s'])
  await panel.getByRole('button',{name:'下一轮'}).click()
  await expect(panel).toContainText('第 2 轮')
  await expect(panel).toContainText('已忽略')
  await expect(panel).toContainText('72 ms')
  await expect(panel.locator('.sessionMetrics')).toHaveCount(0)
  await expect(panel.getByRole('button',{name:'复制输入关联 ID'})).toBeVisible()
  await expect(panel.getByRole('button',{name:'复制响应关联 ID'})).toHaveCount(0)
  await panel.getByRole('button',{name:'下一轮'}).click()
  await expect(panel).toContainText('第 3 轮')
  await panel.locator('.perfGateway summary').click()
  await expect(panel).toContainText('文字提交')
  await expect(panel.locator('.sessionMetrics b').nth(1)).toHaveText('—')
  await expect(panel).not.toContainText('get_weather')
  await expect(panel.getByRole('button',{name:'下一轮'})).toBeDisabled()
})

test('中途打断的工具保留原轮次，迟到记录不污染下一轮',async({page})=>{
  await fixture(page)
  const root='**/api/me/sessions/ses_demo'
  const start={...traces[0],ttft_ms:null,ttfa_ms:null,trace_detail:{native_requests:[],gateway:{
    input_ms:0,response_created_ms:100,response_end_ms:450}}}
  await page.route(root+'/responses?*',r=>r.fulfill({json:{model:'cascade',mcp_trace_enabled:true,total:2,items:[traces[1],start]}}))
  await page.route(root+'/messages?*',r=>r.fulfill({json:{items:[messages[0],messages[2],messages[3]],total:3}}))
  await page.route(root+'/mcp-calls?*',r=>r.fulfill({json:{total:1,items:[{...tools[0],started_at:time(6),status:'cancelled'}]}}))
  await page.goto('/sessions/ses_demo')
  const turn=page.locator('.historyTurn').first()
  await expect(turn).toContainText('工具调用已打断')
  await expect(turn.locator('.historyBubble')).toHaveCount(1)
  await turn.getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance')
  await expect(panel.locator('.sessionMetrics b')).toHaveText(['—','—','1.284 s'])
  await panel.getByRole('button',{name:'下一轮'}).click()
  await expect(panel).toContainText('第 2 轮')
  await expect(panel).not.toContainText('get_weather')
  await expect(panel.locator('.sessionMetrics b').first()).toHaveText('625 ms')
})


for(const scenario of ['local','api','missing','text'] as const)test('精简整轮性能：ASR 独立观测与缺测 · '+scenario,async({page})=>{
  await fixture(page)
  const root='**/api/me/sessions/ses_demo'
  const observed={omni_observed_submit_ms:0,omni_observed_first_ms:410,omni_observed_finish_ms:410}
  const stages=scenario==='local'?{'0':observed}:scenario==='api'?{'0':{...observed,omni_api_asr_completed:true,omni_api_asr_total_ms:598,omni_observed_first_ms:598,omni_observed_finish_ms:598}}:{}
  await page.route(root+'/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:false,total:1,items:[{
    ...traces[0],origin:scenario==='text'?'text':'asr',stages:{},trace_detail:{
      native_requests:scenario==='missing'?[]:[{request_ref:'a'.repeat(64),stages}],
      native_requests_truncated:false,gateway:{input_ms:0,endpoint_ms:null,response_created_ms:10,first_text_ms:624,first_audio_ms:908,response_end_ms:4312}}}]}}))
  await page.goto('/sessions/ses_demo')
  await page.locator('.historyResponse').first().getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance')
  await expect(panel.locator('.sessionMetrics b')).toHaveText(['624 ms','908 ms','4.312 s'])
  await expect(panel.getByText('整轮首包',{exact:true})).toHaveCount(0)
  await expect(panel.locator('.perfGateway')).not.toHaveAttribute('open','')
  const stage=panel.locator('.perfStage[data-stage-id="0"]')
  if(scenario==='local'||scenario==='api'){
    await expect(stage.locator('b')).toHaveText(scenario==='api'?'语音识别（API ASR）':'语音识别（ASR）')
    await expect(stage.locator('.perfDuration')).toHaveText(scenario==='api'?'598 ms':'410 ms')
    await stage.locator('summary').press('Enter')
    await expect(stage.locator('.perfStageTimes')).toBeVisible()
  }else{
    await expect(stage).toHaveCount(0)
    await expect(panel.getByText('语音识别耗时 —（未上报）',{exact:true})).toHaveCount(scenario==='missing'?1:0)
  }
  await page.setViewportSize({width:320,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})


test('整轮相对零点：负偏移有真实锚点，完全在零点前/缺测不补画',()=>{
  expect(visibleInterval(-69,25417)).toEqual([0,25348])
  expect(visibleInterval(0,1846)).toEqual([0,1846])
  expect(visibleInterval(100,25)).toEqual([100,125])
  expect(visibleInterval(-70,20)).toBeNull()
  expect(visibleInterval(null,120)).toBeNull()
  expect(visibleInterval(-69,null)).toBeNull()
})

for(const remote of [false,true])test('语义预检与取消回复正确绘制，独立原生请求 · '+(remote?'API ASR':'本地 ASR'),async({page})=>{
  await fixture(page)
  const root='**/api/me/sessions/ses_demo'
  const observed=(duration:number)=>({omni_observed_submit_ms:0,omni_observed_finish_ms:duration})
  const stages={'0':{...observed(63.55),...(remote?{omni_api_asr_completed:true,omni_api_asr_total_ms:63.55}:{})}}
  const judge={'1':observed(36.55)},llm={'2':{...observed(630.45),omni_llm_output_tokens:42}}
  const cancelled={...traces[0],status:'cancelled',ttft_ms:86,ttfa_ms:205,trace_detail:{native_requests:[],
    gateway:{endpoint_ms:0,input_ms:71,response_created_ms:2,first_text_ms:157,first_audio_ms:275,response_end_ms:25419}}}
  const accepted={...traces[1],ttft_ms:60,ttfa_ms:186,trace_detail:{native_requests:[
    {request_ref:'a'.repeat(64),stages},{request_ref:'b'.repeat(64),stages:judge},{request_ref:'c'.repeat(64),stages:llm}],
    gateway:{endpoint_ms:0,input_ms:248,response_created_ms:248,first_text_ms:308,first_audio_ms:434,response_end_ms:2094}}}
  const unknown={...traces[2],ttft_ms:null,ttfa_ms:null,trace_detail:{native_requests:[],
    gateway:{endpoint_ms:0,input_ms:null,response_created_ms:2,first_text_ms:null,first_audio_ms:null,response_end_ms:1200}}}
  await page.route(root+'/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:false,total:3,items:[cancelled,accepted,unknown]}}))
  await page.route(root+'/mcp-calls?*',r=>r.fulfill({json:{items:[],total:0}}))
  await page.goto('/sessions/ses_demo')
  await page.locator('.historyResponse').first().getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance')
  await expect(panel.locator('.sessionMetrics b')).toHaveText(['86 ms','205 ms','25.348 s'])
  await expect(panel.locator('.historyChart')).toHaveCount(0)
  await panel.locator('.perfGateway summary').click()
  await expect(panel.locator('.perfGatewayEvents').getByText('25.417 s',{exact:true})).toBeVisible()
  await panel.getByRole('button',{name:'下一轮'}).click()
  await expect(panel.locator('.sessionMetrics b')).toHaveText(['60 ms','186 ms','1.846 s'])
  await panel.locator('.perfGateway summary').click()
  await expect(panel.locator('.perfGatewayEvents').getByText('1.846 s',{exact:true})).toBeVisible()
  const native=panel.getByRole('region',{name:'原生请求 Trace'})
  await expect(native.locator('figure')).toHaveCount(3)
  await expect(native.locator('.perfStage[data-stage-id="0"] b')).toHaveText(remote?'语音识别（API ASR）':'语音识别（ASR）')
  await expect(native.locator('.perfStage[data-stage-id="0"] .perfDuration')).toHaveText('63.55 ms')
  await expect(native.locator('.perfStage[data-stage-id="1"] .perfDuration')).toHaveText('36.55 ms')
  await expect(native.locator('.perfStage[data-stage-id="2"] .perfDuration')).toHaveText('630.45 ms')
  await expect(panel.getByText('语音识别耗时 —（未上报）',{exact:true})).toHaveCount(0)
  await expect(panel.getByRole('button',{name:'复制原生请求 ID'})).toHaveCount(0)
  await panel.getByRole('button',{name:'下一轮'}).click()
  await panel.locator('.perfGateway summary').click()
  await expect(panel.locator('.perfGatewayEvents').getByText('1.198 s',{exact:true})).toBeVisible()
  const asr=panel.locator('.perfGatewayEvents > div').filter({hasText:'ASR 完成'})
  await expect(asr.locator('dd')).toHaveText('—')
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
})

test('Stage 输入输出仅展开后加载，按原生请求区分，权限与旧记录保持安全',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  await fixture(page)
  const reqA='d'.repeat(64),reqB='e'.repeat(64),reads:string[]=[]
  const detailRoot='**/api/me/sessions/ses_demo'
  const stages={'0':{omni_observed_submit_ms:0,omni_observed_first_ms:20,omni_observed_finish_ms:45},'2':{omni_observed_submit_ms:45,omni_observed_first_ms:80,omni_observed_finish_ms:160}}
  await page.route(detailRoot+'/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:true,total:3,items:traces.map(t=>({...t,
    trace_detail:{...t.trace_detail,native_requests:[{request_ref:reqA,stages},{request_ref:reqB,stages}]}}))}}))
  await page.route(detailRoot+'/stage-io/**',r=>{
    const suffix=new URL(r.request().url()).pathname.split('/stage-io/')[1];reads.push(suffix)
    if(suffix===reqB+'/2')return r.fulfill({status:403,json:{detail:'denied'}})
    if(suffix===reqA+'/0')return r.fulfill({json:{status:'recorded',fields:[{label:'输入',value:'[音频]'},{label:'输出',value:'模拟识别文本'}]}})
    if(suffix===reqA+'/2')return r.fulfill({json:{status:'partial',fields:[{label:'系统提示词',value:'模拟提示词'},{label:'Final Answer',value:'模拟最终回答',truncated:true}]}})
    return r.fulfill({status:404,json:{detail:'missing'}})
  })
  await page.goto('/sessions/ses_demo')
  await page.locator('.historyResponse').first().getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance'),first=panel.locator('.perfResponse').nth(0),second=panel.locator('.perfResponse').nth(1)
  expect(reads).toEqual([])
  await first.locator('.perfStage[data-stage-id="0"] summary').click()
  await expect(first.locator('.stageIO')).toContainText('[音频]')
  await expect(first.locator('.stageIO')).toContainText('模拟识别文本')
  await expect(first.locator('.stageIO').getByRole('button',{name:'复制 输入'})).toHaveCount(0)
  await first.locator('.perfStage[data-stage-id="2"] summary').click()
  await expect(first.locator('.stageIO').last()).toContainText('内容已截断')
  await first.getByRole('button',{name:'放大 Final Answer'}).click()
  const zoom=page.getByRole('dialog',{name:'Final Answer'})
  await expect(zoom).toContainText('模拟最终回答')
  await zoom.getByRole('button',{name:/close|关闭/i}).click()
  await second.locator('.perfStage[data-stage-id="2"] summary').click()
  await expect(second.locator('.stageIO')).toContainText('无内容查看权限')
  await expect(second.locator('.stageIO pre')).toHaveCount(0)
  await second.locator('.perfStage[data-stage-id="0"] summary').click()
  await expect(second.locator('.stageIO').first()).toContainText('未记录 Stage 输入和输出')
  expect(reads).toEqual([reqA+'/0',reqA+'/2',reqB+'/2',reqB+'/0'])
  await first.locator('.perfStage[data-stage-id="2"] summary').click()
  await expect(first.locator('.stageIO pre').filter({hasText:'模拟最终回答'})).toHaveCount(0)
  await expect(panel.getByRole('button',{name:'复制原生请求 ID'})).toHaveCount(0)
  await first.locator('.perfNativeId summary').click()
  const id=first.locator('.perfNativeId .traceId')
  const label=id.locator('b'),button=id.getByRole('button',{name:'复制原生请求 ID'})
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:844})
    // Responsive drawer/page change can remount the diagnostics. Reopen the
    // on-demand disclosure rather than requiring it to stay always visible.
    await expect(first.locator('.perfNativeId summary')).toBeVisible()
    if(await first.locator('.perfNativeId').getAttribute('open')===null)
      await first.locator('.perfNativeId summary').click()
    await expect(button.locator('code')).toHaveText('native_'+'d'.repeat(12))
    await expect(button.locator('svg')).toHaveCount(0)
    const [a,b]=await Promise.all([label.boundingBox(),button.boundingBox()])
    expect(a&&b&&Math.abs(a.y+a.height/2-b.y-b.height/2)<24).toBeTruthy()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
  }
  await button.press('Enter')
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(reqA)
})

test('工具请求中仅提交的 Code2Wav 折叠为诊断，未知路由不猜名称',async({page})=>{
  await fixture(page)
  const values={'2':{omni_observed_submit_ms:0,omni_observed_first_ms:5,omni_observed_finish_ms:10},
    '4':{omni_observed_submit_ms:1}}
  await page.route('**/api/me/sessions/ses_demo/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:true,total:1,
    items:[{...traces[0],stages:values}]}}))
  await page.goto('/sessions/ses_demo')
  await page.getByRole('button',{name:'性能详情'}).first().click()
  const panel=page.locator('.sessionPerformance')
  await expect(panel.locator('[data-stage-id="4"]')).toHaveCount(0)
  await panel.getByText('未观测到输出的 Stage（1）').click()
  await expect(panel).toContainText('Code2Wav · 已提交 1 ms · 未观测到输出或完成，耗时 —')
})

test('请求内工具调用正文按需读取、隔离、拒绝和旧记录处理',async({page})=>{
  await fixture(page)
  const reads:string[]=[]
  await page.route('**/api/me/sessions/ses_demo/tool-io/*',r=>{
    const id=new URL(r.request().url()).pathname.split('/').pop()!
    reads.push(id)
    if(id==='call2')return r.fulfill({status:403,json:{detail:'denied'}})
    if(id==='call3')return r.fulfill({status:404,json:{detail:'missing'}})
    return r.fulfill({json:{status:'partial',fields:[{label:'输入',value:'{"city":"杭州"}'},{label:'输出',value:'本调用结果',truncated:true}]}})
  })
  await page.goto('/sessions/ses_demo')
  const buttons=page.locator('.historyResponse').getByRole('button',{name:'性能详情'})
  await buttons.nth(1).click()
  const panel=page.locator('.sessionPerformance')
  const section=panel.getByRole('region',{name:'工具调用'})
  await expect(section.locator('.sessionTool')).toHaveCount(2)
  expect(reads).toEqual([])
  await expect(panel.getByRole('region',{name:'请求 1',exact:true}).locator(':scope > .traceId code')).toHaveText('res_r1')
  await expect(panel.getByText('输入关联 ID',{exact:true})).toHaveCSS('font-weight','400')
  await expect(panel.getByText('响应关联 ID',{exact:true})).toHaveCSS('font-weight','400')
  await section.locator('.sessionTool summary').first().click()
  await expect(section.locator('.stageIO')).toContainText('本调用结果')
  await expect(section.locator('.stageIO')).toContainText('内容已截断')
  await section.locator('.sessionTool summary').first().click()
  await expect(section.locator('.stageIO')).toHaveCount(0)
  await section.locator('.sessionTool summary').last().click()
  await expect(section.locator('.stageIO')).toContainText('无内容查看权限')
  await expect(section.locator('.stageIO pre')).toHaveCount(0)
  expect(reads).toEqual(['call1','call2'])
  await panel.getByRole('button',{name:'下一轮'}).click()
  await panel.locator('.perfTools .sessionTool summary').click()
  await expect(panel.locator('.stageIO')).toContainText('未记录 工具 输入和输出')
  expect(reads).toEqual(['call1','call2','call3'])
})
