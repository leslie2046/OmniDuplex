import {expect,test} from '@playwright/test'
import {modelSchema} from './config-fixture'

test('同域非创建者可启停、编辑和删除应用，禁用仍阻止建连及签发',async({page})=>{
  let app={id:'shared',name:'共享应用',description:'示例',owner_id:2,creator:'林舟',enabled:true,model:'cascade',version:1,active_keys:1}
  let deleted=false
  const changes:string[]=[]
  await modelSchema(page)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:deleted?[]:[app]}))
  await page.route('**/api/me/apps/shared/defaults',r=>r.fulfill({json:{version:app.version,model:app.model,defaults:{allow_override:true}}}))
  await page.route('**/api/me/apps/shared/keys',r=>r.fulfill({json:[]}))
  await page.route('**/api/me/apps/shared/mcp',r=>r.fulfill({json:{version:1,executor_enabled:false,tools:[]}}))
  await page.route('**/api/me/apps/shared?*',r=>{
    expect(r.request().method()).toBe('DELETE')
    expect(new URL(r.request().url()).searchParams.get('version')).toBe(String(app.version))
    changes.push('delete');deleted=true;return r.fulfill({status:204})
  })
  await page.route('**/api/me/apps/shared',r=>{
    expect(r.request().method()).toBe('PATCH')
    const data=r.request().postDataJSON()
    expect(data.version).toBe(app.version)
    expect(data.owner_id).toBeUndefined()
    changes.push(data.enabled!==app.enabled?(data.enabled?'enable':'disable'):'edit')
    app={...app,...data,version:app.version+1}
    return r.fulfill({json:app})
  })
  await page.goto('/apps/shared')
  const nav=page.getByRole('navigation',{name:'应用详情'})
  const manage=async()=>{await page.getByRole('button',{name:'管理',exact:true}).click();return page.getByRole('dialog',{name:'管理应用 · '+app.name})}
  await expect(page.getByText('创建者 · 林舟',{exact:true})).toBeVisible()
  await expect(nav.getByRole('link',{name:'API 密钥'})).toBeVisible()
  await (await manage()).getByRole('button',{name:'停用应用'}).click()
  await page.getByRole('dialog',{name:'停用应用'}).getByRole('button',{name:'停用应用'}).click()
  await expect(page.getByRole('link',{name:'在线调试'})).toHaveCount(0)
  await nav.getByRole('link',{name:'API 密钥'}).click()
  await expect(page.getByRole('button',{name:'创建密钥'})).toBeDisabled()
  await (await manage()).getByRole('button',{name:'启用应用'}).click()
  await page.getByRole('dialog',{name:'启用应用'}).getByRole('button',{name:'启用应用'}).click()
  await expect(page.getByRole('button',{name:'创建密钥'})).toBeEnabled()
  await (await manage()).getByRole('button',{name:'编辑应用'}).click()
  const edit=page.getByRole('dialog',{name:'编辑应用'})
  await edit.getByRole('textbox',{name:'应用名称'}).fill('共享应用已编辑')
  await edit.getByRole('button',{name:'编辑应用'}).click()
  await expect(page.getByRole('heading',{name:'共享应用已编辑'})).toBeVisible()
  await expect(page.getByText('创建者 · 林舟',{exact:true})).toBeVisible()
  await (await manage()).getByRole('button',{name:'删除应用'}).click()
  await page.getByRole('dialog',{name:'删除应用'}).getByRole('button',{name:'删除应用'}).click()
  await expect(page).toHaveURL('/apps')
  expect(changes).toEqual(['disable','enable','edit','delete'])
})

test('同域非创建者从应用日志读取其他会话正文及 Stage/工具记录',async({page})=>{
  const app={id:'shared',name:'共享应用',owner_id:2,creator:'林舟',enabled:true,model:'cascade',version:1,active_keys:1}
  const time='2026-12-22T03:57:03Z'
  const row={id:'ses_shared',app_id:app.id,app_name:app.name,user_username:'林舟',model:'cascade',source:'browser',status:'ended',started_at:time,ended_at:time,duration_seconds:9,app_version:1,can_read_messages:true}
  const req='d'.repeat(64)
  const reads:string[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/shared/sessions?*',r=>r.fulfill({json:{items:[row],total:1}}))
  await page.route('**/api/me/sessions/ses_shared',r=>r.fulfill({json:row}))
  await page.route('**/api/me/sessions/ses_shared/messages?*',r=>{reads.push('messages');return r.fulfill({json:{items:[{id:'u0',role:'user',observed_at:time,content:'杭州天气怎么样？'},{id:'r0',role:'assistant',observed_at:time,content:'今天多云。'}],total:2}})})
  await page.route('**/api/me/sessions/ses_shared/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:true,mcp_trace_enabled:true,total:1,items:[{id:'r0',input_ref:'u0',origin:'asr',started_at:time,ended_at:time,status:'completed',ttft_ms:200,ttfa_ms:400,trace_detail:{native_requests:[{request_ref:req,stages:{0:{omni_observed_submit_ms:0,omni_observed_first_ms:20,omni_observed_finish_ms:45}}}]}}]}}))
  await page.route('**/api/me/sessions/ses_shared/mcp-calls?*',r=>r.fulfill({json:{items:[{id:'call0',tool_name:'get_weather',response_ref:'r0',server_id:'weather',started_at:time,status:'completed',queue_ms:1,execution_ms:20,total_ms:21}],total:1}}))
  await page.route('**/api/me/sessions/ses_shared/stage-io/**',r=>{reads.push('stage');return r.fulfill({json:{status:'recorded',fields:[{label:'输入',value:'[音频]'},{label:'输出',value:'模拟 ASR 输出'}]}})})
  await page.route('**/api/me/sessions/ses_shared/tool-io/*',r=>{reads.push('tool');return r.fulfill({json:{status:'recorded',fields:[{label:'输入',value:'{"city":"杭州"}'},{label:'输出',value:'模拟工具输出'}]}})})
  await page.goto('/apps/shared/logs')
  await expect(page.getByRole('textbox',{name:'搜索会话 ID 或密钥名称'})).toBeVisible()
  await expect(page.getByRole('row').filter({hasText:'ses_shared'})).toContainText('林舟')
  await expect(page.getByRole('columnheader',{name:'开始时间（UTC+08:00）'})).toBeVisible()
  await expect(page.getByText(/^时间使用/)).toHaveCount(0)
  await page.setViewportSize({width:390,height:844})
  await expect(page.locator('.narrow').getByText('开始时间（UTC+08:00）')).toBeVisible()
  await page.setViewportSize({width:1440,height:920})
  await page.getByRole('button',{name:'详情',exact:true}).click()
  await expect(page.getByText('杭州天气怎么样？',{exact:true})).toBeVisible()
  await expect(page.getByText('今天多云。',{exact:true})).toBeVisible()
  expect(reads).toEqual(['messages'])
  await page.locator('.historyResponse').first().getByRole('button',{name:'性能详情'}).click()
  const panel=page.locator('.sessionPerformance')
  await panel.locator('.perfStage[data-stage-id="0"] summary').click()
  await expect(panel.getByText('模拟 ASR 输出',{exact:true})).toBeVisible()
  await panel.locator('.sessionTool summary').click()
  await expect(panel.getByText('模拟工具输出',{exact:true})).toBeVisible()
  expect(reads).toEqual(['messages','stage','tool'])
})
