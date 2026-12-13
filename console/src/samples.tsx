import { useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Button, ConsoleTheme, Dialog, Drawer, Icon, Table, Trend, type Mode } from './ui'
import './sample.css'

const rows = [{key:'a',name:'智能客服',count:42},{key:'b',name:'桌面助手',count:58}]
const points = [8,21,12,30,23,42].map((value,i)=>({label:(10+i)+'时',value}))

function Samples() {
  const [mode,setMode] = useState<Mode>('light')
  const [detail,setDetail] = useState('')
  const trigger=useRef<HTMLElement|null>(null)
  const [cleared,setCleared] = useState(false)
  const [confirm,setConfirm] = useState(false)
  return <ConsoleTheme mode={mode}>
    <main>
      <header><h1>OmniDuplex · 组件验收</h1>
        <Button icon={<Icon name={mode==='light'?'Moon':'Sun'}/>}
          onClick={()=>setMode(mode==='light'?'dark':'light')}>切换主题</Button>
      </header>
      <section><Trend title="每小时会话数" points={cleared?[]:points}/></section>
      <section>
        <Table dataSource={cleared?[]:rows} columns={[
          {title:'应用',dataIndex:'name'},
          {title:'会话数',dataIndex:'count',align:'right'},
          {title:'操作',align:'right',render:(_,row)=>
            <Button type="link" onClick={e=>{trigger.current=e.currentTarget;setDetail(row.name)}}>详情</Button>}
        ]}/>
      </section>
      <footer>本地示例数据<Button disabled={cleared} type="primary" onClick={()=>setConfirm(true)}>清空示例</Button></footer>
      <Drawer title="应用详情" returnFocus={trigger} open={!!detail} onClose={()=>setDetail('')}>{detail}</Drawer>
      <Dialog danger title="清空示例" open={confirm} okText="清空"
        onCancel={()=>setConfirm(false)} onOk={()=>{setConfirm(false);setCleared(true)}}>
        清空后刷新页面可恢复示例数据。
      </Dialog>
    </main>
  </ConsoleTheme>
}
createRoot(document.getElementById('root')!).render(<Samples/>)
