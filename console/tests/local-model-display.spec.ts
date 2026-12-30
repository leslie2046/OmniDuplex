import {expect,test,type Page} from '@playwright/test'
import {modelSchema} from './config-fixture'

const localApp={id:'mixed',name:'语音组合',enabled:true,model:'cascade',version:3,active_keys:1,
  provider_model_id:null,asr_model_id:'pm_internal_asr',tts_model_id:null,owner_id:1}
const catalog={cascade:{local:{asr:'Local/Local-ASR',llm:'Local/Local-LLM',tts:'Local/Local-TTS',judge:'Local/Local-Judge'},
  managed:{asr:'Qwen/Managed-ASR',llm:'Qwen/Managed-LLM',tts:'Qwen/Managed-TTS',judge:'Qwen/Managed-Judge'}}}

async function appFixture(page:Page,inventory:unknown=catalog){
  await modelSchema(page)
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'demo',user:{id:1,name:'用户',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[localApp]}))
  await page.route('**/api/me/apps/local-models',r=>r.fulfill({json:inventory}))
  await page.route('**/api/me/apps/mixed/defaults',r=>r.fulfill({json:{version:3,model:'cascade',defaults:{allow_override:true},
    inherits_override:true,service_defaults:{allow_override:true},stage_defaults:{judge:{temperature:0}}}}))
  await page.route('**/api/me/apps/mixed/mcp',r=>r.fulfill({json:{tools:[],version:3}}))
  await page.route('**/api/me/apps/available-api-models',r=>r.fulfill({json:[
    {id:'default-llm',label:'本地 LLM · 服务端默认路由',alias:'本地 LLM',model_id:'local',provider_name:'本地推理',binding_id:null,binding_ids:[null],default_for_api_speech:false},
    {id:'local-llm',label:'本地 LLM · 托管实例',alias:'本地 LLM',model_id:'local',provider_name:'本地推理',binding_id:'local-llm',binding_ids:['local-llm'],default_for_api_speech:true,profile:{features:[],parameters:[]}}
  ]}))
  await page.route('**/api/me/apps/available-api-asr-models',r=>r.fulfill({json:[
    {id:'pm_internal_asr',model_id:'Qwen/Qwen3-ASR-1.7B',alias:'远程 ASR',provider_name:'硅基流动',profile:{features:[],parameters:[]}}
  ]}))
  await page.route('**/api/me/apps/available-api-tts-models*',r=>r.fulfill({json:[]}))
}

for(const width of [1440,390])test('Quick Access、三个模型选择器与 Playground 不冒充模型或泄露绑定 ID · '+width,async({page})=>{
  await page.setViewportSize({width,height:920})
  if(width===390)await page.addInitScript(()=>localStorage.setItem('od-theme','dark'))
  await appFixture(page)
  await page.goto('/apps/mixed')
  const info=page.getByRole('region',{name:'应用信息'})
  await expect(info).toContainText('本地LLM/Qwen/Managed-LLM')
  await expect(info).toContainText('硅基流动 / Qwen/Qwen3-ASR-1.7B')
  await expect(info).toContainText('本地TTS/Qwen/Managed-TTS')
  await expect(info).not.toContainText('pm_internal_asr')
  await page.getByRole('link',{name:'模型配置',exact:true}).click()
  const models=page.locator('.cfgPipeline')
  await expect(models).toContainText('本地Judge/Qwen/Managed-Judge')
  const asr=page.getByRole('combobox',{name:'语音识别（ASR）'})
  await asr.press('ArrowDown')
  await expect(page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText(/本地ASR\/Local-ASR/)).toBeVisible()
  await asr.press('Escape')
  const tts=page.getByRole('combobox',{name:'TTS 模型'})
  await tts.press('ArrowDown')
  await expect(page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText(/本地TTS\/Qwen\/Managed-TTS/)).toBeVisible()
  await tts.press('Escape')
  const llm=page.getByRole('combobox',{name:'语言模型（LLM）'})
  await llm.press('ArrowDown')
  await expect(page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText(/本地LLM\/Qwen\/Managed-LLM · 托管实例/)).toBeVisible()
  await llm.press('Escape')
  await page.goto('/playground/mixed')
  await page.getByRole('tab',{name:'模型配置'}).click()
  const model=page.getByRole('tabpanel',{name:'模型配置'})
  await expect(model).toContainText('本地TTS/Qwen/Managed-TTS')
  await expect(model).toContainText('本地LLM/Qwen/Managed-LLM')
  await expect(model).toContainText('硅基流动 / Qwen/Qwen3-ASR-1.7B')
  await expect(model).toContainText('本地Judge/Qwen/Managed-Judge')
  await expect(model).not.toContainText('pm_internal_asr')
  await expect(model.getByRole('combobox')).toHaveCount(0)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
})

test('型号未上报不使用仓库默认猜测；历史展示连接快照而不是当前模型',async({page})=>{
  await appFixture(page,{cascade:{local:{},managed:{}}})
  const session={app_id:'mixed',app_name:'历史应用',source:'browser',status:'ended',model:'cascade',
    started_at:'2026-12-23T00:10:00Z',duration_seconds:5,can_read_messages:false}
  const params={asr:null,llm:'local',tts:null,speaker:null,temperature:null,max_tokens:null,detection:null,overlap:null,modalities:['audio','text']}
  await page.route('**/api/me/sessions/ses_old',r=>r.fulfill({json:{...session,id:'ses_old',parameters:params}}))
  await page.route('**/api/me/sessions/ses_new',r=>r.fulfill({json:{...session,id:'ses_new',
    parameters:{...params,model_names:{asr:'Qwen / ASR-at-connect',llm:'Vllm / Original-LLM',tts:'本地推理 / voice-original'}}}}))
  await page.route('**/api/me/sessions/*/responses?*',r=>r.fulfill({json:{items:[],total:0}}))
  await page.goto('/sessions/ses_new')
  await expect(page.locator('.sessionParameters:visible')).toContainText('本地ASR/Qwen/ASR-at-connect')
  await expect(page.locator('.sessionParameters:visible')).toContainText('本地LLM/Vllm/Original-LLM')
  await expect(page.locator('.sessionParameters:visible')).toContainText('本地TTS/voice-original')
  await page.goto('/sessions/ses_old')
  await expect(page.getByText('服务默认（型号未记录）',{exact:true}).filter({visible:true})).toHaveCount(3)
  await expect(page.locator('.sessionParameters:visible')).not.toContainText('Managed-')
})

test('全本地流水线四行显示真实型号，未上报时明确标记',async({page})=>{
  const inventory={cascade:{local:{asr:'Qwen/Qwen3-ASR-1.7B',judge:'Qwen/Qwen3.5-4B',
    llm:'Qwen/Qwen3.5-9B',tts:'Qwen/Qwen3-TTS'},managed:{}}}
  await appFixture(page,inventory)
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{...localApp,asr_model_id:null}]}))
  await page.goto('/apps/mixed/model')
  const models=page.locator('.cfgPipeline')
  for(const [label,id] of [
    ['本地ASR/Qwen3-ASR-1.7B','Qwen/Qwen3-ASR-1.7B'],
    ['本地Judge/Qwen3.5-4B','Qwen/Qwen3.5-4B'],
    ['本地LLM/Qwen3.5-9B','Qwen/Qwen3.5-9B'],
    ['本地TTS/Qwen3-TTS','Qwen/Qwen3-TTS'],
  ]){
    await expect(models.locator('[title="'+id+'"]').filter({hasText:label})).toBeVisible()
  }
  await page.route('**/api/me/apps/local-models',r=>r.fulfill({json:{cascade:{local:{},managed:{}}}}))
  await page.reload()
  for(const role of ['ASR','Judge','LLM','TTS'])
    await expect(models).toContainText('本地'+role+'/型号未上报')
  await expect(models).not.toContainText('Qwen3')
})

test('Playground 模型页按真实 API 绑定展示且不猜测未上报本地 Judge',async({page})=>{
  await appFixture(page,{cascade:{local:{},managed:{}}})
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{...localApp,provider_model_id:'pm_llm',tts_model_id:'pm_tts'}]}))
  await page.route('**/api/me/apps/available-api-models',r=>r.fulfill({json:[
    {id:'pm_llm',label:'硅基流动 / Qwen/Qwen3.5-9B',model_id:'Qwen/Qwen3.5-9B',provider_name:'硅基流动',binding_id:'pm_llm',binding_ids:['pm_llm'],profile:{features:[],parameters:[]}}
  ]}))
  await page.route('**/api/me/apps/available-api-tts-models*',r=>r.fulfill({json:[
    {id:'pm_tts',provider_name:'MiniMax',model_id:'MiniMax/speech-2.6-turbo',parameters:{},voices:[]}
  ]}))
  await page.goto('/playground/mixed')
  await page.getByRole('tab',{name:'模型配置'}).click()
  const model=page.getByRole('tabpanel',{name:'模型配置'})
  await expect(model).toContainText('硅基流动 / Qwen/Qwen3.5-9B')
  await expect(model).toContainText('MiniMax / speech-2.6-turbo')
  await expect(model).toContainText('本地Judge/型号未上报')
  await expect(model.getByRole('combobox')).toHaveCount(0)
  await expect(model).not.toContainText('pm_llm')
  await expect(model).not.toContainText('pm_tts')
  await expect(model).not.toContainText('MiniMax / MiniMax')
})

for(const size of ['0.6B','1.7B'])for(const configured of [false,true])test('本地 ASR 配置参考值及恢复默认 · '+size+' '+configured,async({page})=>{
  const inventory={cascade:{local:{asr:'Qwen/Qwen3-ASR-'+size},managed:{}}}
  await appFixture(page,inventory)
  await page.route('**/api/me/apps',r=>r.fulfill({json:[{...localApp,asr_model_id:null}]}))
  await page.route('**/api/me/apps/mixed/defaults',r=>r.fulfill({json:{version:3,model:'cascade',defaults:{allow_override:true},
    inherits_override:true,service_defaults:{allow_override:true},local_asr_options_supported:true,
    stage_defaults:configured?{asr:{temperature:0.3,max_tokens:512}}:{}}}))
  await page.goto('/apps/mixed/model')
  const settings=page.getByRole('button',{name:'设置语音识别参数'})
  await expect(settings).toBeEnabled()
  await settings.click()
  const dialog=page.getByRole('dialog')
  const temp=dialog.getByRole('spinbutton',{name:'温度',exact:true})
  const tokens=dialog.getByRole('spinbutton',{name:'最大输出 Token',exact:true})
  const toggle=dialog.getByRole('switch',{name:'自定义最大输出 Token',exact:true})
  await expect(temp).toHaveValue(configured?'0.3':'0')
  await expect(tokens).toHaveValue(configured?'512':'256')
  await expect(temp).toBeDisabled()
  await expect(tokens).toBeDisabled()
  await expect(toggle).not.toBeChecked()
  await toggle.click()
  await expect(tokens).toBeEnabled()
  await tokens.fill('128')
  await dialog.getByRole('button',{name:'恢复默认值'}).click()
  await expect(toggle).not.toBeChecked()
  await expect(tokens).toBeDisabled()
  await expect(tokens).toHaveValue(configured?'512':'256')
})
