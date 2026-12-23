import {expect,test} from '@playwright/test'
import {axisTicks,clippedInterval,fullWindow,observedEnd,position,segmentWindow} from '../src/waterfall-viewport'
import {playgroundOpened,startPlaygroundText} from './playground-mode-fixture'

test('瀑布图刻度数与宽度相关，精确线性坐标、窗口裁剪不改变原始数据',()=>{
  const raw=[{start:0,first:1237.4,end:13840.2},{start:14000,first:14100,end:null}]
  expect(observedEnd(raw)).toBe(14100)
  const full=fullWindow(observedEnd(raw))
  expect(position(1237.4,full)).toBeCloseTo(1237.4/14100*100,8)
  expect(axisTicks(full,600,true).length).toBeLessThanOrEqual(7)
  expect(axisTicks(full,120,true)).toEqual([0,14100])
  expect(axisTicks(fullWindow(86400000),80,true).length).toBeLessThanOrEqual(4)
  expect(observedEnd([{start:null,first:null,end:null}])).toBeNull()
  expect(axisTicks(fullWindow(null),140,false)).toEqual([])
  expect(segmentWindow({start:1200,end:1255},14100)).toEqual({from:1189,to:1266})
  expect(segmentWindow({start:1200,end:null},14100)).toBeNull()
  expect(clippedInterval(1100,1600,{from:1200,to:1500})).toEqual({x:0,width:100})
  expect(clippedInterval(1600,1700,{from:1200,to:1500})).toBeNull()
  expect(clippedInterval(null,1700,{from:1200,to:1500})).toBeNull()
  expect(raw[0]).toEqual({start:0,first:1237.4,end:13840.2})
})

for(const viewport of [{width:1440,height:920},{width:390,height:844},{width:320,height:800}]){
  test.describe('自适应瀑布图 '+viewport.width,()=>{
    const mobile=viewport.width<650
    test.use({viewport,hasTouch:mobile,colorScheme:mobile?'dark':'light'})
    test('长耗时不横拖、首包与放大保留全量读数、第二轮恢复完整过程',async({page})=>{
      const app={id:'app_demo',name:'全级联测试',enabled:true,model:'cascade',version:1}
      await page.addInitScript(isMobile=>localStorage.setItem('od-theme',isMobile?'dark':'light'),mobile)
      await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:2,name:'成员',role:'user',status:'active'}}}))
      await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
      await page.route('**/api/me/apps/app_demo/defaults',r=>r.fulfill({json:{version:1,model:app.model,defaults:{allow_override:true}}}))
      await page.route('**/api/me/apps/app_demo/mcp',r=>r.fulfill({json:{executor_enabled:true,tools:[]}}))
      await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
      let round=0
      await page.routeWebSocket('**/v1/realtime?model=cascade',ws=>{
        const send=(event:object)=>ws.send(JSON.stringify(event))
        ws.onMessage(raw=>{
          const event=JSON.parse(String(raw))
          if(event.type==='session.update')send(playgroundOpened(event))
          if(event.type==='response.create'){
            const id='range-test-'+(++round), scale=round===1?1:.1
            const obs=(start:number,first:number,end:number)=>({omni_observed_submit_ms:start*scale,
              omni_observed_first_ms:first*scale,omni_observed_finish_ms:end*scale})
            send({type:'response.output_text.delta',response_id:id,delta:'瀑布数值演示'})
            send({type:'response.done',response:{id,status:'completed'}})
            send({type:'console.performance.response',playback_response_id:id,trace:{id:'trace-'+id,status:'completed',
              stages:{},trace_detail:{native_requests:[{request_ref:id,stages:{
                '1':obs(1200,1237,1255),'2':obs(1270,1503,6980),'5':obs(1536,5270,13840),
                '9':{omni_observed_submit_ms:13900*scale,omni_observed_first_ms:14000*scale,omni_observed_last_ms:14200*scale},
                '10':{omni_observed_submit_ms:200*scale},
              }}]}}})
          }
        })
      })
      await page.goto('/playground')
      await startPlaygroundText(page)
      const sendText=async(n:number)=>{
        await page.getByLabel('输入消息').fill('第 '+n+' 次测试')
        await page.getByLabel('输入消息').press('Enter')
        await page.getByRole('button',{name:'第 '+n+' 轮性能指标'}).click()
      }
      await sendText(1)
      const dialog=page.getByRole('dialog')
      const overview=dialog.getByRole('button',{name:'完整过程',exact:true})
      const first=dialog.getByRole('button',{name:'只看首包',exact:true})
      const zoom=dialog.getByRole('button',{name:'放大此段',exact:true})
      const chart=dialog.locator('.turnTiming'), detail=dialog.getByRole('region',{name:'选中阶段的精确时间'})
      const window=dialog.locator('.turnTimingWindow')
      const stage=(id:number)=>dialog.locator(`[data-stage-id="${id}"]`)
      await expect(overview).toHaveAttribute('aria-pressed','true')
      await expect(window).toContainText('14,200 ms')
      expect(await chart.evaluate(el=>el.scrollWidth)).toBe(await chart.evaluate(el=>el.clientWidth))
      expect(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true)
      expect(await chart.locator('.turnTimingTicks text').count()).toBeLessThanOrEqual(mobile?4:7)
      const firstX=await stage(1).locator('.turnTimingWait').getAttribute('x')
      expect(Number(firstX)).toBeCloseTo(1200/14200*100)
      await expect(stage(9).locator('code').last()).toHaveText('≥300')
      if(mobile)await stage(5).tap()
      else {await stage(2).focus();await page.keyboard.press('ArrowDown');await expect(stage(5)).toBeFocused()}
      await expect(detail).toContainText('API 语音合成')
      await expect(detail).toContainText('13,840 ms')
      await expect(stage(5).locator('code').last()).toHaveText('12304')
      await first.click()
      await expect(first).toHaveAttribute('aria-pressed','true')
      await expect(window).toContainText('截至最后一个已观测首包')
      await expect(detail).toContainText('原始读数仍保留')
      await expect(stage(5).locator('code').last()).toHaveText('12304')
      await zoom.click()
      await expect(window).toContainText('局部放大')
      await expect(window).toContainText('14,200 ms')
      await expect(detail).toContainText('5,270 ms')
      await expect(detail).toContainText('12304 ms')
      await overview.click()
      await expect(window).toContainText('0 至 14,200 ms')
      await stage(10).click()
      await expect(zoom).toBeDisabled()
      await expect(detail.locator('dd')).toHaveText(['200 ms','—','—','—'])
      await stage(1).click()
      await zoom.click()
      await expect(window).toContainText('1,189 至 1,266 ms')
      await page.keyboard.press('Escape')
      await expect(dialog).toHaveCount(0)
      await sendText(2)
      await expect(overview).toHaveAttribute('aria-pressed','true')
      await expect(window).toContainText('0 至 1,420 ms')
    })
  })
}
