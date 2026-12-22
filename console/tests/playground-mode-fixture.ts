import type {Page} from '@playwright/test'

export function playgroundOpened(event:{session:{extra_body:{console_playground_mode:{id:string;audio:boolean}}}},
    session:Record<string,unknown>={}, appliedAudio?:boolean) {
  const mode=event.session.extra_body.console_playground_mode
  const audio=appliedAudio??mode.audio
  return {type:'session.updated',session:{modalities:audio?['text','audio']:['text'],...session},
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
