import { useId, useLayoutEffect, type ReactNode } from 'react'
import { Button as AntButton, ConfigProvider, Drawer as AntDrawer, Modal, Table as AntTable, theme } from 'antd'
import type { ButtonProps, DrawerProps, ModalProps, TableProps, ThemeConfig } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { palette, paths } from '../../.generated/design'
import '../../.generated/tokens.css'
import './ui.css'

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

export function Icon({name, size = 18}: {name: keyof typeof paths; size?: 16|18|24|32}) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true"
    fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    {paths[name].split('|').map(d => <path key={d} d={d}/>)}
  </svg>
}

export function Button(props: ButtonProps) {
  return <AntButton {...props} />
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
  variant?: 'detail'|'trace'|'performance'
  returnFocus?: React.RefObject<HTMLElement|null>
}) {
  const token = {detail: 'drawer-width', trace: 'trace-width', performance: 'performance-width'} as const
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

export function Table<T extends object>(props: TableProps<T>) {
  return <AntTable<T> size="middle" pagination={{pageSize: 10, hideOnSinglePage: true}}
    scroll={{x: 'max-content'}} {...props}/>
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

export { Input, Select, Alert, Spin, Pagination, Empty, Tag } from 'antd'
