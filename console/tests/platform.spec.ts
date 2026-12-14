import { expect, test } from '@playwright/test'

const admin={id:1,name:'林舟',email:'lin@example.com',role:'admin',status:'active',last_login:null,version:1}
const setting={version:0,site_name:'OmniDuplex',auto_approve:false,session_hours:8,secure:true,cascade_configured:true,aura_configured:false,mcp_executor_enabled:false,provider_connections:1,mcp_connections:0,max_sessions:0,retention_days:0,active_sessions:0}

test('审计日志筛选与详情',async({page})=>{
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/audit?*',route=>{
    const result=new URL(route.request().url()).searchParams.get('result')
    return route.fulfill({json:{total:result==='denied'?0:1,items:result==='denied'?[]:[{request_id:'audit-1',actor_id:1,actor_name:'林舟',user_id:2,user_name:'周瑶',action:'approve',target:'周瑶',result:'success',before:'pending/user',after:'active/user',created_at:new Date().toISOString()}]}})
  })
  await page.goto('/#audit')
  await expect(page.getByRole('heading',{name:'审计日志'})).toBeVisible()
  await expect(page.getByRole('table')).toContainText('批准')
  const detail=page.getByRole('button',{name:'详情',exact:true})
  await detail.click()
  await expect(page.getByRole('dialog',{name:'审计详情'})).toContainText('audit-1')
  await expect(page.getByRole('dialog',{name:'审计详情'})).toContainText('pending/user')
  await page.keyboard.press('Escape')
  await expect(detail).toBeFocused()
  await page.locator('.ant-select[aria-label="操作结果"]').getByText('全部结果',{exact:true}).click()
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('拒绝',{exact:true}).click()
  await expect(page.getByText('没有匹配的审计记录')).toBeVisible()
})

test('系统设置实际保存并确认自动准入',async({page})=>{
  let state={...setting}
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:state.auto_approve,site_name:state.site_name}}))
  await page.route('**/api/admin/settings',route=>{
    if(route.request().method()==='PATCH'){
      expect(route.request().postDataJSON()).toEqual({version:0,site_name:'Voice Lab',auto_approve:true,max_sessions:0,retention_days:0,confirm_retention:false})
      state={...state,version:1,site_name:'Voice Lab',auto_approve:true}
    }
    return route.fulfill({json:state})
  })
  await page.goto('/#settings')
  await page.getByRole('textbox',{name:'站点名称'}).fill('Voice Lab')
  await page.getByRole('radio',{name:'自动启用新用户'}).check()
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
  await page.goto('/#audit')
  await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
  await page.goto('/#settings')
  await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
  expect(calls).toEqual([])
})


test('全局并发和日志保留保存，删除策略须确认',async({page})=>{
  let state={...setting,active_sessions:2}
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',auto_approve:false}}))
  await page.route('**/api/admin/settings',route=>{
    if(route.request().method()==='PATCH'){
      expect(route.request().postDataJSON()).toEqual({version:0,site_name:'OmniDuplex',auto_approve:false,max_sessions:1,retention_days:30,confirm_retention:true})
      state={...state,version:1,max_sessions:1,retention_days:30}
    }
    return route.fulfill({json:state})
  })
  await page.goto('/#settings')
  await page.getByRole('spinbutton',{name:'全局并发上限'}).fill('1')
  await page.getByRole('spinbutton',{name:'会话日志保留天数'}).fill('30')
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.getByRole('dialog',{name:'确认日志保留策略？'})).toContainText('永久删除')
  await page.getByRole('button',{name:'确认保存'}).click()
  await expect(page.getByText('系统设置已保存')).toBeVisible()
  await expect(page.getByRole('spinbutton',{name:'全局并发上限'})).toHaveValue('1')
  await expect(page.getByRole('spinbutton',{name:'会话日志保留天数'})).toHaveValue('30')
})
