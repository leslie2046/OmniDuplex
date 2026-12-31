import type { ApiResponse } from './api-contract'
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider, useMutation, useQuery } from '@tanstack/react-query'
import { Alert, Button, ConsoleTheme, Dialog, GitHubMark, Icon, Spin, Workspace, type Mode, type NavigationGroup } from './ui'
import { accountLabel, loadSession, queries, request, roleNames, type Session } from './client'
import { followLink, normalizeLegacyRoute, useRoute } from './router'
import Apps from './apps'
import DeveloperGuide from './developer-guide'
import DashboardPanel from './dashboard'
import SessionDetailPage from './session-detail'
import InferencePanel from './inference'
import AlertCenter from './alert-center'
import {appModes} from './app-modes'
import ProvidersPanel from './providers'
import McpPanel from './mcp'
import AuditPanel from './audit'
import PlatformSettingsPanel, { settingsTab } from './platform-settings'
import Playground from './playground'
import UsersPanel from './users'
import LocalLogin from './local-login'
import wave from '../.generated/wave.svg?raw'
import './console.css'

const outcome = new URLSearchParams(location.search).get('auth')
const errors: Record<string,string> = {
  expired:'登录已过期，请重新登录。',
  unavailable:'暂时无法连接身份服务，请稍后重试。',
  failed:'SSO 登录未完成，请重新尝试或联系管理员。'
}
if (outcome) history.replaceState(null,'','/')
normalizeLegacyRoute()

const personal: NavigationGroup = {label:'个人',links:[
  {id:'dashboard',label:'仪表盘',href:'/dashboard',icon:'ChartNoAxesCombined'},
  {id:'playground',label:'Playground',href:'/playground',icon:'Mic'},
  {id:'apps',label:'应用',href:'/apps',icon:'Blocks'},
  {id:'mcp',label:'MCP',href:'/mcp',icon:'Mcp'}
]}
const inference: NavigationGroup = {label:'推理管理',links:[
  {id:'services',label:'推理服务',href:'/services',icon:'Workflow'},
  {id:'providers',label:'模型供应商',href:'/providers',icon:'Cloud'},
  {id:'alerts',label:'告警中心',href:'/alerts',icon:'ShieldAlert'}
]}
const system: NavigationGroup = {label:'系统管理',links:[
  {id:'users',label:'用户管理',href:'/users',icon:'Users'},
  {id:'audit',label:'审计日志',href:'/audit',icon:'ScrollText'},
  {id:'settings',label:'系统设置',href:'/settings',icon:'Settings2'}
]}
const accountRoute = '/me'

function App() {
  const [theme,setTheme] = useState<Mode>(()=>localStorage.getItem('od-theme')==='dark'?'dark':'light')
  const route=useRoute()
  const [,page,appId,detailTab]=route.split('/')
  const apps=page==='apps'
  const guide=page==='guide'
  const play=page==='playground'
  const dashboard=route==='/'||page==='dashboard'
  const sessionDetail=page==='sessions'&&Boolean(appId)
  const services=page==='services'
  const providers=page==='providers'
  const mcp=page==='mcp'
  const audit=page==='audit'
  const settings=page==='settings'
  const [help,setHelp] = useState(false)
  const me = useQuery({
    queryKey:['me'],queryFn:loadSession,refetchOnWindowFocus:'always',
    refetchInterval:q=>q.state.data?.user.status==='pending'?15000:q.state.data?60000:false
  })
  const logout=useMutation({
    mutationFn:(s:Session)=>request('/auth/logout',s.csrf),
    onSuccess:()=>{queries.clear();location.replace('/')}
  })
  useEffect(()=>{
    const refresh=(e:PageTransitionEvent)=>{if(e.persisted)location.reload()}
    window.addEventListener('pageshow',refresh)
    return ()=>window.removeEventListener('pageshow',refresh)
  },[])
  const branding=useQuery({queryKey:['branding'],queryFn:()=>request<ApiResponse<'/api/branding'>>('/api/branding'),enabled:me.isSuccess&&!me.data,staleTime:60000})
  const localStatus=useQuery({queryKey:['local-login-status'],queryFn:()=>request<ApiResponse<'/auth/local/status'>>('/auth/local/status'),enabled:me.isSuccess&&!me.data,staleTime:60000})
  const localEnabled=localStatus.data?.enabled===true
  const session=me.data
  const siteName=(session as (Session&{site_name?:string})|null|undefined)?.site_name||branding.data?.site_name||'OmniDuplex'
  const user=session?.user
  const active=user?.status==='active'
  const pending=user?.status==='pending'
  const disabled=!session&&outcome==='disabled'
  const isAdmin=user?.role==='admin'
  const groups=isAdmin?[personal,inference,system]:[personal]
  const currentLink=sessionDetail?{id:'dashboard',label:'会话详情'}:guide?{id:'guide',label:'API 文档'}:dashboard?personal.links[0]:play?personal.links[1]:apps?personal.links[2]:
    providers&&isAdmin?inference.links[1]:services&&isAdmin?inference.links[0]:
    page==='alerts'&&isAdmin?inference.links[2]:settings&&isAdmin?system.links[2]:audit&&isAdmin?system.links[1]:mcp?personal.links[3]:isAdmin&&route!==accountRoute?system.links[0]:undefined
  const settingsDetail=settings&&isAdmin?settingsTab(route):null
  const inferenceDetail=services&&isAdmin&&appId&&Object.hasOwn(appModes,appId)?appModes[appId as keyof typeof appModes]:undefined
  const current={id:currentLink?.id||'account',label:inferenceDetail||settingsDetail?.label||(route==='/apps/create'?'创建应用':currentLink?.label||'我的账户'),
    parent:inferenceDetail?{label:'推理服务',href:'/services'}:settingsDetail&&settingsDetail.id!=='brand'?{label:'系统设置',href:'/settings'}:undefined,
    section:currentLink?.id==='services'||currentLink?.id==='providers'||currentLink?.id==='alerts'?inference.label:system.links.some(l=>l.id===currentLink?.id)?system.label:personal.label}
  const toggleTheme=()=>{
    const next=theme==='dark'?'light':'dark'
    localStorage.setItem('od-theme',next)
    setTheme(next)
  }
  const brand=<strong className="brand"><i><Icon name="AudioLines" size={24}/></i>{siteName}</strong>
  const tools=<div className="tools">
    <Button shape="circle" aria-label="切换主题" icon={<Icon name={theme==='dark'?'Sun':'Moon'}/>}
      onClick={toggleTheme}/>
    {session&&<Button onClick={()=>logout.mutate(session)} loading={logout.isPending}
      icon={<Icon name="LogOut"/>}>退出登录</Button>}
  </div>
  const error=logout.error||me.error
  return <ConsoleTheme mode={theme}>
    {active&&session&&!me.error?<Workspace groups={groups} current={current} siteName={siteName} mode={theme} onTheme={toggleTheme}
      account={{username:user.username??null,role:user.auth_source==='local'?'超级管理员':roleNames[user.role],href:accountRoute}}
      notificationHref="/alerts" loggingOut={logout.isPending} onLogout={()=>logout.mutate(session)}
      footer={<div className="od-footer-links">
        <a className="od-footer-icon-link" href="https://github.com/leslie2046/OmniDuplex" target="_blank" rel="noopener noreferrer"
          aria-label="GitHub 开源仓库（在新标签页打开）" title="GitHub 开源仓库"><GitHubMark/></a>
        <a href="/guide" onClick={followLink} aria-current={guide?'page':undefined}><Icon name="BookOpen"/>API 文档</a>
      </div>}>
      {error&&<Alert type="error" message={error.message}/>}
      {sessionDetail?<SessionDetailPage key={appId} sessionId={appId} userId={user.id}/>:page==='alerts'?<AlertCenter key={user.id} session={session} route={route}/>:audit&&isAdmin?<AuditPanel key={user.id} session={session}/>:settings&&isAdmin?<PlatformSettingsPanel key={user.id} session={session} route={route}/>:mcp?<McpPanel key={user.id} session={session}/>:providers?<ProvidersPanel key={user.id} session={session}/>:services?<InferencePanel key={user.id} session={session} serviceId={appId} detailTab={detailTab}/>:dashboard?<DashboardPanel key={user.id} session={session}/>:play?<Playground key={user.id} session={session} appId={appId}/>:apps?<Apps key={user.id} session={session} route={route}/>:
        guide?<DeveloperGuide key={user.id} session={session} appId={appId}/>:current.id==='users'?<UsersPanel key={user.id} session={session}/>:
        <section className="profile panel">
          <Icon name="ShieldCheck" size={32}/><h1>我的账户</h1>
          <dl><dt>用户名</dt><dd>{user.username||'未同步，请重新登录'}</dd><dt>邮箱</dt><dd>{user.email||'未提供'}</dd>
          <dt>平台角色</dt><dd>{user.auth_source==='local'?'超级管理员':roleNames[user.role]}</dd></dl>
        </section>}
    </Workspace>:<div className="access">
      <header>{brand}{tools}</header>
      <aside aria-hidden="true">
        <div className="signal"><div><span>FULL DUPLEX</span><span>＋</span></div>
          <div className="wave" dangerouslySetInnerHTML={{__html:wave}}/>
          <div className="scale"><span>0.0 s</span><span>0.5</span><span>1.0</span><span>1.5</span><span>2.0 s</span></div>
        </div>
      </aside>
      <main><section>
        {me.isPending?<Spin/>:<>
          <i className="symbol"><Icon name={pending?'Clock3':disabled?'ShieldAlert':'ShieldCheck'} size={32}/></i>
          {!me.error&&!pending&&!disabled?<div className="loginHeading">
            <h1>登录控制台</h1>
            <p>{localEnabled?'使用本地账号或统一身份账号登录':'使用你的 SSO 账号登录'} {siteName}。</p>
          </div>:<h1>{me.error?'服务暂不可用':pending?'等待管理员审批':'账号已禁用'}</h1>}
          {error&&<Alert type="error" message={error.message}/>}
          {me.error?<Button type="primary" onClick={()=>me.refetch()}>重试</Button>:pending?
            <><p>{accountLabel(user)} · {user.email||'SSO 账号'}</p>
              <p>登录已验证，管理员批准后即可进入控制台。页面每 15 秒自动检查一次。</p>
              <Button type="primary" loading={me.isFetching} onClick={()=>me.refetch()}
                icon={<Icon name="RotateCcw"/>}>刷新审批状态</Button></>:
            disabled?<><p>此账号已被停用。如需恢复访问，请联系平台管理员。</p>
              <Button onClick={()=>location.replace('/')}>返回登录</Button></>:
            <>{outcome&&errors[outcome]&&<Alert type="error" message={errors[outcome]}/>}
              <LocalLogin enabled={localEnabled}/></>}
        </>}
      </section></main>
      <footer><span>{siteName} · 实时语音平台</span>
        <Button type="text" icon={<Icon name="Help"/>} onClick={()=>setHelp(true)}>登录帮助</Button>
      </footer>
      <Dialog open={help} title="登录帮助" footer={null} onCancel={()=>setHelp(false)}>
        <div className="loginHelp">
          <p>本地用户名和密码适用于部署时创建的超级管理员账号。忘记本地密码时，请联系部署管理员重置。</p>
          <p>普通用户通过 SSO（统一身份认证）登录。首次登录后可能需要管理员审批。若账号被禁用，请联系管理员。</p>
          <p>退出控制台仅结束本地会话。</p>
        </div>
      </Dialog>
    </div>}
  </ConsoleTheme>
}
createRoot(document.getElementById('root')!).render(<QueryClientProvider client={queries}><App/></QueryClientProvider>)

