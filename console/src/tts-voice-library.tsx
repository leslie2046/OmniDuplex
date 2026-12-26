import {useEffect,useRef,useState,type ReactNode} from 'react'
import {useMutation,useQuery} from '@tanstack/react-query'
import {Alert,Button,Dialog,Empty,Icon,Input,Notice,Select,Spin,Table,Tag} from './ui'
import {queries,request,type Session} from './client'
import type {Schema} from './api-contract'
import './tts-voice-library.css'

type Voice=Schema['VoiceView']
type InputVoice=Schema['VoiceInput']
type Editor={type:'add'|'import'}|{type:'delete';voices:Voice[]}
const PAGE_SIZE=10
const unavailable=(v:Voice)=>v.default||Boolean(v.references)||Boolean(v.source)

function csv(source:string, existing:Voice[]){
  const known=new Set(existing.map(v=>v.id))
  const lines=source.replace(/^\uFEFF/,'').split(/\r?\n/).map(v=>v.trim()).filter(Boolean)
  if(/^(?:名称|音色名称|name)\s*,\s*(?:音色\s*ID|ID)$/i.test(lines[0]??''))lines.shift()
  return lines.map(line=>{
    const parts=line.match(/^(?:"((?:[^"]|"")*)"|([^",]*)),\s*(?:"((?:[^"]|"")*)"|([^",]*))$/)
    const name=(parts?.[1]??parts?.[2]??'').replaceAll('""','"').trim()
    const id=(parts?.[3]??parts?.[4]??'').replaceAll('""','"').trim()
    const error=!name||!id?'需要名称和 ID':name.length>100||id.length>128?'名称或 ID 过长':known.has(id)?'重复 ID':''
    if(!error)known.add(id)
    return {name,id,error}
  })
}

export function TTSVoiceLibrary({session,providerId,providerName,providerLogo,presetId,connected,providerEnabled,voiceCatalogConfigured,model,onClose,onConfigure}:{
  session:Session;providerId:string;providerName:string;providerLogo:ReactNode;presetId?:string;
  connected:boolean;providerEnabled:boolean;voiceCatalogConfigured?:boolean;model:Schema['ModelView'];onClose:()=>void;onConfigure:()=>void
}){
  const saved=model.version>0
  const providerRoot='/api/admin/providers'
  const root=saved?providerRoot+'/'+providerId+'/models/'+model.id+'/voices':
    providerRoot+'/tts-presets/'+presetId+'/voices?'+new URLSearchParams({model_id:model.model_id})
  const key=['tts-voices',session.user.id,model.id]
  const list=useQuery({queryKey:key,queryFn:({signal})=>request<Voice[]>(root,undefined,undefined,undefined,signal)})
  const syncSupported=Boolean(model.tts_inventory?.voice_sync)
  const metadata=model.tts_inventory
  const qwen=metadata?.sync_voice_kind==='account'
  const volcengine=metadata?.voice_catalog_credentials==='ak_sk_project'
  const seed3=volcengine&&metadata?.voice_sources?.includes('system')
  const catalogReady=!volcengine||Boolean(voiceCatalogConfigured)
  const systemCatalog=Boolean(metadata?.system_catalog)
  const sync=useMutation({
    mutationFn:()=>request<Voice[]>(root+'/refresh',session.csrf,undefined,'POST'),
    onSuccess:async results=>{
      await queries.cancelQueries({queryKey:key,exact:true})
      queries.setQueryData(key,results)
      void queries.invalidateQueries({queryKey:['providers']})
      void queries.invalidateQueries({queryKey:['available-api-tts-models']})
    }
  })
  // Opening, switching models and reloading the page only read the saved
  // directory above. The provider sync mutation is an explicit button action.
  const refresh=sync.mutate
  const voices=list.data??[]
  const canManage=saved&&connected&&!list.isError&&!list.isPending
  const canListen=canManage&&providerEnabled&&model.enabled
  const accountVoices=model.tts_inventory?.official_voices===0
  const heading=useRef<HTMLHeadingElement>(null)
  const [query,search]=useState('')
  const [source,filter]=useState('')
  const [page,setPage]=useState(1)
  const pageLabel=useRef<HTMLSpanElement>(null)
  const [selected,select]=useState<string[]>([])
  const [editor,edit]=useState<Editor>()
  const [input,setInput]=useState<InputVoice>({id:'',name:''})
  const [raw,setRaw]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [status,setStatus]=useState('')
  const [preview,setPreview]=useState<{voice:Voice;url?:string;error?:boolean}>()
  const previewCall=useRef<{controller:AbortController;url?:string}|undefined>(undefined)
  const voiceSource=(v:Voice)=>syncSupported?v.source??(v.preset?'system':'manual'):v.preset?'preset':'custom'
  const sourceLabels:Record<string,string>={system:'系统',clone:'复刻',account:'账号音色',manual:'手动添加',preset:'官方预置',custom:'自定义'}
  const sources=metadata?.voice_sources??(syncSupported?['system','clone','manual']:['preset','custom'])
  const table=voices.filter(v=>(!source||source===voiceSource(v))&&
    (v.name+' '+v.id).toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  const pages=Math.max(1,Math.ceil(table.length/PAGE_SIZE))
  const current=Math.min(page,pages)
  const offset=(current-1)*PAGE_SIZE
  const visible=table.slice(offset,offset+PAGE_SIZE)
  useEffect(()=>{if(page!==current)setPage(current)},[page,current])
  function turnPage(next:number){
    if(next===1||next===pages)pageLabel.current?.focus({preventScroll:true})
    setPage(next)
  }
  const parsed=csv(raw,voices)
  const valid=parsed.filter(row=>!row.error).map(({id,name})=>({id,name}))
  const duplicateId=voices.some(voice=>voice.id===input.id.trim())
  const chosen=voices.filter(voice=>selected.includes(voice.id)&&!unavailable(voice))
  const eligible=table.filter(voice=>!unavailable(voice)).map(voice=>voice.id)
  const selectAll=eligible.length>0&&eligible.every(id=>selected.includes(id))
  const selectSome=eligible.some(id=>selected.includes(id))
  const stop=()=>{
    previewCall.current?.controller.abort()
    if(previewCall.current?.url)URL.revokeObjectURL(previewCall.current.url)
    previewCall.current=undefined
  }
  useEffect(()=>{heading.current?.focus();return stop},[])
  function open(next:Editor){
    setError('');setInput({id:'',name:''});setRaw('');edit(next)
  }
  async function save(){
    if(!editor||busy||!canManage||sync.isPending)return
    const deleting=editor.type==='delete'
    const items=editor.type==='add'?[{id:input.id.trim(),name:input.name.trim()}]:valid
    if((deleting?editor.voices.length:items.length)>500)return
    setBusy(true);setError('')
    try{
      const results=await request<Voice[]>(root+(deleting?'/delete':''),session.csrf,
        deleting?{ids:editor.voices.map(v=>v.id)}:{voices:items},'POST')
      if(deleting&&preview&&editor.voices.some(v=>v.id===preview.voice.id)){
        stop();setPreview(undefined)
      }
      queries.setQueryData(key,results)
      select([])
      setStatus(deleting?'已删除 '+editor.voices.length+' 个音色':'已添加 '+items.length+' 个音色')
      edit(undefined)
      await Promise.all([['providers'],['available-api-tts-models']].map(queryKey=>queries.invalidateQueries({queryKey})))
    }catch(e){setError(e instanceof Error?e.message:'无法保存音色');void list.refetch()}
    finally{setBusy(false)}
  }
  async function listen(voice:Voice){
    if(!canListen)return
    stop()
    const controller=new AbortController()
    const current:{controller:AbortController;url?:string}={controller}
    previewCall.current=current
    setPreview({voice})
    try{
      const response=await fetch(root+'/preview',{method:'POST',credentials:'same-origin',
        headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},
        body:JSON.stringify({voice:voice.id}),signal:controller.signal})
      if(!response.ok)throw Error('试听失败')
      const blob=await response.blob()
      if(previewCall.current!==current)return
      current.url=URL.createObjectURL(blob)
      setPreview({voice,url:current.url})
    }catch{if(previewCall.current===current)setPreview({voice,error:true})}
  }
  const checkbox=(v:Voice)=><input type="checkbox" aria-label={'选择 '+v.name} disabled={unavailable(v)}
    checked={selected.includes(v.id)} onChange={e=>select(e.target.checked?[...selected,v.id]:selected.filter(id=>id!==v.id))}/>
  const name=(v:Voice)=><div className="ttsVoiceName"><strong>{v.name}</strong>{v.default?<small>模型默认音色</small>:
    v.references?<small>{v.references} 个应用引用</small>:null}</div>
  const badge=(v:Voice)=><Tag color={v.preset||syncSupported?undefined:'processing'}>{sourceLabels[voiceSource(v)]}</Tag>
  const actions=(v:Voice)=><div className="tools ttsVoiceActions"><Button type="text" icon={<Icon name="Play"/>} aria-label={'试听 '+v.name}
    disabled={!canListen} onClick={()=>void listen(v)}>试听</Button>
    {canManage&&!syncSupported&&<Button type="text" danger icon={<Icon name="Trash2"/>} aria-label={'删除 '+v.name}
      disabled={unavailable(v)} onClick={()=>open({type:'delete',voices:[v]})}>删除</Button>}</div>
  return <>
    <div className="ttsVoiceHeader">
      <Button type="text" icon={<Icon name="ArrowLeft"/>} onClick={onClose}>返回模型目录</Button>
      <div className="identity">{providerLogo}<div><h1 tabIndex={-1} ref={heading}>{model.model_id}</h1>
        <div className="tools"><Tag>TTS</Tag><small>{providerName}</small></div></div></div>
    </div>
    <section className="panel ttsVoiceContent" aria-labelledby="tts-voice-title">
      <div className="title"><h2 id="tts-voice-title">音色管理</h2>{syncSupported?<div className="tools">
        {connected?<><Button disabled={busy||sync.isPending||!catalogReady} onClick={()=>refresh()}>{sync.isPending?'正在读取':'刷新音色'}</Button>
          <Button disabled={!canManage||sync.isPending} onClick={()=>open({type:'add'})}>添加音色 ID</Button></>:
          <Button type="primary" onClick={onConfigure}>连接配置</Button>}
      </div>:canManage&&<div className="tools">
        <Button onClick={()=>open({type:'import'})}>批量导入</Button>
        <Button type="primary" icon={<Icon name="Plus"/>} onClick={()=>open({type:'add'})}>添加自定义音色</Button>
      </div>}</div>
      {volcengine&&syncSupported&&!catalogReady&&<Notice>配置火山引擎 AK/SK 与项目名称后，点击「刷新音色」读取{seed3?'官方预置及复刻':'复刻'}音色。{connected&&'已有音色仍可使用，也可按 ID 添加。'}{connected&&<Button type="link" onClick={onConfigure}>连接配置</Button>}</Notice>}
      {!volcengine&&!connected&&syncSupported&&<Notice>{'保存 '+providerName+' API Key 后，点击「刷新音色」读取'+(qwen?'账号':'系统与复刻')+'音色。'}</Notice>}
      {systemCatalog&&<small>系统音色来自百炼官方目录。{syncSupported&&'账号音色包括复刻与设计。'}</small>}
      {sync.isPending&&<div role="status"><Spin size="small"/> 正在读取{volcengine?(seed3?'系统与复刻':'复刻'):qwen?'账号':'系统与复刻'}音色</div>}
      {sync.isSuccess&&<small role="status">{volcengine?'已读取'+(seed3?'官方预置及':'')+'当前项目可用的复刻音色。':'已从 '+providerName+' 读取'+(qwen?'账号':'')+'音色'}</small>}
      {sync.isError&&<Alert type="error" message={model.tts_inventory?.voice_synced
        ? '刷新失败，正在显示上次成功读取的音色。' : volcengine?'无法读取音色，请检查目录凭据、项目及语音合成授权，也可按 ID 添加。':'无法读取'+(qwen?'账号':providerName)+'音色。'}
        action={<Button type="text" onClick={onConfigure}>连接配置</Button>}/>}
      {connected&&!canListen&&!list.isPending&&!list.isError&&<Notice>启用供应商和模型后可试听。</Notice>}
      {accountVoices&&!syncSupported&&<small>此模型使用账号音色。请在供应商平台取得与该模型匹配的音色 ID。</small>}
      {list.isPending?<div role="status"><Spin size="small"/> 正在读取音色目录</div>:list.isError?
        <Alert type="error" message="无法读取音色目录" action={<Button onClick={()=>void list.refetch()}>重试</Button>}/>:<>
      <div className="ttsVoiceFilters"><Input allowClear prefix={<Icon name="Search"/>} aria-label="搜索音色名称或 ID" placeholder="搜索音色名称或 ID" value={query} onChange={e=>{search(e.target.value);setPage(1)}}/>
        <Select aria-label="音色来源" value={source} onChange={value=>{filter(value);setPage(1)}} options={[{value:'',label:'全部来源'},...sources.map(value=>({value,label:sourceLabels[value]}))]}/></div>
      {preview&&<div className="ttsVoicePreview" role="status"><div>
        <b>试听 · {preview.voice.name}</b>
        {preview.error?<><small>试听失败，请重试</small><Button disabled={!canListen} onClick={()=>void listen(preview.voice)}>重试试听</Button></>:
          preview.url?<audio key={preview.url} src={preview.url} autoPlay controls aria-label={'试听 '+preview.voice.name}/>:<small><Spin size="small"/> 正在准备音频</small>}</div>
        <Button type="text" aria-label="关闭试听" icon={<Icon name="X"/>} onClick={()=>{stop();setPreview(undefined)}}/>
      </div>}
      {canManage&&!syncSupported&&<div className="title ttsVoiceBatch"><label className="catalogLabel"><input type="checkbox"
        ref={el=>{if(el)el.indeterminate=selectSome&&!selectAll}} disabled={!eligible.length} checked={selectAll}
        onChange={e=>select(e.target.checked?[...new Set([...selected,...eligible])]:selected.filter(id=>!eligible.includes(id)))}/>
        全选筛选结果中可删除的音色</label>
        <Button danger type="text" icon={<Icon name="Trash2"/>} disabled={!chosen.length||chosen.length>500}
          onClick={()=>open({type:'delete',voices:chosen})}>批量删除{chosen.length?'（'+chosen.length+'）':''}</Button></div>}
      {chosen.length>500&&canManage&&<small>每次最多删除 500 个音色。</small>}
      {table.length?<><div className="wide"><Table<Voice> flat rowKey="id" dataSource={visible} pagination={false} columns={[
        ...(canManage&&!syncSupported?[{title:'选择',width:64,render:(_:unknown,v:Voice)=>checkbox(v)}]:[]),
        {title:'音色名称',render:(_,v)=>name(v)},{title:'音色 ID',render:(_,v)=><code className="ttsVoiceId">{v.id}</code>},
        {title:'来源',render:(_,v)=>badge(v)},{title:'操作',align:'right',width:176,render:(_,v)=>actions(v)},
      ]}/></div><div className="narrow providerMobileModels ttsVoiceMobile">{visible.map(v=><article key={v.id}>
        <div className="tools">{canManage&&!syncSupported&&checkbox(v)}{name(v)}</div><code className="ttsVoiceId">{v.id}</code>
        <div className="title">{badge(v)}{actions(v)}</div>
      </article>)}</div><div className="title ttsVoicePager" role="group" aria-label="音色分页">
        <small role="status">第 {offset+1}–{offset+visible.length} 项 · {table.length===voices.length
          ?`共 ${voices.length} 个音色`:`匹配 ${table.length} / ${voices.length} 个音色`}</small>
        {pages>1&&<div className="tools">
          <Button disabled={current===1} onClick={()=>turnPage(current-1)}>上一页</Button>
          <span ref={pageLabel} tabIndex={-1} aria-label="当前页" aria-live="polite">{current} / {pages}</span>
          <Button disabled={current===pages} onClick={()=>turnPage(current+1)}>下一页</Button>
        </div>}
      </div></>:
        <Empty description={syncSupported&&!query.trim()&&(source===(qwen?'account':'clone')||!voices.length)&&!sync.isPending&&!sync.isError
          ? connected&&catalogReady&&!model.tts_inventory?.voice_synced&&!sync.isSuccess?'尚未同步音色，点击「刷新音色」读取。'
            : qwen?'此模型暂无可用的账号音色。已有音色 ID 时可手动添加。'
              : volcengine?'暂无可用的复刻音色。已有音色 ID 时可手动添加。':'暂无复刻音色。MiniMax 会列出已用于语音合成的复刻音色。'
          : voices.length?'没有匹配的音色':accountVoices&&canManage?'暂无自定义音色，添加从供应商取得的音色 ID':'此模型暂无音色'}/>}
      {status&&<small role="status">{status}</small>}
      </>}
    </section>
    <Dialog open={!!editor&&canManage} danger={editor?.type==='delete'} title={editor?.type==='delete'?'删除音色':editor?.type==='import'?'批量导入音色':syncSupported?'添加音色 ID':'添加自定义音色'}
      okText={editor?.type==='delete'?'确认删除':editor?.type==='import'?'导入 '+valid.length+' 个音色':'添加音色'}
      okButtonProps={{disabled:editor?.type==='import'? !valid.length||valid.length>500:editor?.type==='add'&&(!input.id.trim()||!input.name.trim()||duplicateId)}}
      confirmLoading={busy} onCancel={()=>{if(!busy)edit(undefined)}} onOk={()=>void save()}>
      <div className="appForm">
        {editor?.type==='add'&&<><label>音色名称<Input maxLength={100} value={input.name} onChange={e=>setInput({...input,name:e.target.value})}/></label>
          <label>音色 ID<Input maxLength={128} value={input.id} onChange={e=>setInput({...input,id:e.target.value})}/></label>
          {syncSupported&&<small>适用于已取得 ID、暂未出现在供应商列表中的音色。</small>}
          {duplicateId&&<Alert type="error" message="该模型已存在相同的音色 ID"/>}</>}
        {editor?.type==='import'&&<><label>选择 CSV 文件<Input type="file" accept=".csv,text/csv" onChange={async e=>{
          const file=e.target.files?.[0];if(!file)return
          if(file.size>1024*1024){setError('CSV 文件过大');return}
          try{setRaw(await file.text());setError('')}catch{setError('文件读取失败')}
        }}/></label><label>或粘贴名称与 ID<Input.TextArea maxLength={100000} rows={4} value={raw} placeholder={'名称,ID\n客服一号,voice_01'} onChange={e=>setRaw(e.target.value)}/></label>
        {parsed.length>0&&<><small>{valid.length} 个可导入，{parsed.length-valid.length} 个将跳过</small>
          {valid.length>500&&<Alert type="warning" message="每次最多导入 500 个音色"/>}
          <div className="ttsVoiceImport">{parsed.map((row,i)=><div className="title" key={i}><div>{row.name||'第 '+(i+1)+' 条'} <code>{row.id}</code></div><small>{row.error||'可导入'}</small></div>)}</div></>}</>}
        {editor?.type==='delete'&&<><Notice>删除后，这些音色将从该模型的应用可选列表中移除。</Notice>
          <div className="ttsVoiceImport">{editor.voices.map(v=><div key={v.id}>{v.name} <code>{v.id}</code></div>)}</div></>}
        {error&&<Alert type="error" message={error}/>}
      </div>
    </Dialog>
  </>
}
