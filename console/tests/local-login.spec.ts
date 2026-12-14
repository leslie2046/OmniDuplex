import { expect, test } from '@playwright/test'

test('超级管理员使用独立本地登录入口',async({page})=>{
  let authenticated=false
  await page.route('**/auth/local/status',route=>route.fulfill({json:{enabled:true}}))
  await page.route('**/api/branding',route=>route.fulfill({json:{site_name:'OmniDuplex'}}))
  await page.route('**/api/me',route=>authenticated?route.fulfill({json:{csrf:'test',auto_approve:false,user:{id:1,name:'admin',role:'admin',status:'active',auth_source:'local',email:null,version:1,last_login:null}}}):route.fulfill({status:401}))
  await page.route('**/api/admin/users?*',route=>route.fulfill({json:{items:[],total:0,pending:0}}))
  await page.route('**/auth/local/login',route=>{
    const body=route.request().postDataJSON()
    expect(body.username).toBe('admin')
    if(body.password==='incorrect')return route.fulfill({status:401})
    expect(body.password).toBe('fixture-strong-password')
    authenticated=true
    return route.fulfill({status:204})
  })
  await page.goto('/')
  await expect(page.getByRole('link',{name:'通过 OIDC 登录'})).toBeVisible()
  await page.getByRole('button',{name:'超级管理员登录',exact:true}).click()
  await page.getByLabel('用户名',{exact:true}).fill('admin')
  await page.getByLabel('密码',{exact:true}).fill('incorrect')
  await page.getByRole('button',{name:'登录超级管理员'}).click()
  await expect(page.getByText('用户名或密码错误。')).toBeVisible()
  await expect(page.getByLabel('密码',{exact:true})).toHaveValue('')
  await page.getByLabel('密码',{exact:true}).fill('fixture-strong-password')
  await page.getByRole('button',{name:'登录超级管理员'}).click()
  await expect(page.getByRole('heading',{name:'用户管理'})).toBeVisible()
})

test('超级管理员详情不可禁用或降级',async({page})=>{
  const user={id:1,name:'admin',role:'admin',status:'active',auth_source:'local',email:null,version:1,last_login:null}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',auto_approve:false,user}}))
  await page.route('**/api/admin/users?*',route=>route.fulfill({json:{items:[user],total:1,pending:0}}))
  await page.route('**/api/admin/audit-events?*',route=>route.fulfill({json:[]}))
  await page.goto('/#users')
  await page.getByRole('button',{name:'管理',exact:true}).click()
  const drawer=page.getByRole('dialog',{name:'用户详情'})
  await expect(drawer).toContainText('本地密码')
  await expect(drawer).toContainText('仅部署者可重置凭据')
  await expect(drawer.getByRole('button',{name:'禁用',exact:true})).toHaveCount(0)
  await expect(drawer.getByRole('button',{name:'设为普通用户',exact:true})).toHaveCount(0)
})
