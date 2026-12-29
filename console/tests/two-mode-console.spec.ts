import {expect,test} from '@playwright/test'
import {modelSchema} from './config-fixture'

test('应用和推理服务仅提供全级联与端到端两种推理模式',async({page})=>{
  const user={id:1,name:'演示管理员',role:'admin',status:'active'}
  const apps=[
    {id:'cascade',name:'级联语音助手',owner_id:1,model:'cascade',enabled:true,version:1,active_keys:1},
    {id:'native',name:'端到端语音助手',owner_id:1,model:'minicpm-o',enabled:true,version:1,active_keys:1},
  ]
  const service=(id:string)=>({id,configured:true,gateway_supported:true,native_model:id,health:'healthy',bound_apps:1,enabled_apps:1,active_sessions:0,avg_ttfa_ms:null,p95_ttfa_ms:null,ttfa_samples:0,failed_responses:0,measured_responses:0})
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:apps}))
  await page.route('**/api/me/apps/available-api*-models*',r=>r.fulfill({json:[]}))
  await modelSchema(page)
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),services:[service('cascade'),service('minicpm-o')]}}))
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:new Date().toISOString(),monitors:[]}}))
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.goto('/apps/create')
  await page.locator('.ant-select[aria-label="推理模式"]').getByText('全级联',{exact:true}).click({timeout:5000})
  const modes=page.locator('.ant-select-dropdown:visible .ant-select-item-option')
  await expect(modes).toHaveText(['全级联','端到端'])
  await modes.filter({hasText:'端到端'}).click()
  await expect(page.getByLabel('语言模型（LLM）')).toHaveCount(0)
  await expect(page.getByLabel('语音识别（ASR）')).toHaveCount(0)
  await page.goto('/services')
  await expect(page.locator('.inferenceGrid section').getByRole('heading',{level:2})).toHaveText(['全级联','端到端'])
  await page.setViewportSize({width:390,height:844})
  await page.getByLabel('切换主题').click()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
})
