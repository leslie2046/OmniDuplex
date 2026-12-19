import { test, expect, type Page } from '@playwright/test'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { screenshotFont } from './screenshot-font'

const archive = (file:string) => pathToFileURL(resolve('../docs/design/console', file)).href
const viewports = [1440, 1001, 390, 320]

// Chromium uses platform text rasterization even with the same bundled font.
const linuxSampleSnapshots = new Set([
  'samples-390-light.png',
  'samples-390-dark.png',
  'confirm-1440.png',
  'confirm-390.png',
])
const sampleSnapshot = (name: string) =>
  process.platform === 'linux' && linuxSampleSnapshots.has(name) ? ['linux', name] : [name]
declare const pages: Record<string, unknown>
declare function route(): void

async function sample(page:Page) {
  await page.goto('/samples.html')
  await expect(page.getByRole('heading',{name:/OmniDuplex/})).toBeVisible()
}

for(const width of [1440,390]) {
  test('视觉基线 · '+width,async ({page})=>{
    await page.setViewportSize({width,height:width===390?844:920})
    await sample(page)
    await screenshotFont(page)
    for (const mode of ['light','dark']){
      if(mode==='dark') await page.getByText('切换主题').click()
      await page.mouse.move(0,0)
      await expect(page.locator('main')).toHaveScreenshot(sampleSnapshot('samples-'+width+'-'+mode+'.png'))
    }
    await page.getByRole('button',{name:'清空示例'}).click()
    await expect(page.getByRole('dialog')).toHaveScreenshot(sampleSnapshot('confirm-'+width+'.png'))
  })
}

test('主题、对话框、焦点与抽屉',async ({page})=>{
  await sample(page)
  for(const width of viewports){
    await page.setViewportSize({width,height:900})
    await page.getByText('切换主题').click()
    const surface=await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--od-surface').trim())
    const bg=await page.evaluate(value=>{
      const el=document.createElement('span')
      el.style.backgroundColor=value
      return el.style.backgroundColor
    },surface)
    const trigger=page.getByRole('button',{name:'清空示例'})
    await trigger.click()
    await expect(page.locator('.ant-modal-content')).toHaveCSS('background-color',bg)
    await expect(page.getByRole('button',{name:/取\s*消/})).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(trigger).toBeFocused()
    const detail=page.getByRole('button',{name:/详\s*情/}).first()
    await detail.click()
    await expect(page.getByRole('dialog')).toContainText('智能客服')
    await expect(page.locator('.ant-drawer-content')).toHaveCSS('background-color',bg)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(detail).toBeFocused()
    expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBe(true)
  }
  await page.getByRole('button',{name:'清空示例'}).click()
  await page.getByRole('button',{name:/^清\s*空$/}).click()
  await expect(page.getByText('暂无趋势数据')).toBeVisible()
})

test('原型 · 双主题、页面溢出与移动端按钮',async ({page})=>{
  test.setTimeout(180000)
  const errors:string[]=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.goto(archive('console.html')+'#sessions')
  const keys=await page.evaluate(()=>Object.keys(pages))
  expect(keys.length).toBeGreaterThanOrEqual(33)
  expect(keys).not.toContain('maintenance')
  for(const width of viewports){
    await page.setViewportSize({width,height:900})
    await page.evaluate(async()=>{await Promise.all(document.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished.catch(()=>{})))})
    for (const theme of ['light','dark']){
      const failures=await page.evaluate(({keys,theme})=>{
        const result:string[]=[]
        document.documentElement.dataset.theme=theme
        for(const key of keys){
          history.replaceState(null,'','#'+key)
          route()
          const main=document.querySelector('main')!
          if(!main.innerText.trim()||document.body.scrollWidth>innerWidth)result.push(key+" "+document.body.scrollWidth+"/"+innerWidth+" "+main.innerText.slice(0,10))
          if(innerWidth<=1000)for(const b of document.querySelectorAll<HTMLElement>('button,.btn,.navlink')){
            if(b.offsetWidth&&(b.offsetHeight<44||b.offsetWidth<44))result.push(key+' '+b.outerHTML.slice(0,95))
          }
        }
        return result
      },{keys,theme})
      expect(failures,width+' '+theme).toEqual([])
    }
  }
  expect(errors).toEqual([])
})

test('原型 · 管理员与普通用户的用户名一致展示',async ({page})=>{
  const errors:string[]=[]
  page.on('pageerror',e=>errors.push(e.message))
  for(const [role,username] of [['admin','demo_admin'],['user','demo_user']]){
    await page.goto(archive('console.html')+'?role='+role+'#account')
    await expect(page.locator('header .accountId')).toHaveText(username)
    await expect(page.locator('main .accountProfile dt')).toHaveText(['用户名','邮箱','平台角色'])
    await expect(page.locator('main .accountProfile dd').first()).toHaveText(username)
    await page.locator('header [data-do=account]').click()
    await expect(page.getByRole('dialog')).toContainText(username)
    await page.keyboard.press('Escape')
  }
  expect(errors).toEqual([])
})

test('原型 · 访问限制、浮层复用与逐轮性能', async ({page})=>{
  await page.goto(archive('console.html')+'?role=user#users')
  await expect(page.locator('main')).toContainText('无权访问')
  await page.goto(archive('console.html')+'?role=user#debug')
  await page.locator('[data-do=mic]').click()
  await page.locator('[data-do="xperf:0"]').click()
  await expect(page.getByRole('dialog')).toContainText('E2E-TTFA')
  await page.keyboard.press('Escape')
  await page.goto(archive('design-system.html')+'#layers')
  const danger=page.locator('[data-sample=danger]')
  await danger.click()
  await expect(page.getByText('取消',{exact:true}).and(page.locator('dialog button'))).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(danger).toBeFocused()
})
