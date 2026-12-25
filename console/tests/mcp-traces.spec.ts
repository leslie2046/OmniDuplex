import { expect,test } from '@playwright/test'

const user={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null}
const stamp=new Date().toISOString()
const day=stamp.slice(0,10)
const session={id:'ses_observed',app_id:'voice',app_name:'语音应用',owner:'管理员',owned:true,
  source:'sdk',status:'ended',started_at:stamp,ended_at:stamp,duration_seconds:10}
const dashboard={apps:[{id:'voice',name:'语音应用',owner:'管理员',owned:true}],start:day,end:day,
  sessions:1,closed_duration_seconds:10,browser_sessions:0,sdk_sessions:1,hours:[],rows:[session],total:1}
const response={id:'a'.repeat(64),input_ref:null,origin:null,started_at:stamp,ended_at:stamp,status:'completed',
  ttft_ms:null,ttfa_ms:null,endpoint_to_audio_ms:null,browser_packet_to_playback_ms:37,browser_asr_to_playback_ms:537,browser_endpoint_to_playback_ms:737,input_tokens:null,output_tokens:null,token_source:null,stages:{}}
const call={id:'b'.repeat(32),response_ref:response.id,tool_name:'test__lookup',server_id:'server_1',tool_id:'tool_1',
  started_at:stamp,ended_at:stamp,status:'completed',queue_ms:25,execution_ms:100,total_ms:125}

test('会话详情展示平台 MCP 历史跨度与响应关联',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user,auto_approve:false}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:dashboard}))
  await page.route('**/api/me/sessions/ses_observed',r=>r.fulfill({json:session}))
  await page.route('**/api/me/sessions/ses_observed/responses?*',r=>r.fulfill({json:{
    model:'cascade',trace_enabled:true,mcp_trace_enabled:true,ready_at:stamp,total:1,items:[response]}}))
  let calls=0
  await page.route('**/api/me/sessions/ses_observed/mcp-calls?*',r=>{
    calls++
    return r.fulfill({json:{trace_enabled:true,total:2,items:[call,{...call,id:'c'.repeat(32),
      tool_name:'test__other',status:'pending',ended_at:null,queue_ms:null,execution_ms:null,total_ms:null}]}})
  })
  await page.goto('/dashboard')
  await page.getByRole('button',{name:'详情',exact:true}).click()
  const drawer=page.getByRole('dialog',{name:'会话详情'})
  const region=drawer.locator('.sessionCalls')
  await expect(region.getByText('test__lookup',{exact:true})).toBeVisible()
  await expect(region.getByText('test__other',{exact:true})).toBeVisible()
  await expect(region.getByText('未记录结束')).toBeVisible()
  const row=region.locator('details').filter({hasText:'test__lookup'})
  await row.locator('summary').click()
  await expect(row.getByText('25 ms',{exact:true})).toBeVisible()
  await expect(row.getByText('100 ms',{exact:true})).toBeVisible()
  await expect(row.locator('dl').getByText('125 ms',{exact:true})).toBeVisible()
  await expect(row.locator('code[title="'+response.id+'"]')).toHaveText('res_'+'a'.repeat(12))
  await expect(row.locator('code[title="'+call.id+'"]')).toHaveText('req_'+'b'.repeat(12))
  await row.getByRole('button',{name:'复制请求 ID'}).click()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(call.id)
  await row.getByRole('button',{name:'复制关联响应 ID'}).click()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(response.id)
  await expect(drawer.locator('.historyResponse .historyBubble')).toHaveCount(0)
  await drawer.getByRole('button',{name:'性能详情'}).click()
  await expect(drawer.locator('.sessionPerformance')).toBeVisible()
  const performance=drawer.locator('.sessionPerformance')
  await expect(performance).not.toContainText(/首播|537 ms/)
  // No input association is not a missing response association: the two
  // real tool rows belong to this response, without inventing an input.
  await expect(performance.getByText('缺少可靠输入标识',{exact:false})).toBeVisible()
  await expect(performance.getByText('输入关联 ID',{exact:true})).toHaveCount(0)
  const request=performance.getByRole('region',{name:'请求 1',exact:true})
  await expect(request.locator(':scope > .traceId code')).toHaveText('res_'+'a'.repeat(12))
  const toolRows=request.getByRole('region',{name:'工具调用'}).locator('.sessionTool')
  await expect(toolRows).toHaveCount(2)
  await expect(toolRows.nth(0).locator('summary').getByText('test__lookup',{exact:true})).toBeVisible()
  await expect(toolRows.nth(0).locator('summary').getByText('成功',{exact:true})).toBeVisible()
  await expect(toolRows.nth(1).locator('summary').getByText('test__other',{exact:true})).toBeVisible()
  await expect(toolRows.nth(1).locator('summary').getByText('未记录结束',{exact:true})).toBeVisible()
  await expect(request.locator('.stageIO')).toHaveCount(0)
  await drawer.getByRole('button',{name:'关闭性能详情'}).click()
  await page.setViewportSize({width:390,height:844})
  await expect(row.getByText('100 ms',{exact:true})).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  const before=calls
  await drawer.getByRole('button',{name:'刷新',exact:true}).click()
  await expect.poll(()=>calls).toBeGreaterThan(before)
})

test('历史未启用平台 MCP 采集的会话不请求或展示调用记录',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user,auto_approve:false}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:dashboard}))
  await page.route('**/api/me/sessions/ses_observed',r=>r.fulfill({json:session}))
  await page.route('**/api/me/sessions/ses_observed/responses?*',r=>r.fulfill({json:{
    model:'cascade',trace_enabled:false,mcp_trace_enabled:false,ready_at:null,total:0,items:[]}}))
  let calls=0
  await page.route('**/api/me/sessions/ses_observed/mcp-calls?*',r=>{
    calls++
    return r.fulfill({json:{trace_enabled:false,total:0,items:[]}})
  })
  await page.goto('/dashboard')
  await page.getByRole('button',{name:'详情',exact:true}).click()
  const drawer=page.getByRole('dialog',{name:'会话详情'})
  await expect(drawer.getByText('此历史连接未启用性能采集',{exact:true})).toBeVisible()
  await expect(drawer.getByRole('region',{name:'平台 MCP 调用记录'})).toHaveCount(0)
  expect(calls).toBe(0)
})
