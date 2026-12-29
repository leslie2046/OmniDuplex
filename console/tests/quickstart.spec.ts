import { test, expect } from '@playwright/test'

test('应用列表可按 App ID 搜索，快速接入可复制同源地址',async({page,context})=>{
  const app={id:'app_local',name:'测试应用',owner_id:'user',enabled:true,model:'cascade',version:1}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:'user',name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app,
    {...app,id:'app_api',name:'API 语音应用',tts_model_id:'tts_demo'},
    {...app,id:'app_e2e',name:'端到端应用',model:'minicpm-o'}]}))
  await page.route('**/api/me/apps/available-api-tts-models*',route=>route.fulfill({json:[
    {id:'tts_demo',provider_name:'vLLM',model_id:'qwen3-tts'}]}))
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const expectResponsiveLayout=async()=>{
    for(const width of [1440,1000,390]){
      await page.setViewportSize({width,height:width===390?844:920})
      for(let i=0;i<2;i++){
        expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
        await page.getByLabel('切换主题').click()
      }
    }
  }
  await page.goto('/apps')
  await expect(page.getByRole('link',{name:'端到端应用'})).toBeVisible()
  await expect(page.getByText(app.id,{exact:true})).toHaveCount(0)
  await expectResponsiveLayout()
  await page.getByRole('textbox',{name:'搜索应用'}).fill(app.id)
  await expect(page.getByRole('link',{name:'端到端应用'})).toHaveCount(0)
  await page.getByRole('link',{name:'测试应用'}).click()
  await expect(page.getByRole('region',{name:'应用信息'}).getByText(app.id,{exact:true})).toBeVisible()
  await expect(page.getByText('本地TTS/型号未上报',{exact:true})).toBeVisible()
  await expect(page.getByRole('link',{name:'管理密钥'})).toHaveAttribute('href','/apps/app_local/keys')
  await expect(page.getByRole('link',{name:'查看接入文档'})).toHaveAttribute('href','/guide/app_local')
  await expect(page.getByRole('button',{name:/^(Python|Node\.js|复制示例)$/})).toHaveCount(0)
  await expect(page.locator('pre')).toHaveCount(0)
  const address='ws://127.0.0.1:4173/v1/realtime?model=cascade&protocol=od-v2'
  await expect(page.getByText(address,{exact:true})).toBeVisible()
  await expectResponsiveLayout()
  await page.getByRole('button',{name:'复制地址'}).press('Enter')
  await expect(page.getByText('已复制')).toBeVisible()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(address)
  await page.goto('/apps/app_api')
  await expect(page.getByText('vLLM / qwen3-tts',{exact:true})).toBeVisible()
  await page.goto('/apps/app_e2e')
  await expect(page.getByText(/model=minicpm-o&protocol=od-v2/)).toBeVisible()
  await expect(page.getByRole('button',{name:'复制地址'})).toBeVisible()
})
