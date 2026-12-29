import {readFile} from 'node:fs/promises'
import {expect,test} from '@playwright/test'
import {playgroundOpened,startPlaygroundText} from './playground-mode-fixture'

const app={id:'event-test',name:'调试事件',enabled:true,model:'cascade',version:1}
test.beforeEach(async({page})=>{
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'event',user:{id:'tester',name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
  await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults:{allow_override:true}}}))
  await page.route('**/api/me/apps/*/mcp',r=>r.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
})

for(const [width,theme] of [[1440,'light'],[390,'dark'],[320,'light']] as const){
  test('事件筛选、导出和清空 · '+width+' '+theme,async({page})=>{
    await page.setViewportSize({width,height:920})
    await page.addInitScript(value=>localStorage.setItem('od-theme',value),theme)
    let emit=(_event:unknown)=>{}
    const media=Buffer.from('reference media fixture'.repeat(16)).toString('base64')
    await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
      emit=event=>ws.send(JSON.stringify(event))
      ws.onMessage(raw=>{
        const event=JSON.parse(String(raw))
        if(event.type==='session.update'){
          emit({type:'session.created'})
          emit(playgroundOpened(event))
          emit({type:'extension.capture',item:{type:'input_image',image_url:{url:'data:image/png;base64,'+media}}})
          emit({type:'extension.notice',message:'普通文字仍然保留'})
        }
      })
    })
    await page.goto('/playground/'+app.id)
    await startPlaygroundText(page)
    await page.getByRole('button',{name:'查看 Realtime 事件'}).press('Enter')
    const dialog=page.getByRole('dialog',{name:'Realtime 事件',exact:true})
    await expect(dialog.getByRole('region',{name:'Realtime 事件记录'}).locator('summary')).toHaveCount(5)
    const direction=dialog.getByRole('combobox',{name:'方向',exact:true})
    const type=dialog.getByRole('combobox',{name:'事件类型',exact:true})
    await direction.focus()
    await direction.press('ArrowDown')
    await expect(direction).toHaveValue('发送')
    await expect(dialog.getByRole('region').locator('summary')).toHaveCount(1)
    await type.selectOption('extension.capture')
    await expect(dialog.getByText('没有符合条件的事件。可重置筛选。')).toBeVisible()
    await expect(dialog.getByText('显示 0／保留 5 条事件')).toBeVisible()
    const downloadPromise=page.waitForEvent('download')
    await dialog.getByRole('button',{name:'批量导出'}).click()
    const afterDownload=await downloadPromise
    const content=await readFile((await afterDownload.path())!,'utf8')
    expect(content).not.toContain(media)
    expect(content).toContain('普通文字仍然保留')
    const records=JSON.parse(content)
    expect(records).toHaveLength(5)
    expect(JSON.parse(records.find((e:{type:string})=>e.type==='extension.capture').raw).item.image_url).toEqual({omitted:'media'})
    await dialog.getByRole('button',{name:'重置筛选'}).press('Enter')
    await expect(direction).toBeFocused()
    await expect(direction).toHaveValue('')
    await expect(dialog.getByRole('region').locator('summary')).toHaveCount(5)
    const dimensions=await dialog.evaluate(el=>({x:el.getBoundingClientRect().left,right:el.getBoundingClientRect().right,screen:innerWidth,scroll:el.scrollWidth,client:el.clientWidth}))
    expect(dimensions.x).toBeGreaterThanOrEqual(0)
    expect(dimensions.right).toBeLessThanOrEqual(dimensions.screen)
    expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.client+1)
    // Send enough viable previews to cross the byte limit, independent of the item limit.
    if(width===1440){
      await direction.selectOption('发送')
      for(let i=0;i<110;i++)emit({type:'extension.notice',index:i,message:'x'.repeat(24_000)})
      await expect(dialog.getByText(/已移除 \d+ 条较早事件/)).toBeVisible()
      await expect(dialog.getByText('没有符合条件的事件。可重置筛选。')).toBeVisible()
    }
    await dialog.getByRole('button',{name:'清空',exact:true}).click()
    let confirmation=page.getByRole('dialog',{name:'清空 Realtime 事件？'})
    await expect(confirmation.getByText(/不限于当前筛选结果/)).toBeVisible()
    await confirmation.getByRole('button',{name:/取\s*消/}).click()
    await expect(confirmation).toBeHidden()
    await expect(dialog.getByRole('button',{name:'批量导出'})).toBeEnabled()
    await dialog.getByRole('button',{name:'清空',exact:true}).click()
    confirmation=page.getByRole('dialog',{name:'清空 Realtime 事件？'})
    await confirmation.getByRole('button',{name:'确认清空'}).click()
    await expect(dialog.getByText('暂无连接事件')).toBeVisible()
    await expect(dialog.getByText(/已移除/)).toHaveCount(0)
    await expect(dialog.getByRole('button',{name:'批量导出'})).toBeDisabled()
    emit({type:'extension.new',message:'清空后继续记录'})
    await expect(dialog.getByText('清空后继续记录',{exact:false})).toBeVisible()
  })
}
