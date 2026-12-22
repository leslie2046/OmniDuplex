import { expect, test } from '@playwright/test'

const admin={id:1,name:'林舟',email:'lin@example.com',role:'admin',status:'active',last_login:null,version:1}
const setting={version:0,site_name:'OmniDuplex',time_zone:'UTC+08:00',auto_approve:false,session_hours:8,secure:true,cascade_configured:true,aura_configured:false,mcp_executor_enabled:false,provider_connections:1,mcp_connections:0,max_sessions:0,retention_days:0,active_sessions:0}

for(const width of [1440,390])test('审计日志筛选与详情 · '+width,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/audit?*',route=>{
    const result=new URL(route.request().url()).searchParams.get('result')
    return route.fulfill({json:{total:result==='denied'?0:1,items:result==='denied'?[]:[{request_id:'audit-1',actor_id:1,actor_name:'林舟',actor_username:'linzhou',user_id:2,user_name:'周瑶',user_username:'zhouyao',action:'approve',target:'zhouyao',result:'success',before:'pending/user',after:'active/user',created_at:new Date().toISOString()}]}})
  })
  await page.goto('/audit')
  await expect(page.getByRole('heading',{name:'审计日志'})).toBeVisible()
  const row=page.locator('.od-detail-row:visible')
  await expect(row).toContainText('批准')
  await expect(row).toContainText('linzhou')
  await expect(row).toContainText('zhouyao')
  const detail=page.getByRole('button',{name:'详情',exact:true})
  await row.getByText('zhouyao',{exact:true}).click()
  await expect(page.getByRole('dialog',{name:'审计详情'})).toContainText('audit-1')
  await expect(page.getByRole('dialog',{name:'审计详情'})).toContainText('pending/user')
  await expect(page.getByRole('dialog',{name:'审计详情'})).not.toContainText('密钥与凭据原文不保存')
  await page.keyboard.press('Escape')
  await expect(detail).toBeFocused()
  await detail.press('Enter')
  await expect(page.getByRole('dialog',{name:'审计详情'})).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(detail).toBeFocused()
  await page.locator('.ant-select[aria-label="操作结果"]').getByText('全部结果',{exact:true}).click()
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('拒绝',{exact:true}).click()
  await expect(page.getByText('没有匹配的审计记录')).toBeVisible()
})

test('系统设置品牌保存及独立准入确认',async({page})=>{
  let state={...setting}
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:state.auto_approve,site_name:state.site_name,time_zone:state.time_zone}}))
  await page.route('**/api/admin/settings',route=>{
    if(route.request().method()==='PATCH'){
      const payload=route.request().postDataJSON()
      if(state.version===0){
        expect(payload).toEqual({version:0,site_name:'Voice Lab',time_zone:'UTC',auto_approve:false,max_sessions:0,retention_days:0,confirm_retention:false})
        state={...state,version:1,site_name:'Voice Lab',time_zone:'UTC'}
      }else{
        expect(payload).toEqual({version:1,site_name:'Voice Lab',auto_approve:true,max_sessions:0,retention_days:0,confirm_retention:false})
        state={...state,version:2,auto_approve:true}
      }
    }
    return route.fulfill({json:state})
  })
  await page.goto('/settings')
  await page.getByRole('textbox',{name:'站点名称'}).fill('Voice Lab')
  const zone=page.locator('.ant-select[aria-label="控制台时区"]')
  await expect(zone).toContainText('UTC+08:00')
  await zone.click()
  await page.locator('.ant-select-dropdown:visible').getByText('UTC±00:00 · 协调世界时',{exact:true}).click()
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.locator('.od-brand-name')).toHaveText('Voice Lab')
  await expect(zone).toContainText('UTC±00:00')
  await expect(page.getByRole('heading',{name:'当前外观'})).toBeVisible()
  await page.getByRole('navigation',{name:'系统设置'}).getByRole('link',{name:'准入与并发'}).click()
  await expect(page).toHaveURL(/\/settings\/limits$/)
  await page.locator('.ant-select[aria-label="新用户首次登录"]').click()
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('自动启用为普通用户',{exact:true}).click()
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.getByRole('dialog',{name:'开启自动准入？'})).toBeVisible()
  await page.getByRole('button',{name:'确认开启'}).click()
  await expect(page.getByText('系统设置已保存')).toBeVisible()
  await expect(page.locator('.od-brand-name')).toHaveText('Voice Lab')
})

test('普通用户无法进入全局管理',async({page})=>{
  await page.route('**/api/me',route=>route.fulfill({json:{user:{...admin,role:'user'},csrf:'test',auto_approve:false}}))
  const calls:string[]=[]
  page.on('request',r=>{if(r.url().includes('/api/admin/'))calls.push(r.url())})
  await page.goto('/audit')
  await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
  for(const path of ['/settings','/settings/limits','/settings/retention']){
    await page.goto(path)
    await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
  }
  expect(calls).toEqual([])
})


test('全局并发和日志保留保存，删除策略须确认',async({page})=>{
  let state={...setting,active_sessions:2}
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/settings',route=>{
    if(route.request().method()==='PATCH'){
      const payload=route.request().postDataJSON()
      if(state.version===0){
        expect(payload).toEqual({version:0,site_name:'OmniDuplex',auto_approve:false,max_sessions:1,retention_days:0,confirm_retention:false})
        state={...state,version:1,max_sessions:1}
      }else{
        expect(payload).toEqual({version:1,site_name:'OmniDuplex',auto_approve:false,max_sessions:1,retention_days:30,confirm_retention:true})
        state={...state,version:2,retention_days:30}
      }
    }
    return route.fulfill({json:state})
  })
  await page.goto('/settings/limits')
  await page.getByRole('spinbutton',{name:'全局并发会话上限'}).fill('1')
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.getByText('系统设置已保存')).toBeVisible()
  await page.getByRole('navigation',{name:'系统设置'}).getByRole('link',{name:'日志保留'}).click()
  await expect(page).toHaveURL(/\/settings\/retention$/)
  await page.getByRole('spinbutton',{name:'会话元数据保留天数'}).fill('30')
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.getByRole('dialog',{name:'确认日志保留策略？'})).toContainText('永久删除')
  await page.getByRole('button',{name:'确认保存'}).click()
  await expect(page.getByText('系统设置已保存')).toBeVisible()
  await expect(page.getByRole('spinbutton',{name:'会话元数据保留天数'})).toHaveValue('30')
  await expect(page.getByRole('textbox',{name:'审计日志保留天数'})).toBeDisabled()
  await page.goBack()
  await expect(page.getByRole('spinbutton',{name:'全局并发会话上限'})).toHaveValue('1')
})

for(const [width,height] of [[1440,920],[390,844]]){
  for(const mode of ['light','dark']){
    test(`系统设置原型布局 · ${width} · ${mode}`,async({page},testInfo)=>{
      await page.setViewportSize({width,height})
      await page.addInitScript(mode=>localStorage.setItem('od-theme',mode),mode)
      await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
      await page.route('**/api/admin/settings',route=>route.fulfill({json:{...setting,max_sessions:32,retention_days:30}}))
      await page.goto('/settings')
      const nav=page.getByRole('navigation',{name:'系统设置'})
      const editor=page.locator('.platformPanel').first()
      const appearance=page.locator('.platformAppearance')
      for(const [label,heading] of [['系统设置','站点与品牌'],['准入与并发','默认访问策略'],['日志保留','数据生命周期']]){
        await nav.getByRole('link',{name:label,exact:true}).click()
        await expect(nav.getByRole('link',{name:label,exact:true})).toHaveAttribute('aria-current','page')
        await expect(editor.getByRole('heading',{name:heading})).toBeVisible()
        await expect(page.getByRole('heading',{name:'系统设置',exact:true})).toBeVisible()
        await expect(page.getByRole('button',{name:'保存设置'})).toBeVisible()
        await expect(page.getByRole('heading',{name:'部署配置（只读）'})).toHaveCount(0)
        if(label==='系统设置'){
          await expect(appearance).toBeVisible()
          const a=await editor.boundingBox(),b=await appearance.boundingBox()
          expect(a&&b).toBeTruthy()
          if(width===1440)expect(b!.x).toBeGreaterThanOrEqual(a!.x+a!.width)
          else expect(b!.y).toBeGreaterThanOrEqual(a!.y+a!.height)
          // Ant Design applies aria-label to both the outer wrapper and the combobox.
          const logo=editor.locator('.ant-select[aria-label="品牌图标"]')
          await expect(logo).toBeVisible()
          await expect(logo.getByRole('combobox',{name:'品牌图标',exact:true})).toBeDisabled()
          await expect(logo).toContainText('声纹')
        }else{
          await expect(appearance).toHaveCount(0)
          const content=await page.locator('.od-workspace-content').boundingBox()
          const panel=await editor.boundingBox()
          expect(Math.abs(content!.width-panel!.width)).toBeLessThan(2)
        }
        expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
        await testInfo.attach(`settings-${label}-${width}-${mode}`,{body:await page.screenshot({fullPage:true,animations:'disabled'}),contentType:'image/png'})
      }
    })
  }
}
