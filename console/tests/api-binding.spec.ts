import {modelSchema} from './config-fixture'
import { expect,test } from '@playwright/test'

test('全级联创建应用绑定模型并显示接入地址',async({page})=>{
  await modelSchema(page)
  await page.route('**/api/me/apps/app_demo/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults:{allow_override:true}}}))
  const apps:Record<string,unknown>[]=[]
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[
    {id:'pm_first',model_id:'qwen-demo',alias:'Qwen Demo',provider_name:'Internal',label:'由后端命名的 Qwen Demo',
      binding_id:'pm_first',binding_ids:['pm_first'],
      profile:{features:['工具调用'],parameters:['temperature'],overrides:{temperature:{label:'温度',min:0.01,max:1,step:0.01,default:0.7}},
       model_properties:{app_thinking:{mode:'toggle',adapter:'deepseek'}},
       llm_thinking_parameters:[{name:'enable_thinking',type:'boolean',label:{zh_Hans:'深度思考'},default:true},{name:'reasoning_effort',type:'string',label:{zh_Hans:'推理强度'},options:['high','max'],default:'high'}]}}
  ]}))
  await page.route('**/api/me/apps/available-api-asr-models',route=>route.fulfill({json:[
    {id:'pm_asr',model_id:'asr-demo',alias:'ASR Demo',provider_name:'Internal'}
  ]}))
  await page.route('**/api/me/apps',route=>{
    if(route.request().method()==='POST'){
      const data=route.request().postDataJSON()
      expect(data).toMatchObject({name:'API Demo',model:'cascade',provider_model_id:'pm_first',asr_model_id:'pm_asr'})
      const app={...data,id:'app_demo',version:1,enabled:true,active_keys:0}
      apps.push(app)
      return route.fulfill({status:201,json:app})
    }
    return route.fulfill({json:apps})
  })
  await page.goto('/apps/create')
  await expect(page.getByText('接入步骤',{exact:true})).toBeVisible()
  await expect(page.getByText(/默认使用本地 ASR|创建应用不会启动新的推理实例/)).toHaveCount(0)
  await page.getByRole('textbox',{name:'应用名称'}).fill('API Demo')
  await expect(page.getByText('选择模型',{exact:true})).toBeVisible()
  await expect(page.getByText(/本地LLM\//)).toHaveCount(0)
  await expect(page.getByRole('button',{name:'创建应用',exact:true})).toBeEnabled()
  // Ant Design renders the placeholder behind its actual readonly combobox.
  // Exercise the accessible keyboard interaction instead of clicking covered text.
  const external=page.getByRole('combobox',{name:'语言模型（LLM）',exact:true})
  await expect(external).toBeEnabled()
  await external.press('ArrowDown',{timeout:5000})
  await expect(external).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('由后端命名的 Qwen Demo',{exact:true}).click()
  await expect(external).toHaveAttribute('aria-expanded','false')
  const asr=page.getByRole('combobox',{name:'语音识别（ASR）',exact:true})
  await asr.press('ArrowDown')
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('Internal / asr-demo',{exact:true}).click()
  await expect(asr).toHaveAttribute('aria-expanded','false')
  await expect(page.getByText(/选择流式 ASR|选择远程 ASR/)).toHaveCount(0)
  await expect(page.getByRole('button',{name:'创建应用',exact:true})).toBeEnabled()
  await page.getByRole('button',{name:'创建应用',exact:true}).click()
  await expect(page).toHaveURL(/\/apps\/app_demo$/)
  await expect(page.getByText(/\/v1\/realtime\?model=cascade/)).toBeVisible()
  await page.getByRole('link',{name:'模型配置',exact:true}).click()
  await expect(page).toHaveURL(/\/apps\/app_demo\/model$/)
  await expect(page.getByText(/流式 ASR 在发声期间|远程 ASR 会向供应商/)).toHaveCount(0)
  await expect(page.getByText('由后端命名的 Qwen Demo',{exact:true}).first()).toBeVisible()
  await expect(page.getByText('Internal / asr-demo',{exact:true}).first()).toBeVisible()
  await expect(page.getByRole('button',{name:'保存配置'})).toHaveCount(0)
  await page.getByRole("button",{name:"设置语言模型参数"}).click()
  await expect(page.getByText("工具调用",{exact:true})).toBeVisible()
  await expect(page.getByText("模型参考 0.7 · 0.01 – 1",{exact:true})).toBeVisible()
  await expect(page.getByRole("switch",{name:"自定义最大输出 Token"})).toHaveCount(0)
  const dialog=page.getByRole('dialog')
  const mode=dialog.getByRole('switch',{name:'自定义深度思考'})
  const effort=dialog.getByRole('switch',{name:'自定义推理强度'})
  await expect(mode).not.toBeChecked()
  await expect(dialog.getByRole('combobox',{name:'深度思考'})).toBeDisabled()
  await effort.click({timeout:5000})
  await expect(effort).toBeChecked()
  await mode.click({timeout:5000})
  const thinkingChoice=dialog.getByRole('combobox',{name:'深度思考',exact:true})
  await expect(thinkingChoice).toBeEnabled()
  await thinkingChoice.press('ArrowDown',{timeout:5000})
  await expect(thinkingChoice).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'关闭',exact:true}).click({timeout:5000})
  await expect(thinkingChoice).toHaveAttribute('aria-expanded','false')
  await expect(mode).toBeChecked()
  await expect(effort).toBeChecked()
  await expect(effort).toBeEnabled()
  await expect(dialog.getByRole('button',{name:/^确\s*定$/})).toBeDisabled()
  await effort.click({timeout:5000})
  await expect(effort).not.toBeChecked()
  await expect(effort).toBeDisabled()
  await dialog.getByRole('button',{name:/^确\s*定$/}).click()
  await page.getByRole('button',{name:'设置语言模型参数'}).click({timeout:5000})
  await expect(mode).toBeChecked()
  await expect(dialog.locator('.ant-select-selection-item[title="关闭"]')).toBeVisible()
  await mode.click({timeout:5000})
  await expect(mode).not.toBeChecked()
  await expect(effort).toBeEnabled()

})

test('LLM 目录读取失败可重试，失效旧绑定使用后端选项修复',async({page})=>{
  await modelSchema(page)
  let failed=true
  let app={id:'app_old',name:'旧应用',model:'cascade',version:1,enabled:true,active_keys:0,provider_model_id:'retired'}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app]}))
  await page.route('**/api/me/apps/available-api-asr-models',route=>route.fulfill({json:[]}))
  await page.route('**/api/me/apps/available-api-models',route=>failed?route.fulfill({status:503,json:{}}):route.fulfill({json:[
    {id:'pm_current',label:'后端可用选项',model_id:'current',provider_name:'测试供应商',alias:'current',
      binding_id:'pm_current',binding_ids:['pm_current'],profile:{features:[],parameters:[]}}
  ]}))
  await page.route('**/api/me/apps/app_old',route=>{
    expect(route.request().method()).toBe('PATCH')
    expect(route.request().postDataJSON()).toMatchObject({provider_model_id:'pm_current',version:1})
    app={...app,provider_model_id:'pm_current',version:2}
    return route.fulfill({json:app})
  })

  await page.goto('/apps/app_old')
  await expect(page.getByText('模型目录读取失败',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'管理',exact:true}).click()
  await page.getByRole('button',{name:'编辑应用',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'编辑应用'})
  const llm=dialog.getByRole('combobox',{name:'语言模型（LLM）'})
  await expect(llm).toBeDisabled()
  failed=false
  await dialog.getByRole('button',{name:/重\s*试/}).click()
  await expect(dialog.getByText('原绑定已不可用，请重新选择。')).toBeVisible()
  await expect(dialog.getByRole('button',{name:'编辑应用'})).toBeDisabled()
  await dialog.locator('.ant-select').filter({has:page.getByRole('combobox',{name:'语言模型（LLM）'})}).locator('.ant-select-selector').click({timeout:5000})
  await expect(llm).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').getByText('后端可用选项',{exact:true}).click()
  await dialog.getByRole('button',{name:'编辑应用'}).click()
  await expect(page.getByRole('dialog',{name:'编辑应用'})).toHaveCount(0)
  await expect(page.getByRole('main').getByText('后端可用选项',{exact:true})).toBeVisible()
  await expect(page.getByText(/本地LLM\//)).toHaveCount(0)
})


for(const providerEnabled of [false,true])test(`DeepSeek 按实际思考模式控制采样，保留冲突参数待手动取消 · ${providerEnabled}`,async({page})=>{
  await modelSchema(page)
  const temperature={label:'温度',min:0.01,max:1,step:.01,default:.7}
  let app={id:'app_demo',name:'DeepSeek 测试',model:'cascade',version:1,enabled:true,active_keys:0,provider_model_id:'pm_first'}
  const defaults={allow_override:true,...(providerEnabled?{}:{temperature:.5})}
  await page.route('**/api/me',route=>route.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',route=>route.fulfill({json:[app]}))
  await page.route('**/api/me/apps/app_demo/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults}}))
  await page.route('**/api/me/apps/available-api-asr-models',route=>route.fulfill({json:[]}))
  await page.route('**/api/me/apps/available-api-models',route=>route.fulfill({json:[{
    id:'pm_first',model_id:'deepseek-demo',provider_name:'DeepSeek',label:'DeepSeek Demo',binding_id:'pm_first',binding_ids:['pm_first'],
    profile:{features:[],parameters:providerEnabled?[]:['temperature'],overrides:providerEnabled?{}:{temperature},
      model_properties:{app_thinking:{mode:'toggle',adapter:'deepseek'}},
      llm_thinking_sampling:{disabled:{parameters:['temperature'],overrides:{temperature}},enabled:{parameters:[],overrides:{}}},
      llm_thinking_parameters:[{name:'enable_thinking',type:'boolean',default:providerEnabled,label:{zh_Hans:'深度思考'}}]}
  }]}))
  await page.goto('/apps/app_demo/model')
  await page.getByRole('button',{name:'设置语言模型参数'}).click({timeout:5000})
  const dialog=page.getByRole('dialog')
  const temp=dialog.getByRole('switch',{name:'自定义温度',exact:true})
  const toggle=dialog.getByRole('switch',{name:'自定义深度思考'})
  if(providerEnabled)await expect(temp).toHaveCount(0)
  else await expect(temp).toBeChecked()
  await toggle.click({timeout:5000})
  const thinkingChoice=dialog.getByRole('combobox',{name:'深度思考',exact:true})
  await expect(thinkingChoice).toBeEnabled()
  await thinkingChoice.press('ArrowDown',{timeout:5000})
  await expect(thinkingChoice).toHaveAttribute('aria-expanded','true')
  await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:providerEnabled?'关闭':'开启',exact:true}).click({timeout:5000})
  await expect(thinkingChoice).toHaveAttribute('aria-expanded','false')
  if(providerEnabled){
    await expect(temp).not.toBeChecked()
    await temp.click({timeout:5000})
    await dialog.getByRole('spinbutton',{name:'温度',exact:true}).fill('.5')
  }else{
    await expect(temp).toBeChecked()
    await expect(dialog.getByText(/0.5 · 不支持/)).toBeVisible()
    await expect(dialog.getByRole('button',{name:/^确\s*定$/})).toBeDisabled()
    await temp.click({timeout:5000})
    await expect(temp).toHaveCount(0)
  }
  await expect(dialog.getByRole('button',{name:/^确\s*定$/})).toBeEnabled()
  await dialog.getByRole('button',{name:/^确\s*定$/}).click()
  await page.getByRole('button',{name:'设置语言模型参数'}).click({timeout:5000})
  if(providerEnabled)await expect(dialog.getByRole('spinbutton',{name:'温度',exact:true})).toHaveValue('0.5')
  else await expect(temp).toHaveCount(0)
})
