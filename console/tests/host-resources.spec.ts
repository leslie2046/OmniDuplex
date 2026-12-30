import {expect,test,type Page} from '@playwright/test'

async function mockHosts(page:Page){
  const ts=()=>new Date().toISOString(),hostA='a'.repeat(64),hostB='b'.repeat(64)
  const user={id:1,name:'管理员',role:'admin',status:'active',email:null,version:1,last_login:null,auth_source:'oidc'}
  await page.route('**/api/me',r=>r.fulfill({json:{user,csrf:'test',auto_approve:false,time_zone:'UTC+08:00'}}))
  await page.route('**/api/admin/inference/services',r=>r.fulfill({json:{sampled_at:ts(),services:[{id:'cascade',configured:true,gateway_supported:true,native_model:'cascade',health:'healthy',bound_apps:1,enabled_apps:1,active_sessions:0,avg_ttfa_ms:null,p95_ttfa_ms:null,ttfa_samples:0,failed_responses:0,measured_responses:0}]}}))
  let inventory=['node-a','node-a2','node-b','node-legacy']
  await page.route('**/api/admin/inference/runtime',r=>r.fulfill({json:{sampled_at:ts(),monitors:inventory.map(id=>({id,service:'cascade',profile:'cascade_judge_9b',status:'unreachable',snapshot:null}))}}))
  const sample={version:1,host_ref:hostA,sampled_at:ts(),cpu_percent:24,cpu_threads:32,cpu_cores:16,memory_total_bytes:64*1024**3,memory_used_bytes:16*1024**3,storage_total_bytes:800*1024**3,storage_used_bytes:100*1024**3}
  let aliasGate:Promise<void>|undefined
  await page.route('**/api/admin/inference/host-resources?*',async r=>{
    const name=new URL(r.request().url()).searchParams.get('monitor_id')
    if(name==='node-a2'&&aliasGate)await aliasGate
    return r.fulfill({json:{bindings:[
      {monitor_id:'node-a',host_ref:hostA,observed_at:ts(),current:true},
      {monitor_id:'node-a2',host_ref:hostA,observed_at:ts(),current:true},
      {monitor_id:'node-b',host_ref:hostB,observed_at:ts(),current:false},
      {monitor_id:'node-legacy',host_ref:null,observed_at:null,current:false}],
      latest:name==='node-b'||name==='node-legacy'?null:sample,points:name==='node-legacy'?[]:[{...sample,host_ref:name==='node-b'?hostB:hostA}],start:new Date(Date.now()-3600000).toISOString(),end:ts(),step_minutes:1}})
  })
  const nicA='e'.repeat(64),nicB='f'.repeat(64)
  await page.route('**/api/admin/inference/host-network?*',r=>{
    const params=new URL(r.request().url()).searchParams, name=params.get('monitor_id')
    const legacy=name==='node-legacy', stale=name==='node-b', selected=params.get('interface_ref')===nicB?nicB:nicA
    const stamp=new Date(), bucket=new Date(Math.floor(stamp.getTime()/60000)*60000).toISOString()
    const iface={interface_ref:selected,name:selected===nicA?'eth0':'eth1'}
    return r.fulfill({json:{interfaces:legacy?[]:[{interface_ref:nicA,name:'eth0'},{interface_ref:nicB,name:'eth1'}],
      selected_interface_ref:legacy?null:selected,latest:legacy||stale?null:{...iface,sampled_at:stamp.toISOString(),rx_mbps:selected===nicA?5.89:1.2,tx_mbps:selected===nicA?5.45:0},
      truncated:false,start:new Date(stamp.getTime()-3600000).toISOString(),end:new Date(stamp.getTime()+60000).toISOString(),step_minutes:1,
      points:legacy?[]:[{...iface,bucket,sampled_at:stamp.toISOString(),rx_peak_mbps:8.1,tx_peak_mbps:7.2}]}})
  })
  const gpuRequests:string[]=[]
  await page.route('**/api/admin/inference/gpu-history?*',r=>{
    const id=new URL(r.request().url()).searchParams.get('monitor_id')!
    gpuRequests.push(id)
    const hasHistory=id==='node-a2'||id==='node-b'||id==='node-legacy'
    const end=Math.floor(Date.now()/60000)*60000,start=end-3600000
    const ref='d'.repeat(64),stamp=new Date(end-30000).toISOString()
    return r.fulfill({json:{enabled:true,retention_days:7,start:new Date(start).toISOString(),end:new Date(end).toISOString(),step_minutes:1,
      devices:hasHistory?[{device_ref:ref,index:0,name:'NVIDIA L20'}]:[],selected_device_ref:hasHistory?ref:null,
      points:hasHistory?[{bucket:new Date(end-60000).toISOString(),sampled_at:stamp,index:0,memory_total_mib:46068,
        memory_used_mib:id==='node-a2'?4096:id==='node-b'?8192:12288,utilization_percent:44,temperature_c:null,power_w:70}]:[]}})
  })
  await page.route('**/api/admin/inference/alert-policies',r=>r.fulfill({json:[]}))
  await page.route('**/api/admin/inference/alerts',r=>r.fulfill({json:{active:[],events:[]}}))
  return {gpuRequests,setInventory:(ids:string[])=>{inventory=ids},holdAlias:()=>{let release!:()=>void;aliasGate=new Promise<void>(resolve=>{release=resolve});return release}}
}

test('宿主机去重、当前及缺测、历史和窄屏',async({page})=>{
  await mockHosts(page)
  await page.goto('/services/cascade/resources')
  const panel=page.getByRole('region',{name:'宿主机资源',exact:true})
  await expect(panel).toContainText('24%')
  await expect(panel).toContainText('16 GiB')
  await expect(panel).toContainText('100 GiB')
  await expect(page.getByRole('region',{name:'流水线与 Stage'})).toHaveCount(0)
  const select=page.getByRole('combobox',{name:'选择宿主机'})
  await select.press('ArrowDown')
  await expect(page.getByRole('option',{name:'node-a / node-a2',exact:true})).toBeVisible()
  await expect(page.getByRole('option',{name:'node-b',exact:true})).toBeVisible()
  await page.getByRole('option',{name:'node-b',exact:true}).click()
  await expect(panel).toContainText('—')
  await expect(page.getByText('采样缺失或过期',{exact:true})).toBeVisible()
  for(const width of [1440,390,320]){
    await page.setViewportSize({width,height:844})
    for(let i=0;i<2;i++){
      await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
      await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toBeVisible()
      await page.getByRole('button',{name:'切换主题'}).click()
    }
  }
})


test('从非首实例进入GPU历史：保持原别名、宿主去重和缺测',async({page})=>{
  const {gpuRequests,setInventory,holdAlias}=await mockHosts(page)
  await page.goto('/services/cascade')
  const nav=page.getByRole('navigation',{name:'服务详情'})
  const gpu=page.getByRole('region',{name:'GPU 历史趋势'})
  const host=page.getByRole('region',{name:'宿主机资源',exact:true})
  const choose=async(id:string)=>{
    const select=page.getByRole('combobox',{name:'选择监控实例'})
    await select.press('ArrowDown')
    await page.getByRole('option',{name:id,exact:true}).click()
  }
  const openHistory=()=>page.getByRole('button',{name:'查看 GPU 历史趋势',exact:true}).click()
  await choose('node-b')
  await openHistory()
  await expect(gpu).toContainText('监控实例 node-b ·')
  await expect(gpu.getByRole('region',{name:'显存占用',exact:true})).toContainText('8 GiB')
  const help=gpu.getByRole('button',{name:'图表操作说明'})
  await help.click()
  await expect(page.getByText(/悬停看数值/)).toBeVisible()
  await help.click()
  await expect(page.getByText(/悬停看数值/)).toBeHidden()
  await expect(page.getByText('采样缺失或过期',{exact:true})).toBeVisible()
  expect(gpuRequests).toEqual(['node-b'])

  await nav.getByRole('link',{name:'运行概览',exact:true}).click()
  await choose('node-a2')
  const release=holdAlias()
  const before=gpuRequests.length
  await openHistory()
  try{
    await expect(gpu).toContainText('监控实例 node-a2 ·')
    await expect(gpu.getByRole('region',{name:'显存占用',exact:true})).toContainText('4 GiB')
  }finally{release()}
  await expect(host).toContainText('24%')
  const hostSelect=page.getByRole('combobox',{name:'选择宿主机'})
  await hostSelect.press('ArrowDown')
  await expect(page.getByRole('option',{name:'node-a / node-a2',exact:true})).toBeVisible()
  await hostSelect.press('Escape')
  const refreshInventory=async(ids:string[])=>{
    setInventory(ids)
    const response=page.waitForResponse(r=>r.url().endsWith('/api/admin/inference/runtime')&&r.ok())
    await page.getByRole('button',{name:'刷新监控'}).click()
    await response
  }
  await refreshInventory(['node-b','node-a2','node-a','node-legacy'])
  await expect(gpu).toContainText('监控实例 node-a2 ·')
  expect(gpuRequests.slice(before).every(id=>id==='node-a2')).toBe(true)
  await refreshInventory(['node-b','node-a','node-legacy'])
  await expect(page.getByText('监控实例 node-a2 暂不可用，当前显示 node-b。原选择保留。',{exact:true})).toBeVisible()
  await expect(gpu).toContainText('监控实例 node-b ·')
  await refreshInventory(['node-a','node-a2','node-b','node-legacy'])
  await expect(gpu).toContainText('监控实例 node-a2 ·')
  await expect(page.getByText('原选择保留。',{exact:false})).toHaveCount(0)
  await nav.getByRole('link',{name:'运行概览',exact:true}).click()
  await expect(page.getByText('node-a2',{exact:true}).first()).toBeVisible()
  await choose('node-legacy')
  await openHistory()
  await expect(gpu).toContainText('监控实例 node-legacy ·')
  await expect(gpu.getByRole('region',{name:'显存占用',exact:true})).toContainText('12 GiB')
  await expect(page.getByText('宿主机未上报',{exact:true})).toBeVisible()
})

test('宿主机网络独立RX/TX、网卡切换、旧Agent缺测与主题窄屏',async({page})=>{
  await mockHosts(page)
  await page.goto('/services/cascade/resources')
  const network=page.getByRole('region',{name:'网络 I/O',exact:true})
  const host=page.getByRole('region',{name:'宿主机资源',exact:true})
  await expect(network).toContainText('5.89 Mbps')
  await expect(network).toContainText('5.45 Mbps')
  await expect(network).toContainText('线路限速未知')
  await expect(network.getByRole('region',{name:'网络收发吞吐（每分钟峰值）'})).toBeVisible()
  const iface=network.getByRole('combobox',{name:'选择网卡'})
  await iface.press('ArrowDown')
  await page.getByRole('option',{name:'eth1',exact:true}).click()
  await expect(network).toContainText('1.2 Mbps')
  await expect(network).toContainText('0 Mbps')
  for(const width of [1440,390,320]){
    await page.setViewportSize({width,height:844})
    for(let i=0;i<2;i++){
      await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
      await page.getByRole('button',{name:'切换主题'}).click()
    }
  }
  const select=page.getByRole('combobox',{name:'选择宿主机'})
  await select.press('ArrowDown')
  await page.getByRole('option',{name:'node-legacy',exact:true}).click()
  await expect(network).toContainText('暂无网络历史采样')
  await expect(host).toContainText('—')
  await expect(page.getByRole('region',{name:'GPU 历史趋势'})).toBeVisible()
})
