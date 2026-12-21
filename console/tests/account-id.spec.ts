import { expect, test } from '@playwright/test'
import type { Session } from '../src/client'

const profile = (role: 'admin'|'user', source: 'oidc'|'local' = 'oidc'): Session => ({
  user: {id: 1001, name: '用户', username: source==='local'?'admin':'gitlab_demo', email: 'user@example.com', role,
    auth_source: source, status: 'active', version: 1, last_login: null},
  csrf: 'demo-csrf', auto_approve: false, site_name: 'OmniDuplex', time_zone: 'UTC+08:00'
})

for (const viewport of [{width:1440,height:920},{width:390,height:844}]) {
  for (const theme of ['light','dark'] as const) {
    test(`account username · ${viewport.width} · ${theme}`, async ({page}) => {
      await page.setViewportSize(viewport)
      await page.addInitScript(mode => localStorage.setItem('od-theme',mode),theme)
      await page.route('**/api/me', route => route.fulfill({json:profile('admin')}))
      await page.goto('/me')
      const account = page.getByRole('button',{name:'账号菜单，用户名 gitlab_demo'})
      await expect(account).toBeVisible()
      await expect(account.locator('.od-account-name')).toHaveText('gitlab_demo')
      await expect(account.locator('.od-account-name')).toBeVisible()
      await expect(account.locator('.od-account-avatar svg')).toBeVisible()
      const details=page.locator('.profile')
      await expect(details.getByRole('heading',{name:'我的账户'})).toBeVisible()
      await expect(details.locator('dt')).toHaveText(['用户名','邮箱','平台角色'])
      await expect(details.locator('dd')).toHaveText(['gitlab_demo','user@example.com','管理员'])
      await expect(details).not.toContainText('你已获准使用')
      await expect(details).not.toContainText('账号状态')
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true)
      await account.focus()
      await page.keyboard.press('Enter')
      await expect(page.getByText('退出登录',{exact:true})).toBeVisible()
      await page.keyboard.press('Escape')
      await expect(page.getByText('退出登录',{exact:true})).not.toBeVisible()
    })
  }
}

for (const [role, source, label] of [
  ['user','oidc','普通用户'],
  ['admin','local','超级管理员']
] as const) {
  test(`account username preserves role · ${label}`,async ({page})=>{
    await page.route('**/api/me',route=>route.fulfill({json:profile(role,source)}))
    await page.goto('/me')
    await expect(page.locator('.profile dd')).toHaveText([source==='local'?'admin':'gitlab_demo','user@example.com',label])
    await expect(page.locator('.od-account-role')).toHaveText(label)
  })
}

test('未同步的旧 OIDC 账号不冒充邮箱前缀、姓名或数据库 ID',async ({page})=>{
  const session=profile('admin')
  session.user.username=null
  await page.route('**/api/me',route=>route.fulfill({json:session}))
  await page.goto('/me')
  await expect(page.locator('.od-account-name')).toHaveText('未同步')
  await expect(page.locator('.profile dd').first()).toHaveText('未同步，请重新登录')
  await expect(page.locator('.profile dd').nth(1)).toHaveText('user@example.com')
})

test('长用户名在手机端不撑开页面且账户详情保留全名',async ({page})=>{
  const session=profile('admin')
  const username='gitlab_user_with_a_long_login_name_12345'
  session.user.username=username
  await page.setViewportSize({width:390,height:844})
  await page.route('**/api/me',route=>route.fulfill({json:session}))
  await page.goto('/me')
  await expect(page.locator('.od-account-name')).toHaveAttribute('title',username)
  await expect(page.locator('.profile dd').first()).toHaveText(username)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true)
})
