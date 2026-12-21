import { useRef, useState } from 'react'
import { Input, Select } from './ui'

const voices = ['Vivian','Serena','Uncle_Fu','Dylan','Eric','Ryan','Aiden','Ono_Anna','Sohee']
// Match the voice styles offered by webui.
const presets = [
  {value:'calm',label:'自然平稳（默认）',prompt:'用自然、平静、温和的语气说话，保持音高、音量和语速稳定，避免夸张的情绪表达。'},
  {value:'service',label:'专业客服',prompt:'以专业客服的口吻说话，亲切而克制，吐字清晰，语速适中，保持平稳的语调。'},
  {value:'neutral',label:'冷静理性',prompt:'用冷静、理性、客观的语气说话，保持情绪中性，避免明显的音调变化和戏剧化表达。'},
]

export function localTtsPrompt(text?:string|null){
  return text?.trim()?text:presets[0].prompt
}

export function LocalTtsFields({speaker,instruct,onSpeaker,onInstruct}:{speaker?:string|null;instruct?:string|null;onSpeaker:(voice:string|undefined)=>void;onInstruct:(text:string)=>void}){
  const field=useRef<HTMLLabelElement>(null)
  const [customSource,setCustomSource]=useState<string>()
  const text=instruct??''
  const style=customSource===text?'custom':presets.find(entry=>entry.prompt===text)?.value??'custom'
  const options=speaker&&!voices.includes(speaker)?[speaker,...voices]:voices
  return <>
    <label>发音人<Select aria-label="发音人" showSearch allowClear virtual={false} value={speaker??undefined} placeholder="使用服务默认发音人"
      options={options.map(value=>({value,label:value}))} onChange={onSpeaker}/></label>
    <label>语音风格<Select aria-label="语音风格" virtual={false} value={style} options={[...presets,{value:'custom',label:'自定义'}]}
      onChange={value=>{
        const preset=presets.find(entry=>entry.value===value)
        setCustomSource(preset?undefined:text)
        if(preset)onInstruct(preset.prompt)
        else field.current?.querySelector('textarea')?.focus()
      }}/></label>
    <label ref={field}>合成提示词<Input.TextArea aria-label="合成提示词" value={text} rows={3} maxLength={1000}
      placeholder="留空使用默认提示词" onChange={e=>{setCustomSource(undefined);onInstruct(e.target.value)}}/></label>
  </>
}
