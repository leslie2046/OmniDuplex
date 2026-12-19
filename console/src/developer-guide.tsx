import {useQuery} from '@tanstack/react-query'
import {Alert,Button,CopyButton,Empty,Icon,Notice,Select,Spin} from './ui'
import {request,type Session} from './client'
import {appModes,canConnectApp} from './app-modes'
import type {Schema} from './api-contract'
import {navigate} from './router'
import './apps.css'

const functionSample=JSON.stringify({
  type:'session.update',
  session:{tools:[{type:'function',name:'open_ticket',description:'打开工单页面',
    parameters:{type:'object',properties:{},required:[]}}]}
},null,2)

export default function DeveloperGuide({session,appId}:{session:Session;appId?:string}){
  const list=useQuery({queryKey:['apps',session.user.id],queryFn:()=>request<Schema['AppView'][]>('/api/me/apps')})
  const apps=list.data??[]
  const current=appId?apps.find(app=>app.id===appId):apps.find(app=>app.owner_id===session.user.id)??apps[0]
  if(list.isPending)return <Spin/>
  const url=current&&canConnectApp(current)?new URL('/v1/realtime',location.origin):null
  if(url&&current){
    url.protocol=location.protocol==='https:'?'wss:':'ws:'
    url.searchParams.set('model',current.model)
  }
  const example=url?url.toString()+'\nAuthorization: Bearer <APP_API_KEY>':''
  const own=current?.owner_id===session.user.id
  return <>
    <div className="title"><h1>开发文档</h1>{apps.length>0&&<Select aria-label="切换应用" value={current?.id}
      placeholder="选择应用" options={apps.map(app=>({value:app.id,label:app.name}))}
      onChange={(id:string)=>navigate('/guide/'+encodeURIComponent(id))}/>}</div>
    {list.isError?<Alert type="error" message="未能加载应用列表" action={<Button onClick={()=>list.refetch()}>重新加载</Button>}/>:!current?
      <section className="panel"><Empty description={appId?'应用不存在或无权访问':'请选择或创建一个应用'}/><Button href="/apps">返回应用</Button></section>:
      <div className="appSplit developerGuide"><div className="developerGuideSections">
        <section className="panel"><h2>01　选择应用</h2>
          <p>在「应用」绑定推理服务和模型。使用 SDK 时通过应用密钥连接；浏览器调试使用短期票据。</p>
          {own&&<Button href={'/apps/'+encodeURIComponent(current.id)+'/keys'} icon={<Icon name="KeyRound"/>}>管理当前应用密钥</Button>}
        </section>
        <section className="panel"><h2>02　连接 Realtime</h2>
          {example?<><pre className="snippet" tabIndex={0} aria-label="Realtime 接入示例">{example}</pre>
            <CopyButton key={current.id} value={example} label="复制示例"/>
            <Notice>示例只使用占位符。请仅在认证请求中发送真实密钥；显式指定 model 时须与应用一致。</Notice></>:
            <Notice>该应用当前没有可用的 Realtime 接入配置。</Notice>}
        </section>
        <section className="panel"><h2>03　注册客户端 Function</h2>
          <pre className="snippet" tabIndex={0} aria-label="客户端 Function 注册示例">{functionSample}</pre>
          <p>客户端以同一 call_id 回传 function_call_output；云端 MCP 由服务端处理。是否可用取决于当前推理模式。</p>
        </section></div>
        <section className="panel"><h2>当前应用</h2><dl><dt>名称</dt><dd>{current.name}</dd>
          <dt>模式</dt><dd>{appModes[current.model]}</dd>{own&&<><dt>有效密钥</dt><dd>{current.active_keys} 把</dd></>}</dl>
          {own&&current.enabled&&url&&<Button type="primary" href={'/playground/'+encodeURIComponent(current.id)} icon={<Icon name="Mic"/>}>在线调试</Button>}
        </section>
      </div>}
  </>
}
