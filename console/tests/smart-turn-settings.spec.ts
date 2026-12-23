import {expect,test,type Page} from '@playwright/test'
import type {Schema} from '../src/api-contract'

type Draft=Schema['Configuration']
type Params=Schema['SmartTurnParameters']
const p=(candidate_silence_ms:number,max_silence_ms:number,completion_threshold=.5):Params=>({candidate_silence_ms,max_silence_ms,completion_threshold})
const presets={fast:p(300,900),balanced:p(500,1500),patient:p(1000,3000)}
const legacyPresets={fast:p(300,2000),balanced:p(500,3000),patient:p(1500,8000)}
async function mock(page:Page,{mode='cascade',legacy=700,available=true,saved}:{
  mode?:'cascade'|'aura';legacy?:number|null;available?:boolean;saved?:Schema['SmartTurnOverride']
}={}){
  let app={id:'smart-turn',name:'轮次样本',enabled:true,model:mode,version:1,active_keys:0}
  let defaults:Schema['SessionDefaults']={smart_turn:saved,allow_override:false,...(legacy!=null?{silence_ms:legacy}:{})}
  const writes:Draft[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/smart-turn/defaults',r=>r.fulfill({json:{
    version:app.version,model:mode,defaults,stage_defaults:{},inherits_override:false,
    service_defaults:{vad_mode:'semantic_vad',silence_ms:500,allow_override:true},
    smart_turn_presets:available?presets:null,
    smart_turn_saved_parameters:defaults.smart_turn?(defaults.smart_turn.preset==='custom'?defaults.smart_turn.parameters:
      (!defaults.smart_turn.preset_version?legacyPresets:presets)[defaults.smart_turn.preset]):null,
    smart_turn_legacy:available&&defaults.silence_ms!=null?p(defaults.silence_ms,Math.max(3000,defaults.silence_ms)):null
  }}))
  await page.route('**/api/me/apps/smart-turn/configuration',r=>{
    const incoming=r.request().postDataJSON() as Draft
    writes.push(incoming)
    defaults=incoming.defaults
    app={...app,version:app.version+1}
    return r.fulfill({json:app})
  })
  return writes
}
async function pick(page:Page,field:string,label:string){
  const trigger=page.getByRole('combobox',{name:field,exact:true})
  if(await trigger.getAttribute('aria-expanded')!=='true')await trigger.press('ArrowDown')
  await expect(trigger).toHaveAttribute('aria-expanded','true')
  const menu=page.getByRole('listbox')
  const option=menu.getByRole('option',{name:label,exact:true})
  const id=await option.getAttribute('id')
  expect(id).toBeTruthy()
  const enabledIds=await menu.getByRole('option').evaluateAll(nodes=>
    nodes.filter(node=>node.getAttribute('aria-disabled')!=='true').map(node=>node.id))
  const selected=menu.getByRole('option',{selected:true})
  // rc-select first opens on the first option, then asynchronously highlights
  // the saved option. Wait for that state before deciding which arrows to send.
  const selectedId=await selected.count()?await selected.getAttribute('id'):null
  if(selectedId)await expect(trigger).toHaveAttribute('aria-activedescendant',selectedId)
  const target=enabledIds.indexOf(id!)
  expect(target).toBeGreaterThanOrEqual(0)
  // With no selected value (including an older preset placeholder), rc-select
  // may retain the last active index. In that case, use the actual focus.
  let current=-1
  await expect.poll(async()=>{
    current=enabledIds.indexOf(await trigger.getAttribute('aria-activedescendant')??'')
    return current
  }).toBeGreaterThanOrEqual(0)
  while(current!==target){
    const offset=current<target?1:-1
    await trigger.press(offset===1?'ArrowDown':'ArrowUp')
    current+=offset
    await expect(trigger).toHaveAttribute('aria-activedescendant',enabledIds[current])
  }
  await expect(trigger).toHaveAttribute('aria-activedescendant',id!)
  await trigger.press('Enter')
  await expect(trigger).toHaveAttribute('aria-expanded','false')
}
async function confirm(page:Page){
  await page.getByRole('button',{name:'保存配置',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'保存应用配置'})
  await expect(dialog.getByText(/当前连接会断开/)).toBeVisible()
  await dialog.getByRole('button',{name:'确认保存'}).click()
  await expect(dialog).toHaveCount(0)
}
const first=(page:Page)=>page.getByRole('spinbutton',{name:/首次静音阈值/})
const maximum=(page:Page)=>page.getByRole('spinbutton',{name:/最大静音等待/})
const probability=(page:Page)=>page.getByRole('spinbutton',{name:/完成概率阈值/})
async function showParameters(page:Page){
  const summary=page.getByText('轮次判停参数',{exact:true})
  if(!await first(page).isVisible())await summary.press('Enter')
  await expect(first(page)).toBeVisible()
}
async function expectParameters(page:Page,values:[string,string,string]){
  await showParameters(page)
  await expect(first(page)).toHaveValue(values[0])
  await expect(maximum(page)).toHaveValue(values[1])
  await expect(probability(page)).toHaveValue(values[2])
}
const presetLabel=(page:Page,title:string)=>page.locator('.ant-select-selection-item').filter({hasText:new RegExp('^'+title+'$')})


test('不提供沿用当前选项，已有静音及锁保留，保存无关字段不写 Smart Turn',async({page})=>{
  const writes=await mock(page)
  await page.goto('/apps/smart-turn/defaults')
  await expect(page.getByRole('switch',{name:'Smart Turn',exact:true})).toHaveCount(0)
  await expect(page.getByText('未设置档位',{exact:true})).toBeVisible()
  const picker=page.getByRole('combobox',{name:'轮次判停档位'})
  await picker.press('ArrowDown')
  await expect(page.getByRole('option',{name:'沿用当前',exact:true})).toHaveCount(0)
  await expect(page.getByRole('option')).toHaveText(['更快','均衡','更耐心','自定义'])
  await picker.press('Escape')
  await expect(page.locator('[aria-label="当前轮次参数"]')).toHaveCount(0)
  await expectParameters(page,['700','3000','0.5'])
  await page.getByRole('textbox',{name:'系统提示词',exact:true}).fill('合成测试提示')
  await confirm(page)
  expect(writes).toHaveLength(1)
  expect(writes[0].defaults).toMatchObject({silence_ms:700,allow_override:false,instructions:'合成测试提示'})
  expect(writes[0].defaults).not.toHaveProperty('smart_turn')
})

for(const width of [1280,800])test(`语义VAD 自定义校验、切换 VAD 保留草稿、保存重载和撤销 ${width}`,async({page})=>{
  await page.setViewportSize({width,height:720})
  const writes=await mock(page)
  await page.goto('/apps/smart-turn/defaults')
  await page.getByRole('combobox',{name:'轮次检测',exact:true}).press('ArrowDown')
  await expect(page.getByRole('option',{name:'语义VAD',exact:true})).toBeVisible()
  await expect(page.getByRole('option',{name:'VAD',exact:true})).toBeVisible()
  await pick(page,'轮次检测','语义VAD')
  await pick(page,'轮次判停档位','更快')
  await expectParameters(page,['300','900','0.5'])
  await pick(page,'轮次判停档位','均衡')
  await expectParameters(page,['500','1500','0.5'])
  await pick(page,'轮次判停档位','更耐心')
  await expectParameters(page,['1000','3000','0.5'])
  await first(page).fill('1000')
  await expect(presetLabel(page,'更耐心')).toBeVisible()
  await first(page).fill('650')
  await expect(presetLabel(page,'自定义')).toBeVisible()
  await expectParameters(page,['650','3000','0.5'])
  await maximum(page).fill('400')
  await expect(page.getByRole('alert').filter({hasText:/最大静音等待不能小于/})).toBeVisible()
  await expect(page.getByRole('button',{name:'保存配置',exact:true})).toBeDisabled()
  await page.getByRole('spinbutton',{name:/最大静音等待/}).fill('4200')
  await page.getByRole('spinbutton',{name:/完成概率阈值/}).fill('0.68')
  await pick(page,'轮次检测','VAD')
  await expect(page.getByRole('combobox',{name:'轮次判停档位'})).toHaveCount(0)
  await expect(page.getByRole('spinbutton',{name:/结束静音时长/})).toHaveValue('700')
  await pick(page,'轮次检测','语义VAD')
  await expectParameters(page,['650','4200','0.68'])
  await confirm(page)
  expect(writes[0].defaults.smart_turn).toEqual({preset:'custom',parameters:p(650,4200,.68)})
  expect(writes[0].defaults.silence_ms).toBe(700)
  await page.reload()
  await expectParameters(page,['650','4200','0.68'])
  await pick(page,'轮次判停档位','更快')
  await expect(presetLabel(page,'更快')).toBeVisible()
  await expectParameters(page,['300','900','0.5'])
  await page.getByRole('button',{name:'撤销修改'}).click()
  await expectParameters(page,['650','4200','0.68'])
  await page.getByRole('button',{name:'恢复默认值',exact:true}).click()
  await confirm(page)
  expect(writes[1].defaults).not.toHaveProperty('smart_turn')
  await expect(page.getByText('未设置档位',{exact:true})).toBeVisible()
})

for(const mode of ['cascade','aura'] as const)test('未知能力不写入 Smart Turn：'+mode,async({page})=>{
  const writes=await mock(page,{mode,available:false})
  await page.goto('/apps/smart-turn/defaults')
  await expect(page.getByText(/此路由未确认支持原生语义轮次设置/)).toBeVisible()
  await expect(page.getByRole('combobox',{name:'轮次检测'})).toBeDisabled()
  await expect(page.getByRole('combobox',{name:'轮次判停档位'})).toHaveCount(0)
  expect(writes).toHaveLength(0)
})

for(const width of [1440,390,320])for(const theme of ['light','dark'])test(`语义VAD 窄屏与键盘 ${width} ${theme}`,async({page})=>{
  await page.setViewportSize({width,height:920})
  await page.addInitScript(theme=>localStorage.setItem('od-theme',theme),theme)
  await mock(page,{legacy:null})
  await page.goto('/apps/smart-turn/defaults')
  await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
  await expect(page.getByText('未设置档位',{exact:true})).toBeVisible()
  await expectParameters(page,['','',''])
  await expect(first(page)).toHaveAttribute('placeholder','由推理服务决定')
  await first(page).fill('600')
  await expect(presetLabel(page,'自定义')).toBeVisible()
  await expectParameters(page,['600','',''])
  await expect(page.getByRole('button',{name:'保存配置',exact:true})).toBeDisabled()
  await maximum(page).fill('4200')
  await probability(page).fill('0.6')
  await expect(page.getByRole('button',{name:'保存配置',exact:true})).toBeEnabled()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
})

test('保存 VAD 时不把未应用的语义VAD草稿写回',async({page})=>{
  const writes=await mock(page)
  await page.goto('/apps/smart-turn/defaults')
  await pick(page,'轮次判停档位','自定义')
  await page.getByRole('spinbutton',{name:/最大静音等待/}).fill('100')
  await expect(page.getByRole('button',{name:'保存配置',exact:true})).toBeDisabled()
  await pick(page,'轮次检测','VAD')
  await page.getByRole('spinbutton',{name:/结束静音时长/}).fill('780')
  await confirm(page)
  expect(writes[0].defaults).toMatchObject({silence_ms:780,vad_mode:'server_vad'})
  expect(writes[0].defaults).not.toHaveProperty('smart_turn')
})


const presetCases=[
  {id:'fast',label:'更快',old:['300','2000','0.5'],next:['300','900','0.5']},
  {id:'balanced',label:'均衡',old:['500','3000','0.5'],next:['500','1500','0.5']},
  {id:'patient',label:'更耐心',old:['1500','8000','0.5'],next:['1000','3000','0.5']},
] as const

for(const {id,label,old,next} of presetCases)
  test(`旧${label}保留原值，只有明确重选并保存才用新值`,async({page})=>{
    const writes=await mock(page,{saved:{preset:id}})
    await page.goto('/apps/smart-turn/defaults')
    await expect(page.getByText(label+'（原设置）',{exact:true})).toBeVisible()
    await expectParameters(page,[...old])
    await page.getByRole('textbox',{name:'系统提示词',exact:true}).fill('无关的修改')
    await confirm(page)
    expect(writes[0].defaults.smart_turn).toEqual({preset:id})
    await pick(page,'轮次判停档位',label)
    await expectParameters(page,[...next])
    expect(writes).toHaveLength(1)
    await page.getByRole('button',{name:'撤销修改'}).click()
    await expectParameters(page,[...old])
    await pick(page,'轮次判停档位',label)
    await confirm(page)
    expect(writes[1].defaults.smart_turn).toEqual({preset:id,preset_version:'console_v1'})
    await page.reload()
    await expect(presetLabel(page,label)).toBeVisible()
    await expectParameters(page,[...next])
  })

test('已启用语义VAD的新应用打开后显示均衡 500/1500/0.5 且不额外保存',async({page})=>{
  const writes=await mock(page,{saved:{preset:'balanced',preset_version:'console_v1'}})
  await page.goto('/apps/smart-turn/defaults')
  await expect(presetLabel(page,'均衡')).toBeVisible()
  await expectParameters(page,['500','1500','0.5'])
  expect(writes).toHaveLength(0)
})
