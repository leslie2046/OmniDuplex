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
