import {expect,test} from '@playwright/test'

test('应用卡片展示各自的今日会话数，区分零与旧 API 缺失',async({page})=>{
  const app={id:'app_live',name:'有会话',owner_id:3,creator:'演示',enabled:true,model:'cascade',version:1,active_keys:2,mcp_tool_count:4}
  const requests:string[]=[]
  page.on('request',r=>requests.push(new URL(r.url()).pathname))
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:3,username:'测试账号',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[
    {...app,today_sessions:17},
    {...app,id:'app_zero',name:'零会话',today_sessions:0},
    {...app,id:'app_missing',name:'旧版接口'},
    {...app,id:'app_null',name:'统计不可用',today_sessions:null},
  ]}))
  await page.route('**/api/me/apps/available-api*-models*',r=>r.fulfill({json:[]}))
  await page.goto('/apps')
  const facts=(name:string)=>page.locator('article.appCard').filter({has:page.getByRole('heading',{name,exact:true})})
    .locator('.appFacts')
  const sessions=(name:string)=>facts(name).locator('div').filter({hasText:'今日会话'}).locator('b')
  await expect(sessions('有会话')).toHaveText('17')
  await expect(sessions('零会话')).toHaveText('0')
  await expect(sessions('旧版接口')).toHaveText('—')
  await expect(sessions('统计不可用')).toHaveText('—')
  await expect(facts('有会话').locator('b')).toHaveText(['17','4','2'])
  await page.getByRole('textbox',{name:'搜索应用'}).fill('app_zero')
  await expect(sessions('零会话')).toHaveText('0')
  await expect(sessions('有会话')).toHaveCount(0)
  expect(requests.filter(path=>/\/monitor\/?$|\/session-usage\/?$/.test(path))).toEqual([])
})
