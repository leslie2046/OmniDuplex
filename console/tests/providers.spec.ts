import { expect,test } from '@playwright/test'
import type { ApiResponse } from '../src/api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
const admin={id:1,name:'管理员',role:'admin',status:'active',version:1}
const names=['硅基流动','DeepSeek','Xinference','vLLM','千问','MiniMax','火山引擎','讯飞开放平台']

for(const width of [1440,390])test(`预置 TTS 模型与自定义音色 · ${width}`,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  const model='speech-2.8-turbo'
  const inventory={preset:true,official_voices:1,custom_voices:0,voice_sync:false,voice_synced:false}
  const catalog:Catalog={providers:[],connections:[],tts_presets:{minimax:{[model]:inventory}}}
  const official={id:'official',name:'官方示例',preset:true,default:true,references:0}
  let voices=[official]
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>{
    if(route.request().method()!=='POST')return route.fulfill({json:catalog})
    const saved={id:'pv_tts',name:'MiniMax',base_url:'https://api.minimaxi.com/v1',version:1,
      configured:true,enabled:true,has_api_key:true,models:[{id:'pm_voice',model_id:model,alias:model,kind:'tts' as const,
        version:1,enabled:true,app_count:0,tts_inventory:inventory}]}
    catalog.providers=[saved]
    return route.fulfill({status:201,json:saved})
  })
  await page.route('**/tts-presets/minimax/voices?*',route=>{
    expect(new URL(route.request().url()).searchParams.get('model_id')).toBe(model)
    return route.fulfill({json:[official]})
  })
  const path='**/api/admin/providers/pv_tts/models/pm_voice/voices'
  await page.route(path,route=>{
    if(route.request().method()==='POST'){
      const request=route.request().postDataJSON() as {voices:{id:string;name:string}[]}
      voices=[...voices,...request.voices.map(voice=>({...voice,default:false,preset:false,references:0}))]
      inventory.custom_voices=voices.length-1
    }
    return route.fulfill({json:voices})
  })
  await page.route(path+'/delete',route=>{
    expect(route.request().postDataJSON()).toEqual({ids:['clone-2','clone-3']})
    voices=voices.filter(voice=>!['clone-2','clone-3'].includes(voice.id))
    inventory.custom_voices=voices.length-1
    return route.fulfill({json:voices})
  })
  await page.route(path+'/preview',route=>{
    expect(route.request().postDataJSON()).toEqual({voice:'clone-1'})
    return route.fulfill({status:502,json:{detail:'tts_preview_failed'}})
  })

  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/MiniMax/}).click()
  await expect(page.getByText(/管理供应商连接、账户余额及模型目录/)).toHaveCount(0)
  await page.getByRole('button',{name:'查看音色'}).click()
  await expect(page.getByRole('heading',{name:model})).toBeFocused()
  await expect(page.getByText('官方预置',{exact:true}).filter({visible:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'试听 官方示例'})).toBeDisabled()
  await expect(page.getByText('保存供应商连接后可添加自定义音色并试听。')).toHaveCount(0)
  await expect(page.getByRole('button',{name:'添加自定义音色'})).toHaveCount(0)
  await page.getByRole('button',{name:'返回模型目录'}).click()
  await expect(page.getByRole('button',{name:'查看音色'})).toBeFocused()
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await page.getByLabel('API Key',{exact:true}).fill('fixture-key')
  await page.getByRole('button',{name:'保存配置'}).click()
  await expect(page.getByRole('button',{name:'添加 TTS 模型',exact:true})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'其他模型',exact:true})).toHaveCount(0)
  await page.getByRole('button',{name:'管理音色'}).click()
  await expect(page.getByRole('button',{name:'删除 官方示例'})).toBeDisabled()

  await page.getByRole('button',{name:'添加自定义音色'}).click()
  let dialog=page.getByRole('dialog')
  await dialog.getByRole('textbox',{name:'音色名称'}).fill('客服一号')
  await dialog.getByRole('textbox',{name:'音色 ID'}).fill('clone-1')
  await dialog.getByRole('button',{name:'添加音色'}).click()
  await expect(page.getByText('已添加 1 个音色',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'批量导入'}).click()
  dialog=page.getByRole('dialog')
  await dialog.getByRole('textbox',{name:'或粘贴名称与 ID'}).fill('名称,ID\n客服二号,clone-2\n客服三号,clone-3\n重复,clone-1')
  await dialog.getByRole('button',{name:'导入 2 个音色'}).click()
  const search=page.getByRole('textbox',{name:'搜索音色名称或 ID'})
  await search.fill('clone-1')
  await expect(page.getByRole('button',{name:'试听 客服三号'})).toHaveCount(0)
  await page.getByRole('button',{name:'试听 客服一号'}).click()
  await expect(page.getByText('试听失败，请重试')).toBeVisible()
  await page.getByRole('button',{name:'关闭试听'}).click()
  await search.clear()
  await page.getByRole('checkbox',{name:'选择 客服二号'}).check()
  await page.getByRole('checkbox',{name:'选择 客服三号'}).check()
  await page.getByRole('button',{name:'批量删除（2）'}).click()
  await page.getByRole('button',{name:'确认删除'}).click()
  await expect(page.getByText('已删除 2 个音色',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'试听 客服一号'})).toBeEnabled()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  await page.getByRole('button',{name:'切换主题'}).click()
  await expect(page.getByRole('heading',{name:model})).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
})

test('预置 ASR 模型保留启用入口且不显示冗余说明',async({page})=>{
  const model='streaming-asr-demo'
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>route.fulfill({json:{providers:[],connections:[],asr_presets:{volcengine:[model]}}}))
  await page.goto('/providers')
  await page.getByRole('button',{name:'ASR',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/火山引擎/}).click()
  const catalog=page.getByRole('region',{name:'预置 ASR 模型'})
  await expect(catalog.getByRole('heading',{name:'预置 ASR 模型'})).toBeVisible()
  await expect(catalog.getByRole('switch',{name:model+' 启用'}).filter({visible:true})).toBeDisabled()
  await expect(catalog.getByText(/采用官方 WebSocket Realtime 语音识别接口/)).toHaveCount(0)
})

test('按供应商填写凭据并保留已存的火山旧版鉴权',async({page})=>{
  const writes:{name:string;api_key?:string}[]=[]
  const volc:Catalog['providers'][number]={id:'pv_volc',name:'火山引擎',base_url:'https://openspeech.bytedance.com',
    version:1,configured:true,enabled:true,has_api_key:true,credential_mode:'app_access',models:[]}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>{
    if(route.request().method()==='GET')return route.fulfill({json:{providers:[volc],connections:[]}})
    const spec=route.request().postDataJSON()
    writes.push(spec)
    return route.fulfill({status:201,json:{...spec,api_key:undefined,id:'pv_xf',version:1,configured:true,has_api_key:true,models:[]}})
  })
  await page.route('**/api/admin/providers/pv_volc',route=>{
    writes.push(route.request().postDataJSON())
    return route.fulfill({json:volc})
  })
  await page.goto('/providers')
  const rail=page.locator('.providerRail')
  const configure=page.getByRole('button',{name:'连接配置',exact:true})
  await rail.getByRole('button',{name:/讯飞开放平台/}).click()
  await configure.click()
  const dialog=page.getByRole('dialog')
  const save=dialog.getByRole('button',{name:'保存配置'})
  await dialog.getByLabel('APPID',{exact:true}).fill('demo-app')
  await save.click()
  await expect(dialog.getByText('请填写 APISecret')).toBeVisible()
  expect(writes).toHaveLength(0)
  await dialog.getByLabel('APIKey',{exact:true}).fill('demo-key')
  await dialog.getByLabel('APISecret',{exact:true}).fill('demo-secret')
  await save.click()
  await expect(dialog).toBeHidden()
  expect(writes[0].api_key).toBe('{"app_id":"demo-app","key":"demo-key","secret":"demo-secret"}')
  await rail.getByRole('button',{name:/火山引擎/}).click()
  await configure.click()
  await expect(dialog.getByText('App ID + Access Key（旧版）',{exact:true})).toBeVisible()
  await expect(dialog.getByLabel('Access Key',{exact:true})).toHaveValue('')
  await save.click()
  await expect(dialog).toBeHidden()
  expect(writes[1]).not.toHaveProperty('api_key')
  await configure.click()
  await dialog.getByRole('combobox',{name:'鉴权方式'}).press('ArrowDown')
  await page.getByRole('option',{name:'API Key（新版）',exact:true}).click()
  await expect(dialog.getByLabel('Access Key',{exact:true})).toHaveCount(0)
  await dialog.getByLabel('API Key',{exact:true}).fill('new-key')
  await save.click()
  await expect(dialog).toBeHidden()
  expect(writes[2].api_key).toBe('new-key')
})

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
      {id:'app_other',name:'语音客服',model:'cascade',enabled:true},
      {id:'app_own',name:'演示应用',model:'cascade',enabled:false}
    ]}}))
    await page.route('**/api/me/apps',route=>route.fulfill({json:[]}))
    await page.route('**/api/admin/providers/referenced-apps/app_other',route=>route.fulfill({json:{
      id:'app_other',name:'语音客服',model:'cascade',enabled:true,version:3,llm_model:'vLLM / ready-model',asr_model:null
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

for(const {name,model,width,source,label} of [
  {name:'MiniMax',model:'speech-2.8-hd',width:1440,source:'clone',label:'复刻'},
  {name:'MiniMax',model:'speech-2.8-turbo',width:390,source:'clone',label:'复刻'},
  {name:'千问',model:'qwen-audio-3.1-tts-flash',width:390,source:'account',label:'账号音色'},
  {name:'千问',model:'cosyvoice-v3.5-flash',width:1440,source:'account',label:'账号音色'},
  {name:'千问',model:'cosyvoice-v3.5-plus',width:390,source:'account',label:'账号音色'},
  {name:'火山引擎',model:'doubao-seed-tts-3.0',width:1440,source:'clone',label:'复刻'},
])test(`供应商音色仅手动刷新与失败重试 · ${name} · ${model}`,async({page})=>{
  await page.setViewportSize({width,height:920})
  const system={id:'system',name:'系统示例',preset:true,default:true,references:0}
  const remote={id:'remote',name:'账号示例',preset:false,default:false,references:0,source}
  const voiceCapabilities=name==='千问'
    ?{voice_sources:model==='qwen-audio-3.1-tts-flash'?['system','account','manual']:['account','manual'],voice_catalog_credentials:'api_key' as const,sync_voice_kind:'account' as const,voice_catalog_adapter:'qwen' as const,system_catalog:model==='qwen-audio-3.1-tts-flash'}
    :{voice_sources:['system','clone','manual'],voice_catalog_credentials:name==='火山引擎'?'ak_sk_project' as const:'api_key' as const,sync_voice_kind:'clone' as const,voice_catalog_adapter:name==='火山引擎'?'volcengine' as const:'minimax' as const}
  const inventory={preset:true,official_voices:1,custom_voices:0,voice_sync:true,voice_synced:false,...voiceCapabilities}
  const catalog:Catalog={connections:[],tts_presets:{},providers:[{
    id:'pv_sync',name,base_url:'https://example.test',configured:true,enabled:true,has_api_key:true,version:1,
    ...(name==='火山引擎'?{voice_catalog_project:'fixture-project'}:{}),
    models:[{id:'pm_sync',alias:model,model_id:model,kind:'tts',enabled:true,version:1,tts_inventory:inventory}]
  }]}
  let calls=0
  let saved=[system]
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',route=>route.fulfill({json:catalog}))
  const path='**/api/admin/providers/pv_sync/models/pm_sync/voices'
  await page.route(path,route=>route.fulfill({json:saved}))
  await page.route(path+'/refresh',route=>{
    expect(route.request().method()).toBe('POST')
    expect(route.request().headers()['x-csrf-token']).toBe('test')
    calls++
    if(calls===2)return route.fulfill({status:502,json:{detail:'voice_sync_failed'}})
    saved=[system,remote]
    inventory.voice_synced=true
    return route.fulfill({json:saved})
  })
  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:new RegExp(name)}).click()
  await page.getByRole('button',{name:'管理音色'}).click()
  await expect(page.getByRole('button',{name:'试听 系统示例'})).toBeEnabled()
  await expect(page.getByRole('button',{name:'试听 账号示例'})).toHaveCount(0)
  expect(calls).toBe(0)
  await page.getByRole('button',{name:'刷新音色'}).press('Enter')
  await expect(page.getByRole('button',{name:'试听 账号示例'})).toBeEnabled()
  expect(calls).toBe(1)
  await page.getByRole('combobox',{name:'音色来源'}).press('ArrowDown')
  await page.locator('.ant-select-dropdown').getByText(label,{exact:true}).click()
  await expect(page.getByRole('button',{name:'试听 系统示例'})).toHaveCount(0)
  await page.getByRole('button',{name:'刷新音色'}).click()
  await expect(page.getByText('刷新失败，正在显示上次成功读取的音色。')).toBeVisible()
  await expect(page.getByRole('button',{name:'试听 账号示例'})).toBeEnabled()
  await page.getByRole('button',{name:'刷新音色'}).click()
  await expect(page.getByText('刷新失败，正在显示上次成功读取的音色。')).toHaveCount(0)
  await expect(page.getByRole('button',{name:'试听 账号示例'})).toBeEnabled()
  expect(calls).toBe(3)
  await page.getByRole('button',{name:'返回模型目录'}).click()
  await page.getByRole('button',{name:'管理音色'}).click()
  await expect(page.getByRole('button',{name:'试听 账号示例'})).toBeEnabled()
  expect(calls).toBe(3)
  await page.reload()
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:new RegExp(name)}).click()
  await page.getByRole('button',{name:'管理音色'}).click()
  await expect(page.getByRole('button',{name:'试听 账号示例'})).toBeEnabled()
  expect(calls).toBe(3)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
})

for(const width of [1440,390])test('vLLM 红线：保留模型和音色，去说明并缩短桌面搜索框 · '+width,async({page})=>{
  const model='Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice'
  const official={id:'serena',name:'Serena',preset:true,default:true,references:0}
  await page.setViewportSize({width,height:width===390?844:920})
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{providers:[],connections:[],
    tts_presets:{vllm:{[model]:{preset:true,official_voices:1,custom_voices:0}}}}}))
  await page.route('**/tts-presets/vllm/voices?*',r=>r.fulfill({json:[official]}))
  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/vLLM/}).click()
  const presets=page.getByRole('region',{name:'预置 TTS 模型'})
  await expect(presets).toContainText(model)
  await expect(presets).toContainText('待配置连接')
  await expect(presets).not.toContainText('保存供应商连接后可管理自定义音色')
  await presets.getByRole('button',{name:'查看音色'}).click()
  const search=page.getByRole('textbox',{name:'搜索音色名称或 ID'})
  const control=page.locator('.ttsVoiceFilters .ant-input-affix-wrapper')
  await expect(search).toBeVisible()
  if(width===1440)expect(Math.round((await control.boundingBox())!.width)).toBe(320)
  await expect(page.getByText('保存供应商连接后可添加自定义音色并试听。')).toHaveCount(0)
  const sample=page.getByRole('button',{name:'试听 Serena'})
  await expect(sample).toBeDisabled()
  await search.fill('absent')
  await expect(sample).toHaveCount(0)
  await search.fill('serena')
  await expect(sample).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
})


test('火山引擎未配置：保留模型和状态，移除预置 TTS 提示',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{providers:[],connections:[],
    tts_presets:{volcengine:{'doubao-seed-tts-3.0':{preset:true,official_voices:69,custom_voices:0}}}}}))
  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/火山引擎/}).click()
  const presets=page.getByRole('region',{name:'预置 TTS 模型'})
  await expect(presets).toContainText('doubao-seed-tts-3.0')
  await expect(presets).toContainText('待配置连接')
  await expect(presets).not.toContainText('保存供应商连接后可管理自定义音色')
})

const voiceProviders=[
  {id:'vllm',name:'vLLM',model:'Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice'},
  {id:'minimax',name:'MiniMax',model:'speech-2.8-hd',sync:true},
  {id:'qwen',name:'千问',model:'qwen-audio-3.1-tts-flash',sync:true},
  {id:'volcengine',name:'火山引擎',model:'doubao-seed-tts-3.0',sync:true},
  {id:'xfyun',name:'讯飞开放平台',model:'x5_clone'},
]
for(const {id,name,model,sync} of voiceProviders)for(const width of [1440,390]){
  test(`各供应商音色管理共享 vLLM 搜索宽度与精简提示 · ${name} · ${width}`,async({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(()=>localStorage.setItem('od-theme','light'))
    const official={id:'fixture-voice-id',name:'示例音色',preset:true,default:true,references:0}
    const all=[official,...Array.from({length:12},(_,i)=>({id:'fixture-pager-'+(i+1),
      name:'分页音色 '+(i+1),preset:true,default:false,references:0}))]
    const inventory={preset:true,official_voices:all.length,custom_voices:0,voice_sync:!!sync,voice_synced:false,
      ...(sync?{voice_sources:id==='qwen'?['system','account','manual']:['system','clone','manual'],
        voice_catalog_credentials:id==='volcengine'?'ak_sk_project' as const:'api_key' as const,
        sync_voice_kind:id==='qwen'?'account' as const:'clone' as const,
        voice_catalog_adapter:id==='qwen'?'qwen' as const:id==='volcengine'?'volcengine' as const:'minimax' as const,
        system_catalog:id==='qwen'}:{})}
    let connected=false
    let refreshes=0,limit=all.length
    await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:admin}}))
    await page.route('**/api/admin/providers',r=>{
      const catalog:Catalog={connections:[],tts_presets:{[id]:{[model]:inventory}},providers:connected?[{
        id:'pv_fixture',name,base_url:'https://example.test',configured:true,enabled:true,has_api_key:true,version:1,
        ...(id==='volcengine'?{voice_catalog_project:'fixture-project'}:{}),
        models:[{id:'pm_fixture',alias:model,model_id:model,kind:'tts',enabled:true,version:1,tts_inventory:inventory}]
      }]:[]}
      return r.fulfill({json:catalog})
    })
    await page.route('**/tts-presets/'+id+'/voices?*',r=>r.fulfill({json:all}))
    const saved='**/api/admin/providers/pv_fixture/models/pm_fixture/voices'
    await page.route(saved,r=>r.fulfill({json:all}))
    await page.route(saved+'/refresh',r=>{refreshes++;return r.fulfill({json:all.slice(0,limit)})})
    for(const configured of [false,true]){
      connected=configured
      await page.goto('/providers')
      await page.getByRole('button',{name:'TTS',exact:true}).click()
      await page.locator('.providerRail').getByRole('button',{name:new RegExp(name)}).click()
      const presets=page.getByRole('region',{name:'预置 TTS 模型'})
      await expect(presets.getByText('保存供应商连接后可管理自定义音色、试听，并在应用中选择模型。',{exact:true})).toHaveCount(0)
      if(!configured)await expect(presets.getByText('待配置连接',{exact:true}).filter({visible:true})).toBeVisible()
      await presets.getByRole('button',{name:configured?'管理音色':'查看音色',exact:true}).click()
      const library=page.getByRole('region',{name:'音色管理'})
      const tools=library.locator('.ttsVoiceFilters')
      const search=library.getByRole('textbox',{name:'搜索音色名称或 ID'})
      const row=library.getByRole('button',{name:'试听 示例音色'})
      await expect(search).toBeVisible()
      const syncHint=id==='volcengine'
        ? library.getByText('配置火山引擎 AK/SK 与项目名称后，点击「刷新音色」读取官方预置及复刻音色。',{exact:true})
        : library.getByText(new RegExp('保存 '+name+' API Key 后，点击「刷新音色」读取'))
      if(sync&&!configured)await expect(syncHint).toBeVisible()
      else await expect(syncHint).toHaveCount(0)
      if(configured)await expect(row).toBeEnabled()
      else await expect(row).toBeDisabled()
      for(const theme of ['light','dark']){
        if(theme==='dark')await page.getByRole('button',{name:'切换主题'}).click()
        await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
        await expect(library.getByText('保存供应商连接后可添加自定义音色并试听。')).toHaveCount(0)
        const inputBox=(await tools.locator('.ant-input-affix-wrapper').boundingBox())!
        const filterBox=(await tools.boundingBox())!
        const selectBox=(await tools.getByRole('combobox',{name:'音色来源'}).boundingBox())!
        if(width===1440){
          expect(Math.round(inputBox.width)).toBe(320)
          expect(selectBox.x).toBeGreaterThan(inputBox.x+inputBox.width)
        }else{
          expect(Math.abs(inputBox.width-filterBox.width)).toBeLessThanOrEqual(1)
          expect(selectBox.y).toBeGreaterThanOrEqual(inputBox.y+inputBox.height)
        }
        await search.fill('no-result-fixture')
        await expect(row).toHaveCount(0)
        await search.fill('fixture-voice-id')
        await expect(row).toBeVisible()
        await search.clear()
        const pager=library.getByRole('group',{name:'音色分页'})
        const offPage=library.getByRole('button',{name:'试听 分页音色 12',exact:true})
        await expect(pager).toContainText('第 1–10 项 · 共 13 个音色')
        await expect(offPage).toHaveCount(0)
        await pager.getByRole('button',{name:'下一页'}).press('Enter')
        await expect(pager).toContainText('第 11–13 项 · 共 13 个音色')
        await expect(offPage).toBeVisible()
        await expect(pager.getByRole('button',{name:'下一页'})).toBeDisabled()
        await search.fill('fixture-pager-12')
        await expect(pager).toContainText('第 1–1 项 · 匹配 1 / 13 个音色')
        await expect(offPage).toBeVisible()
        await search.clear()
        await expect(pager).toContainText('第 1–10 项 · 共 13 个音色')
        expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      }
    }
    const library=page.getByRole('region',{name:'音色管理'})
    const pager=library.getByRole('group',{name:'音色分页'})
    await pager.getByRole('button',{name:'下一页'}).click()
    const filter=library.getByRole('combobox',{name:'音色来源'})
    await filter.press('ArrowDown')
    await page.locator('.ant-select-dropdown').getByText(sync?'手动添加':'自定义',{exact:true}).click()
    await expect(library.getByText('没有匹配的音色',{exact:true})).toBeVisible()
    await expect(pager).toHaveCount(0)
    await filter.press('ArrowDown')
    await page.locator('.ant-select-dropdown').getByText('全部来源',{exact:true}).click()
    await expect(pager).toContainText('第 1–10 项 · 共 13 个音色')
    expect(refreshes).toBe(0)
    if(sync){
      await pager.getByRole('button',{name:'下一页'}).click()
      limit=4
      await library.getByRole('button',{name:'刷新音色',exact:true}).click()
      await expect(pager).toContainText('第 1–4 项 · 共 4 个音色')
      await expect(pager.getByRole('button',{name:'下一页'})).toHaveCount(0)
      expect(refreshes).toBe(1)
    }
  })
}

test('音色分页跨页勾选，试听保留，删除尾页后退回有效页',async({page})=>{
  const model='x6_clone'
  const directory=Array.from({length:12},(_,i)=>({id:'voice-'+(i+1),name:'自定义 '+(i+1),preset:false,default:false,references:0}))
  let deleted:string[]=[]
  let previews=0
  let reads=0
  const adminFixture={...admin}
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:adminFixture}}))
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{connections:[],providers:[
    {id:'pv_fixture',name:'讯飞开放平台',base_url:'https://example.test',configured:true,enabled:true,has_api_key:true,version:1,
      models:[{id:'pm_fixture',alias:model,model_id:model,kind:'tts',enabled:true,version:1,tts_inventory:{preset:true,official_voices:0,custom_voices:directory.length}}]}
  ],tts_presets:{xfyun:{[model]:{preset:true,official_voices:0,custom_voices:directory.length}}}}}))
  const path='**/api/admin/providers/pv_fixture/models/pm_fixture/voices'
  await page.route(path,r=>{reads++;return r.fulfill({json:directory.filter(v=>!deleted.includes(v.id))})})
  await page.route(path+'/delete',r=>{deleted=r.request().postDataJSON().ids;return r.fulfill({json:directory.filter(v=>!deleted.includes(v.id))})})
  await page.route(path+'/preview',r=>{previews++;return r.fulfill({status:502})})
  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/讯飞/}).click()
  await page.getByRole('button',{name:'管理音色',exact:true}).click()
  const library=page.getByRole('region',{name:'音色管理'})
  const pager=library.getByRole('group',{name:'音色分页'})
  await library.getByRole('checkbox',{name:'选择 自定义 2',exact:true}).check()
  await library.getByRole('button',{name:'试听 自定义 3',exact:true}).click()
  await expect(library.getByText('试听失败，请重试')).toBeVisible()
  await pager.getByRole('button',{name:'下一页'}).click()
  await expect(library.getByText('试听 · 自定义 3')).toBeVisible()
  await expect(library.getByText('试听失败，请重试')).toBeVisible()
  await expect(pager.locator('[aria-label="当前页"]')).toBeFocused()
  await library.getByRole('checkbox',{name:'选择 自定义 11',exact:true}).check()
  await library.getByRole('checkbox',{name:'选择 自定义 12',exact:true}).check()
  await expect(library.getByRole('button',{name:'批量删除（3）'})).toBeVisible()
  await library.getByRole('button',{name:'批量删除（3）'}).click()
  await page.getByRole('dialog').getByRole('button',{name:'确认删除'}).click()
  await expect(pager).toContainText('第 1–9 项 · 共 9 个音色')
  await expect(pager.getByRole('button',{name:'上一页'})).toHaveCount(0)
  expect(deleted).toEqual(['voice-2','voice-11','voice-12'])
  expect(reads).toBe(1)
  expect(previews).toBe(1)
})


for(const [width,theme,currency] of [[1440,'light','CNY'],[390,'dark','USD']] as const){
  test(`MiniMax 复用账户余额、保留零与负值、不把报错误报为零 · ${width} ${theme}`,async({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    const provider={id:'pv_minimax',name:'MiniMax',base_url:currency==='CNY'?'https://api.minimaxi.com/v1':'https://api.minimax.io/v1',
      configured:true,enabled:true,has_api_key:true,version:1,models:[]}
    const catalog:Catalog={providers:[provider],connections:[]}
    let reads=0
    await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:admin}}))
    await page.route('**/api/admin/providers',r=>r.fulfill({json:catalog}))
    await page.route('**/api/admin/providers/pv_minimax/balance',r=>{
      const current=++reads
      const status=current<=2?'available':current===3?'error':'unsupported'
      return r.fulfill({json:{status,code:current===3?'balance_invalid_response':null,
        credential_source:'provider',queried_at:null,available_for_calls:null,balances:status==='available'?
          [{currency,total_balance:current===1?'0.00':'-0.125',cash_balance:'0.00',voucher_balance:'0.00',credit_balance:'0.00',owed_amount:'0.125'}]:[]}})
    })
    await page.goto('/providers')
    await page.locator('.providerRail').getByRole('button',{name:/MiniMax/}).click()
    const card=page.locator('.providerBalance')
    const refresh=card.getByRole('button',{name:'刷新账户余额'})
    const symbol=currency==='CNY'?'¥':'$'
    await expect(card.getByText(symbol+' 0.00',{exact:true})).toBeVisible()
    await refresh.press('Enter')
    await expect(card.getByText(symbol+' -0.125',{exact:true})).toBeVisible()
    await refresh.press('Enter')
    await expect(card.getByText('查询失败',{exact:true})).toBeVisible()
    await expect(card.getByText(symbol+' 0.00',{exact:true})).toHaveCount(0)
    await refresh.press('Enter')
    await expect(card).toHaveCount(0)
    expect(reads).toBe(4)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  })
}


test('火山连接独立目录凭据，无开关，留空保留与项目更新',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  let saved=false, requests:Record<string,unknown>[]=[]
  const row=()=>({id:'pv_volc',name:'火山引擎',base_url:'https://openspeech.bytedance.com',configured:true,enabled:true,
    has_api_key:true,credential_mode:'api_key',voice_catalog_project:saved?'fixture-project':null,version:saved?2:1,models:[]})
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{providers:[row()],connections:[]}}))
  await page.route('**/api/admin/providers/pv_volc',r=>{
    requests.push(r.request().postDataJSON())
    saved=true
    return r.fulfill({json:row()})
  })
  await page.goto('/providers')
  await page.locator('.providerRail').getByRole('button',{name:/火山引擎/}).click()
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  const dlg=page.getByRole('dialog')
  const ak=dlg.getByLabel('音色目录 Access Key ID')
  const sk=dlg.getByLabel('音色目录 Secret Access Key')
  const project=dlg.getByLabel('音色目录项目名称')
  await expect(ak).toBeVisible()
  await expect(sk).toHaveAttribute('type','password')
  await expect(project).toBeVisible()
  await expect(dlg.getByRole('switch')).toHaveCount(0)
  await ak.fill('fixture-ak')
  await project.fill('fixture-project')
  await dlg.getByRole('button',{name:'保存配置'}).click()
  await expect(dlg.getByText(/完整 AK\/SK/)).toBeVisible()
  expect(requests).toHaveLength(0)
  await sk.fill('fixture-sk')
  await dlg.getByRole('button',{name:'保存配置'}).click()
  await expect(dlg).toHaveCount(0)
  expect(requests[0]).toMatchObject({voice_catalog:{project:'fixture-project',access_key_id:'fixture-ak',secret_access_key:'fixture-sk'}})
  expect(requests[0]).not.toHaveProperty('api_key')
  await page.getByRole('button',{name:'连接配置',exact:true}).click()
  await expect(ak).toHaveValue('')
  await expect(sk).toHaveValue('')
  await expect(project).toHaveValue('fixture-project')
  await dlg.getByRole('button',{name:'保存配置'}).click()
  expect(requests[1]).not.toHaveProperty('voice_catalog')
  expect(requests[1]).not.toHaveProperty('api_key')
})

test('ICL 2.0 手动同步仅显示复刻与手工音色来源',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  const provider={id:'pv_icl',name:'火山引擎',base_url:'https://openspeech.bytedance.com',configured:true,enabled:true,has_api_key:true,
    voice_catalog_project:'fixture-project',version:1,models:[{id:'pm_icl',alias:'seed-icl-2.0',model_id:'seed-icl-2.0',kind:'tts',enabled:true,version:1,
      tts_inventory:{preset:true,official_voices:0,custom_voices:0,voice_sync:true,voice_synced:false,voice_sources:["clone","manual"],voice_catalog_credentials:"ak_sk_project",voice_catalog_adapter:"volcengine",sync_voice_kind:"clone"}}]}
  const clone={id:'S_fixture',name:'复刻示例',preset:false,default:true,references:0,source:'clone'}
  let refresh=0
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{providers:[provider],connections:[]}}))
  await page.route('**/api/admin/providers/pv_icl/models/pm_icl/voices',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/providers/pv_icl/models/pm_icl/voices/refresh',r=>{refresh++;return r.fulfill({json:[clone]})})
  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/火山引擎/}).click()
  await page.getByRole('button',{name:'管理音色',exact:true}).click()
  const library=page.getByRole('region',{name:'音色管理'})
  await expect(library.getByText('尚未同步音色，点击「刷新音色」读取。',{exact:true})).toBeVisible()
  expect(refresh).toBe(0)
  await library.getByRole('button',{name:'刷新音色'}).press('Enter')
  await expect(library.getByRole('button',{name:'试听 复刻示例'})).toBeVisible()
  await expect(library.getByRole('status').filter({hasText:'已读取当前项目可用的复刻音色'})).toBeVisible()
  expect(refresh).toBe(1)
  await library.getByRole('combobox',{name:'音色来源'}).press('ArrowDown')
  await expect(page.locator('.ant-select-dropdown').getByText('复刻',{exact:true})).toBeVisible()
  await expect(page.locator('.ant-select-dropdown').getByText('系统',{exact:true})).toHaveCount(0)
})

test('切换同一供应商不同TTS模型仅读取各自已保存目录，刷新仅作用于当前模型',async({page})=>{
  await page.setViewportSize({width:1440,height:920})
  const first='speech-2.8-hd',second='speech-2.8-turbo'
  const makeInventory=()=>({preset:true,official_voices:0,custom_voices:0,voice_sync:true,voice_synced:true})
  const provider={id:'pv_multi',name:'MiniMax',base_url:'https://example.test',configured:true,enabled:true,has_api_key:true,version:1,
    models:[first,second].map((model,i)=>({id:'pm_'+i,alias:model,model_id:model,kind:'tts',enabled:true,version:1,tts_inventory:makeInventory()}))}
  const makeVoice=(id:string,name:string)=>({id,name,preset:false,default:true,references:0,source:'clone'})
  const snapshots=[[makeVoice('a','模型A已保存')],[makeVoice('b','模型B已保存')]]
  const upstream:number[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:admin}}))
  await page.route('**/api/admin/providers',r=>r.fulfill({json:{providers:[provider],connections:[],tts_presets:{}}}))
  for(const i of [0,1]){
    const path='**/api/admin/providers/pv_multi/models/pm_'+i+'/voices'
    await page.route(path,r=>r.fulfill({json:snapshots[i]}))
    await page.route(path+'/refresh',r=>{
      upstream.push(i)
      snapshots[i]=[makeVoice('new-'+i,'模型刷新结果 '+i)]
      return r.fulfill({json:snapshots[i]})
    })
  }
  await page.goto('/providers')
  await page.getByRole('button',{name:'TTS',exact:true}).click()
  await page.locator('.providerRail').getByRole('button',{name:/MiniMax/}).click()
  const open=async (model:string)=>page.getByRole('row').filter({hasText:model}).getByRole('button',{name:'管理音色',exact:true}).click()
  await open(first)
  await expect(page.getByRole('button',{name:'试听 模型A已保存'})).toBeVisible()
  expect(upstream).toEqual([])
  await page.getByRole('button',{name:'刷新音色'}).click()
  await expect(page.getByRole('button',{name:'试听 模型刷新结果 0'})).toBeVisible()
  expect(upstream).toEqual([0])
  await page.getByRole('button',{name:'返回模型目录'}).click()
  await open(second)
  await expect(page.getByRole('button',{name:'试听 模型B已保存'})).toBeVisible()
  await expect(page.getByRole('button',{name:'试听 模型刷新结果 0'})).toHaveCount(0)
  expect(upstream).toEqual([0])
  await page.getByRole('button',{name:'返回模型目录'}).click()
  await open(first)
  await expect(page.getByRole('button',{name:'试听 模型刷新结果 0'})).toBeVisible()
  expect(upstream).toEqual([0])
})
