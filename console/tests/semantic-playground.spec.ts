import {playgroundOpened} from './playground-mode-fixture'
import {expect,test,type Page} from '@playwright/test'
import {modelSchema} from './config-fixture'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const app={id:'semantic',name:'语义打断验收',enabled:true,model:'cascade',version:1}
const longPcm=Buffer.alloc(3*48_000).toString('base64')
const shortPcm=Buffer.alloc(4_800).toString('base64')

async function useApiAsr(page:Page){
  await page.route('**/api/me/apps',route=>route.fulfill({json:[{...app,asr_model_id:'mock-managed-asr'}]}))
}

test.beforeEach(async({page})=>{
  await page.route('**/api/me/apps/*/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:app.model,
    defaults:{allow_override:true,overlap_policy:'listen_only',vad_mode:'server_vad'}}}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await modelSchema(page)
})

async function chooseSemantic(page:Page) {
  await page.goto('/playground')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  const dialog=page.getByRole('dialog')
  const slider=dialog.getByRole('slider',{name:'降低音量至'})
  await expect(slider).toHaveCount(0)
  await dialog.getByRole('combobox',{name:'调试打断策略'}).press('ArrowDown')
  await expect(page.getByRole('option',{name:'立即打断'})).toBeVisible()
  await expect(page.getByRole('option',{name:'播放期间聆听'})).toBeVisible()
  await page.getByRole('option',{name:'语义打断'}).click()
  await expect(slider).toHaveCount(0)
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await page.getByRole('tab',{name:'客户端设置'}).click()
  const gain=page.getByRole('slider',{name:'降低音量至'})
  await expect(gain).toHaveAttribute('aria-valuenow','30')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
}

for(const remote of [false,true])test(`开口先降音，No 恢复同一播放；确认清除时不误给旧回复 ACK：${remote?'API ASR':'本地 ASR'}`,async({page})=>{
  if(remote)await useApiAsr(page)
  await page.addInitScript(()=>{
    const set=AudioParam.prototype.setTargetAtTime
    const stop=AudioBufferSourceNode.prototype.stop
    const state={changes:[] as number[],stops:0}
    Object.assign(window,{semanticAudio:state})
    AudioParam.prototype.setTargetAtTime=function(value,at,time){
      state.changes.push(value)
      return set.call(this,value,at,time)
    }
    AudioBufferSourceNode.prototype.stop=function(when=0){state.stops++;return stop.call(this,when)}
  })
  type Observe={changes:number[];stops:number}
  const state=()=>page.evaluate(()=> (window as unknown as {semanticAudio:Observe}).semanticAudio)
  let emit=(_event:object)=>{}
  const outbound:{type:string;response_id?:string}[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    emit=event=>ws.send(JSON.stringify(event))
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      outbound.push(event)
      if(event.type==='session.update'){
        expect(event.session).toMatchObject({overlap_policy:'listen_only',
          extra_body:{omniduplex_semantic_interrupt:true},
          turn_detection:{type:'server_vad',interrupt_response:false,create_response:true}})
        expect(event.session.extra_body).not.toHaveProperty('duck_volume')
        emit({type:'session.created'})
        emit(playgroundOpened(event,{omniduplex_semantic_interrupt:true}))
      }
    })
  })
  await chooseSemantic(page)
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  emit({type:'response.created',response:{id:'old-no'}})
  emit({type:'response.output_audio.delta',response_id:'old-no',delta:longPcm})
  emit({type:'input_audio_buffer.speech_started',item_id:'speech-no'})
  emit({type:'input_audio_buffer.speech_stopped',item_id:'speech-no'})
  await expect.poll(async()=> (await state()).changes).toContain(.3)
  emit({type:'overlap.decision',reason:'semantic_interrupt_restore',metadata:{input_item_id:'different',response_id:'old-no'}})
  expect((await state()).changes).not.toContain(1)
  emit({type:'overlap.decision',reason:'semantic_interrupt_restore',metadata:{input_item_id:'speech-no',response_id:'old-no'}})
  await expect.poll(async()=> (await state()).changes).toContain(1)
  expect((await state()).stops).toBe(0)
  emit({type:'response.done',response:{id:'old-no',status:'completed'}})
  await expect.poll(()=>outbound.filter(e=>e.type==='playback.ack').map(e=>e.response_id)).toEqual(['old-no'])

  emit({type:'response.created',response:{id:'old-yes'}})
  emit({type:'response.output_audio.delta',response_id:'old-yes',delta:longPcm})
  emit({type:'input_audio_buffer.speech_started',item_id:'speech-yes'})
  emit({type:'input_audio_buffer.speech_stopped',item_id:'speech-yes'})
  await expect.poll(async()=> (await state()).changes.filter(n=>n===.3).length).toBe(2)
  emit({type:'output_audio_buffer.cleared',response_id:'old-yes'})
  emit({type:'response.done',response:{id:'old-yes',status:'cancelled'}})
  emit({type:'response.output_audio.delta',response_id:'old-yes',delta:shortPcm})
  emit({type:'response.created',response:{id:'new-yes'}})
  emit({type:'response.output_audio.delta',response_id:'new-yes',delta:shortPcm})
  emit({type:'response.done',response:{id:'new-yes',status:'completed'}})
  await expect.poll(()=>outbound.filter(e=>e.type==='playback.ack').map(e=>e.response_id)).toEqual(['old-no','new-yes'])
  expect((await state()).stops).toBe(1)
  expect(outbound.some(e=>e.type==='response.cancel'||e.type==='output_audio_buffer.clear')).toBe(false)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})

for(const remote of [false,true])test(`语义打断可在旧音频及 Judge 等待时热切输出：${remote?'API ASR':'本地 ASR'}`,async({page})=>{
  if(remote)await useApiAsr(page)
  let emit=(_event:object)=>{}
  const frames:{type:string;response_id?:string;request_id?:string;audio?:boolean}[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    emit=event=>ws.send(JSON.stringify(event))
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      frames.push(event)
      if(event.type==='session.update'){
        const ack=playgroundOpened(event,{omniduplex_semantic_interrupt:true})
        emit({...ack,console_playground_output:{...ack.console_playground_output,can_update:true}})
      }
    })
  })
  await chooseSemantic(page)
  const speaker=page.getByRole('button',{name:'语音输出'})
  await expect(speaker).toBeEnabled()
  emit({type:'response.created',response:{id:'speaking'}})
  emit({type:'response.output_audio.delta',response_id:'speaking',delta:longPcm})
  emit({type:'input_audio_buffer.speech_started',item_id:'probing'})
  emit({type:'input_audio_buffer.speech_stopped',item_id:'probing'})
  await speaker.click()
  const updates=()=>frames.filter(frame=>frame.type==='console.output.update')
  await expect.poll(()=>updates().length).toBe(1)
  expect(updates()[0].audio).toBe(false)
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  const acknowledge=(i:number,audio:boolean)=>emit({type:'session.updated',session:{omniduplex_semantic_interrupt:true},
    console_playground_output:{request_id:updates()[i].request_id,audio,can_update:true}})
  acknowledge(0,false)
  await expect(speaker).toHaveAttribute('aria-pressed','false')
  emit({type:'overlap.decision',reason:'semantic_interrupt_restore',metadata:{input_item_id:'probing',response_id:'speaking'}})
  emit({type:'response.done',response:{id:'speaking',status:'completed'}})
  const playback=()=>frames.filter(frame=>frame.type==='playback.ack').map(frame=>frame.response_id)
  await expect.poll(playback).toEqual(['speaking'])
  emit({type:'response.created',response:{id:'text-only'}})
  emit({type:'response.output_text.delta',response_id:'text-only',delta:'现在仅回复文本'})
  emit({type:'response.done',response:{id:'text-only',status:'completed'}})
  await expect(page.getByRole('log')).toContainText('现在仅回复文本')
  expect(playback()).toEqual(['speaking'])
  await speaker.click()
  await expect.poll(()=>updates().length).toBe(2)
  expect(updates()[1].audio).toBe(true)
  acknowledge(1,true)
  await expect(speaker).toHaveAttribute('aria-pressed','true')
  emit({type:'response.created',response:{id:'audio-again'}})
  emit({type:'response.output_audio.delta',response_id:'audio-again',delta:shortPcm})
  emit({type:'response.done',response:{id:'audio-again',status:'completed'}})
  await expect.poll(playback).toEqual(['speaking','audio-again'])
  expect(frames.some(frame=>frame.type==='input_audio_buffer.append')).toBe(true)
  expect(frames.filter(frame=>frame.type==='session.update')).toHaveLength(1)
  expect(frames.some(frame=>frame.type==='output_audio_buffer.clear'||frame.type==='response.cancel')).toBe(false)
})

for(const saved of [false,true])test(`语义打断直接用文本输出开始，确认后可双向切换：${saved?'应用默认':'临时设置'}`,async({page})=>{
  if(saved)await useApiAsr(page)
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:app.model,
    defaults:{allow_override:true,overlap_policy:saved?'semantic_interrupt':'listen_only',
      output_audio:false,vad_mode:'server_vad'},
    semantic_interrupt_supported:true}}))
  let emit=(_event:object)=>{}
  const frames:{type:string;response_id?:string;request_id?:string;audio?:boolean;session?:unknown}[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    emit=event=>ws.send(JSON.stringify(event))
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      frames.push(e)
      if(e.type==='session.update'){
        const ack=playgroundOpened(e,{omniduplex_semantic_interrupt:true})
        emit({...ack,console_playground_output:{...ack.console_playground_output,can_update:true}})
      }
    })
  })
  await page.goto('/playground')
  if(!saved){
    await page.getByRole('tab',{name:'会话参数'}).click()
    await page.getByRole('button',{name:'调整',exact:true}).click()
    const dialog=page.getByRole('dialog')
    await dialog.getByRole('combobox',{name:'调试打断策略'}).press('ArrowDown')
    await page.getByRole('option',{name:'语义打断'}).click()
    await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  }
  const speaker=page.getByRole('button',{name:'语音输出'})
  await expect(speaker).toBeEnabled()
  await expect(speaker).toHaveAttribute('aria-pressed','false')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(speaker).toBeEnabled()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const start=frames.filter(e=>e.type==='session.update')
  expect(start).toHaveLength(1)
  expect(start[0].session).toMatchObject({type:'realtime',output_modalities:['text'],
    extra_body:{console_playground_mode:{input:'voice',audio:false},
      ...(saved?{}:{omniduplex_semantic_interrupt:true})}})
  await expect.poll(()=>frames.some(e=>e.type==='input_audio_buffer.append')).toBe(true)

  emit({type:'response.created',response:{id:'first-text'}})
  emit({type:'response.output_text.delta',response_id:'first-text',delta:'第一条只有文字'})
  emit({type:'response.done',response:{id:'first-text',status:'completed'}})
  await expect(page.getByRole('log')).toContainText('第一条只有文字')
  expect(frames.filter(e=>e.type==='playback.ack')).toHaveLength(0)
  const updates=()=>frames.filter(e=>e.type==='console.output.update')
  for(const [index,audio] of [true,false].entries()){
    await speaker.click()
    await expect.poll(()=>updates().length).toBe(index+1)
    expect(updates()[index].audio).toBe(audio)
    await expect(speaker).toHaveAttribute('aria-pressed',String(!audio))
    emit({type:'session.updated',session:{omniduplex_semantic_interrupt:true},
      console_playground_output:{request_id:updates()[index].request_id,audio,can_update:true}})
    await expect(speaker).toHaveAttribute('aria-pressed',String(audio))
  }
  await expect(page.getByText(/当前输出与已授权/)).toHaveCount(0)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'开始通话',exact:true})).toBeEnabled()
})

for(const remote of [false,true])test(`旧 Head 不确认时明确提示，不上传麦克风帧：${remote?'API ASR':'本地 ASR'}`,async({page})=>{
  if(remote)await useApiAsr(page)
  const types:string[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      types.push(event.type)
      if(event.type==='session.update'){
        ws.send(JSON.stringify({type:'session.created'}))
        ws.send(JSON.stringify(playgroundOpened(event)))
      }
    })
  })
  await chooseSemantic(page)
  await expect(page.getByText('当前推理服务不支持语义打断。请改选其他策略后重新连接。')).toBeVisible()
  expect(types).toEqual(['session.update'])
})

test('仍可选播放期间聆听；没有降音量选项或新协议字段',async({page})=>{
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:app.model,
    defaults:{allow_override:true,overlap_policy:'barge_in_on_speech',vad_mode:'server_vad'}}}))
  const sent:Record<string,unknown>[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        sent.push(event.session)
        ws.send(JSON.stringify(playgroundOpened(event)))
      }
    })
  })
  await page.goto('/playground')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  const dialog=page.getByRole('dialog')
  const strategy=dialog.getByRole('combobox',{name:'调试打断策略'})
  await strategy.press('ArrowDown')
  await page.getByRole('option',{name:'语义打断'}).click()
  await expect(dialog.getByRole('slider',{name:'降低音量至'})).toHaveCount(0)
  await strategy.press('ArrowDown')
  await page.getByRole('option',{name:'播放期间聆听'}).click()
  await expect(dialog.getByRole('slider',{name:'降低音量至'})).toHaveCount(0)
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  expect(sent).toHaveLength(1)
  expect(sent[0]).toMatchObject({overlap_policy:'listen_only'})
  expect(sent[0].extra_body).not.toHaveProperty('omniduplex_semantic_interrupt')
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})

test('应用禁止覆盖时不能选择语义打断',async({page})=>{
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:app.model,
    defaults:{allow_override:false,overlap_policy:'listen_only'}}}))
  await page.goto('/playground')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await expect(page.getByRole('button',{name:'调整',exact:true})).toBeDisabled()
  await page.getByRole('tab',{name:'客户端设置'}).click()
  await expect(page.getByRole('slider',{name:'降低音量至'})).toHaveCount(0)
})

for(const remote of [false,true])test(`客户端设置降低音量仅在浏览器并在连线期间锁定：${remote?'API ASR':'本地 ASR'}`,async({page})=>{
  if(remote)await useApiAsr(page)
  const updates:Record<string,unknown>[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update'){
        updates.push(event.session)
        ws.send(JSON.stringify(playgroundOpened(event,{omniduplex_semantic_interrupt:true})))
      }
    })
  })
  async function choose(){
    await page.getByRole('tab',{name:'会话参数'}).click()
    await page.getByRole('button',{name:'调整',exact:true}).click()
    const dialog=page.getByRole('dialog')
    await dialog.getByRole('combobox',{name:'调试打断策略'}).press('ArrowDown')
    await page.getByRole('option',{name:'语义打断'}).click()
    await dialog.getByRole('button',{name:/^应\s*用$/}).click()
    await page.getByRole('tab',{name:'客户端设置'}).click()
  }
  await page.goto('/playground')
  await choose()
  const gain=page.getByRole('slider',{name:'降低音量至'})
  await gain.focus()
  await gain.press('ArrowRight')
  await expect(gain).toHaveAttribute('aria-valuenow','31')
  await page.reload()
  await choose()
  await expect(gain).toHaveAttribute('aria-valuenow','31')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  await expect(gain).toHaveAttribute('aria-disabled','true')
  expect(updates).toHaveLength(1)
  expect(updates[0].extra_body).not.toHaveProperty('duck_volume')
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})
