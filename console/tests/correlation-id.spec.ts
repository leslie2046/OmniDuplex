import {expect,test} from '@playwright/test'
import {correlationLabel} from '../src/correlation-id'
test('ID display only, handles legacy prefixes, missing values, short values, and colliding abbreviated IDs',()=>{
  expect(correlationLabel('ses','ses_'+'a'.repeat(32))).toBe('ses_'+'a'.repeat(12))
  expect(correlationLabel('evt','event_'+'b'.repeat(32))).toBe('evt_'+'b'.repeat(12))
  expect(correlationLabel('res','resp_short')).toBe('res_short')
  expect(correlationLabel('input','short')).toBe('input_short')
  expect(correlationLabel('item','item_x')).toBe('item_x')
  expect(correlationLabel('native',null)).toBe('—')
  expect(correlationLabel('call','call_1')).toBe('call_1')
  expect(correlationLabel('req','x'.repeat(32))).toBe('req_'+'x'.repeat(12))
  const a='a'.repeat(12)+'b'+'c'.repeat(51),b='a'.repeat(12)+'d'+'c'.repeat(51)
  expect(correlationLabel('native',a,[a,b])).toBe('native_'+'a'.repeat(12)+'b')
  expect(correlationLabel('native',b,[a,b])).toBe('native_'+'a'.repeat(12)+'d')
  expect(correlationLabel('res','resp_x',['res_x'])).not.toBe(correlationLabel('res','res_x',['resp_x']))
})

test('session display collision does not alter selection, copy or exact lookup',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const user={id:1,name:'测试用户',role:'admin',status:'active',email:null,version:1,last_login:null}
  const stamp=new Date().toISOString(),day=stamp.slice(0,10)
  const first='ses_'+'a'.repeat(12)+'b'+'c'.repeat(19),second='ses_'+'a'.repeat(12)+'d'+'c'.repeat(19)
  const row={app_id:'voice',app_name:'语音应用',owner:'测试用户',owned:true,source:'sdk',status:'ended',started_at:stamp,ended_at:stamp,duration_seconds:10}
  const rows=[{...row,id:first},{...row,id:second}]
  let exact:string|null=null
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user,auto_approve:false}}))
  await page.route('**/api/me/dashboard?*',r=>{
    exact=new URL(r.request().url()).searchParams.get('q')
    return r.fulfill({json:{apps:[{id:'voice',name:'语音应用',owner:'测试用户',owned:true}],start:day,end:day,
      sessions:rows.length,closed_duration_seconds:20,browser_sessions:0,sdk_sessions:2,hours:[],rows,total:rows.length}})
  })
  await page.route('**/api/me/sessions/'+second,r=>r.fulfill({json:rows[1]}))
  await page.route('**/api/me/sessions/'+second+'/responses?*',r=>r.fulfill({json:{model:'cascade',trace_enabled:false,mcp_trace_enabled:false,ready_at:null,total:0,items:[]}}))
  await page.goto('/dashboard')
  await expect(page.locator('.wide code[title="'+first+'"]')).toHaveText('ses_'+'a'.repeat(12)+'b')
  await expect(page.locator('.wide code[title="'+second+'"]')).toHaveText('ses_'+'a'.repeat(12)+'d')
  await page.getByRole('textbox',{name:'搜索会话 ID 或应用'}).fill(second)
  await expect.poll(()=>exact).toBe(second)
  await page.locator('.wide code[title="'+second+'"]').click()
  const drawer=page.getByRole('dialog',{name:'会话详情'})
  await drawer.getByRole('button',{name:'复制会话 ID'}).click()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(second)
  await page.setViewportSize({width:390,height:844})
  await expect(drawer.locator('.sessionId code')).toHaveAttribute('title',second)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  // Browser clipboard is unavailable: reveal selectable original without
  // changing the routing key or printing a prefixed substitute.
  await page.evaluate(()=>Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:()=>Promise.reject(new Error('denied'))}))
  await drawer.getByRole('button',{name:'复制会话 ID'}).click()
  await expect(drawer.locator('.sessionId code')).toHaveText(second)
})
