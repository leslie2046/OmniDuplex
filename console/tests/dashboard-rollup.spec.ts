import {expect,test,type Page} from '@playwright/test'

const a={id:'app_browser',name:'浏览器应用',owner:'本人',owned:true}
const b={id:'app_sdk',name:'SDK 应用',owner:'同域成员',owned:false}
const catalog=[{id:a.id,name:a.name},{id:b.id,name:b.name}]
const stamp=new Date().toISOString()
const row=(app:typeof a)=>({id:'session_'+app.id,app_id:app.id,app_name:app.name,owner:app.owner,owned:app.owned,
  source:app.owned?'browser':'sdk',status:'ended',started_at:stamp,ended_at:stamp,duration_seconds:12})

async function fixture(page:Page,role:'admin'|'user',empty=false){
  let next:URLSearchParams|null=null
  await page.route('**/api/me',r=>r.fulfill({json:{user:{id:1,name:'演示',username:'demo',role,status:'active'},csrf:'test'}}))
  await page.route('**/api/me/dashboard?*',r=>{
    const p=new URL(r.request().url()).searchParams
    next=p
    const apps=empty?[]:role==='admin'?[a,b]:[a]
    const app=p.get('app_id'), details=p.get('detail_app_id')
    const rows=[a,b].filter(x=>!details||x.id===details).map(row)
    return r.fulfill({json:{session_history_scope:"issuer",platform_apps:catalog,apps,start:stamp.slice(0,10),end:stamp.slice(0,10),
      sessions:app==='removed'?0:app?1:2,browser_sessions:app===b.id||app==='removed'?0:1,
      sdk_sessions:app===a.id||app==='removed'?0:1,closed_duration_seconds:24,hours:[],rows,total:rows.length}})
  })
  return ()=>next
}

for(const role of ['admin','user'] as const)test('平台汇总和明细共享同域目录，仍各自筛选 · '+role,async({page})=>{
  const request=await fixture(page,role)
  await page.goto('/dashboard')
  await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
  const aggregate=page.getByRole('combobox',{name:'筛选平台用量应用'})
  await aggregate.press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText('SDK 应用',{exact:true}).click()
  await expect(page.getByRole('img',{name:/浏览器 0 次，SDK 1 次/})).toBeVisible()
  expect(request()?.get('app_id')).toBe(b.id)
  expect(request()?.get('detail_app_id')).toBeNull()
  await expect(page.getByRole('heading',{name:'平台会话记录'})).toBeVisible()
  const personal=page.getByRole('combobox',{name:'筛选会话记录应用'})
  await personal.press('ArrowDown')
  const menu=page.locator('.ant-select-dropdown:visible')
  await expect(menu.getByText('SDK 应用',{exact:true})).toHaveCount(1)
  await menu.getByText(/浏览器应用/).click()
  await expect.poll(()=>request()?.get('detail_app_id')).toBe(a.id)
  expect(request()?.get('app_id')).toBe(b.id)
  await expect(page.getByRole('img',{name:/浏览器 0 次，SDK 1 次/})).toBeVisible()
})

test('有平台汇总但无本人应用仍显示首次使用，空样本时不画饼',async({page})=>{
  await fixture(page,'user',true)
  await page.goto('/dashboard')
  await expect(page.getByRole('heading',{name:'开始第一次通话'})).toBeVisible()
  await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
  await expect(page.getByText('SDK 应用',{exact:true}).filter({visible:true})).toBeVisible()
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{session_history_scope:'issuer',apps:[],platform_apps:catalog,start:'2026-12-19',end:'2026-12-19',
    sessions:0,browser_sessions:0,sdk_sessions:0,closed_duration_seconds:0,hours:[],rows:[],total:0}}))
  await page.reload()
  await expect(page.getByText('所选时间范围没有可统计的会话')).toBeVisible()
  await expect(page.getByRole('img',{name:/按接入方式统计/})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'开始第一次通话'})).toBeVisible()
})


test('旧 API 不会把个人统计误标为平台汇总',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:2,name:'用户',role:'user',status:'active'},auto_approve:false}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{apps:[],start:'2026-12-19',end:'2026-12-19',
    sessions:42,browser_sessions:20,sdk_sessions:22,closed_duration_seconds:0,hours:[],rows:[],total:0}}))
  await page.goto('/dashboard')
  await expect(page.getByText('当前 Console API 版本不支持平台汇总，请同步更新 Console API 和 Web。')).toBeVisible()
  await expect(page.getByRole('heading',{name:'用量分布'})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'我的应用会话'})).toBeVisible()
})


test('已支持平台汇总的旧 API 不会误标同域会话明细',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{apps:[a],platform_apps:catalog,start:'2026-12-19',end:'2026-12-19',
    sessions:2,browser_sessions:1,sdk_sessions:1,closed_duration_seconds:0,hours:[],rows:[row(a)],total:1}}))
  await page.goto('/dashboard')
  await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
  await expect(page.getByRole('heading',{name:'我的应用会话'})).toBeVisible()
  await expect(page.getByText('当前 Console API 版本未提供平台会话记录；请同步更新 Console API 和 Web。')).toBeVisible()
  const filter=page.getByRole('combobox',{name:'筛选会话记录应用'})
  await filter.press('ArrowDown')
  await expect(page.locator('.ant-select-dropdown:visible').getByText('SDK 应用',{exact:true})).toHaveCount(0)
})
