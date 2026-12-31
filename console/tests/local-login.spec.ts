import { expect, test, type Page } from '@playwright/test'

const submit=(page:Page)=>page.getByRole('button',{name:'登录',exact:true})
const sso=(page:Page)=>page.getByRole('link',{name:'通过 SSO 登录'})
async function anonymous(page:Page, enabled:boolean){
  await page.route('**/api/me',route=>route.fulfill({status:401}))
  await page.route('**/api/branding',route=>route.fulfill({json:{site_name:'OmniDuplex'}}))
  await page.route('**/auth/local/status',route=>route.fulfill({json:{enabled}}))
}

test('登录首页同时提供本地密码与 SSO，错误后保留用户名',async({page})=>{
  let authenticated=false
  await anonymous(page,true)
  await page.route('**/api/me',route=>authenticated?route.fulfill({json:{csrf:'test',auto_approve:false,user:{id:1,name:'admin',username:'admin',role:'admin',status:'active',auth_source:'local',email:null,version:1,last_login:null}}}):route.fulfill({status:401}))
  await page.route('**/api/me/dashboard?*',route=>route.fulfill({json:{apps:[],rows:[],total:0,session_history_scope:'issuer'}}))
  await page.route('**/auth/local/login',route=>{
    const body=route.request().postDataJSON()
    expect(route.request().method()).toBe('POST')
    expect(body.username).toBe('admin')
    if(body.password==='incorrect')return route.fulfill({status:401})
    expect(body.password).toBe('fixture-strong-password')
    authenticated=true
    return route.fulfill({status:204})
  })
  await page.goto('/')
  await expect(sso(page)).toHaveAttribute('href','/auth/login')
  await expect(page.getByRole('heading',{name:'登录控制台'})).toBeVisible()
  const username=page.getByLabel('用户名',{exact:true}),password=page.getByLabel('密码',{exact:true})
  await username.fill('admin')
  await password.fill('incorrect')
  await expect(password).toHaveAttribute('type','password')
  const reveal=page.getByRole('button',{name:'显示密码'})
  await reveal.focus()
  await page.keyboard.press('Enter')
  await expect(password).toHaveAttribute('type','text')
  await expect(page.getByRole('button',{name:'隐藏密码'})).toHaveAttribute('aria-pressed','true')
  await submit(page).click()
  await expect(page.getByText('用户名或密码错误，请重新输入。')).toBeVisible()
  await expect(username).toHaveValue('admin')
  await expect(password).toHaveValue('')
  await expect(password).toHaveAttribute('type','password')
  await password.fill('fixture-strong-password')
  await password.press('Enter')
  await expect(page.getByRole('heading',{name:'仪表盘'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'会话记录'})).toBeVisible()
  await expect(page.locator('.od-nav [aria-current=page]')).toHaveText('仪表盘')
})

for(const [width,height] of [[1440,920],[390,844],[320,800]]){
  for(const mode of ['light','dark'] as const){
    test(`双登录布局 · ${width} · ${mode}`,async({page},testInfo)=>{
      await anonymous(page,true)
      await page.setViewportSize({width,height})
      await page.addInitScript(theme=>localStorage.setItem('od-theme',theme),mode)
      await page.goto('/')
      await expect(page.getByLabel('用户名',{exact:true})).toBeVisible()
      await expect(page.getByLabel('密码',{exact:true})).toBeVisible()
      await expect(submit(page)).toHaveClass(/ant-btn-primary/)
      await expect(sso(page)).toHaveClass(/ant-btn-default/)
      await expect(page.locator('.loginDivider')).toHaveText('或')
      await expect(page.locator('html')).toHaveAttribute('data-theme',mode)
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
      if(width<=900)await expect(page.locator('.access aside')).toBeHidden()
      else await expect(page.locator('.access aside')).toBeVisible()
      await testInfo.attach(`login-${width}-${mode}`,{body:await page.screenshot({fullPage:true}),contentType:'image/png'})
      await page.getByLabel('用户名',{exact:true}).fill('admin')
      await page.getByRole('button',{name:'切换主题'}).click()
      await expect(page.getByLabel('用户名',{exact:true})).toHaveValue('admin')
    })
  }
}

test('未初始化本地账号时只保留 SSO 主操作',async({page})=>{
  await anonymous(page,false)
  await page.goto('/')
  await expect(sso(page)).toHaveClass(/ant-btn-primary/)
  await expect(sso(page)).toHaveAttribute('href','/auth/login')
  await expect(page.getByLabel('用户名',{exact:true})).toHaveCount(0)
  await expect(page.locator('.loginDivider')).toHaveCount(0)
})

test('本地状态查询失败时仍能 SSO 登录',async({page})=>{
  await anonymous(page,true)
  await page.route('**/auth/local/status',route=>route.fulfill({status:503}))
  await page.goto('/')
  await expect(sso(page)).toHaveClass(/ant-btn-primary/)
  await expect(page.getByLabel('用户名',{exact:true})).toHaveCount(0)
})

test('本地登录限频和请求失败不会遗留密码',async({page})=>{
  await anonymous(page,true)
  let count=0
  await page.route('**/auth/local/login',route=>++count===1?route.fulfill({status:429}):route.abort())
  await page.goto('/')
  await page.getByLabel('用户名',{exact:true}).fill('admin')
  const password=page.getByLabel('密码',{exact:true})
  await password.fill('fixture-password')
  await submit(page).click()
  await expect(page.getByText('登录尝试过多，请至少一分钟后重试。')).toBeVisible()
  await expect(password).toHaveValue('')
  await expect(submit(page)).toBeEnabled()
  await expect(submit(page)).toHaveAttribute('aria-busy','false')
  expect(count).toBe(1)
  await password.fill('fixture-password')
  await submit(page).click()
  await expect(page.getByText('本地登录服务不可用。')).toBeVisible()
  await expect(password).toHaveValue('')
  await expect(submit(page)).toBeEnabled()
  await expect(submit(page)).toHaveAttribute('aria-busy','false')
  await expect(sso(page)).toBeEnabled()
  expect(count).toBe(2)
})

test('禁用与待审批账号不显示任何登录表单',async({page})=>{
  await anonymous(page,true)
  await page.goto('/?auth=disabled')
  await expect(page.getByRole('heading',{name:'账号已禁用'})).toBeVisible()
  await expect(sso(page)).toHaveCount(0)
  await expect(page.getByLabel('密码',{exact:true})).toHaveCount(0)
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',auto_approve:false,user:{id:2,name:'demo',username:'demo',role:'user',status:'pending',auth_source:'oidc',email:null,version:1,last_login:null}}}))
  await page.goto('/')
  await expect(page.getByRole('heading',{name:'等待管理员审批'})).toBeVisible()
  await expect(sso(page)).toHaveCount(0)
  await expect(page.getByLabel('密码',{exact:true})).toHaveCount(0)
})

test('超级管理员详情不可禁用或降级',async({page})=>{
  const user={id:1,name:'admin',role:'admin',status:'active',auth_source:'local',email:null,version:1,last_login:null}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',auto_approve:false,user}}))
  await page.route('**/api/admin/users?*',route=>route.fulfill({json:{items:[user],total:1,pending:0}}))
  await page.route('**/api/admin/audit-events?*',route=>route.fulfill({json:[]}))
  await page.goto('/users')
  await page.getByRole('button',{name:'管理',exact:true}).click()
  const drawer=page.getByRole('dialog',{name:'用户详情'})
  await expect(drawer).toContainText('本地密码')
  await expect(drawer).toContainText('仅部署者可重置凭据')
  await expect(drawer.getByRole('button',{name:'禁用',exact:true})).toHaveCount(0)
  await expect(drawer.getByRole('button',{name:'设为普通用户',exact:true})).toHaveCount(0)
})
