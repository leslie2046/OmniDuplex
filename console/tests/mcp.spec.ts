import { expect,test } from '@playwright/test'
import type { ApiResponse } from '../src/api-contract'

type Catalog=ApiResponse<'/api/admin/mcp'>
type Server=Catalog['servers'][number]
const admin={id:1,name:'管理员',role:'admin',status:'active',version:1}
const root='/api/admin/mcp'
const fixture:Server={id:'mc_example',name:'聚合数据',label:'juhe',enabled:true,version:1,configured:true,
  endpoint_host:'mcp.example.test',endpoint_preview:'https://mcp.example.test/******?token=********',
  has_authorization:true,authorization_preview:'Bearer ********',discovered_at:'2026-12-15T12:00:00Z',
  app_count:1,tools:[{id:'mt_weather',name:'get_weather',enabled:true,app_count:1,description:'查询实时天气',
    schema_json:JSON.stringify({type:'object',properties:{city:{type:'string',description:'城市名称'}},required:['city']}).replace(/[^\x00-\x7f]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'))}]}

test('MCP V3 卡片、目录、参数弹窗与安全脱敏编辑',async({page},info)=>{
  let server={...fixture},writes=0,discoveries=0,inspections=0
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/mcp',r=>r.fulfill({json:{executor_enabled:true,servers:[server]}}))
  await page.route('**/api/admin/mcp/mc_example',r=>{
    writes++
    const body=r.request().postDataJSON()
    expect(body.endpoint).toBeUndefined()
    expect(body.authorization).toBeUndefined()
    server={...server,name:body.name,version:server.version+1}
    return r.fulfill({json:server})
  })
  await page.route('**/api/admin/mcp/mc_example/discover',r=>{
    discoveries++;server={...server,version:server.version+1}
    return r.fulfill({json:server})
  })
  await page.route('**/api/admin/mcp/mc_example/tools/**',r=>{inspections++;return r.fulfill({status:500})})
  await page.goto('/mcp')
  const card=page.getByRole('button',{name:/聚合数据.*引用 1 个应用/})
  await expect(card).toBeVisible()
  await expect(card).not.toContainText('mcp.example.test')
  await expect(card).not.toContainText('get_weather')
  await info.attach('mcp-v3-cards',{body:await page.screenshot(),contentType:'image/png'})
  await card.click()
  const drawer=page.getByRole('dialog',{name:/聚合数据/})
  await expect(drawer).toBeVisible()
  await expect(drawer.getByText(fixture.endpoint_preview!)).toBeVisible()
  await expect(drawer.getByRole('switch',{name:'开放 get_weather'})).toBeChecked()
  await expect(drawer.getByRole('button',{name:/工具白名单|Schema \/ 测试/})).toHaveCount(0)
  await info.attach('mcp-v3-directory',{body:await page.screenshot(),contentType:'image/png'})
  await drawer.getByRole('button',{name:/get_weather/}).click()
  const details=page.getByRole('dialog',{name:'工具详情'})
  await expect(details.getByText('查询实时天气')).toBeVisible()
  await expect(details.getByText('city',{exact:true})).toBeVisible()
  await expect(details.getByText('必填')).toBeVisible()
  expect(inspections).toBe(0)
  await details.getByText('查看原始 Schema').click()
  await expect(details.locator('pre')).toContainText('properties')
  await expect(details.locator('pre')).toContainText('城市名称')
  await expect(details.locator('pre')).not.toContainText('\\u57ce')
  await expect(details.getByText('仅展示工具声明，不会实际执行 MCP 调用。')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(details).toHaveCount(0)
  await drawer.getByRole('button',{name:'管理服务'}).click()
  const editor=page.getByRole('dialog',{name:'管理服务'})
  await expect(editor.getByLabel('Endpoint')).toHaveValue(fixture.endpoint_preview!)
  const hint=editor.getByText('保存后将自动更新工具目录。')
  await expect(editor.getByText(/支持 Streamable HTTP|更新工具目录/)).toHaveCount(0)
  await editor.getByLabel('服务标识',{exact:true}).fill('juhe_2')
  await expect(hint).toBeVisible()
  await editor.getByLabel('服务标识',{exact:true}).fill(fixture.label)
  await expect(hint).toHaveCount(0)
  await expect(editor.getByLabel('Authorization（可选）')).toHaveValue('Bearer ********')
  await expect(editor.getByRole('button',{name:'更换'})).toHaveCount(0)
  await info.attach('mcp-v3-connection',{body:await page.screenshot(),contentType:'image/png'})
  await editor.getByLabel('Endpoint').fill(fixture.endpoint_preview!+'x')
  await expect(hint).toBeVisible()
  await editor.getByRole('button',{name:/^保\s*存$/}).click()
  await expect(editor.getByText(/不要保留脱敏占位符/)).toBeVisible()
  expect(writes).toBe(0)
  await editor.getByLabel('Endpoint').fill(fixture.endpoint_preview!)
  await editor.getByLabel('服务名称').fill('聚合数据 MCP')
  await expect(hint).toHaveCount(0)
  await editor.getByRole('button',{name:/^保\s*存$/}).click()
  await expect(editor).toHaveCount(0)
  await expect(drawer.getByText('聚合数据 MCP',{exact:true})).toBeVisible()
  expect(writes).toBe(1)
  const update=drawer.getByRole('button',{name:/更\s*新/})
  await update.click()
  await expect.poll(()=>discoveries).toBe(1)
  await expect(update).toBeEnabled()
  // Do not focus the button from the test: the actual UI must restore focus.
  await expect(update).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveCount(0)
  const updatedCard=page.getByRole('button',{name:/聚合数据 MCP.*引用 1 个应用/})
  await expect(updatedCard).toBeVisible()
  await expect(updatedCard).toBeFocused()
})

test('MCP V3 窄屏深色目录',async({page},info)=>{
  await page.setViewportSize({width:390,height:844})
  await page.addInitScript(()=>localStorage.setItem('od-theme','dark'))
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/mcp',r=>r.fulfill({json:{executor_enabled:true,servers:[fixture]}}))
  await page.goto('/mcp')
  await page.getByRole('button',{name:/聚合数据.*引用 1 个应用/}).click()
  await expect(page.getByRole('dialog',{name:/聚合数据/})).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  await info.attach('mcp-v3-mobile-dark',{body:await page.screenshot(),contentType:'image/png'})
})


test('任意 MCP 服务展示发现图标，缺失或损坏时与导航共享默认 MCP 标志',async({page})=>{
  const png='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAFElEQVR4nGNkmHCBAQaYGJAAbg4ARPQBaPYqO4QAAAAASUVORK5CYII='
  const discovered={...fixture,icon_data:png}
  const missing={...fixture,id:'mc_missing_icon',name:'未知服务',label:'unknown',icon_data:null}
  const broken={...fixture,id:'mc_broken_icon',name:'损坏图标服务',label:'broken',icon_data:'data:image/png;base64,AAAA'}
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/mcp',r=>r.fulfill({json:{executor_enabled:true,servers:[discovered,missing,broken]}}))
  await page.goto('/mcp')
  const card=page.getByRole('button',{name:/聚合数据.*引用 1 个应用/})
  const image=card.locator('.mcpLogo img')
  await expect(image).toHaveAttribute('src',png)
  await expect.poll(()=>image.evaluate(node=>(node as HTMLImageElement).naturalWidth)).toBeGreaterThan(0)
  const nav=page.locator('a[href="/mcp"] svg').first()
  await expect(nav).toBeVisible()
  await expect(nav.locator('path')).toHaveCount(3)
  const mark=await nav.locator('path').evaluateAll(nodes=>nodes.map(node=>node.getAttribute('d')))
  for(const name of ['未知服务','损坏图标服务']){
    const fallback=page.getByRole('button',{name:new RegExp(name)}).locator('.mcpLogo')
    await expect(fallback.locator('img')).toHaveCount(0)
    await expect(fallback.locator('svg path')).toHaveCount(3)
    expect(await fallback.locator('path').evaluateAll(nodes=>nodes.map(node=>node.getAttribute('d')))).toEqual(mark)
  }
  await card.click()
  const drawer=page.getByRole('dialog',{name:/聚合数据/})
  await expect(drawer.locator('.mcpLogo img')).toHaveAttribute('src',png)
  await drawer.getByRole('button',{name:'管理服务'}).click()
  const editor=page.getByRole('dialog',{name:'管理服务'})
  await expect(editor.locator('.mcpNameField .mcpLogo img')).toHaveAttribute('src',png)
})

test('普通用户编辑已有 MCP 名称和白名单',async({page})=>{
  let server={...fixture}
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{...admin,role:'user'}}}))
  await page.route('**/api/me/mcp',r=>r.fulfill({json:{executor_enabled:true,servers:[server]}}))
  await page.route('**/api/me/mcp/mc_example',r=>{
    expect(r.request().postDataJSON()).toEqual({version:1,name:'天气服务'})
    server={...server,name:'天气服务',version:2}
    return r.fulfill({json:server})
  })
  await page.route('**/api/me/mcp/mc_example/tools',r=>{
    expect(r.request().postDataJSON()).toEqual({version:2,tool_ids:[]})
    server={...server,version:3,tools:server.tools.map(t=>({...t,enabled:false}))}
    return r.fulfill({json:server})
  })
  await page.goto('/mcp')
  await page.getByRole('button',{name:/聚合数据/}).click()
  await page.getByRole('button',{name:'管理服务'}).click()
  await expect(page.getByText('Authorization',{exact:true})).toHaveCount(0)
  await page.getByLabel('服务名称').fill('天气服务')
  await page.getByRole('button',{name:/保\s*存/}).click()
  await expect(page.getByRole('dialog',{name:/天气服务/})).toBeVisible()
  await page.getByRole('switch',{name:'开放 get_weather'}).click()
  await page.getByRole('button',{name:'保存白名单'}).click()
  await expect.poll(()=>server.version).toBe(3)
})

test('注册 MCP 校验服务标识格式与重复',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/mcp',r=>r.fulfill({json:{executor_enabled:true,servers:[fixture]}}))
  await page.goto('/mcp')
  await page.getByRole('button',{name:'注册 MCP 服务'}).click()
  const field=page.getByLabel('服务标识',{exact:true})
  await expect(field).toHaveAttribute('maxlength','24')
  await expect(page.getByText(/所有已启用用户均可编辑服务名称|支持 Streamable HTTP/)).toHaveCount(0)
  await field.fill('Bad')
  await expect(field).toHaveAttribute('aria-invalid','true')
  await field.fill('juhe')
  await expect(page.getByText('该服务标识已被使用。')).toBeVisible()
  await field.fill('service_2-a')
  await expect(field).toHaveAttribute('aria-invalid','false')
})

for(const enabled of [true,false])test('MCP 修改连接的更新提示和保存行为一致 · '+(enabled?'启用':'停用'),async({page})=>{
  let server:Server={...fixture,enabled,tools:[]}
  let discoveries=0
  await page.route('**/api/admin/mcp/mc_example',r=>{
    expect(r.request().postDataJSON()).toMatchObject({authorization:'',enabled})
    server={...server,version:2,has_authorization:false}
    return r.fulfill({json:server})
  })
  await page.route('**/api/admin/mcp/mc_example/discover',r=>{
    discoveries++
    return r.fulfill({status:502,json:{detail:'upstream_unavailable'}})
  })
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/mcp',r=>r.fulfill({json:{executor_enabled:true,servers:[server]}}))
  await page.goto('/mcp')
  await page.getByRole('button',{name:/聚合数据/}).click()
  const drawer=page.getByRole('dialog',{name:/聚合数据/})
  await expect(drawer.getByText('尚未发现工具')).toBeVisible()
  await expect(drawer.getByText('更新目录以获取工具说明和参数。')).toHaveCount(0)
  await expect(drawer.getByRole('button',{name:/更\s*新/})).toBeEnabled({enabled})
  await drawer.getByRole('button',{name:'管理服务'}).click()
  const editor=page.getByRole('dialog',{name:'管理服务'})
  const hint=editor.getByText(enabled?'保存后将自动更新工具目录。':'保存后请先启用服务，再更新工具目录。')
  await expect(hint).toHaveCount(0)
  await editor.getByLabel('Authorization（可选）').fill('')
  await expect(hint).toBeVisible()
  await editor.getByRole('button',{name:/^保\s*存$/}).click()
  await expect(editor).toHaveCount(0)
  await expect(drawer.getByRole('button',{name:'管理服务'})).toBeEnabled()
  if(enabled)await expect(drawer.getByText(/服务已保存，但未能更新工具目录/)).toBeVisible()
  expect(discoveries).toBe(enabled?1:0)
})
