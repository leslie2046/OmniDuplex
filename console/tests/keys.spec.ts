import { test, expect } from '@playwright/test'

for(const role of ['user','admin']){
  test('同域共享应用密钥筛选、详情与键盘返回 · '+role,async({page})=>{
    const app={id:'local',name:'测试应用',owner_id:42,creator:'共享应用创建者',enabled:true,model:'cascade',version:1}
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


test('非创建者 API Key 无复制和重置入口，只显示一次完整值；停用、重新启用和删除仍有效',async({page})=>{
  const app={id:'local',name:'应用',owner_id:2,creator:'林舟',enabled:true,model:'cascade',version:1}
  const original={id:'k1',name:'生产',prefix:'od_sk_example',status:'active',created_at:'2026-01-01T00:00:00Z'}
  const full='od_demo_SYNTHETIC_NOT_A_VALID_KEY_ONLY_FOR_TEST'
  const issued={...original,id:'k2',name:'只显示一次',prefix:'od_demo_SYNTHETIC'}
  let keys=[original],created=0,resets=0
  const mutations:string[]=[]
  await page.addInitScript(()=>{
    const root=globalThis as typeof globalThis&{writes:number}
    root.writes=0
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{root.writes++}}})
  })
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'用户',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/local/keys',r=>{
    if(r.request().method()==='GET')return r.fulfill({json:keys})
    expect(r.request().method()).toBe('POST')
    expect(r.request().postDataJSON()).toEqual({name:issued.name,expires_at:null})
    created++
    keys=[...keys,issued]
    return r.fulfill({json:{key:issued,secret:full}})
  })
  await page.route('**/api/me/apps/local/keys/*',r=>{
    const method=r.request().method(),which=new URL(r.request().url()).pathname.split('/').at(-1)
    if(method==='DELETE'){mutations.push('delete');keys=keys.filter(k=>k.id!==which);return r.fulfill({status:204})}
    expect(method).toBe('PATCH')
    const enabled=r.request().postDataJSON().enabled
    mutations.push(enabled?'enable':'disable')
    keys=keys.map(k=>k.id===which?{...k,status:enabled?'active':'disabled'}:k)
    return r.fulfill({json:keys.find(k=>k.id===which)})
  })
  await page.route('**/api/me/apps/local/keys/*/reset',r=>{resets++;return r.fulfill({status:500})})
  await page.goto('/apps/local/keys')
  const secret=page.getByText(full,{exact:true})
  const noActions=async()=>{await expect(page.getByRole('button',{name:/复制|重\s*置/})).toHaveCount(0)}
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:920})
    for(let theme=0;theme<2;theme++){
      await page.getByRole('button',{name:'切换主题'}).click()
      const list=page.locator('.wide:visible,.keyCards:visible').filter({hasText:'od_sk_example'})
      await expect(list).toContainText('API Key 前缀')
      await expect(list).toContainText('od_sk_example…')
      await noActions()
      await expect(secret).toHaveCount(0)
      if(width===1440){
        const header=await list.getByRole('columnheader',{name:'操作',exact:true}).evaluate(node=>{
          const rng=document.createRange();rng.selectNodeContents(node);return rng.getBoundingClientRect().left
        })
        const action=await list.getByRole('button',{name:/^删\s*除$/}).evaluate(node=>{
          const rng=document.createRange();rng.selectNodeContents(node.querySelector('span:last-child')??node);return rng.getBoundingClientRect().left
        })
        expect(Math.abs(header-action)).toBeLessThanOrEqual(1)
      }
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
    }
  }
  const toggle=page.getByRole('switch',{name:'启用 od_sk_example'})
  await toggle.click()
  const disable=page.getByRole('dialog',{name:'停用 API Key？'})
  await expect(disable).toContainText('停用密钥会让使用此密钥的连接将断开，可在列表重新启用。')
  await expect(disable).not.toContainText('od_sk_example')
  await page.getByRole('button',{name:'确认停用'}).click()
  await expect(toggle).not.toBeChecked()
  await toggle.click()
  await expect(toggle).toBeChecked()
  await page.getByRole('button',{name:'创建密钥'}).click()
  const creation=page.getByRole('dialog',{name:'创建 API 密钥'})
  await creation.getByRole('textbox',{name:'名称'}).fill(issued.name)
  await creation.getByRole('button',{name:'创建 API 密钥'}).click()
  const result=page.getByRole('dialog',{name:'保存应用密钥'})
  await expect(result.getByText(full,{exact:true})).toBeVisible()
  await expect(result.getByText('请手动选取并保存完整密钥，关闭后无法再次查看。')).toBeVisible()
  await noActions()
  const selectable=await secret.evaluate(node=>{
    const range=document.createRange(), selection=window.getSelection()!
    range.selectNodeContents(node);selection.removeAllRanges();selection.addRange(range)
    return getComputedStyle(node).userSelect!=='none'&&selection.toString()===node.textContent
  })
  expect(selectable).toBeTruthy()
  await result.getByRole('button',{name:'我已保存'}).click()
  await expect(secret).toHaveCount(0)
  await page.reload()
  await expect(page.getByText(issued.prefix+'…',{exact:true}).last()).toBeVisible()
  await expect(secret).toHaveCount(0)
  const deletion=page.locator('.keyCards:visible article').filter({hasText:issued.name})
  await deletion.getByRole('button',{name:/^删\s*除$/}).click()
  await page.getByRole('dialog').getByRole('button',{name:'删除密钥'}).click()
  await expect(deletion).toHaveCount(0)
  expect(mutations).toEqual(['disable','enable','delete'])
  expect(created).toBe(1);expect(resets).toBe(0)
  expect(await page.evaluate(()=>(globalThis as typeof globalThis&{writes:number}).writes)).toBe(0)
})

for(const width of [1440,390])for(const theme of ['light','dark'])test('删除密钥确认不重复展示名称和前缀，保留风险及明确确认 · '+width+' '+theme,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  const app={id:'local',name:'应用',enabled:true,model:'cascade',version:1}
  const active={id:'active',name:'活动测试密钥',prefix:'od_demo_ACTIVE',status:'active',created_at:'2026-01-01T00:00:00Z'}
  const disabled={...active,id:'disabled',name:'停用测试密钥',prefix:'od_demo_DISABLED',status:'disabled'}
  let rows=[active,disabled]
  const removed:string[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'用户',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/local/keys',r=>r.fulfill({json:rows}))
  await page.route('**/api/me/apps/local/keys/*',r=>{
    expect(r.request().method()).toBe('DELETE')
    const id=new URL(r.request().url()).pathname.split('/').at(-1)!
    removed.push(id);rows=rows.filter(key=>key.id!==id)
    return r.fulfill({status:204})
  })
  await page.goto('/apps/local/keys')
  if(theme==='dark')await page.getByRole('button',{name:'切换主题'}).click()
  for(const key of [active,disabled]){
    const row=page.locator('.wide:visible tbody tr[data-row-key], .keyCards:visible article').filter({hasText:key.name})
    const trigger=row.getByRole('button',{name:/^删\s*除$/})
    await trigger.press('Enter')
    const dialog=page.getByRole('dialog',{name:'删除密钥'})
    await expect(dialog).toBeVisible()
    await expect(dialog).not.toContainText('永久删除')
    await expect(dialog).not.toContainText(key.name)
    await expect(dialog).not.toContainText(key.prefix)
    await expect(dialog).toContainText('立即生效，无法撤销。历史会话与审计记录将保留。')
    if(key.status==='active')await expect(dialog).toContainText('删除后密钥立即失效，依赖此密钥的客户端需要更换凭据。')
    else await expect(dialog).not.toContainText('删除后密钥立即失效')
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
    const count=removed.length
    await dialog.getByRole('button',{name:/^取\s*消$/}).click()
    await expect(dialog).not.toBeVisible()
    await expect(trigger).toBeFocused()
    expect(removed).toHaveLength(count)
    await trigger.click()
    await dialog.getByRole('button',{name:'删除密钥',exact:true}).click()
    await expect(row).toHaveCount(0)
    expect(removed.at(-1)).toBe(key.id)
  }
  expect(removed).toEqual(['active','disabled'])
})
