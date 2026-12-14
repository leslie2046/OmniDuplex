import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Notice, Select, Spin, Table, Tag } from './ui'
import { request, formatTime, type Session } from './client'
import { appModes } from './app-modes'
import './inference.css'

type Mode=keyof typeof appModes
type Service={id:Mode;configured:boolean;gateway_supported:boolean;native_model:string|null;health:'healthy'|'unreachable'|'unknown'|'unconfigured'|'unsupported';bound_apps:number;enabled_apps:number}
type Inventory={sampled_at:string;services:Service[]}
const healthNames={healthy:'健康端点正常',unreachable:'健康探测失败',unknown:'健康状态未知',unconfigured:'未配置',unsupported:'网关待接入'}
const icons={ 'cascade-local':'Cpu','cascade-api':'Cloud','minicpm-o':'AudioLines',aura:'AudioLines'} as const
const route=(id:Mode)=>'#services/'+id
const badge=(s:Service)=><span className={'state '+(s.health==='healthy'?'active':s.health==='unreachable'?'pending':'')}>{healthNames[s.health]}</span>
const endpoint=()=>{const url=new URL('/v1/realtime',location.origin);url.protocol=url.protocol==='https:'?'wss:':'ws:';return url.toString()}
const stageReference:Record<Mode,string[]>={
  'cascade-local':['ASR','Judge','LLM','Talker','Code2Wav'],
  'cascade-api':['ASR','Judge','LLM API','Talker','Code2Wav'],
  'minicpm-o':['端到端'],
  aura:[]
}
function Endpoint({value}:{value:string}){
  const [status,setStatus]=useState('')
  return <><pre className="snippet" tabIndex={0}>{value}</pre><div className="tools"><Button icon={<Icon name="Copy"/>} onClick={async()=>{try{await navigator.clipboard.writeText(value);setStatus('已复制')}catch{setStatus('请手动复制')}}}>{status||'复制地址'}</Button></div></>
}

export default function InferencePanel({session,serviceId}:{session:Session;serviceId?:string}){
  const [showModels,setShowModels]=useState(false)
  const query=useQuery({queryKey:['inference-services',session.user.id],queryFn:()=>request<Inventory>('/api/admin/inference/services'),refetchInterval:30000,enabled:session.user.role==='admin'})
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看推理服务"/>
  const services=query.data?.services||[]
  const selected=services.find(s=>s.id===serviceId)
  if(query.isPending)return <Spin/>
  if(query.error)return <Alert type="error" message="无法读取推理服务" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>
  if(serviceId&&!selected)return <section className="panel"><Empty description="未找到推理服务"/><Button href="#services">返回列表</Button></section>
  if(selected)return <><div className="title"><div><h1>{appModes[selected.id]}</h1><p>{selected.id}　·　单实例部署</p></div><div className="tools"><Select aria-label="切换推理服务" value={selected.id} options={services.map(s=>({value:s.id,label:appModes[s.id]}))} onChange={(id:Mode)=>{location.hash=route(id)}}/><Button href="#services" icon={<Icon name="ArrowLeft"/>}>全部服务</Button></div></div>
    <div className="appSplit"><section className="panel"><h2>服务端延迟趋势 · ms</h2><Empty description="尚未接入推理服务性能采集"/></section><section className="panel"><h2>实例状态</h2><dl><dt>健康探测</dt><dd>{badge(selected)}</dd><dt>上游配置</dt><dd>{selected.configured?'已配置':'未配置'}</dd><dt>应用绑定</dt><dd>{selected.bound_apps}</dd><dt>已启用应用</dt><dd>{selected.enabled_apps}</dd><dt>活动会话</dt><dd>—</dd><dt>平均首音</dt><dd>—</dd><dt>采样时间</dt><dd>{formatTime(query.data?.sampled_at??null)}</dd></dl><Notice>健康端点返回 200 仅表示该探测正常，不代表所有模型和 Stage 已就绪。</Notice></section></div>
    <section className="panel"><div className="title"><h2>模型与 Stage</h2><Tag>只读</Tag></div><dl><dt>公开服务标识</dt><dd>{selected.id}</dd><dt>网关原生模型映射</dt><dd>{selected.native_model||'待接入'}</dd></dl>
      {!!stageReference[selected.id].length&&<><small>目标架构参考（不是运行时探测）</small><div className="tools inferenceChain">{stageReference[selected.id].map((name,i)=><span key={name}>{i>0&&<Icon name="ArrowRight" size={16}/>}<Tag>{name}</Tag></span>)}</div></>}
      <Notice>尚未接入实际加载模型、Stage 健康、GPU 资源及日志接口。此处不根据参考架构推断运行状态。</Notice></section>
    <section className="panel"><h2>接入示例</h2>{selected.configured&&selected.gateway_supported?<Endpoint value={endpoint()+'?model='+selected.id}/>:<Notice>当前服务未配置或网关尚未支持，不能通过此入口建立连接。</Notice>}<small>各阶段可能并行执行，耗时之和不等于客户端首音延迟。</small></section>
  </>
  return <><div className="title"><div><h1>推理服务</h1><p>每种模式对应一个实例。打开服务详情查看配置和运行信息。</p></div><Button icon={<Icon name="CodeXml"/>} onClick={()=>setShowModels(true)}>查看接入标识</Button></div>
    <div className="inferenceGrid">{services.map(s=><section className="panel" key={s.id}><div className="title"><div className="identity"><i><Icon name={icons[s.id]} size={24}/></i><div><h2>{appModes[s.id]}</h2><small>{s.id}</small></div></div>{badge(s)}</div>
      <div className="appFacts"><div><small>活动会话</small><b>—</b></div><div><small>平均首音</small><b>—</b></div><div><small>Stage</small><b>—</b></div></div>
      <div className="title appCardActions"><small>{s.bound_apps} 个应用绑定</small><Button type="link" href={route(s.id)} icon={<Icon name="ChevronRight" size={16}/>}>服务详情</Button></div></section>)}</div>
    <section className="panel"><div className="title"><h2>统一接入地址</h2><Tag>{location.protocol==='https:'?'WSS':'WS'} / {location.port||(location.protocol==='https:'?'443':'80')}</Tag></div><Endpoint value={endpoint()}/><Notice>应用密钥或短期票据决定推理服务。显式传入 model 时，须与应用绑定一致。</Notice></section>
    <section className="panel"><div className="title"><h2>运行性能</h2><Button icon={<Icon name="RotateCcw"/>} loading={query.isFetching} onClick={()=>query.refetch()}>刷新</Button></div>
      <div className="wide"><Table<Service> flat rowKey="id" dataSource={services} pagination={false} columns={[
        {title:'推理服务',render:(_,s)=>appModes[s.id]},{title:'平均首音',render:()=> '—'},{title:'首音 P95',render:()=> '—'},{title:'请求错误率',render:()=> '—'},{title:'健康探测',render:(_,s)=>badge(s)},{title:'运行阶段',render:()=> '—'},{title:'操作',render:(_,s)=><Button type="link" href={route(s.id)}>模型与 Stage</Button>}
      ]}/></div><div className="narrow">{services.map(s=><article key={s.id}><div className="title"><b>{appModes[s.id]}</b>{badge(s)}</div><dl><dt>平均首音</dt><dd>—</dd><dt>首音 P95</dt><dd>—</dd><dt>请求错误率</dt><dd>—</dd><dt>运行阶段</dt><dd>—</dd></dl><Button type="link" href={route(s.id)}>模型与 Stage</Button></article>)}</div>
      <small>最后采样：{formatTime(query.data?.sampled_at??null)}。未接入采集的性能指标不显示推测值。</small>
    </section>
    <Dialog open={showModels} title="已配置的公开接入标识" footer={null} onCancel={()=>setShowModels(false)}><div className="appForm">{services.filter(s=>s.configured&&s.gateway_supported).length?services.filter(s=>s.configured&&s.gateway_supported).map(s=><code key={s.id}>{s.id}</code>):<Empty description="暂无已配置服务"/>}<Notice>此处展示部署配置，不等同于已授权应用的 /v1/models 响应，也不保证实时可用。</Notice></div></Dialog>
  </>
}
