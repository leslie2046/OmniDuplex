import { test, expect } from '@playwright/test'

test('快速接入可复制同源 Python 示例，未绑定 API 级联不可调用',async({page,context})=>{
  const app={id:'local',name:'测试应用',enabled:true,model:'cascade-local',version:1}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:'user',name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app,{...app,id:'api',model:'cascade-api'}]}))
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  await page.goto('/#apps/local')
  const snippet=page.getByLabel('Python 接入示例')
  await expect(snippet).toContainText('ws://127.0.0.1:4173/v1/realtime?model=cascade-local')
  await expect(snippet).toContainText('os.environ["OMNIDUPLEX_API_KEY"]')
  await expect(snippet).toContainText('response.done')
  for(const width of [1440,1000,390]){
    await page.setViewportSize({width,height:width===390?844:920})
    for(let i=0;i<2;i++){
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
      await page.getByLabel('切换主题').click()
    }
  }
  await page.getByRole('button',{name:'复制示例'}).press('Enter')
  await expect(page.getByText('已复制')).toBeVisible()
  const copied=await page.evaluate(()=>navigator.clipboard.readText())
  const displayed=(await snippet.textContent())??''
  expect(copied.replaceAll('\r\n','\n')).toBe(displayed.replaceAll('\r\n','\n'))
  await page.goto('/#apps/api')
  await expect(page.getByText('请先在模型配置中绑定可用的外部语言模型。')).toBeVisible()
  await expect(snippet).toHaveCount(0)
  await expect(page.getByText('复制示例')).toHaveCount(0)
})
