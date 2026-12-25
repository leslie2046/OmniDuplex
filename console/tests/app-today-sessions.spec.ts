import {expect,test} from '@playwright/test'

test('应用卡片中间展示真实今日活跃用户，不加默认组徽标，区分零和不可用',async({page})=>{
  const app={id:'app_live',name:'有会话',owner_id:3,creator:'演示',enabled:true,model:'cascade',version:1,active_keys:2,mcp_tool_count:4}
  const requests:string[]=[]
  page.on('request',r=>requests.push(new URL(r.url()).pathname))
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:3,username:'测试账号',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[
    {...app,today_sessions:17,today_active_users:7,today_sdk_default_groups:1,today_p50_ttfa_ms:840},
    {...app,id:'app_zero',name:'零会话',today_sessions:0,today_active_users:0,today_sdk_default_groups:0,today_p50_ttfa_ms:0},
    {...app,id:'app_missing',name:'旧版接口'},
    {...app,id:'app_null',name:'统计不可用',today_sessions:null,today_active_users:null,today_p50_ttfa_ms:null},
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
  const users=(name:string)=>facts(name).locator('div').filter({hasText:'今日活跃用户'}).locator('b')
  await expect(users('有会话')).toHaveText('7')
  await expect(users('零会话')).toHaveText('0')
  await expect(users('旧版接口')).toHaveText('—')
  await expect(users('统计不可用')).toHaveText('—')
  await expect(facts('有会话').locator(':scope > div > small')).toHaveText(['今日会话','今日活跃用户','P50 首音'])
  await expect(facts('有会话').locator('b')).toHaveText(['17','7','840 ms'])
  const p50=(name:string)=>facts(name).locator(':scope > div').filter({hasText:'P50 首音'}).locator('b')
  await expect(p50('有会话')).toHaveText('840 ms')
  await expect(p50('零会话')).toHaveText('0 ms')
  await expect(p50('旧版接口')).toHaveText('—')
  await expect(p50('统计不可用')).toHaveText('—')
  await expect(p50('有会话').locator('small')).toHaveCSS('font-weight','400')
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:920})
    for(let theme=0;theme<2;theme++){
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
      await expect(facts('有会话')).not.toContainText(/含默认用户|有效密钥/)
      await page.getByRole('button',{name:'切换主题'}).click()
    }
  }
  await page.getByRole('textbox',{name:'搜索应用'}).fill('app_zero')
  await expect(sessions('零会话')).toHaveText('0')
  await expect(sessions('有会话')).toHaveCount(0)
  expect(requests.filter(path=>/\/monitor\/?$|\/session-usage\/?$/.test(path))).toEqual([])
})
