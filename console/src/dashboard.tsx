import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Drawer, Empty, Icon, Input, Notice, Pagination, Select, Spin, Table, Trend } from './ui'
import { formatTime, request, type Session } from './client'
import { useRef } from 'react'
import wave from '../.generated/wave.svg?raw'
import './dashboard.css'
import { SessionPerformance, ms } from './performance'

type DashboardApp={id:string;name:string;owner:string;owned:boolean}
type Row={id:string;app_id:string;app_name:string|null;owner:string;owned:boolean;source:'browser'|'sdk';status:'open'|'ended'|'failed';started_at:string;ended_at:string|null;duration_seconds:number|null;avg_ttfa_ms?:number|null}
type Dashboard={apps:DashboardApp[];start:string;end:string;sessions:number;closed_duration_seconds:number;browser_sessions:number;sdk_sessions:number;hours:{hour:string;sessions:number;responses?:number}[];rows:Row[];total:number;responses?:number;linked_inputs?:number;input_tokens?:number|null;output_tokens?:number|null;token_samples?:number;avg_ttfa_ms?:number|null;ttfa_samples?:number;ready_sessions?:number;measured_attempts?:number}
const utcDate=(offset=0)=>new Date(Date.now()-offset*86400000).toISOString().slice(0,10)
const statuses={open:'未结束',ended:'已结束',failed:'失败'}
const channels={browser:'浏览器',sdk:'SDK'}
const number=(n:number)=>n.toLocaleString('zh-CN')
const badge=(r:Row)=><span className={'state '+(r.status==='failed'?'pending':'')}>{statuses[r.status]}</span>
const appName=(r:Row)=>r.app_name||r.app_id
const duration=(n:number|null)=>n===null?'—':Math.floor(n/3600)+':'+String(Math.floor(n/60)%60).padStart(2,'0')+':'+String(n%60).padStart(2,'0')

export default function DashboardPanel({session}:{session:Session}){
  const admin=session.user.role==='admin'
  const [app,setApp]=useState('')
  const [period,setPeriod]=useState('1')
  const [start,setStart]=useState(utcDate())
  const [end,setEnd]=useState(utcDate())
  const [page,setPage]=useState(1)
  const [q,setQuery]=useState('')
  const [detail,setDetail]=useState<Row>()
  const trigger=useRef<HTMLElement|null>(null)
  const today=utcDate()
  const lower=period==='custom'?start:utcDate(Number(period)-1)
  const upper=period==='custom'?end:today
  const valid=Boolean(lower&&upper&&lower<=upper&&upper<=today&&Date.parse(upper)-Date.parse(lower)<=30*86400000)
  const params=new URLSearchParams({start:lower,end:upper,page:String(page)})
  if(app)params.set('app_id',app)
  if(q.trim())params.set('q',q.trim())
  const query=useQuery({queryKey:['dashboard',session.user.id,session.user.role,params.toString()],queryFn:()=>request<Dashboard>('/api/me/dashboard?'+params),enabled:valid,refetchInterval:detail?false:30000})
  const data=query.data
  const clear=()=>{setApp('');setPeriod('1');setStart(today);setEnd(today);setPage(1);setQuery('')}
  const action=(row:Row)=><Button type="link" icon={<Icon name="ChevronRight" size={16}/>} onClick={e=>{trigger.current=e.currentTarget;setDetail(row)}}>详情</Button>
  return <>
    <div className="title"><div><h1>仪表盘</h1><small>{admin?'平台视图 · 当前身份域':'个人视图 · 本人应用'}</small></div><div className="tools"><Button href="#apps/create" icon={<Icon name="Plus"/>}>创建应用</Button><Button type="primary" href="#playground" icon={<Icon name="Mic"/>}>在线调试</Button></div></div>
    <div className="title dashboardFilters"><h2>会话与用量</h2><div className="filters">
      <Select aria-label="筛选应用" value={app} options={[{value:'',label:'全部应用'},...(data?.apps||[]).map(a=>({value:a.id,label:a.name+(admin?' · '+a.owner:'')})),...(app&&!data?.apps.some(a=>a.id===app)?[{value:app,label:app}]:[])]} onChange={v=>{setApp(v);setPage(1)}}/>
      <Select aria-label="时间范围" value={period} options={[{value:'1',label:'今天'},{value:'7',label:'近 7 天'},{value:'30',label:'近 30 天'},{value:'custom',label:'自定义日期'}]} onChange={v=>{setPeriod(v);setPage(1)}}/>
      <Button type="link" icon={<Icon name="RotateCcw" size={16}/>} onClick={clear}>重置</Button>
    </div></div>
    {period==='custom'&&<div className="filters dashboardDates"><label>开始日期<Input type="date" value={start} max={today} onChange={e=>{setStart(e.target.value);setPage(1)}}/></label><label>结束日期<Input type="date" value={end} max={today} onChange={e=>{setEnd(e.target.value);setPage(1)}}/></label></div>}
    <small>统计日期及小时使用 UTC；最多 31 个自然日，按连接开始时间归属。</small>
    {!valid?<Alert type="warning" message="请选择有效日期，范围不超过 31 天且不得晚于今天。"/>:query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取仪表盘数据" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>:data&&<>
      {!admin&&!data.apps.length&&!data.sessions?<section className="panel appOnboarding"><div><h2>开始第一次通话</h2><p>创建应用后即可在 Playground 测试语音和文本对话。</p><Button type="primary" href="#apps/create" icon={<Icon name="Plus"/>}>创建应用</Button></div><div className="appOnboardingWave" aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/></section>:null}
      <div className="dashboardStats">{[
        ['会话数',number(data.sessions),'次','已授权连接尝试'],
        ['已关联输入',number(data.linked_inputs??0),'轮','仅有明确输入关联的响应；不重复计续轮'],
        ['Token 用量',data.token_samples?number((data.input_tokens??0)+(data.output_tokens??0)):'—','',data.token_samples?data.token_samples+' 个响应有计数':'暂无真实计数'],
        ['通话时长',number(Math.round(data.closed_duration_seconds/60)),'分钟','仅已结束连接'],
        ['平均首音延迟',data.avg_ttfa_ms??'—','ms',(data.ttfa_samples??0)+' 个已完成响应样本'],
        ['连接成功率',data.measured_attempts?Math.round(100*(data.ready_sessions??0)/data.measured_attempts):'—','%',(data.measured_attempts??0)+' 次可判定连接']
      ].map(([label,value,unit,note])=><section className="panel dashboardKpi" key={label}><small>{label}</small><div><b>{value}</b> <small>{unit}</small></div><small>{note}</small></section>)}</div>
      <div className="dashboardPair"><section className="panel"><h2>每小时会话数</h2><Trend title="会话趋势（UTC）" points={data.hours.map(h=>({label:h.hour.slice(5,16).replace('T',' '),value:h.sessions}))}/></section><section className="panel"><h2>每小时模型响应数</h2>{data.responses?<Trend title="响应趋势（按连接开始小时 UTC）" series="turns" points={data.hours.map(h=>({label:h.hour.slice(5,16).replace('T',' '),value:h.responses??0}))}/>:<Empty description="暂无已采集响应"/>}</section></div>
      <div className="dashboardPair"><section className="panel"><h2>用量分布</h2>{[['浏览器',data.browser_sessions],['SDK',data.sdk_sessions]].map(([name,n])=><div className="dashboardMeter" key={name}><span>{name}</span><progress max={Math.max(1,data.sessions)} value={Number(n)}/><b>{data.sessions?Math.round(Number(n)*100/data.sessions):0}%</b></div>)}<Notice>按实际接入方式统计；历史推理模式未记录，暂不按当前模式反推历史数据。</Notice></section><section className="panel"><h2>Token 明细</h2>{data.token_samples?<><dl><dt>输入 Token</dt><dd>{number(data.input_tokens??0)}</dd><dt>输出 Token</dt><dd>{number(data.output_tokens??0)}</dd></dl><Notice>仅合计已上报计数，不代表全量计费；模型续轮可重复使用上下文。</Notice></>:<Empty description="暂无已上报 Token 计数"/>}</section></div>
      <section className="panel"><div className="title"><h2>会话记录</h2><Button icon={<Icon name="RotateCcw" size={16}/>} loading={query.isFetching} onClick={()=>query.refetch()}>刷新</Button></div>
        <div className="filters"><Input allowClear prefix={<Icon name="Search"/>} placeholder="搜索会话 ID、应用或所有人" aria-label="搜索会话 ID、应用或所有人" value={q} maxLength={100} onChange={e=>{setQuery(e.target.value);setPage(1)}}/></div>
        {!data.rows.length?<Empty description="没有匹配的会话"/>:<><div className="wide"><Table<Row> flat rowKey="id" dataSource={data.rows} pagination={false} columns={[
          {title:'会话 ID',render:(_,r)=><code title={r.id}>{r.id.slice(0,12)}…{r.id.slice(-6)}</code>},
          {title:admin?'应用 / 所有人':'应用',render:(_,r)=><>{appName(r)}{admin&&<small>{r.owner}</small>}</>},
          {title:'接入方式',render:(_,r)=>channels[r.source]},
          {title:'状态',render:(_,r)=>badge(r)},
          {title:'时长',render:(_,r)=>duration(r.duration_seconds)},
          {title:'平均首音延迟',render:(_,r)=>ms(r.avg_ttfa_ms)},
          {title:'开始时间',render:(_,r)=>formatTime(r.started_at)},
          {title:'操作',render:(_,r)=>action(r)}
        ]}/></div><div className="narrow">{data.rows.map(r=><article key={r.id}><div className="title"><code>{r.id.slice(0,12)}…{r.id.slice(-6)}</code>{badge(r)}</div><dl><dt>应用</dt><dd>{appName(r)}{admin&&<small>{r.owner}</small>}</dd><dt>接入方式</dt><dd>{channels[r.source]}</dd><dt>时长</dt><dd>{duration(r.duration_seconds)}</dd><dt>开始时间</dt><dd>{formatTime(r.started_at)}</dd></dl><div className="title">{action(r)}</div></article>)}</div></>}
        <div className="title"><small>共 {data.total} 条</small><Pagination simple current={page} total={data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
      </section>
    </>}
    <Drawer title="会话详情" open={!!detail} returnFocus={trigger} onClose={()=>setDetail(undefined)}>{detail&&<div className="userDetail"><code>{detail.id}</code><dl><dt>应用</dt><dd>{appName(detail)}</dd><dt>状态</dt><dd>{badge(detail)}</dd><dt>接入方式</dt><dd>{channels[detail.source]}</dd><dt>开始时间</dt><dd>{formatTime(detail.started_at)}</dd><dt>结束时间</dt><dd>{detail.ended_at?formatTime(detail.ended_at):'未记录'}</dd><dt>时长</dt><dd>{duration(detail.duration_seconds)}</dd></dl><Notice>未结束仅表示没有结束记录，不能据此确认连接仍在线。</Notice><SessionPerformance key={detail.id} sessionId={detail.id}/>{detail.owned&&detail.app_name&&<Button href={'#apps/'+detail.app_id+'/logs'}>查看应用日志</Button>}</div>}</Drawer>
  </>
}
