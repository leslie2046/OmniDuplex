import {expect, test, type Page} from '@playwright/test'

const inheritedSession={
  type:'realtime',
  audio:{input:{format:{type:'audio/pcm',rate:16000}},output:{format:{type:'audio/pcm',rate:24000}}},
}

async function guide(page:Page, allow=true, supported=true, defaultsGate?:Promise<void>){
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:1,username:'demo',role:'admin',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{
    id:'app_demo',name:'客服助手',owner_id:1,enabled:true,model:'cascade',version:1,active_keys:1,
  }]}))
  await page.route('**/api/me/apps/app_demo/defaults',async r=>{
    await defaultsGate
    await r.fulfill({json:{
      defaults:{allow_override:allow,overlap_policy:'listen_only'},service_defaults:{},semantic_interrupt_supported:supported,
    }})
  })
  await page.goto('/guide/app_demo#input')
  // The generic preview can render before the app list resolves. Do not test
  // its permissions as if they were the selected application's permissions.
  await expect(page.getByRole('link',{name:'管理当前应用密钥'})).toHaveAttribute('href','/apps/app_demo/keys')
  return page.getByLabel('JSON · 客户端发送')
}

test('首帧区分输入输出，按权限预览并复制当前实际示例',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  // Force the selected-app permission read to remain pending. This is the
  // same intermediate state seen intermittently on the Windows runner.
  let releaseDefaults=()=>{}
  const defaultsGate=new Promise<void>(resolve=>{releaseDefaults=resolve})
  const example=page.getByLabel('JSON · 客户端发送')
  const fields=async()=>JSON.parse((await example.textContent())!).session
  try{
    await guide(page,true,true,defaultsGate)
    await expect(page.getByText('正在读取应用权限…',{exact:true})).toBeVisible()
    await expect.poll(fields).toEqual(inheritedSession)
    await expect(page.getByRole('button',{name:'允许覆盖'})).toBeDisabled()
  }finally{releaseDefaults()}
  await expect(page.getByRole('button',{name:'允许覆盖'})).toBeEnabled()
  await expect(example).toContainText('semantic_interrupt')
  const choose=(group:string,name:string)=>page.getByRole('group',{name:group}).getByRole('button',{name}).click()
  await expect.poll(fields).toMatchObject({...inheritedSession,output_modalities:['audio'],overlap_policy:'semantic_interrupt'})
  await choose('输入模态','仅文本')
  await expect.poll(fields).toMatchObject({input_modalities:['text'],output_modalities:['audio'],turn_detection:null})
  await expect(page.getByLabel('打断策略',{exact:true})).toBeDisabled()
  await choose('输入模态','语音＋文本')
  await choose('输出模态','仅文本')
  await expect.poll(fields).toMatchObject({input_modalities:['text','audio'],output_modalities:['text']})
  await expect.poll(fields).toMatchObject({overlap_policy:'listen_only',turn_detection:{interrupt_response:false}})
  await expect(page.getByText(/示例改为播放期间聆听/)).toBeVisible()
  await page.getByLabel('打断策略',{exact:true}).selectOption('barge_in_on_speech')
  await expect.poll(fields).toMatchObject({turn_detection:{interrupt_response:true}})
  await page.getByRole('button',{name:'复制',exact:true}).click()
  // Windows converts clipboard line endings to CRLF. Keep all other whitespace exact.
  const expected=await example.textContent()
  await expect.poll(async()=> (await page.evaluate(()=>navigator.clipboard.readText())).replace(/\r\n/g,'\n')).toBe(expected)
  await choose('允许客户端覆盖','禁止覆盖')
  await expect.poll(fields).toEqual(inheritedSession)
})

test('锁定应用不能切换为允许覆盖',async({page})=>{
  const example=await guide(page,false)
  await expect(page.getByText(/沿用应用配置。禁止覆盖时/)).toBeVisible()
  await expect(page.getByRole('button',{name:'允许覆盖'})).toBeDisabled()
  await expect.poll(async()=>JSON.parse((await example.textContent())!)).toEqual({type:'session.update',session:inheritedSession})
})

test('无语义能力的应用不能选语义打断',async({page})=>{
  const example=await guide(page,true,false)
  await expect(page.getByText(/应用未开放语义打断/)).toBeVisible()
  await expect(page.getByLabel('打断策略',{exact:true}).locator('option[value=semantic_interrupt]')).toBeDisabled()
  await expect(example).not.toContainText('semantic_interrupt')
})

test('窄屏目录可搜索播放回执、切换章节并在退出时恢复焦点',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  await guide(page)
  const open=page.getByRole('button',{name:'目录与搜索'})
  await open.click()
  const menu=page.getByRole('dialog',{name:'文档目录'})
  await menu.getByLabel('搜索文档').fill('playback.ack')
  await menu.getByRole('link',{name:/^播放回执/}).click()
  await expect(page).toHaveURL('/guide/app_demo#ack')
  await expect(page.getByLabel('JSON · 客户端发送')).toContainText('"played_ms": 3000')
  await open.click()
  await page.keyboard.press('Escape')
  await expect(open).toBeFocused()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
})

test('应用列表加载失败可重试，空列表保留通用文档和手动复制',async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:1,username:'demo',role:'user',status:'active'}}}))
  let failed=true
  await page.route('**/api/me/apps',r=>r.fulfill(failed?{status:503,json:{detail:'offline'}}:{json:[]}))
  await page.addInitScript(()=>Object.defineProperty(navigator,'clipboard',{value:undefined}))
  await page.goto('/guide')
  await expect(page.getByText(/未能加载应用/)).toBeVisible()
  failed=false
  await page.getByRole('button',{name:'重新加载'}).click()
  await expect(page.getByText(/还没有应用/)).toBeVisible()
  await expect(page.getByRole('link',{name:'管理当前应用密钥'})).toHaveCount(0)
  await page.getByRole('button',{name:'复制链接'}).click()
  await expect(page.getByLabel('复制内容')).toHaveValue(/\/guide#intro$/)
})

test('文字播报示例按场景生成有序独立帧',async({page})=>{
  await guide(page)
  await page.goto('/guide/app_demo#speech')
  await page.setViewportSize({width:375,height:780})
  for(const name of ['整段','流式追加','排队','取消']){
    await page.getByRole('group',{name:'播报场景'}).getByRole('button',{name}).click()
    const example=page.getByLabel('JSON · 每行单独发送一帧',{exact:true})
    const frames=(await example.textContent())!.split('\n').map(line=>JSON.parse(line))
    expect(frames[0]).toMatchObject({type:'speech_text_buffer.append',seq:0})
    expect(new Set(frames.map(frame=>frame.request_id)).size).toBe(1)
    if(name==='排队'||name==='取消')expect(frames[0].busy).toBe('wait')
    if(name==='流式追加')expect(frames[1]).toMatchObject({type:'speech_text_buffer.append',seq:1})
    expect(frames.at(-1)).toMatchObject(name==='取消'?{type:'speech_text_buffer.clear'}:
      {type:'speech_text_buffer.commit',seq:frames.length-1})
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  }
})
