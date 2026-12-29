import {expect,test,type Page} from '@playwright/test'
import {modelSchema} from './config-fixture'
import {PlaybackCursor} from '../src/playback-cursor'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const sentType='playback.ack'
const pcm=(ms:number)=>Buffer.alloc(ms*48,11).toString('base64')
type Event={type:string;response_id?:string;session?:Record<string,unknown>;played_ms?:number}
type AudioProbe={starts:number[];ends:number;stops:number;deferEnded:boolean;releaseEnded:(()=>void)[];gainValues:number[];gainChanges:number[]}
const audio=(page:Page)=>page.evaluate(()=> {
  const {releaseEnded:_, ...state}=(window as unknown as {bufferProbe:AudioProbe}).bufferProbe
  return state
})
const app={id:'buffer',name:'播放缓冲验收',enabled:true,model:'cascade',version:1}

test.beforeEach(async({page})=>{
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:'cascade',
    defaults:{allow_override:true,overlap_policy:'listen_only',vad_mode:'server_vad'}}}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
  await modelSchema(page)
  await page.addInitScript(()=>{
    const p:AudioProbe={starts:[],ends:0,stops:0,deferEnded:false,releaseEnded:[],gainValues:[],gainChanges:[]}
    Object.assign(window,{bufferProbe:p})
    const start=AudioBufferSourceNode.prototype.start
    const stop=AudioBufferSourceNode.prototype.stop
    const connect=AudioBufferSourceNode.prototype.connect
    const gainChange=AudioParam.prototype.setTargetAtTime
    AudioBufferSourceNode.prototype.start=function(when=0){
      p.starts.push(performance.now())
      const ended=this.onended
      this.onended=event=>{
        p.ends++
        const deliver=()=>ended?.call(this,event)
        if(p.deferEnded)p.releaseEnded.push(deliver)
        else deliver()
      }
      return start.call(this,when)
    }
    AudioBufferSourceNode.prototype.stop=function(when=0){p.stops++;return stop.call(this,when)}
    AudioBufferSourceNode.prototype.connect=function(this:AudioBufferSourceNode,...args:unknown[]){
      if(args[0] instanceof GainNode)p.gainValues.push(args[0].gain.value)
      return Reflect.apply(connect,this,args)
    } as typeof connect
    AudioParam.prototype.setTargetAtTime=function(value,at,time){
      p.gainChanges.push(value)
      return gainChange.call(this,value,at,time)
    }
  })
})

async function wire(page:Page){
  const outbound:Event[]=[]
  let emit=(_event:object)=>{}
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    emit=event=>ws.send(JSON.stringify(event))
    ws.onMessage(raw=>{
      const event:Event=JSON.parse(String(raw))
      outbound.push(event)
      if(event.type==='session.update')emit(playgroundOpened(event,{omniduplex_semantic_interrupt:true}))
    })
  })
  return {emit:(e:object)=>emit(e),outbound, acks:()=>outbound.filter(e=>e.type===sentType)}
}
async function start(page:Page){
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
}
async function select(page:Page,name:string) {
  await page.getByRole('tab',{name:'客户端设置'}).click()
  await page.getByRole('combobox',{name:'播放缓冲'}).press('ArrowDown')
  await page.getByRole('option',{name,exact:true}).click()
}
const create=(id:string)=>({type:'response.created',response:{id}})
const delta=(id:string,ms:number)=>({type:'response.output_audio.delta',response_id:id,delta:pcm(ms)})
const done=(id:string,status='completed')=>({type:'response.done',response:{id,status}})

test('默认均衡，同一次连接锁定；短尾排程后才在实际 ended 时发送 ACK',async({page})=>{
  const w=await wire(page)
  await page.goto('/playground')
  await page.getByRole('tab',{name:'客户端设置'}).click()
  await expect(page.getByText('均衡（默认）',{exact:true})).toBeVisible()
  await start(page)
  expect(w.outbound[0].session?.playback_commit_policy).toBe('ack_only')
  expect(JSON.stringify(w.outbound[0])).not.toMatch(/buffer[_-]?(preset|ms)|balanced|stable/)
  await expect(page.getByRole('combobox',{name:'播放缓冲'})).toBeDisabled()
  await page.evaluate(()=>{(window as unknown as {bufferProbe:AudioProbe}).bufferProbe.deferEnded=true})
  w.emit(create('short'));w.emit(delta('short',180))
  await expect(page.getByRole('button',{name:'打断回复',exact:true})).toBeEnabled()
  expect((await audio(page)).starts).toHaveLength(0)
  w.emit(done('short'))
  await expect.poll(async()=> (await audio(page)).starts.length,{intervals:[10]}).toBe(1)
  await expect.poll(async()=> (await audio(page)).ends).toBe(1)
  expect(w.acks()).toHaveLength(0)
  await page.evaluate(()=>{(window as unknown as {bufferProbe:AudioProbe}).bufferProbe.releaseEnded.shift()?.()})
  await expect.poll(()=>w.acks()).toMatchObject([{response_id:'short',played_ms:180}])
  await expect(page.getByText('播放诊断',{exact:true})).toHaveCount(0)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})

test('更稳的缓存中语义降音；No 恢复，Yes／挂断不重播旧回复',async({page})=>{
  const w=await wire(page)
  await page.goto('/playground')
  await select(page,'更稳')
  const dialog=page.getByRole('dialog')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  await dialog.getByRole('combobox',{name:'调试打断策略'}).press('ArrowDown')
  await page.getByRole('option',{name:'语义打断'}).click()
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await start(page)
  expect(w.outbound[0].session).toMatchObject({overlap_policy:'listen_only',playback_commit_policy:'ack_only'})
  w.emit(create('duck'));w.emit(delta('duck',160))
  w.emit({type:'input_audio_buffer.speech_started',item_id:'speech'})
  w.emit({type:'input_audio_buffer.speech_stopped',item_id:'speech'})
  w.emit(delta('duck',240))
  await expect.poll(async()=> (await audio(page)).gainValues.map(value=>Math.round(value*100))).toEqual([30,30])
  w.emit({type:'overlap.decision',reason:'semantic_interrupt_restore',metadata:{input_item_id:'speech',response_id:'duck'}})
  await expect.poll(async()=> (await audio(page)).gainChanges).toContain(1)
  w.emit(done('duck'))
  await expect.poll(()=>w.acks().filter(e=>e.response_id==='duck').at(-1)?.played_ms).toBe(400)
  w.emit(create('cancel'));w.emit(delta('cancel',20))
  w.emit({type:'input_audio_buffer.speech_started',item_id:'speech2'})
  w.emit({type:'output_audio_buffer.cleared',response_id:'cancel'})
  w.emit(done('cancel','cancelled'));w.emit(delta('cancel',360))
  w.emit(create('next'));w.emit(delta('next',90));w.emit(done('next'))
  await expect.poll(()=>w.acks().map(e=>e.response_id)).toEqual(['duck','duck','next'])
  expect((await audio(page)).starts).toHaveLength(3)
  w.emit(create('drop'));w.emit(delta('drop',20))
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  await page.waitForTimeout(625)
  expect((await audio(page)).starts).toHaveLength(3)
  expect(w.acks().map(e=>e.response_id)).toEqual(['duck','duck','next'])
})

test('已降音回复经过续播欠载后，仍保留同一回复的降音，直到匹配的恢复决定',async({page})=>{
  const w=await wire(page)
  await page.goto('/playground')
  const dialog=page.getByRole('dialog')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await page.getByRole('button',{name:'调整',exact:true}).click()
  await dialog.getByRole('combobox',{name:'调试打断策略'}).press('ArrowDown')
  await page.getByRole('option',{name:'语义打断'}).click()
  await dialog.getByRole('button',{name:/^应\s*用$/}).click()
  await start(page)
  w.emit(create('gap'));w.emit(delta('gap',400))
  await expect.poll(async()=> (await audio(page)).starts.length).toBe(1)
  w.emit({type:'input_audio_buffer.speech_started',item_id:'speech-gap'})
  await expect.poll(async()=> (await audio(page)).gainChanges).toContain(.3)
  await expect.poll(async()=> (await audio(page)).ends).toBe(1)
  // Let the AudioContext clock move beyond the small scheduling tolerance.
  await page.waitForTimeout(30)
  w.emit(delta('gap',20));w.emit(delta('gap',300))
  await expect.poll(async()=> (await audio(page)).gainValues.map(value=>Math.round(value*100))).toEqual([100,30,30])
  w.emit({type:'input_audio_buffer.speech_stopped',item_id:'speech-gap'})
  w.emit({type:'overlap.decision',reason:'semantic_interrupt_restore',metadata:{input_item_id:'speech-gap',response_id:'gap'}})
  await expect.poll(async()=> (await audio(page)).gainChanges).toContain(1)
  w.emit(done('gap'))
  await expect.poll(()=>w.acks().at(-1)?.played_ms).toBe(720)
  await expect(page.getByText('播放诊断',{exact:true})).toHaveCount(0)
})

test('缓冲设置跨刷新保留，不缓冲保持原直排，停止后不确认未播片段',async({page})=>{
  const w=await wire(page)
  await page.goto('/playground')
  await select(page,'不缓冲')
  await page.reload()
  await page.getByRole('tab',{name:'客户端设置'}).click()
  await expect(page.getByRole('combobox',{name:'播放缓冲'})).toBeVisible()
  await expect(page.getByRole('status').filter({hasText:'下次连接：不缓冲'})).toBeVisible()
  await start(page)
  w.emit(create('raw'));w.emit(delta('raw',1000))
  await expect.poll(async()=> (await audio(page)).starts.length).toBe(1)
  w.emit({type:'output_audio_buffer.cleared',response_id:'raw'})
  w.emit(delta('raw',120))
  w.emit(done('raw','cancelled'))
  await expect.poll(async()=> (await audio(page)).stops).toBe(1)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
  expect((await audio(page)).starts).toHaveLength(1)
  expect(w.acks()).toHaveLength(0)
})

for(const width of [1440,390,320])for(const theme of ['light','dark'])test(`播放缓冲布局与键盘 ${width} ${theme}`,async({page})=>{
  await page.setViewportSize({width,height:920})
  await page.addInitScript(mode=>localStorage.setItem('od-theme',mode),theme)
  await page.goto('/playground')
  await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
  const tablist=page.getByRole('tablist',{name:'Playground 配置'})
  await expect(tablist.getByRole('tab')).toHaveText(['模型配置','会话参数','客户端设置','会话工具'])
  const session=page.getByRole('tab',{name:'会话参数'})
  const client=page.getByRole('tab',{name:'客户端设置'})
  const model=page.getByRole('tab',{name:'模型配置'}),tools=page.getByRole('tab',{name:'会话工具'})
  await expect(model).toHaveAttribute('aria-selected','true')
  await expect(model).toHaveAttribute('tabindex','0')
  await expect(session).toHaveAttribute('aria-selected','false')
  await expect(session).toHaveAttribute('tabindex','-1')
  await expect(page.getByRole('tabpanel',{name:'模型配置'})).toBeVisible()
  await expect(page.getByRole('tabpanel',{name:'会话参数'})).toBeHidden()
  await session.click()
  await page.getByRole('button',{name:'收起配置'}).click()
  await page.getByRole('button',{name:'展开配置'}).click()
  await expect(page.getByRole('tabpanel',{name:'会话参数'})).toBeVisible()
  await page.reload()
  await expect(model).toHaveAttribute('aria-selected','true')
  await model.press('ArrowRight')
  await expect(session).toBeFocused()
  await select(page,'更稳')
  await session.focus();await session.press('ArrowRight')
  await expect(client).toBeFocused()
  await expect(client).toHaveAttribute('aria-selected','true')
  const disclosure=page.getByText('三档参数对照',{exact:true})
  const table=page.getByRole('table',{name:'三档播放缓冲参数'})
  await expect(table).toBeHidden()
  await disclosure.click()
  await expect(table.getByRole('row').nth(1)).toHaveText('P1 · 首播攒包不适用240 ms320 ms')
  await expect(table.getByRole('row').nth(2)).toHaveText('P2 · 欠载恢复不适用240 ms400 ms')
  await expect(table.getByRole('row').nth(3)).toHaveText('P3 · 等待上限不适用400 ms600 ms')
  await expect(table.getByRole('row').nth(4)).toHaveText('P4 · 自适应关开开')
  await expect(page.getByText('播放诊断',{exact:true})).toHaveCount(0)
  await client.focus();await client.press('ArrowRight');await expect(tools).toBeFocused()
  await tools.press('ArrowRight');await expect(model).toBeFocused()
  await model.press('ArrowLeft');await expect(tools).toBeFocused()
  await tools.press('Home');await expect(model).toBeFocused()
  await model.press('End');await expect(tools).toBeFocused()
  await tools.press('ArrowLeft');await expect(client).toBeFocused()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
})
import {playgroundOpened} from './playground-mode-fixture'

test('PCM ACK floors cumulative frames exactly across fragments and rates',()=>{
  const c=new PlaybackCursor()
  expect([c.append(31,24000),c.append(31,24000),c.append(31,24000)]).toEqual([1,2,3])
  expect([c.advanceAck(2),c.advanceAck(1),c.advanceAck(2),c.advanceAck(3)]).toEqual([true,false,false,true])
  const field=new PlaybackCursor()
  expect(field.append(297277,24000)).toBe(12386)
  const mixed=new PlaybackCursor()
  expect(mixed.append(1,24000)).toBe(0)
  expect(mixed.append(23,24000)).toBe(1)
  expect(mixed.append(44,44100)).toBe(1)
  expect(mixed.append(1,44100)).toBe(2)
})

test('Playground ACK uses cumulative whole milliseconds for actual fractional PCM playback',async({page})=>{
  const w=await wire(page)
  await page.goto('/playground')
  await start(page)
  w.emit(create('fractional'))
  for(let i=0;i<3;i++)
    w.emit({type:'response.output_audio.delta',response_id:'fractional',item_id:'item_fractional',
      sample_rate_hz:24000,delta:Buffer.alloc(31*2,11).toString('base64')})
  w.emit(done('fractional'))
  await expect.poll(()=>w.acks().filter(e=>e.response_id==='fractional').at(-1)?.played_ms).toBe(3)
  const values=w.acks().filter(e=>e.response_id==='fractional').map(e=>e.played_ms!)
  expect(values.every((value,i)=>value<=3&&(i===0||value>values[i-1]))).toBe(true)
  // Larger chunks make distinct cumulative ACKs observable in real WebAudio.
  w.emit(create('fractional-separated'))
  for(let i=0;i<3;i++)
    w.emit({type:'response.output_audio.delta',response_id:'fractional-separated',item_id:'item_fractional-separated',
      sample_rate_hz:24000,delta:Buffer.alloc(2431*2,11).toString('base64')})
  w.emit(done('fractional-separated'))
  await expect.poll(()=>w.acks().filter(e=>e.response_id==='fractional-separated').map(e=>e.played_ms)).toEqual([101,202,303])
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})
