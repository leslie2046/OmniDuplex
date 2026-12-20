import { Input, Select } from './ui'

const voices = ['Vivian','Serena','Uncle_Fu','Dylan','Eric','Ryan','Aiden','Ono_Anna','Sohee']

export function LocalTtsFields({speaker,instruct,onSpeaker,onInstruct}:{speaker?:string|null;instruct?:string|null;onSpeaker:(voice:string|undefined)=>void;onInstruct:(text:string)=>void}){
  const options=speaker&&!voices.includes(speaker)?[speaker,...voices]:voices
  return <>
    <label>发音人<Select aria-label="发音人" showSearch allowClear virtual={false} value={speaker??undefined} placeholder="使用服务默认发音人"
      options={options.map(value=>({value,label:value}))} onChange={onSpeaker}/></label>
    <label>合成提示词<Input.TextArea aria-label="合成提示词" value={instruct??''} rows={3} maxLength={1000} onChange={e=>onInstruct(e.target.value)}/></label>
  </>
}
