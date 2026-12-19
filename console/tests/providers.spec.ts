import { expect,test } from '@playwright/test'
import type { ApiResponse } from '../src/api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
const admin={id:1,name:'管理员',role:'admin',status:'active',version:1}
const names=['硅基流动','DeepSeek','Xinference','vLLM','千问','MiniMax','OpenAI','火山引擎','讯飞开放平台']

test('仅允许配置预置供应商，通过数据库保存连接和 API Key',async({page})=>{
  let catalog:Catalog={providers:[],connections:[]}
  let writes=0
  const patches:unknown[]=[]
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[]}))
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>{
    if(route.request().method()==='POST'){
      writes++
      expect(route.request().postDataJSON()).toEqual({name:'vLLM',base_url:'http://router:8099/v1',api_key:'test-provider-secret',enabled:true})
      const provider:Catalog['providers'][number]={name:'vLLM',base_url:'http://router:8099/v1',enabled:true,id:'pv_saved',version:1,configured:true,has_api_key:true,api_key_preview:'********cret',models:[]}
      catalog={...catalog,providers:[provider]}
      return route.fulfill({status:201,json:provider})
    }
    return route.fulfill({json:catalog})
  })
  await page.route('**/api/admin/providers/pv_saved',route=>{
    patches.push(route.request().postDataJSON())
    return route.fulfill({json:catalog.providers[0]})
  })
  await page.goto('/providers')
  const rail=page.locator('.providerRail')
  for(const name of names)await expect(rail.getByRole('button',{name:new RegExp(name,'i')})).toBeVisible()
  await expect(rail.getByRole('button')).toHaveCount(names.length)
  await expect(page.getByRole('button',{name:'添加供应商',exact:true})).toHaveCount(0)
  await rail.getByRole('button',{name:/vLLM/i}).click()
  await expect(page.getByRole('button',{name:'添加模型',exact:true})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'批量添加',exact:true})).toBeDisabled()
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'连接配置 · vLLM'})
  await expect(dialog.getByRole('textbox',{name:'服务器 URL'})).toHaveValue('http://127.0.0.1:8000/v1')
  await expect(dialog.getByRole('textbox',{name:'供应商名称'})).toHaveCount(0)
  await expect(dialog.getByLabel('服务端连接')).toHaveCount(0)
  await dialog.getByRole('textbox',{name:'服务器 URL'}).fill('http://router:8099/v1')
  await expect(dialog.getByLabel('API Key',{exact:true})).toHaveAttribute('type','password')
  await dialog.getByLabel('API Key',{exact:true}).fill('test-provider-secret')
  await dialog.getByRole('button',{name:'显示 API Key'}).click()
  await expect(dialog.getByLabel('API Key',{exact:true})).toHaveAttribute('type','text')
  await dialog.getByRole('button',{name:'隐藏 API Key'}).click()
  expect(writes).toBe(0)
  // Ant Design can insert whitespace between two Chinese characters.
  const save=dialog.getByRole('button',{name:'保存配置'})
  await expect(save).toBeEnabled()
  await save.click()
  await expect(page.getByRole('button',{name:'添加模型',exact:true})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'批量添加',exact:true})).toBeEnabled()
  await expect(rail.getByRole('button')).toHaveCount(names.length)
  await expect(rail.getByRole('button',{name:/vLLM/i})).toContainText('已启用')
  expect(writes).toBe(1)
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await expect(dialog.getByLabel('API Key',{exact:true})).toHaveValue('********cret')
  await expect(dialog.getByRole('button',{name:'删除供应商',exact:true})).toHaveCount(0)
  await dialog.getByLabel('API Key',{exact:true}).fill('')
  await save.click()
  await expect(dialog).toBeHidden()
  expect(patches).toEqual([{name:'vLLM',base_url:'http://router:8099/v1',enabled:true,version:1}])
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await dialog.getByRole('button',{name:'清除 API Key'}).click()
  await save.click()
  await expect(dialog).toBeHidden()
  expect(patches[1]).toEqual({name:'vLLM',base_url:'http://router:8099/v1',enabled:true,version:1,api_key:''})
})

test('仅显示固定供应商，保留已存在预置配置并支持供应商名称搜索',async({page})=>{
  const catalog:Catalog={connections:[],providers:[
    {id:'pv_custom',name:'Private Router',base_url:'https://router.example/v1',connection_ref:null,enabled:false,configured:false,has_api_key:false,version:5,models:[]},
    {id:'pv_qwen',name:'Qwen',base_url:'https://private.example/v1',connection_ref:null,enabled:false,configured:false,has_api_key:false,version:3,models:[]}
  ]}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>route.fulfill({json:catalog}))
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[]}))
  await page.goto('/providers')
  const rail=page.locator('.providerRail')
  await expect(rail.getByRole('button')).toHaveCount(names.length)
  await expect(rail.getByRole('button',{name:/Private Router/})).toHaveCount(0)
  await rail.getByRole('button',{name:/Qwen/i}).click()
  await expect(page.locator('.providerFacts')).toHaveCount(0)
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await expect(page.getByRole('dialog').getByRole('textbox',{name:'服务器 URL'})).toHaveValue('https://private.example/v1')
  // Close via the dialog action and wait for the modal to release focus before searching.
  await page.getByRole('dialog').getByRole('button',{name:/取\s*消/}).click()
  await expect(page.getByRole('dialog')).not.toBeVisible()
  await page.getByRole('textbox',{name:'搜索供应商、模型 ID'}).fill('siliconflow')
  await expect(rail.getByRole('button')).toHaveCount(1)
  await expect(rail.getByRole('button',{name:/硅基流动/})).toBeVisible()
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await expect(page.getByRole('dialog').getByRole('textbox',{name:'服务器 URL'})).toHaveValue('https://api.siliconflow.cn/v1')
})


for(const width of [1440,390]){
  test('v1.8 引用应用弹层、跳转及启停 · '+width,async({page},testInfo)=>{
    await page.setViewportSize({width,height:width===1440?920:844})
    let updates=0
    let balanceReads=0
    const catalog:Catalog={connections:[],providers:[
      {id:'pv_local',name:'vLLM',base_url:'http://router/v1',connection_ref:null,enabled:true,configured:true,has_api_key:false,version:1,models:[
        {id:'m_ready',alias:'Hidden alias',model_id:'ready-model',kind:'llm',enabled:true,version:1,app_count:2},
        {id:'m_empty',alias:'Other alias',model_id:'empty-model',kind:'asr',enabled:false,version:1,app_count:0}
      ]},
      {id:'pv_deepseek',name:'DeepSeek',base_url:'https://api.deepseek.com',enabled:true,configured:true,has_api_key:true,version:1,models:[]}
    ]}
    await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
    await page.route('**/api/admin/providers',route=>route.fulfill({json:catalog}))
    await page.route('**/api/admin/providers/pv_local/models/m_ready',route=>{
      updates++
      const m=catalog.providers[0].models[0]
      expect(route.request().postDataJSON()).toEqual({model_id:m.model_id,alias:m.alias,kind:'llm',enabled:false,version:1})
      m.enabled=false;m.version++
      return route.fulfill({json:m})
    })
    await page.route('**/api/admin/providers/pv_local/models/m_ready/apps?*',route=>route.fulfill({json:{total:2,items:[
      {id:'app_other',name:'语音客服',model:'cascade-api',enabled:true},
      {id:'app_own',name:'演示应用',model:'cascade-api',enabled:false}
    ]}}))
    await page.route('**/api/me/apps',route=>route.fulfill({json:[]}))
    await page.route('**/api/admin/providers/referenced-apps/app_other',route=>route.fulfill({json:{
      id:'app_other',name:'语音客服',model:'cascade-api',enabled:true,version:3,llm_model:'vLLM / ready-model',asr_model:null
    }}))
    await page.route('**/api/admin/providers/pv_deepseek/balance',route=>{
      balanceReads++
      return route.fulfill({json:{status:'available',code:null,credential_source:'provider',queried_at:new Date().toISOString(),
        available_for_calls:true,balances:[{currency:'CNY',total_balance:balanceReads===1?'215.80':'216.80',granted_balance:'0',topped_up_balance:'215.80'}]}})
    })
    await page.goto('/providers')
    const rail=page.locator('.providerRail')
    await rail.getByRole('button',{name:/vLLM/i}).click()
    await expect(page.getByText('账户余额',{exact:true})).toHaveCount(0)
    await expect(page.getByText('Hidden alias',{exact:true})).toHaveCount(0)
    await expect(page.locator('.providerFacts')).toHaveCount(0)
    const count=page.getByRole('button',{name:'查看 ready-model 引用的 2 个应用'}).filter({visible:true})
    await expect(count).toBeVisible()
    await expect(page.getByRole('button',{name:/查看 empty-model 引用/})).toHaveCount(0)
    const toggle=page.getByRole('switch',{name:'ready-model 启用'}).filter({visible:true})
    await toggle.click()
    const confirm=page.getByRole('dialog',{name:'停用模型'})
    await expect(confirm).toContainText('2 个引用应用')
    expect(updates).toBe(0)
    await confirm.getByRole('button',{name:'确认停用'}).click()
    await expect(toggle).toHaveAttribute('aria-checked','false')
    expect(updates).toBe(1)
    for(const theme of ['light','dark']){
      if(theme==='dark')await page.getByRole('button',{name:'切换主题'}).click()
      await count.click()
      const popover=page.getByRole('dialog',{name:'引用应用'})
      await expect(popover.getByRole('link',{name:/语音客服/})).toBeVisible()
      await expect(popover.getByRole('link',{name:/演示应用/})).toBeVisible()
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
      const rect=await popover.boundingBox()
      expect(rect&&rect.x>=0&&rect.x+rect.width<=width+1).toBeTruthy()
      await testInfo.attach('provider-refs-'+width+'-'+theme,{body:await page.screenshot({fullPage:true,animations:'disabled'}),contentType:'image/png'})
      await page.keyboard.press('Escape')
      await expect(popover).not.toBeVisible()
      await expect(count).toBeFocused()
    }
    await count.click()
    await page.getByRole('dialog',{name:'引用应用'}).getByRole('link',{name:/语音客服/}).click()
    await expect(page).toHaveURL(/\/apps\/app_other\/model$/)
    await expect(page.getByRole('heading',{name:'语音客服 · 模型配置'})).toBeVisible()
    await expect(page.getByText('vLLM / ready-model',{exact:true})).toBeVisible()
    await expect(page.getByRole('button',{name:'保存模型配置'})).toHaveCount(0)
    await page.getByRole('link',{name:'返回模型供应商'}).click()
    await rail.getByRole('button',{name:/DeepSeek/}).click()
    await expect(page.getByText('¥ 215.80',{exact:true})).toBeVisible()
    await page.getByRole('button',{name:'刷新账户余额'}).click()
    await expect(page.getByText('¥ 216.80',{exact:true})).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page).toHaveURL(/\/providers$/)
  })
}

for(const width of [1440,390]){
  test('V2.1 跨类型选择、确认移除和引用保护 · '+width,async({page})=>{
    await page.setViewportSize({width,height:width===1440?920:844})
    const catalog:Catalog={connections:[],providers:[{id:'pv_local',name:'vLLM',base_url:'http://router/v1',
      enabled:true,configured:true,has_api_key:false,version:1,models:[
        {id:'a',alias:'',model_id:'bound',kind:'llm',enabled:true,version:1,app_count:1},
        {id:'b',alias:'',model_id:'free',kind:'llm',enabled:true,version:2,app_count:0},
        {id:'c',alias:'',model_id:'other',kind:'asr',enabled:true,version:3,app_count:0}
      ]}]}
    const writes:unknown[]=[]
    await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
    await page.route('**/api/admin/providers',route=>route.fulfill({json:catalog}))
    await page.route('**/pv_local/discover',route=>route.fulfill({json:{
      model_ids:['bound','chat','speech','unknown',...Array.from({length:193},(_,i)=>'model-'+i)],kinds:{bound:'llm',chat:'llm',speech:'asr',...Object.fromEntries(Array.from({length:193},(_,i)=>['model-'+i,'llm']))}
    }}))
    for(const path of ['import','models/remove-batch'])await page.route('**/pv_local/'+path,route=>{
      writes.push(route.request().postDataJSON())
      return route.fulfill({status:204})
    })
    await page.route('**/pv_local/models/b?version=2',route=>{
      writes.push(route.request().method())
      return route.fulfill({status:204})
    })
    await page.goto('/providers')
    await page.locator('.providerRail').getByRole('button',{name:/vLLM/i}).click()
    await page.getByRole('button',{name:'批量添加'}).click()
    const modal=page.getByRole('dialog')
    await expect(modal.getByRole('checkbox',{name:/bound/})).toBeDisabled()
    await expect(modal.getByText('全部 196')).toBeVisible()
    expect(await modal.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()
    const selectAll=modal.getByRole('checkbox',{name:/全选当前结果/})
    await selectAll.click()
    await expect(modal.getByText('已选 100 / 100',{exact:false})).toBeVisible()
    await modal.getByRole('button',{name:/清\s*空/}).click()
    await expect(modal.getByRole('checkbox',{name:'unknown'})).toHaveCount(0)
    await expect(modal.getByRole('button',{name:/未分类/})).toHaveCount(0)
    await expect(modal.getByRole('combobox')).toHaveCount(0)
    await modal.getByRole('checkbox',{name:'chat'}).check()
    await modal.getByRole('button',{name:/ASR/}).click()
    await modal.getByRole('checkbox',{name:/全选当前结果/}).check()
    await modal.getByRole('checkbox',{name:'只看已选'}).check()
    await expect(modal.locator('.catalogScroll .catalogEntry')).toHaveCount(2)
    await modal.getByRole('button',{name:'添加所选模型'}).click()
    await expect(modal).toBeHidden()
    expect(writes).toEqual([{models:[{model_id:'chat',kind:'llm'},{model_id:'speech',kind:'asr'}]}])
    await page.getByRole('button',{name:'批量移除'}).click()
    await expect(page.getByRole('checkbox',{name:'bound'})).toBeDisabled()
    await page.getByRole('checkbox',{name:/全选可移除项/}).check()
    if(width===1440){
      const head=await page.getByRole('columnheader',{name:'状态'}).boundingBox()
      for(const cell of await page.locator('.wide .catalogStatus small').all()){
        const box=await cell.boundingBox()
        expect(Math.abs(box!.x+box!.width/2-head!.x-head!.width/2)).toBeLessThan(2)
      }
    }
    await page.getByRole('button',{name:/移除所选/}).click()
    await expect(modal).not.toContainText('bound')
    await modal.getByRole('button',{name:'确认移除'}).click()
    await expect(modal).toBeHidden()
    expect(writes[1]).toEqual({models:[{id:'b',version:2},{id:'c',version:3}]})
    const remove=page.getByRole('button',{name:/^移\s*除$/}).first()
    await remove.click()
    await modal.getByRole('button',{name:/取\s*消/}).click()
    expect(writes).toHaveLength(2)
    await remove.click()
    await modal.getByRole('button',{name:'确认移除'}).click()
    await expect(modal).toBeHidden()
    expect(writes[2]).toBe('DELETE')
  })
}
