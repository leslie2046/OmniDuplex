import {expect,test} from '@playwright/test'
import {modelSchema} from './config-fixture'
import {playgroundOpened} from './playground-mode-fixture'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})
for(const remote of [false,true])test(`应用保存语义打断；锁定时依然继承，降音只在客户端：${remote?'API ASR':'本地 ASR'}`,async({page})=>{
  if(remote){
    await page.setViewportSize({width:390,height:844})
    await page.addInitScript(()=>localStorage.setItem('od-theme','dark'))
  }
  await page.addInitScript(()=>{
    const original=AudioParam.prototype.setTargetAtTime
    const changes:number[]=[]
    Object.assign(window,{inheritedGainChanges:changes})
    AudioParam.prototype.setTargetAtTime=function(value,time,constant){
      changes.push(value)
      return original.call(this,value,time,constant)
    }
  })
  let app={id:'semantic-app',name:'语义应用',version:1,model:'cascade',enabled:true,
    ...(remote?{asr_model_id:'mock-managed-asr'}:{})}
  let defaults:Record<string,unknown>={allow_override:false}
  const submitted:Record<string,unknown>[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/mcp',r=>r.fulfill({json:{version:app.version,tools:[]}}))
  await page.route('**/api/me/apps/semantic-app/defaults',r=>r.fulfill({json:{
    version:app.version,model:app.model,defaults,service_defaults:{allow_override:true,output_audio:true,
      output_text:true,overlap_policy:'barge_in_on_speech',vad_mode:'server_vad'},
    inherits_override:false,stage_defaults:{},semantic_interrupt_supported:true,
  }}))
  await page.route('**/api/me/apps/semantic-app/configuration',async r=>{
    const edit=r.request().postDataJSON()
    expect(edit.version).toBe(app.version)
    defaults=edit.defaults
    submitted.push(defaults)
    app={...app,version:app.version+1}
    await r.fulfill({json:app})
  })
  await modelSchema(page)
  await page.goto('/apps/semantic-app/defaults')
  const strategy=page.getByRole('combobox',{name:'打断策略',exact:true})
  await strategy.press('ArrowDown')
  await expect(page.getByRole('option',{name:'立即打断',exact:true})).toBeVisible()
  await expect(page.getByRole('option',{name:'播放期间聆听',exact:true})).toBeVisible()
  await page.getByRole('option',{name:'语义打断',exact:true}).click()
  await expect(page.getByRole('slider',{name:'降低音量至'})).toHaveCount(0)
  await page.getByRole('button',{name:'保存配置',exact:true}).click()
  await page.getByRole('button',{name:'确认保存'}).click()
  await expect.poll(()=>submitted.length).toBe(1)
  expect(defaults).toMatchObject({overlap_policy:'semantic_interrupt',allow_override:false})
  expect(defaults).not.toHaveProperty('duck_volume')
  await page.reload()
  await expect(page.locator('.ant-select-selection-item[title="语义打断"]')).toBeVisible()
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
  const outbound:string[]=[]
  let send=(_event:object)=>{}
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
    send=event=>ws.send(JSON.stringify(event))
    ws.onMessage(raw=>{
      const e=JSON.parse(String(raw))
      outbound.push(e.type)
      if(e.type==='session.update'){
        expect(e.session).not.toHaveProperty('overlap_policy')
        expect(e.session.extra_body).not.toHaveProperty('omniduplex_semantic_interrupt')
        expect(e.session.extra_body).not.toHaveProperty('duck_volume')
        ws.send(JSON.stringify(playgroundOpened(e,{omniduplex_semantic_interrupt:true})))
      }
    })
  })
  await page.goto('/playground')
  await page.getByRole('tab',{name:'会话参数'}).click()
  await expect(page.getByRole('button',{name:'调整',exact:true})).toBeDisabled()
  await page.getByRole('tab',{name:'客户端设置'}).click()
  const slider=page.getByRole('slider',{name:'降低音量至'})
  await expect(slider).toHaveAttribute('aria-valuenow','30')
  await slider.press('ArrowRight')
  await expect(slider).toHaveAttribute('aria-valuenow','31')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  await expect(slider).toHaveAttribute('aria-disabled','true')
  await expect.poll(()=>outbound).toContain('input_audio_buffer.append')
  const gains=()=>page.evaluate(()=> (window as unknown as {inheritedGainChanges:number[]}).inheritedGainChanges)
  send({type:'response.created',response:{id:'old-response'}})
  send({type:'response.output_audio.delta',response_id:'old-response',delta:Buffer.alloc(96_000).toString('base64')})
  send({type:'input_audio_buffer.speech_started',item_id:'overlap-input'})
  send({type:'input_audio_buffer.speech_stopped',item_id:'overlap-input'})
  await expect.poll(gains).toContain(.31)
  send({type:'overlap.decision',reason:'semantic_interrupt_restore',metadata:{input_item_id:'overlap-input',response_id:'old-response'}})
  await expect.poll(gains).toContain(1)
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})

test('能力未确认时应用不能新选语义打断，保留原两选项',async({page})=>{
  const app={id:'unavailable',name:'未配置',version:1,model:'cascade',enabled:true}
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/unavailable/defaults',r=>r.fulfill({json:{
    version:1,model:'cascade',defaults:{allow_override:true},inherits_override:true,
    service_defaults:{overlap_policy:'listen_only',allow_override:true},stage_defaults:{},semantic_interrupt_supported:false,
  }}))
  await modelSchema(page)
  await page.goto('/apps/unavailable/defaults')
  await page.getByRole('combobox',{name:'打断策略'}).press('ArrowDown')
  await expect(page.getByRole('option',{name:'立即打断',exact:true})).toBeVisible()
  await expect(page.getByRole('option',{name:'播放期间聆听',exact:true})).toBeVisible()
  await expect(page.getByRole('option',{name:'语义打断',exact:true})).toHaveCount(0)
})
