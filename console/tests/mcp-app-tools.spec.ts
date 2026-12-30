import {expect,test,type Page} from '@playwright/test'

const app={id:'demo',owner_id:2,name:'演示应用',enabled:true,model:'cascade',version:3,active_keys:1}
const items=[
  ['opaque-a','Docs__search','文档服务',true,true],['opaque-b','Docs__detail','文档服务',true,false],
  ['opaque-c','Data__exchange','Data Service',true,false],['opaque-d','Data__location','Data Service',false,false],
  ['opaque-e','Data__news_content','Data Service',true,false],['opaque-f','Data__news_list','Data Service',true,false],
  ['opaque-g','Data__oil_price','Data Service',true,false],['opaque-h','Data__weather','Data Service',true,false],
  ['opaque-i','KB__support','客服知识库',true,false],['opaque-j','KB__manual','产品手册',true,false],
  ['opaque-k','Utility__clock','演示工具',true,false],['opaque-l','Utility__format','Data Service',true,false],
  ['opaque-m','Utility__lookup','演示工具',false,true],
].map(([id,name,server,available,selected])=>({
  id:String(id),name:String(name),server:String(server),available:Boolean(available),selected:Boolean(selected)
}))
type Tool=typeof items[number]
type Save={tool_ids?:string[];defaults?:{max_tool_rounds?:number|null;tool_result_timeout_s?:number|null};version:number}

async function fixture(page:Page,{tools=items,executor=true,firstStatus=200,userId=1,role='user'}:{
  tools?:Tool[];executor?:boolean;firstStatus?:number;userId?:number;role?:'user'|'admin'
}={}){
  let version=app.version,grantsReads=0
  let current=tools.map(t=>({...t}))
  const writes:Save[]=[],unexpected:string[]=[]
  page.on('request',request=>{
    const path=new URL(request.url()).pathname
    if(path.includes('/mcp')&&(path!=='/api/me/apps/demo/mcp'||request.method()!=='GET'))unexpected.push(request.method()+' '+path)
  })
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fake',user:{id:userId,username:'fixture',role,status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{...app,version}]}))
  await page.route('**/api/me/apps/available-api*-models',r=>r.fulfill({json:[]}))
  await page.route('**/api/me/apps/available-api-models',r=>r.fulfill({json:[]}))
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version,model:'cascade',defaults:{},inherits_override:true,
    service_defaults:{max_tool_rounds:5,tool_result_timeout_s:30}}}))
  await page.route('**/api/me/apps/demo/mcp',r=>{
    grantsReads++
    if(grantsReads===1&&firstStatus!==200)return r.fulfill({status:firstStatus,json:{detail:'fixture'}})
    return r.fulfill({json:{version,executor_enabled:executor,tools:current}})
  })
  await page.route('**/api/me/apps/demo/configuration',r=>{
    expect(r.request().method()).toBe('PATCH')
    const data=r.request().postDataJSON() as Save
    expect(data.version).toBe(version)
    writes.push(data)
    if(data.tool_ids)current=current.map(t=>({...t,selected:data.tool_ids!.includes(t.id)}))
    version++
    return r.fulfill({json:{...app,version}})
  })
  return {writes,unexpected,reads:()=>grantsReads}
}

for(const [width,theme] of [[1440,'light'],[1440,'dark'],[390,'light'],[390,'dark']] as const){
  test('应用 MCP 跨页授权保存 · '+width+' '+theme,async({page},testInfo)=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    const f=await fixture(page,{userId:width===390?2:1,role:theme==='dark'?'admin':'user'})
    await page.goto('/apps/demo/tools')
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
    const catalog=page.locator('.cfgToolCatalog')
    const search=catalog.getByRole('textbox',{name:'搜索工具名称或来源'})
    const count=catalog.getByRole('status')
    const next=()=>catalog.getByRole('button',{name:'下一页'})
    const prev=()=>catalog.getByRole('button',{name:'上一页'})
    await expect(catalog.getByRole('heading',{name:'MCP 工具'})).toBeVisible()
    await expect(page.getByRole('heading',{name:'调用限制'})).toBeVisible()
    await expect(page.getByText(/模型按需调用已授权工具/)).toHaveCount(0)
    await expect(catalog.getByRole('switch')).toHaveCount(6)
    await expect(catalog.getByRole('switch',{name:'Docs__search'})).toBeChecked()
    await expect(catalog.getByRole('switch',{name:'Data__location'})).toBeDisabled()
    await expect(prev()).toBeDisabled()
    await expect(page.getByRole('link',{name:'API 密钥'})).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    expect(await search.evaluate(input=>{
      const color=(value:string)=>value.match(/\d+(?:\.\d+)?/g)!.slice(0,3).map(Number)
      const luminance=(v:number[])=>v.map(n=>n/255).map(x=>x<=0.04045?x/12.92:((x+0.055)/1.055)**2.4)
        .reduce((sum,x,i)=>sum+x*[0.2126,0.7152,0.0722][i],0)
      const fg=luminance(color(getComputedStyle(input,'::placeholder').color))
      const bg=luminance(color(getComputedStyle(input.closest('.cfgToolCatalog')!).backgroundColor))
      return (Math.max(fg,bg)+0.05)/(Math.min(fg,bg)+0.05)
    })).toBeGreaterThanOrEqual(4.5)
    await page.screenshot({path:testInfo.outputPath('mcp-tools-'+width+'-'+theme+'.png'),fullPage:true})
    const initialReads=f.reads()

    await next().click()
    await expect(catalog.locator('[aria-label="当前页"]')).toHaveText('2 / 3')
    await catalog.getByRole('switch',{name:'Data__weather'}).focus()
    await catalog.getByRole('switch',{name:'Data__weather'}).press('Space')
    await expect(catalog.getByRole('switch',{name:'Data__weather'})).toBeChecked()
    await search.fill('data service')
    await expect(catalog.locator('[aria-label="当前页"]')).toHaveText('1 / 2')
    await expect(count).toHaveText('匹配 7 / 13 项')
    await expect(catalog.getByRole('switch')).toHaveCount(6)
    await next().click()
    await expect(catalog.getByRole('switch',{name:'Utility__format'})).toBeVisible()
    await expect(next()).toBeDisabled()
    await expect(search).toBeFocused()
    await search.fill('KB__manual')
    await expect(count).toHaveText('匹配 1 / 13 项')
    await expect(catalog.getByRole('switch',{name:'KB__manual'})).toBeVisible()
    await expect(catalog.getByRole('switch',{name:'Docs__search'})).toHaveCount(0)
    await expect(catalog.getByRole('switch',{name:'Data__weather'})).toHaveCount(0)
    await expect(catalog.getByText('已启用 3 / 13')).toBeVisible()
    expect(f.reads()).toBe(initialReads)

    const save=page.getByRole('button',{name:'保存配置'})
    await save.click()
    const confirm=page.getByRole('dialog',{name:'保存应用配置'})
    await expect(confirm).toContainText('当前连接会断开')
    expect(f.writes).toHaveLength(0)
    await confirm.getByRole('button',{name:'确认保存'}).click()
    await expect(confirm).toHaveCount(0)
    expect(f.writes[0].tool_ids?.sort()).toEqual(['opaque-a','opaque-h','opaque-m'])
    expect(f.unexpected).toEqual([])

    await search.fill('opaque-h')
    await expect(catalog.getByText('没有匹配的工具')).toBeVisible()
    await expect(catalog.getByText('试试工具名称或来源。')).toHaveCount(0)
    await catalog.getByRole('button',{name:'清除搜索'}).last().click()
    await expect(search).toHaveValue('')
    await expect(search).toBeFocused()
    await expect(catalog.getByRole('switch',{name:'Docs__search'})).toBeChecked()
    await search.fill('演示工具')
    await expect(catalog.getByRole('switch',{name:'Utility__lookup'})).toBeChecked()
    await expect(catalog.getByRole('switch',{name:'Utility__lookup'})).toBeEnabled()
    await search.fill('data__weather')
    await expect(catalog.getByRole('switch',{name:'Data__weather'})).toBeChecked()
  })
}

test('MCP 工具空目录、失败重试与执行器停用不改变授权规则',async({page})=>{
  const f=await fixture(page,{executor:false,tools:[],firstStatus:503})
  await page.goto('/apps/demo/tools')
  await expect(page.getByText('配置读取失败')).toBeVisible()
  await expect(page.getByRole('textbox',{name:'搜索工具名称或来源'})).toHaveCount(0)
  await page.getByRole('button',{name:/^重\s*试$/}).click()
  const catalog=page.locator('.cfgToolCatalog')
  await expect(catalog.getByText('暂无可用工具')).toBeVisible()
  await expect(catalog.getByText('网关执行器未启用，当前仅保存授权。')).toBeVisible()
  await expect(catalog.getByRole('status')).toHaveText('共 0 项')
  expect(f.writes).toEqual([])
  expect(f.unexpected).toEqual([])
})

test('搜索不能绕开 32 项上限，恢复调用限制不丢跨页选择，撤销保留原授权',async({page})=>{
  const tools=Array.from({length:33},(_,i)=>({id:'test-'+i,name:'Test__'+String(i).padStart(2,'0'),server:'fixture',available:true,selected:i<32}))
  const f=await fixture(page,{tools})
  await page.goto('/apps/demo/tools')
  const catalog=page.locator('.cfgToolCatalog')
  const search=catalog.getByRole('textbox',{name:'搜索工具名称或来源'})
  await search.fill('Test__32')
  await expect(catalog.getByRole('switch',{name:'Test__32'})).toBeDisabled()
  await expect(catalog.getByText(/所有密钥共享授权/)).toHaveCount(0)
  await search.fill('Test__00')
  await catalog.getByRole('switch',{name:'Test__00'}).click()
  await search.fill('Test__32')
  await catalog.getByRole('switch',{name:'Test__32'}).click()
  await page.getByRole('spinbutton',{name:'最大调用轮数'}).fill('2')
  await page.getByRole('button',{name:'恢复默认值'}).click()
  await expect(page.getByRole('spinbutton',{name:'最大调用轮数'})).toHaveValue('5')
  await expect(catalog.getByRole('switch',{name:'Test__32'})).toBeChecked()
  await page.getByRole('button',{name:'撤销修改'}).click()
  await expect(catalog.getByRole('switch',{name:'Test__32'})).not.toBeChecked()
  await expect(catalog.getByRole('switch',{name:'Test__32'})).toBeDisabled()
  await search.fill('Test__00')
  await expect(catalog.getByRole('switch',{name:'Test__00'})).toBeChecked()
  expect(f.writes).toEqual([])
  expect(f.unexpected).toEqual([])
})


test('MCP 工具读取未授权时不展示搜索、目录或保存操作',async({page})=>{
  const f=await fixture(page,{firstStatus:403})
  await page.goto('/apps/demo/tools')
  await expect(page.getByText('配置读取失败')).toBeVisible()
  await expect(page.getByRole('textbox',{name:'搜索工具名称或来源'})).toHaveCount(0)
  await expect(page.getByRole('switch')).toHaveCount(0)
  await expect(page.getByRole('button',{name:'保存配置'})).toHaveCount(0)
  expect(f.writes).toEqual([])
  expect(f.unexpected).toEqual([])
})
