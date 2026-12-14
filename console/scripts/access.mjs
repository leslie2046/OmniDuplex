import {chromium, expect} from '@playwright/test'
const browser=await chromium.launch()
const origin='http://127.0.0.1:5173'
const errors=[]
async function visit(subject,width){
  const page=await browser.newPage({viewport:{width,height:900},reducedMotion:'reduce'})
  page.setDefaultTimeout(45000)
  page.on('pageerror',err=>{errors.push(err.message);console.error(err.message)})
  await page.context().addCookies([{name:'fixture',value:subject,url:origin}])
  await page.goto(origin,{waitUntil:'domcontentloaded'})
  await page.getByText('通过 OIDC 登录').click()
  return page
}
async function check(page){
  expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBe(true)
}
try {
  const member=await visit('member',390)
  await expect(member.getByText('等待管理员审批')).toBeVisible()
  await check(member)
  const admin=await visit('owner',1440)
  await expect(admin.getByText('平台用户')).toBeVisible()
  await check(admin)
  await admin.getByRole('button',{name:/批\s*准/}).click()
  await admin.getByRole('dialog').getByRole('button',{name:/批\s*准/}).click()
  await expect(admin.getByRole('dialog')).toHaveCount(0)
  await member.getByText('刷新审批状态').click()
  await expect(member.getByRole('heading',{name:'我的账户'})).toBeVisible()
  await check(member)
  await member.setViewportSize({width:320,height:800})
  await member.getByRole('button',{name:'切换侧栏'}).click()
  const navigation=member.getByRole('navigation',{name:'控制台'})
  await navigation.getByRole('link',{name:'我的应用'}).click()
  await expect(navigation).toBeHidden()
  const modal=member.getByRole('dialog').last()
  const confirm=modal.locator('.ant-modal-footer .ant-btn-primary')
  await member.getByRole('link',{name:'创建应用',exact:true}).click()
  await expect(member.getByRole('heading',{name:'基本信息'})).toBeVisible()
  await member.getByLabel('应用名称').fill('语音测试')
  await member.getByRole('button',{name:/创\s*建\s*应\s*用/}).click()
  await expect(member.locator('pre.snippet')).toContainText('OMNIDUPLEX_API_KEY')
  const appNav=member.getByRole('navigation',{name:'应用详情'})
  await appNav.getByRole('link',{name:'模型配置'}).click()
  await expect(member.getByRole('heading',{name:'当前生效配置'})).toBeVisible()
  await expect(member.getByRole('button',{name:/保存模型配置/})).toBeDisabled()
  await appNav.getByRole('link',{name:'快速接入'}).click()
  await expect(member.locator('pre.snippet')).toContainText('OMNIDUPLEX_API_KEY')
  for(const width of [320,390,1000,1440]){
    await member.setViewportSize({width,height:width>900?920:844})
    await check(member)
    await member.getByRole('button',{name:'切换主题'}).click()
    await check(member)
  }
  await member.setViewportSize({width:320,height:800})
  const event=await member.evaluate(async()=>{
    const {csrf}=await (await fetch('/api/me')).json()
    const ticket=await fetch('/v1/realtime/tickets',{
      method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},
      body:JSON.stringify({app_id:location.hash.split('/')[1]})
    })
    if(ticket.status!==204)throw Error('Ticket failed: '+ticket.status)
    return new Promise((resolve,reject)=>{
      const ws=new WebSocket('ws://'+location.host+'/v1/realtime')
      const timer=setTimeout(()=>{ws.close();reject(Error('Realtime timeout'))},10000)
      ws.onopen=()=>ws.send(JSON.stringify({type:'session.update',session:{model:'cascade-local'}}))
      ws.onmessage=e=>{clearTimeout(timer);resolve(JSON.parse(e.data));ws.close()}
      ws.onclose=()=>{clearTimeout(timer);reject(Error('Realtime closed'))}
    })
  })
  expect(event.session.model).toBe('cascade-local')
  await member.getByRole('link',{name:/日\s*志/}).click()
  await expect(member.getByRole('heading',{name:'会话日志'})).toBeVisible()
  await expect(member.getByText('共 1 条')).toBeVisible()
  for(const width of [320,390,901,1440]){
    await member.setViewportSize({width,height:width>900?920:844})
    for(let theme=0;theme<2;theme++){
      await check(member)
      const detail=member.getByRole('button',{name:/详\s*情/})
      await detail.focus()
      await member.keyboard.press('Enter')
      await expect(member.getByRole('dialog').getByText('连接信息')).toBeVisible()
      await expect(member.getByRole('dialog').getByText(/^ses_/)).toBeVisible()
      await check(member)
      await member.keyboard.press('Escape')
      await expect(member.getByRole('dialog')).toHaveCount(0)
      await expect(detail).toBeFocused()
      await member.getByRole('button',{name:'切换主题'}).click()
    }
  }
  await member.setViewportSize({width:320,height:800})
  await member.getByLabel('搜索会话 ID 或密钥名称').fill('not-found')
  await expect(member.getByText('没有匹配的会话')).toBeVisible()
  await member.getByRole('button',{name:/重\s*置/}).click()
  await expect(member.getByText('共 1 条')).toBeVisible()
  await appNav.getByRole('link',{name:'API 密钥',exact:true}).click()
  await member.getByText('创建密钥').click()
  await modal.locator('input').first().fill('移动端')
  await confirm.click()
  let first
  for(const rotate of [false,true]){
    if(rotate){
      await member.getByRole('button',{name:/轮\s*换/}).click()
      await confirm.click()
    }
    await expect(modal.getByText('我已保存')).toBeVisible()
    const secret=await modal.locator('.snippet').first().innerText()
    expect(secret.length>32 && secret!==first).toBe(true)
    first=secret
    await check(member)
    await modal.getByText('我已保存').click()
    await expect(modal).toHaveCount(0)
    expect((await member.locator('body').innerText()).includes(secret)).toBe(false)
  }
  await member.getByRole('button',{name:/吊\s*销/}).click()
  await confirm.click()
  await expect(member.getByText('已吊销',{exact:true}).filter({visible:true})).toHaveCount(2)
  const keyCards=member.locator('.keyCards')
  const keyName=keyCards.getByRole('button',{name:'移动端',exact:true}).first()
  await keyName.click()
  await expect(member.getByRole('dialog').getByText('权限范围')).toBeVisible()
  await member.keyboard.press('Escape')
  await expect(keyName).toBeFocused()
  await member.getByLabel('搜索用途或密钥前缀').fill('not-found')
  await expect(member.getByText('没有匹配的密钥')).toBeVisible()
  await member.getByRole('button',{name:'清除筛选'}).click()
  await expect(member.getByText('共 2 条')).toBeVisible()
  await check(member)
  await admin.setViewportSize({width:320,height:800})
  await admin.getByRole('button',{name:'切换主题'}).click()
  await check(admin)
  await admin.locator('article').filter({hasText:'周瑶'}).getByRole('button',{name:/管\s*理/}).click()
  await admin.getByRole('button',{name:/禁\s*用/}).click()
  await admin.locator('.ant-modal-footer').getByRole('button',{name:/禁\s*用/}).click()
  await expect(admin.getByRole('dialog')).toHaveCount(0)
  await member.reload()
  await member.getByText('通过 OIDC 登录').click()
  await expect(member.getByText('账号已禁用')).toBeVisible()
  await admin.getByRole('button',{name:/账号菜单/}).click()
  await admin.getByRole('menuitem',{name:'退出登录'}).click()
  await expect(admin.getByText('登录控制台')).toBeVisible()
  expect(errors).toEqual([])
  console.log('OIDC, approval, applications, key lifecycle, revocation and logout passed')
}finally{await browser.close()}
