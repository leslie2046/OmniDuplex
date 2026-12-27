import type {Page} from '@playwright/test'

export function playgroundOpened(event:{session?:Record<string,unknown>},
    session:Record<string,unknown>={}, appliedAudio?:boolean) {
  const extra=event.session?.extra_body as {console_playground_mode?:{id:string;audio:boolean}}|undefined
  const mode=extra?.console_playground_mode
  if(typeof mode?.id!=='string'||typeof mode.audio!=='boolean')throw new Error('Missing Playground mode in session.update fixture')
  const audio=appliedAudio??mode.audio
  return {type:'session.updated',session:{type:'realtime',output_modalities:audio?['audio']:['text'],...session},
    console_playground_output:{request_id:mode.id,audio,can_update:session.omniduplex_semantic_interrupt!==true}}
}

export async function selectPlaygroundText(page:Page) {
  await page.getByRole('combobox',{name:'输入模式'}).press('ArrowDown')
  await page.getByRole('option',{name:'仅文本输入',exact:true}).click()
}

export async function startPlaygroundText(page:Page, turnOutputOff=false) {
  await selectPlaygroundText(page)
  if(turnOutputOff) {
    const speaker=page.getByRole('button',{name:'语音输出'})
    if(await speaker.isEnabled()&&await speaker.getAttribute('aria-pressed')==='true')await speaker.click()
  }
  await page.getByRole('button',{name:'开始通话',exact:true}).click()
  await page.getByRole('button',{name:'结束通话',exact:true}).waitFor()
}
