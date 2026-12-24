import {useEffect,useRef,useState} from 'react'
import {Alert,Button,Drawer,Empty,Icon,Notice,PageHeading,PageTabs,Select,Spin,Table,Tag} from './ui'
import {formatTime,type Session} from './client'
import {rules,useAlertHistory,ResolvedAlerts} from './inference-alert-history'
import {labels,useWebhookHistory} from './inference-webhooks'
import {alertDuration,alertLifecycles,type AlertEvent,type AlertState,type ResolvedAlert} from './alert-lifecycle'
import type {ApiResponse} from './api-contract'
import './inference.css'

type Delivery=ApiResponse<'/api/admin/inference/webhook-deliveries'>['deliveries'][number]
type RecordDetail={kind:'active';record:AlertState;trigger?:AlertEvent}|{kind:'history';record:ResolvedAlert}|{kind:'delivery';record:Delivery}
const severity=(value:string)=>value==='critical'?'严重':'警告'
const name=(rule:string)=>rules[rule]??rule
const date=(value?:string|null)=>value?formatTime(value):'—'
const identity=(record:AlertState|AlertEvent)=><div className="alertIdentity"><b>{name(record.rule)}</b><small>{record.service} · {record.subject}</small></div>
const activeStatus=<span className="state pending">未恢复</span>
const recoveredStatus=<span className="state active">已恢复</span>
const deliveryStatus=(record:Delivery)=><span className={'state '+(record.status==='sent'?'active':record.status==='failed'?'pending':'')}>{labels[record.status]}</span>

export default function AlertCenter({session,route}:{session:Session;route:string}){
  if(session.user.role!=='admin')return <Alert type="warning" message="需要管理员权限"/>
  return <Records session={session} route={route}/>
}
function Records({session,route}:{session:Session;route:string}){
  const tab=route==='/alerts/history'?'history':route==='/alerts/notifications'?'notifications':'active'
  const history=useAlertHistory(session.user.id,tab!=='notifications')
  const webhooks=useWebhookHistory(session,tab==='notifications')
  const [status,setStatus]=useState('all')
  const [detail,setDetail]=useState<RecordDetail|null>(null)
  const trigger=useRef<HTMLElement|null>(null)
  useEffect(()=>{setDetail(null)},[tab])
  const events=history.data?.events??[]
  const {open,resolved}=alertLifecycles(events)
  const states=history.data?.active??[]
  const engine=history.data?.engine
  const deliveries=webhooks.data?.deliveries??[]
  const [channelFilter,setChannelFilter]=useState('all')
  const filtered=deliveries.filter(d=>(status==='all'||d.status===status)&&(channelFilter==='all'||d.channel===channelFilter))
  const query=tab==='notifications'?webhooks:history
  const show=(detail:RecordDetail,element:HTMLElement)=>{trigger.current=element;setDetail(detail)}
  const action=(v:RecordDetail)=><Button size="small" type="link" onClick={e=>{e.stopPropagation();show(v,e.currentTarget)}}>详情</Button>
  const row=(v:RecordDetail)=>({className:'alertRecordRow',onClick:(e:React.MouseEvent<HTMLElement>)=>{
    const button=e.currentTarget.querySelector('button')
    show(v,button??e.currentTarget)
  }})
  const activeDetail=(a:AlertState):RecordDetail=>({kind:'active',record:a,trigger:open.get(a.alert_key)})
  const tabs=[{id:'active',label:'当前告警'+(history.isSuccess?' ('+states.length+')':''),href:'/alerts'},{id:'history',label:'历史告警',href:'/alerts/history'},{id:'notifications',label:'通知记录',href:'/alerts/notifications'}]
  return <div className="alertCenter">
    <div className="title"><PageHeading title="告警中心" description="查看当前故障、历史告警及通知投递记录。"/><div className="tools"><Button icon={<Icon name="RotateCcw"/>} loading={query.isFetching} onClick={()=>void query.refetch()}>{tab==='notifications'?'刷新通知':'刷新告警'}</Button><Button href="/settings/alerts" icon={<Icon name="Settings2"/>}>告警通知设置</Button></div></div>
    <PageTabs label="告警中心" items={tabs} current={tab}/>
    {query.isPending?<section className="panel"><Spin/></section>:query.isError?<Alert type="error" message={tab==='notifications'?'无法读取通知记录':'无法读取后台告警'} action={<Button onClick={()=>void query.refetch()}>重试</Button>}/>:tab==='notifications'?<>
      <div className="alertStats">{[['已送达',deliveries.filter(d=>d.status==='sent').length],['发送失败',deliveries.filter(d=>d.status==='failed').length],['待发送',deliveries.filter(d=>d.status==='pending'||d.status==='sending').length]].map(([label,count])=><section className="panel" key={label}><small>{label}</small><strong>{count}</strong></section>)}</div>
      <section className="panel" aria-label="通知记录"><div className="title"><h2>通知记录</h2><div className="tools"><Select aria-label="通知渠道" value={channelFilter} onChange={setChannelFilter} options={[{value:"all",label:"全部渠道"},...[...new Set(deliveries.map(d=>d.channel))].map(c=>({value:c,label:c}))]}/><Select aria-label="发送状态" value={status} onChange={setStatus} options={[{value:'all',label:'全部状态'},...Object.entries(labels).map(([value,label])=>({value,label}))]}/></div></div>
        {filtered.length?<><div className="alertRecordWide"><Table<Delivery> flat rowKey="id" dataSource={filtered} onRow={d=>row({kind:'delivery',record:d})} pagination={{pageSize:10,hideOnSinglePage:true}} columns={[
          {title:'通知渠道 / 事件',render:(_,d)=><div className="alertIdentity"><b>{d.channel}{d.kind!=='test'&&d.rule?' · '+name(d.rule):''}</b><small>{d.kind==='test'?'测试通知':'事件 #'+d.event_id+(d.transition==='firing'?' · 触发':d.transition==='resolved'?' · 恢复':'')}</small></div>},{title:'事件类型',render:(_,d)=>d.kind==='test'?'测试':d.transition==='firing'?'触发':d.transition==='resolved'?'恢复':'—'},{title:'告警级别',render:(_,d)=>d.kind==='test'||!d.severity?'—':severity(d.severity)},{title:'发送状态',render:(_,d)=>deliveryStatus(d)},{title:'尝试次数',dataIndex:'attempts',align:'right'},{title:'创建时间',render:(_,d)=>date(d.created_at)},{title:'完成时间',render:(_,d)=>date(d.finished_at)},{title:'操作',render:(_,d)=>action({kind:'delivery',record:d})}
        ]}/></div><div className="alertRecordNarrow">{filtered.map(d=><article key={d.id}><div className="title"><b>{d.channel} · {d.kind==='test'?'测试通知':'#'+d.event_id}</b>{deliveryStatus(d)}</div><small>{date(d.created_at)} · 已尝试 {d.attempts} 次</small>{action({kind:'delivery',record:d})}</article>)}</div></>:<Empty description={deliveries.length?'没有符合筛选条件的通知':'暂无通知记录'}/>}
        <small>最近 30 天记录；失败最多尝试 5 次。通知渠道在系统设置中管理。</small>
      </section></>:<>
      <div className="alertStats"><section className="panel"><small>当前告警</small><strong>{states.length}</strong><small>尚未恢复</small></section><section className="panel"><small>严重告警</small><strong>{states.filter(a=>a.severity==='critical').length}</strong><small>当前告警中</small></section><section className="panel"><small>告警引擎</small><b className={'state '+(engine?.status==='running'?'active':'pending')}>{engine?.status==='running'?'正常':engine?.status==='stale'?'心跳过期':'未知'}</b><small>最后检测 {date(engine?.last_success)} · {engine?.observations??'—'} 项观测</small></section></div>
      {engine?.status!=='running'&&<Alert type="warning" message={engine?.status==='stale'?'后台告警引擎心跳过期':'后台告警引擎状态未知'} description="记录可能已过期；不能根据空列表判定健康。"/>}
      <section className="panel" aria-label={tab==='active'?'当前告警':'历史告警'}><div className="title"><h2>{tab==='active'?'当前告警':'历史告警'}</h2><small>{tab==='active'?states.length+' 条未恢复':'最近 30 天 · 已恢复'}</small></div>
      {tab==='active'?(states.length?<><div className="alertRecordWide"><Table<AlertState> flat dataSource={states} rowKey={a=>a.alert_key||JSON.stringify([a.service,a.subject,a.rule])} onRow={a=>row(activeDetail(a))} pagination={{pageSize:10,hideOnSinglePage:true}} columns={[
        {title:'告警名称 / 服务',render:(_,a)=>identity(a)},{title:'级别',render:(_,a)=><Tag>{severity(a.severity)}</Tag>},{title:'触发时间',render:(_,a)=>date(open.get(a.alert_key)?.created_at)},{title:'最后有效观测',render:(_,a)=>date(a.last_evaluation)},{title:'状态',render:()=>activeStatus},{title:'操作',render:(_,a)=>action(activeDetail(a))}
      ]}/></div><div className="alertRecordNarrow">{states.map((a,i)=><article key={a.alert_key||i}><div className="title">{identity(a)}{activeStatus}</div><small>{severity(a.severity)} · 最后有效观测 {date(a.last_evaluation)}</small>{action(activeDetail(a))}</article>)}</div></>:<Empty description="暂无当前告警"/>):
      <ResolvedAlerts resolved={resolved} show={show}/>}
      <small>{tab==='active'?'缺少有效观测时保留当前告警，不自动判定恢复。':'最多关联最近 100 条事件；触发记录缺失时不估算持续时间。'}</small></section>
    </>}
    <Drawer open={detail!==null} title={detail?.kind==='delivery'?'通知详情':'告警详情'} returnFocus={trigger} onClose={()=>setDetail(null)}>
      {detail?.kind==='active'?<div className="appForm"><h3>{name(detail.record.rule)}</h3><dl><dt>推理服务</dt><dd>{detail.record.service}</dd><dt>观测对象</dt><dd>{detail.record.subject}</dd><dt>告警级别</dt><dd>{severity(detail.record.severity)}</dd><dt>状态</dt><dd>{activeStatus}</dd><dt>触发时间</dt><dd>{date(detail.trigger?.created_at)}</dd><dt>最后有效观测</dt><dd>{date(detail.record.last_evaluation)}</dd></dl>{detail.trigger?<EventLine event={detail.trigger}/>:<Notice>触发事件不在返回的历史窗口内。</Notice>}</div>:
        detail?.kind==='history'?<div className="appForm"><h3>{name(detail.record.recovery.rule)}</h3><dl><dt>推理服务</dt><dd>{detail.record.recovery.service}</dd><dt>观测对象</dt><dd>{detail.record.recovery.subject}</dd><dt>级别</dt><dd>{severity(detail.record.recovery.severity)}</dd><dt>状态</dt><dd>{recoveredStatus}</dd><dt>持续时间</dt><dd>{alertDuration(detail.record.trigger,detail.record.recovery)}</dd></dl><h3>告警事件</h3>{detail.record.trigger?<EventLine event={detail.record.trigger}/>:<Notice>触发事件不在返回的历史窗口内。</Notice>}<EventLine event={detail.record.recovery}/></div>:
        detail?.kind==='delivery'?<div className="appForm"><dl><dt>通知 ID</dt><dd>#{detail.record.id}</dd><dt>通知渠道</dt><dd>{detail.record.channel}</dd><dt>告警事件</dt><dd>{detail.record.kind==='test'?'测试通知':'#'+detail.record.event_id}</dd><dt>事件类型</dt><dd>{detail.record.kind==='test'?'测试':detail.record.transition==='firing'?'触发':detail.record.transition==='resolved'?'恢复':'—'}</dd><dt>告警规则</dt><dd>{detail.record.kind==='test'?'—':detail.record.rule?name(detail.record.rule):'—'}</dd><dt>告警级别</dt><dd>{detail.record.kind==='test'?'—':detail.record.severity?severity(detail.record.severity):'—'}</dd><dt>状态</dt><dd>{deliveryStatus(detail.record)}</dd><dt>尝试次数</dt><dd>{detail.record.attempts}</dd><dt>创建时间</dt><dd>{date(detail.record.created_at)}</dd><dt>完成时间</dt><dd>{date(detail.record.finished_at)}</dd><dt>下次尝试</dt><dd>{detail.record.status==='pending'?date(detail.record.next_attempt):'—'}</dd><dt>错误代码</dt><dd>{detail.record.error_code??'—'}</dd></dl><Notice>当前接口仅提供最终投递状态与累计尝试次数，不提供每次发送正文或签名密钥。</Notice></div>:null}
    </Drawer>
  </div>
}
function EventLine({event}:{event:AlertEvent}){return <article><b>{event.transition==='firing'?'触发':'恢复'} · #{event.id}</b><small>{date(event.created_at)} · {event.subject}</small></article>}
