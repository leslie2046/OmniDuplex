import { expect, test } from '@playwright/test'
import { consoleDateTimeToIso } from '../src/console-time'

const admin={id:1,name:'林舟',email:'lin@example.com',role:'admin',status:'active',last_login:null,version:1}
const timeZones=[
  {id:'America/Los_Angeles',label:'美国太平洋时间 · 洛杉矶、旧金山、西雅图',offset:'-08:00',aliases:'United States LA Los Angeles'},
  {id:'Asia/Shanghai',label:'中国标准时间 · 上海、北京、深圳、广州',offset:'+08:00',aliases:'China Shanghai Beijing'},
  {id:'Asia/Macau',label:'中国标准时间 · 澳门',offset:'+08:00'},
  {id:'Asia/Kathmandu',label:'尼泊尔时间 · 加德满都',offset:'+05:45'},
  {id:'Australia/Lord_Howe',label:'豪勋爵岛时间 · 豪勋爵岛',offset:'+11:00'},
]
const setting={time_zones:timeZones,version:0,site_name:'OmniDuplex',time_zone:'UTC+08:00',auto_approve:false,session_hours:8,secure:true,cascade_configured:true,mcp_executor_enabled:false,provider_connections:1,mcp_connections:0,max_sessions:0,retention_days:0,active_sessions:0}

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
  await expect(page.getByText('记录账号、应用、接入凭证和平台配置变更。')).toHaveCount(0)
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
        expect(payload).toEqual({version:0,site_name:'Voice Lab',time_zone:'Asia/Shanghai',auto_approve:false,max_sessions:0,retention_days:0,confirm_retention:false})
        state={...state,version:1,site_name:'Voice Lab',time_zone:'Asia/Shanghai'}
      }else{
        expect(payload).toEqual({version:1,site_name:'Voice Lab',auto_approve:true,max_sessions:0,retention_days:0,confirm_retention:false})
        state={...state,version:2,auto_approve:true}
      }
    }
    return route.fulfill({json:state})
  })
  await page.goto('/settings')
  await page.getByRole('textbox',{name:'站点名称'}).fill('Voice Lab')
  const zone=page.getByRole('button',{name:/^时区 /})
  await expect(zone).toHaveAccessibleName('时区 选择时区')
  await expect(page.getByText('应用于所有用户的控制台时间、日期筛选和统计。固定偏移全年保持一致。')).toHaveCount(0)
  await zone.press('ArrowDown')
  const search=page.getByRole('combobox',{name:'搜索城市或时区'})
  await expect(search).toBeFocused()
  await search.fill('北京')
  await expect(page.getByRole('option')).toHaveCount(1)
  await search.press('Enter')
  await expect(zone).toHaveAccessibleName(/时区.*上海/)
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.locator('.od-brand-name')).toHaveText('Voice Lab')
  await expect(zone).toContainText('中国标准时间 · 上海、北京、深圳、广州')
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
          await expect(editor.getByRole('button',{name:'时区 选择时区',exact:true})).toBeVisible()
          await expect(editor.getByText('控制台时区',{exact:true})).toHaveCount(0)
          await expect(editor.locator('#console-zone-help')).toHaveCount(0)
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


for(const [width,theme] of [[1440,'light'],[1440,'dark'],[390,'light'],[390,'dark']] as const)
  test('中文时区搜索、旧值隐藏及无关保存 · '+width+' '+theme,async({page},testInfo)=>{
  await page.setViewportSize({width,height:width===390?844:920})
  await page.addInitScript(value=>localStorage.setItem('od-console-theme',value),theme)
  let state={...setting,time_zone:width===390?'UTC':'UTC-08:00'}
  await page.route('**/api/me',route=>route.fulfill({json:{user:admin,csrf:'test',time_zone:state.time_zone}}))
  await page.route('**/api/admin/settings',route=>{
    if(route.request().method()==='PATCH'){
      const payload=route.request().postDataJSON()
      expect(payload).not.toHaveProperty('time_zone')
      state={...state,site_name:payload.site_name,version:state.version+1}
    }
    return route.fulfill({json:state})
  })
  await page.goto('/settings')
  if(await page.locator('html').getAttribute('data-theme')!==theme){
    await page.getByRole('button',{name:/切换.*(?:色|主题)|(?:深色|浅色)模式/}).first().click()
  }
  await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
  const zone=page.getByRole('button',{name:'时区 选择时区'})
  await expect(zone).toBeVisible()
  await expect(page.getByRole('button',{name:'保存设置'})).toBeDisabled()
  await zone.click()
  const search=page.getByRole('combobox',{name:'搜索城市或时区'})
  const options=page.getByRole('option')
  await expect(options).toHaveText(timeZones.slice().sort((a,b)=>Number(a.offset.replace(':',''))-Number(b.offset.replace(':',''))||a.label.localeCompare(b.label,'zh-CN')).map(o=>o.offset+' '+o.label))
  await search.fill('＋０８：０５')
  await expect(page.getByText('没有匹配的时区')).toBeVisible()
  await page.getByRole('button',{name:'清除搜索'}).click()
  await expect(search).toHaveValue('')
  await search.fill('UTC')
  expect((await options.allTextContents()).every(label=>!/^(UTC|固定偏移)/.test(label))).toBe(true)
  await search.fill('Asia/Kathmandu')
  await expect(options).toHaveText(['+05:45 尼泊尔时间 · 加德满都'])
  await expect(page.getByRole('listbox')).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  await page.screenshot({path:testInfo.outputPath('timezone-'+width+'-'+theme+'.png')})
  await search.press('Escape')
  await expect(zone).toBeFocused()
  await page.getByRole('textbox',{name:'站点名称'}).fill('Console unchanged timezone')
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.getByText('系统设置已保存')).toBeVisible()
  await page.reload()
  await expect(zone).toBeVisible()
  await zone.click()
  await search.fill('加德满都')
  await options.click()
  await expect(page.getByRole('button',{name:/时区.*加德满都/})).toBeVisible()
  await page.reload()
  await expect(zone).toBeVisible()
})

test('API 密钥到期的地区偏移、DST 跳过及重复时刻',()=>{
  expect(consoleDateTimeToIso('2027-01-15T12:00','Asia/Kathmandu')).toBe('2027-01-15T06:15:00.000Z')
  expect(consoleDateTimeToIso('2027-06-15T12:00','Australia/Lord_Howe')).toBe('2027-06-15T01:30:00.000Z')
  expect(()=>consoleDateTimeToIso('2026-10-04T02:15','Australia/Lord_Howe')).toThrow(/不存在/)
  expect(consoleDateTimeToIso('2026-04-05T01:45','Australia/Lord_Howe')).toBe('2026-04-04T14:45:00.000Z')
  expect(()=>consoleDateTimeToIso('2027-03-14T02:15','America/Los_Angeles')).toThrow(/不存在/)
  expect(consoleDateTimeToIso('2027-11-07T01:30','America/Los_Angeles')).toBe('2027-11-07T08:30:00.000Z')
  expect(consoleDateTimeToIso('2027-01-15T12:00','UTC')).toBe('2027-01-15T12:00:00.000Z')
})
