import {expect,test} from '@playwright/test'
import {modelSchema} from './config-fixture'

for(const [width, supportsInstructions] of [[1440,false],[390,true]] as const){
  for(const surface of ['app','playground'] as const)test('本地TTS下拉选择不关闭覆盖开关 · '+surface+' · '+width+' · '+supportsInstructions,async({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    const app={id:'demo',name:'语音助手',enabled:true,model:'cascade',version:1,active_keys:0}
    await modelSchema(page,supportsInstructions)
    await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
    await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
    await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true},service_defaults:{allow_override:true,tts_speaker:'Ryan'},stage_defaults:{},inherits_override:true}}))
    await page.route('**/api/me/apps/demo/mcp',r=>r.fulfill({json:{executor_enabled:false,version:1,tools:[]}}))
    if(surface==='app'){
      await page.goto('/apps/demo/model')
      await page.getByRole('button',{name:'配置语音合成'}).click()
    }else{
      await page.goto('/playground/demo')
      await page.getByRole('tab',{name:'会话参数'}).click()
      await page.getByRole('button',{name:'调整',exact:true}).click()
      await page.getByRole('dialog').locator('summary').filter({hasText:'语音合成'}).click()
    }
    const dialog=page.getByRole('dialog')
    const toggle=dialog.getByRole('switch',{name:'自定义发音人',exact:true})
    const speaker=dialog.getByRole('combobox',{name:'发音人',exact:true})
    await expect(toggle).not.toBeChecked()
    await expect(speaker).toBeDisabled()
    await expect(speaker.locator('xpath=ancestor::div[contains(concat(" ",normalize-space(@class)," ")," ant-select ")][1]').getByTitle('Ryan',{exact:true})).toBeVisible()
    await toggle.click()
    await expect(toggle).toBeChecked()
    await expect(speaker).toBeEnabled()
    // The selected-value wrapper is not a native labelable input. Exercise the
    // user's pointer click, not just ArrowDown on the focused combobox.
    const select=speaker.locator('xpath=ancestor::div[contains(concat(" ",normalize-space(@class)," ")," ant-select ")][1]')
    await select.locator('.ant-select-selector').click()
    await expect(toggle).toBeChecked()
    await expect(speaker).toHaveAttribute('aria-expanded','true')
    await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'Serena',exact:true}).click()
    await expect(toggle).toBeChecked()
    await expect(speaker).toHaveAttribute('aria-expanded','false')
    await expect(select.getByTitle('Serena',{exact:true})).toBeVisible()
    await speaker.press('ArrowDown')
    await expect(speaker).toHaveAttribute('aria-expanded','true')
    await speaker.press('Escape')
    await expect(speaker).toHaveAttribute('aria-expanded','false')
    if(supportsInstructions){
      const styleToggle=dialog.getByRole('switch',{name:'自定义合成提示词',exact:true})
      const style=dialog.getByRole('combobox',{name:'语音风格',exact:true})
      await styleToggle.click()
      await expect(styleToggle).toBeChecked()
      const styleSelect=style.locator('xpath=ancestor::div[contains(concat(" ",normalize-space(@class)," ")," ant-select ")][1]')
      await styleSelect.locator('.ant-select-selector').click()
      await expect(styleToggle).toBeChecked()
      await expect(style).toHaveAttribute('aria-expanded','true')
      await page.locator('.ant-select-dropdown:visible').getByRole('option',{name:'专业客服',exact:true}).click()
      await expect(styleToggle).toBeChecked()
      await expect(dialog.getByRole('textbox',{name:'合成提示词',exact:true})).toHaveValue(/专业客服/)
    }else await expect(dialog.getByRole('combobox',{name:'语音风格',exact:true})).toHaveCount(0)
    await toggle.click()
    await expect(toggle).not.toBeChecked()
    await expect(speaker).toBeDisabled()
  })
}

for(const size of ['0.6B','1.7B','unknown'])for(const surface of ['app','playground'] as const)test('本地 TTS 默认值仅按已知型号展示、关闭覆盖不写值 · '+size+' '+surface,async({page})=>{
  const app={id:'demo',name:'语音助手',enabled:true,model:'cascade',version:1,active_keys:0}
  await modelSchema(page,size==='1.7B')
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/local-models',r=>r.fulfill({json:{cascade:{local:{tts:size==='unknown'?undefined:'Qwen/Qwen3-TTS-12Hz-'+size+'-CustomVoice'},managed:{}}}}))
  await page.route('**/api/me/apps/demo/defaults',r=>r.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true},service_defaults:{allow_override:true},stage_defaults:{},inherits_override:true}}))
  await page.route('**/api/me/apps/demo/mcp',r=>r.fulfill({json:{executor_enabled:false,version:1,tools:[]}}))
  if(surface==='app'){
    await page.goto('/apps/demo/model')
    await page.getByRole('button',{name:'配置语音合成'}).click()
  }else{
    await page.goto('/playground/demo')
    await page.getByRole('tab',{name:'会话参数'}).click()
    await page.getByRole('button',{name:'调整',exact:true}).click()
    await page.getByRole('dialog').locator('summary').filter({hasText:'语音合成'}).click()
  }
  const dialog=page.getByRole('dialog')
  const toggle=dialog.getByRole('switch',{name:'自定义发音人',exact:true})
  const speaker=dialog.getByRole('combobox',{name:'发音人',exact:true})
  const select=speaker.locator('xpath=ancestor::div[contains(concat(" ",normalize-space(@class)," ")," ant-select ")][1]')
  await expect(toggle).not.toBeChecked()
  await expect(speaker).toBeDisabled()
  if(size==='unknown')await expect(select).toContainText('使用服务默认发音人')
  else{
    await expect(select.getByTitle('Vivian',{exact:true})).toBeVisible()
    await toggle.click()
    await expect(toggle).toBeChecked()
    await expect(select.getByTitle('Vivian',{exact:true})).toBeVisible()
    await toggle.click()
    await expect(toggle).not.toBeChecked()
    await expect(select.getByTitle('Vivian',{exact:true})).toBeVisible()
  }
})
