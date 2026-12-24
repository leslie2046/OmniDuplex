import {useRef,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Notice,Spin,Tag} from './ui'
import {formatTime,request,type Session} from './client'
import type {ApiBody,ApiResponse} from './api-contract'

const root='/api/admin/inference/native-probes' as const
type Inventory=ApiResponse<typeof root>
type Result=Inventory[number]
type Body=ApiBody<'/api/admin/inference/native-probes/{monitor_id}','post'>
const labels:Record<Result['state'],string>={running:'探测运行中',passed:'实际生成通过',failed:'实际生成未通过',unknown:'探测结果未知'}
const codes:Record<string,string>={native_error:'Native 返回错误',handshake_missing:'未收到会话创建事件',no_response:'未生成回复',output_limit:'输出超出安全限制',invalid_audio:'音频格式无效',incomplete:'回复未完成',unexpected_text:'未生成预期测试标识',missing_audio:'未生成音频',event_limit:'事件数量超出限制',timeout:'探测超时',connection_failed:'连接失败',invalid_event:'事件格式无效',worker_interrupted:'探测进程可能已中断'}
const ms=(value:number|null)=>value===null?'—':value+' ms'

export default function NativeProbe({session,monitorId,drained}:{session:Session;monitorId:string;drained:boolean}){
  const key=['native-probes',session.user.id]
  const client=useQueryClient()
  const query=useQuery({queryKey:key,queryFn:()=>request<Inventory>(root),refetchInterval:5000})
  const result=query.data?.find(r=>r.monitor_id===monitorId)
  const active=query.data?.some(r=>r.state==='running')??false
  const [draft,setDraft]=useState<Body|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const guard=useRef(false)
  const cooling=result&&Date.now()-Date.parse(result.started_at)<30000
  function open(mode:Body['mode']){
    setError('')
    setDraft({id:crypto.randomUUID().replaceAll('-',''),mode,confirm:true})
  }
  async function submit(){
    if(!draft||guard.current||!drained)return
    guard.current=true
    setBusy(true)
    setError('')
    try{
      const updated=await request<Result>(root+'/'+encodeURIComponent(monitorId),session.csrf,draft,'POST')
      client.setQueryData<Inventory>(key,old=>[...(old??[]).filter(r=>r.monitor_id!==monitorId),updated])
      setDraft(null)
    }catch(e){
      setError(e instanceof Error?e.message:'探测提交结果未知，请先刷新状态')
    }finally{
      guard.current=false
      setBusy(false)
      void client.invalidateQueries({queryKey:key})
      void client.invalidateQueries({queryKey:['instance-maintenance',session.user.id]})
    }
  }
  const blocked=!drained||query.isPending||query.isError||active||busy||!!cooling
  return <section aria-label="Native 实际生成探测">
    <div className="title"><h3>Native 实际生成探测</h3>{result&&!query.isError&&<Tag>{labels[result.state]}</Tag>}</div>
    <Notice>仅在维护排空后执行固定合成测试，不使用用户消息。文本与音频模式验证文本输入到模型生成及语音输出，不覆盖麦克风、流式 ASR、打断或完整双工链路。首字、首音是 Native 直连探测端观测，不计入网关 TTFT/TTFA。</Notice>
    {query.isPending?<Spin/>:query.isError?<Alert type="error" message="无法读取探测结果" action={<Button onClick={()=>{void query.refetch()}}>重试</Button>}/>:<>
      {result?<dl>
        <dt>最近探测</dt><dd>{formatTime(result.started_at)} · {result.mode==='text'?'文本':'文本与音频'}</dd>
        <dt>直连首字</dt><dd>{ms(result.ttft_ms)}</dd><dt>直连首音</dt><dd>{ms(result.ttfa_ms)}</dd><dt>总耗时</dt><dd>{ms(result.total_ms)}</dd>
        {result.code&&result.code!=='ok'&&<><dt>结果原因</dt><dd>{codes[result.code]??'未确认'}</dd></>}
      </dl>:<Notice>尚无实际生成探测记录。</Notice>}
      {!drained&&<Notice>请先暂停接入并等待网关会话排空。</Notice>}
      {active&&<Notice>已有探测在执行；期间服务端禁止恢复接入或提交新的 Stage 重启。</Notice>}
      {result?.state==='unknown'&&<Notice>请人工确认 Native 上没有残留测试会话，再重新探测或恢复接入。</Notice>}
      <div className="tools">
        <Button disabled={blocked} onClick={()=>open('text')}>文本探测</Button>
        <Button disabled={blocked} onClick={()=>open('text_audio')}>文本与音频探测</Button>
        <Button onClick={()=>{void query.refetch()}}>刷新探测结果</Button>
      </div>
    </>}
    <Dialog open={!!draft} title="确认实际生成探测" okText="执行探测" confirmLoading={busy} closable={!busy} keyboard={!busy}
      cancelButtonProps={{disabled:busy}} onCancel={()=>{if(!busy)setDraft(null)}} onOk={()=>{void submit()}}>
      <p>实例：{monitorId}。测试会实际占用模型资源，最长约 30 秒。确认没有绕过网关的活动请求。</p>
      <p>探测通过不会自动恢复接入；请结合最新监控和真实业务验证决定是否恢复。</p>
      {error&&<Alert type="error" message={error}/>}
    </Dialog>
  </section>
}
