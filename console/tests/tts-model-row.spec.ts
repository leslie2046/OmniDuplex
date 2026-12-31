import {expect,test,type Page} from '@playwright/test'
import {modelSchema} from './config-fixture'
import type {Schema} from '../src/api-contract'

const first:Schema['TTSChoice']={id:'binding_a',provider_name:'演示供应商 A',model_id:'voice-model',alias:'voice-model',
  default_voice:'a_voice',voices:[{id:'a_voice',name:'音色 A',preset:true,default:true,references:0}],
  parameters:{volume:{label:'音量',type:'number',exclusive_min:false,default:1.2,min:0.1,max:2}}}
const second:Schema['TTSChoice']={...first,id:'binding_b',provider_name:'演示供应商 B',
  default_voice:'b_voice',voices:[{id:'b_voice',name:'音色 B',preset:true,default:true,references:0}],
  parameters:{volume:{...first.parameters.volume,default:0.8}}}
const before={allow_override:true,tts_speaker:'Ryan',tts_instruct:'本地提示词已保存'}
const initial={id:'demo',name:'语音示例',owner_id:2,creator:'fixture',enabled:true,model:'cascade',
  version:1,active_keys:0,tts_model_id:first.id,tts_parameters:{voice:'a_voice',volume:1.65}}

async function fixture(page:Page,{status=200,choices=[first,second]}:{status?:number;choices?:Schema['TTSChoice'][]}={}){
  let app:{asr_model_id?:string|null}&typeof initial={...initial}
  let defaults={...before}
  const patches:Schema['Configuration'][]=[]
  await modelSchema(page)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:1,name:'普通成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/available-api-asr-models',r=>r.fulfill({json:[]}))
  await page.route('**/api/me/apps/available-api-tts-models*',r=>{
    expect(new URL(r.request().url()).searchParams.get('app_id')).toBe(app.tts_model_id?'demo':null)
    return r.fulfill({status,json:status===200?choices:{detail:'fixture'}})
  })
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:app.version,model:app.model,
    defaults,service_defaults:{tts_speaker:'Vivian',tts_instruct:'服务提示词'}}}))
  await page.route('**/api/me/apps/demo/configuration',r=>{
    expect(r.request().method()).toBe('PATCH')
    expect(r.request().headers()['x-csrf-token']).toBe('fixture')
    const patch=r.request().postDataJSON() as Schema['Configuration']
    patches.push(patch)
    app={...app,version:app.version+1,asr_model_id:patch.asr_model_id,tts_model_id:patch.tts_model_id!,
      tts_parameters:patch.tts_parameters as typeof initial.tts_parameters}
    defaults=patch.defaults as typeof before
    return r.fulfill({json:app})
  })
  return {patches,restore:()=>{status=200}}
}

async function selectModel(page:Page,label:string){
  const picker=page.getByRole('combobox',{name:'TTS 模型',exact:true})
  await picker.press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible').getByText(label,{exact:true}).click()
}

async function save(page:Page){
  await page.getByRole('button',{name:'保存配置',exact:true}).click()
  await page.getByRole('dialog',{name:'保存应用配置'}).getByRole('button',{name:'确认保存'}).click()
  await expect(page.getByRole('button',{name:'保存配置',exact:true})).toHaveCount(0)
}

for(const [width,theme] of [[1440,'light'],[390,'dark']] as const){
  test('TTS 行内选择绑定，弹窗参数隔离并按既有草稿时机保存 · '+width+' '+theme, async({page},info)=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    const {patches}=await fixture(page)
    await page.goto('/apps/demo/model')
    const settings=page.getByRole('button',{name:'配置语音合成',exact:true})
    const modal=page.getByRole('dialog',{name:'配置语音合成'})
    const ttsRow=settings.locator('..')
    await expect(ttsRow).toContainText('演示供应商 A / voice-model')
    await expect(ttsRow.getByRole('combobox',{name:'TTS 模型',exact:true})).toBeVisible()
    await settings.click()
    await expect(modal.getByRole('combobox',{name:'TTS 模型',exact:true})).toHaveCount(0)
    await expect(modal.getByRole('spinbutton',{name:'音量',exact:true})).toHaveValue('1.65')
    await modal.getByRole('spinbutton',{name:'音量',exact:true}).fill('1.73')
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
    await settings.click()
    await expect(modal.getByRole('spinbutton',{name:'音量',exact:true})).toHaveValue('1.65')
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
    await selectModel(page,'演示供应商 B / voice-model')
    await expect(page.getByRole('button',{name:'保存配置',exact:true})).toBeVisible()
    await settings.click()
    await expect(modal.getByRole('switch',{name:'自定义音量'})).not.toBeChecked()
    await expect(modal.getByRole('spinbutton',{name:'音量',exact:true})).toHaveValue('0.8')
    await expect(modal.getByRole('combobox',{name:'音色',exact:true})).toBeDisabled()
    await expect(modal).toContainText('音色 B')
    await expect(modal).not.toContainText('音色 A')
    await page.screenshot({path:info.outputPath('tts-picker-parameters-'+width+'-'+theme+'.png')})
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
    await page.getByRole('button',{name:'撤销修改',exact:true}).click()
    await expect(ttsRow).toContainText('演示供应商 A / voice-model')
    await settings.click()
    await expect(modal.getByRole('spinbutton',{name:'音量',exact:true})).toHaveValue('1.65')
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
    expect(patches).toHaveLength(0)
    await selectModel(page,'演示供应商 B / voice-model')
    await save(page)
    expect(patches[0]).toMatchObject({tts_model_id:'binding_b',tts_parameters:{},defaults:before})
    expect(Object.keys(patches[0].tts_parameters??{})).toEqual([])
    await settings.click()
    await modal.getByRole('switch',{name:'自定义音量'}).click()
    await modal.getByRole('spinbutton',{name:'音量',exact:true}).fill('1.12')
    await modal.getByRole('button',{name:/^确\s*定$/}).click()
    await expect(modal).toBeHidden()
    expect(patches).toHaveLength(1)
    await save(page)
    expect(patches[1]).toMatchObject({tts_model_id:'binding_b',tts_parameters:{volume:1.12}})
    await selectModel(page,'本地TTS/型号未上报')
    await settings.click()
    await expect(modal.getByRole('combobox',{name:'发音人'})).toBeVisible()
    await expect(modal.getByRole('textbox',{name:'合成提示词'})).toHaveValue(before.tts_instruct)
    await expect(modal.getByRole('spinbutton',{name:'音量',exact:true})).toHaveCount(0)
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
    await save(page)
    expect(patches[2]).toMatchObject({tts_model_id:null,tts_parameters:{},defaults:before})
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  })
}

test('目录读取失败与绑定缺失不回退本地，设置不开放且可精确换绑',async({page})=>{
  const {patches,restore}=await fixture(page,{status:403,choices:[second]})
  await page.goto('/apps/demo/model')
  const settings=page.getByRole('button',{name:'配置语音合成',exact:true})
  const row=settings.locator('..')
  await expect(row).toContainText('无法读取当前绑定')
  await expect(settings).toBeDisabled()
  await expect(page.getByText('无法读取云端 TTS 模型目录，原绑定不会自动改为本地。')).toBeVisible()
  expect(patches).toHaveLength(0)
  restore()
  await page.getByRole('button',{name:'重试读取 TTS 模型目录',exact:true}).click()
  await expect(row).toContainText('当前绑定不可用')
  await expect(settings).toBeDisabled()
  await expect(page.getByText('当前绑定不可用，请重新选择可用模型。')).toBeVisible()
  expect(patches).toHaveLength(0)
  await selectModel(page,'演示供应商 B / voice-model')
  await expect(settings).toBeEnabled()
  await save(page)
  expect(patches[0]).toMatchObject({tts_model_id:'binding_b',tts_parameters:{}})
})

test('流水线模型行尾标签准确，ASR/JUDGE 和双选择器保持原行为',async({page})=>{
  await page.setViewportSize({width:1440,height:920})
  await fixture(page)
  await page.goto('/apps/demo/model')
  const picks=page.locator('.cfgPipeline .cfgPick')
  await expect(picks.locator('.ant-tag')).toHaveText(['ASR','JUDGE','LLM','TTS'])
  await expect(picks.getByText('CHAT',{exact:true})).toHaveCount(0)
  const llm=picks.filter({has:page.getByRole('combobox',{name:'语言模型（LLM）'})})
  const tts=picks.filter({has:page.getByRole('combobox',{name:'TTS 模型',exact:true})})
  await expect(llm.getByText('LLM',{exact:true})).toBeVisible()
  await expect(tts.getByText('TTS',{exact:true})).toBeVisible()
  await expect(llm.getByRole('button',{name:'设置语言模型参数'})).toBeEnabled()
  await expect(tts.getByRole('button',{name:'配置语音合成'})).toBeEnabled()
  const [a,b]=await Promise.all([
    llm.getByText('LLM',{exact:true}).boundingBox(),tts.getByText('TTS',{exact:true}).boundingBox()
  ])
  expect(Math.abs((a!.x+a!.width)-(b!.x+b!.width))).toBeLessThanOrEqual(2)
  await page.setViewportSize({width:390,height:844})
  await expect(tts.getByText('TTS',{exact:true})).toBeHidden()
  await expect(tts.getByRole('combobox',{name:'TTS 模型',exact:true})).toBeVisible()
  await expect(tts.getByRole('button',{name:'配置语音合成'})).toBeVisible()
})

for(const width of [1440,390]){
  test('千问 AI 平台 Audio 4 · ASR 与 TTS 覆盖保存回读 · '+width,async({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    const tts={...second,provider_name:'千问',model_id:'qwen-audio-4-tts',alias:'qwen-audio-4-tts',
      default_voice:'longanhuan_v4',voices:[{id:'longanhuan_v4',name:'龙安欢',preset:true,default:true,references:0}],
      parameters:{instructions:{type:'string',label:'语音合成提示词',default:'',max_length:100,han_weight:2,exclusive_min:false}}}
    const {patches}=await fixture(page,{choices:[first,tts]})
    const label='识别断句静音（ms）'
    const model='qwen-audio-4-asr-streaming'
    await page.route('**/api/me/apps/available-api-asr-models',r=>r.fulfill({json:[
      {id:'asr_audio4',provider_name:'千问',model_id:model,alias:model,profile:{
        features:[],parameters:[],model_properties:{asr_mode:'streaming'},
        asr_parameters:[{name:'max_sentence_silence',type:'int',label:{zh_Hans:label},min:200,max:6000,step:1,default:800},
          {name:'keep_dialect',type:'boolean',label:{zh_Hans:'保留方言'},default:false}]}}
    ]}))
    await page.goto('/apps/demo/model')
    await page.getByRole('combobox',{name:'语音识别（ASR）'}).press('ArrowDown')
    await page.locator('.ant-select-dropdown:visible').getByText('千问 / '+model,{exact:true}).click()
    await expect(page.locator('.cfgPipeline').getByText('STREAM-ASR').filter({visible:true})).toBeVisible()
    const asrButton=page.getByRole('button',{name:'设置语音识别参数'})
    await asrButton.click()
    const modal=page.getByRole('dialog')
    const ok=modal.getByRole('button',{name:/^确\s*定$/})
    await modal.getByRole('switch',{name:'自定义'+label}).click()
    const silence=modal.getByRole('spinbutton',{name:label})
    await silence.fill('199')
    await expect(ok).toBeDisabled()
    await silence.fill('500')
    await modal.getByRole('switch',{name:'自定义保留方言'}).click()
    await ok.click()
    const picker=page.getByRole('combobox',{name:'TTS 模型',exact:true})
    await expect(modal).toBeHidden()
    await picker.evaluate(node=>node.scrollIntoView({block:'center'}))
    await selectModel(page,'千问 / qwen-audio-4-tts')
    await expect(page.locator('.cfgPipeline')).toContainText('千问 / qwen-audio-4-tts')
    const ttsButton=page.getByRole('button',{name:'配置语音合成'})
    await ttsButton.click()
    await modal.getByRole('switch',{name:'自定义语音合成提示词'}).click()
    const instruction=modal.getByRole('textbox',{name:'语音合成提示词'})
    await instruction.fill('音'.repeat(51))
    await expect(ok).toBeDisabled()
    await instruction.fill('自然播报')
    await ok.click()
    await save(page)
    expect(patches[0]).toMatchObject({asr_model_id:'asr_audio4',defaults:{asr_parameters:{keep_dialect:false,max_sentence_silence:500}},
      tts_model_id:tts.id,tts_parameters:{instructions:'自然播报'}})
    await page.reload()
    await asrButton.click()
    await expect(silence).toHaveValue('500')
    await ok.click()
    await ttsButton.click()
    await expect(instruction).toHaveValue('自然播报')
  })
}
