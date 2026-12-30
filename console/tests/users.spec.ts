import { expect, test } from '@playwright/test'
import type { Account } from '../src/client'

const admin: Account = {
  id:1, name:'林舟', username:'linzhou', email:'lin@example.com', role:'admin', status:'active',
  last_login:'2026-12-13T02:30:00Z', version:1, auth_source:'oidc'
}
const pending: Account = {
  ...admin, id:2, name:'周瑶', username:'zhouyao', email:'yao@example.com', role:'user', status:'pending'
}

for (const viewport of [{width:1440,height:920},{width:390,height:844}]) {
  test(`用户管理工作区 · ${viewport.width}`, async ({page}) => {
    await page.setViewportSize(viewport)
    await page.route('**/api/me', route => route.fulfill({json:{csrf:'test',user:admin,auto_approve:false}}))
    await page.route('**/api/admin/users?*', route => route.fulfill({json:{items:[pending,admin],total:2,pending:1}}))
    await page.route('**/api/admin/audit-events?*', route => route.fulfill({json:[]}))
    await page.goto('/users')
    const navigation = page.getByRole('navigation',{name:'控制台'})
    const toggle = page.getByRole('button',{name:'切换侧栏'})
    await expect(page.getByRole('heading',{name:'用户管理'})).toBeVisible()
    await expect(page.getByText('1 人等待审批')).toBeVisible()
    await expect(page.getByText('人工审批',{exact:true})).toBeVisible()

    if (viewport.width === 390) {
      await expect(navigation).toBeHidden()
      await toggle.press('Enter')
      await expect(navigation.getByRole('link',{name:'用户管理'})).toBeVisible()
      await page.keyboard.press('Escape')
      await expect(navigation).toBeHidden()
      await expect(toggle).toBeFocused()
      await expect(page.getByRole('table')).toBeHidden()
    } else {
      await expect(navigation.getByRole('link',{name:'用户管理'})).toHaveAttribute('aria-current','page')
      await toggle.click()
      await expect(navigation).toBeHidden()
      await toggle.click()
      await expect(navigation).toBeVisible()
      await expect(page.getByRole('table')).toBeVisible()
    }

    const detail = page.getByRole('button',{name:'管理',exact:true}).first()
    await page.locator('.od-detail-row:visible').first().getByText(pending.username!,{exact:true}).click()
    await expect(page.getByRole('dialog',{name:'用户详情'}).locator('.identity b')).toHaveText(pending.username!)
    await expect(page.getByRole('dialog',{name:'用户详情'})).toContainText(pending.name)
    await expect(page.getByRole('dialog',{name:'用户详情'}).getByText('姓名',{exact:true})).toBeVisible()
    await expect(page.getByRole('dialog',{name:'用户详情'}).getByText('用户名',{exact:true})).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(detail).toBeFocused()
    await detail.press('Enter')
    await expect(page.getByRole('dialog',{name:'用户详情'})).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(detail).toBeFocused()

    await page.getByRole('button',{name:'切换主题'}).click()
    await expect(page.locator('html')).toHaveAttribute('data-theme','dark')
    await expect(page.getByRole('heading',{name:'用户管理'})).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(viewport.width)

    const account = page.getByRole('button',{name:`账号菜单，用户名 ${admin.username}`})
    await expect(account.locator('.od-account-name')).toHaveText(admin.username!)
    await account.click()
    await page.getByRole('link',{name:'我的账户'}).click()
    await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
    await expect(page.locator('.profile dd').first()).toHaveText(admin.username!)
  })
}

test('用户列表加载失败可重试，空筛选可清除', async ({page}) => {
  let initial = true
  await page.route('**/api/me', route => route.fulfill({json:{csrf:'test',user:admin,auto_approve:true}}))
  await page.route('**/api/admin/users?*', route => {
    if (initial) {
      initial = false
      return route.fulfill({status:503})
    }
    const filtered = Boolean(new URL(route.request().url()).searchParams.get('q'))
    return route.fulfill({json:{items:filtered?[]:[admin],total:filtered?0:1,pending:0}})
  })
  await page.goto('/users')
  await expect(page.getByText('自动审批',{exact:true})).toBeVisible()
  await expect(page.getByRole('alert')).toContainText('无法加载用户')
  await page.getByRole('button',{name:'重试'}).click()
  await expect(page.getByRole('table')).toContainText(admin.username!)
  await page.getByRole('textbox',{name:'搜索用户名、姓名或邮箱'}).fill('无匹配用户')
  await expect(page.getByText('没有匹配的用户')).toBeVisible()
  await page.getByRole('button',{name:'清除筛选'}).click()
  await expect(page.getByRole('table')).toContainText(admin.username!)
})

test('普通用户直接访问用户管理地址时只看到自己的账户', async ({page}) => {
  await page.route('**/api/me', route => route.fulfill({json:{
    csrf:'test',user:{...admin,role:'user'},auto_approve:false
  }}))
  const adminRequests: string[] = []
  page.on('request', request => { if (request.url().includes('/api/admin/')) adminRequests.push(request.url()) })
  await page.goto('/users')
  await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
  await expect(page.getByRole('navigation',{name:'控制台'}).getByText('用户管理')).toHaveCount(0)
  expect(adminRequests).toEqual([])
})


test('用户管理 · 未同步账号、用户名确认与搜索',async({page})=>{
  const unsynced={...pending,id:3,name:'未同步姓名',username:null,email:'pending@example.com'}
  const accounts=[pending,unsynced,admin]
  await page.route('**/api/me',r=>r.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/users?*',r=>{
    const q=new URL(r.request().url()).searchParams.get('q')?.toLowerCase()||''
    const items=accounts.filter(u=>[u.name,u.username,u.email].some(x=>x?.toLowerCase().includes(q)))
    return r.fulfill({json:{items,total:items.length,pending:2}})
  })
  await page.route('**/api/admin/audit-events?*',r=>r.fulfill({json:[{
    request_id:'fixture',actor_id:admin.id,actor_username:admin.username,user_id:pending.id,
    action:'register',before:null,after:'pending/user',created_at:admin.last_login
  }]}))
  await page.goto('/users')
  const table=page.getByRole('table')
  await expect(table.getByText('未同步',{exact:true})).toBeVisible()
  await expect(table.getByText(unsynced.name,{exact:true})).toHaveCount(0)
  const search=page.getByRole('textbox',{name:'搜索用户名、姓名或邮箱'})
  for(const term of [pending.username!,pending.name,pending.email!]){
    await search.fill(term)
    await expect(table.locator('.identity b')).toHaveText([pending.username!])
  }
  await table.getByRole('button',{name:/批\s*准/}).click()
  const confirmation=page.getByRole('dialog',{name:/批准.*zhouyao/})
  await expect(confirmation).toContainText(pending.username!)
  await expect(confirmation).toContainText(pending.email!)
  await confirmation.getByRole('button',{name:/取\s*消/}).click()
  await expect(confirmation).toBeHidden()
  await table.getByRole('button',{name:'管理',exact:true}).click()
  const detail=page.getByRole('dialog',{name:'用户详情'})
  await detail.locator('summary').click()
  await expect(detail).toContainText('操作人 linzhou')
})
