import {playgroundOpened} from './playground-mode-fixture'
import {expect,test} from '@playwright/test'

test.use({launchOptions:{args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']}})

test('Playground 开始语音通话时向浏览器默认请求麦克风 3A',async({page})=>{
  await page.addInitScript(()=>{
    const devices=navigator.mediaDevices
    const open=devices.getUserMedia.bind(devices)
    devices.getUserMedia=constraints=>{
      document.documentElement.dataset.micConstraints=JSON.stringify(constraints)
      return open(constraints)
    }
  })
  await page.route('**/api/me',r=>r.fulfill({json:{csrf:'fixture',user:{id:1,name:'演示',role:'user',status:'active'}}}))
  await page.route('**/api/me/apps',r=>r.fulfill({json:[
    {id:'demo',name:'语音测试',owner_id:1,enabled:true,model:'cascade',version:1},
  ]}))
  await page.route('**/api/me/apps/*/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults:{allow_override:true}}}))
  await page.route('**/api/me/apps/*/mcp',r=>r.fulfill({json:{executor_enabled:true,version:1,tools:[]}}))
  await page.route('**/api/me/apps/available-api*-models*',r=>r.fulfill({json:[]}))
  await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
  await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>ws.onMessage(raw=>{
    const event=JSON.parse(String(raw))
    if(event.type==='session.update')ws.send(JSON.stringify(playgroundOpened(event)))
  }))
  await page.goto('/playground/demo')
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
  const constraints=JSON.parse((await page.locator('html').getAttribute('data-mic-constraints'))??'null')
  expect(constraints).toEqual({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}})
  await page.getByRole('button',{name:'结束通话',exact:true}).click()
})
