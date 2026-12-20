import {createHash} from 'node:crypto'
import {localLlmCatalog,modelSchema} from './config-fixture'
import { test, expect } from '@playwright/test'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const app={id:'app_demo',name:'语音测试',enabled:true,model:'cascade',version:1}

test.beforeEach(async({page})=>{
  await page.route('**/api/me/apps/*/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:'user',name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app,{...app,id:'other',enabled:false}]}))
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:route.request().url().includes('aura-demo')?'aura':'cascade',defaults:{allow_override:true}}}))
})

test('应用直达、音频收发、转写、挂断与重新签票',async({page})=>{
  let tickets=0,frames=0,acks=0
  await page.route('**/v1/realtime/tickets',route=>{
    expect(route.request().headers()['x-csrf-token']).toBe('test')
    expect(route.request().postDataJSON()).toEqual({app_id:app.id})
    tickets++
    return route.fulfill({status:204})
  })
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update') {
        expect(event.session.model).toBe(app.model)
        ws.send(JSON.stringify({type:tickets===1?'session.created':'session.updated'}))
      }
      if(event.type==='playback.ack') acks++
      if(event.type==='input_audio_buffer.append'&&++frames===1) {
        expect(Buffer.from(event.audio,'base64')).toHaveLength(640)
        ws.send(JSON.stringify({type:'conversation.item.input_audio_transcription.completed',item_id:'i',transcript:'测试输入'}))
        ws.send(JSON.stringify({type:'response.text.delta',response_id:'r',delta:'测试回复'}))
        ws.send(JSON.stringify({type:'response.audio.delta',response_id:'r',delta:Buffer.alloc(960).toString('base64')}))
      }
    })
  })
  await page.goto('/apps/'+app.id)
  await page.getByText('在线调试').click()
  await page.getByRole('button',{name:'开始通话'}).press('Enter')
  await expect(page.getByRole('log')).toContainText('测试回复')
  await expect.poll(()=>acks).toBe(1)
  await page.getByText('静音',{exact:true}).click()
  await expect(page.getByText('取消静音')).toBeVisible()
  await page.getByText('结束通话').click()
  await expect(page.getByRole('log')).toContainText('测试输入')
  await page.getByRole('button',{name:'重新连接'}).click()
  await expect(page.getByText('结束通话')).toBeVisible()
  expect(tickets).toBe(2)
  await expect(page.getByRole('log')).toHaveCount(0)
  await page.getByText('结束通话').click()
})

test('文本调试不申请麦克风，支持多轮、流式回复和断线重连',async({page})=>{
  await page.addInitScript(()=>{
    navigator.mediaDevices.getUserMedia=async()=>{
      document.title='请求了麦克风'
      throw new Error('denied')
    }
  })
  let tickets=0,turns=0
  const messages:string[]=[]
  let finish=()=>{}
  let disconnect=()=>{}
  await page.route('**/v1/realtime/tickets',route=>{
    expect(route.request().postDataJSON()).toEqual({app_id:app.id})
    tickets++
    return route.fulfill({status:204})
  })
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    disconnect=()=>{void ws.close()}
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      if(e.type==='session.update'){
        expect(e.session).toMatchObject({model:app.model,modalities:['text'],turn_detection:null,
          instructions:'简短回复',extra_body:{auto_response:false}})
        ws.send(JSON.stringify({type:'session.created'}))
      }else if(e.type==='conversation.item.create'){
        expect(e.item.role).toBe('user')
        expect(e.item.content[0].type).toBe('input_text')
        messages.push(e.item.content[0].text)
      }else if(e.type==='response.create'){
        expect(messages).toHaveLength(++turns)
        ws.send(JSON.stringify({type:'response.output_text.delta',delta:'回答'}))
        finish=()=>{
          ws.send(JSON.stringify({type:'response.text.delta',delta:String(turns)}))
          ws.send(JSON.stringify({type:'response.done',response:{status:'completed'}}))
        }
      }
    })
  })
  await page.setViewportSize({width:390,height:844})
  await page.goto('/playground')
  await page.getByLabel('系统提示词').fill('简短回复')
  await page.getByRole('button',{name:'文本对话'}).click()
  const input=page.getByLabel('文本消息')
  await expect(input).toBeVisible()
  await expect(page.getByText('静音',{exact:true})).toHaveCount(0)
  await input.fill('  ')
  await expect(page.getByRole('button',{name:'发送'})).toBeDisabled()
  await input.fill(' 第一问 ')
  await input.press('Enter')
  await expect(page.getByRole('log')).toContainText('回答')
  await input.fill('第二问')
  await input.press('Enter')
  await expect(page.getByText('回复中')).toBeDisabled()
  finish()
  await expect(page.getByRole('log')).toContainText('回答1')
  await page.getByRole('button',{name:'发送'}).click()
  await expect.poll(()=>turns).toBe(2)
  finish()
  await expect(page.getByRole('log')).toContainText('回答2')
  await expect(page.getByRole('log')).toContainText('回答1')
  expect(messages).toEqual(['第一问','第二问'])
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  disconnect()
  await expect(page.getByRole('alert')).toContainText('连接已断开')
  await page.getByText('重新连接文本对话').click()
  await expect(input).toBeVisible()
  await expect(page.getByRole('log')).toHaveCount(0)
  expect(tickets).toBe(2)
  await page.getByText('结束对话').click()
  await expect(page).not.toHaveTitle('请求了麦克风')
})

test('不可用应用和票据拒绝',async({page})=>{
  await page.goto('/playground/other')
  await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeDisabled()
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:403,json:{}}))
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('alert')).toContainText('无法获取通话票据')
})

test('取消等待授权的通话会释放迟到的麦克风',async({page})=>{
  await page.addInitScript(()=>{
    const devices=navigator.mediaDevices
    const open=devices.getUserMedia.bind(devices)
    devices.getUserMedia=async constraints=>{
      const stream=await open(constraints)
      const track=stream.getAudioTracks()[0]
      const stop=track.stop.bind(track)
      track.stop=()=>{stop();document.title=track.readyState}
      document.title='permission'
      await new Promise<void>(resolve=>window.addEventListener('grant',()=>resolve(),{once:true}))
      return stream
    }
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page).toHaveTitle('permission')
  await page.getByText('取消连接').click()
  await page.evaluate(()=>window.dispatchEvent(new Event('grant')))
  await expect(page).toHaveTitle('ended')
})

test('双主题和窄屏布局',async({page})=>{
  await page.goto('/playground')
  await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeEnabled()
  for(const width of [1440,900,899,390]) {
    await page.setViewportSize({width,height:width===390?844:920})
    for(let i=0;i<2;i++) {
      await page.getByLabel('切换主题').click()
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    }
  }
})

test('创建 AURA 应用并在线使用文本和语音',async({page})=>{
  const aura={...app,id:'aura-demo',name:'AURA 调试',model:'aura'}
  let created=false
  let sessions=0
  await page.route('**/api/me/apps',route=>{
    if(route.request().method()==='POST'){
      expect(route.request().postDataJSON()).toMatchObject({model:'aura',name:aura.name})
      created=true
      return route.fulfill({status:201,json:aura})
    }
    return route.fulfill({json:created?[aura,app]:[app]})
  })
  await page.route('**/v1/realtime/tickets',route=>{
    expect(route.request().postDataJSON()).toEqual({app_id:aura.id})
    return route.fulfill({status:204})
  })
  await page.routeWebSocket('**/v1/realtime?model=aura',ws=>{
    let audioReceived=false
    let textReceived=false
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      const send=(event:object)=>ws.send(JSON.stringify(event))
      switch(event.type){
        case 'session.update':
          expect(event.session).toMatchObject({
            model:'aura',modalities:++sessions===1?['text']:['text','audio'],
            extra_body:{auto_response:false,presence_penalty:0,repetition_penalty:1}
          })
          send({type:'session.updated'})
          break
        case 'conversation.item.create':
          expect(event.item.content).toEqual([{type:'input_text',text:'你好 AURA'}])
          textReceived=true
          break
        case 'response.create':
          expect(textReceived).toBe(true)
          send({type:'response.output_text.delta',response_id:'text',delta:'AURA 文本回复'})
          send({type:'response.done',response:{status:'completed'}})
          break
        case 'input_audio_buffer.append':
          if(audioReceived) break
          audioReceived=true
          expect(Buffer.from(event.audio,'base64')).toHaveLength(640)
          send({type:'conversation.item.input_audio_transcription.completed',item_id:'speech',transcript:'语音输入'})
          send({type:'response.output_audio.delta',response_id:'speech-reply',audio:Buffer.alloc(960).toString('base64')})
          break
        case 'playback.ack':
          send({type:'response.output_text.delta',response_id:'speech-reply',delta:'AURA 语音回复'})
      }
    })
  })
  await page.setViewportSize({width:390,height:844})
  await page.goto('/apps')
  await page.getByRole('link',{name:'创建应用',exact:true}).click()
  await page.getByLabel('应用名称').fill(aura.name)
  const mode=page.getByRole('combobox',{name:'推理模式',exact:true})
  // Ant Design overlays the readonly combobox input with its visible selected value.
  // Click the visible value, as a user would, rather than the obscured input.
  await page.locator('.ant-select[aria-label="推理模式"]').getByText('全级联',{exact:true}).click({timeout:5000})
  await expect(mode).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('AURA 2',{exact:true}).click({timeout:5000})
  await expect(mode).toHaveAttribute('aria-expanded','false')
  await expect(page.locator('.ant-select[aria-label="推理模式"]')).toContainText('AURA 2')
  await page.getByRole('button',{name:/创\s*建\s*应\s*用/}).click()
  await expect(page.getByLabel('Python 接入示例')).toContainText('model=aura')
  await page.getByRole('link',{name:'在线调试'}).click()
  await expect(page.getByText(/AURA 2\s*·\s*aura/)).toBeVisible()
  await page.getByRole('button',{name:'文本对话',exact:true}).click()
  const input=page.getByLabel('文本消息')
  await input.fill('你好 AURA')
  await input.press('Enter')
  await expect(page.getByRole('log')).toContainText('AURA 文本回复')
  await page.getByRole('button',{name:'结束对话'}).click()
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByRole('log')).toContainText('语音输入')
  await expect(page.getByRole('log')).toContainText('AURA 语音回复')
  await page.getByRole('button',{name:'结束通话'}).click()
  expect(sessions).toBe(2)
})


test('云端工具中间轮保持等待状态并记录执行元数据',async({page})=>{
  let complete=()=>{}
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      const send=(event:object)=>ws.send(JSON.stringify(event))
      if(e.type==='session.update') send({type:'session.updated'})
      if(e.type==='response.create'){
        send({type:'response.done',response:{id:'r1',status:'completed'},console_mcp_pending:true})
        send({type:'console.mcp.completed',call_id:'c1',name:'test__lookup',request_id:'request-1',status:'completed',elapsed_ms:42})
        complete=()=>{
          send({type:'response.output_text.delta',response_id:'r2',delta:'工具调用完成'})
          send({type:'response.done',response:{id:'r2',status:'completed'}})
        }
      }
    })
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'文本对话',exact:true}).click()
  const input=page.getByLabel('文本消息')
  await input.fill('查询')
  await input.press('Enter')
  await page.getByRole('button',{name:'工具记录',exact:true}).click()
  await expect(page.getByText('test__lookup',{exact:true})).toBeVisible()
  await expect(page.getByText('42 ms · request-1')).toBeVisible()
  await expect(page.getByRole('button',{name:'回复中'})).toBeDisabled()
  complete()
  await page.getByRole('button',{name:'实时转写',exact:true}).click()
  await expect(page.getByRole('log')).toContainText('工具调用完成')
  await input.fill('下一轮')
  await expect(page.getByRole('button',{name:'发送',exact:true})).toBeEnabled()
  await page.getByRole('button',{name:'结束对话'}).click()
})


test('应用会话默认值保存并由 Playground 继承锁定字段',async({page})=>{
  let version=1
  let defaults:Record<string,unknown>={allow_override:true}
  await modelSchema(page)
  await page.route('**/api/me/apps/'+app.id+'/defaults',r=>r.fulfill({json:{version,model:app.model,defaults}}))
  await page.route('**/api/me/apps/'+app.id+'/configuration',async route=>{
    const update=route.request().postDataJSON()
    expect(update.version).toBe(version)
    expect(update.defaults).toMatchObject({allow_override:false,instructions:'应用默认提示词',temperature:0,max_tokens:512,vad_mode:'server_vad'})
    defaults=update.defaults
    version++
    await route.fulfill({json:{...app,version}})
  })
  await page.route('**/api/me/apps',route=>route.fulfill({json:[{...app,version}]}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  let initialized=false
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        expect(event.session).not.toHaveProperty('instructions')
        expect(event.session).not.toHaveProperty('temperature')
        expect(event.session).not.toHaveProperty('max_tokens')
        initialized=true
        ws.send(JSON.stringify({type:'session.updated'}))
      }
    })
  })
  await page.goto('/apps/'+app.id+'/defaults')
  await page.getByLabel('系统提示词').fill('应用默认提示词')
  await page.getByRole('switch',{name:'允许客户端覆盖默认值'}).click()
  await page.getByRole('combobox',{name:'轮次检测'}).press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText('语义检测',{exact:true}).click()
  await page.getByRole('switch',{name:'Smart Turn'}).click()
  await expect(page.locator('.ant-select-selection-item[title="VAD"]')).toBeVisible()
  await page.getByRole('link',{name:'模型配置'}).click()
  await page.getByRole('button',{name:'查看响应判定参数'}).click()
  await expect(page.getByText(/Judge 由推理服务指定/)).toBeVisible()
  await page.getByRole('button',{name:'关闭参数'}).click()
  await page.getByRole('button',{name:'设置语言模型参数'}).click()
  await page.getByRole('switch',{name:'自定义温度'}).click()
  await page.getByRole('spinbutton',{name:'温度',exact:true}).fill('0')
  await page.getByRole('switch',{name:'自定义最大输出 Token'}).click()
  await page.getByRole('spinbutton',{name:'最大输出 Token',exact:true}).fill('512')
  await page.getByRole('button',{name:/确\s*定/}).click()
  await page.getByRole('button',{name:'保存配置',exact:true}).click()
  await page.getByRole('button',{name:'确认保存'}).click()
  await expect(page.getByText(/v2$/)).toBeVisible()
  await page.getByText('在线调试').click()
  await expect(page.getByLabel('系统提示词')).toHaveValue('应用默认提示词')
  await expect(page.getByLabel('系统提示词')).toBeDisabled()
  await page.getByRole('button',{name:'文本对话',exact:true}).click()
  await expect.poll(()=>initialized).toBe(true)
  await expect(page.getByLabel('文本消息')).toBeVisible()
  await page.getByRole('button',{name:'结束对话'}).click()
})


test('Playground 展示真实响应性能并保留未上报字段',async({page})=>{
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      const send=(e:object)=>ws.send(JSON.stringify(e))
      if(event.type==='session.update') send({type:'session.updated'})
      if(event.type==='response.create'){
        send({type:'response.done',response:{id:'r',status:'completed'}})
        send({type:'console.performance.response',trace:{id:'trace-1',input_ref:'opaque',origin:'text',
          started_at:'2026-12-14T00:00:00Z',ended_at:'2026-12-14T00:00:01Z',status:'completed',
          ttft_ms:120,ttfa_ms:null,endpoint_to_audio_ms:null,input_tokens:10,output_tokens:5,
          token_source:'native_stage',stages:{'1':{omni_observed_submit_ms:5,omni_observed_first_ms:100,omni_observed_finish_ms:250,omni_llm_output_tokens:5}}}})
      }
    })
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'文本对话',exact:true}).click()
  await page.getByLabel('文本消息').fill('查询性能')
  await page.getByLabel('文本消息').press('Enter')
  await page.getByRole('button',{name:'性能',exact:true}).click()
  await expect(page.getByText('TTFT 120 ms · TTFA —')).toBeVisible()
  await page.getByText('TTFT 120 ms · TTFA —').click()
  // Legacy gateways provide response aggregates, not request-scoped traces.
  await expect(page.getByText('Stage 瀑布图 · 兼容响应汇总（ms）',{exact:true})).toBeVisible()
  await expect(page.getByRole('img',{name:/LLM，提交.*首输出/})).toBeVisible()
  await expect(page.getByText('Stage 瀑布图 · 原生请求零点（ms）',{exact:true})).toHaveCount(0)
  await expect(page.getByText('旧版响应汇总可能包含多个原生请求',{exact:false})).toBeVisible()
  await expect(page.getByText('原生 Stage 计数')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button',{name:'结束对话'}).click()
})

test('Playground 按协议标识关联气泡与性能，保留无关联、取消及无观测状态',async({page})=>{
  const sessionId='rt_playground_fixture'
  const ref=(id:string)=>createHash('sha256').update(sessionId+'\0input\0'+id).digest('hex')
  const first={omni_observed_submit_ms:10,omni_observed_first_ms:70,omni_observed_finish_ms:260,omni_llm_output_tokens:5}
  const missing={omni_observed_submit_ms:8}
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    let turn=0,input=''
    const send=(e:object)=>ws.send(JSON.stringify(e))
    const performance=(i:number,inputRef:string)=>{
      const cancelled=i===2,stage=cancelled?missing:first
      send({type:'console.performance.response',trace:{id:'trace-'+i,session_id:sessionId,input_ref:inputRef,origin:'text',
        started_at:'2026-12-14T00:00:00Z',ended_at:'2026-12-14T00:00:01Z',status:cancelled?'cancelled':'completed',
        ttft_ms:cancelled?null:i===1?120:666,ttfa_ms:null,endpoint_to_audio_ms:null,input_tokens:null,output_tokens:null,
        token_source:null,stages:{'2':stage},trace_detail:{gateway:{input_ms:0,endpoint_ms:null,response_created_ms:9,
          first_text_ms:cancelled?null:120,first_audio_ms:null,response_end_ms:490},
          native_requests:[{request_ref:'native-'+i,stages:{'2':stage}}],native_requests_truncated:false}}})
    }
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      if(e.type==='session.update')send({type:'session.updated'})
      if(e.type==='conversation.item.create')input=e.item.id
      if(e.type==='response.create'){
        const i=++turn,id='r-'+i
        send({type:'response.created',response:{id,metadata:{duplex_event:{input_item_id:input}}}})
        if(i!==2){
          send({type:'response.text.delta',response_id:id,delta:'回复'+i+' · '})
          send({type:'response.text.delta',response_id:id,delta:'流式续写'})
        }
        send({type:'response.done',response:{id,status:i===2?'cancelled':'completed'}})
        // Reverse the observation arrival order: unrelated and second response arrive before first.
        if(i===2){performance(3,ref('unseen-input'));performance(2,ref(input));performance(1,ref('item_1'))}
      }
    })
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'文本对话',exact:true}).click()
  const input=page.getByLabel('文本消息')
  await input.fill('第一问')
  await input.press('Enter')
  const a=page.getByRole('article',{name:'第 1 轮',exact:true})
  await expect(a.locator('[data-speaker=user]')).toContainText('第一问')
  await expect(a.locator('[data-speaker=assistant]')).toContainText('回复1 · 流式续写')
  await expect(a.locator('[data-speaker=assistant]')).toHaveCount(1)
  const open=a.getByRole('button',{name:'第 1 轮性能指标'})
  await open.click()
  let drawer=page.getByRole('dialog')
  await expect(drawer).toContainText('尚无已关联的性能观测')
  await page.keyboard.press('Escape')
  await expect(open).toBeFocused()
  await input.fill('第二问')
  await input.press('Enter')
  await expect(page.getByRole('article',{name:'第 2 轮',exact:true})).toContainText('已打断')
  await expect(a).toContainText('已完成')
  await open.click()
  drawer=page.getByRole('dialog')
  await expect(drawer).toContainText('第一问')
  await expect(drawer).toContainText('120 ms')
  await expect(drawer).toContainText('Stage 瀑布图 · 原生请求零点（ms）')
  await expect(drawer.getByText('响应观测结束',{exact:true})).toHaveCount(0)
  await drawer.getByRole('button',{name:'完整视图'}).click()
  await expect(drawer.getByText('响应观测结束',{exact:true})).toBeVisible()
  const pick=drawer.getByRole('combobox',{name:'选择轮次'})
  await pick.press('ArrowDown')
  await expect(pick).toHaveAttribute('aria-expanded','true')
  await drawer.getByRole('option',{name:'第 2 轮 · 文字',exact:true}).click()
  await expect(drawer).toContainText('第二问')
  await expect(drawer).toContainText('回复已打断')
  await expect(drawer).not.toContainText('666 ms')
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await expect.poll(()=>drawer.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  await expect(drawer.getByRole('button',{name:'首包视图'})).toHaveCount(0)
  await page.screenshot({path:test.info().outputPath('playground-mobile-drawer.png')})
  await page.keyboard.press('Escape')
  await expect(open).toBeFocused()
  await page.getByRole('button',{name:'性能',exact:true}).click()
  await expect(page.getByText('未关联的响应',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'TTFT 666 ms · TTFA —'})).toBeVisible()
  await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
  await expect(page.getByRole('dialog')).toContainText('第一问')
  await page.keyboard.press('Escape')
})

test('语音 Native 明确回填轮次、空状态保持指标布局，打断不挂断',async({page})=>{
  const sessionId='rt_native_fixture'
  const ref=createHash('sha256').update(sessionId+'\0input\0voice-one').digest('hex')
  const stamp='2026-12-18T00:00:00Z'
  const sends:CacheAction[]=[]
  type CacheAction={type:string,response_id?:string}
  let sent=false, observed=false
  let publish=()=>{}
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    const send=(e:object)=>ws.send(JSON.stringify(e))
    publish=()=>{
      observed=true
      send({type:'console.performance.response',trace:{
        id:'trace-known',session_id:sessionId,input_ref:ref,origin:'asr',started_at:stamp,ended_at:stamp,status:'completed',
        ttft_ms:211,ttfa_ms:440,endpoint_to_audio_ms:1000,input_tokens:119,output_tokens:45,token_source:'native_stage',
        stages:{},trace_detail:{gateway:{input_ms:70,endpoint_ms:0,response_created_ms:100,first_text_ms:281,first_audio_ms:510,response_end_ms:800},
          native_requests:[{request_ref:'native-known',stages:{'2':{omni_observed_submit_ms:10,omni_observed_first_ms:80,
            omni_observed_finish_ms:700,omni_llm_output_tokens:45,omni_llm_decode_ms:682,omni_llm_tps:64.52,omni_llm_tpot_ms:15.5}}}],
          native_requests_truncated:false}}})
    }
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update')send({type:'session.updated'})
      if(event.type==='input_audio_buffer.append'&&!sent){
        sent=true
        send({type:'conversation.item.input_audio_transcription.completed',item_id:'voice-one',transcript:'第一轮语音'})
        send({type:'response.created',response:{id:'r1'}})
        send({type:'response.output_audio_transcript.delta',response_id:'r1',delta:'已精确关联',
          metadata:{vllm_omni:{omniduplex_input_item_id:'voice-one'}}})
        send({type:'response.done',response:{id:'r1',status:'completed'}})
        send({type:'conversation.item.input_audio_transcription.completed',item_id:'voice-two',transcript:'准备打断的第二轮'})
        send({type:'response.created',response:{id:'r2'}})
        send({type:'response.audio.delta',response_id:'r2',delta:Buffer.alloc(48000).toString('base64'),
          metadata:{vllm_omni:{omniduplex_input_item_id:'voice-two'}}})
      }
      if(event.type==='output_audio_buffer.clear'){
        sends.push(event)
        send({type:'output_audio_buffer.cleared',response_id:event.response_id})
        send({type:'response.done',response:{id:event.response_id,status:'cancelled'}})
      }
    })
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const first=page.getByRole('article',{name:'第 1 轮',exact:true}),second=page.getByRole('article',{name:'第 2 轮',exact:true})
  await expect(first.locator('[data-speaker=assistant]')).toContainText('已精确关联')
  await expect(first.locator('[data-speaker=assistant]')).not.toContainText('未关联轮次')
  await first.getByRole('button',{name:'第 1 轮性能指标'}).click()
  const drawer=page.getByRole('dialog')
  await expect(drawer).toContainText('本轮尚无已关联的性能观测')
  for(const label of ['TTFT · 网关','TTFA · 网关','输入 Token','输出 Token'])await expect(drawer.getByText(label,{exact:true})).toBeVisible()
  expect(await drawer.locator('.turnMetricCards').getByText('—',{exact:true}).count()).toBe(4)
  await expect(drawer.getByRole('figure')).toHaveCount(0)
  publish()
  await expect(drawer).toContainText('64.52')
  await expect(drawer).toContainText('15.50')
  await expect(drawer.locator('.turnMetricCards').getByText('119',{exact:true})).toBeVisible()
  await expect(drawer.locator('.turnMetricCards').getByText('45',{exact:true})).toBeVisible()
  const clockLabels=await drawer.locator('.turnClock[aria-label]').evaluateAll(rows=>rows.map(row=>row.getAttribute('aria-label')))
  expect(clockLabels.indexOf('网关响应时间轴')).toBeGreaterThanOrEqual(0)
  expect(clockLabels.findIndex(label=>label?.includes('Native Stage'))).toBeGreaterThan(clockLabels.indexOf('网关响应时间轴'))
  await expect(drawer.getByRole('figure',{name:'Stage 瀑布图 · 原生请求零点（ms）'})).toBeVisible()
  expect(observed).toBe(true)
  await page.keyboard.press('Escape')
  const interrupt=page.getByRole('button',{name:'打断',exact:true})
  await expect(interrupt).toBeEnabled()
  await interrupt.click()
  await expect.poll(()=>sends).toEqual([{type:'output_audio_buffer.clear',response_id:'r2'}])
  await expect(second).toContainText('已打断')
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeEnabled()
})

test('授权工具、临时参数实际进入连接，波形仅随输入讲话变化',async({page})=>{
  let session:Record<string,unknown>={}
  const persistentWrites:string[]=[]
  page.on('request',req=>{if(['PATCH','PUT'].includes(req.method())&&req.url().includes('/api/me/apps'))persistentWrites.push(req.url())})
  await localLlmCatalog(page,{features:['文本生成'],parameters:['temperature','max_tokens']})
  await page.route('**/api/me/apps/model-schema',route=>route.fulfill({json:{profiles:{
    'cascade':{parameters:['temperature','max_tokens']},tts:{parameters:['tts_speaker']}},
    rules:{temperature:{min:0,max:2,step:.05},max_tokens:{min:1,max:4096,step:1},tts_speaker:{length:64}}}}))
  await page.route('**/api/me/apps/app_demo/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[
    {id:'1',name:'orders__lookup',server:'客服',available:true,selected:true},
    {id:'2',name:'do_not_show',server:'内部',available:true,selected:false},
    {id:'3',name:'orders__archive',server:'客服',available:false,selected:true}
  ]}}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  let emit:(value:Record<string,unknown>)=>void=()=>{}
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
    emit=value=>ws.send(JSON.stringify(value))
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        session=event.session
        emit({type:'session.created'})
      }
    })
  })
  await page.goto('/playground')
  await expect(page.getByText('orders__lookup')).toBeVisible()
  await expect(page.getByText('orders__archive')).toBeVisible()
  await expect(page.getByText('do_not_show')).toHaveCount(0)
  await page.getByRole('button',{name:'调整',exact:true}).click()
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel('调试Temperature').fill('2.5')
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await expect(dialog.getByText('请检查Temperature的取值范围。')).toBeVisible()
  await dialog.getByLabel('调试Temperature').fill('0.35')
  await dialog.getByLabel('调试最大输出').fill('480')
  await dialog.getByLabel('调试音色').fill('speaker_test')
  await dialog.getByLabel('临时系统提示词').fill('仅调试临时提示')
  await dialog.getByRole('combobox',{name:'调试打断策略'}).click()
  await page.getByText('播放期间聆听',{exact:true}).click()
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await expect(dialog).toBeHidden()
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByRole('button',{name:'结束通话'})).toBeVisible()
  expect(session).toMatchObject({temperature:0.35,max_tokens:480,overlap_policy:'listen_only',instructions:'仅调试临时提示',extra_body:{tts_speaker:'speaker_test'}})
  expect(persistentWrites).toEqual([])
  await expect(page.getByRole('button',{name:'调整',exact:true})).toBeDisabled()
  const wave=page.locator('.callWave')
  await expect(wave).not.toHaveClass(/\blive\b/)
  emit({type:'response.audio.delta',response_id:'fake-response',delta:Buffer.alloc(960).toString('base64')})
  await expect(wave).not.toHaveClass(/\blive\b/)
  emit({type:'input_audio_buffer.speech_started',item_id:'speech-one'})
  await expect(wave).toHaveClass(/\blive\b/)
  emit({type:'input_audio_buffer.speech_stopped',item_id:'speech-one'})
  await expect(wave).not.toHaveClass(/\blive\b/)
  emit({type:'input_audio_buffer.speech_started',item_id:'speech-two'})
  await expect(wave).toHaveClass(/\blive\b/)
  await page.getByRole('button',{name:'静音',exact:true}).click()
  await expect(wave).not.toHaveClass(/\blive\b/)
  emit({type:'input_audio_buffer.speech_started',item_id:'speech-three'})
  await expect(wave).not.toHaveClass(/\blive\b/)
  await page.getByRole('button',{name:'取消静音'}).click()
  await expect(wave).not.toHaveClass(/\blive\b/)
  await page.getByRole('button',{name:'结束通话'}).click()
  await expect(wave).not.toHaveClass(/\blive\b/)
})
