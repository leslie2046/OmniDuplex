import {expect,test} from '@playwright/test'
import {modelSchema} from './config-fixture'

for(const width of [1440,390])test('应用详情草稿与密钥删除 · '+width,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  const app={id:'demo',name:'语音助手',enabled:true,model:'cascade-local',version:1,active_keys:1}
  let deleted=false
  const key={id:'key_demo',name:'集成测试',prefix:'od_demo',status:'active',created_at:'2026-01-01T00:00:00Z'}
  await modelSchema(page)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true}}}))
  await page.route('**/api/me/apps/demo/mcp',r=>r.fulfill({json:{version:1,executor_enabled:true,tools:[{id:'time',server:'Time',name:'当前时间',available:true,selected:false}]}}))
  await page.route('**/api/me/apps/demo/keys',r=>r.fulfill({json:deleted?[]:[key]}))
  await page.route('**/api/me/apps/demo/keys/key_demo',r=>{
    expect(r.request().method()).toBe('DELETE')
    deleted=true
    return r.fulfill({status:204})
  })
  await page.goto('/apps/demo/defaults')
  await expect(page.getByLabel('系统提示词')).toBeVisible()
  await page.getByLabel('系统提示词').fill('跨页草稿')
  for(const tab of ['工具','模型配置','会话配置','API 密钥']){
    await page.getByRole('link',{name:tab,exact:true}).click()
    if(tab==='工具'){
      await page.getByRole('switch',{name:'当前时间'}).click()
      await expect(page.getByText('工具选择')).toHaveCount(0)
    }
    if(tab==='模型配置'){
      await page.getByRole('button',{name:'设置语言模型参数'}).click()
      await expect(page.getByRole('switch',{name:'自定义温度'})).toBeVisible()
      await page.keyboard.press('Escape')
    }
    if(tab==='会话配置')await expect(page.getByLabel('系统提示词')).toHaveValue('跨页草稿')
    await page.getByLabel('切换主题').click()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  }
  await page.getByRole('button',{name:/^删\s*除$/}).click()
  await expect(page.getByRole('dialog')).toContainText('立即失效')
  await page.getByRole('button',{name:'删除密钥'}).click()
  await expect(page.getByText('尚未创建密钥')).toBeVisible()
  await expect(page.getByRole('button',{name:'保存配置'})).toBeVisible()
})
