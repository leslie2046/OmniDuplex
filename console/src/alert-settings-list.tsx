import {useRef,useState,type ReactNode} from 'react'
import {Button,Drawer} from './ui'
import './alert-settings-list.css'

export type EditActions={cancel:()=>void;done:()=>void;busy:boolean;setBusy:(value:boolean)=>void}

export function AlertSettingsList<T>({items,columns,id,name,cells,title,edit,onSaved}:{
  items:T[];columns:string[];id:(item:T)=>string;name:(item:T)=>string
  cells:(item:T)=>ReactNode[];title:string
  edit:(item:T,actions:EditActions)=>ReactNode;onSaved:(message:string)=>void
}){
  const [key,setKey]=useState<string>()
  const [busy,setBusy]=useState(false)
  const trigger=useRef<HTMLElement|null>(null)
  const current=items.find(item=>id(item)===key)
  const cancel=()=>{if(!busy)setKey(undefined)}
  return <div className="alertSettingsList">
    <div className="alertSettingsRow" aria-hidden="true">{columns.map(c=><span key={c}>{c}</span>)}<span>操作</span></div>
    {items.map(item=><div className="alertSettingsRow" key={id(item)} onClick={event=>{
      trigger.current=event.currentTarget.querySelector('button')
      setKey(id(item))
    }}>
      {cells(item).map((cell,i)=><span key={columns[i]} data-label={columns[i]}>{cell}</span>)}
      <Button type="link" aria-label={'编辑'+name(item)}>编辑</Button>
    </div>)}
    <Drawer title={'编辑'+title} open={key!==undefined} returnFocus={trigger} onClose={cancel} closable={!busy} keyboard={!busy} maskClosable={!busy}>
      {current?<div className="alertSettingsEditor"><h3>{name(current)}</h3>
        {edit(current,{busy,setBusy,cancel,done:()=>{setKey(undefined);onSaved(name(current)+' · '+title+'已保存')}})}
      </div>:'配置已移除，请关闭后重新选择。'}
    </Drawer>
  </div>
}
