import {expect,test} from '@playwright/test'
import {modelSchema} from './config-fixture'

for(const width of [1440,390])test('应用详情草稿与密钥删除 · '+width,async({page})=>{
  await page.setViewportSize({width,height:width===390?844:920})
  const app={id:'demo',name:'语音助手',enabled:true,model:'cascade',version:1,active_keys:1}
  let deleted=false
  const key={id:'key_demo',name:'集成测试',prefix:'od_demo',status:'active',created_at:'2026-01-01T00:00:00Z'}
  await modelSchema(page)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true,history_turns:7},inherits_override:true,
    service_defaults:{allow_override:true,history_turns:18,temperature:0,instructions:'服务默认提示词',max_tool_rounds:2,
      tool_result_timeout_s:30,tts_speaker:'Ryan',tts_instruct:'清楚自然'},
    stage_defaults:{judge:{temperature:0,max_tokens:1}}}}))
  await page.route('**/api/me/apps/demo/mcp',r=>r.fulfill({json:{version:1,executor_enabled:true,tools:[{id:'time',server:'Time',name:'当前时间',available:true,selected:false}]}}))
  await page.route('**/api/me/apps/demo/keys',r=>r.fulfill({json:deleted?[]:[key]}))
  await page.route('**/api/me/apps/demo/keys/key_demo',r=>{
    expect(r.request().method()).toBe('DELETE')
    deleted=true
    return r.fulfill({status:204})
  })
  await page.goto('/apps')
  const facts=page.locator('.appCard .appFacts').first()
  await expect(facts).toBeVisible()
  const cardPoint=(await facts.boundingBox())!
  await page.mouse.click(cardPoint.x+cardPoint.width/2,cardPoint.y+cardPoint.height/2)
  await expect(page).toHaveURL(/\/apps\/demo$/)
  await page.getByRole('link',{name:'会话配置',exact:true}).click()
  await expect(page.getByLabel('系统提示词')).toHaveValue('服务默认提示词')
  await expect(page.getByLabel('指定最大历史轮数')).toHaveValue('7')
  await page.getByRole('button',{name:'恢复默认值'}).click()
  await expect(page.getByText('服务默认 · 18',{exact:true})).toBeVisible()
  await page.getByLabel('系统提示词').fill('跨页草稿')
  for(const tab of ['工具','模型配置','会话配置','API 密钥']){
    await page.getByRole('link',{name:tab,exact:true}).click()
    if(tab==='工具'){
      await expect(page.getByRole('spinbutton',{name:'最大调用轮数'})).toHaveValue('2')
      await expect(page.getByRole('spinbutton',{name:'结果等待（秒）'})).toHaveValue('30')
      await page.getByRole('switch',{name:'当前时间'}).click()
      await page.getByRole('button',{name:'恢复默认值'}).click()
      await expect(page.getByRole('switch',{name:'当前时间'})).toBeChecked()
      await expect(page.getByText('工具选择')).toHaveCount(0)
    }
    if(tab==='模型配置'){
      await page.getByRole('button',{name:'设置语言模型参数'}).click()
      await expect(page.getByRole('switch',{name:'自定义温度'})).toBeVisible()
      await expect(page.getByRole('spinbutton',{name:'温度',exact:true})).toHaveValue('0')
      await expect(page.getByRole('button',{name:'恢复默认值'})).toHaveCount(0)
      await expect(page.getByText('语言模型参数',{exact:true})).toBeInViewport()
      await expect(page.locator('.cfgParams .appFormActions button')).toBeInViewport({ratio:1})
      await page.keyboard.press('Escape')
      // The closing dialog can still restore its trigger's focus. Finish
      // that lifecycle before opening the next settings surface.
      await expect(page.getByRole('dialog',{name:'语言模型参数'})).not.toBeVisible()
      await page.getByRole('button',{name:'配置语音合成'}).click()
      await expect(page.getByText('本地TTS/型号未上报',{exact:true}).last()).toBeVisible()
      const prompt=page.getByRole('textbox',{name:'合成提示词',exact:true})
      const style=page.getByRole('combobox',{name:'语音风格',exact:true})
      const speaker=page.getByRole('combobox',{name:'发音人',exact:true})
      await expect(prompt).toHaveValue('清楚自然')
      await expect(prompt).toBeDisabled()
      await expect(style).toBeDisabled()
      await expect(speaker).toBeDisabled()
      await page.getByRole('switch',{name:'自定义合成提示词',exact:true}).click({timeout:5000})
      await page.getByRole('switch',{name:'自定义发音人',exact:true}).click({timeout:5000})
      await style.focus()
      await expect(style).toBeFocused()
      await style.press('ArrowDown',{timeout:5000})
      await expect(style).toHaveAttribute('aria-expanded','true')
      const styleListId=await style.getAttribute('aria-controls')
      expect(styleListId).toBeTruthy()
      const styleList=page.locator(`[id="${styleListId}"]`)
      const service=styleList.getByRole('option',{name:'专业客服',exact:true})
      await expect(service).toBeVisible()
      const serviceId=await service.getAttribute('id')
      expect(serviceId).toBeTruthy()
      // Navigate the real active option rather than moving a pointer into a
      // re-aligning popup (which can schedule deferred focus restoration).
      for(let i=0;i<4&&await style.getAttribute('aria-activedescendant')!==serviceId;i++){
        await style.press('ArrowDown',{timeout:5000})
      }
      await expect(style).toHaveAttribute('aria-activedescendant',serviceId!)
      await style.press('Enter',{timeout:5000})
      await expect(prompt).toHaveValue(/专业客服/)
      await expect(style).toHaveAttribute('aria-expanded','false')
      // aria-expanded changes before rc-motion removes the old popup. In the
      // Windows trace it remained visible as the next search dropdown opened.
      await expect(styleList).not.toBeVisible()
      await expect(page.getByText('Ryan',{exact:true})).toBeVisible()
      await speaker.focus()
      await expect(speaker).toBeFocused()
      await speaker.fill('Vivian',{timeout:5000})
      await expect(speaker).toBeFocused()
      await expect(speaker).toHaveValue('Vivian')
      await expect(speaker).toHaveAttribute('aria-expanded','true')
      const speakerListId=await speaker.getAttribute('aria-controls')
      expect(speakerListId).toBeTruthy()
      const speakerList=page.locator(`[id="${speakerListId}"]`)
      const option=speakerList.getByRole('option',{name:'Vivian',exact:true})
      await expect(option).toBeVisible()
      await expect(speakerList.getByRole('option')).toHaveCount(1)
      const optionId=await option.getAttribute('id')
      expect(optionId).toBeTruthy()
      await expect(speaker).toHaveAttribute('aria-activedescendant',optionId!)
      await speaker.press('Enter',{timeout:5000})
      await expect(speaker).toHaveAttribute('aria-expanded','false')
      await expect(speakerList).not.toBeVisible()
      await expect(page.getByRole('dialog',{name:'配置语音合成'}).getByTitle('Vivian',{exact:true})).toBeVisible()
      await prompt.click({timeout:5000})
      await expect(prompt).toBeFocused()
      await prompt.fill('自然朗读')
      await expect(prompt).toHaveValue('自然朗读')
      await expect(page.getByText('自定义',{exact:true}).filter({visible:true})).toBeVisible()
      await page.getByRole('button',{name:/^确\s*定$/}).click()
    }
    if(tab==='会话配置')await expect(page.getByLabel('系统提示词')).toHaveValue('跨页草稿')
    await page.getByLabel('切换主题').click()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  }
  await page.getByRole('button',{name:/^删\s*除$/}).click()
  await expect(page.getByRole('dialog')).toContainText('立即失效')
  await page.getByRole('button',{name:'删除密钥'}).click()
  await expect(page.getByText('尚未创建密钥')).toBeVisible()
  await expect(page.getByRole('button',{name:'保存配置'})).toBeVisible()
})

test('非创建者拥有同域应用管理、密钥、日志、配置与在线调试权限',async({page})=>{
  const app={id:'demo',owner_id:2,creator:'林舟',name:'现有应用',enabled:true,model:'cascade',version:1,active_keys:1}
  await modelSchema(page)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true}}}))
  await page.goto('/apps')
  await expect(page.getByText('创建者 · 林舟')).toBeVisible()
  await expect(page.getByRole('button',{name:'停用',exact:true})).toBeVisible()
  await page.getByRole('button',{name:'管理应用 '+app.name}).click()
  const manage=page.getByRole('dialog',{name:'管理应用 · '+app.name})
  await expect(manage.getByRole('button',{name:'编辑应用'})).toBeVisible()
  await expect(manage.getByRole('button',{name:'停用应用'})).toBeVisible()
  await expect(manage.getByRole('button',{name:'删除应用'})).toBeVisible()
  await page.keyboard.press('Escape')
  await page.goto('/apps/demo/model')
  await expect(page.getByRole('button',{name:'设置语言模型参数'})).toBeVisible()
  await expect(page.getByRole('link',{name:'API 密钥',exact:true})).toBeVisible()
  await expect(page.getByRole('link',{name:'在线调试',exact:true})).toHaveAttribute('href','/playground/demo')
  await page.route('**/api/me/apps/demo/session-users',r=>r.fulfill({json:[]}))
  await page.route('**/api/me/apps/demo/sessions?*',r=>r.fulfill({json:{items:[],total:0}}))
  await page.getByRole('link',{name:'日志',exact:true}).click()
  await expect(page.getByRole('heading',{name:'会话日志'})).toBeVisible()
  await expect(page.getByLabel('搜索会话 ID 或密钥名称',{exact:true})).toBeVisible()
  await expect(page.getByText('只读 · 当前应用。不显示其他所有人的密钥名称。')).toHaveCount(0)
  await expect(page.getByText('暂无会话记录')).toBeVisible()
  await page.getByRole('link',{name:'会话配置'}).click()
  await page.getByLabel('系统提示词').fill('修改共享应用')
  await expect(page.getByRole('button',{name:'保存配置'})).toBeEnabled()
})

test('系统提示词不单列默认预览，继承、展开编辑及保存保持原样',async({page})=>{
  const app={id:'prompt-demo',name:'提示词演示',enabled:true,model:'cascade',version:1}
  const writes:string[]=[]
  let saved:string|null=null
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/prompt-demo/defaults',r=>r.fulfill({json:{
    version:app.version,model:app.model,defaults:{allow_override:true,instructions:saved},
    inherits_override:true,stage_defaults:{},service_defaults:{allow_override:true,instructions:'继承的演示提示词'}
  }}))
  await page.route('**/api/me/apps/prompt-demo/configuration',r=>{
    saved=r.request().postDataJSON().defaults.instructions
    writes.push(saved!)
    app.version++
    return r.fulfill({json:app})
  })
  await page.goto('/apps/prompt-demo/defaults')
  await expect(page.getByRole('heading',{name:'系统提示词',exact:true})).toBeVisible()
  await expect(page.getByText('默认提示词',{exact:true})).toHaveCount(0)
  await expect(page.getByRole('textbox',{name:'系统提示词',exact:true})).toHaveValue('继承的演示提示词')
  await page.getByRole('button',{name:'展开编辑',exact:true}).click()
  const editor=page.getByRole('dialog',{name:'编辑系统提示词',exact:true})
  await expect(editor.getByRole('textbox')).toHaveValue('继承的演示提示词')
  await editor.getByRole('textbox').fill('新的演示提示词')
  await editor.getByRole('button',{name:/^确\s*认$/}).click()
  await expect(page.getByRole('textbox',{name:'系统提示词',exact:true})).toHaveValue('新的演示提示词')
  expect(writes).toEqual([])
  await page.getByRole('button',{name:'保存配置',exact:true}).click()
  await page.getByRole('dialog',{name:'保存应用配置'}).getByRole('button',{name:'确认保存'}).click()
  await expect.poll(()=>writes).toEqual(['新的演示提示词'])
  await page.reload()
  await expect(page.getByRole('textbox',{name:'系统提示词',exact:true})).toHaveValue('新的演示提示词')
})


for(const saved of [false,true])test('0.6B 本地语音风格不可配置，已有覆盖需明确清除 · '+saved,async({page})=>{
  const app={id:'demo',name:'小模型语音助手',enabled:true,model:'cascade',version:1,active_keys:0}
  let stored:string|null=saved?'温柔朗读':null
  const writes:unknown[]=[]
  await modelSchema(page,false)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:app.version,model:app.model,
    defaults:{allow_override:true,tts_instruct:stored},service_defaults:{allow_override:true},stage_defaults:{},inherits_override:true}}))
  await page.route('**/api/me/apps/demo/configuration',r=>{
    stored=r.request().postDataJSON().defaults.tts_instruct
    writes.push(stored)
    app.version++
    return r.fulfill({json:app})
  })
  await page.goto('/apps/demo')
  await page.getByRole('link',{name:'模型配置',exact:true}).click()
  await page.getByRole('button',{name:'配置语音合成'}).click()
  // The selected voice remains configurable for both sizes.
  await expect(page.getByRole('switch',{name:'自定义发音人'})).toBeVisible()
  await expect(page.getByRole('combobox',{name:'语音风格',exact:true})).toHaveCount(0)
  if(saved){
    await expect(page.getByRole('textbox',{name:'合成提示词',exact:true})).toHaveValue('温柔朗读')
    await expect(page.getByRole('textbox',{name:'合成提示词',exact:true})).toBeDisabled()
    await expect(page.getByRole('button',{name:/^确\s*定$/})).toBeDisabled()
    expect(writes).toEqual([])
    await page.getByRole('switch',{name:'自定义合成提示词',exact:true}).click()
    await expect(page.getByRole('textbox',{name:'合成提示词',exact:true})).toHaveCount(0)
  }else{
    await expect(page.getByRole('switch',{name:'自定义合成提示词',exact:true})).toHaveCount(0)
  }
  await page.getByRole('button',{name:/^确\s*定$/}).click()
  expect(writes).toEqual([])
  if(saved){
    await page.getByRole('button',{name:'保存配置',exact:true}).click()
    await page.getByRole('dialog',{name:'保存应用配置'}).getByRole('button',{name:'确认保存'}).click()
    await expect.poll(()=>writes).toEqual([null])
  }
})
