import {playgroundOpened} from './playground-mode-fixture'
import { expect,test } from '@playwright/test'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const app={id:'voice',name:'首播测试',enabled:true,model:'cascade',version:1}
const ref='a'.repeat(64)
const cancelledRef='b'.repeat(64)
const unlinkedRef='c'.repeat(64)
const stamp=new Date().toISOString()
const trace=(id:string,ttfa:number|null)=>({id,input_ref:null,origin:'asr',started_at:stamp,ended_at:stamp,status:'completed',
  ttft_ms:120,ttfa_ms:ttfa,endpoint_to_audio_ms:null,input_tokens:null,output_tokens:null,token_source:null,stages:{}})
const audio=Buffer.alloc(4800).toString('base64')

test.beforeEach(async({page})=>{
  await page.route('**/api/me/apps/*/mcp',route=>route.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/defaults',route=>route.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true}}}))
  await page.route('**/v1/realtime/tickets',route=>route.fulfill({status:204}))
})

test('输出设备时钟首播、首播前打断与明确输入关联',async({page})=>{
  // A deterministic output-device clock, independent of the headless runner's
  // physical audio hardware. Real Web Audio source scheduling still executes.
  await page.addInitScript(()=>{
    let enabled=false
    let source:{at:number;when:number}|undefined
    const start=AudioBufferSourceNode.prototype.start
    AudioBufferSourceNode.prototype.start=function(when=0,offset=0,duration?:number){
      source={at:performance.now(),when}
      if(duration===undefined)start.call(this,when,offset)
      else start.call(this,when,offset,duration)
    }
    window.addEventListener('advance-output-clock',()=>{enabled=true})
    AudioContext.prototype.getOutputTimestamp=function(){
      if(!enabled||!source||performance.now()<source.at+50)return {contextTime:0,performanceTime:0}
      return {contextTime:source.when,performanceTime:source.at+50}
    }
  })
  const reports:Record<string,unknown>[]=[]
  let sent=false
  let sendUnlinked=()=>{}
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    const send=(e:object)=>ws.send(JSON.stringify(e))
    sendUnlinked=()=>{
      send({type:'response.created',response:{id:'unlinked'}})
      send({type:'response.output_audio.delta',response_id:'unlinked',delta:audio})
      send({type:'response.done',response:{id:'unlinked',status:'completed'}})
      send({type:'console.performance.response',playback_response_id:'unlinked',trace:trace(unlinkedRef,500)})
    }
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      if(e.type==='session.update')send(playgroundOpened(e))
      if(e.type==='input_audio_buffer.append'&&!sent){
        sent=true
        send({type:'response.created',response:{id:'cancelled'}})
        send({type:'response.output_audio.delta',response_id:'cancelled',delta:audio})
        send({type:'output_audio_buffer.cleared',response_id:'cancelled'})
        send({type:'response.done',response:{id:'cancelled',status:'cancelled'}})
        send({type:'console.performance.response',playback_response_id:'cancelled',trace:{...trace(cancelledRef,null),status:'cancelled'}})
        send({type:'input_audio_buffer.speech_stopped',item_id:'speech'})
        send({type:'conversation.item.input_audio_transcription.completed',item_id:'speech',transcript:'测试输入'})
        send({type:'response.created',response:{id:'good',metadata:{duplex_event:{input_item_id:'speech'}}}})
        send({type:'response.output_audio_transcript.delta',response_id:'good',delta:'测试回复'})
        send({type:'response.output_audio.delta',response_id:'good',delta:audio})
        send({type:'response.done',response:{id:'good',status:'completed'}})
        send({type:'console.performance.response',playback_response_id:'good',trace:trace(ref,300)})
      }
      if(e.type==='console.performance.playback')reports.push(e)
    })
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  const good=page.getByRole('button',{name:'第 1 轮性能指标'})
  await expect(good).toBeVisible()
  // No timestamp crossing, no report (including the cleared response).
  expect(reports).toHaveLength(0)
  await page.evaluate(()=>window.dispatchEvent(new Event('advance-output-clock')))
  await expect.poll(()=>reports.length).toBe(1)
  const sample=reports[0]
  expect(sample.response_ref).toBe(ref)
  expect(Number(sample.browser_packet_to_playback_ms)).toBeGreaterThanOrEqual(50)
  expect(Number(sample.browser_asr_to_playback_ms)).toBeGreaterThanOrEqual(Number(sample.browser_packet_to_playback_ms))
  expect(Number(sample.browser_endpoint_to_playback_ms)).toBeGreaterThanOrEqual(Number(sample.browser_asr_to_playback_ms))
  await good.click()
  await expect(page.getByRole('heading',{name:'性能瀑布图'})).toBeVisible()
  await expect(page.getByRole('dialog')).not.toContainText('浏览器首播')
  sendUnlinked()
  await expect.poll(()=>reports.length).toBe(2)
  expect(reports[1]).toMatchObject({response_ref:unlinkedRef,browser_asr_to_playback_ms:null,browser_endpoint_to_playback_ms:null})
  expect(reports.map(r=>r.response_ref)).toEqual([ref,unlinkedRef])
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})

test('没有输出时间戳时不以计划时间或播放 ACK 冒充首播',async({page})=>{
  await page.addInitScript(()=>Object.defineProperty(AudioContext.prototype,'getOutputTimestamp',{value:undefined,configurable:true}))
  let ack=0,reports=0,sent=false
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    const send=(e:object)=>ws.send(JSON.stringify(e))
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      if(e.type==='session.update')send(playgroundOpened(e))
      if(e.type==='input_audio_buffer.append'&&!sent){
        sent=true
        send({type:'response.created',response:{id:'audio'}})
        send({type:'response.output_audio_transcript.delta',response_id:'audio',delta:'测试回复'})
        send({type:'response.output_audio.delta',response_id:'audio',delta:audio})
        send({type:'response.done',response:{id:'audio',status:'completed'}})
        send({type:'console.performance.response',playback_response_id:'audio',trace:trace(ref,300)})
      }
      if(e.type==='playback.ack')ack++
      if(e.type==='console.performance.playback')reports++
    })
  })
  await page.goto('/playground')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect.poll(()=>ack).toBe(1)
  await page.getByRole('button',{name:'查看本次回复性能指标'}).click()
  await expect(page.getByRole('heading',{name:'浏览器首播（客户端观测）'})).toHaveCount(0)
  await expect(page.getByRole('dialog').locator('[data-stage=E2E-TTFA] code').last()).toHaveText('—')
  expect(reports).toBe(0)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})
