import { test, expect } from '@playwright/test'

for(const role of ['user','admin']){
  test('本人应用密钥筛选、详情与键盘返回 · '+role,async({page})=>{
    const app={id:'local',name:'测试应用',enabled:true,model:'cascade',version:1}
    const date='2026-11-03T03:00:00Z'
    const key={id:'first',name:'生产环境',prefix:'od_sk_demoA',status:'active',
      created_at:date,expires_at:null,revoked_at:null,last_used_at:null}
    await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:'demo',name:'演示',role,status:'active'}}}))
    await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
    await page.route('**/api/me/apps/local/keys',r=>r.fulfill({json:[key,
      {...key,id:'second',prefix:'od_sk_demoB',status:'revoked',revoked_at:date,last_used_at:date}]}))
    await page.goto('/apps/local/keys')
    const search=page.getByLabel('搜索名称或前缀')
    const rows=page.locator('.wide:visible tbody tr[data-row-key], .keyCards:visible article')
    await search.fill('生产')
    await expect(rows).toHaveCount(2)
    await search.fill('DEMOA')
    await expect(rows).toHaveCount(1)
    await expect(rows).toContainText('尚未使用')
    const status=page.getByRole('combobox',{name:'密钥状态'})
    await page.getByText('全部状态',{exact:true}).click()
    await expect(status).toHaveAttribute('aria-expanded','true')
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('已吊销').click({timeout:5000})
    await expect(page.getByText('没有匹配的密钥')).toBeVisible()
    await search.clear()
    await expect(rows).toContainText('od_sk_demoB')
    await expect(rows.getByRole('button',{name:/重\s*置/})).toHaveCount(0)
    const button=rows.getByRole('button',{name:'生产环境',exact:true})
    for(const width of [1440,1000,390]){
      await page.setViewportSize({width,height:width===390?844:920})
      for(let i=0;i<2;i++){
        await page.getByLabel('切换主题').click()
        await button.press('Enter')
        const drawer=page.getByRole('dialog')
        await expect(drawer).toContainText('无控制台管理权限')
        await expect(drawer).toContainText('吊销时间')
        await expect(drawer.getByText('吊销时间',{exact:true}).locator('xpath=following-sibling::dd[1]')).toContainText('2026')
        expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
        await page.keyboard.press('Escape')
        await expect(button).toBeFocused()
      }
    }
    await page.getByRole('button',{name:'清除筛选'}).click()
    await expect(rows).toHaveCount(2)
  })
}

test('API Key 前缀复制、停用、重置与重新启用',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const app={id:'local',name:'应用',enabled:true,model:'cascade',version:1}
  let key={id:'k1',name:'生产',prefix:'od_sk_example',status:'active',created_at:'2026-01-01T00:00:00Z'}
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'用户',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/local/keys',r=>r.fulfill({json:[key]}))
  await page.route('**/api/me/apps/local/keys/*',r=>{
    expect(r.request().method()).toBe('PATCH')
    key={...key,status:r.request().postDataJSON().enabled?'active':'disabled'}
    return r.fulfill({json:key})
  })
  await page.route('**/api/me/apps/local/keys/k1/reset',r=>{
    key={...key,id:'k2',prefix:'od_sk_new'}
    return r.fulfill({json:{key,secret:'od_sk_new_secret'}})
  })
  await page.goto('/apps/local/keys')
  await page.getByRole('button',{name:'复制 API Key 前缀'}).click()
  await expect(page.getByText('已复制 API Key 前缀')).toBeVisible()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(key.prefix)
  const toggle=page.getByRole('switch',{name:/启用 od_sk/})
  await toggle.click()
  await page.getByRole('button',{name:'确认停用'}).click()
  await expect(toggle).not.toBeChecked()
  await page.getByRole('button',{name:/^重\s*置$/}).click()
  await page.getByRole('button',{name:'确认重置'}).click()
  await expect(page.getByText('od_sk_new_secret')).toBeVisible()
  await page.getByText('我已保存').click()
  await expect(toggle).not.toBeChecked()
  await toggle.click()
  await expect(toggle).toBeChecked()
  await expect(page.getByText('od_sk_new_secret')).toHaveCount(0)
})
