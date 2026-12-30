import {expect,test} from '@playwright/test'

for(const theme of ['light','dark'])for(const tokenSource of ['native_stage','response_usage',null])test('数据库内部 Trace 分离网关和多个原生请求，保留ID和计数 · '+theme+' '+tokenSource,async({page,context})=>{
  const stamp=new Date().toISOString(),day=stamp.slice(0,10),rid='a'.repeat(64)
  const ref1='b'.repeat(64),ref2='c'.repeat(64)
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const user={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null,auth_source:'oidc'}
  await page.route('**/api/me',r=>r.fulfill({json:{user,csrf:'test',auto_approve:false,site_name:'OmniDuplex'}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{apps:[{id:'voice',name:'语音应用',owner:'管理员',owned:true}],
    start:day,end:day,sessions:1,closed_duration_seconds:10,browser_sessions:1,sdk_sessions:0,hours:[],total:1,rows:[
      {id:'ses_observed',app_id:'voice',app_name:'语音应用',owner:'管理员',owned:true,source:'browser',status:'ended',
       started_at:stamp,ended_at:stamp,duration_seconds:10}]}}))
  await page.route('**/api/me/sessions/ses_observed',r=>r.fulfill({json:{id:'ses_observed',app_id:'voice',app_name:'语音应用',source:'browser',status:'ended',started_at:stamp,ended_at:stamp}}))
  await page.route('**/api/me/sessions/ses_observed/responses?*',r=>r.fulfill({json:{
    model:'cascade',trace_enabled:true,mcp_trace_enabled:true,ready_at:stamp,total:1,items:[
      {id:rid,input_ref:null,origin:'asr',started_at:stamp,ended_at:stamp,status:'completed',ttft_ms:200,ttfa_ms:400,
       endpoint_to_audio_ms:600,input_tokens:tokenSource?618:null,output_tokens:tokenSource?5:null,token_source:tokenSource,stages:{},trace_detail:{
         gateway:{input_ms:200,endpoint_ms:0,response_created_ms:300,first_text_ms:400,first_audio_ms:600,response_end_ms:1000},
         native_requests:[{request_ref:ref1,stages:{'0':{omni_observed_submit_ms:0,omni_observed_first_ms:12,omni_observed_finish_ms:100}}},
          {request_ref:ref2,stages:{'0':{omni_observed_submit_ms:0,omni_observed_first_ms:40,omni_observed_finish_ms:80}}}],
         native_requests_truncated:false}}]}}))
  const filtered:string[]=[]
  await page.route('**/api/me/sessions/ses_observed/mcp-calls?*',r=>{
    const ref=new URL(r.request().url()).searchParams.get('response_ref')
    if(ref)filtered.push(ref)
    return r.fulfill({json:{trace_enabled:true,total:1,items:[{id:'d'.repeat(32),response_ref:rid,
      tool_name:'test__lookup',server_id:'server_1',tool_id:'tool_1',started_at:stamp,ended_at:stamp,
      status:'completed',queue_ms:25,execution_ms:100,total_ms:125}]}})
  })
  await page.goto('/dashboard')
  if(theme==='dark')await page.getByLabel('切换主题').click()
  await page.getByRole('button',{name:'详情',exact:true}).click()
  const drawer=page.getByRole('dialog',{name:'会话详情'})
  await expect(drawer.getByText('test__lookup')).toBeVisible()
  await expect(drawer.locator('.historyResponse .historyBubble')).toHaveCount(0)
  await drawer.getByRole('button',{name:'性能详情'}).click()
  const gateway=drawer.locator('details.perfGateway')
  await expect(gateway).not.toHaveAttribute('open','')
  await expect(gateway.getByText('1,000 ms',{exact:true})).toBeHidden()
  await gateway.locator('summary').press('Enter')
  await expect(gateway.getByText('1,000 ms',{exact:true})).toBeVisible()
  const panel=drawer.locator('.sessionPerformance')
  await expect(panel.getByText('Token 来源',{exact:true})).toHaveCount(0)
  await expect(panel.getByText('输入 / 输出 Token',{exact:true}).locator('xpath=following-sibling::dd[1]')).toHaveText(tokenSource?'618 / 5':'— / —')
  const ids=panel.getByRole('region',{name:'请求 1',exact:true}).locator(':scope > .traceId')
  await expect(panel.getByText('关联 ID',{exact:true})).toHaveCount(0)
  const response=ids
  await expect(response.locator('code')).toHaveText('res_'+'a'.repeat(12))
  await expect(response.locator('code')).toHaveAttribute('title',rid)
  await expect(panel.getByRole('button',{name:'复制输入关联 ID'})).toHaveCount(0)
  await response.getByRole('button',{name:'复制响应关联 ID'}).click()
  await expect(response.getByRole('status')).toHaveText('已复制')
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(rid)
  const native=drawer.getByRole('region',{name:'原生请求 Trace'})
  await expect(panel.locator('.perfRequestMeta').getByText('2 个',{exact:true})).toBeVisible()
  await expect(native.getByText('原生阶段观测不是 GPU 内核执行时间。',{exact:false})).toHaveCount(0)
  const first=native.locator('.perfResponse').nth(0)
  const second=native.locator('.perfResponse').nth(1)
  await expect(first.getByText('原生请求 1 · Stage 瀑布图（独立零点）',{exact:true})).toBeVisible()
  await expect(second.getByText('原生请求 2 · Stage 瀑布图（独立零点）',{exact:true})).toBeVisible()
  await expect(native.getByRole('button',{name:'复制原生请求 ID'})).toHaveCount(0)
  await expect(panel.locator('.traceId')).toHaveCount(3)
  const firstId=first.locator('.perfNativeId')
  const secondId=second.locator('.perfNativeId')
  await expect(ids).toHaveCount(1)
  await firstId.locator('summary').click()
  await secondId.locator('summary').click()
  await expect(firstId.locator('code')).toHaveText('native_'+'b'.repeat(12))
  await expect(firstId.locator('code')).toHaveAttribute('title',ref1)
  await expect(secondId.locator('code')).toHaveText('native_'+'c'.repeat(12))
  await expect(secondId.locator('code')).toHaveAttribute('title',ref2)
  await expect(native.locator('details.perfStage')).toHaveCount(2)
  for(const [section,ref] of [[firstId,ref1],[secondId,ref2]] as const){
    await section.getByRole('button',{name:'复制原生请求 ID'}).press('Enter')
    await expect(section.getByRole('status')).toHaveText('已复制')
    expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(ref)
  }
  await expect(native.getByText('Stage 瀑布图 · 兼容响应汇总',{exact:true})).toHaveCount(0)
  await expect(first.locator('.perfDuration')).toHaveText('100 ms')
  await expect(second.locator('.perfDuration')).toHaveText('80 ms')
  await expect(first.getByText('语音识别（ASR）',{exact:true})).toBeVisible()
  await expect(first.getByText('首输出 12 ms',{exact:false})).toBeHidden()
  await first.locator('.perfStage summary').press('Enter')
  await second.locator('.perfStage summary').click()
  await expect(first.getByText('首输出 12 ms',{exact:false})).toBeVisible()
  await expect(second.getByText('首输出 40 ms',{exact:false})).toBeVisible()
  await expect(native.getByText('各原生请求时钟与网关独立。',{exact:false})).toHaveCount(0)
  expect(filtered).toEqual([])
  await expect(panel.locator('.perfTools')).toContainText('test__lookup')
  await expect(panel.locator('.perfGateway')).not.toContainText('test__lookup')
  await panel.locator('.perfTools .sessionTool summary').click()
  await expect(panel.locator('.perfTools .stageIO')).toContainText('无内容查看权限')
  await page.setViewportSize({width:390,height:844})
  await expect(first.getByRole('img',{name:'各阶段提交、首输出、完成时间'})).toBeVisible()
  await expect(firstId.locator('code')).toBeVisible()
  await expect(secondId.locator('code')).toBeVisible()
  expect(await secondId.locator('code').evaluate(e=>e.scrollWidth<=e.clientWidth)).toBeTruthy()
  await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{throw new Error('clipboard denied')}}}))
  await secondId.getByRole('button',{name:'复制原生请求 ID'}).click()
  await expect(secondId.getByRole('status')).toHaveText('请手动复制')
  await expect(secondId.locator('code')).toHaveText(ref2)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})
