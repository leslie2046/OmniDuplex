import {expect,test,type Page} from '@playwright/test'

const stamp='2026-12-19T11:00:00Z'
const detail={id:'session_fixture',app_id:'app_fixture',app_name:'语音示例',source:'browser',status:'ended',
  started_at:stamp,ready_at:null,ended_at:'2026-12-19T11:01:00Z'}
const app={id:'app_fixture',name:'语音示例',owner_id:1,creator:'demo',enabled:true,model:'cascade-local',version:1,active_keys:1}
const row={...detail,app_version:1,duration_seconds:60,ended_at:detail.ended_at,end_reason:'client_closed'}

async function fixtures(page:Page,role:'user'|'admin'){
  const ranges:string[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:2,name:'成员',role,status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/app_fixture/sessions?*',r=>r.fulfill({json:{total:1,items:[row]}}))
  await page.route('**/api/me/apps/app_fixture/session-usage?*',r=>{
    ranges.push(new URL(r.request().url()).searchParams.get('days')??'')
    return r.fulfill({json:{app_id:app.id,start:'2026-12-18',end:'2026-12-19',buckets:[
      {day:'2026-12-18',browser:3,sdk:1},{day:'2026-12-19',browser:2,sdk:0}
    ]}})
  })
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{session_history_scope:'issuer',apps:[],
    platform_apps:[{id:app.id,name:app.name}],start:'2026-12-19',end:'2026-12-19',sessions:1,
    closed_duration_seconds:60,browser_sessions:1,sdk_sessions:0,hours:[],total:1,
    rows:[{...detail,owner:'',owned:false,duration_seconds:60}]}}))
  await page.route('**/api/me/sessions/session_fixture',r=>r.fulfill({json:detail}))
  await page.route('**/api/me/sessions/not-found',r=>r.fulfill({status:404,json:{detail:'session_missing'}}))
  await page.route('**/api/me/sessions/session_fixture/responses?*',r=>r.fulfill({json:{model:'cascade-local',
    trace_enabled:true,mcp_trace_enabled:false,ready_at:null,total:0,items:[]}}))
  return ranges
}

test('D-09 从仪表盘和应用抽屉打开独立详情，深链接刷新和返回都正常',async({page})=>{
  await fixtures(page,'user')
  await page.goto('/dashboard')
  await page.getByRole('button',{name:'详情',exact:true}).click()
  await page.getByRole('dialog',{name:'会话详情'}).getByRole('link',{name:'打开详情页'}).click()
  await expect(page).toHaveURL('/sessions/session_fixture')
  await expect(page.getByRole('heading',{name:'连接事件'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'响应性能'})).toBeVisible()
  await page.reload()
  await expect(page.getByText('未记录',{exact:true})).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL('/dashboard')
  await page.goto('/apps/app_fixture/logs')
  await page.getByRole('button',{name:'详情',exact:true}).click()
  await page.getByRole('dialog',{name:'会话详情'}).getByRole('link',{name:'打开详情页'}).click()
  await expect(page).toHaveURL('/sessions/session_fixture?from=app')
  await expect(page.getByRole('link',{name:'返回会话记录'})).toHaveAttribute('href','/apps/app_fixture/logs')
  await page.goto('/sessions/not-found')
  await expect(page.getByText('会话不存在、无权访问或暂时无法读取')).toBeVisible()
  await expect(page.getByRole('heading',{name:'响应性能'})).toHaveCount(0)
})

test('D-19 使用当前应用趋势接口与 UTC 范围，独立于明细渠道筛选',async({page})=>{
  const ranges=await fixtures(page,'user')
  await page.goto('/apps/app_fixture/logs')
  const trend=page.getByRole('region',{name:'当前应用趋势'})
  await expect(trend.getByRole('img',{name:'浏览器会话趋势'})).toBeVisible()
  await expect(trend.getByRole('img',{name:'SDK 会话趋势'})).toBeVisible()
  const days=trend.getByRole('combobox',{name:'趋势时间范围'})
  await days.press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText('近 30 天').click()
  await expect.poll(()=>ranges.join(',')).toBe('7,30')
  await page.getByRole('combobox',{name:'接入方式',exact:true}).press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText('SDK',{exact:true}).click()
  expect(ranges).toEqual(['7','30'])
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),{timeout:3000}).toBe(true)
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
    await expect.poll(()=>alertsRequests).toBe(1)
  }
})
