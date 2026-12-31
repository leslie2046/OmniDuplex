import {expect,test,type Page} from '@playwright/test'

const stamp='2026-12-19T11:00:00Z'
const detail={id:'session_fixture',app_id:'app_fixture',app_name:'语音示例',source:'browser',status:'ended',can_read_messages:false,app_version:1,duration_seconds:60,model:'cascade',
  started_at:stamp,ready_at:null,ended_at:'2026-12-19T11:01:00Z'}
const app={id:'app_fixture',name:'语音示例',owner_id:1,creator:'demo',enabled:true,model:'cascade',version:1,active_keys:1}
const row={...detail,app_version:1,duration_seconds:60,ended_at:detail.ended_at,end_reason:'client_closed'}

async function fixtures(page:Page,role:'user'|'admin'){
  const ranges:string[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:2,name:'成员',role,status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/app_fixture/session-users',r=>r.fulfill({json:[]}))
  await page.route('**/api/me/apps/app_fixture/sessions?*',r=>r.fulfill({json:{total:1,items:[row]}}))
  await page.route('**/api/me/apps/app_fixture/monitor?*',r=>{
    ranges.push(new URL(r.request().url()).searchParams.get('days')??'')
    return r.fulfill({json:{app_id:app.id,start:'2026-12-18',end:'2026-12-19',sessions:3,active_users:1,turns:4,closed_duration_seconds:90,
      hours:[{hour:stamp,sessions:3,completed_sessions:1,turns:4}]}})
  })
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{session_history_scope:'issuer',apps:[],
    platform_apps:[{id:app.id,name:app.name}],start:'2026-12-19',end:'2026-12-19',sessions:1,
    closed_duration_seconds:60,browser_sessions:1,sdk_sessions:0,hours:[],total:1,
    rows:[{...detail,owner:'',owned:false,duration_seconds:60}]}}))
  await page.route('**/api/me/sessions/session_fixture',r=>r.fulfill({json:detail}))
  await page.route('**/api/me/sessions/not-found',r=>r.fulfill({status:404,json:{detail:'session_missing'}}))
  await page.route('**/api/me/sessions/session_fixture/responses?*',r=>r.fulfill({json:{model:'cascade',
    trace_enabled:true,mcp_trace_enabled:false,ready_at:null,total:0,items:[]}}))
  return ranges
}

test('D-09 两个会话抽屉无需跳转，独立详情仍支持深链接刷新和返回',async({page})=>{
  await fixtures(page,'user')
  await page.goto('/dashboard')
  await page.getByRole('button',{name:'详情',exact:true}).click()
  await expect(page.getByRole('dialog',{name:'会话详情'}).getByRole('heading',{name:'对话记录'})).toBeVisible()
  await expect(page.getByText('打开详情页')).toHaveCount(0)
  await page.goto('/sessions/session_fixture')
  await expect(page).toHaveURL('/sessions/session_fixture')
  await expect(page.getByRole('heading',{name:'连接事件'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'对话记录'})).toBeVisible()
  await page.reload()
  await expect(page.getByText('这次连接未记录参数快照。').last()).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL('/dashboard')
  await page.goto('/apps/app_fixture/logs')
  await page.getByRole('button',{name:'详情',exact:true}).click()
  await expect(page.getByRole('dialog',{name:'会话详情'}).getByRole('heading',{name:'对话记录'})).toBeVisible()
  await expect(page.getByText('打开详情页')).toHaveCount(0)
  await page.goto('/sessions/session_fixture?from=app')
  await expect(page).toHaveURL('/sessions/session_fixture?from=app')
  await expect(page.getByRole('link',{name:'返回应用日志'})).toHaveAttribute('href','/apps/app_fixture/logs')
  await page.goto('/sessions/not-found')
  await expect(page.getByText('会话不存在、无权访问或暂时无法读取')).toBeVisible()
  await expect(page.getByRole('heading',{name:'对话记录'})).toHaveCount(0)
})

test('D-19 应用监测按小时统计，日志无图表',async({page})=>{
  const ranges=await fixtures(page,'user')
  await page.goto('/apps/app_fixture/logs')
  await expect(page.getByRole('link',{name:'监测'})).toBeVisible()
  await expect(page.locator('canvas')).toHaveCount(0)
  expect(ranges).toEqual([])
  await page.getByRole('link',{name:'监测'}).click()
  await expect(page.getByRole('region',{name:'活跃用户数'})).toContainText('1 人')
  await expect(page.locator('canvas')).toHaveCount(2)
  for(const days of [7,30]){
    await page.getByRole('combobox',{name:'统计时间范围'}).focus()
    await page.keyboard.press('ArrowDown')
    await page.locator('.ant-select-dropdown:visible').getByText('近 '+days+' 天').click()
    await expect.poll(()=>ranges.at(-1)).toBe(String(days))
  }
  await page.getByRole('button',{name:/刷\s*新/}).last().click()
  await expect.poll(()=>ranges).toEqual(['1','7','30','30'])
})

for(const role of ['user','admin'] as const)test('D-56 通知只转告警中心，保留角色边界 · '+role,async({page})=>{
  await fixtures(page,role)
  let alertsRequests=0
  await page.route('**/api/admin/inference/alerts',r=>{
    alertsRequests++
    return r.fulfill({json:{engine:{status:'running',last_success:stamp,observations:0},active:[],events:[]}})
  })
  await page.goto('/dashboard')
  await page.getByRole('link',{name:'通知',exact:true}).click()
  await expect(page).toHaveURL('/alerts')
  if(role==='user'){
    await expect(page.getByText('需要管理员权限')).toBeVisible()
    expect(alertsRequests).toBe(0)
  }else{
    await expect(page.getByRole('heading',{name:'告警中心'})).toBeVisible()
    await expect(page.getByText('查看当前故障、历史告警及通知投递记录。')).toHaveCount(0)
    await expect.poll(()=>alertsRequests).toBe(1)
  }
})

for(const [width,theme] of [[1440,'light'],[390,'dark']] as const){
  test('仪表盘和应用日志整行打开会话抽屉，保持来源和键盘焦点 · '+width+' '+theme,async({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    await fixtures(page,'user')
    let detailReads=0,messagesReads=0
    page.on('request',r=>{
      const path=new URL(r.url()).pathname
      if(path==='/api/me/sessions/session_fixture')detailReads++
      if(path==='/api/me/sessions/session_fixture/messages')messagesReads++
    })
    for(const [index,path] of ['/dashboard','/apps/app_fixture/logs'].entries()){
      await page.goto(path)
      const row=page.locator('.od-detail-row:visible')
      const details=row.getByRole('button',{name:'详情',exact:true})
      await expect(details).toHaveAttribute('aria-haspopup','dialog')
      await expect(row).toHaveCSS('cursor','pointer')
      const code=row.locator('code')
      await code.evaluate(element=>window.getSelection()?.selectAllChildren(element))
      // Exercise the handler in the same selection state; real pointer events can clear it on down.
      await code.dispatchEvent('click')
      expect(detailReads).toBe(index*2)
      await code.evaluate(()=>window.getSelection()?.removeAllRanges())
      await code.click()
      const dialog=page.getByRole('dialog',{name:'会话详情'})
      await expect(dialog).toBeVisible()
      await expect(dialog.locator('.sessionId code')).toHaveText('ses_session_fixt')
      await expect(dialog.locator('.sessionId code')).toHaveAttribute('title','session_fixture')
      await expect(page).toHaveURL(path)
      await expect(dialog.getByRole('link',{name:'查看应用日志'})).toHaveCount(index===0?1:0)
      await page.keyboard.press('Escape')
      await expect(dialog).toHaveCount(0)
      await expect(details).toBeFocused()
      await details.press('Enter')
      await expect(dialog).toBeVisible()
      await expect.poll(()=>detailReads).toBe((index+1)*2)
      await page.keyboard.press('Escape')
      await expect(details).toBeFocused()
    }
    expect(messagesReads).toBe(0)
  })
}
