import { expect, test } from '@playwright/test'
import type { Session } from '../src/client'

const profile = (role: 'admin'|'user', source: 'oidc'|'local' = 'oidc'): Session => ({
  user: {id: 1001, name: '用户', email: 'user@example.com', role,
    auth_source: source, status: 'active', version: 1, last_login: null},
  csrf: 'demo-csrf', auto_approve: false, site_name: 'OmniDuplex'
})

for (const viewport of [{width:1440,height:920},{width:390,height:844}]) {
  for (const theme of ['light','dark'] as const) {
    test(`account ID · ${viewport.width} · ${theme}`, async ({page}) => {
      await page.setViewportSize(viewport)
      await page.addInitScript(mode => localStorage.setItem('od-theme',mode),theme)
      await page.route('**/api/me', route => route.fulfill({json:profile('admin')}))
      await page.goto('/me')
      const account = page.getByRole('button',{name:'账号菜单，用户 ID 1001'})
      await expect(account).toBeVisible()
      await expect(account.locator('.od-account-name')).toHaveText('ID 1001')
      await expect(account.locator('.od-account-name')).toBeVisible()
      await expect(account.locator('.od-account-avatar svg')).toBeVisible()
      const details=page.locator('.profile')
      await expect(details.getByRole('heading',{name:'我的账户'})).toBeVisible()
      await expect(details.locator('dt')).toHaveText(['用户 ID','邮箱','平台角色'])
      await expect(details.locator('dd')).toHaveText(['1001','user@example.com','管理员'])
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
  test(`account ID preserves role · ${label}`,async ({page})=>{
    await page.route('**/api/me',route=>route.fulfill({json:profile(role,source)}))
    await page.goto('/me')
    await expect(page.locator('.profile dd')).toHaveText(['1001','user@example.com',label])
    await expect(page.locator('.od-account-role')).toHaveText(label)
  })
}
