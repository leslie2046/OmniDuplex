import { expect,test } from '@playwright/test'
import type { ApiResponse } from '../src/api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
const admin={id:1,name:'管理员',role:'admin',status:'active',version:1}
const names=['硅基流动','DeepSeek','Xinference','vLLM','千问','MiniMax']

test('仅允许配置预置供应商，通过数据库保存连接和 API Key',async({page})=>{
  let catalog:Catalog={providers:[],connections:[]}
  let writes=0
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[]}))
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>{
    if(route.request().method()==='POST'){
      writes++
      expect(route.request().postDataJSON()).toEqual({name:'vLLM',base_url:'http://router:8099/v1',api_key:'test-provider-secret',enabled:true})
      const provider:Catalog['providers'][number]={name:'vLLM',base_url:'http://router:8099/v1',enabled:true,id:'pv_saved',version:1,configured:true,has_api_key:true,models:[]}
      catalog={...catalog,providers:[provider]}
      return route.fulfill({status:201,json:provider})
    }
    return route.fulfill({json:catalog})
  })
  await page.goto('/providers')
  const rail=page.locator('.providerRail')
  for(const name of names)await expect(rail.getByRole('button',{name:new RegExp(name,'i')})).toBeVisible()
  await expect(rail.getByRole('button')).toHaveCount(6)
  await expect(page.getByRole('button',{name:'添加供应商',exact:true})).toHaveCount(0)
  await rail.getByRole('button',{name:/vLLM/i}).click()
  await expect(page.getByRole('button',{name:'添加模型',exact:true})).toBeDisabled()
  await expect(page.getByRole('button',{name:'批量导入',exact:true})).toBeDisabled()
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'连接配置'})
  await expect(dialog.getByRole('textbox',{name:'服务器 URL'})).toHaveValue('http://127.0.0.1:8000/v1')
  await expect(dialog.getByRole('textbox',{name:'供应商名称'})).toHaveAttribute('readonly','')
  await expect(dialog.getByLabel('服务端连接')).toHaveCount(0)
  await dialog.getByRole('textbox',{name:'服务器 URL'}).fill('http://router:8099/v1')
  await dialog.getByLabel('API Key',{exact:true}).fill('test-provider-secret')
  expect(writes).toBe(0)
  // Ant Design can insert whitespace between two Chinese characters.
  const save=dialog.getByRole('button',{name:/^保\s*存$/})
  await expect(save).toBeEnabled()
  await save.click()
  await expect(page.getByRole('button',{name:'添加模型',exact:true})).toBeEnabled()
  await expect(page.getByRole('button',{name:'批量导入',exact:true})).toBeEnabled()
  await expect(rail.getByRole('button')).toHaveCount(6)
  await expect(rail.getByRole('button',{name:/vLLM/i})).toContainText('已启用')
  expect(writes).toBe(1)
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await expect(dialog.getByLabel('API Key',{exact:true})).toHaveValue('')
  await expect(dialog.getByLabel('API Key',{exact:true})).toHaveAttribute('placeholder','已保存 · 留空保留原密钥')
  await expect(dialog.getByRole('button',{name:'删除供应商',exact:true})).toHaveCount(0)
})

test('仅显示固定供应商，保留已存在预置配置并支持别名搜索',async({page})=>{
  const catalog:Catalog={connections:[],providers:[
    {id:'pv_custom',name:'Private Router',base_url:'https://router.example/v1',connection_ref:null,enabled:false,configured:false,has_api_key:false,version:5,models:[]},
    {id:'pv_qwen',name:'Qwen',base_url:'https://private.example/v1',connection_ref:null,enabled:false,configured:false,has_api_key:false,version:3,models:[]}
  ]}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>route.fulfill({json:catalog}))
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[]}))
  await page.goto('/providers')
  const rail=page.locator('.providerRail')
  await expect(rail.getByRole('button')).toHaveCount(6)
  await expect(rail.getByRole('button',{name:/Private Router/})).toHaveCount(0)
  await rail.getByRole('button',{name:/Qwen/i}).click()
  await expect(page.locator('.providerFacts')).toContainText('https://private.example/v1')
  await page.getByRole('textbox',{name:'搜索供应商、模型或别名'}).fill('siliconflow')
  await expect(rail.getByRole('button')).toHaveCount(1)
  await expect(rail.getByRole('button',{name:/硅基流动/})).toBeVisible()
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await expect(page.getByRole('dialog').getByRole('textbox',{name:'服务器 URL'})).toHaveValue('https://api.siliconflow.cn/v1')
})

test('供应商显示网关实际可绑定模型，而不是所有登记的 LLM',async({page})=>{
  const catalog:Catalog={connections:[],providers:[
    {id:'pv_local',name:'vLLM',base_url:'http://router/v1',connection_ref:null,enabled:true,configured:true,has_api_key:false,version:1,models:[
      {id:'m_ready',alias:'Ready model',model_id:'ready',kind:'llm',enabled:true,version:1},
      {id:'m_pending',alias:'Pending model',model_id:'pending',kind:'llm',enabled:true,version:1}
    ]}
  ]}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>route.fulfill({json:catalog}))
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[
    {id:'m_ready',alias:'Ready model',model_id:'ready',provider_name:'vLLM'}
  ]}))
  await page.goto('/providers')
  await page.locator('.providerRail').getByRole('button',{name:/vLLM/i}).click()
  await expect(page.getByRole('row').filter({hasText:'Ready model'}).getByText('可绑定',{exact:true})).toBeVisible()
  await expect(page.getByRole('row').filter({hasText:'Pending model'}).getByText('不可绑定',{exact:true})).toBeVisible()
  await expect(page.locator('.providerFacts').getByText('1',{exact:true})).toBeVisible()
})
