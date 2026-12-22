import {useEffect,useId,useRef,useState} from 'react'
import {Button,Icon,Input} from './index'
import type {InputRef} from 'antd'
import './search-choice.css'

export type SearchOption={value:string;label:string;keywords?:string}
const normalize=(value:string)=>value.normalize('NFKC').replaceAll('−','-').toLocaleLowerCase()
export function SearchChoice({label,placeholder,searchLabel,options,selected,selectedLabel,disabled,onChange}:{
  label:string;placeholder:string;searchLabel:string;options:SearchOption[];selected?:string;selectedLabel?:string;
  disabled?:boolean;onChange:(value:string)=>void
}){
  const id=useId(),root=useRef<HTMLDivElement>(null),list=useRef<HTMLDivElement>(null)
  const trigger=useRef<HTMLButtonElement>(null),search=useRef<InputRef>(null)
  const [open,setOpen]=useState(false),[query,setQuery]=useState(''),[active,setActive]=useState(-1)
  const words=normalize(query).trim().split(/\s+/).filter(Boolean)
  const filtered=options.filter(option=>words.every(word=>normalize(option.label+' '+(option.keywords??'')).includes(word)))
  function close(restore=true){
    setOpen(false)
    if(restore)trigger.current?.focus({preventScroll:true})
  }
  function start(){
    if(disabled)return
    setQuery('')
    setActive(Math.max(0,options.findIndex(option=>option.value===selected)))
    setOpen(true)
  }
  function choose(i:number){
    if(!filtered[i])return
    onChange(filtered[i].value)
    close()
  }
  useEffect(()=>{
    if(!open)return
    search.current?.focus({preventScroll:true})
    function outside(e:PointerEvent){if(e.target instanceof Node&&!root.current?.contains(e.target))close(false)}
    document.addEventListener('pointerdown',outside)
    return ()=>document.removeEventListener('pointerdown',outside)
  },[open])
  useEffect(()=>{
    if(!open)return
    const viewport=list.current
    const row=viewport?.children[active] as HTMLElement|undefined
    if(!viewport||!row)return
    if(row.offsetTop<viewport.scrollTop)viewport.scrollTop=row.offsetTop
    else if(row.offsetTop+row.offsetHeight>viewport.scrollTop+viewport.clientHeight)
      viewport.scrollTop=row.offsetTop+row.offsetHeight-viewport.clientHeight
  },[active,open,query])
  return <div className="odSearchChoice" ref={root}>
    <span className="odSearchChoiceLabel" id={id+'-label'}>{label}</span>
    <button type="button" className="odSearchChoiceTrigger" ref={trigger} disabled={disabled}
      aria-labelledby={id+'-label '+id+'-selection'} aria-haspopup="listbox"
      aria-expanded={open} aria-controls={id+'-list'}
      onClick={()=>open?close():start()} onKeyDown={e=>{if(e.key==='ArrowDown'&&!open){e.preventDefault();start()}}}>
      <span id={id+'-selection'} data-placeholder={!selectedLabel||undefined}>{selectedLabel??placeholder}</span><Icon name="ChevronDown" size={16}/>
    </button>
    {open&&<div className="odSearchChoicePopup">
      <Input ref={search} role="combobox" aria-label={searchLabel} aria-autocomplete="list" aria-expanded
        aria-controls={id+'-list'} aria-activedescendant={filtered[active]?id+'-item-'+active:undefined}
        placeholder={searchLabel+'…'} prefix={<Icon name="Search" size={16}/>} value={query}
        suffix={query?<Button type="text" size="small" aria-label="清除搜索" icon={<Icon name="X" size={16}/>}
          onMouseDown={e=>e.preventDefault()} onClick={()=>{setQuery('');setActive(0);search.current?.focus()}}/>:null}
        onChange={e=>{setQuery(e.target.value);setActive(0);if(list.current)list.current.scrollTop=0}}
        onKeyDown={e=>{
          if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();return}
          if(e.key==='Tab'){close();return}
          if(e.nativeEvent.isComposing)return
          if(e.key==='Enter'){e.preventDefault();choose(active);return}
          if(e.key==='ArrowDown'||e.key==='ArrowUp'){
            e.preventDefault();setActive(Math.max(0,Math.min(filtered.length-1,active+(e.key==='ArrowDown'?1:-1))))
          }
        }}/>
      <div className="odSearchChoiceList" ref={list} role="listbox" id={id+'-list'} aria-labelledby={id+'-label'}>
        {filtered.map((option,i)=><button type="button" role="option" tabIndex={-1} key={option.value}
          id={id+'-item-'+i} aria-selected={option.value===selected} data-active={i===active||undefined}
          onMouseDown={e=>e.preventDefault()} onClick={()=>choose(i)}>
          <span>{option.label}</span>{option.value===selected&&<Icon name="Check" size={16}/>}
        </button>)}
      </div>
      {!filtered.length&&<div className="odSearchChoiceEmpty"><Icon name="Search"/><strong>没有匹配的时区</strong><small>试试其他城市或 UTC 偏移。</small></div>}
      <small className="odSearchChoiceCount" role="status">{query.trim()?`匹配 ${filtered.length} 项`:`可搜索 ${options.length} 个城市与地区`}</small>
    </div>}
  </div>
}
