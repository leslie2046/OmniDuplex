import {useEffect,useRef,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Drawer,Empty,Notice,Select,Spin} from './ui'
import {formatTime,request,type Session} from './client'
import type {ApiBody,ApiResponse} from './api-contract'

const root='/api/admin/inference/stage-logs' as const
type Body=ApiBody<typeof root,'post'>
type Preview=ApiResponse<typeof root,'post'>
type Lines=NonNullable<Body['lines']>
type Target=Omit<Body,'lines'>

export function useStageLogTargets(session:Session,enabled:boolean){
  return useQuery({queryKey:['stage-log-targets',session.user.id],
    queryFn:()=>request<ApiResponse<'/api/admin/inference/stage-logs/targets'>>(root+'/targets'),
    enabled:enabled&&session.user.role==='admin'})
}

export function StageLogButton({target,label,session,compact=false}:{target:Target;label:string;session:Session;compact?:boolean}){
  const [open,setOpen]=useState(false)
  const [lines,setLines]=useState<Lines>(100)
  const [data,setData]=useState<Preview|null>(null)
  const [pending,setPending]=useState(false)
  const [error,setError]=useState('')
  const active=useRef<AbortController|null>(null)
  const trigger=useRef<HTMLElement|null>(null)
  useEffect(()=>()=>active.current?.abort(),[])
  function close(){
    active.current?.abort()
    active.current=null
    setOpen(false)
    setData(null)
    setError('')
    setPending(false)
    setLines(100)
  }
  async function load(){
    if(active.current)return
    const controller=new AbortController()
    active.current=controller
    setPending(true)
    setData(null)
    setError('')
    try{
      const value=await request<Preview>(root,session.csrf,{...target,lines},'POST',controller.signal)
      if(!controller.signal.aborted)setData(value)
    }catch{
      if(!controller.signal.aborted)setError('日志读取失败，请检查容器、Agent 版本和访问配置。')
    }finally{
      if(active.current===controller){
        active.current=null
        setPending(false)
      }
    }
  }
  return <>
    <Button type="link" size={compact?"small":"middle"} aria-label={'查看 '+label+' 日志'} onClick={e=>{trigger.current=e.currentTarget;setOpen(true)}}>{compact?'日志':'查看日志'}</Button>
    <Drawer open={open} title={label+' · Stage 日志'} returnFocus={trigger} footer={<Button onClick={close}>关闭日志</Button>} onClose={close}>
      <div className="appForm">
        <dl><dt>实例</dt><dd>{target.monitor_id}</dd><dt>容器</dt><dd><code>{target.replica}</code></dd></dl>
        <Notice>日志仅供授权管理员诊断。敏感信息过滤不能保证完全脱敏；每次读取均记录访问审计，不保存日志内容。</Notice>
        <div className="tools"><Select aria-label="日志行数" value={lines} disabled={pending}
          options={[50,100,200].map(n=>({value:n,label:'最近 '+n+' 行'}))}
          onChange={(value:Lines)=>{setLines(value);setData(null);setError('')}}/>
          <Button type="primary" loading={pending} disabled={pending} onClick={()=>{void load()}}>{data?'刷新日志':'读取日志'}</Button></div>
        {error&&<Alert type="error" message={error}/>}
        {pending&&<Spin/>}
        {open&&data&&<>
          <small>采样：{formatTime(data.sampled_at)} · 返回 {data.lines.length} 行</small>
          {data.truncated&&<Alert type="warning" message="日志达到大小限制，部分内容已截断。"/>}
          {data.lines.length?<pre className="snippet stageLogPreview" tabIndex={0} aria-label="Stage 日志内容">{data.lines.join('\n')}</pre>:<Empty description="没有可读取的日志"/>}
        </>}
      </div>
    </Drawer>
  </>
}
