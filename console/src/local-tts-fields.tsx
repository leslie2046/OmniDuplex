import { useId, useRef, useState } from 'react'
import { Input, Select, Switch } from './ui'

const voices = ['Vivian','Serena','Uncle_Fu','Dylan','Eric','Ryan','Aiden','Ono_Anna','Sohee']
// The catalog supplies the trusted YAML default; only normalize its display case.
export function localTtsReferenceSpeaker(defaultVoices?:Readonly<Record<string,string>>,modelId?:string|null){
  const voice=modelId&&defaultVoices&&Object.hasOwn(defaultVoices,modelId)?defaultVoices[modelId]:undefined
  return typeof voice==='string'&&voice?voices.find(value=>value.toLowerCase()===voice.toLowerCase())??voice:undefined
}
// Match the voice styles offered by webui.
const presets = [
  {value:'calm',label:'自然平稳（默认）',prompt:'用自然、平静、温和的语气说话，保持音高、音量和语速稳定，避免夸张的情绪表达。'},
  {value:'service',label:'专业客服',prompt:'以专业客服的口吻说话，亲切而克制，吐字清晰，语速适中，保持平稳的语调。'},
  {value:'neutral',label:'冷静理性',prompt:'用冷静、理性、客观的语气说话，保持情绪中性，避免明显的音调变化和戏剧化表达。'},
]

export function localTtsPrompt(text?:string|null){
  return text?.trim()?text:presets[0].prompt
}

export function LocalTtsFields({speaker,instruct,onSpeaker,onInstruct,inheritedSpeaker,inheritedInstruct,supportsInstructions=true}:{supportsInstructions?:boolean;speaker?:string|null;instruct?:string|null;inheritedSpeaker?:string|null;inheritedInstruct?:string|null;onSpeaker:(voice:string|undefined)=>void;onInstruct:(text:string|undefined)=>void}){
  const field=useRef<HTMLLabelElement>(null)
  const speakerLabel=useId()
  const styleLabel=useId()
  const [customSource,setCustomSource]=useState<string>()
  const text=instruct??localTtsPrompt(inheritedInstruct)
  const shownSpeaker=speaker??inheritedSpeaker
  const style=customSource===text?'custom':presets.find(entry=>entry.prompt===text)?.value??'custom'
  const options=shownSpeaker&&!voices.includes(shownSpeaker)?[shownSpeaker,...voices]:voices
  return <>
    <div className="odOverrideGroup" role="group" aria-labelledby={speakerLabel}><span id={speakerLabel}>发音人</span><div className="cfgControl odOverrideControl"><Switch aria-label="自定义发音人" checked={speaker!=null} onChange={on=>onSpeaker(on?(shownSpeaker??voices[0]):undefined)}/><Select aria-label="发音人" showSearch virtual={false} disabled={speaker==null} value={shownSpeaker??undefined} placeholder="使用服务默认发音人"
      options={options.map(value=>({value,label:value}))} onChange={onSpeaker}/></div></div>
    {!supportsInstructions&&instruct?.trim()&&<div className="odOverrideGroup" role="group" aria-labelledby={styleLabel}><span id={styleLabel}>语音风格</span><div className="cfgControl odOverrideControl"><Switch aria-label="自定义合成提示词" checked onChange={on=>{if(!on)onInstruct(undefined)}}/><small>当前模型不支持，请关闭此覆盖或切回 1.7B。</small></div></div>}
    {!supportsInstructions&&instruct?.trim()&&<label>合成提示词<Input.TextArea aria-label="合成提示词" disabled value={instruct} rows={3}/></label>}
    {!supportsInstructions&&inheritedInstruct?.trim()&&<small>服务默认风格不受当前模型支持，请管理员清除或切回 1.7B。</small>}
    {supportsInstructions&&<>
    <div className="odOverrideGroup" role="group" aria-labelledby={styleLabel}><span id={styleLabel}>语音风格</span><div className="cfgControl odOverrideControl"><Switch aria-label="自定义合成提示词" checked={instruct!=null} onChange={on=>onInstruct(on?text:undefined)}/><Select aria-label="语音风格" disabled={instruct==null} virtual={false} value={style} options={[...presets,{value:'custom',label:'自定义'}]}
      onChange={value=>{
        const preset=presets.find(entry=>entry.value===value)
        setCustomSource(preset?undefined:text)
        if(preset)onInstruct(preset.prompt)
        else field.current?.querySelector('textarea')?.focus()
      }}/></div></div>
    <label ref={field}>合成提示词<Input.TextArea aria-label="合成提示词" disabled={instruct==null} value={text} rows={3} maxLength={1000}
      placeholder="留空使用默认提示词" onChange={e=>{setCustomSource(undefined);onInstruct(e.target.value)}}/></label>
  </>}
  </>
}
