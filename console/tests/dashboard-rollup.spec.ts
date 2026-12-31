import {expect,test,type Page} from '@playwright/test'

const a={id:'app_browser',name:'浏览器应用',owner:'本人',owned:true}
const b={id:'app_sdk',name:'SDK 应用',owner:'同域成员',owned:false}
const catalog=[{id:a.id,name:a.name},{id:b.id,name:b.name}]
const stamp=new Date().toISOString()
const row=(app:typeof a,role:'admin'|'user'='user')=>({id:'session_'+app.id,app_id:app.id,app_name:app.name,
  user_id:app.owned?1:27,owner:app.owner,owned:app.owned,
  user_username:app.owned?'demo':'同域成员',
  source:app.owned?'browser':'sdk',status:app.owned?'open':'ended',active:app.owned,
  started_at:stamp,ended_at:app.owned?null:stamp,duration_seconds:app.owned?null:12})

async function fixture(page:Page,role:'admin'|'user',empty=false,tokenValues:(number|null)[]=[7880,2250],usageValues=[1,1],comparison?: (params:URLSearchParams)=>unknown){
  let next:URLSearchParams|null=null
  let calls=0
  await page.route('**/api/me',r=>r.fulfill({json:{user:{id:1,name:'演示',username:'demo',role,status:'active'},csrf:'test'}}))
  await page.route('**/api/me/dashboard?*',r=>{
    calls++
    const p=new URL(r.request().url()).searchParams
    next=p
    const apps=empty?[]:[a,b]
    const app=p.get('app_id'), term=p.get('q')?.trim()
    const rows=[a,b].filter(x=>!term||x.name.includes(term)).map(x=>row(x,role))
    return r.fulfill({json:{session_history_scope:"issuer",platform_apps:catalog,apps,start:stamp.slice(0,10),end:stamp.slice(0,10),
      sessions:app==='removed'?0:app===a.id?usageValues[0]:app===b.id?usageValues[1]:usageValues[0]+usageValues[1],active_sessions:app===b.id?0:1,completed_sessions:app===a.id?0:1,turns:4,
      input_tokens:tokenValues[0],output_tokens:tokenValues[1],browser_sessions:app===b.id||app==='removed'?0:usageValues[0],
      sdk_sessions:app===a.id||app==='removed'?0:usageValues[1],closed_duration_seconds:comparison?120:24,
      active_users:2,avg_ttfa_ms:203,measured_attempts:2,ready_sessions:2,
      ...(comparison?{comparison:comparison(p)}:{}),hours:[
        {hour:`${stamp.slice(0,10)}T00:00:00Z`,sessions:1,completed_sessions:1,turns:3},
        {hour:`${stamp.slice(0,10)}T01:00:00Z`,sessions:1,completed_sessions:0,turns:1},
      ],rows,total:rows.length}})
  })
  return {request:()=>next,calls:()=>calls}
}

for(const role of ['admin','user'] as const)test('平台汇总和明细共享同域目录，仍各自筛选 · '+role,async({page})=>{
  const {request}=await fixture(page,role)
  await page.goto('/dashboard')
  await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
  await expect(page.getByText(/平台汇总 · 当前身份域|统计时区/)).toHaveCount(0)
  await expect(page.locator('.dashboardFreshness')).toContainText('最近更新')
  await expect(page.locator('.dashboardFreshness [role=status]')).toHaveCSS('text-align','end')
  const aggregate=page.getByRole('combobox',{name:'筛选平台用量应用'})
  await aggregate.press('ArrowDown')
  const dropdown=page.locator('.ant-select-dropdown:visible')
  await expect(dropdown.getByText('全部应用',{exact:true})).toBeVisible()
  await expect(dropdown.getByText('平台 · 全部应用',{exact:true})).toHaveCount(0)
  await dropdown.getByText('SDK 应用',{exact:true}).click()
  await expect(page.getByRole('img',{name:/浏览器 0 次，SDK 1 次/})).toBeVisible()
  expect(request()?.get('app_id')).toBe(b.id)
  expect(request()?.get('detail_app_id')).toBeNull()
  const records=page.getByRole('region',{name:'会话记录',exact:true})
  await expect(records).toBeVisible()
  await expect(records.getByRole('combobox')).toHaveCount(0)
  await expect(records.getByRole('columnheader')).toHaveText(['会话 ID','应用','用户','状态','开始时间','结束时间','操作'])
  await expect(records.getByRole('row').filter({hasText:'SDK 应用'}).getByRole('cell').nth(2)).toHaveText('同域成员')
  await expect(records.getByRole('row').filter({hasText:'浏览器应用'}).getByRole('cell').nth(2)).toHaveText('demo')
  const local=new Date(Date.parse(stamp)+8*3600000).toISOString().slice(0,19).replace('T',' ')
  await expect(records.getByRole('row').filter({hasText:'SDK 应用'}).getByRole('cell').nth(5)).toHaveText(local)
  await expect(records.getByRole('row').filter({hasText:'浏览器应用'}).getByRole('cell').nth(5)).toHaveText('—')
  await records.getByRole('textbox',{name:/搜索会话 ID/}).fill('浏览器应用')
  await expect.poll(()=>request()?.get('q')).toBe('浏览器应用')
  await expect(records.getByRole('row').filter({hasText:'SDK 应用'})).toHaveCount(0)
  expect(request()?.get('app_id')).toBe(b.id)
  await expect(page.getByRole('img',{name:/浏览器 0 次，SDK 1 次/})).toBeVisible()
})

test('有平台汇总但无本人应用仍显示首次使用，空样本时不画饼',async({page})=>{
  await fixture(page,'user',true)
  await page.goto('/dashboard')
  await expect(page.getByRole('heading',{name:'开始第一次通话'})).toBeVisible()
  await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
  await expect(page.getByText('SDK 应用',{exact:true}).filter({visible:true})).toBeVisible()
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{session_history_scope:'issuer',apps:[],platform_apps:catalog,start:'2026-12-19',end:'2026-12-19',
    sessions:0,browser_sessions:0,sdk_sessions:0,closed_duration_seconds:0,hours:[],rows:[],total:0}}))
  await page.reload()
  await expect(page.getByText('所选时间范围没有可统计的会话')).toBeVisible()
  await expect(page.getByRole('img',{name:/按接入方式统计/})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'开始第一次通话'})).toBeVisible()
})


test('旧 API 不会把个人统计误标为平台汇总',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:2,name:'用户',role:'user',status:'active'},auto_approve:false}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{apps:[],start:'2026-12-19',end:'2026-12-19',
    sessions:42,browser_sessions:20,sdk_sessions:22,closed_duration_seconds:0,hours:[],rows:[],total:0}}))
  await page.goto('/dashboard')
  await expect(page.getByText('当前 Console API 版本不支持平台汇总，请同步更新 Console API 和 Web。')).toBeVisible()
  await expect(page.getByRole('heading',{name:'用量分布'})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'我的应用会话'})).toBeVisible()
})


test('已支持平台汇总的旧 API 不会误标同域会话明细',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/dashboard?*',r=>r.fulfill({json:{apps:[a],platform_apps:catalog,start:'2026-12-19',end:'2026-12-19',
    sessions:2,browser_sessions:1,sdk_sessions:1,closed_duration_seconds:0,hours:[],rows:[row(a)],total:1}}))
  await page.goto('/dashboard')
  await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
  await expect(page.getByRole('heading',{name:'我的应用会话'})).toBeVisible()
  await expect(page.getByText(/当前 Console API 版本未提供平台会话记录/)).toBeVisible()
  await expect(page.getByRole('region',{name:'我的应用会话'}).getByRole('combobox')).toHaveCount(0)
})

test('已完成会话趋势、联动数据点、Token 明细和刷新频率',async({page})=>{
  const {calls}=await fixture(page,'admin')
  await page.clock.install({time:new Date(stamp)})
  await page.goto('/dashboard')
  const sessions=page.getByRole('region',{name:'每小时会话数',exact:true})
  const chart=sessions.getByLabel('每小时已完成会话数图表')
  await chart.focus()
  await chart.press('Home')
  await chart.press('Enter')
  await expect(sessions.locator('.od-hourly-tooltip')).toContainText('已完成')
  await expect(sessions.locator('.od-hourly-tooltip dd')).toHaveText('1')
  await expect(sessions).not.toContainText('进行中')
  await expect(page.getByRole('region',{name:'每小时对话轮数'}).locator('.od-hourly-tooltip dd')).toHaveText('3')
  await chart.press('Escape')
  await expect(sessions.locator('.od-hourly-tooltip')).toHaveCount(0)
  await page.getByRole('button',{name:'Token 用量口径'}).click()
  const tokenDetails=page.getByRole('dialog',{name:'Token 用量'})
  await expect(tokenDetails).toContainText('10,130')
  await tokenDetails.getByRole('button',{name:'Close',exact:true}).click()
  await expect(tokenDetails).toBeHidden()
  await expect(page.getByRole('region',{name:'Token 用量'})).toContainText('10.1 K')
})

for(const [width,theme] of [[1440,'light'],[390,'dark']] as const){
  test(`Token 的 K/M/B 使用与时长相同的小号常规字，数字不缩小 · ${width} ${theme}`,async({page})=>{
    await page.setViewportSize({width,height:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    await fixture(page,'admin',false,[9800,1_200_000])
    await page.goto('/dashboard')
    const token=page.getByRole('region',{name:'Token 用量'})
    const units=token.locator('dd small')
    const reference=page.getByRole('region',{name:'通话时长'}).locator('.dashboardNumber small')
    const font=(element:Element)=>[getComputedStyle(element).fontSize,getComputedStyle(element).fontWeight]
    await expect(units).toHaveText(['M','K','M'])
    for(const unit of await units.all()){
      expect(await unit.evaluate(font)).toEqual(await reference.evaluate(font))
      expect(await unit.evaluate(el=>parseFloat(getComputedStyle(el).fontSize)<parseFloat(getComputedStyle(el.parentElement!).fontSize))).toBe(true)
    }
    await expect(token.getByText('—',{exact:true})).toBeVisible()
    await fixture(page,'admin',false,[1_400_000_000,15])
    await page.reload()
    await expect(units).toHaveText(['B','B'])
    await expect(token.getByText('15',{exact:true})).toBeVisible()
  })
}

test('关闭定时刷新后可手动刷新，也可重启定时任务',async({page})=>{
  const {calls}=await fixture(page,'admin')
  await page.addInitScript(()=>localStorage.setItem('od-dashboard-refresh:1','0'))
  await page.clock.install({time:new Date('2026-12-20T08:30:00Z')})
  await page.goto('/dashboard')
  await expect(page.getByRole('region',{name:'会话数',exact:true})).toBeVisible()
  const before=calls()
  await page.clock.fastForward(31000)
  expect(calls()).toBe(before)
  await page.getByRole('button',{name:'刷新仪表盘',exact:true}).click()
  await expect.poll(calls).toBe(before+1)
  await page.locator('.dashboardRefresh .ant-select').click()
  await page.locator('.ant-select-dropdown:visible').getByText('30 秒',{exact:true}).click()
  await expect.poll(()=>page.evaluate(()=>localStorage.getItem('od-dashboard-refresh:1'))).toBe('30')
  await page.clock.fastForward(31000)
  await expect.poll(calls).toBeGreaterThan(before+1)
  await page.locator('.dashboardRefresh .ant-select').click()
  await page.locator('.ant-select-dropdown:visible').getByText('关闭',{exact:true}).click()
  await expect.poll(()=>page.evaluate(()=>localStorage.getItem('od-dashboard-refresh:1'))).toBe('0')
  const stopped=calls()
  await page.clock.fastForward(31000)
  expect(calls()).toBe(stopped)
})

for(const width of [1440,390])for(const theme of ['light','dark'] as const){
  test(`仪表盘用量分布 · 单空心圆环、分段与交互 · ${width} ${theme}`,async({page},info)=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    await fixture(page,width===390?'user':'admin',false,[7880,2250],[42,8])
    await page.goto('/dashboard')
    const card=page.getByRole('region',{name:'用量分布'})
    const chart=card.getByRole('img',{name:/浏览器 42 次，SDK 8 次/})
    await expect(chart).toBeVisible()
    const arcs=chart.locator('circle')
    await expect(arcs).toHaveCount(2)
    expect(await arcs.evaluateAll(nodes=>nodes.map(node=>{
      const r=Number(node.getAttribute('r'))
      const stroke=parseFloat(getComputedStyle(node).strokeWidth)
      const outer=r+stroke/2,inner=r-stroke/2
      return [node.getAttribute('cx'),node.getAttribute('cy'),outer,inner/outer,node.getAttribute('stroke-dasharray'),node.getAttribute('stroke-dashoffset')]
    }))).toEqual([['50','50',50,.64,'84 16','0'],['50','50',50,.64,'16 84','-84']])
    await expect(chart.locator('text')).toHaveCount(0) // center intentionally empty
    const browser=card.getByRole('button',{name:/浏览器.*42 次.*84%/})
    const sdk=card.getByRole('button',{name:/SDK.*8 次.*16%/})
    await expect(browser).toBeVisible()
    await expect(sdk).toBeVisible()
    await expect(card.locator('figure')).not.toHaveAttribute('data-selected',/browser|sdk/)
    await card.screenshot({path:info.outputPath('usage-donut.png'),animations:'disabled'})
    await browser.focus()
    await browser.press('Enter')
    await expect(browser).toHaveAttribute('aria-pressed','true')
    await expect(card.locator('figure')).toHaveAttribute('data-selected','browser')
    await sdk.focus()
    await expect(card.locator('figure')).toHaveAttribute('data-selected','sdk')
    await sdk.blur()
    await expect(card.locator('figure')).toHaveAttribute('data-selected','browser')
    await browser.press('Enter')
    await browser.blur()
    await expect(browser).toHaveAttribute('aria-pressed','false')
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
    // Filtering to one source must still display a full hollow ring.
    const aggregate=page.getByRole('combobox',{name:'筛选平台用量应用'})
    await aggregate.press('ArrowDown')
    await page.locator('.ant-select-dropdown:visible').getByText('SDK 应用',{exact:true}).click()
    const filtered=card.getByRole('img',{name:/浏览器 0 次，SDK 8 次/})
    await expect(filtered).toBeVisible()
    const filteredArcs=filtered.locator('circle')
    await expect(filteredArcs).toHaveCount(1)
    await expect(filteredArcs.first()).toHaveAttribute('stroke-dasharray','100 0')
    await expect(filteredArcs.first()).toHaveAttribute('r','41')
  })
}

const validComparison={start:'2026-12-19',end:'2026-12-19',cutoff:'2026-12-19T08:30:00Z',sessions:12.5,turns:-65.4,
  total_tokens:7,duration:0,avg_ttfa_ms:-20,connection_success_pp:2,active_users:-25}

for(const width of [1440,390])for(const theme of ['light','dark'] as const){
  test(`仪表盘环比仅显示七项总指标 · ${width} ${theme}`,async({page},info)=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    const {request}=await fixture(page,'admin',false,[7880,2250],[42,8],p=>p.get('app_id')?
      {...validComparison,sessions:null,turns:null,total_tokens:null,duration:null,avg_ttfa_ms:null,connection_success_pp:null,active_users:null}:
      p.get('start')==='2026-12-14'?{...validComparison,start:'2026-12-07',end:'2026-12-13',cutoff:'2026-12-13T08:30:00Z'}:validComparison)
    await page.clock.install({time:new Date('2026-12-20T08:30:00Z')})
    await page.goto('/dashboard')
    const trend=page.locator('.dashboardComparison')
    await expect(trend).toHaveCount(7)
    const card=(name:string)=>page.getByRole('region',{name,exact:true})
    const session=card('会话数').locator('.dashboardComparison')
    await expect(session).toHaveText('+12.5%')
    await expect(session).toHaveAttribute('data-direction','up')
    await expect(session.locator('svg path')).toHaveAttribute('d','M3 17L9 11L13 15L21 7M15 7H21V13')
    const turns=card('对话轮数').locator('.dashboardComparison')
    await expect(turns).toHaveText('−65.4%')
    await expect(turns).toHaveAttribute('data-direction','down')
    await expect(turns.locator('svg path')).toHaveAttribute('d','M3 7L9 13L13 9L21 17M15 17H21V11')
    await expect(card('会话数').locator('.dashboardSessionSplit .dashboardComparison')).toHaveCount(0)
    await expect(card('Token 用量').locator('.dashboardComparison')).toHaveCount(1)
    const tokenCard=card('Token 用量')
    const tokenBadge=tokenCard.locator('.dashboardMetricTitle > .dashboardComparison')
    await expect(tokenBadge).toHaveText('+7.0%')
    await expect(tokenCard.locator('dl .dashboardComparison')).toHaveCount(0)
    const tokenTotal=tokenCard.locator('dl>div').filter({has:page.getByText('总量',{exact:true})}).locator('dd')
    const tokenBadgeId=await tokenBadge.getAttribute('id')
    expect(tokenBadgeId).toBeTruthy()
    await expect(tokenTotal).toHaveAttribute('aria-describedby',tokenBadgeId!)
    expect(await tokenBadge.evaluate(element=>{
      const title=element.parentElement!.getBoundingClientRect()
      return Math.abs(title.right-element.getBoundingClientRect().right)<=1
    })).toBe(true)
    await expect(page.locator('.dashboardNumber .dashboardComparison')).toHaveCount(6)
    // All seven values, including downward and flat trends, use the shared success token.
    expect(await trend.evaluateAll(elements=>{
      const probe=document.createElement('span')
      probe.style.color='var(--od-success)'
      document.body.append(probe)
      const green=getComputedStyle(probe).color
      probe.remove()
      return elements.every(el=>getComputedStyle(el).color===green&&
        getComputedStyle(el.querySelector('span')!).color===green&&
        (!el.querySelector('svg')||getComputedStyle(el.querySelector('svg')!).color===green&&
          getComputedStyle(el.querySelector('path')!).stroke===green))
    })).toBe(true)
    await expect(card('用量分布').locator('.dashboardComparison')).toHaveCount(0)
    await expect(card('通话时长').locator('.dashboardComparison')).toHaveText('0.0%')
    await expect(card('通话时长').locator('.dashboardComparison svg')).toHaveCount(0)
    await expect(card('平均首音延迟').locator('.dashboardComparison')).toHaveAttribute('data-tone','positive')
    await expect(card('连接成功率').locator('.dashboardComparison')).toHaveText('+2.0 个百分点')
    await expect(card('活跃用户数').locator('.dashboardComparison')).toHaveText('−25.0%')
    await expect(page.locator('.dashboardComparisonPeriod')).toHaveText('对比区间 2026-12-19 至 2026-12-19 16:30')
    await expect(page.getByText(/较上一周期/)).toHaveCount(0)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
    await page.locator('.dashboardStats').screenshot({path:info.outputPath('dashboard-comparison.png'),animations:'disabled'})
    await page.getByRole('combobox',{name:'时间范围',exact:true}).press('ArrowDown')
    await page.locator('.ant-select-dropdown:visible').getByText('近 7 天',{exact:true}).click()
    await expect.poll(()=>request()?.get('start')).toBe('2026-12-14')
    await expect(page.locator('.dashboardComparisonPeriod')).toHaveText('对比区间 2026-12-07 至 2026-12-13 16:30')
    await page.getByRole('combobox',{name:'筛选平台用量应用'}).press('ArrowDown')
    await page.locator('.ant-select-dropdown:visible').getByText('SDK 应用',{exact:true}).click()
    await expect.poll(()=>request()?.get('app_id')).toBe(b.id)
    await expect(trend).toHaveCount(0)
    await expect(tokenTotal).not.toHaveAttribute('aria-describedby',/.+/)
    await expect(card('会话数').locator('.dashboardNumber')).toHaveText('8')
    await expect(card('Token 用量')).toContainText('10.1 K')
  })
}

test('旧接口或无可比期间不显示环比',async({page})=>{
  await fixture(page,'user',false,[7880,2250],[1,1],()=>null)
  await page.goto('/dashboard')
  await expect(page.getByRole('region',{name:'会话数',exact:true})).toBeVisible()
  await expect(page.locator('.dashboardComparison, .dashboardComparisonPeriod')).toHaveCount(0)
})

for(const tokenValues of [[0,0],[null,null]])test('Token 总量为零或未知时标题环比与关联描述均隐藏 · '+String(tokenValues[0]),async({page})=>{
  await fixture(page,'admin',false,tokenValues,[1,1],()=>validComparison)
  await page.goto('/dashboard')
  const token=page.getByRole('region',{name:'Token 用量',exact:true})
  const total=token.locator('dl>div').filter({has:page.getByText('总量',{exact:true})}).locator('dd')
  await expect(total).toHaveText(tokenValues[0]===0?'0':'—')
  await expect(token.locator('.dashboardComparison')).toHaveCount(0)
  await expect(total).not.toHaveAttribute('aria-describedby',/.+/)
})

for(const role of ['user','admin'] as const)test('根路径进入仪表盘，保留账户直链 · '+role,async({page})=>{
  await fixture(page,role)
  await page.goto('/')
  await expect(page.getByRole('heading',{name:'仪表盘'})).toBeVisible()
  await expect(page.locator('.od-nav [aria-current=page]')).toHaveText('仪表盘')
  await expect(page.getByRole('heading',{name:'会话记录'})).toBeVisible()
  await page.goto('/me')
  await expect(page.getByRole('heading',{name:'我的账户'})).toBeVisible()
})

for(const width of [1440,390])test('搜索加载、无匹配及清空保留记录区位置和焦点 · '+width,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  await fixture(page,'admin')
  let release!:()=>void
  const waiting=new Promise<void>(resolve=>{release=resolve})
  await page.route('**/api/me/dashboard?*',async r=>{
    if(new URL(r.request().url()).searchParams.get('q')==='aaa')await waiting
    await r.fallback()
  })
  await page.goto('/')
  const records=page.locator('.dashboardRecords')
  const search=records.getByRole('textbox')
  await expect(search).toBeVisible()
  await search.evaluate(el=>el.scrollIntoView({block:'center'}))
  await search.focus()
  const position=()=>search.evaluate(el=>Math.round(el.getBoundingClientRect().top))
  const before=await position()
  expect(await page.evaluate(()=>window.scrollY)).toBeGreaterThan(0)
  const check=async()=>{
    await expect(search).toBeFocused()
    expect(await position()).toBe(before)
  }
  await search.pressSequentially('aaa')
  try{
    await expect(records).toHaveAttribute('aria-busy','true')
    await check()
  }finally{release()}
  await expect(records.getByText('没有匹配的会话')).toBeVisible()
  await check()
  await search.clear()
  await expect(records.getByText('共 2 条')).toBeVisible()
  await check()
})
