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
  await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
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

test('语音并行工具及连续两批，乱序 Trace 与纯空白中间输出归到唯一一轮',async({page,context})=>{
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const {send}=await connect(page)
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
  await expect(dialog.locator('.turnClock h4')).toHaveText([/请求 1/,/第 1 批.*并行/,/请求 2/,/第 2 批/,/请求 3/,/首包/,/E2E/])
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
  await dialog.locator('.turnInfo summary').click()
  await expect(dialog.locator('.turnInfo')).toContainText(id)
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

test('纯文字模式下，上一轮的重复结束和迟到文字不释放下一轮等待',async({page})=>{
  const {send,submit}=await connect(page,true)
  const first=await submit('第一个输入')
  send(created('one'));send(text('one','抱歉，无法访问该记录。',first));send(packet('one',271,null));send(done('one'))
  await expect(page.getByRole('article',{name:'第 1 轮'}).locator('.pgPerfButton')).toContainText('TTFT 271 ms')
  const second=await submit('第二个输入')
  send(created('two'));send(done('one'));send(text('one','旧内容'))
  await page.getByLabel('输入消息').fill('下一问')
  await expect(page.getByRole('button',{name:'发送文字'})).toBeDisabled()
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
