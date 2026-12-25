import {useEffect,useState} from 'react'
import {ApiError,request} from './client'
import {Button,CopyButton,Dialog,Icon} from './ui'
import './stage-io.css'

type Field={label:string;value:string;truncated?:boolean;redacted?:boolean}
type StageIO={status:'recorded'|'partial'|'unavailable';fields:Field[]}
export type StageIORef={sessionId?:string;requestRef?:string;stageId:string;canRead?:boolean}
type ToolIORef={sessionId?:string;requestRef?:string;canRead?:boolean;status?:string}
type ReadState={kind:'loading'|'error'|'forbidden'}|{kind:'ready';data:StageIO}

// Payloads are fetched only for the selected stage, never via shared trace
// data or a browser-wide query cache. Abort when the row closes or changes.
export function StageIODetail(props:StageIORef){
  return <StageIORead key={JSON.stringify([props.sessionId,props.requestRef,props.stageId,props.canRead])} {...props}/>
}
export function ToolIODetail(props:ToolIORef){
  return <StageIORead key={JSON.stringify([props.sessionId,props.requestRef,props.canRead,props.status])} {...props} stageId="" tool/>
}
function StageIORead({sessionId,requestRef,stageId,canRead=true,tool=false}:StageIORef&{tool?:boolean}){
  const name=tool?'工具':'Stage'
  const [result,setResult]=useState<ReadState>()
  const [retry,setRetry]=useState(0)
  const [expanded,setExpanded]=useState<Field>()
  useEffect(()=>{
    setResult(undefined);setExpanded(undefined)
    if(!canRead||!sessionId||!requestRef)return
    const controller=new AbortController()
    setResult({kind:'loading'})
    const path='/api/me/sessions/'+encodeURIComponent(sessionId)+(tool?'/tool-io/'+encodeURIComponent(requestRef):'/stage-io/'+encodeURIComponent(requestRef)+'/'+encodeURIComponent(stageId))
    void request<StageIO>(path,undefined,undefined,undefined,controller.signal).then(data=>{
      if(controller.signal.aborted)return
      if(!data||!['recorded','partial','unavailable'].includes(data.status)||!Array.isArray(data.fields))throw Error('invalid_stage_io')
      setResult({kind:'ready',data:{...data,fields:data.fields.filter(f=>typeof f.label==='string'&&typeof f.value==='string'&&(!tool||f.label==='输入'||f.label==='输出'))}})
    }).catch(error=>{
      if(controller.signal.aborted)return
      if(error instanceof ApiError&&error.status===403)setResult({kind:'forbidden'})
      else if(error instanceof ApiError&&error.status===404)setResult({kind:'ready',data:{status:'unavailable',fields:[]}})
      else setResult({kind:'error'})
    })
    return ()=>controller.abort()
  },[sessionId,requestRef,stageId,canRead,retry,tool])
  const state=!canRead?'forbidden':!sessionId||!requestRef?'unavailable':result?.kind??'loading'
  const data=result?.kind==='ready'?result.data:undefined
  return <section className="stageIO" aria-label={name+" 输入与输出"}>
    <small className="stageIOState">{name} 输入与输出</small>
    {state==='forbidden'?<small role="status">无内容查看权限 · 仅显示性能计时。</small>:
      state==='loading'?<small role="status">正在读取 {name} 输入与输出…</small>:
      state==='error'?<div className="title"><small role="status">未能读取 {name} 内容</small><Button size="small" onClick={()=>setRetry(n=>n+1)}>重试</Button></div>:
      !data||data.status==='unavailable'||!data.fields.length?<small role="status">未记录 {name} 输入和输出（旧记录、未上报或内容已删除）。</small>:<>
        {data.status==='partial'&&<small role="status">部分内容未采集、已截断或被取消。</small>}
        {data.fields.filter(f=>typeof f.label==='string'&&typeof f.value==='string').map((f,i)=><section className="stageIOBlock" key={i}>
          <div className="stageIOHead"><b>{f.label}</b>{f.value!=='[音频]'&&<div className="tools">
            <CopyButton label={'复制 '+f.label} value={f.value} iconOnly/>
            <Button type="text" aria-label={'放大 '+f.label} title={'放大 '+f.label} icon={<Icon name="ArrowUpRight" size={16}/>} onClick={()=>setExpanded(f)}/>
          </div>}</div>
          <pre tabIndex={0}>{f.value}</pre>{f.truncated&&<small className="stageIOTruncated">内容已截断</small>}{f.redacted&&<small className="stageIOTruncated">敏感内容已脱敏</small>}
        </section>)}
        <small>{tool?"仅本次调用已记录且允许查看的内容。":"仅本请求的实际可观测内容。音频仅显示占位符。"}</small>
      </>}
    {expanded&&<Dialog title={expanded.label} open footer={null} onCancel={()=>setExpanded(undefined)} width="min(780px, calc(100% - 2 * var(--od-space-4)))">
      <div className="stageIOExpanded"><pre tabIndex={0}>{expanded.value}</pre>{expanded.truncated&&<small>内容已截断</small>}{expanded.redacted&&<small>敏感内容已脱敏</small>}<CopyButton label={'复制 '+expanded.label} value={expanded.value}/></div>
    </Dialog>}
  </section>
}
