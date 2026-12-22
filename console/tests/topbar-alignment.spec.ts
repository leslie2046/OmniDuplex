import {expect,test} from '@playwright/test'

for(const role of ['user','admin']){
  test('顶栏的主题、通知、头像与展开图标在同一水平线 · '+role,async({page},testInfo)=>{
    await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'演示',username:'fixture',role,status:'active'}}}))
    await page.route('**/api/me/apps',r=>r.fulfill({json:[]}))
    await page.goto('/apps')
    const actions=page.locator('.od-topbar-actions')
    const theme=actions.getByRole('button',{name:'切换主题'})
    const alert=actions.getByRole('link',{name:'通知'})
    await expect(theme).toBeVisible()
    await expect(alert).toHaveAttribute('href','/alerts')
    for(const width of [1440,1000,390]){
      await page.setViewportSize({width,height:width===390?844:920})
      for(const color of ['dark','light']){
        const html=page.locator('html')
        if(await html.getAttribute('data-theme')!==color)await theme.click()
        await expect(html).toHaveAttribute('data-theme',color)
        const metrics=await actions.evaluate(node=>{
          const mid=(el:Element)=>{const r=el.getBoundingClientRect();return r.top+r.height/2}
          const icons=[...node.querySelectorAll('svg')]
          return {centers:icons.map(mid),triggers:[...node.children].map(mid)}
        })
        const delta=(v:number[])=>Math.max(...v)-Math.min(...v)
        expect(metrics.centers).toHaveLength(4)
        expect(delta(metrics.centers)).toBeLessThanOrEqual(.5)
        expect(delta([...metrics.triggers,...metrics.centers])).toBeLessThanOrEqual(.5)
        expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
        if(role==='admin'&&width!==1000){
          await testInfo.attach('topbar-'+width+'-'+color,{body:await page.getByRole('banner').screenshot(),contentType:'image/png'})
        }
      }
    }
    await actions.getByRole('button',{name:/账号菜单/}).click()
    await expect(page.getByRole('menuitem',{name:'我的账户'})).toBeVisible()
  })
}
