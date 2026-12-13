import {chromium, expect} from '@playwright/test'
const browser=await chromium.launch()
const origin='http://127.0.0.1:5173'
const errors=[]
async function visit(subject,width){
  const page=await browser.newPage({viewport:{width,height:900},reducedMotion:'reduce'})
  page.setDefaultTimeout(45000)
  page.on('pageerror',err=>{errors.push(err.message);console.error(err.message)})
  await page.context().addCookies([{name:'fixture',value:subject,url:origin}])
  await page.goto(origin,{waitUntil:'domcontentloaded'})
  await page.getByText('通过 OIDC 登录').click()
  return page
}
async function check(page){
  expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBe(true)
}
try {
  const member=await visit('member',390)
  await expect(member.getByText('等待管理员审批')).toBeVisible()
  await check(member)
  const admin=await visit('owner',1440)
  await expect(admin.getByText('平台用户')).toBeVisible()
  await check(admin)
  await admin.getByRole('button',{name:/批\s*准/}).click()
  await admin.getByRole('dialog').getByRole('button',{name:/批\s*准/}).click()
  await expect(admin.getByRole('dialog')).toHaveCount(0)
  await member.getByText('刷新审批状态').click()
  await expect(member.getByRole('heading',{name:'我的账户'})).toBeVisible()
  await check(member)
  await member.setViewportSize({width:320,height:800})
  await member.getByText('我的应用').click()
  const modal=member.getByRole('dialog').last()
  const confirm=modal.locator('.ant-modal-footer .ant-btn-primary')
  await member.getByText('创建应用').click()
  await modal.locator('input').first().fill('语音测试')
  await confirm.click()
  await member.getByText('API 密钥',{exact:true}).click()
  await member.getByText('创建密钥').click()
  await modal.locator('input').first().fill('移动端')
  await confirm.click()
  let first
  for(const rotate of [false,true]){
    if(rotate){
      await member.getByRole('button',{name:/轮\s*换/}).click()
      await confirm.click()
    }
    await expect(modal.getByText('我已保存')).toBeVisible()
    const secret=await modal.locator('.snippet').first().innerText()
    expect(secret.length>32 && secret!==first).toBe(true)
    first=secret
    await check(member)
    await modal.getByText('我已保存').click()
    await expect(modal).toHaveCount(0)
    expect((await member.locator('body').innerText()).includes(secret)).toBe(false)
  }
  await member.getByRole('button',{name:/吊\s*销/}).click()
  await confirm.click()
  await expect(member.getByText('已吊销',{exact:true})).toHaveCount(2)
  await check(member)
  await admin.setViewportSize({width:320,height:800})
  await admin.getByRole('button',{name:'切换主题'}).click()
  await check(admin)
  await admin.locator('article').filter({hasText:'周瑶'}).getByRole('button',{name:/管\s*理/}).click()
  await admin.getByRole('button',{name:/禁\s*用/}).click()
  await admin.locator('.ant-modal-footer').getByRole('button',{name:/禁\s*用/}).click()
  await expect(admin.getByRole('dialog')).toHaveCount(0)
  await member.reload()
  await member.getByText('通过 OIDC 登录').click()
  await expect(member.getByText('账号已禁用')).toBeVisible()
  await admin.getByText('退出登录').click()
  await expect(admin.getByText('登录控制台')).toBeVisible()
  expect(errors).toEqual([])
  console.log('OIDC, approval, applications, key lifecycle, revocation and logout passed')
}finally{await browser.close()}
