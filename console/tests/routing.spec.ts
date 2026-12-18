import { expect, test } from '@playwright/test'

const admin={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null}
const app={id:'app_demo',name:'演示应用',description:'',enabled:true,model:'cascade-local',version:1,active_keys:0}

test.beforeEach(async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{providers:[],connections:[]}}))
  await page.route('**/api/admin/users?*',r=>r.fulfill({json:{items:[],total:0,pending:0}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/app_demo/keys',r=>r.fulfill({json:[]}))
})

test('History 路由直接访问、无刷新切换、前进后退和刷新',async({page})=>{
  await page.goto('/providers')
  await expect(page.getByRole('heading',{name:'模型供应商',exact:true})).toBeVisible()
  const nav=page.getByRole('navigation',{name:'控制台'})
  await expect(nav.getByRole('link',{name:'模型供应商'})).toHaveAttribute('href','/providers')
  const documents:string[]=[]
  page.on('request',r=>{if(r.isNavigationRequest()&&r.resourceType()==='document')documents.push(r.url())})
  await nav.getByRole('link',{name:'应用',exact:true}).click()
  await expect(page).toHaveURL(/\/apps$/)
  await expect(page.getByRole('heading',{name:'应用',exact:true})).toBeVisible()
  await page.getByRole('link',{name:'创建应用',exact:true}).click()
  await expect(page).toHaveURL(/\/apps\/create$/)
  await expect(page.getByRole('heading',{name:'基本信息'})).toBeVisible()
  await page.getByLabel('应用名称').fill('未保存')
  await page.goBack()
  await expect(page).toHaveURL(/\/apps$/)
  await expect(page.getByRole('heading',{name:'应用',exact:true})).toBeVisible()
  await page.goForward()
  await expect(page).toHaveURL(/\/apps\/create$/)
  await expect(page.getByLabel('应用名称')).toHaveValue('')
  expect(documents).toEqual([])
  await page.reload()
  await expect(page.getByRole('heading',{name:'基本信息'})).toBeVisible()
  await expect(page).toHaveURL(/\/apps\/create$/)
})

test('旧书签转换、嵌套详情导航和刷新',async({page})=>{
  await page.goto('/?source=bookmark#providers')
  await expect(page).toHaveURL(/\/providers\?source=bookmark$/)
  await expect(page.getByRole('heading',{name:'模型供应商',exact:true})).toBeVisible()
  await page.goto('/#apps/app_demo/keys')
  await expect(page).toHaveURL(/\/apps\/app_demo\/keys$/)
  await expect(page.getByRole('heading',{name:'应用密钥'})).toBeVisible()
  await page.getByRole('navigation',{name:'应用详情'}).getByRole('link',{name:'快速接入'}).click()
  await expect(page).toHaveURL(/\/apps\/app_demo$/)
  await expect(page.getByLabel('Python 接入示例')).toBeVisible()
  await page.getByRole('navigation',{name:'应用详情'}).getByRole('link',{name:'API 密钥'}).click()
  await expect(page).toHaveURL(/\/apps\/app_demo\/keys$/)
  await page.reload()
  await expect(page.getByRole('heading',{name:'应用密钥'})).toBeVisible()
})

test('非页面 Hash 不会被转换为 API 或认证路径',async({page})=>{
  await page.goto('/#auth/login')
  await expect(page.getByRole('heading',{name:'用户管理'})).toBeVisible()
  await expect(page).toHaveURL(/\/#auth\/login$/)
})

test('直接访问仍需登录，认证失败回调保持原有行为',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({status:401}))
  await page.route('**/api/branding',r=>r.fulfill({json:{site_name:'OmniDuplex'}}))
  await page.route('**/auth/local/status',r=>r.fulfill({json:{enabled:false}}))
  await page.goto('/providers')
  await expect(page.getByRole('heading',{name:'登录控制台'})).toBeVisible()
  await expect(page.getByRole('link',{name:'通过 SSO 登录'})).toHaveAttribute('href','/auth/login')
  await page.goto('/?auth=expired')
  await expect(page.getByText('登录已过期，请重新登录。')).toBeVisible()
  await expect(page).toHaveURL(/127\.0\.0\.1:4173\/$/)
})
