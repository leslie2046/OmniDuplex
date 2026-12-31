import {test,expect,type Page} from '@playwright/test'
import {createHash} from 'node:crypto'
import {playgroundOpened,startPlaygroundText} from './playground-mode-fixture'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
const session='tool-turns'
const hint=(input:string)=>({vllm_omni:{omniduplex_input_item_id:input}})
const stage=(start:number,finish:number)=>({omni_observed_submit_ms:start,
  omni_observed_first_ms:finish-15,omni_observed_finish_ms:finish})
const text=(response_id:string,delta:string,input?:string)=>({type:'response.output_text.delta',response_id,
  delta,metadata:input?hint(input):undefined})
const packet=(response_id:string,ttft_ms:number|null,ttfa_ms:number|null)=>({type:'console.performance.first_packet',response_id,ttft_ms,ttfa_ms})
const created=(id:string)=>({type:'response.created',response:{id}})
const done=(id:string,pending=false)=>({type:'response.done',response:{id,status:'completed'},console_mcp_pending:pending})
const asr=(item_id:string,transcript:string)=>({type:'conversation.item.input_audio_transcription.completed',item_id,transcript})
const tool=(response_id:string,name:string,elapsed_ms?:number)=>({type:elapsed_ms===undefined?'console.mcp.started':'console.mcp.completed',
  status:elapsed_ms===undefined?'running':'completed',response_id,name,elapsed_ms,call_id:'call-'+name,request_id:'request-'+name})
const call=(response_id:string,input:string)=>({type:'response.function_call_arguments.done',response_id,metadata:hint(input)})
const trace=(id:string,input:string,start:number,stages:object)=>({type:'console.performance.response',console_response_id:id,
  trace:{id:'trace-'+id,session_id:session,input_ref:createHash('sha256').update(session+'\0input\0'+input).digest('hex'),
    status:'completed',stages,trace_detail:{gateway:{input_ms:0,response_created_ms:start},
      native_requests:[{request_ref:'req-'+id,stages}]}}})

async function connect(page:Page,typed=false){
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{id:'app_demo',name:'测试',enabled:true,model:'cascade',version:1}]}))
  await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults:{allow_override:true}}}))
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
  let send:(event:object)=>void
  const inputs:string[]=[],cleared:string[]=[]
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    send=e=>ws.send(JSON.stringify(e))
    ws.onMessage(raw=>{
      const event=JSON.parse(String(raw))
      if(event.type==='session.update')send(playgroundOpened(event))
      if(event.type==='conversation.item.create')inputs.push(event.item.id)
      if(event.type==='output_audio_buffer.clear')cleared.push(event.response_id)
    })
  })
  await page.goto('/playground')
  if(typed)await startPlaygroundText(page,true)
  else await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await page.getByRole('button',{name:'结束通话',exact:true}).waitFor()
  const submit=async(value:string)=>{
    const n=inputs.length
    await page.getByLabel('输入消息').fill(value)
    await page.getByLabel('输入消息').press('Enter')
    await expect.poll(()=>inputs.length).toBe(n+1)
    return inputs[n]
  }
  return {send:send!,submit,cleared}
}

// Five active PCM frames establish the same speech-end estimate as a real
// microphone. Keep the simulated stop well before the final ASR event.
async function voiceWithStop(page:Page,input:string){
  await page.addInitScript(()=>{
    window.AudioWorkletNode=class extends AudioWorkletNode {
      constructor(...args:ConstructorParameters<typeof AudioWorkletNode>){
        super(...args)
        const port=new MessageChannel().port1
        Object.defineProperty(this,'port',{value:port})
        window.addEventListener('fixture-speech',()=>{
          const now=performance.now.bind(performance)
          const stop=Math.max(1,now()-1169)
          performance.now=()=>stop
          try{
            for(let i=0;i<5;i++)port.dispatchEvent(new MessageEvent('message',{data:new Int16Array(320).fill(8192)}))
          }finally{performance.now=now}
        })
      }
    }
  })
  const driver=await connect(page)
  await page.evaluate(()=>{window.dispatchEvent(new Event('fixture-speech'))})
  driver.send({type:'input_audio_buffer.speech_stopped',item_id:input})
  return driver
}

test('语音并行工具及连续两批，乱序 Trace 与纯空白中间输出归到唯一一轮',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const {send}=await voiceWithStop(page,'voice')
  send(asr('voice','天气、空气和路线'))
  send(created('a'))
  send(text('a','\n\n','voice'))
  send(call('a','voice'))
  send(tool('a','weather'))
  send(tool('a','air'))
  send(done('a',true))
  const turn=page.getByRole('article',{name:'第 1 轮'})
  await turn.getByRole('button',{name:'第 1 轮性能指标'}).click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('[data-tool=running]')).toHaveCount(2)
  send(tool('a','air',450));send(tool('a','weather',600))
  send(created('b'));send(call('b','voice'));send(tool('b','route'))
  send(done('b',true));send(tool('b','route',290))
  send(created('c'));send(text('c','可以沿湖散步。','voice'))
  send({type:'response.output_audio.delta',response_id:'c',delta:Buffer.alloc(960).toString('base64')})
  send(done('c'))
  send(trace('c','voice',2100,{'2':stage(0,470),'5':stage(455,670)}))
  send(packet('c',2317,2699))
  send(trace('b','voice',1100,{'2':stage(0,350)}))
  send(trace('a','voice',0,{'0':stage(0,125),'1':stage(125,180),'2':stage(180,350)}))
  await expect(dialog.locator('[data-stage=LLM]')).toHaveCount(3)
  await expect(dialog.locator('[data-tool=completed]')).toHaveCount(3)
  await expect(dialog.locator('.turnClock h4')).toHaveText([/语音输入/,/请求 1/,/第 1 批.*并行/,/请求 2/,/第 2 批/,/请求 3/,/首包/,/E2E/])
  await expect(dialog.locator('[data-stage=TTFA] code').last()).toHaveText('2.699 s')
  await expect(dialog.locator('[data-stage=TTFT] code').last()).toHaveText('2.317 s')
  await expect(dialog.locator('[data-stage=LLM]').last().locator('.turnTimingWait')).toHaveAttribute('x',/^[1-9]/)
  await page.keyboard.press('Escape')
  await expect(turn.locator('.pgBubble')).toHaveCount(2)
  await expect(turn.locator('.pgPerfButton')).toHaveCount(1)
  await expect(turn.locator('.pgToolCall')).toHaveCount(3)
  const weather=turn.locator('.pgToolCall').filter({hasText:'weather'})
  await weather.locator('summary').click()
  await expect(weather.locator('code[title="call-weather"]')).toHaveText('call_weather')
  await expect(weather.locator('code[title="request-weather"]')).toHaveText('req_weather')
  await weather.getByRole('button',{name:'复制调用 ID'}).click()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe('call-weather')
  await expect(page.getByRole('button',{name:'查看本次回复性能指标'})).toHaveCount(0)
})

test('Judge 忽略后改用文字，旧判定迟到只更新原输入，文字续答无 ASR 或首音',async({page})=>{
  const {send,submit}=await connect(page)
  send(asr('ignored','嗯'))
  const listen={type:'response.listen',response:{status:'listening',metadata:{reason:'response_judge',
    vllm_omni:{omniduplex_input_item_id:'ignored',listen_source:'response_judge',stage_metrics:{'0':stage(0,70),'1':stage(70,130)}}}}}
  send(listen)
  const first=page.getByRole('article',{name:'第 1 轮'})
  await expect(first.locator('[data-speaker=assistant]')).toHaveCount(0)
  await first.getByText('已忽略 · 查看判定耗时').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('[data-stage-id="1"]')).toHaveCount(1)
  await expect(dialog.locator('[data-stage=TTFT]')).toHaveCount(0)
  await page.keyboard.press('Escape')
  const id=await submit('请查询路线')
  send(created('new'));send(call('new',id));send(tool('new','route'));send(done('new',true))
  send(listen);send(done('old'))
  await expect(page.getByRole('button',{name:'发送文字'})).toBeDisabled()
  send(tool('new','route',350));send(trace('new',id,10,{'2':stage(0,180)}))
  send(created('answer'));send(text('answer','沿湖步行。',id));send(done('answer'))
  send(trace('answer',id,600,{'2':stage(0,380)}));send(packet('answer',640,null))
  const second=page.getByRole('article',{name:'第 2 轮'})
  await second.locator('.pgPerfButton').click()
  await expect(dialog.locator('[data-stage=LLM]')).toHaveCount(2)
  await expect(dialog.locator('[data-stage-id="0"]')).toHaveCount(0)
  await expect(dialog.locator('[data-stage=TTFA] code').last()).toHaveText('—')
  await expect(dialog.locator('[data-stage=TTFT] code').last()).toHaveText('640 ms')
  await expect(dialog.locator('.turnInputId code')).toHaveText(id)
  await expect(dialog.getByText('关联与计时说明')).toHaveCount(0)
  await page.keyboard.press('Escape')
  expect(await submit('新的问题')).not.toBe(id)
})

test('打断工具后迟到结果、旧音频及取消确认不能影响新输入',async({page})=>{
  const {send,cleared}=await connect(page)
  send(asr('old','第一问'));send(created('old-r'));send(call('old-r','old'))
  send(tool('old-r','cancelled_tool'));send(done('old-r',true))
  await page.getByRole('button',{name:'打断回复',exact:true}).click()
  await expect.poll(()=>cleared).toEqual(['old-r'])
  send(asr('next','第二问'));send(created('next-r'))
  send({type:'output_audio_buffer.cleared',response_id:'old-r'})
  send(tool('old-r','cancelled_tool',888))
  send(text('old-r','迟到文字','old'))
  send({type:'response.output_audio.delta',response_id:'old-r',delta:Buffer.alloc(960).toString('base64')})
  send(trace('old-r','old',50,{'2':stage(0,888)}))
  await expect(page.getByRole('button',{name:'打断回复',exact:true})).toBeEnabled()
  send(text('next-r','正常回答','next'));send(done('next-r'));send(trace('next-r','next',70,{'2':stage(0,310)}))
  await expect(page.getByText('迟到文字')).toHaveCount(0)
  await expect(page.getByRole('article',{name:'第 1 轮'}).locator('.pgToolCall')).toContainText('已打断')
  const next=page.getByRole('article',{name:'第 2 轮'})
  await expect(next.locator('.pgToolCall')).toHaveCount(0)
  await next.locator('.pgPerfButton').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('[data-stage=LLM] code').last()).toHaveText("310 ms")
  await expect(dialog).not.toContainText('888')
  await expect(dialog.locator('[data-stage=TTFA] code').last()).toHaveText('—')
})

test('纯文字模式下，上一轮的重复结束和迟到文字不覆盖下一条草稿',async({page})=>{
  const {send,submit}=await connect(page,true)
  const first=await submit('第一个输入')
  send(created('one'));send(text('one','抱歉，无法访问该记录。',first));send(packet('one',271,null));send(done('one'))
  await expect(page.getByRole('article',{name:'第 1 轮'}).locator('.pgPerfButton')).toContainText('TTFT 271 ms')
  const second=await submit('第二个输入')
  send(done('one'));send(text('one','旧内容'))
  await page.getByLabel('输入消息').fill('下一问')
  await expect(page.getByRole('button',{name:'发送文字'})).toBeEnabled()
  await expect(page.getByLabel('输入消息')).toHaveValue('下一问')
  send(created('two'))
  await expect(page.getByRole('button',{name:'发送文字'})).toBeEnabled()
  send(text('two','新内容',second));send(done('two'))
  await expect(page.getByRole('button',{name:'发送文字'})).toBeEnabled()
  await expect(page.getByRole('article',{name:'第 2 轮'})).not.toContainText('旧内容')
})


test('普通首包仅消费网关权威值，缺测不退化为浏览器计时',async({page})=>{
  const {send,submit}=await connect(page,true)
  const input=await submit('权威时间测试')
  send(created('metric'));send(text('metric','已收到',input))
  const turn=page.getByRole('article',{name:'第 1 轮'})
  await expect(turn.locator('.pgPerfButton')).toContainText('TTFT —')
  send(packet('metric',742,null))
  await expect(turn.locator('.pgPerfButton')).toContainText('TTFT 742 ms')
  send(packet('metric',742,1231))
  await expect(turn.locator('.pgPerfButton')).toContainText('TTFA 1231 ms')
  send(packet('metric',null,null))
  await expect(turn.locator('.pgPerfButton')).toContainText('TTFT —')
  send(done('metric'))
})

test('Playground 单独展开原生 Stage 内容使用实际会话与请求 ID',async({page})=>{
  const requests:string[]=[]
  await page.route('**/api/me/sessions/*/stage-io/**',r=>{
    requests.push(new URL(r.request().url()).pathname)
    return r.fulfill({json:{status:'recorded',fields:[{label:'Final Answer',value:'仅该原生请求的模拟回答'}]}})
  })
  const {send,submit}=await connect(page,true)
  const id=await submit('输入测试')
  send(created('stage-r'));send(text('stage-r','答案',id));send(done('stage-r'))
  send(trace('stage-r',id,20,{'2':stage(0,200)}));send(packet('stage-r',120,null))
  await page.getByRole('article',{name:'第 1 轮'}).locator('.pgPerfButton').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('[data-stage=LLM]')).toHaveCount(1)
  expect(requests).toEqual([])
  await dialog.locator('[data-stage=LLM]').click()
  await expect(dialog.locator('.stageIO')).toContainText('仅该原生请求的模拟回答')
  expect(requests).toEqual(['/api/me/sessions/'+session+'/stage-io/req-stage-r/2'])
  await dialog.locator('[data-stage=LLM]').click()
  await expect(dialog.locator('.stageIO')).toHaveCount(0)
})

test('Playground 工具性能详情只从本次请求的私有接口按需取内容',async({page})=>{
  const requests:string[]=[]
  await page.route('**/api/me/sessions/*/tool-io/*',r=>{
    requests.push(new URL(r.request().url()).pathname)
    return r.fulfill({json:{status:'recorded',fields:[{label:'输入',value:'{"city":"南京"}'},{label:'输出',value:'仅授权的工具输出'}]}})
  })
  const {send,submit}=await connect(page,true)
  const input=await submit('查询天气')
  send(created('tool-r'));send(call('tool-r',input))
  send({...tool('tool-r','weather'),arguments:'raw-not-for-private-detail'})
  send(done('tool-r',true));send({...tool('tool-r','weather',300),output:'raw-not-for-private-detail'})
  send(trace('tool-r',input,0,{'2':stage(0,230)}))
  send(created('answer-r'));send(text('answer-r','模拟天气',input));send(done('answer-r'))
  send(trace('answer-r',input,400,{'2':stage(0,120)}));send(packet('answer-r',520,null))
  await page.getByRole('article',{name:'第 1 轮'}).locator('.pgPerfButton').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('[data-tool=completed]')).toHaveCount(1)
  expect(requests).toEqual([])
  await dialog.locator('[data-tool=completed]').click()
  await expect(dialog.locator('.stageIO')).toContainText('仅授权的工具输出')
  await expect(dialog.locator('.stageIO')).not.toContainText('raw-not-for-private-detail')
  expect(requests).toEqual(['/api/me/sessions/'+session+'/tool-io/request-weather'])
  await dialog.locator('[data-tool=completed]').click()
  await expect(dialog.locator('.stageIO')).toHaveCount(0)
})

test('实时 ASR 暂态文本修订与取消只影响同一用户气泡',async({page})=>{
  const {send}=await connect(page)
  const partial=(id:string,text:string,revision:number,discarded=false)=>send({type:'conversation.item.input_audio_transcription.partial',item_id:id,content_index:0,revision,partial_transcript:text,discarded})
  partial('new-voice','查天汽',1)
  await expect(page.locator('.pgBubble')).toHaveText(['查天汽'])
  await expect(page.getByText('我 · 识别中')).toBeVisible()
  partial('new-voice','查天气',2)
  partial('new-voice','旧文本',1)
  await expect(page.locator('.pgBubble')).toHaveText(['查天气'])
  send(asr('new-voice','查询南京天气'))
  await expect(page.locator('.pgBubble')).toHaveText(['查询南京天气'])
  await expect(page.getByText('我 · 识别中')).toHaveCount(0)
  partial('new-voice','迟到文本',3)
  partial('discarded-voice','无关输入',1)
  await expect(page.locator('.pgBubble')).toHaveText(['查询南京天气','无关输入'])
  partial('discarded-voice','',2,true)
  partial('discarded-voice','迟到取消文本',3)
  await expect(page.locator('.pgBubble')).toHaveText(['查询南京天气'])
})

test('停说为零点，首包从 ASR 完成开始且时长不随窗口改变',async({page})=>{
  const {send}=await voiceWithStop(page,'voice')
  send(asr('voice','问候'));send(created('say'));send(text('say','你好','voice'))
  send(packet('say',84,188));send(done('say'))
  send(trace('say','voice',0,{'0':stage(0,44.26),'1':stage(45,81.3),'2':stage(85,363)}))
  await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
  const dialog=page.getByRole('dialog')
  const row=(label:string)=>dialog.locator('[data-stage="'+label+'"]')
  const x=async(label:string)=>Number(await row(label).locator('rect').first().getAttribute('x'))
  const width=async(label:string)=>Number(await row(label).locator('rect').first().getAttribute('width'))
  await expect(row('ASR').locator('rect')).toHaveCount(2)
  for(const view of ['完整过程','只看首包']){
    await dialog.getByRole('button',{name:view,exact:true}).click()
    const finish=row('ASR').locator('rect').first()
    const end=Number(await finish.getAttribute('x'))+Number(await finish.getAttribute('width'))
    expect(end).toBeGreaterThan(50)
    expect(await x('TTFA')).toBeCloseTo(end,5)
    expect(await x('TTFT')).toBeCloseTo(end,5)
    expect(await x('E2E-TTFT')).toBe(0)
    expect(await width('TTFT')/await width('TTFA')).toBeCloseTo(84/188,5)
    await expect(row('TTFT').locator('code').last()).toHaveText('84 ms')
    await expect(row('TTFA').locator('code').last()).toHaveText('188 ms')
  }
  await row('TTFT').click()
  await dialog.getByRole('button',{name:'放大此段'}).click()
  await expect(dialog.locator('.turnTimingReading dd').last()).toHaveText('84 ms')
  expect(await x('TTFT')).toBeCloseTo(await x('TTFA'),5)
})

test('无停说估算时保留网关和 Stage 时长，不能误画在 0',async({page})=>{
  const {send}=await connect(page)
  send(asr('missing','无停说时间'));send(created('answer'));send(text('answer','你好','missing'))
  send(packet('answer',84,188));send(done('answer'))
  send(trace('answer','missing',0,{'2':stage(85,363)}))
  await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.locator('[data-stage=LLM] code').last()).toHaveText('278 ms')
  await expect(dialog.locator('[data-stage=TTFT] code').last()).toHaveText('84 ms')
  await expect(dialog.locator('.turnTiming rect')).toHaveCount(0)
  await expect(dialog.locator('.turnStats')).toContainText('188 ms')
})

test('语义文字判定只归属本次输入，允许回复和忽略都能展开真实计时',async({page})=>{
  const {send,submit}=await connect(page,true)
  const ignored=await submit('嗯')
  const judge={request_ref:'b'.repeat(64),preflight_offset_ms:5,
    stages:{'1':{omni_observed_submit_ms:0,omni_observed_finish_ms:31.4}}}
  send({type:'console.performance.ignored',input_item_id:ignored,session_id:session,native_request:judge})
  send({type:'overlap.decision',reason:'text_listen',metadata:{input_item_id:ignored}})
  await page.getByText('已忽略 · 查看判定耗时').click()
  const dialog=page.getByRole('dialog')
  const rj=dialog.locator('[data-stage-id="1"]')
  await expect(dialog.locator('.turnStats')).toHaveCount(0)
  await expect(dialog.locator('.turnInputId code')).toHaveText(ignored)
  await expect(rj.locator('code')).toHaveText(['—','31.4 ms'])
  await expect(dialog.locator('[data-stage=TTFT]')).toHaveCount(0)
  await expect(dialog.locator('[data-stage=LLM]')).toHaveCount(0)
  await page.keyboard.press('Escape')
  const id=await submit('你好')
  send(created('reply'));send(text('reply','您好',id));send(packet('reply',87,null));send(done('reply'))
  const event=trace('reply',id,42,{'2':stage(0,167)})
  event.trace.trace_detail.native_requests.unshift({...judge,request_ref:'c'.repeat(64)})
  send(event)
  await page.getByRole('button',{name:'第 2 轮性能指标'}).click()
  await expect(dialog.locator('.turnClock h4')).toHaveText(['文字输入','模型 Stage · 生成回答',/首包/,/E2E/])
  await expect(rj).toContainText('响应判定（RJ）')
  await expect(rj.locator('code')).toHaveText(['—','31.4 ms'])
  await expect(dialog.locator('[data-stage=TTFT] rect')).toHaveAttribute('x','0')
  expect(Number(await rj.locator('rect').getAttribute('x'))).toBeCloseTo(5/209*100,5)
  expect(Number(await dialog.locator('[data-stage=LLM] .turnTimingWait').getAttribute('x'))).toBeCloseTo(42/209*100,5)
  await rj.click()
  await expect(dialog.locator('.turnTimingReading dd')).toHaveText(['≈5 ms','—','≈36.4 ms','31.4 ms'])
})

test('语义预判的独立 ASR、RJ 和生成请求使用同一输入的三个观测位置',async({page})=>{
  const {send}=await voiceWithStop(page,'overlap')
  send(asr('overlap','下一问'));send(created('next'));send(text('next','回答','overlap'))
  send(packet('next',84,188));send(done('next'))
  const event=trace('next','overlap',10,{'2':stage(0,167)})
  const probes=[{request_ref:'a'.repeat(64),preflight_offset_ms:-105,stages:{'0':stage(0,63.5)}},
    {request_ref:'b'.repeat(64),preflight_offset_ms:-36.5,stages:{'1':stage(0,36.5)}}]
  event.trace.trace_detail.native_requests.unshift(...probes)
  send(event)
  await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
  const chart=page.getByRole('dialog').locator('.turnTiming')
  const pos=async(selector:string)=>Number(await chart.locator(selector).getAttribute('x'))
  await expect(chart.locator('[data-stage-id]')).toHaveCount(3)
  const start=await pos('[data-stage=TTFT] rect')
  const scale=Number(await chart.locator('[data-stage=TTFT] rect').getAttribute('width'))/84
  for(const [id,offset] of [[0,-105],[1,-36.5],[2,10]]){
    expect(await pos('[data-stage-id="'+id+'"] .turnTimingWait')).toBeCloseTo(start+offset*scale,5)
  }
})

for(const typed of [false,true])test.describe('首包指标释义和输入 ID · '+(typed?'文字触屏':'语音键盘'),()=>{
  test.use({hasTouch:typed,viewport:typed?{width:320,height:844}:{width:1440,height:920}})
  test('四项计时按本轮输入解释，关闭后保留视图和焦点',async({page})=>{
    const voiceId='item_'+'a'.repeat(32)
    const {send,submit}=typed?await connect(page,true):await voiceWithStop(page,voiceId)
    const id=typed?await submit('问候'):voiceId
    if(!typed)send(asr(id,'问候'))
    send(created('reply'));send(text('reply','你好',id));send(packet('reply',84,175));send(done('reply'))
    send(trace('reply',id,0,{'2':stage(36,220)}))
    await page.getByRole('button',{name:'第 1 轮性能指标'}).click()
    const drawer=page.getByRole('dialog',{name:/第 1 轮/})
    const stats=drawer.locator('.turnStats')
    await expect(stats.getByRole('button')).toHaveCount(4)
    const before=await stats.locator('dd').allTextContents()
    const view=drawer.getByRole('button',{name:'只看首包'})
    await view.click()
    for(const name of ['TTFT','TTFA','E2E-TTFT','E2E-TTFA']){
      const trigger=stats.getByRole('button',{name:name+' 指标释义',exact:true})
      const client=name.startsWith('E2E')
      const audio=name.endsWith('TTFA')
      if(typed)await trigger.tap()
      else await trigger.press(audio?'Space':'Enter')
      const help=page.getByRole('dialog').filter({has:page.locator('.turnMetricHelp')})
      await expect(help).toContainText((client?'端到端':'网关')+(audio?'首音延迟':'首字延迟'))
      await expect(help).toContainText(typed?(client?'你提交文字':'网关收到你提交的文字'):(client?'你说完话':'网关收到最终语音转写结果'))
      await expect(help).toContainText(audio?'首个有效的回复音频包':'第一段非空的文字回复')
      expect((await help.innerText()).includes('≈')).toBe(client&&!typed)
      expect((await help.innerText()).includes('缓冲时间')).toBe(audio)
      expect(await help.evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true)
      if(typed)await help.getByRole('button',{name:'关闭释义'}).tap()
      else await page.keyboard.press('Escape')
      await expect(help).toHaveCount(0)
      await expect(trigger).toBeFocused()
      await expect(view).toHaveAttribute('aria-pressed','true')
    }
    await expect(stats.locator('dd')).toHaveText(before)
    await expect(drawer.locator('.turnInputId code')).toHaveText(id)
    expect(await drawer.locator('.turnInputId').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true)
  })
})
