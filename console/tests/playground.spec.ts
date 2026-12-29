import {playgroundOpened, startPlaygroundText} from './playground-mode-fixture'
import {createHash} from 'node:crypto'
import {readFile} from 'node:fs/promises'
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

test('Playground 临时 VAD 正确传入、确认、锁定及恢复继承',async({page})=>{
  await modelSchema(page)
  const presets={fast:{candidate_silence_ms:300,max_silence_ms:900,completion_threshold:.5},
    balanced:{candidate_silence_ms:500,max_silence_ms:1500,completion_threshold:.5},
    patient:{candidate_silence_ms:1000,max_silence_ms:3000,completion_threshold:.5}}
  await page.route('**/api/me/apps/'+app.id+'/defaults',r=>r.fulfill({json:{version:1,model:'cascade',
    defaults:{allow_override:true,vad_mode:'semantic_vad',smart_turn:{preset:'balanced',preset_version:'console_v1'}},
    smart_turn_presets:presets,smart_turn_saved_parameters:presets.balanced,semantic_interrupt_supported:true}}))
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
  const requests:any[]=[]
  let frames=0,confirmTurn=true,rejectedFrames=0
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    let rejected=false
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        const mode=event.session.extra_body.console_playground_mode
        requests.push(mode)
        rejected=!!mode.turn&&!confirmTurn
        const ack=playgroundOpened(event)
        ws.send(JSON.stringify({...ack,...(mode.turn&&confirmTurn?{console_playground_turn:{request_id:mode.id,parameters:mode.turn}}:{})}))
      }
      if(event.type==='input_audio_buffer.append'){frames++;if(rejected)rejectedFrames++}
    })
  })
  await page.goto('/apps/'+app.id)
  await page.getByText('在线调试').click()
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'调整会话参数'})
  await dialog.getByRole('combobox',{name:'轮次判停档位'}).press('ArrowDown')
  await page.getByRole('option',{name:'更快',exact:true}).click()
  await dialog.getByText('轮次判停参数',{exact:true}).click()
  await dialog.getByRole('spinbutton',{name:'首次静音阈值（ms）'}).fill('700')
  await expect(dialog.locator('.ant-select-selection-item[title="自定义"]')).toBeVisible()
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  const panel=page.getByRole('tabpanel',{name:'会话参数'})
  await expect(panel.getByText('临时调整 · 下次连接生效',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  await expect(page.getByText('临时轮次参数 · 已生效',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'调整',exact:true})).toBeDisabled()
  expect(requests[0].turn).toEqual({type:'semantic_vad',candidate_silence_ms:700,max_silence_ms:900,completion_threshold:.5})
  await expect.poll(()=>frames).toBeGreaterThan(0)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  await dialog.getByRole('button',{name:'恢复应用轮次设置'}).click()
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  expect(requests[1]).not.toHaveProperty('turn')
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  await dialog.getByRole('combobox',{name:'调试轮次检测'}).press('ArrowDown')
  await page.getByRole('option',{name:'VAD',exact:true}).click()
  await dialog.getByRole('spinbutton',{name:'调试结束静音时长'}).fill('640')
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await expect(panel.getByText('640 ms',{exact:true})).toBeVisible()
  confirmTurn=false
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('log')).toContainText('推理服务未确认临时轮次参数')
  expect(requests[2].turn).toEqual({type:'server_vad',silence_duration_ms:640})
  expect(rejectedFrames).toBe(0)
  await startPlaygroundText(page)
  expect(requests[3]).not.toHaveProperty('turn')
  await expect(panel.getByText('不适用',{exact:true}).first()).toBeVisible()
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})

test('应用直达、音频收发、转写、挂断与重新签票',async({page})=>{
  let tickets=0,frames=0,acks=0
  await page.route('**/v1/realtime/tickets',route=>{
    expect(route.request().headers()['x-csrf-token']).toBe('test')
    expect(route.request().postDataJSON()).toEqual({app_id:app.id})
    tickets++
    return route.fulfill({status:204})
  })
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    let typedId=''
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update') {
        expect(event.session.model).toBe(app.model)
        if(tickets===1)ws.send(JSON.stringify({type:'session.created'}))
        ws.send(JSON.stringify(playgroundOpened(event)))
      }
      if(event.type==='playback.ack') acks++
      if(event.type==='conversation.item.create'&&event.item.content?.[0]?.text==='通话内的文字')typedId=event.item.id
      if(event.type==='response.create'&&typedId){
        ws.send(JSON.stringify({type:'response.created',response:{id:'typed',metadata:{duplex_event:{input_item_id:typedId}}}}))
        ws.send(JSON.stringify({type:'response.output_text.delta',response_id:'typed',delta:'**通话内的回复**'}))
        ws.send(JSON.stringify({type:'response.done',response:{id:'typed',status:'completed'}}))
      }
      if(event.type==='input_audio_buffer.append'&&++frames===1) {
        expect(Buffer.from(event.audio,'base64')).toHaveLength(640)
        for(let i=0;i<201;i++)ws.send(JSON.stringify({type:'extension.notice',index:i}))
        ws.send(JSON.stringify({type:'conversation.item.input_audio_transcription.completed',item_id:'i',transcript:'测试输入'}))
        ws.send(JSON.stringify({type:'response.created',response:{id:'r',metadata:{duplex_event:{input_item_id:'i'}}}}))
        ws.send(JSON.stringify({type:'response.output_audio_transcript.delta',response_id:'r',delta:'测试回复'}))
        ws.send(JSON.stringify({type:'response.output_audio.delta',response_id:'r',delta:Buffer.alloc(960).toString('base64')}))
        ws.send(JSON.stringify({type:'response.done',response:{id:'r',status:'completed'}}))
      }
    })
  })
  await page.goto('/apps/'+app.id)
  await page.getByText('在线调试').click()
  await page.getByRole('button',{name:'开始通话'}).press('Enter')
  await expect(page.getByRole('log')).toContainText('测试回复')
  await expect.poll(()=>acks).toBe(1)
  await page.getByRole('button',{name:'查看 Realtime 事件'}).click()
  const events=page.getByLabel('Realtime 事件记录')
  await expect(events.locator('summary').filter({hasText:'extension.notice'})).toHaveCount(201)
  const firstEvent=events.locator('summary').first()
  await expect(firstEvent.locator('time')).toHaveText(/\d{2}:\d{2}:\d{2}\.\d{3}/)
  await expect(firstEvent.locator('span')).toHaveText('发送')
  await expect(firstEvent.locator('code')).toHaveText('session.update')
  await expect(events).toContainText('"delta":"测试回复"')
  const downloadPromise=page.waitForEvent('download')
  await page.getByRole('button',{name:'批量导出'}).click()
  const download=await downloadPromise
  expect(download.suggestedFilename()).toMatch(/^realtime-events-.*Z\.json$/)
  const exported=JSON.parse(await readFile(await download.path(),'utf8')) as {at:string;direction:string;type:string;raw:string}[]
  expect(exported[0]).toEqual({at:expect.stringMatching(/^\d{2}:\d{2}:\d{2}\.\d{3}$/),direction:'发送',type:'session.update',raw:expect.any(String)})
  expect(exported.filter(event=>event.type==='extension.notice').map(event=>JSON.parse(event.raw).index)).toEqual(Array.from({length:201},(_,index)=>index))
  expect(JSON.parse(exported.find(event=>event.type==='response.output_audio.delta')!.raw)).toEqual({type:'response.output_audio.delta',response_id:'r',delta:{omitted:'media',characters:1280}})
  expect(exported.find(event=>event.type==='input_audio_buffer.append')?.raw).not.toMatch(/["']audio["']:["']/)
  for(const [type,bytes] of [['input_audio_buffer.append',640],['response.output_audio.delta',960]] as const){
    const row=events.locator('details').filter({hasText:type}).first()
    await row.locator('summary').click()
    const packet=JSON.parse(await row.locator('pre').innerText())
    expect(packet.audio??packet.delta).toEqual({omitted:'media',characters:4*Math.ceil(bytes/3)})
  }
  await page.keyboard.press('Escape')
  await page.getByLabel('输入消息').fill('通话内的文字')
  await page.getByRole('button',{name:'发送文字'}).click()
  await expect(page.getByRole('log').locator('strong')).toHaveText('通话内的回复')
  await expect(page.getByRole('article',{name:'第 2 轮'})).toContainText('E2E-TTFT')
  expect(tickets).toBe(1)
  await page.getByRole('button',{name:'静音',exact:true}).click()
  await expect(page.getByRole('button',{name:'取消静音'})).toBeVisible()
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  await expect(page.getByRole('log')).toContainText('测试输入')
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  expect(tickets).toBe(2)
  await expect(page.getByRole('log')).not.toContainText('测试输入')
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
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
  let sendEvent=(_raw:string)=>{}
  await page.route('**/v1/realtime/tickets',route=>{
    expect(route.request().postDataJSON()).toEqual({app_id:app.id})
    tickets++
    return route.fulfill({status:204})
  })
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    disconnect=()=>{void ws.close()}
    sendEvent=raw=>ws.send(raw)
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      if(e.type==='session.update'){
        expect(e.session).toMatchObject({type:'realtime',model:app.model,output_modalities:['text'],turn_detection:null,
          instructions:'简短回复',extra_body:{auto_response:false}})
        ws.send(JSON.stringify(playgroundOpened(e)))
      }else if(e.type==='conversation.item.create'){
        expect(e.item.role).toBe('user')
        expect(e.item.content[0].type).toBe('input_text')
        messages.push(e.item.content[0].text)
      }else if(e.type==='response.create'){
        expect(messages).toHaveLength(++turns)
        ws.send(JSON.stringify({type:'response.output_text.delta',delta:'回答'}))
        finish=()=>{
          ws.send(JSON.stringify({type:'response.output_text.delta',delta:String(turns)}))
          ws.send(JSON.stringify({type:'response.done',response:{status:'completed'}}))
        }
      }
    })
  })
  await page.setViewportSize({width:390,height:844})
  await page.goto('/playground')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByLabel('系统提示词').fill('简短回复')
  await startPlaygroundText(page,true)
  const input=page.getByLabel('输入消息')
  await expect(input).toBeVisible()
  await expect(page.getByRole('button',{name:'静音',exact:true})).toHaveCount(0)
  await input.fill('  ')
  await expect(page.getByRole('button',{name:'发送文字'})).toBeDisabled()
  await input.fill(' 第一问 ')
  await input.press('Enter')
  await expect(page.getByRole('log')).toContainText('回答')
  await input.fill('第二问')
  await expect(page.getByRole('button',{name:'发送文字'})).toBeEnabled()
  finish()
  await expect(page.getByRole('log')).toContainText('回答1')
  await page.getByRole('button',{name:'发送文字'}).click()
  await expect.poll(()=>turns).toBe(2)
  finish()
  await expect(page.getByRole('log')).toContainText('回答2')
  await expect(page.getByRole('log')).toContainText('回答1')
  expect(messages).toEqual(['第一问','第二问'])
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  const showEvents=page.getByRole('button',{name:'查看 Realtime 事件'})
  await showEvents.click()
  const eventDialog=page.getByRole('dialog',{name:'Realtime 事件',exact:true})
  const clearEvents=eventDialog.getByRole('button',{name:'清空',exact:true})
  const eventLog=eventDialog.getByRole('region',{name:'Realtime 事件记录'})
  await expect(eventLog).toContainText('session.update')
  await clearEvents.click()
  const confirmation=page.getByRole('dialog',{name:'清空 Realtime 事件？'})
  await expect(confirmation.getByRole('button',{name:/取\s*消/})).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(clearEvents).toBeFocused()
  await expect(eventLog).toContainText('session.update')
  await clearEvents.click()
  await confirmation.getByRole('button',{name:'确认清空'}).click()
  await expect(eventDialog.getByText('暂无连接事件')).toBeVisible()
  await expect(eventDialog.getByText('0 条事件')).toBeFocused()
  await expect(clearEvents).toBeDisabled()
  await expect(eventDialog.getByRole('button',{name:'批量导出'})).toBeDisabled()
  sendEvent('{ "type": "response.listen", "demo": true }')
  await expect(eventLog.locator('summary')).toHaveCount(1)
  expect(JSON.parse(await eventLog.locator('pre').innerText())).toEqual({type:'response.listen',demo:true})
  await page.keyboard.press('Escape')
  await expect(showEvents).toBeFocused()
  await expect(page.getByRole('log')).toContainText('回答1')
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  expect(tickets).toBe(1)
  disconnect()
  await expect(page.getByRole('log').getByRole('alert')).toContainText('连接已断开，未收到明确原因')
  await input.fill('重新连接后发送')
  await input.press('Enter')
  expect(tickets).toBe(1)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  await expect(input).toHaveValue('重新连接后发送')
  await input.press('Enter')
  await expect(page.getByRole('log')).toContainText('重新连接后发送')
  await expect(page.getByRole('log')).not.toContainText('回答1')
  expect(tickets).toBe(2)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  await expect(page).not.toHaveTitle('请求了麦克风')
})

test('不可用应用和票据拒绝',async({page})=>{
  await page.goto('/playground/other')
  await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeDisabled()
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:403,json:{}}))
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('log').getByRole('alert')).toContainText('无法获取通话票据')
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
  await page.routeWebSocket('**/v1/realtime?model=aura&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    let audioReceived=false
    let textReceived=false
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      const send=(event:object)=>ws.send(JSON.stringify(event))
      switch(event.type){
        case 'session.update':
          expect(event.session).toMatchObject({
            type:'realtime',model:'aura',output_modalities:++sessions===1?['text']:['audio'],
            extra_body:{auto_response:false,presence_penalty:0,repetition_penalty:1}
          })
          send(playgroundOpened(event))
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
          send({type:'response.output_audio.delta',response_id:'speech-reply',delta:Buffer.alloc(960).toString('base64')})
          break
        case 'playback.ack':
          send({type:'response.output_audio_transcript.delta',response_id:'speech-reply',delta:'AURA 语音回复'})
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
  await expect(page.getByText(/AURA 2 连接已运行的 AURA Stage 服务/)).toHaveCount(0)
  await page.getByRole('button',{name:/创\s*建\s*应\s*用/}).click()
  await expect(page.getByText(/\/v1\/realtime\?model=aura/)).toBeVisible()
  await page.getByRole('link',{name:'在线调试'}).click()
  await expect(page.getByText(/AURA 2\s*·\s*aura/)).toBeVisible()
  await startPlaygroundText(page)
  const input=page.getByLabel('输入消息')
  await input.fill('你好 AURA')
  await input.press('Enter')
  await expect(page.getByRole('log')).toContainText('AURA 文本回复')
  await page.getByRole('button',{name:'结束通话'}).click()
  await page.getByRole('combobox',{name:'输入模式'}).press('ArrowDown')
  await page.getByRole('option',{name:'语音＋文本输入',exact:true}).click()
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByRole('log')).toContainText('语音输入')
  await expect(page.getByRole('log')).toContainText('AURA 语音回复')
  await page.getByRole('button',{name:'结束通话'}).click()
  expect(sessions).toBe(2)
})


test('云端工具保留等待状态，显示 Logo、结果与输入输出',async({page,context})=>{
  let complete=()=>{}
  const logo='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  await page.route('**/api/me/apps/app_demo/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[
    {id:'1',name:'juhe__get_weather',server:'聚合数据',selected:true,available:true,icon_data:logo}
  ]}}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      const send=(event:object)=>ws.send(JSON.stringify(event))
      if(e.type==='session.update') send(playgroundOpened(e))
      if(e.type==='response.create'){
        send({type:'response.done',response:{id:'r1',status:'completed'},console_mcp_pending:true})
        send({type:'console.mcp.started',response_id:'r1',call_id:'c1',name:'juhe__get_weather',request_id:'request-1',status:'running',arguments:'{"city":"杭州"}'})
        complete=()=>{
          send({type:'console.mcp.completed',response_id:'r1',call_id:'c1',name:'juhe__get_weather',request_id:'request-1',status:'completed',elapsed_ms:300,output:'{"weather":"多云"}'})
          send({type:'console.mcp.completed',response_id:'r1',call_id:'c2',name:'juhe__get_weather',request_id:'request-2',status:'tool_execution_failed',elapsed_ms:300,arguments:'{"city":"苏州"}',output:'{"error":"查询失败"}'})
          send({type:'response.output_text.delta',response_id:'r2',delta:'**工具调用完成**'})
          send({type:'response.done',response:{id:'r2',status:'completed'}})
        }
      }
    })
  })
  await page.goto('/playground')
  await startPlaygroundText(page)
  const input=page.getByLabel('输入消息')
  await input.fill('查询')
  await input.press('Enter')
  const tools=page.locator('.pgToolCall')
  const tool=tools.first()
  await expect(tool).toContainText('执行中')
  await expect(tool).toHaveCSS('border-top-width','0px')
  await expect(tool.locator('summary img')).toHaveAttribute('src',logo)
  await expect(tool.getByText('等待工具返回…')).toBeHidden()
  await tool.locator('summary').click()
  await expect(tool.getByText('等待工具返回…')).toBeVisible()
  await expect.poll(()=>tool.locator('.pgToolBody').evaluate(node=>node.getBoundingClientRect().width)).toBeGreaterThan(500)
  await expect(tool).toContainText('杭州')
  await expect(page.getByRole('button',{name:'发送文字'})).toBeDisabled()
  complete()
  await expect(tool).toContainText('执行成功（0.3s）')
  await expect(tool).toContainText('多云')
  const failed=tools.nth(1)
  await expect(failed.locator('summary')).toContainText('执行失败（0.3s）')
  await expect(failed.getByText('查询失败',{exact:false})).toBeHidden()
  await failed.locator('summary').press('Enter')
  await expect(failed.getByText('查询失败',{exact:false})).toBeVisible()
  const reply=page.locator('.pgUtterance[data-speaker=assistant]')
  await expect(reply.locator('strong')).toContainText('工具调用完成')
  await expect(reply.locator('.pgToolCall')).toHaveCount(2)
  const aligned=await reply.locator('.pgToolChevron').evaluateAll(arrows=>arrows.map(arrow=>arrow.getBoundingClientRect().right))
  expect(Math.abs(aligned[0]-aligned[1])).toBeLessThan(1)
  await expect(page.getByRole('log')).toHaveText(/查询[\s\S]*执行成功[\s\S]*工具调用完成/)
  await reply.getByRole('button',{name:'复制消息'}).click()
  await expect(reply.locator('.pgMessageActions').getByRole('status')).toHaveText('已复制')
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe('**工具调用完成**')
  await input.fill('下一轮')
  await expect(page.getByRole('button',{name:'发送文字',exact:true})).toBeEnabled()
  await page.getByRole('button',{name:'结束通话'}).click()
})


test('应用会话默认值保存并由 Playground 继承锁定字段',async({page})=>{
  let version=1
  let defaults:Record<string,unknown>={allow_override:true}
  await modelSchema(page)
  const smart_turn_presets={
    fast:{candidate_silence_ms:300,max_silence_ms:2000,completion_threshold:.5},
    balanced:{candidate_silence_ms:1200,max_silence_ms:4000,completion_threshold:.5},
    patient:{candidate_silence_ms:1500,max_silence_ms:8000,completion_threshold:.5},
  }
  await page.route('**/api/me/apps/'+app.id+'/defaults',r=>r.fulfill({json:{version,model:app.model,defaults,smart_turn_presets}}))
  await page.route('**/api/me/apps/'+app.id+'/configuration',async route=>{
    const update=route.request().postDataJSON()
    expect(update.version).toBe(version)
    expect(update.defaults).toMatchObject({allow_override:false,instructions:'应用默认提示词',temperature:0,max_tokens:512,
      vad_mode:'server_vad',tts_speaker:'Vivian',tts_instruct:'自然朗读'})
    defaults=update.defaults
    version++
    await route.fulfill({json:{...app,version}})
  })
  await page.route('**/api/me/apps',route=>route.fulfill({json:[{...app,version}]}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  let initialized=false
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        expect(event.session).not.toHaveProperty('instructions')
        expect(event.session).not.toHaveProperty('temperature')
        expect(event.session).not.toHaveProperty('max_output_tokens')
        initialized=true
        ws.send(JSON.stringify(playgroundOpened(event)))
      }
    })
  })
  await page.goto('/apps/'+app.id+'/defaults')
  await page.getByLabel('系统提示词').fill('应用默认提示词')
  await page.getByRole('switch',{name:'允许客户端覆盖默认值'}).click()
  await page.getByRole('combobox',{name:'轮次检测'}).press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText('语义VAD',{exact:true}).click()
  await expect(page.locator('.ant-select-selection-item[title="语义VAD"]')).toBeVisible()
  await expect(page.getByRole('switch',{name:'Smart Turn'})).toHaveCount(0)
  await page.getByRole('combobox',{name:'轮次检测'}).press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText('VAD',{exact:true}).click()
  await expect(page.locator('.ant-select-selection-item[title="VAD"]')).toBeVisible()
  await page.getByRole('link',{name:'模型配置'}).click()
  await page.getByRole('button',{name:'查看响应判定参数'}).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('dialog').getByText(/Judge 由推理服务指定|当前服务没有可调参数/)).toHaveCount(0)
  await expect(page.getByRole('dialog').getByRole('switch')).toHaveCount(0)
  await page.getByRole('button',{name:'关闭参数'}).click()
  await page.getByRole('button',{name:'设置语言模型参数'}).click()
  await page.getByRole('switch',{name:'自定义温度'}).click()
  await page.getByRole('spinbutton',{name:'温度',exact:true}).fill('0')
  await page.getByRole('switch',{name:'自定义最大输出 Token'}).click()
  await page.getByRole('spinbutton',{name:'最大输出 Token',exact:true}).fill('512')
  await page.getByRole('button',{name:/确\s*定/}).click()
  await page.getByRole('button',{name:'配置语音合成'}).click()
  const switchOn=async(name:string)=>{const field=page.getByRole('switch',{name});if(await field.getAttribute('aria-checked')==='false')await field.click({timeout:5000})}
  await switchOn('自定义发音人')
  await switchOn('自定义合成提示词')
  await page.getByRole('combobox',{name:'发音人',exact:true}).press('ArrowDown',{timeout:5000})
  await expect(page.getByRole('combobox',{name:'发音人',exact:true})).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'Vivian',exact:true}).click({timeout:5000})
  await page.getByRole('textbox',{name:'合成提示词',exact:true}).fill('自然朗读',{timeout:5000})
  await page.getByRole('button',{name:/确\s*定/}).click()
  await page.getByRole('button',{name:'保存配置',exact:true}).click()
  await page.getByRole('button',{name:'确认保存'}).click()
  await expect(page.getByText(/v2$/)).toBeVisible()
  await page.getByText('在线调试').click()
  await page.getByRole('tab',{name:'会话参数'}).click()
  await expect(page.getByLabel('系统提示词')).toHaveValue('应用默认提示词')
  await expect(page.getByLabel('系统提示词')).toHaveAttribute('readonly','')
  await expect(page.getByRole('button',{name:'调整',exact:true})).toBeDisabled()
  await startPlaygroundText(page)
  await page.getByLabel('输入消息').fill('测试已保存的提示词')
  await page.getByLabel('输入消息').press('Enter')
  await expect.poll(()=>initialized).toBe(true)
  await expect(page.getByLabel('输入消息')).toBeVisible()
  await page.getByRole('button',{name:'结束通话'}).click()
})


test('Playground 展示真实响应性能并保留未上报字段',async({page})=>{
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      const send=(e:object)=>ws.send(JSON.stringify(e))
      if(event.type==='session.update') send(playgroundOpened(event))
      if(event.type==='response.create'){
        send({type:'response.output_text.delta',response_id:'r',delta:'有阶段观测的回复'})
        send({type:'response.done',response:{id:'r',status:'completed'}})
        send({type:'console.performance.response',playback_response_id:'r',trace:{id:'trace-1',input_ref:'opaque',origin:'text',
          started_at:'2026-12-14T00:00:00Z',ended_at:'2026-12-14T00:00:01Z',status:'completed',
          ttft_ms:120,ttfa_ms:null,endpoint_to_audio_ms:null,input_tokens:10,output_tokens:5,
          token_source:'native_stage',stages:{'2':{omni_observed_submit_ms:5,omni_observed_first_ms:100,omni_observed_finish_ms:250,omni_llm_output_tokens:5}}}})
      }
    })
  })
  await page.goto('/playground')
  await startPlaygroundText(page)
  await page.getByLabel('输入消息').fill('查询性能')
  await page.getByLabel('输入消息').press('Enter')
  await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
  const details=page.getByRole('dialog')
  await expect(details.getByText('模型 Stage · 兼容响应汇总',{exact:true})).toBeVisible()
  await expect(details.locator('[data-stage=LLM]')).toContainText('245')
  await expect(details.locator('[data-stage=E2E-TTFT]')).not.toContainText('— —')
  await expect(details.locator('[data-stage=E2E-TTFA] code').last()).toHaveText('—')
  await expect(details).not.toContainText('浏览器首播')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button',{name:'结束通话'}).click()
})

test('Playground 按协议标识关联气泡与性能，保留无关联、取消及无观测状态',async({page})=>{
  const sessionId='rt_playground_fixture'
  const ref=(id:string)=>createHash('sha256').update(sessionId+'\0input\0'+id).digest('hex')
  const first={omni_observed_submit_ms:10,omni_observed_first_ms:70,omni_observed_finish_ms:260,omni_llm_output_tokens:5}
  const missing={omni_observed_submit_ms:8}
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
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
      if(e.type==='session.update')send(playgroundOpened(e))
      if(e.type==='conversation.item.create')input=e.item.id
      if(e.type==='response.create'){
        const i=++turn,id='r-'+i
        send({type:'response.created',response:{id,metadata:{duplex_event:{input_item_id:input}}}})
        if(i!==2){
          send({type:'response.output_text.delta',response_id:id,delta:'回复'+i+' · '})
          send({type:'response.output_text.delta',response_id:id,delta:'流式续写'})
        }
        send({type:'response.done',response:{id,status:i===2?'cancelled':'completed'}})
        // Reverse the observation arrival order: unrelated and second response arrive before first.
        if(i===2){
          send({type:'console.mcp.completed',response_id:'r-1',input_item_id:'item_1',call_id:'late-tool',
            name:'lookup_first',request_id:'first-request',status:'completed',elapsed_ms:180})
          performance(3,ref('unseen-input'));performance(2,ref(input));performance(1,ref('item_1'))
        }
      }
    })
  })
  await page.goto('/playground')
  await startPlaygroundText(page)
  const input=page.getByLabel('输入消息')
  await input.fill('第一问')
  await input.press('Enter')
  const a=page.getByRole('article',{name:'第 1 轮',exact:true})
  await expect(a.locator('[data-speaker=user]')).toContainText('第一问')
  await expect(a.locator('[data-speaker=assistant]')).toContainText('回复1 · 流式续写')
  await expect(a.locator('[data-speaker=assistant]')).toHaveCount(1)
  const open=a.getByRole('button',{name:'第 1 轮性能指标'})
  await open.click()
  let drawer=page.getByRole('dialog')
  await expect(drawer).toContainText('首包延迟 · 网关独立零点')
  await expect(drawer.getByText('模型 Stage')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(open).toBeFocused()
  await input.fill('第二问')
  await input.press('Enter')
  const second=page.getByRole('article',{name:'第 2 轮',exact:true})
  await expect(a.locator('[data-speaker=assistant]').getByText('lookup_first',{exact:true})).toBeVisible()
  await expect(second.locator('.pgToolCall')).toHaveCount(0)
  await expect(second.getByRole('button',{name:'第 2 轮性能指标'})).toHaveCount(0)
  await open.click()
  drawer=page.getByRole('dialog')
  await expect(drawer).toContainText('原生请求独立零点')
  await expect(drawer.locator('[data-stage=LLM]')).toContainText('250')
  await expect(drawer).not.toContainText('666')
  await expect(drawer.getByRole('button',{name:'完整过程',exact:true})).toHaveAttribute('aria-pressed','true')
  await expect(drawer.getByRole('button',{name:'只看首包',exact:true})).toBeVisible()
  const ticks=(await drawer.locator('.turnTimingTicks text').allTextContents()).map(label=>{
    const match=/^([\d,.]+) (ms|s)$/.exec(label)
    return match?Number(match[1].replaceAll(',',''))*(match[2]==='s'?1_000:1):NaN
  })
  expect(ticks.length).toBeGreaterThan(1)
  expect(ticks.length).toBeLessThanOrEqual(7)
  expect(ticks[0]).toBe(0)
  expect(ticks.at(-1)).toBeGreaterThanOrEqual(260) // Complete native tail is still visible.
  expect(ticks.every((value,i)=>Number.isFinite(value)&&(!i||ticks[i-1]<value))).toBe(true)
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await expect.poll(()=>drawer.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  await page.keyboard.press('Escape')
  await expect(open).toBeFocused()
  await expect(page.getByRole('button',{name:'性能',exact:true})).toHaveCount(0)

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
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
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
      if(event.type==='session.update')send(playgroundOpened(event))
      if(event.type==='input_audio_buffer.append'&&!sent){
        sent=true
        send({type:'conversation.item.input_audio_transcription.completed',item_id:'voice-one',transcript:'第一轮语音'})
        send({type:'response.created',response:{id:'r1'}})
        send({type:'response.output_audio_transcript.delta',response_id:'r1',delta:'已精确关联',
          metadata:{vllm_omni:{omniduplex_input_item_id:'voice-one'}}})
        send({type:'response.done',response:{id:'r1',status:'completed'}})
        send({type:'conversation.item.input_audio_transcription.completed',item_id:'voice-two',transcript:'准备打断的第二轮'})
        send({type:'response.created',response:{id:'r2'}})
        send({type:'response.output_audio.delta',response_id:'r2',delta:Buffer.alloc(48000).toString('base64'),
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
  await expect(drawer.locator('[data-stage=E2E-TTFT] code').last()).toHaveText('—')
  publish()
  await expect(drawer.locator('[data-stage=LLM]')).toContainText('690')
  await expect(drawer).not.toContainText('浏览器首播')
  expect(observed).toBe(true)
  await page.keyboard.press('Escape')
  const interrupt=page.getByRole('button',{name:'打断回复',exact:true})
  await expect(interrupt).toBeEnabled()
  await interrupt.click()
  await expect.poll(()=>sends).toEqual([{type:'output_audio_buffer.clear',response_id:'r2'}])
  await expect(second.getByRole('button',{name:'第 2 轮性能指标'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeEnabled()
})

for(const [width,theme] of [[1440,'light'],[1440,'dark'],[390,'light'],[320,'dark']] as const){
  test('气泡截断图标及打断行为保持独立 '+width+' '+theme,async({page})=>{
    await page.setViewportSize({width,height:920})
    await page.addInitScript(theme=>localStorage.setItem('od-theme',theme),theme)
    await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
    let emit:(event:object)=>void=()=>{}
    const commands:Record<string,unknown>[]=[]
    await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
      emit=event=>ws.send(JSON.stringify(event))
      ws.onMessage(raw=>{
        const event=JSON.parse(String(raw))
        if(event.type==='session.update')emit(playgroundOpened(event))
        if(['output_audio_buffer.clear','response.cancel','console.output.update'].includes(event.type))commands.push(event)
      })
    })
    await page.goto('/playground')
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
    const stop=page.getByRole('button',{name:'打断回复',exact:true})
    await expect(stop).toHaveCount(0)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    await expect(stop).toBeDisabled()
    await expect(stop).toHaveAttribute('title','打断回复')
    const path=stop.locator('svg path')
    await expect(path).toHaveAttribute('d','M15.5 4H7a4 4 0 0 0-4 4v5a4 4 0 0 0 4 4h1v4l4-4h3.5M20 4v13M7 9h8.5M7 13h5.5')
    await expect(stop.locator('svg')).toHaveAttribute('width','16')
    await expect(stop.locator('svg')).toHaveAttribute('aria-hidden','true')
    const disabledBox=await stop.boundingBox()
    expect(disabledBox?.width).toBeGreaterThanOrEqual(32)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    await page.getByRole('button',{name:'静音',exact:true}).click()
    const mic=page.getByRole('button',{name:'取消静音',exact:true})
    const speaker=page.getByRole('button',{name:'语音输出',exact:true})
    await expect(mic).toHaveAttribute('aria-pressed','true')
    await expect(speaker).toHaveAttribute('aria-pressed','true')
    emit({type:'response.created',response:{id:'r-cut'}})
    await expect(stop).toBeEnabled()
    await expect(path).toHaveAttribute('d','M15.5 4H7a4 4 0 0 0-4 4v5a4 4 0 0 0 4 4h1v4l4-4h3.5M20 4v13M7 9h8.5M7 13h5.5')
    expect(await stop.boundingBox()).toEqual(disabledBox)
    await stop.press('Enter')
    await expect.poll(()=>commands).toEqual([{type:'output_audio_buffer.clear',response_id:'r-cut'}])
    await expect(stop).toBeDisabled()
    await expect(mic).toHaveAttribute('aria-pressed','true')
    await expect(speaker).toHaveAttribute('aria-pressed','true')
    await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeEnabled()
  })
}

test('授权工具、临时参数实际进入连接，波形仅随输入讲话变化',async({page})=>{
  await page.addInitScript(()=>{
    navigator.mediaDevices.getUserMedia=async()=>{
      const source=new AudioContext()
      const tone=source.createOscillator()
      const volume=source.createGain()
      const output=source.createMediaStreamDestination()
      volume.gain.value=.2
      tone.connect(volume).connect(output)
      tone.start()
      await source.resume()
      return output.stream
    }
  })
  let session:Record<string,unknown>={}
  const persistentWrites:string[]=[]
  page.on('request',req=>{if(['PATCH','PUT'].includes(req.method())&&req.url().includes('/api/me/apps'))persistentWrites.push(req.url())})
  await localLlmCatalog(page,{features:['文本生成'],parameters:['temperature','max_tokens']})
  await page.route('**/api/me/apps/model-schema',route=>route.fulfill({json:{profiles:{
    'cascade':{parameters:['temperature','max_tokens']},tts:{parameters:['tts_speaker','tts_language','tts_instruct']},cascade_tts:{parameters:['tts_speaker','tts_language','tts_instruct']}},
    rules:{temperature:{min:0,max:2,step:.05},max_tokens:{min:1,max:4096,step:1},tts_speaker:{length:64}}}}))
  await page.route('**/api/me/apps/app_demo/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[
    {id:'1',name:'orders__lookup',server:'客服',available:true,selected:true},
    {id:'2',name:'do_not_show',server:'内部',available:true,selected:false},
    {id:'3',name:'orders__archive',server:'客服',available:false,selected:true}
  ]}}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  let emit:(value:Record<string,unknown>)=>void=()=>{}
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    emit=value=>ws.send(JSON.stringify(value))
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        session=event.session
        emit(playgroundOpened(event))
      }
    })
  })
  await page.goto('/playground')
  const wave=page.locator('.pgBrandWave')
  await expect(wave).toHaveCount(0)
  await page.getByRole('tab',{name:'会话工具'}).click()
  const toolsPanel=page.getByRole('tabpanel',{name:'会话工具'})
  const grants=toolsPanel.locator('details').filter({hasText:'已授权工具'}).first()
  await expect(grants.locator('summary')).toHaveText('已授权工具 2 项')
  await expect(grants).not.toHaveAttribute('open','')
  await expect(toolsPanel.getByText('orders__lookup')).toBeHidden()
  await grants.locator('summary').click()
  await expect(toolsPanel.getByText('orders__lookup')).toBeVisible()
  await expect(page.getByText('orders__archive')).toBeVisible()
  await expect(page.getByText('do_not_show')).toHaveCount(0)
  await expect(toolsPanel.getByText('暂不可用')).toBeVisible()
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByLabel('系统提示词').fill('仅调试临时提示')
  await page.getByRole('button',{name:'调整',exact:true}).click()
  const dialog=page.getByRole('dialog')
  await dialog.locator('summary').filter({hasText:'生成与上下文'}).click()
  await expect(dialog.getByRole('spinbutton',{name:'调试Temperature',exact:true})).toBeDisabled()
  await dialog.getByRole('switch',{name:'自定义调试Temperature'}).click()
  await dialog.getByRole('spinbutton',{name:'调试Temperature',exact:true}).fill('2.5')
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await expect(dialog.getByText('请检查Temperature的取值范围。')).toBeVisible()
  await dialog.getByRole('spinbutton',{name:'调试Temperature',exact:true}).fill('0.35')
  await dialog.getByRole('switch',{name:'自定义调试最大输出'}).click()
  await dialog.getByRole('spinbutton',{name:'调试最大输出',exact:true}).fill('480')
  await expect(dialog.getByLabel('系统提示词')).toHaveCount(0)
  await dialog.locator('summary').filter({hasText:'语音合成'}).click()
  await dialog.getByRole('switch',{name:'自定义发音人'}).click()
  await dialog.getByRole('combobox',{name:'发音人',exact:true}).press('ArrowDown',{timeout:5000})
  await expect(dialog.getByRole('combobox',{name:'发音人',exact:true})).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'Serena',exact:true}).click({timeout:5000})
  const speakerChoice=dialog.getByRole('combobox',{name:'发音人'})
  await expect(speakerChoice).toHaveAttribute('aria-expanded','false')
  await expect(speakerChoice).toBeFocused()
  await dialog.getByRole('switch',{name:'自定义合成提示词'}).click()
  const voicePrompt=dialog.getByRole('textbox',{name:'合成提示词',exact:true})
  await voicePrompt.click()
  await expect(voicePrompt).toBeFocused()
  await voicePrompt.fill('温柔朗读')
  await expect(voicePrompt).toHaveValue('温柔朗读')
  await dialog.getByRole('combobox',{name:'调试打断策略',exact:true}).press('ArrowDown',{timeout:5000})
  await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'立即打断',exact:true}).click({timeout:5000})
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByLabel('系统提示词')).toHaveValue('仅调试临时提示')
  await page.getByRole('button',{name:'开始通话'}).click()
  await expect(page.getByRole('button',{name:'结束通话'})).toBeVisible()
  expect(session).toMatchObject({temperature:0.35,max_output_tokens:480,overlap_policy:'barge_in_on_speech',instructions:'仅调试临时提示',extra_body:{tts_speaker:'Serena',tts_instruct:'温柔朗读'}})
  expect(persistentWrites).toEqual([])
  await expect(page.getByRole('button',{name:'调整',exact:true})).toBeDisabled()
  await expect(wave).toBeVisible()
  await expect(page.locator('.pgChatHead .pgBrandWave')).toHaveCount(1)
  await expect(page.locator('.pgHeading .pgBrandWave')).toHaveCount(0)
  const lines=wave.locator('[data-wave-line]')
  const height=async()=>Number((await lines.getAttribute('transform'))?.match(/scale\(1 ([.\d]+)\)/)?.[1])
  await expect.poll(height).toBeGreaterThan(.75)
  await expect(wave).toHaveAttribute('data-active','true')
  await page.getByRole('button',{name:'静音',exact:true}).click()
  await expect(page.getByRole('button',{name:'取消静音'})).toBeVisible()
  await expect.poll(height).toBe(.46)
  await expect(wave).toHaveAttribute('data-muted','true')
  await expect(wave).toHaveAttribute('data-active','false')
  emit({type:'response.output_audio.delta',response_id:'fake-response',delta:Buffer.alloc(960,32).toString('base64')})
  await expect.poll(height).toBe(.46)
  await page.getByRole('button',{name:'取消静音'}).click()
  await expect.poll(height).toBeGreaterThan(.75)
  await page.getByRole('button',{name:'结束通话'}).click()
  await expect(wave).toHaveCount(0)
})


for(const [remoteAsr,remoteTts] of [[false,false],[false,true],[true,false],[true,true]] as const){
  test(`全级联瀑布图按实际阶段命名：${remoteAsr?'API':'本地'} ASR + ${remoteTts?'API':'本地'} TTS`,async({page})=>{
    if(remoteAsr) await page.setViewportSize({width:390,height:844})
    // Hosted LLM is also stage 2; usage may not be reported on either route.
    const hosted=remoteAsr
    await page.route('**/api/me/apps',r=>r.fulfill({json:[{...app,
      provider_model_id:hosted?'hosted-model':null}]}))
    const observed=(start:number,first:number,end:number)=>({omni_observed_submit_ms:start,
      omni_observed_first_ms:first,omni_observed_finish_ms:end})
    const stages={
      '0':{...observed(5,30,40),...(remoteAsr?{omni_api_asr_completed:true}:{})},
      '1':observed(40,60,70),
      '2':hosted&&remoteTts?{omni_observed_submit_ms:70}:
        {...observed(70,78,110),...(!hosted&&!remoteTts?{omni_llm_output_tokens:7}:{})},
      ...(remoteTts?{'5':observed(80,120,198)}:{
        '3':{...observed(80,99,130),omni_codec_first_ms:100},
        '4':{...observed(85,140,160),omni_codec_recv_ms:110}}),
      '9':{omni_observed_submit_ms:175},
    }
    await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
    await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
      ws.onMessage(raw=>{
        const event=JSON.parse(String(raw))
        const send=(e:object)=>ws.send(JSON.stringify(e))
        if(event.type==='session.update')send(playgroundOpened(event))
        if(event.type==='response.create'){
          send({type:'response.output_text.delta',response_id:'r-labelled',delta:'阶段行验证'})
          send({type:'response.done',response:{id:'r-labelled',status:'completed'}})
          send({type:'console.performance.response',playback_response_id:'r-labelled',trace:{
            id:'trace-labelled',status:'completed',stages:{},trace_detail:{native_requests:[{request_ref:'trace-request',stages}]}}})
        }
      })
    })
    await page.goto('/playground')
    await startPlaygroundText(page)
    await page.getByLabel('输入消息').fill('阶段命名')
    await page.getByLabel('输入消息').press('Enter')
    await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
    const dialog=page.getByRole('dialog')
    const stage=(id:number)=>dialog.locator(`[data-stage-id="${id}"]`)
    const label=(id:number)=>stage(id).locator('span').first()
    await expect(label(0)).toHaveText(remoteAsr?'API ASR':'ASR')
    await expect(label(1)).toHaveText('响应判定（Judge）')
    await expect(label(1)).toHaveAttribute('title','Stage 1')
    await expect(stage(1).locator('code')).toHaveText(['20 ms','30 ms'])
    await expect(label(2)).toHaveText('LLM')
    await expect(label(2)).toHaveAttribute('title','Stage 2')
    await expect(stage(2).locator('code')).toHaveText(hosted&&remoteTts?['—','—']:['8 ms','40 ms'])
    if(remoteTts){
      await expect(label(5)).toHaveText('API 语音合成')
      await expect(label(5)).toHaveAttribute('title','Stage 5')
      await expect(stage(5).locator('code')).toHaveText(['40 ms','118 ms'])
      await expect(stage(3).or(stage(4))).toHaveCount(0)
    }else{
      await expect(label(3)).toHaveText('Talker')
      await expect(stage(3).locator('code')).toHaveText(['20 ms','50 ms'])
      await expect(label(4)).toHaveText('Code2Wav')
      await expect(stage(4).locator('code')).toHaveText(['30 ms','50 ms'])
      await expect(stage(5)).toHaveCount(0)
    }
    await expect(label(9)).toHaveText('Stage 9')
    await expect(stage(9).locator('code')).toHaveText(['—','—'])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  })
}

test('会话工具加载或失败不冒充零，展开不重新读取或修改授权',async({page})=>{
  let release:()=>void=()=>{}
  let requests=0, fail=true
  const first=new Promise<void>(resolve=>release=resolve)
  await page.route('**/api/me/apps/app_demo/mcp',async route=>{
    requests++
    if(requests===1)await first
    if(fail)return route.fulfill({status:503,json:{detail:'unavailable'}})
    return route.fulfill({json:{executor_enabled:true,version:1,tools:[]}})
  })
  await page.goto('/playground')
  await page.getByRole('tab',{name:'会话工具'}).click()
  const panel=page.getByRole('tabpanel',{name:'会话工具'})
  await expect(panel.getByText('正在加载已授权工具…')).toBeVisible()
  await expect(panel.getByText('0 项')).toHaveCount(0)
  release()
  await expect(panel.getByText('无法读取应用工具授权')).toBeVisible({timeout:15000})
  await expect(panel.getByText('0 项')).toHaveCount(0)
  fail=false
  await panel.getByRole('button',{name:'重试'}).click()
  const tools=panel.locator('details').filter({hasText:'已授权工具'})
  await expect(tools.locator('summary')).toHaveText('已授权工具 0 项')
  const n=requests
  await tools.locator('summary').click()
  await expect(panel.getByText('当前应用未授权云端工具。')).toBeVisible()
  await tools.locator('summary').click()
  expect(requests).toBe(n)
})
