import {chromium,expect} from '@playwright/test'

const browser=await chromium.launch()
const origin='http://127.0.0.1:5173'
const sessionRoot='/api/me/sessions/'
const tracePage=(id,kind)=>sessionRoot+id+'/'+kind
const team='app_platform_1', regular='app_platform_2', foreign='app_platform_3'
const errors=[]
async function visit(subject,width){
  const page=await browser.newPage({viewport:{width,height:width===390?844:920},reducedMotion:'reduce'})
  page.setDefaultTimeout(12000)
  page.on('pageerror',error=>errors.push(error.message))
  await page.context().addCookies([{name:'fixture',value:subject,url:origin}])
  await page.goto(origin)
  await Promise.all([
    page.waitForResponse(r=>new URL(r.url()).pathname==='/api/me'&&r.ok()),
    page.getByText('通过 SSO 登录').click()
  ])
  return page
}
async function checkReply(scope){
  await expect(scope.getByText(/本次会话未留存正文/)).toBeVisible()
  await expect(scope.getByText(/对话正文不可见/)).toHaveCount(0)
  const reply=scope.locator('.historyResponse')
  await expect(reply.locator('summary')).toContainText('fixture__lookup')
  await expect(reply.locator('summary')).toContainText('成功')
  await expect(scope.getByText('未关联回复',{exact:true})).toBeVisible()
  // The fixture predates reliable input references. The canonical UI retains
  // per-response metrics in the performance drawer, not a fabricated user turn.
  await reply.getByRole('button',{name:'性能详情'}).click()
  await expect(scope.locator('.sessionPerformance')).toContainText('首字 180 ms · 首音 310 ms')
}
async function openTrace(page){
  const rows=page.getByRole('button',{name:/^详\s*情$/})
  await rows.click()
  const drawer=page.getByRole('dialog',{name:'会话详情'})
  await checkReply(drawer)
  await expect(drawer.getByRole('heading',{name:/性能详情/})).toBeVisible()
  await page.keyboard.press('Escape')
  await drawer.locator('summary').filter({hasText:'连接参数'}).click()
  await expect(drawer.getByRole('heading',{name:'连接事件'})).toBeVisible()
  await expect(drawer.getByText('ASR 识别记录',{exact:true})).toHaveCount(0)
  await drawer.locator('summary').filter({hasText:'连接参数'}).click()
  await expect(drawer.getByRole('link',{name:'打开详情页'})).toHaveCount(0)
  await expect(drawer.getByText('fixture_prefix',{exact:false})).toHaveCount(0)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  return drawer
}
try {
  for(const [subject,role,app,session] of [
    ['member','user',team,'ses_platform_1'],
    ['owner','admin',regular,'ses_platform_2']
  ]){
    const width=role==='user'?390:1440
    const page=await visit(subject,width)
    await page.goto(origin+'/dashboard')
    await expect(page.getByRole('heading',{name:'会话记录'})).toBeVisible()
    await expect(page.getByText('共 2 条',{exact:true})).toBeVisible()
    await expect(page.getByText('域外测试应用',{exact:true})).toHaveCount(0)
    const choices=page.getByRole('combobox',{name:'筛选平台用量应用'})
    await choices.press('ArrowDown')
    const dropdown=page.locator('.ant-select-dropdown:visible')
    await expect(dropdown.getByText('域外测试应用',{exact:true})).toHaveCount(0)
    await choices.press('Escape')
    await page.getByLabel('搜索会话 ID 或应用').fill(session)
    await expect(page.getByText('共 1 条',{exact:true})).toBeVisible()
    await expect(page.getByRole('img',{name:/浏览器 1 次，SDK 1 次/})).toBeVisible()
    if(role==='user') await page.getByRole('button',{name:'切换主题'}).click()
    let drawer=await openTrace(page)
    await drawer.getByRole('link',{name:'查看应用日志'}).click()
    await expect(page).toHaveURL(origin+'/apps/'+app+'/logs')
    await expect(page.getByRole('heading',{name:'会话日志'})).toBeVisible()
    await expect(page.getByRole('link',{name:'监测'})).toBeVisible()
    const usage=await (await page.request.get(origin+'/api/me/apps/'+app+'/session-usage?days=7')).json()
    expect(usage.app_id).toBe(app)
    expect(usage.buckets.reduce((total,b)=>total+b.browser+b.sdk,0)).toBe(1)
    await expect(page.getByRole('navigation',{name:'应用详情'}).getByRole('link',{name:'API 密钥'})).toBeVisible()
    await expect(page.getByLabel('搜索会话 ID 或密钥名称',{exact:true})).toBeVisible()
    await expect(page.getByText('私有密钥标签',{exact:true})).toHaveCount(0)
    if(app===team){
      await page.getByLabel('搜索会话 ID 或密钥名称').fill('私有密钥标签')
      await expect(page.getByText('共 1 条',{exact:true})).toBeVisible()
      await page.getByRole('button',{name:/重\s*置/}).click()
    }
    drawer=await openTrace(page)
    await page.keyboard.press('Escape')
    await expect(drawer).toHaveCount(0)
    await expect(page.getByRole('button',{name:/^详\s*情$/})).toBeFocused()
    await page.goto(origin+'/sessions/'+session+'?from=app')
    if(width<=900)await page.locator('summary').filter({hasText:'连接参数'}).click()
    await expect(page.getByRole('heading',{name:'连接事件'})).toBeVisible()
    await checkReply(page)
    await expect(page.getByRole('heading',{name:/性能详情/})).toBeVisible()
    await page.reload()
    await expect(page.getByRole('link',{name:'返回应用日志'})).toHaveAttribute('href','/apps/'+app+'/logs')
    const messages=await page.request.get(origin+tracePage(session,'messages'))
    expect(messages.status()).toBe(200)
    expect((await messages.json()).items).toEqual([])
    expect((await page.request.get(origin+'/api/me/apps/'+app+'/keys')).status()).toBe(200)
    expect((await page.request.get(origin+tracePage(session,'responses'))).status()).toBe(200)
    for(const path of [
      tracePage('ses_platform_3','messages'),tracePage('ses_platform_3','responses'),tracePage('ses_platform_3','asr-calls'),tracePage('ses_platform_3','mcp-calls'),
      tracePage('ses_unknown','responses'),tracePage(session,'mcp-calls')+'?response_ref='+String(role==='user'?2:1).padStart(64,'0'),
      '/api/me/sessions/ses_platform_3','/api/me/apps/'+foreign+'/session-usage',
      '/api/me/apps/'+foreign+'/sessions','/api/me/apps/'+foreign+'/keys'
    ]) expect((await page.request.get(origin+path)).status()).toBe(404)
    const {csrf}=await (await page.request.get(origin+'/api/me')).json()
    const ticket=await page.request.post(origin+'/v1/realtime/tickets',{
      headers:{Origin:origin,'X-CSRF-Token':csrf},data:{app_id:app}
    })
    expect(ticket.status()).toBe(204)
    const foreignTicket=await page.request.post(origin+'/v1/realtime/tickets',{
      headers:{Origin:origin,'X-CSRF-Token':csrf},data:{app_id:foreign}
    })
    expect(foreignTicket.status()).toBe(404)
    await page.goto(origin+'/apps/'+foreign+'/logs')
    await expect(page.getByText('应用不存在或无权访问',{exact:true})).toBeVisible()
    await page.getByRole('link',{name:'通知',exact:true}).click()
    await expect(page).toHaveURL(origin+'/alerts')
    if(role==='user')await expect(page.getByText('需要管理员权限')).toBeVisible()
    else await expect(page.getByRole('heading',{name:'告警中心'})).toBeVisible()
    await page.close()
  }
  expect(errors).toEqual([])
  console.log('Two OIDC roles, two same-issuer owners, both browser entry points and one isolated foreign issuer verified against PostgreSQL.')
}finally{
  await browser.close()
}
