import {useState} from 'react'
import {Button, Empty, Icon, Input, Select, Spin} from './ui'
import type {Schema} from './api-contract'

type Kind=Schema['ImportItem']['kind']|'unknown'
export type Candidate={id:string;kind:Kind;existing:boolean;selected:boolean}
const labels={all:'全部',llm:'LLM',asr:'ASR',unknown:'未分类'} as const
const choices=(['llm','asr','unknown'] as const).map(value=>({value,label:labels[value]}))

export function ProviderImport({rows,update,busy,reload}:{
  rows:Candidate[];update:(rows:Candidate[])=>void;busy:boolean;reload:()=>void
}){
  const [tab,setTab]=useState<keyof typeof labels>('all')
  const [search,setSearch]=useState('')
  const [only,setOnly]=useState(false)
  const selected=rows.filter(x=>x.selected)
  const unknown=selected.filter(x=>x.kind==='unknown').length
  const matches=rows.filter(x=>(!only||x.selected)&&x.id.toLowerCase().includes(search.trim().toLowerCase()))
  const group=(key:keyof typeof labels)=>matches.filter(x=>key==='all'||key===x.kind)
  const visible=group(tab)
  const available=visible.filter(x=>!x.existing)
  const count=available.filter(x=>x.selected).length
  const full=count>0&&count===available.length
  function toggle(items:Candidate[],checked:boolean){
    const targets=new Set(items)
    let remaining=100-selected.length
    update(rows.map(x=>{
      if(!targets.has(x)||x.existing||x.selected===checked)return x
      if(checked&&remaining--<=0)return x
      return {...x,selected:checked}
    }))
  }
  return <div className="catalogPicker">
    <div className="catalogLine"><small>共 {rows.length} 个模型 · 推理能力需单独测试</small>
      <Button loading={busy} icon={<Icon name="ScanSearch"/>} onClick={reload}>{rows.length?'重新获取':'获取模型列表'}</Button>
    </div>
    <div className="catalogLine catalogFilters">
      <div className="catalogTabs">{(Object.keys(labels) as (keyof typeof labels)[]).map(key=>
        <Button key={key} type="text" aria-pressed={key===tab} onClick={()=>setTab(key)}>{labels[key]} {group(key).length}</Button>)}</div>
      <Input autoFocus allowClear prefix={<Icon name="Search"/>} aria-label="搜索模型 ID" placeholder="搜索模型 ID" value={search} onChange={e=>setSearch(e.target.value)}/>
    </div>
    <div className="catalogBox">
      <div className="catalogEntry catalogHead"><label><input type="checkbox" checked={full}
        ref={el=>{if(el)el.indeterminate=count>0&&!full}} disabled={busy||!available.length||(!count&&selected.length===100)}
        onChange={e=>toggle(available,e.target.checked)}/>全选当前结果（{available.length}）</label><span>模型类型</span></div>
      <div className="catalogScroll" key={tab+':'+search+':'+only}>
        {busy?<Spin/>:!visible.length?<Empty description="没有符合条件的模型"/>:visible.map(row=>
          <div className="catalogEntry" key={row.id} data-picked={row.selected}>
            <label><input type="checkbox" checked={row.existing||row.selected}
              disabled={row.existing||(!row.selected&&selected.length>=100)} onChange={e=>toggle([row],e.target.checked)}/>
              <span>{row.id}</span>{row.existing&&<small>已添加</small>}</label>
            <Select aria-label={row.id+' 类型'} disabled={row.existing} value={row.kind} options={choices}
              onChange={kind=>update(rows.map(x=>x===row?{...x,kind}:x))}/>
          </div>)}
      </div>
    </div>
    <div className="catalogLine">
      <label><input type="checkbox" checked={only} onChange={e=>{setOnly(e.target.checked);setSearch('');setTab('all')}}/>只看已选</label>
      <small role="status">{unknown?unknown+' 个已选模型需指定类型':selected.length===100?'已达选择上限':''}</small>
      <div>已选 {selected.length} / 100 <Button type="link" disabled={!selected.length||busy} onClick={()=>{toggle(selected,false);setOnly(false)}}>清空</Button></div>
    </div>
  </div>
}
