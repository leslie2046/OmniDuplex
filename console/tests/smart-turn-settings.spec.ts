import {expect,test,type Page} from '@playwright/test'
import type {Schema} from '../src/api-contract'

type Draft=Schema['Configuration']
type Params=Schema['SmartTurnParameters']
const p=(candidate_silence_ms:number,max_silence_ms:number,completion_threshold=.5):Params=>({candidate_silence_ms,max_silence_ms,completion_threshold})
const presets={fast:p(300,2000),balanced:p(500,3000),patient:p(1500,8000)}
async function mock(page:Page,{mode='cascade',legacy=700,available=true}:{
  mode?:'cascade'|'aura';legacy?:number|null;available?:boolean
}={}){
  let app={id:'smart-turn',name:'轮次样本',enabled:true,model:mode,version:1,active_keys:0}
  let defaults:Schema['SessionDefaults']={allow_override:false,...(legacy!=null?{silence_ms:legacy}:{})}
  const writes:Draft[]=[]
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/smart-turn/defaults',r=>r.fulfill({json:{
    version:app.version,model:mode,defaults,stage_defaults:{},inherits_override:false,
    service_defaults:{vad_mode:'semantic_vad',silence_ms:500,allow_override:true},
    smart_turn_presets:available?presets:null,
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
  const option=page.getByRole('option',{name:label,exact:true})
  const id=await option.getAttribute('id')
  expect(id).toBeTruthy()
  // Arrow keys move the actual focused option without Playwright scrolling a
  // portal into view, which can dismiss the open dropdown on narrow runners.
  for(let i=0;i<6&&await trigger.getAttribute('aria-activedescendant')!==id;i++)
    await trigger.press('ArrowDown')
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
const preview=(page:Page)=>page.locator('[aria-label="当前轮次参数"] dd')

test('沿用当前保留历史静音和锁，保存无关设置不写 Smart Turn',async({page})=>{
  const writes=await mock(page)
  await page.goto('/apps/smart-turn/defaults')
  await expect(page.getByRole('switch',{name:'Smart Turn',exact:true})).toHaveCount(0)
  await expect(preview(page)).toHaveText(['700 ms','3000 ms','0.5'])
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
  await expect(preview(page)).toHaveText(['300 ms','2000 ms','0.5'])
  await pick(page,'轮次判停档位','均衡')
  await expect(preview(page)).toHaveText(['500 ms','3000 ms','0.5'])
  await pick(page,'轮次判停档位','更耐心')
  await expect(preview(page)).toHaveText(['1500 ms','8000 ms','0.5'])
  await pick(page,'轮次判停档位','自定义')
  await page.getByRole('spinbutton',{name:/首次静音阈值/}).fill('650')
  await page.getByRole('spinbutton',{name:/最大静音等待/}).fill('400')
  await expect(page.getByRole('alert').filter({hasText:/最大静音等待不能小于/})).toBeVisible()
  await expect(page.getByRole('button',{name:'保存配置',exact:true})).toBeDisabled()
  await page.getByRole('spinbutton',{name:/最大静音等待/}).fill('4200')
  await page.getByRole('spinbutton',{name:/完成概率阈值/}).fill('0.68')
  await pick(page,'轮次检测','VAD')
  await expect(page.getByRole('combobox',{name:'轮次判停档位'})).toHaveCount(0)
  await expect(page.getByRole('spinbutton',{name:/结束静音时长/})).toHaveValue('700')
  await pick(page,'轮次检测','语义VAD')
  await expect(preview(page)).toHaveText(['650 ms','4200 ms','0.68'])
  await confirm(page)
  expect(writes[0].defaults.smart_turn).toEqual({preset:'custom',parameters:p(650,4200,.68)})
  expect(writes[0].defaults.silence_ms).toBe(700)
  await page.reload()
  await expect(preview(page)).toHaveText(['650 ms','4200 ms','0.68'])
  await pick(page,'轮次判停档位','更快')
  await page.getByRole('button',{name:'撤销修改'}).click()
  await expect(preview(page)).toHaveText(['650 ms','4200 ms','0.68'])
  await pick(page,'轮次判停档位','沿用当前')
  await confirm(page)
  expect(writes[1].defaults).not.toHaveProperty('smart_turn')
  await expect(preview(page)).toHaveText(['700 ms','3000 ms','0.5'])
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
  await expect(preview(page)).toHaveText(['—','—','—'])
  await expect(page.getByText(/当前数值由推理服务决定/)).toBeVisible()
  const details=page.getByText('高级参数',{exact:true})
  await details.focus();await details.press('Enter')
  await page.getByRole('button',{name:'按均衡建议值自定义'}).click()
  await expect(page.getByRole('spinbutton',{name:/首次静音阈值/})).toHaveValue('500')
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
