import {expect,test} from '@playwright/test'
import {playgroundOpened,startPlaygroundText} from './playground-mode-fixture'

type FakeMic=Window&{setWaveGain?:(gain:number)=>void}

for(const [width,theme] of [[1440,'light'],[390,'dark'],[320,'light'],[1440,'dark']] as const){
  const reduced=width===1440&&theme==='dark'
  test('Playground 中间声纹：位置、输入和输出独立 '+width+' '+theme,async({page})=>{
    await page.setViewportSize({width,height:width===1440?920:844})
    await page.emulateMedia({reducedMotion:reduced?'reduce':'no-preference'})
    await page.addInitScript(theme=>{
      localStorage.setItem('od-theme',theme)
      navigator.mediaDevices.getUserMedia=async()=>{
        const source=new AudioContext(),tone=source.createOscillator(),gain=source.createGain()
        const output=source.createMediaStreamDestination()
        gain.gain.value=0
        ;(window as FakeMic).setWaveGain=value=>{gain.gain.value=value}
        tone.connect(gain).connect(output)
        tone.start()
        await source.resume()
        return output.stream
      }
    },theme)
    const app={id:'wave-demo',name:'带长应用名称检验事件入口不会被声纹遮住的合成测试应用',enabled:true,model:'cascade',version:1}
    await page.route('**/api/me',r=>r.fulfill({json:{csrf:'test',user:{id:1,name:'成员',role:'user',status:'active'}}}))
    await page.route('**/api/me/apps',r=>r.fulfill({json:[app]}))
    await page.route('**/api/me/apps/wave-demo/defaults',r=>r.fulfill({json:{version:1,model:'cascade',defaults:{allow_override:true}}}))
    await page.route('**/api/me/apps/wave-demo/mcp',r=>r.fulfill({json:{executor_enabled:true,tools:[]}}))
    await page.route('**/v1/realtime/tickets',r=>r.fulfill({status:204}))
    let send:(value:object)=>void=()=>{}
    await page.routeWebSocket('**/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning',ws=>{
      send=value=>ws.send(JSON.stringify(value))
      ws.onMessage(raw=>{
        const event=JSON.parse(String(raw))
        if(event.type==='session.update')send(playgroundOpened(event))
        if(event.type==='console.output.update')send({type:'session.updated',
          console_playground_output:{request_id:event.request_id,audio:event.audio,can_update:true}})
      })
    })
    await page.goto('/playground')
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
    const wave=page.locator('.pgChatHead .pgBrandWave')
    const line=wave.locator('[data-wave-line]')
    await expect(wave).toHaveCount(0)
    await page.getByRole('button',{name:'开始通话',exact:true}).click()
    await expect(page.getByRole('button',{name:'结束通话',exact:true})).toBeVisible()
    await expect(wave).toBeVisible()
    await expect(wave).toHaveAttribute('aria-hidden','true')
    await expect(wave).toHaveAttribute('data-active','false')
    await expect(page.locator('.pgHeading .pgBrandWave')).toHaveCount(0)
    const [appBox,waveBox,statusBox,eventBox]=await Promise.all([
      page.locator('.pgChatHead .labPicker').boundingBox(),wave.boundingBox(),page.locator('.pgChatStatus .state').boundingBox(),
      page.getByRole('button',{name:'查看 Realtime 事件',exact:true}).boundingBox(),
    ])
    expect(appBox).not.toBeNull()
    expect(waveBox).not.toBeNull()
    expect(statusBox).not.toBeNull()
    expect(eventBox).not.toBeNull()
    expect(appBox!.x+appBox!.width).toBeLessThan(waveBox!.x)
    expect(waveBox!.x+waveBox!.width).toBeLessThan(statusBox!.x)
    expect(statusBox!.x+statusBox!.width).toBeLessThan(eventBox!.x)
    expect(waveBox!.width).toBeGreaterThan(width>1000?270:35)
    expect(statusBox!.x-appBox!.x-appBox!.width-waveBox!.width).toBeLessThan(50)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    const setGain=(value:number)=>page.evaluate(value=>(window as FakeMic).setWaveGain?.(value),value)
    const idle=await line.getAttribute('transform')
    send({type:'response.output_audio.delta',response_id:'output-only',delta:Buffer.alloc(960,32).toString('base64')})
    await expect(wave).toHaveAttribute('data-active','false')
    await expect(line).toHaveAttribute('transform',idle!)
    await setGain(.2)
    await expect(wave).toHaveAttribute('data-active','true')
    await expect(line).not.toHaveAttribute('transform',idle!)
    if(reduced){
      const shape=await line.getAttribute('transform')
      await setGain(.3)
      await expect(line).toHaveAttribute('transform',shape!)
    }
    const speaker=page.getByRole('button',{name:'语音输出',exact:true})
    await speaker.click()
    await expect(speaker).toHaveAttribute('aria-pressed','false')
    await expect(wave).toHaveAttribute('data-active','true')
    await setGain(0)
    await expect(wave).toHaveAttribute('data-active','false')
    await expect(line).toHaveAttribute('transform',idle!)
    await line.evaluate(el=>{
      const wave=el.closest('.pgBrandWave') as HTMLElement
      wave.dataset.quietChanges='0'
      new MutationObserver(()=>{wave.dataset.quietChanges=String(Number(wave.dataset.quietChanges)+1)})
        .observe(el,{attributes:true,attributeFilter:['transform']})
    })
    // A real, independent UI acknowledgment also lets several microphone ticks pass.
    await speaker.click()
    await expect(speaker).toHaveAttribute('aria-pressed','true')
    await expect(wave).toHaveAttribute('data-quiet-changes','0')
    await setGain(.2)
    await expect(wave).toHaveAttribute('data-active','true')
    await page.getByRole('button',{name:'静音',exact:true}).click()
    await expect(wave).toHaveAttribute('data-muted','true')
    await expect(wave).toHaveAttribute('data-active','false')
    await expect(line).toHaveAttribute('transform',idle!)
    await page.getByRole('button',{name:'结束通话',exact:true}).click()
    await expect(wave).toHaveCount(0)
    await startPlaygroundText(page)
    await expect(page.getByRole('status').filter({hasText:'文字会话'})).toBeVisible()
    await expect(wave).toHaveCount(0)
  })
}
