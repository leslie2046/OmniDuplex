import { expect, test } from '@playwright/test'
import type { Account } from '../src/client'
import { screenshotFont } from './screenshot-font'

const users = [
  {id:5, name:'周瑶', email:'yao@example.com', role:'user', status:'pending'},
  {id:6, name:'沈言', email:'yan@example.com', role:'user', status:'pending'},
  {id:2, name:'林舟', email:'lin.zhou@example.com', role:'admin', status:'active'},
  {id:3, name:'夏川', email:'chuan@example.com', role:'user', status:'active'},
  {id:4, name:'韩宁', email:'ning@example.com', role:'user', status:'active'},
  {id:10, name:'陈琳', email:'lin@example.com', role:'user', status:'disabled'}
] satisfies Pick<Account,'id'|'name'|'email'|'role'|'status'>[]

const accounts = users.map(user => ({
  ...user, username:user.id===4?'demo_admin':'demo_user_'+user.id, version:1, last_login:'2026-12-13T02:30:00Z'
}))
const views = [
  {name:'desktop', width:1440, height:920},
  {name:'mobile', width:390, height:844}
]

for (const {name, width, height} of views) {
  for (const mode of ['light', 'dark']) {
    test(`用户管理视觉基线 · ${name} · ${mode}`, async ({page}) => {
      await page.setViewportSize({width,height})
      await page.addInitScript(mode => localStorage.setItem('od-theme',mode),mode)
      await page.route('**/api/me', route => route.fulfill({
        json:{user:accounts[2],csrf:'visual-test',auto_approve:false}
      }))
      await page.route('**/api/admin/users?*', route => route.fulfill({
        json:{items:accounts,total:accounts.length,pending:2}
      }))

      await page.goto('/users')
      await expect(page.getByRole('heading',{name:'用户管理'})).toBeVisible()
      await expect(page.getByText('2 人等待审批')).toBeVisible()
      await expect(page.getByText('人工审批', {exact:true})).toBeVisible()
      await expect(page.getByText(`共 ${accounts.length} 条`)).toBeVisible()
      await screenshotFont(page)
      await page.mouse.move(0,0)

      // Include the shell and the complete list, even when the cards extend below the phone viewport.
      await expect(page).toHaveScreenshot(`users-${name}-${mode}.png`,{fullPage:true})
    })
  }
}
