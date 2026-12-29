import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type ComponentPropsWithRef } from 'react'
import { Button as AntButton, ConfigProvider, Drawer as AntDrawer, Dropdown, Empty as AntEmpty, Modal, Table as AntTable, theme, Input, Select, Slider, Switch } from 'antd'
import type { ButtonProps, DrawerProps, ModalProps, TableProps, ThemeConfig } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { palette, paths } from '../../.generated/design'
import '../../.generated/tokens.css'
import './ui.css'
import './workspace.css'
import { followLink } from '../router'
export {SearchChoice, type SearchOption} from './search-choice'
export {HourlyChart, type HourlyPoint, type HourlyReading} from './hourly-chart'

export type Mode = keyof typeof palette
const px = (value: string) => Number.parseFloat(value)

function antTheme(mode: Mode): ThemeConfig {
  const t = palette[mode]
  return {
    algorithm: mode === 'dark' ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      fontFamily: t.font, fontFamilyCode: t.mono, fontSize: px(t.body),
      colorPrimary: t.action, colorLink: t.link, colorText: t.text,
      colorTextSecondary: t.muted, colorTextLightSolid: t['on-action'],
      colorSuccess: t.success, colorWarning: t.warning, colorError: t.danger,
      colorBgLayout: t.bg, colorBgContainer: t.surface, colorBgElevated: t.surface,
      colorBgMask: t.overlay, colorBorder: t.line, colorBorderSecondary: t.line,
      colorPrimaryBg: t.selected, borderRadius: px(t['control-radius']),
      borderRadiusLG: px(t['panel-radius']), controlHeight: px(t.control),
      controlHeightSM: px(t.compact), boxShadowSecondary: t.elevation,
      padding: px(t['space-4']), paddingLG: px(t['space-6']), paddingSM: px(t['space-3']),
      motionDurationFast: t.fast, motionDurationMid: t.enter
    },
    components: {
      Button: { primaryColor: t['on-action'], dangerColor: t.surface, primaryShadow: 'none' },
      Table: { headerBg: t.bg, headerColor: t.muted, rowHoverBg: t.selected }
    }
  }
}

export function ConsoleTheme({mode, children}: {mode: Mode; children: ReactNode}) {
  useLayoutEffect(() => { document.documentElement.dataset.theme = mode }, [mode])
  return <ConfigProvider locale={zhCN} theme={antTheme(mode)}>{children}</ConfigProvider>
}

export function Icon({name, size = 18}: {name: keyof typeof paths; size?: 16|18|20|24|32}) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true"
    fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    {paths[name].split('|').map(d => <path key={d} d={d}/>)}
  </svg>
}

/*! Primer Octicons, mark-github-24. https://github.com/primer/octicons
 * MIT License
 * Copyright (c) 2026 GitHub Inc.
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
export function GitHubMark() {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
    <path d="M10.226 17.284c-2.965-.36-5.054-2.493-5.054-5.256 0-1.123.404-2.336 1.078-3.144-.292-.741-.247-2.314.09-2.965.898-.112 2.111.36 2.83 1.01.853-.269 1.752-.404 2.853-.404 1.1 0 1.999.135 2.807.382.696-.629 1.932-1.1 2.83-.988.315.606.36 2.179.067 2.942.72.854 1.101 2 1.101 3.167 0 2.763-2.089 4.852-5.098 5.234.763.494 1.28 1.572 1.28 2.807v2.336c0 .674.561 1.056 1.235.786 4.066-1.55 7.255-5.615 7.255-10.646C23.5 6.188 18.334 1 11.978 1 5.62 1 .5 6.188.5 12.545c0 4.986 3.167 9.12 7.435 10.669.606.225 1.19-.18 1.19-.786V20.63a2.9 2.9 0 0 1-1.078.224c-1.483 0-2.359-.808-2.987-2.313-.247-.607-.517-.966-1.034-1.033-.27-.023-.359-.135-.359-.27 0-.27.45-.471.898-.471.652 0 1.213.404 1.797 1.235.45.651.921.943 1.483.943.561 0 .92-.202 1.437-.719.382-.381.674-.718.944-.943"/>
  </svg>
}

export function Button(props: ButtonProps) {
  return <AntButton {...props} onClick={event=>{
    props.onClick?.(event)
    if (!props.disabled && !props.loading) followLink(event)
  }}/>
}

export function CopyButton({value,label,iconOnly=false,onCopyError}:{value:string;label:string;iconOnly?:boolean;onCopyError?:()=>void}){
  const [status,setStatus]=useState('')
  const copy=async()=>{
    try { await navigator.clipboard.writeText(value);setStatus('已复制') }
    catch {setStatus('请手动复制');onCopyError?.()}
  }
  if(iconOnly)return <><Button type="text" aria-label={label} title={label} icon={<Icon name="Copy" size={16}/>} onClick={copy}/><small role="status">{status}</small></>
  return <Button icon={<Icon name="Copy"/>} onClick={copy}>{status||label}</Button>
}

export function Dialog({danger=false, ...props}: ModalProps & {danger?: boolean}) {
  const cancelId = useId()
  return <Modal destroyOnHidden width={px(palette.light['dialog-width'])} centered maskClosable={!danger}
    closeIcon={<Icon name="X"/>} okText="确认" cancelText="取消" {...props}
    okButtonProps={{...props.okButtonProps, danger}}
    cancelButtonProps={{...props.cancelButtonProps, id: cancelId}}
    afterOpenChange={open => {
      if (open && danger) document.getElementById(cancelId)?.focus({preventScroll:true})
      props.afterOpenChange?.(open)
    }}/>
}

export function Drawer({variant='detail', returnFocus, ...props}: DrawerProps & {
  variant?: 'detail'|'trace'|'performance'|'navigation'
  returnFocus?: React.RefObject<HTMLElement|null>
}) {
  const token = {detail: 'drawer-width', trace: 'trace-width', performance: 'performance-width', navigation:'sidebar'} as const
  // Escape during the opening animation can unmount the drawer before afterOpenChange.
  useLayoutEffect(()=>{
    if(!props.open && returnFocus?.current){
      returnFocus.current.focus({preventScroll:true})
      returnFocus.current=null
    }
  },[props.open,returnFocus])
  return <AntDrawer destroyOnHidden placement="right" width={px(palette.light[token[variant]])}
    closeIcon={<Icon name="X"/>} {...props}/>
}

export function Table<T extends object>({flat, className, ...props}: TableProps<T> & {flat?: boolean}) {
  return <AntTable<T> size="middle" pagination={{pageSize: 10, hideOnSinglePage: true}}
    scroll={{x: 'max-content'}} className={flat?['od-table-flat',className].filter(Boolean).join(' '):className} {...props}/>
}

export function drawerRow(open: (trigger: HTMLElement) => void) {
  return {
    className: 'od-detail-row',
    onClick: (event: React.MouseEvent<HTMLElement>) => {
      if (!(event.target instanceof Element) || event.target.closest('button,a,input,select,textarea,[role="button"]')) return
      const selection = window.getSelection()
      if (selection && !selection.isCollapsed && event.currentTarget.contains(selection.anchorNode)) return
      const trigger = event.currentTarget.querySelector<HTMLButtonElement>('button[aria-haspopup="dialog"]')
      if (trigger) open(trigger)
    },
  }
}

type Point = {label: string; value: number}
export function Trend({title, points, series='sessions'}: {
  title: string; points: Point[]; series?: 'sessions'|'turns'
}) {
  if (!points.length) return <p role="status">暂无趋势数据</p>
  const max = Math.max(1, ...points.map(p => p.value))
  const coords = points.map((p,i) => ({
    x: points.length === 1 ? 300 : 40 + i * 540 / (points.length - 1),
    y: 150 - p.value * 130 / max
  }))
  return <figure className="od-trend" data-series={series}>
    <figcaption>{title}</figcaption>
    <svg viewBox="0 0 600 180" role="img" aria-label={title + '，' + points.map(p => p.label+' '+p.value).join('，')}>
      {[20,85,150].map(y => <path key={y} className="grid" d={'M40 '+y+' H580'}/>)}
      <text x="4" y="25">{max}</text><text x="4" y="153">0</text>
      <polyline fill="none" points={coords.map(p=>p.x+','+p.y).join(' ')}/>
      {coords.map(({x,y},i)=><g key={i}>
        <circle cx={x} cy={y} r="4"><title>{points[i].label} · {points[i].value}</title></circle>
        {(i===0 || i===points.length-1) && <text x={x} y="174" textAnchor="middle">{points[i].label}</text>}
      </g>)}
    </svg>
    <details><summary>查看数据</summary>{points.map(p=><div key={p.label}>{p.label}　{p.value}</div>)}</details>
  </figure>
}

/** Counts are connection attempts, not share of tokens or successful conversations. */
export function UsagePie({browser,sdk,compact=false}:{browser:number;sdk:number;compact?:boolean}){
  const [pinned,setPinned]=useState<'browser'|'sdk'|null>(null)
  const [hovered,setHovered]=useState<'browser'|'sdk'|null>(null)
  const sum=browser+sdk
  if(!sum)return <AntEmpty description="所选时间范围没有可统计的会话"/>
  const browserShare=100*browser/sum
  const percent=Math.round(browserShare)
  const selected=hovered??pinned
  const segments=[{source:'browser',label:'浏览器',count:browser,share:browserShare,offset:0,percent},
    {source:'sdk',label:'SDK',count:sdk,share:100-browserShare,offset:browserShare,percent:100-percent}] as const
  const toggle=(source:'browser'|'sdk')=>setPinned(current=>current===source?null:source)
  const current=segments.find(segment=>segment.source===selected)
  return <figure className="od-usage-pie" data-compact={compact||undefined} data-selected={selected??undefined}>
    <svg viewBox="0 0 100 100" role="img" aria-label={'按接入方式统计：浏览器 '+browser+' 次，SDK '+sdk+' 次'}>
      {segments.map(({source,share,offset})=>share>0&&<circle key={source} data-source={source} cx="50" cy="50" r={compact?25:42}
        pathLength="100" strokeDasharray={`${share} ${100-share}`} strokeDashoffset={-offset} transform="rotate(-90 50 50)"
        onPointerEnter={event=>{if(event.pointerType==='mouse')setHovered(source)}} onPointerLeave={()=>setHovered(null)}
        onClick={()=>toggle(source)}/>)}
      {!compact&&<>
        <text x="50" y="52" className="od-pie-number" aria-hidden="true">{current?`${current.percent}%`:sum.toLocaleString('zh-CN')}</text>
        <text x="50" y="66" className="od-pie-caption" aria-hidden="true">{current?.label??'全部会话'}</text>
      </>}
    </svg>
    <ul aria-label="用量分布明细">
      {segments.map(({source,label,count,percent:share})=><li key={source}>
        <Button size="small" type="text" aria-pressed={pinned===source} data-source={source}
          onMouseEnter={()=>setHovered(source)} onMouseLeave={()=>setHovered(null)}
          onFocus={()=>setHovered(source)} onBlur={()=>setHovered(null)} onClick={()=>toggle(source)}>
          <b>{label}</b> <small>{count.toLocaleString('zh-CN')} 次 · {share}%</small>
        </Button>
      </li>)}
    </ul>
  </figure>
}

export { Checkbox, Input, Select, Alert, Spin, Pagination, Empty, Tag, Popover, Slider, Switch } from 'antd'

/** A native picker for compact filters where a popover would compete with the dialog's scroll layer. */
export function NativeSelect({className='',...props}:ComponentPropsWithRef<'select'>) {
  return <select className={'od-native-select '+className} {...props}/>
}

export type NavigationGroup = {
  label: string
  links: {id: string; label: string; href: string; icon: keyof typeof paths}[]
}

const narrowWorkspace = '(max-width: 1000px)'

export function Workspace({groups, current, account, mode, onTheme, onLogout, loggingOut, notificationHref, footer, children, siteName='OmniDuplex'}: {
  siteName?: string
  groups: NavigationGroup[]
  current: {id: string; section: string; label: string; parent?: {label: string; href: string}}
  account: {username: string | null; role: string; href: string}
  mode: Mode
  onTheme: () => void
  onLogout: () => void
  loggingOut?: boolean
  notificationHref?: string
  footer?: ReactNode
  children: ReactNode
}) {
  const accountName=account.username || '未同步'
  const navigationId = useId()
  const trigger = useRef<HTMLElement|null>(null)
  const [collapsed, setCollapsed] = useState(false)
  const [drawer, setDrawer] = useState(false)
  const [narrow, setNarrow] = useState(() => matchMedia(narrowWorkspace).matches)
  useEffect(() => {
    const media = matchMedia(narrowWorkspace)
    const resize = () => {
      setNarrow(media.matches)
      setDrawer(false)
    }
    media.addEventListener('change', resize)
    return () => media.removeEventListener('change', resize)
  }, [])

  const navigation = <nav id={navigationId} className="od-nav" aria-label="控制台">
    {groups.map(group => <div key={group.label} className="od-nav-group">
      <small>{group.label}</small>
      {group.links.map(link => <a key={link.id} href={link.href}
        aria-current={link.id === current.id ? 'page' : undefined} onClick={event => { setDrawer(false); followLink(event) }}>
        <Icon name={link.icon}/>{link.label}
      </a>)}
    </div>)}
  </nav>
  const brand = <strong className="od-workspace-brand">
    <span><Icon name="AudioLines" size={24}/></span><b className="od-brand-name" title={siteName}>{siteName}</b>
  </strong>
  return <div className="od-workspace" data-collapsed={collapsed}>
    {!narrow && !collapsed && <aside className="od-sidebar">{brand}{navigation}
      {footer && <footer className="od-sidebar-footer">{footer}</footer>}
    </aside>}
    {narrow && <Drawer open={drawer} title={brand} variant="navigation" placement="left"
      rootClassName="od-nav-drawer" returnFocus={trigger} onClose={() => setDrawer(false)}>
      {navigation}
      {footer && <footer className="od-sidebar-footer">{footer}</footer>}
    </Drawer>}
    <div className="od-workspace-body">
      <header className="od-topbar">
        <div className="od-location">
          <Button type="text" icon={<Icon name="PanelLeft"/>} aria-label="切换侧栏"
            aria-expanded={narrow ? drawer : !collapsed} aria-controls={narrow ? (drawer ? navigationId : undefined) : (!collapsed ? navigationId : undefined)}
            onClick={event => {
              if (narrow) {
                trigger.current = event.currentTarget
                setDrawer(true)
              } else {
                setCollapsed(!collapsed)
              }
            }}/>
          <span className="od-location-section"><span>{current.section}</span><Icon name="ChevronRight" size={16}/></span>
          {current.parent&&<span className="od-location-parent"><a href={current.parent.href} onClick={followLink}>{current.parent.label}</a><Icon name="ChevronRight" size={16}/></span>}
          <span>{current.label}</span>
        </div>
        <div className="od-topbar-actions">
          <Button type="text" aria-label="切换主题" icon={<Icon name={mode === 'dark' ? 'Sun' : 'Moon'}/>} onClick={onTheme}/>
          {notificationHref&&<Button type="text" href={notificationHref} aria-label="通知" title="转到告警中心" icon={<Icon name="Bell"/>}/>}
          <Dropdown trigger={['click']} menu={{items:[
            {key:'account', label:<a href={account.href} onClick={followLink}>我的账户</a>, icon:<Icon name="UserRound"/>},
            {key:'logout', label:'退出登录', icon:<Icon name="LogOut"/>, disabled:loggingOut, onClick:onLogout}
          ]}}>
            <Button className="od-account-trigger" type="text" aria-label={`账号菜单，用户名 ${accountName}`}>
              <span className="od-account-avatar" aria-hidden="true"><Icon name="UserRound" size={18}/></span>
              <span className="od-account-name" title={accountName}>{accountName}</span><span className="od-account-role">{account.role}</span>
              <Icon name="ChevronDown" size={16}/>
            </Button>
          </Dropdown>
        </div>
      </header>
      <main className="od-workspace-content" id="console-content">{children}</main>
    </div>
  </div>
}

export function PageHeading({title, description, badge}: {title: string; description?: string; badge?: ReactNode}) {
  return <div className="od-page-heading">
    <div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {badge != null && <span className="od-heading-badge">{badge}</span>}
  </div>
}

export function Notice({children}: {children: ReactNode}) {
  return <div className="od-notice"><Icon name="Info" size={16}/><span>{children}</span></div>
}

export function PageTabs({label,items,current}: {label:string;items:readonly {id:string;label:string;href:string}[];current:string}) {
  return <nav className="od-page-tabs" aria-label={label}>
    {items.map(item=><a key={item.id} href={item.href} onClick={followLink} aria-current={item.id===current?'page':undefined}>{item.label}</a>)}
  </nav>
}

export {HistoryTrend,type TrendPoint,type TrendReading,type TrendWindow} from './history-trend'

// A single presence switch controls whether an optional inference parameter is
// sent. The inner boolean is deliberately a select: false is a real override.
export type OverrideValue=string|number|boolean
export type OverrideRule={kind:'boolean'|'enum'|'number'|'text';default?:OverrideValue|null;options?:{value:OverrideValue;label:string}[];min?:number|null;max?:number|null;step?:number|null;length?:number|null;multiline?:boolean;placeholder?:string;exclusiveMin?:boolean}
export function OverrideControl({label,switchLabel,value,rule,locked=false,onChange}:{label:string;switchLabel?:string;value?:OverrideValue|null;rule:OverrideRule;locked?:boolean;onChange:(value:OverrideValue|undefined)=>void}){
  const options=rule.kind==='boolean'?[{value:true,label:'开启'},{value:false,label:'关闭'}]:rule.options??[]
  const active=value!=null
  const fallback=rule.default??(rule.kind==='boolean'?true:rule.kind==='enum'?options[0]?.value:rule.kind==='number'?(rule.min??0):'')
  const current=value??rule.default
  const disabled=locked||!active
  const numeric=typeof current==='number'&&Number.isFinite(current)?current:undefined
  return <div className="cfgControl odOverrideControl">
    <Switch aria-label={switchLabel??'自定义'+label} checked={active} disabled={locked||fallback===undefined} onChange={on=>onChange(on?fallback:undefined)}/>
    {rule.kind==='boolean'||rule.kind==='enum'?<Select aria-label={label} virtual={false} value={current==null?undefined:options.some(opt=>opt.value===current)?options.findIndex(opt=>opt.value===current):undefined} disabled={disabled}
      placeholder="沿用默认" options={options.map((opt,index)=>({value:index,label:opt.label}))} onChange={index=>onChange(options[index as number]?.value)}/>:
      rule.kind==='number'?<>
        {rule.min!=null&&rule.max!=null&&rule.min<rule.max&&<Slider aria-label={label+'滑块'} min={rule.min} max={rule.max} step={rule.step??Math.max(.001,Math.round((rule.max-rule.min)*10)/1000)} disabled={disabled} value={numeric??rule.min} onChange={onChange}/>}
        <Input aria-label={label} type="number" min={rule.min??undefined} max={rule.max??undefined} step={rule.step??'any'} disabled={disabled} value={numeric??''} onChange={e=>onChange(e.target.valueAsNumber)}/>
      </>:rule.multiline?<Input.TextArea aria-label={label} rows={3} disabled={disabled} maxLength={rule.length??undefined} placeholder={rule.placeholder} value={String(current??'')} onChange={e=>onChange(e.target.value)}/>:
      <Input aria-label={label} disabled={disabled} maxLength={rule.length??undefined} value={String(current??'')} placeholder={rule.placeholder} onChange={e=>onChange(e.target.value)}/>}
  </div>
}
