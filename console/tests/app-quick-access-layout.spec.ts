import {expect,test,type Page} from '@playwright/test'
const sample={id:'app_demo',name:'级联测试应用',owner_id:3,creator:'演示',enabled:true,model:'cascade',version:1,active_keys:2,
  mcp_tool_count:4,description:'演示语音应用'}
type App=typeof sample
async function fixture(page:Page,{id=3,role='user',rows=[sample]}:{id?:number;role?:string;rows?:App[]}={}){
  let reads=0,status=200
  const out:string[]=[]
  page.on('websocket',socket=>out.push(socket.url()))
  page.on('request',request=>{
    const path=new URL(request.url()).pathname
    if((path.startsWith('/api/')&&request.method()!=='GET')||/\/keys$|\/tickets?$/.test(path))out.push(path)
  })
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id,username:'测试账号',role,status:'active'}}}))
  await page.route('**/api/me/apps',r=>{
    reads++
    return r.fulfill({status,json:status===200?rows:{detail:'fixture'}})
  })
  await page.route('**/api/me/apps/available-api*-models*',r=>r.fulfill({json:[]}))
  return {reads:()=>reads,setStatus:(next:number)=>{status=next},setRows:(next:App[])=>{rows=next},out}
}

for(const [width,theme] of [[1440,'light'],[1440,'dark'],[390,'light'],[390,'dark']] as const){
  test('快速接入布局、同源地址和配置检查 · '+width+' '+theme,async({page,context},info)=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(theme=>localStorage.setItem('od-theme',theme),theme)
    await context.grantPermissions(['clipboard-write','clipboard-read'])
    const own=theme==='light'
    const f=await fixture(page,{id:own?3:2,role:width===1440?'admin':'user'})
    await page.goto('/apps/app_demo')
    const connection=page.getByRole('region',{name:'快速接入'})
    const metadata=page.getByRole('region',{name:'应用信息'})
    await expect(connection).toBeVisible()
    await expect(metadata).toBeVisible()
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
    await expect(connection.getByText('Realtime WebSocket 地址')).toBeVisible()
    await expect(metadata.getByText('Realtime WebSocket 地址')).toHaveCount(0)
    await expect(metadata.getByText('4 个')).toBeVisible()
    await expect(metadata.getByText('2 把')).toBeVisible()
    const grants=metadata.getByRole('link',{name:'管理授权'})
    await expect(grants).toHaveAttribute('href','/apps/app_demo/tools')
    expect(await grants.evaluate(link=>{
      const sample=document.createElement('span')
      sample.style.color='var(--od-link)'
      link.append(sample)
      const matches=getComputedStyle(sample).color===getComputedStyle(link).color
      sample.remove()
      return matches
    })).toBe(true)
    await expect(connection.getByRole('link',{name:'查看接入文档'})).toHaveAttribute('href','/guide/app_demo')
    await expect(connection.getByRole('link',{name:'管理密钥'})).toHaveCount(own?1:0)
    await expect(page.getByRole('link',{name:'在线调试'})).toHaveCount(own?1:0)
    const [a,b]=await Promise.all([connection.boundingBox(),metadata.boundingBox()])
    expect(a&&b).toBeTruthy()
    if(width===1440){expect(b!.x).toBeGreaterThan(a!.x+a!.width);expect(Math.abs(a!.y-b!.y)).toBeLessThan(2)}
    else expect(b!.y).toBeGreaterThan(a!.y+a!.height)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    const origin=new URL(page.url()).origin.replace(/^http/,'ws')
    const address=origin+'/v1/realtime?model=cascade'
    await expect(connection.getByText(address,{exact:true})).toBeVisible()
    const copy=connection.getByRole('button',{name:'复制地址'})
    await copy.press('Enter')
    expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(address)
    await expect(connection.getByText('已复制')).toBeVisible()
    const before=f.reads()
    await connection.getByRole('button',{name:'检查接入配置'}).press('Enter')
    await expect(connection.getByRole('status')).toContainText('此检查不验证推理连接。')
    expect(f.reads()).toBe(before+1)
    if(!own)await expect(connection.getByText('可通过在线调试验证推理连接。')).toHaveCount(0)
    expect(f.out).toEqual([])
    await page.screenshot({path:info.outputPath('quick-access-'+width+'-'+theme+'.png'),fullPage:true})
  })
}

test('检查可重试读取失败，并按最新应用状态显示无密钥、停用或不支持',async({page})=>{
  const f=await fixture(page)
  await page.goto('/apps/app_demo')
  const card=page.getByRole('region',{name:'快速接入'})
  const check=card.getByRole('button',{name:'检查接入配置'})
  await expect(check).toBeVisible()
  f.setStatus(503)
  await check.click()
  await expect(card.getByRole('alert')).toContainText('无法读取配置')
  await expect(page.getByRole('region',{name:'应用信息'})).toBeVisible()
  f.setStatus(200);f.setRows([{...sample,active_keys:0}])
  await check.click()
  await expect(card.getByRole('status')).toContainText('请先创建有效密钥')
  f.setRows([{...sample,enabled:false}])
  await check.click()
  await expect(card.getByRole('status')).toContainText('请先启用应用')
  await expect(page.getByRole('link',{name:'在线调试'})).toHaveCount(0)
  f.setRows([{...sample,model:'minicpm-o'}])
  await check.click()
  await expect(card.getByRole('status')).toContainText('请检查推理模式与模型绑定')
  await expect(card.getByText('实时网关暂未开放此推理模式。')).toBeVisible()
  await expect(card.getByRole('button',{name:'复制地址'})).toHaveCount(0)
  expect(f.out).toEqual([])
})

test('应用不存在或权限失效后，不显示地址、缓存应用信息或操作',async({page})=>{
  const f=await fixture(page)
  await page.goto('/apps/other-domain-app')
  await expect(page.getByText('应用不存在或无权访问')).toBeVisible()
  await expect(page.getByRole('region',{name:'快速接入'})).toHaveCount(0)
  await page.goto('/apps/app_demo')
  await expect(page.getByRole('button',{name:'检查接入配置'})).toBeVisible()
  f.setStatus(403)
  await page.getByRole('button',{name:'检查接入配置'}).click()
  await expect(page.getByRole('heading',{name:'未能加载应用列表'})).toBeVisible()
  await expect(page.getByRole('region',{name:'应用信息'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'复制地址'})).toHaveCount(0)
  expect(f.out).toEqual([])
})
