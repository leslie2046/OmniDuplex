import {useRef,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Notice,Select,Spin,Tag} from './ui'
import {formatTime,request,type Session} from './client'
import type {ApiBody,ApiResponse} from './api-contract'

const root='/api/admin/inference/rolling-jobs' as const
type Job=ApiResponse<typeof root>[number]
type Body=ApiBody<typeof root,'post'>
type Targets=ApiResponse<'/api/admin/inference/rolling-jobs/targets'>
const terminal=(job:Job)=>['completed','failed','stopped'].includes(job.state)
const labels:Record<Job['state'],string>={queued:'等待健康实例',draining:'正在排空',restarting:'重启与注册中',checking:'等待健康恢复',probing:'实际生成探测',restoring:'正在恢复接入',completed:'滚动重启完成',failed:'滚动任务失败',stopped:'滚动任务已停止'}

export default function RollingJobs({session,service,restartBlocked=false}:{session:Session;service:string;restartBlocked?:boolean}){
  const enabled=service==='aura'||service==='cascade'
  const key=['rolling-jobs',session.user.id]
  const client=useQueryClient()
  const targets=useQuery({queryKey:['rolling-targets',session.user.id],queryFn:()=>request<Targets>(root+'/targets'),enabled})
  const history=useQuery({queryKey:key,queryFn:()=>request<Job[]>(root),enabled,refetchInterval:5000})
  const target=targets.data?.find(t=>t.service===service)
  const rows=(history.data??[]).filter(j=>j.service===service)
  const active=history.data?.find(j=>!terminal(j))
  const [selected,setSelected]=useState<Body['stage']>()
  const [draft,setDraft]=useState<Body|null>(null)
  const [stop,setStop]=useState<Job|null>(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const guard=useRef(false)
  const stage=selected&&target?.stages.includes(selected)?selected:target?.stages[0]
  async function submit(){
    if(!draft||guard.current||restartBlocked)return
    guard.current=true
    setBusy(true)
    setError('')
    try{
      const job=await request<Job>(root,session.csrf,draft,'POST')
      client.setQueryData<Job[]>(key,old=>[job,...(old??[]).filter(j=>j.id!==job.id)])
      setDraft(null)
    }catch(e){setError(e instanceof Error?e.message:'提交结果未知，请刷新任务')}
    finally{
      guard.current=false
      setBusy(false)
      void client.invalidateQueries({queryKey:key})
    }
  }
  async function stopJob(){
    if(!stop||guard.current)return
    guard.current=true
    setBusy(true)
    setError('')
    try{
      const job=await request<Job>(root+'/'+stop.id+'/stop',session.csrf,{confirm:true},'POST')
      client.setQueryData<Job[]>(key,old=>(old??[]).map(j=>j.id===job.id?job:j))
      setStop(null)
    }catch(e){setError(e instanceof Error?e.message:'停止请求结果未知，请刷新任务')}
    finally{guard.current=false;setBusy(false);void client.invalidateQueries({queryKey:key})}
  }
  if(!enabled||(!target&&!rows.length&&!targets.isError&&!history.isError&&!targets.isPending&&!history.isPending))return null
  return <section className="panel" aria-label="自动滚动重启">
    <div className="title"><h2>自动滚动重启</h2><Tag>逐实例 · {target?.release_image?'Stage 或版本':'单 Stage'}</Tag></div>
    <Notice>仅支持配置独占端点和 Control Agent 的同服务路由池。按服务端配置顺序逐个重启，必须排空、保留健康备用实例、通过健康检查和实际文本与音频生成探测才恢复接入。失败或停止时保留当前维护状态，不会强制断开或自动重发重启。</Notice>
    {targets.isPending||history.isPending?<Spin/>:targets.isError||history.isError?
      <Alert type="error" message="无法读取滚动任务" action={<Button onClick={()=>{void targets.refetch();void history.refetch()}}>重试</Button>}/>:<>
        {active&&active.service!==service&&<Notice>其他服务正在滚动维护；同一身份域只允许一个任务。</Notice>}
        {target&&stage&&<div className="tools">
          <Select aria-label="滚动重启 Stage" value={stage} disabled={!!active||busy||restartBlocked} options={target.stages.map(value=>({value,label:value==='release'?'整实例版本发布':value}))} onChange={(v:Body['stage'])=>setSelected(v)}/>
          <Button danger disabled={!!active||busy||restartBlocked} onClick={()=>{setError('');setDraft({id:crypto.randomUUID().replaceAll('-',''),service:target.service,stage,confirm:true,...(stage==='release'?{expected_release_ref:target.release_ref}: {})})}}>{stage==='release'?'启动滚动版本发布':'启动滚动重启'}</Button>
          <Button onClick={()=>{void history.refetch()}}>刷新任务</Button>
        </div>}
        {stage==='release'&&target?.release_image&&<section aria-label="批准的发布版本"><h3>批准的发布版本</h3><pre className="snippet">{target.release_image}</pre><Notice>每台宿主机须提前配置并拉取同一固定 digest。逐实例重建全部 Head/Stage；不更新控制台、WebUI 或部署配置，不自动回滚。</Notice></section>}
        {rows.length?rows.slice(0,10).map(job=><article key={job.id}>
          <div className="title"><b>{job.stage==='release'?'整实例版本发布':job.stage} · {job.monitors.length} 个实例</b><Tag>{job.stage==='release'&&job.state==='completed'?'版本发布完成':labels[job.state]}</Tag></div>
          <small>已完成 {job.cursor} / {job.monitors.length} · {formatTime(job.created_at)}</small>
          <ol>{job.monitors.map((name,i)=><li key={name}>{name} · {i<job.cursor?'已恢复':i===job.cursor?labels[job.state]:'尚未执行'}</li>)}</ol>
          {job.release_ref&&<small>发布指纹：{job.release_ref.slice(0,16)}</small>}
          {job.code&&<small>状态码：{job.code}</small>}
          {job.state==='failed'||job.state==='stopped'?<Notice>后续实例未执行。请在实例维护和 Stage 任务记录中核查当前实例，确认安全后手动恢复。</Notice>:null}
          {!terminal(job)&&<Button danger disabled={busy||job.stop_requested} onClick={()=>{setError('');setStop(job)}}>{job.stop_requested?'停止请求已提交':'停止后续任务'}</Button>}
        </article>):<Notice>暂无自动滚动任务。</Notice>}
      </>}
    <Dialog open={!!draft} danger title={draft?.stage==='release'?'确认启动滚动版本发布':'确认启动自动滚动重启'} okText="启动任务" confirmLoading={busy} okButtonProps={{disabled:restartBlocked}} closable={!busy} keyboard={!busy}
      cancelButtonProps={{disabled:busy}} onCancel={()=>{if(!busy)setDraft(null)}} onOk={()=>{void submit()}}>
      <p>{draft?.stage==='release'?'整实例版本发布（Head 与全部 Native Stage）':'Stage：'+draft?.stage}。按以下顺序执行，每次只维护一个实例。</p>
      {draft?.stage==='release'&&<pre className="snippet">{target?.release_image}</pre>}
      <ol>{target?.monitors.map(name=><li key={name}>{name}</li>)}</ol>
      <Alert type="warning" message="确认备用实例具备承接容量，已阻断绕过网关的入口，且没有其他本地维护命令。任务提交后由服务器执行，关闭浏览器不会停止任务。"/>
      {error&&<Alert type="error" message={error}/>}
    </Dialog>
    <Dialog open={!!stop} danger title="确认停止后续滚动任务" okText="停止后续任务" confirmLoading={busy} closable={!busy} keyboard={!busy}
      cancelButtonProps={{disabled:busy}} onCancel={()=>{if(!busy)setStop(null)}} onOk={()=>{void stopJob()}}>
      <p>已经发送的重启或探测不会被强制取消。当前实例可能继续处于维护状态，需要管理员核查后手动处理。</p>
      {error&&<Alert type="error" message={error}/>}
    </Dialog>
  </section>
}
