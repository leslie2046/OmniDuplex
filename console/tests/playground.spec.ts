import { test, expect } from '@playwright/test'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const app={id:'app_demo',name:'语音测试',enabled:true,model:'cascade-local',version:1}

test.beforeEach(async({page})=>{
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:'user',name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app,{...app,id:'other',enabled:false}]}))
})

test('应用直达、音频收发、转写、挂断与重新签票',async({page})=>{
  let tickets=0,frames=0,acks=0
  await page.route('**/v1/realtime/tickets',route=>{
    expect(route.request().headers()['x-csrf-token']).toBe('test')
    expect(route.request().postDataJSON()).toEqual({app_id:app.id})
    tickets++
    return route.fulfill({status:204})
  })
  await page.routeWebSocket('**/v1/realtime?model=cascade-local',ws=>{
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
  await page.goto('/#apps/'+app.id)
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
  await page.routeWebSocket('**/v1/realtime?model=cascade-local',ws=>{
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
  await page.goto('/#playground')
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
  await page.goto('/#playground/other')
  await expect(page.getByText('开始通话')).toBeDisabled()
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:403,json:{}}))
  await page.goto('/#playground')
  await page.getByText('开始通话').click()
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
  await page.goto('/#playground')
  await page.getByText('开始通话').click()
  await expect(page).toHaveTitle('permission')
  await page.getByText('取消连接').click()
  await page.evaluate(()=>window.dispatchEvent(new Event('grant')))
  await expect(page).toHaveTitle('ended')
})

test('双主题和窄屏布局',async({page})=>{
  await page.goto('/#playground')
  await expect(page.getByText('开始通话')).toBeEnabled()
  for(const width of [1440,900,899,390]) {
    await page.setViewportSize({width,height:width===390?844:920})
    for(let i=0;i<2;i++) {
      await page.getByLabel('切换主题').click()
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    }
  }
})
