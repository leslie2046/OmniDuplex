import { expect,test } from '@playwright/test'

test('API 级联创建应用绑定模型并显示接入示例',async({page})=>{
  const apps:Record<string,unknown>[]=[]
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[
    {id:'pm_first',model_id:'qwen-demo',alias:'Qwen Demo',provider_name:'Internal'}
  ]}))
  await page.route('**/api/me/apps',route=>{
    if(route.request().method()==='POST'){
      const data=route.request().postDataJSON()
      expect(data).toMatchObject({name:'API Demo',model:'cascade-api',provider_model_id:'pm_first'})
      const app={...data,id:'app_demo',version:1,enabled:true,active_keys:0}
      apps.push(app)
      return route.fulfill({status:201,json:app})
    }
    return route.fulfill({json:apps})
  })
  await page.goto('/apps/create')
  await page.getByRole('textbox',{name:'应用名称'}).fill('API Demo')
  await page.locator('.ant-select[aria-label="推理模式"]').getByText('本地级联',{exact:true}).click()
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('API 级联',{exact:true}).click()
  await expect(page.getByRole('button',{name:'创建应用',exact:true})).toBeDisabled()
  // Ant Design renders the placeholder behind its actual readonly combobox.
  // Exercise the accessible keyboard interaction instead of clicking covered text.
  const external=page.getByRole('combobox',{name:'外部语言模型',exact:true})
  await expect(external).toBeEnabled()
  await external.press('ArrowDown',{timeout:5000})
  await expect(external).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('Internal / Qwen Demo (qwen-demo)',{exact:true}).click()
  await expect(external).toHaveAttribute('aria-expanded','false')
  await expect(page.getByRole('button',{name:'创建应用',exact:true})).toBeEnabled()
  await page.getByRole('button',{name:'创建应用',exact:true}).click()
  await expect(page).toHaveURL(/\/apps\/app_demo$/)
  await expect(page.getByLabel('Python 接入示例')).toContainText('/v1/realtime?model=cascade-api')
  await page.getByRole('link',{name:'模型配置',exact:true}).click()
  await expect(page).toHaveURL(/\/apps\/app_demo\/model$/)
  await expect(page.getByText('qwen-demo',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'保存模型配置'})).toBeDisabled()
})
