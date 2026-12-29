import {expect,test,type Page} from '@playwright/test'
import {playgroundOpened,selectPlaygroundText} from './playground-mode-fixture'
import {modelSchema} from './config-fixture'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const app={id:'mode',name:'输入输出验收',enabled:true,model:'cascade',version:1}
const pcm=Buffer.alloc(4800).toString('base64')
const longPcm=Buffer.alloc(48000*2).toString('base64')

test.beforeEach(async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:'test',name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults:{allow_override:true}}}))
  await page.route('**/api/me/apps/*/mcp',r=>r.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/api/me/apps/available-api*-models*',r=>r.fulfill({json:[]}))
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
  await page.addInitScript(()=>{
    const devices=navigator.mediaDevices
    const get=devices.getUserMedia.bind(devices)
    devices.getUserMedia=constraints=>{
      const node=document.documentElement
      node.dataset.playgroundMic=String(Number(node.dataset.playgroundMic??0)+1)
      return get(constraints)
    }
  })
})

function transport(autoReply=true) {
  const received:any[]=[]
  let emit=(_e:object)=>{}
  let end=(_code:number,_reason:string)=>{}
  let audio=true
  let synth=0
  let turns=0
  let currentInput=''
  return {
    install:(page:Page,autoStart=true)=>page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
      emit=e=>ws.send(JSON.stringify(e))
      end=(code,reason)=>ws.close({code,reason})
      ws.onMessage(raw=>{
        const e=JSON.parse(String(raw))
        received.push(e)
        if(e.type==='session.update'){
          emit({type:'session.created',session:{type:'realtime',output_modalities:['audio']}})
          audio=e.session.extra_body.console_playground_mode.audio
          if(autoStart)emit(playgroundOpened(e))
        }
        if(e.type==='conversation.item.create')currentInput=e.item.id
        if(autoReply&&e.type==='response.create'){
          const id='reply-'+(++turns)
          emit({type:'response.created',response:{id,metadata:{duplex_event:{input_item_id:currentInput}}}})
          emit({type:audio?'response.output_audio_transcript.delta':'response.output_text.delta',response_id:id,delta:'回答 '+turns})
          if(audio){synth++;emit({type:'response.output_audio.delta',response_id:id,delta:pcm})}
          emit({type:'response.done',response:{id,status:'completed'}})
        }
      })
    }),
    emit:(e:object)=>emit(e),
    close:(code:number,reason:string)=>end(code,reason),
    ackOpen:(options?:{audio?:boolean;hot?:boolean})=>{
      const open=received.find(e=>e.type==='session.update')
      audio=options?.audio??audio
      const ack=playgroundOpened(open,{},audio)
      if(options?.hot===false)ack.console_playground_output.can_update=false
      emit(ack)
    },
    ackUpdate:(id:string,value:boolean)=>{
      audio=value
      emit({type:'session.updated',console_playground_output:{request_id:id,audio:value,can_update:true}})
    },
    frames:(type:string)=>received.filter(e=>e.type===type),
    synth:()=>synth,
  }
}

for(const input of ['voice','text'])
  for(const audio of [true,false])
    test(`独立输入输出：${input} / ${audio}, 无隐式建连或麦克风`,async({page})=>{
      const upstream=transport()
      await upstream.install(page,false)
      await page.goto('/playground')
      if(input==='text')await selectPlaygroundText(page)
      const speaker=page.getByRole('button',{name:'语音输出'})
      if(!audio)await speaker.click()
      const text=page.getByRole('textbox',{name:'输入消息'})
      await text.fill('早先写的草稿')
      await text.press('Enter')
      expect(upstream.frames('session.update')).toHaveLength(0)
      const send=page.getByRole('button',{name:'发送文字'})
      await expect(send).toBeDisabled()
      await page.getByRole('button',{name:'开始通话',exact:true}).click()
      await expect.poll(()=>upstream.frames('session.update').length).toBe(1)
      const open=upstream.frames('session.update')[0]
      expect(open.session.type).toBe('realtime')
      expect(open.session.output_modalities).toEqual(audio?['audio']:['text'])
      if(input==='voice'||audio)expect(open.session.audio).toEqual({
        input:{format:{type:'audio/pcm',rate:16000}},output:{format:{type:'audio/pcm',rate:24000}},
      })
      expect(open.session).not.toHaveProperty('modalities')
      expect(open.session.turn_detection===null).toBe(input==='text')
      await expect(page.getByRole('combobox',{name:'输入模式'})).toBeDisabled()
      // session.created is not the authority for effective modalities.
      await expect(send).toBeDisabled()
      expect(upstream.frames('response.create')).toHaveLength(0)
      upstream.ackOpen()
      await expect(send).toBeEnabled()
      await expect(text).toHaveValue('早先写的草稿')
      expect(upstream.frames('response.create')).toHaveLength(0)
      await send.click()
      await expect(page.getByRole('log')).toContainText('回答 1')
      if(audio)await expect.poll(()=>upstream.frames('playback.ack').length).toBe(1)
      else expect(upstream.frames('playback.ack')).toHaveLength(0)
      expect(upstream.synth()).toBe(audio?1:0)
      if(input==='text'){
        await expect(page.locator('html')).not.toHaveAttribute('data-playground-mic')
        expect(upstream.frames('input_audio_buffer.append')).toHaveLength(0)
      }else {
        await expect(page.locator('html')).toHaveAttribute('data-playground-mic','1')
        await expect.poll(()=>upstream.frames('input_audio_buffer.append').length).toBeGreaterThan(0)
      }
      await page.getByRole('button',{name:'结束通话',exact:true}).click()
      await expect(page.getByRole('combobox',{name:'输入模式'})).toBeEnabled()
    })

for (const startsWithAudio of [true,false])
  test(`仅文本输入保留临时本地 TTS 音色和提示词（初始语音=${startsWithAudio}）`,async({page})=>{
    const upstream=transport()
    await upstream.install(page)
    await modelSchema(page)
    await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'cascade',
      defaults:{allow_override:true,tts_speaker:'Vivian',tts_instruct:'自然朗读'}}}))
    await page.goto('/playground')
    await selectPlaygroundText(page)
    await page.getByRole('tab',{name:'会话参数'}).click()
    await page.getByRole('button',{name:'调整',exact:true}).click()
    const dialog=page.getByRole('dialog',{name:'调整会话参数'})
    await dialog.locator('summary').filter({hasText:'语音合成'}).click()
    await dialog.getByRole('switch',{name:'自定义发音人'}).click()
    await dialog.getByRole('switch',{name:'自定义合成提示词'}).click()
    await dialog.getByRole('combobox',{name:'发音人',exact:true}).press('ArrowDown',{timeout:5000})
    await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'Serena',exact:true}).click({timeout:5000})
    await dialog.getByRole('textbox',{name:'合成提示词',exact:true}).fill('温柔朗读')
    await dialog.getByRole('button',{name:/^应\s*用$/}).click()
    await expect(dialog).toBeHidden()

    const speaker=page.getByRole('button',{name:'语音输出'})
    if(!startsWithAudio)await speaker.click()
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
    expect(upstream.frames('session.update')).toHaveLength(1)
    expect(upstream.frames('session.update')[0].session).toMatchObject({
      output_modalities:startsWithAudio?['audio']:['text'],
      turn_detection:null,
      extra_body:{tts_speaker:'Serena',tts_instruct:'温柔朗读'},
    })

    const send=async(value:string)=>{
      await page.getByRole('textbox',{name:'输入消息'}).fill(value)
      await page.getByRole('button',{name:'发送文字'}).click()
    }
    if(!startsWithAudio){
      await send('先用文字回复')
      await expect(page.getByRole('log')).toContainText('回答 1')
      expect(upstream.synth()).toBe(0)
      expect(upstream.frames('playback.ack')).toHaveLength(0)
      await speaker.click()
      await expect(speaker).toHaveAttribute('aria-pressed','false')
      await expect(speaker).toHaveAttribute('aria-busy','true')
      const change=upstream.frames('console.output.update')[0]
      expect(change).toEqual({type:'console.output.update',request_id:expect.any(String),audio:true})
      upstream.ackUpdate(change.request_id,true)
      await expect(speaker).toHaveAttribute('aria-pressed','true')
    }
    await send('用语音回复')
    await expect.poll(()=>upstream.frames('playback.ack').length).toBe(1)
    expect(upstream.synth()).toBe(1)
    expect(upstream.frames('session.update')).toHaveLength(1)
    expect(upstream.frames('input_audio_buffer.append')).toHaveLength(0)
    await expect(page.locator('html')).not.toHaveAttribute('data-playground-mic')
  })

test('API ASR 空转写只结束空占位，连接保留且下一条回复能播放',async({page})=>{
  const upstream=transport()
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{...app,asr_model_id:'managed-asr-fixture'}]}))
  await upstream.install(page)
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const log=page.getByRole('log')
  const existing=await log.textContent()
  upstream.emit({type:'response.created',response:{id:'empty-asr'}})
  upstream.emit({type:'response.done',response:{id:'empty-asr',status:'cancelled',
    status_details:{type:'cancelled',reason:'no_utterance'}}})
  await expect.poll(()=>log.textContent()).toBe(existing)
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  expect(upstream.frames('playback.ack')).toHaveLength(0)
  upstream.emit({type:'response.created',response:{id:'valid-asr'}})
  upstream.emit({type:'response.output_text.delta',response_id:'valid-asr',delta:'下一轮正常回复'})
  upstream.emit({type:'response.output_audio.delta',response_id:'valid-asr',delta:pcm})
  upstream.emit({type:'response.done',response:{id:'valid-asr',status:'completed'}})
  await expect(log).toContainText('下一轮正常回复')
  await expect(log.locator('.pgBubble')).toHaveCount(1)
  await expect(log).not.toContainText('实时服务处理失败')
  await expect.poll(()=>upstream.frames('playback.ack').map(e=>e.response_id)).toEqual(['valid-asr'])
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  expect(upstream.frames('session.update')).toHaveLength(1)
})

test('匹配确认才更新小喇叭，旧回复继续播而下一次不要求合成',async({page})=>{
  const upstream=transport()
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const speaker=page.getByRole('button',{name:'语音输出'})
  upstream.emit({type:'response.created',response:{id:'old'}})
  upstream.emit({type:'response.output_audio.delta',response_id:'old',delta:longPcm})
  await speaker.click()
  await expect(speaker).toHaveAttribute('aria-busy','true')
  const request=upstream.frames('console.output.update')[0]
  expect(request.audio).toBe(false)
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  upstream.emit({type:'session.updated',session:{type:'realtime',output_modalities:['text']},
    console_playground_output:{request_id:'pg-00000000-0000-0000-0000-000000000000',audio:false,can_update:true}})
  await speaker.evaluate(el=>(el as HTMLButtonElement).click())
  expect(upstream.frames('console.output.update')).toHaveLength(1)
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  upstream.ackUpdate(request.request_id,false)
  await expect(page.getByText('已切换至文本输出模式，从下一条新回复生效。')).toBeVisible()
  await expect(speaker).toHaveAttribute('aria-pressed','false')
  upstream.emit({type:'response.done',response:{id:'old',status:'completed'}})
  await expect.poll(()=>upstream.frames('playback.ack').map(e=>e.response_id)).toEqual(['old'])
  await page.getByRole('textbox',{name:'输入消息'}).fill('下一轮')
  await page.getByRole('button',{name:'发送文字'}).click()
  await expect(page.getByRole('log')).toContainText('回答 1')
  expect(upstream.synth()).toBe(0)
  expect(upstream.frames('output_audio_buffer.clear')).toHaveLength(0)
})

for(const [width,theme] of [[1280,'light'],[390,'dark']] as const)
  test(`两种输出成功提示在会话时间线上居中，未确认不显示 ${width} ${theme}`,async({page})=>{
    await page.setViewportSize({width,height:800})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    const upstream=transport()
    await upstream.install(page)
    await page.goto('/playground')
    await selectPlaygroundText(page)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
    const composer=page.getByRole('form',{name:'消息输入'})
    const log=page.getByRole('log',{name:'对话消息'})
    const speaker=page.getByRole('button',{name:'语音输出'})
    const say=async(text:string)=>{
      await page.getByRole('textbox',{name:'输入消息'}).fill(text)
      await page.getByRole('button',{name:'发送文字'}).click()
    }
    await say('旧对话')
    await expect(log).toContainText('回答 1')
    await speaker.click()
    const off='已切换至文本输出模式，从下一条新回复生效。'
    await expect(log.getByText(off,{exact:true})).toHaveCount(0)
    await expect(composer).toContainText('正在切换输出，等待服务端确认。')
    upstream.ackUpdate(upstream.frames('console.output.update')[0].request_id,false)
    const notice=log.getByText(off,{exact:true})
    await expect(notice).toBeVisible()
    await expect(notice).toHaveCSS('text-align','center')
    expect(await notice.evaluate(el=>parseFloat(getComputedStyle(el).fontSize)))
      .toBeLessThan(await log.getByText('回答 1',{exact:true}).evaluate(el=>parseFloat(getComputedStyle(el).fontSize)))
    await expect(composer.getByText(off,{exact:true})).toHaveCount(0)
    await say('新对话')
    await expect(log).toContainText('回答 2')
    await expect(log).toContainText(/回答 1.*已切换至文本输出模式.*回答 2/)
    await speaker.click()
    const on='已切换至语音＋文本输出，从下一条新回复生效。'
    await expect(log.getByText(on,{exact:true})).toHaveCount(0)
    upstream.ackUpdate(upstream.frames('console.output.update')[1].request_id,true)
    await expect(log.getByText(on,{exact:true})).toBeVisible()
    await expect(composer.getByText(on,{exact:true})).toHaveCount(0)
    await expect(log).toContainText(/回答 2.*已切换至语音＋文本输出/)
  })

const connectionMessages=[
  {cause:'空闲',event:{type:'session.closed',reason:'audio_idle_timeout'},text:'长时间没有发送语音或文字'},
  {cause:'权限',close:{code:1008,reason:'revoked'},text:'应用或账号的通话权限已变更'},
  {cause:'容量',event:{type:'error',error:{code:'capacity_exhausted',message:'do-not-copy /pii'}},text:'平台通话并发已满'},
  {cause:'未知',close:{code:1000,reason:'unsupported-private-reason'},text:'连接已断开，未收到明确原因'},
  {cause:'离线',close:{code:1000,reason:''},text:'浏览器已离线'},
] as const
for(const item of connectionMessages)
  test(`通话错误在会话里仅显示一次并说明可核验原因：${item.cause}`,async({page})=>{
    const upstream=transport()
    await upstream.install(page)
    if(item.cause==='离线')await page.addInitScript(()=>Object.defineProperty(navigator,'onLine',{get:()=>false}))
    await page.goto('/playground')
    await selectPlaygroundText(page)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
    const log=page.getByRole('log',{name:'对话消息'})
    if(item.cause==='权限'){
      await page.getByRole('textbox',{name:'输入消息'}).fill('断线前的消息')
      await page.getByRole('button',{name:'发送文字'}).click()
      await expect(log).toContainText('回答 1')
    }
    if('event' in item)upstream.emit(item.event)
    else upstream.close(item.close.code,item.close.reason)
    const error=log.getByRole('alert')
    await expect(error).toHaveCount(1)
    await expect(error).toContainText(item.text)
    await expect(error).toHaveAttribute('data-kind','error')
    expect(await error.evaluate(el=>{
      const sample=el.ownerDocument.createElement('span')
      sample.style.color='var(--od-danger)'
      el.append(sample)
      const matches=getComputedStyle(el).color===getComputedStyle(sample).color
      sample.remove()
      return matches
    })).toBe(true)
    await expect(error).not.toContainText(/unsupported-private-reason|do-not-copy|\/pii/)
    await expect(page.getByRole('form',{name:'消息输入'}).getByRole('alert')).toHaveCount(0)
    await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeEnabled()
    if(item.cause==='权限')await expect(log).toContainText('回答 1')
    if(item.cause==='未知')await expect(error).not.toContainText('超时')
  })

test('正常手动结束通话不显示红字错误',async({page})=>{
  const upstream=transport()
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const hang=page.getByRole('button',{name:'结束通话',exact:true})
  await expect(hang).toBeVisible()
  await hang.click()
  await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeEnabled()
  await expect(page.getByRole('log',{name:'对话消息'}).getByRole('alert')).toHaveCount(0)
})

test('拒绝可再试；超时未知必须重连，断线不显示未确认的设置',async({page})=>{
  const upstream=transport()
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const hang=page.getByRole('button',{name:'结束通话',exact:true})
  await expect(hang).toBeVisible()
  const speaker=page.getByRole('button',{name:'语音输出'})
  await speaker.click()
  const id=upstream.frames('console.output.update')[0].request_id
  upstream.emit({type:'console.output.error',request_id:id})
  await expect(page.getByText('切换失败，继续使用原输出模式。')).toBeVisible()
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  await speaker.click()
  await expect(page.getByText('未收到确认，输出设置可能未同步。请结束通话后重新连接。')).toBeVisible({timeout:6500})
  await expect(speaker).toBeDisabled()
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  await hang.click()
  await expect(page.getByText('连接已断开，保留上次确认的输出设置。')).toBeVisible()
  await expect(speaker).toBeEnabled()
})

test('旧服务或应用锁不启用热切换；按实际 ACK 而非请求模式显示',async({page})=>{
  const upstream=transport()
  await upstream.install(page,false)
  await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'cascade',
    defaults:{allow_override:false,output_audio:false}}}))
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect.poll(()=>upstream.frames('session.update').length).toBe(1)
  expect(upstream.frames('session.update')[0].session.extra_body).not.toHaveProperty('tts_speaker')
  expect(upstream.frames('session.update')[0].session.extra_body).not.toHaveProperty('tts_instruct')
  upstream.ackOpen({audio:false,hot:false})
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const speaker=page.getByRole('button',{name:'语音输出'})
  await expect(speaker).toHaveAttribute('aria-pressed','false')
  await expect(speaker).toBeDisabled()
  expect(upstream.frames('console.output.update')).toHaveLength(0)
})



test('未确认热切能力的旧 Head 可连但不发更新',async({page})=>{
  const upstream=transport()
  await upstream.install(page,false)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect.poll(()=>upstream.frames('session.update').length).toBe(1)
  upstream.ackOpen({hot:false})
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'语音输出'})).toBeDisabled()
  await expect(page.getByText('当前会话未开放语音输出切换。')).toBeVisible()
  expect(upstream.frames('console.output.update')).toHaveLength(0)
})

test('挂断等待中的更新，不把目标设置带进新连接',async({page})=>{
  const upstream=transport()
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const end=page.getByRole('button',{name:'结束通话',exact:true})
  await expect(end).toBeVisible()
  const speaker=page.getByRole('button',{name:'语音输出'})
  await speaker.click()
  await expect(speaker).toHaveAttribute('aria-busy','true')
  const oldId=upstream.frames('console.output.update')[0].request_id
  await end.click()
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(end).toBeVisible()
  upstream.emit({type:'session.updated',console_playground_output:{request_id:oldId,audio:false,can_update:true}})
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  expect(upstream.frames('session.update').every(e=>e.session.extra_body.console_playground_mode.audio)).toBe(true)
})


test('混合预演：仅文本＋语音使用缓冲，热关闭时旧的待播语音仍按原 ACK 结束',async({page})=>{
  await page.addInitScript(()=>{
    localStorage.setItem('omniduplex.playground.playback-preset','stable')
    const normal=window.setTimeout.bind(window)
    window.setTimeout=((callback:TimerHandler,delay?:number,...args:unknown[])=>{
      if(typeof delay==='number'&&delay>=560&&delay<=600){
        document.documentElement.dataset.heldPlaybackTimer='1'
        return normal(callback,5000,...args)
      }
      return normal(callback,delay,...args)
    }) as typeof window.setTimeout
  })
  const upstream=transport()
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const speaker=page.getByRole('button',{name:'语音输出'})
  upstream.emit({type:'response.created',response:{id:'held-old'}})
  upstream.emit({type:'response.output_audio.delta',response_id:'held-old',delta:pcm})
  await expect(page.locator('html')).toHaveAttribute('data-held-playback-timer','1')
  expect(upstream.frames('playback.ack')).toEqual([])
  await speaker.click()
  await expect.poll(()=>upstream.frames('console.output.update').length).toBe(1)
  upstream.ackUpdate(upstream.frames('console.output.update')[0].request_id,false)
  await expect(speaker).toHaveAttribute('aria-pressed','false')
  expect(upstream.frames('playback.ack')).toEqual([])
  upstream.emit({type:'response.done',response:{id:'held-old',status:'completed'}})
  await expect.poll(()=>upstream.frames('playback.ack').map(e=>e.response_id)).toEqual(['held-old'])
  await page.getByRole('textbox',{name:'输入消息'}).fill('下一条不要合成')
  await page.getByRole('button',{name:'发送文字'}).click()
  await expect(page.getByRole('log')).toContainText('回答 1')
  expect(upstream.synth()).toBe(0)
  expect(upstream.frames('input_audio_buffer.append')).toEqual([])
  await expect(page.locator('html')).not.toHaveAttribute('data-playground-mic')
})

for(const failure of [
  {code:'api_llm_turn_failed',notice:'这一轮语言模型请求失败'},
  {code:'native_tts_input_stream_closed',notice:'这一轮本地语音合成提前结束'},
])test(`模型失败只结束所属轮次，旧的延迟事件不影响同连接下一轮 · ${failure.code}`,async({page})=>{
  const frames:{type:string;item?:{id?:string};response_id?:string}[]=[]
  let emit=(_event:object)=>{}
  let connections=0
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    connections++
    emit=event=>ws.send(JSON.stringify(event))
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      frames.push(event)
      if(event.type==='session.update')emit(playgroundOpened(event))
    })
  })
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const end=page.getByRole('button',{name:'结束通话',exact:true})
  const send=page.getByRole('button',{name:'发送文字'})
  const text=page.getByRole('textbox',{name:'输入消息'})
  await expect(end).toBeVisible()
  const acked=()=>frames.filter(e=>e.type==='playback.ack').map(e=>e.response_id)
  const start=async(value:string,id:string,count:number)=>{
    await text.fill(value)
    await send.click()
    await expect.poll(()=>frames.filter(e=>e.type==='response.create').length).toBe(count)
    const inputId=frames.filter(e=>e.type==='conversation.item.create').at(-1)?.item?.id
    emit({type:'response.created',response:{id,metadata:{duplex_event:{input_item_id:inputId}}}})
  }
  const failed=(id:string,code:string)=>emit({type:'response.done',
    response:{id,status:'failed',status_details:{reason:code}}})
  const first=failure.code
  await start('第一轮','failed-turn',1)
  emit({type:'response.output_audio.delta',response_id:'failed-turn',delta:pcm})
  emit({type:'error',error:{code:first}})
  failed('failed-turn',first)
  await expect(page.getByRole('log')).toContainText(failure.notice)
  await expect(end).toBeVisible()
  expect(acked()).toEqual([])

  await start('第二轮','good-turn',2)
  failed('failed-turn',first)
  emit({type:'response.output_audio.delta',response_id:'failed-turn',delta:pcm})
  await expect(send).toBeDisabled()
  emit({type:'response.output_text.delta',response_id:'good-turn',delta:'有效的下一轮'})
  emit({type:'response.output_audio.delta',response_id:'good-turn',delta:pcm})
  emit({type:'response.done',response:{id:'good-turn',status:'completed'}})
  await expect.poll(acked).toEqual(['good-turn'])
  await expect(page.getByRole('log')).toContainText('有效的下一轮')
  expect(connections).toBe(1)

  emit({type:'error',error:{code:'unknown_fatal_fixture'}})
  await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeVisible()
})

test('文字播报共用输入框，独立提交、撤销和播放确认；普通发送及 Enter 不变',async({page})=>{
  const upstream=transport()
  await upstream.install(page,false)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  const speak=page.getByRole('button',{name:'文字播报',exact:true})
  const send=page.getByRole('button',{name:'发送文字'})
  const draft=page.getByRole('textbox',{name:'输入消息'})
  await draft.fill('欢迎来电')
  await expect(speak).toBeDisabled()
  expect(await speak.locator('svg').innerHTML()).not.toEqual(await send.locator('svg').innerHTML())
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect.poll(()=>upstream.frames('session.update').length).toBe(1)
  await expect(speak).toBeDisabled()
  upstream.emit(playgroundOpened(upstream.frames('session.update')[0],{omniduplex_speech:'buffered'},true))
  const submit=async(index:number)=>{
    await draft.fill('欢迎来电')
    await expect(speak).toBeEnabled()
    await speak.click()
    await expect(page.getByRole('dialog',{name:'文字播报'})).toHaveCount(0)
    await expect(draft).toHaveValue('')
    await expect.poll(()=>upstream.frames('speech_text_buffer.append').length).toBe(index+1)
    const append=upstream.frames('speech_text_buffer.append')[index]
    expect(append).toMatchObject({seq:0,text:'欢迎来电',busy:'reject'})
    // Typing a new draft while this request is still active does not permit duplicate submission.
    await draft.fill('普通消息')
    await expect(speak).toBeDisabled()
    const receipt={type:'speech_text_buffer.updated',request_id:append.request_id,next_seq:1,
      committed:false,state:'buffering'}
    upstream.emit(receipt)
    upstream.emit(receipt)
    await expect.poll(()=>upstream.frames('speech_text_buffer.commit').length).toBe(index+1)
    expect(upstream.frames('speech_text_buffer.commit')[index]).toMatchObject({request_id:append.request_id,seq:1})
    expect(upstream.frames('speech_text_buffer.append')).toHaveLength(index+1)
    return receipt
  }
  const first=await submit(0)
  const log=page.getByRole('log')
  await expect(log).toContainText('已接收')
  await log.getByRole('button',{name:'取消播报'}).click()
  await expect.poll(()=>upstream.frames('speech_text_buffer.clear')[0]?.request_id).toBe(first.request_id)
  upstream.emit({...first,state:'cleared',committed:true})
  await expect(log).toContainText('已取消')
  await expect(draft).toHaveValue('普通消息')
  const second=await submit(1)
  const id='speech-id',item_id='item-speech'
  upstream.emit({type:'response.created',response:{id,metadata:{source:'speech',request_id:second.request_id}}})
  upstream.emit({type:'response.output_audio.delta',response_id:id,item_id,delta:pcm})
  upstream.emit({type:'response.done',response:{id,status:'completed'}})
  await expect(log).toContainText('等待播放确认')
  await expect.poll(()=>upstream.frames('playback.ack')[0]?.committed_ms).toBe(100)
  upstream.emit({type:'playback.acknowledged',event:{item_id,committed_ms:100}})
  await expect(log).toContainText('已播完')
  await expect(draft).toHaveValue('普通消息')
  expect(upstream.frames('response.create')).toHaveLength(0)
  expect(upstream.frames('conversation.item.create')).toHaveLength(0)
  await send.click()
  await expect(log).toContainText('回答 1')
  await draft.fill('第二条普通消息')
  await expect(send).toBeEnabled()
  await draft.press('Enter')
  await expect(log).toContainText('回答 2')
  expect(upstream.frames('conversation.item.create').map(e=>e.item.content[0].text))
    .toEqual(['普通消息','第二条普通消息'])
  expect(upstream.frames('response.create')).toHaveLength(2)
  expect(upstream.frames('speech_text_buffer.append')).toHaveLength(2)
})

test('文字播报拒绝恢复未编辑草稿，不覆盖新草稿；纯文本和空输入禁用',async({page})=>{
  const upstream=transport()
  await upstream.install(page,false)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  const speak=page.getByRole('button',{name:'文字播报',exact:true})
  const draft=page.getByRole('textbox',{name:'输入消息'})
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect.poll(()=>upstream.frames('session.update').length).toBe(1)
  upstream.emit(playgroundOpened(upstream.frames('session.update')[0],{omniduplex_speech:'buffered'},true))
  await expect(speak).toBeDisabled()
  await draft.fill('   ')
  await expect(speak).toBeDisabled()
  await draft.fill('等待播报')
  await expect(speak).toBeEnabled()
  await speak.click()
  await expect(draft).toHaveValue('')
  await expect.poll(()=>upstream.frames('speech_text_buffer.append').length).toBe(1)
  const first=upstream.frames('speech_text_buffer.append')[0]
  upstream.emit({type:'error',error:{code:'speech_busy',request_id:first.request_id}})
  await expect(page.getByRole('log')).toContainText('当前正在对话，请稍后播报。')
  await expect(draft).toHaveValue('等待播报')
  await expect(speak).toBeEnabled()
  await speak.click()
  await expect.poll(()=>upstream.frames('speech_text_buffer.append').length).toBe(2)
  const second=upstream.frames('speech_text_buffer.append')[1]
  expect(second.request_id).not.toBe(first.request_id)
  await draft.fill('另外一条草稿')
  upstream.emit({type:'error',error:{code:'speech_invalid',request_id:second.request_id}})
  await expect(page.getByRole('log')).toContainText('播报失败，请检查文字内容与会话能力。')
  await expect(draft).toHaveValue('另外一条草稿')
  await expect(speak).toBeEnabled()
  await page.getByRole('button',{name:'语音输出'}).click()
  await expect.poll(()=>upstream.frames('console.output.update').length).toBe(1)
  await expect(speak).toBeDisabled()
  upstream.ackUpdate(upstream.frames('console.output.update')[0].request_id,false)
  await expect(speak).toBeDisabled()
  await expect(draft).toHaveValue('另外一条草稿')
  expect(upstream.frames('speech_text_buffer.commit')).toHaveLength(0)
  expect(upstream.frames('response.create')).toHaveLength(0)
})

test('未协商文字播报能力时保持输入草稿且不能发送播报',async({page})=>{
  const upstream=transport()
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const draft=page.getByRole('textbox',{name:'输入消息'})
  await draft.fill('普通消息')
  await expect(page.getByRole('button',{name:'文字播报',exact:true})).toBeDisabled()
  await expect(page.getByRole('button',{name:'发送文字'})).toBeEnabled()
  await expect(draft).toHaveValue('普通消息')
  expect(upstream.frames('speech_text_buffer.append')).toHaveLength(0)
})

for(const mode of ['voice','text']){
  test(mode+' 生成、判断及排队时可连续发送，旧判定不影响新草稿',async({page})=>{
    const upstream=transport(false)
    await upstream.install(page)
    await page.goto('/playground')
    if(mode==='text')await selectPlaygroundText(page)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    const input=page.getByRole('textbox',{name:'输入消息'})
    const send=page.getByRole('button',{name:'发送文字'})
    await input.fill('第一问')
    await send.click()
    await expect.poll(()=>upstream.frames('response.create').length).toBe(1)
    upstream.emit({type:'response.created',response:{id:'old'}})
    upstream.emit({type:'response.output_audio.delta',response_id:'old',sample_rate_hz:24000,delta:longPcm})
    const done={type:'response.done',response:{id:'old',status:'completed'}}
    if(mode==='text')upstream.emit(done)
    await input.fill('请说完后介绍交通。😊')
    await send.click()
    await expect.poll(()=>upstream.frames('response.create').length).toBe(2)
    const item=upstream.frames('conversation.item.create')[1].item
    expect(item.content[0].text).toBe('请说完后介绍交通。😊')
    const decision=(reason:string,id=item.id)=>upstream.emit({type:'overlap.decision',reason,metadata:{input_item_id:id,response_id:'old'}})
    decision('text_judging')
    await expect(page.getByText('正在判断是否打断，可继续发送。')).toBeVisible()
    await input.fill('再说说地铁')
    await input.press('Enter')
    await expect.poll(()=>upstream.frames('response.create').length).toBe(3)
    const third=upstream.frames('conversation.item.create')[2].item
    decision('text_queued',third.id)
    if(mode==='voice')upstream.emit(done)
    decision('text_cancelled',item.id)
    await input.fill('还有公交')
    await expect(page.getByText('已收到，播完后一起回复。可继续发送。')).toBeVisible()
    await expect(send).toBeEnabled()
    await send.click()
    await expect.poll(()=>upstream.frames('response.create').length).toBe(4)
    const fourth=upstream.frames('conversation.item.create')[3].item
    expect(new Set([item.id,third.id,fourth.id]).size).toBe(3)
    expect([third.content[0].text,fourth.content[0].text]).toEqual(['再说说地铁','还有公交'])
    const log=page.getByRole('log',{name:'对话消息'})
    for(const message of [item,third,fourth]){
      await expect(log.getByText(message.content[0].text,{exact:true})).toHaveCount(1)
    }
    await input.fill('保留的草稿')
    decision('text_released',fourth.id)
    upstream.emit({type:'response.created',response:{id:'answer'}})
    await expect(send).toBeEnabled()
    await expect(input).toHaveValue('保留的草稿')
    expect(upstream.frames('conversation.item.create')).toHaveLength(4)
    expect(upstream.frames('response.create')).toHaveLength(4)
  })
}

test('无需回答或旧服务拒绝时释放输入，不重发，不断开',async({page})=>{
  const upstream=transport(false)
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const input=page.getByRole('textbox',{name:'输入消息'})
  const send=page.getByRole('button',{name:'发送文字'})
  let count=0
  for(const reason of ['text_listen','text_cancelled','response_already_active']){
    await input.fill('测试')
    await send.click()
    count++
    await expect.poll(()=>upstream.frames('response.create').length).toBe(count)
    const id=upstream.frames('conversation.item.create').at(-1).item.id
    upstream.emit(reason==='response_already_active'?{type:'error',error:{code:reason}}:
      {type:'overlap.decision',reason,metadata:{input_item_id:id}})
    await input.fill('还可继续')
    await expect(send).toBeEnabled()
  }
  expect(upstream.frames('response.create')).toHaveLength(3)
})

test('空闲最终 RJ NO 标记已忽略，不声称有旧播放，不阻塞下一问',async({page})=>{
  const upstream=transport(false)
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const input=page.getByRole('textbox',{name:'输入消息'})
  await input.fill('嗯嗯')
  await input.press('Enter')
  await expect.poll(()=>upstream.frames('response.create').length).toBe(1)
  const id=upstream.frames('conversation.item.create')[0].item.id
  upstream.emit({type:'overlap.decision',reason:'text_judging',metadata:{input_item_id:id}})
  await expect(page.getByText('正在判断是否回复，可继续发送。')).toBeVisible()
  upstream.emit({type:'overlap.decision',reason:'text_listen',metadata:{input_item_id:id}})
  await expect(page.getByText('已忽略',{exact:true})).toBeVisible()
  await expect(page.getByText('本次无需回复，可继续发送。')).toBeVisible()
  await input.fill('下一问')
  await input.press('Enter')
  await expect.poll(()=>upstream.frames('response.create').length).toBe(2)
})

for(const [label,policy] of [['立即打断','barge_in_on_speech'],['播放期间聆听','listen_only'],['语义打断','semantic_interrupt']]){
  test('仅文本输入连接前临时调整策略 · '+label,async({page})=>{
    const upstream=transport()
    await modelSchema(page)
    await upstream.install(page)
    await page.goto('/playground')
    await selectPlaygroundText(page)
    await page.getByRole('tab',{name:'会话参数'}).click()
    const adjust=page.getByRole('button',{name:'调整',exact:true})
    await adjust.click()
    const dialog=page.getByRole('dialog')
    await dialog.getByRole('combobox',{name:'调试打断策略'}).press('ArrowDown')
    await page.getByRole('option',{name:label,exact:true}).click()
    await dialog.getByRole('button',{name:/^应\s*用$/}).click()
    await expect(page.getByRole('tabpanel',{name:'会话参数'})).toContainText(label)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    await expect.poll(()=>upstream.frames('session.update').length).toBe(1)
    const session=upstream.frames('session.update')[0].session
    expect(session).toMatchObject({turn_detection:null,overlap_policy:policy,playback_commit_policy:'ack_only'})
    expect(session.extra_body).not.toHaveProperty('omniduplex_semantic_interrupt')
    await expect(adjust).toBeDisabled()
  })
}

for(const mode of ['voice','text']){
  test(mode+' 语义忽略只标记对应文字，继续发送不丢标记',async({page})=>{
    const upstream=transport(false)
    await upstream.install(page)
    await page.goto('/playground')
    if(mode==='text')await selectPlaygroundText(page)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    const input=page.getByRole('textbox',{name:'输入消息'})
    const send=page.getByRole('button',{name:'发送文字'})
    const ignored=page.getByText('已忽略',{exact:true})
    const submit=async(text:string,index:number)=>{
      await input.fill(text)
      await expect(send).toBeEnabled()
      if(index%2)await input.press('Enter')
      else await send.click()
      await expect.poll(()=>upstream.frames('response.create').length).toBe(index)
      return upstream.frames('conversation.item.create')[index-1].item.id
    }
    await submit('介绍一下景点',1)
    upstream.emit({type:'response.created',response:{id:'old'}})
    upstream.emit({type:'response.output_audio.delta',response_id:'old',sample_rate_hz:24000,delta:longPcm})
    const one=await submit('嗯嗯',2)
    const two=await submit('好的',3)
    upstream.emit({type:'overlap.decision',reason:'text_listen',metadata:{input_item_id:one}})
    await expect(page.getByRole('article',{name:'第 2 轮'}).getByText('已忽略')).toBeVisible()
    upstream.emit({type:'overlap.decision',reason:'text_queued',metadata:{input_item_id:two}})
    await expect(ignored).toHaveCount(1)
    const three=await submit('你继续',4)
    upstream.emit({type:'overlap.decision',reason:'text_listen',metadata:{
      input_item_id:three,ignored_input_item_ids:[two,three]}})
    await expect(ignored).toHaveCount(3)
    const interrupt=await submit('换个话题',5)
    upstream.emit({type:'overlap.decision',reason:'text_interrupt',metadata:{input_item_id:interrupt}})
    await submit('换个话题',6)
    await expect(ignored).toHaveCount(3)
    await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  })
}

test('公开思考摘要独立显示、默认折叠、手动选择优先、异常终止和无公开内容',async({page})=>{
  await modelSchema(page)
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{...app,provider_model_id:'pm-thinking'}]}))
  await page.route('**/api/me/apps/available-api-models',r=>r.fulfill({json:[{
    id:'pm-thinking',binding_id:'pm-thinking',binding_ids:['pm-thinking'],model_id:'deepseek-demo',provider_name:'DeepSeek',label:'DeepSeek Demo',
    profile:{features:[],parameters:[],model_properties:{app_thinking:{mode:'toggle',adapter:'deepseek'}},
      llm_thinking_parameters:[{name:'enable_thinking',type:'boolean',label:{zh_Hans:'深度思考'},default:true}]}
  }]}))
  const upstream=transport(false)
  await upstream.install(page)
  await page.goto('/playground')
  await selectPlaygroundText(page)
  await page.getByRole('button',{name:'语音输出'}).click()
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话'})).toBeVisible()
  const send=async(text:string,id:string)=>{
    const input=page.getByRole('textbox',{name:'输入消息'})
    await input.fill(text)
    const count=upstream.frames('conversation.item.create').length
    await input.press('Enter')
    await expect.poll(()=>upstream.frames('conversation.item.create').length).toBe(count+1)
    const inputId=upstream.frames('conversation.item.create').at(-1).item.id
    upstream.emit({type:'response.created',response:{id,metadata:{duplex_event:{input_item_id:inputId}}}})
  }
  const delta=(id:string,segment:string,text:string)=>upstream.emit({type:'response.reasoning_summary_text.delta',response_id:id,segment_id:segment,delta:text})
  const done=(id:string,segment:string,status:string,duration_ms?:number)=>upstream.emit({type:'response.reasoning_summary_text.done',response_id:id,segment_id:segment,status,duration_ms})
  const log=page.getByRole('log')
  delta('unknown','33333333333333333333333333333333','未关联内容')
  await send('第一轮','r1')
  delta('r1','11111111111111111111111111111111','公开摘要')
  const running=log.getByRole('button',{name:'正在思考',exact:true})
  await expect(running).toHaveAttribute('aria-expanded','true')
  await expect(log.getByText('公开摘要',{exact:true})).toBeVisible()
  done('r1','11111111111111111111111111111111','completed',1200)
  upstream.emit({type:'response.output_text.delta',response_id:'r1',delta:'最终回答'})
  upstream.emit({type:'response.done',response:{id:'r1',status:'completed'}})
  const completed=log.getByRole('button',{name:'已思考（用时 1.2 秒）',exact:true})
  await expect(completed).toHaveAttribute('aria-expanded','false')
  await expect(log.locator('.pgBubble').filter({hasText:'最终回答'})).toHaveCount(1)
  await expect(log.locator('.pgBubble').filter({hasText:'公开摘要'})).toHaveCount(0)
  delta('r1','11111111111111111111111111111111','过期分片')
  await completed.click()
  await expect(log.getByText('公开摘要',{exact:true})).toBeVisible()
  await expect(log.getByText('未关联内容')).toHaveCount(0)
  await send('第二轮','r2')
  delta('r2','22222222222222222222222222222222','第二轮摘要')
  await log.getByRole('button',{name:'正在思考',exact:true}).click()
  await log.getByRole('button',{name:'正在思考',exact:true}).click()
  done('r2','22222222222222222222222222222222','cancelled')
  upstream.emit({type:'response.done',response:{id:'r2',status:'cancelled'}})
  await expect(log.getByRole('button',{name:'思考已中断',exact:true})).toHaveAttribute('aria-expanded','true')
  delta('r2','22222222222222222222222222222222','取消后分片')
  await send('第三轮','r3')
  upstream.emit({type:'response.output_text.delta',response_id:'r3',delta:'第三轮正常回答'})
  upstream.emit({type:'response.done',response:{id:'r3',status:'completed'}})
  await expect(log.getByText(/本轮未收到可展示的思考内容/)).toBeVisible()
  await expect(log.getByText('最终回答',{exact:true})).toHaveCount(1)
  await expect(log.getByText(/过期分片|取消后分片/)).toHaveCount(0)
  await page.getByRole('button',{name:'查看 Realtime 事件'}).click()
  await expect(page.getByRole('region',{name:'Realtime 事件记录'})).not.toContainText(/公开摘要|第二轮摘要|未关联内容|过期分片|取消后分片/)
  await expect(page.getByRole('region',{name:'Realtime 事件记录'})).toContainText('reasoning_summary')
})
