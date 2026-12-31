
const $=id=>document.getElementById(id)
const root=document.documentElement
const svg=(key,size)=>icons[key].replace('width="18" height="18"',`width="${size}" height="${size}"`)
$('mark').innerHTML=svg('AudioLines',24)
$('wave').innerHTML=wave
let timer
function notify(msg){
  $('notice').textContent=msg
  clearTimeout(timer)
  timer=setTimeout(()=>$('notice').textContent='',2700)
}
const swatches={brand:'品牌声标',bg:'页面背景',surface:'内容面板',text:'主要文字',muted:'辅助文字',line:'分隔线',action:'主要操作','on-action':'按钮文字',link:'文字链接',selected:'选中背景',success:'成功',warning:'警告',danger:'危险',blue:'轮次曲线',violet:'第三序列'}
function theme(dark){
  root.dataset.theme=dark?'dark':'light'
  $('theme').innerHTML=icons[dark?'Sun':'Moon']+(dark?'浅色模式':'深色模式')
  document.querySelectorAll('#stateLinks a').forEach(a=>a.href='console.html'+(dark?'?dark':'')+a.hash)
  $('issueLinks').innerHTML=Object.entries({sessions:'统计超时',debug:'麦克风不可用',providers:'供应商验证失败',global:'MCP 超时',services:'实例失联',keys:'密钥创建失败',usage:'应用日志超时',users:'审批冲突',audit:'审计查询超时'}).map(([key,label])=>`<a class="btn" href="console.html?issue=${key}${dark?'&dark':''}#${key}">${label} ↗</a>`).join('')
  $('demo').href='console.html'+(dark?'?dark':'')+'#sessions'
  const styles=getComputedStyle(root)
  $('palette').innerHTML=Object.entries(swatches).map(([key,label])=>{
    const value=styles.getPropertyValue('--od-'+key).trim()
    return `<button data-color="${value}"><i style="background:${value}"></i>${label} <code>${value}</code><small>--od-${key}</small></button>`
  }).join('')
}
$('stateLinks').innerHTML=Object.entries({empty:'首次使用',loading:'加载中',retry:'加载失败',forbidden:'无权访问',missing:'页面不存在',failure:'服务异常',expired:'登录过期'}).map(([key,name])=>`<a href="console.html#${key}">${name} ↗</a>`).join('')
theme(location.search.includes('dark'))
$('theme').onclick=()=>theme(root.dataset.theme==='light')
$('palette').onclick=async e=>{
  const color=e.target.closest('button')?.dataset.color
  if(color)try{await navigator.clipboard.writeText(color);notify('已复制 '+color)}catch{notify('请手动复制 '+color)}
}
$('ruler').innerHTML=['图标细节','图文间隔','字段组','密集面板','面板间隔','面板内边距'].map((label,i)=>`<div><code>${4*i+4} px</code><i style="width:${(i+1)*8}%"></i>${label}</div>`).join('')
let alias=$('alias').value,enabled='true'
const toggle=$('toggle')
toggle.onclick=()=>toggle.setAttribute('aria-checked',toggle.getAttribute('aria-checked')!=='true')
$('save').onclick=()=>{
  if(!$('alias').value.trim())return notify('请填写模型别名')
  alias=$('alias').value.trim()
  enabled=toggle.getAttribute('aria-checked')
  notify('示例设置已保存')
}
$('cancel').onclick=()=>{$('alias').value=alias;toggle.setAttribute('aria-checked',enabled);notify('已还原示例')}
const apps=[['智能客服','8f3a2b',[2,4,6,3,5,8,4,10]],['会议助手','33cd71',[1,3,4,2,4,6,3,5]]]
function chart(index){
  const [name,,values]=apps[index]
  const points=values.map((v,i)=>[32+i*46,172-v*6])
  const series=[['success',1,'会话'],['blue',2,'轮次']]
  $('trend').textContent=name+' · 每小时会话与轮次'
  $('plot').innerHTML=`<svg viewBox="0 0 370 205" aria-label="${name}每小时会话数和轮次数">
  ${[0,6,12,18,24].map(v=>`<path stroke="var(--od-line)" d="M30 ${172-v*6}H358"/><text fill="currentColor" y="${176-v*6}" x="4">${v}</text>`).join('')}
  ${points.map(([x],i)=>`<text fill="currentColor" x="${x}" y="194" text-anchor="middle">${i+9}时</text>`).join('')}
  ${series.map(([color,k,label],j)=>`<g fill="var(--od-${color})">
    <text x="${30+j*110}" y="14">${label} · ${k*values.reduce((a,b)=>a+b)}</text>
    <polyline stroke="var(--od-${color})" stroke-width="2.4" stroke-dasharray="${j?'5 4':'none'}" fill="none" points="${points.map(([x],i)=>x+','+(172-values[i]*6*k)).join(' ')}"/>
    ${points.map(([x],i)=>`<circle r="4" cx="${x}" cy="${172-values[i]*6*k}" tabindex="0" aria-label="${9+i} 时 · ${label} ${values[i]*k} 次"/>`).join('')}</g>`).join('')}</svg>`
  $('plot').querySelectorAll('circle').forEach(c=>c.onfocus=c.onmouseenter=()=>notify(c.getAttribute('aria-label')))
}
$('rows').innerHTML=apps.map(([name,id,values],i)=>{
  const n=values.reduce((a,b)=>a+b)
  return `<tr><td>${name}<code>app_${id}</code></td><td class="ok" data-label="状态">● 已启用</td><td data-label="会话数">${n}</td><td data-label="轮次数">${n*2}</td><td><button data-index="${i}">查看趋势 ${icons.ArrowRight}</button></td></tr>`
}).join('')
$('rows').onclick=e=>{const button=e.target.closest('button');if(button){chart(+button.dataset.index);$('trend').scrollIntoView({block:'center'})}}
chart(0)
$('bars').innerHTML=['本地级联','API 级联','端到端'].map((name,i)=>{
  const n=[55,35,10][i]
  return `<div class="bar"><span>${name}</span><b class="track"><i style="width:${n}%;background:var(--od-${['success','blue','violet'][i]})"></i></b><code>${n}%</code></div>`
}).join('')
const labels='仪表盘 麦克风通话 应用 推理服务 模型供应商 用户管理 MCP网络 审计日志 系统设置 品牌声纹 工作台 侧栏 网格 线缆 历史 心跳 芯片 验证 安全告警 思考 工具 密钥 路由 用户 文档 通知 新建 信息 圆形感叹号 收件箱 刷新 搜索 上一页 下一页 展开 数据库 多云 日历 时间 耳机 桌面 电话 助手 代码 外链 更多 确认 返回 前进 参数 复制 云端 连接 退出 浅色 深色 关闭 编辑 电源 删除 函数 扫描 终端 广播 波形 未知文件 服务异常 锁定 指纹 速度 归档 加载 离线 挂断 静音 发送 播放 暂停 帮助 登录 显示密码 隐藏密码 MCP协议 气泡截断／打断回复 文字播报 上升趋势 下降趋势'.split(' ')
function library(){
  const q=$('query').value.toLowerCase().trim()
  $('library').innerHTML=Object.keys(icons).map((key,i)=>
    (labels[i]+key).toLowerCase().includes(q)?`<button data-name="${key}" title="下载${labels[i]} SVG">${svg(key,$('size').value)}${labels[i]}<code>${key}</code></button>`:'').join('')
  $('count').textContent=$('library').childElementCount+' 枚 · 点击下载 SVG'
}
$('query').oninput=$('size').onchange=library
library()
$('library').onclick=e=>{
  const key=e.target.closest('button')?.dataset.name
  if(!key)return
  const a=document.createElement('a')
  a.download=key+'.svg'
  a.href=URL.createObjectURL(new Blob([svg(key,$('size').value)],{type:'image/svg+xml'}))
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
function highlight(){
  const active=Array.from(document.querySelectorAll('section')).filter(s=>s.getBoundingClientRect().top<125).pop()
  document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.hash==='#'+(active?.id||'brand')))
}
window.addEventListener('scroll',highlight,{passive:true})
highlight()


const specimen=document.querySelector('dialog')
const examples={
  confirm:{title:'启用应用',content:'启用后，智能客服将接受新的会话连接。',submit:'启用'},
  danger:{title:'移除模型',content:'确认从示例目录中移除该模型？重新使用时需要再次添加。',submit:'移除模型',danger:true},
  form:{title:'创建 API 密钥',content:'<label>密钥名称<input name="keyName" maxlength="32" placeholder="例如，生产环境"></label><small>仅用于演示，不生成实际密钥。</small>',submit:'创建'},
  detail:{title:'用户详情',drawer:true,content:'<h3>林舟</h3><div class="spec"><div>登录方式<b>OIDC</b></div><div>账号状态<span class="ok">● 已启用</span></div><div>平台角色<b>管理员</b></div></div><a href="console.html#users">查看用户管理 ↗</a>'},
  trace:{title:'第 2 轮 · 响应追踪',drawer:true,content:'<small>rt_732086 · 300 ms</small><h3>服务端处理时间</h3>'+['语音识别','回复判断','语言模型','语音合成','音频交付'].map((name,i)=>{
    const n=[54,27,129,66,24][i]
    return `<div class="bar"><span>${name}</span><b class="track"><i style="margin-left:${[0,18,27,70,92][i]}%;width:${n/3}%"></i></b><code>${n} ms</code></div>`
  }).join('')}
}
function showSample(key){
  odDialog(specimen,examples[key])
  if(key==='trace')specimen.classList.add('turnDrawer')
  specimen.querySelector('form').onsubmit=e=>{
    e.preventDefault()
    if(key==='form'&&!e.target.elements.keyName.value.trim()){
      $('err').textContent='请填写密钥名称'
      $('err').hidden=false
      e.target.elements.keyName.focus()
      return
    }
    if(key==='danger'){$('alias').value='';toggle.setAttribute('aria-checked',false)}
    specimen.close()
    notify('示例操作已完成')
  }
}
specimen.onclick=e=>{if(e.target.closest('[data-do=close]'))specimen.close()}
$('remove').onclick=()=>showSample('danger')
document.querySelectorAll('[data-sample]').forEach(btn=>btn.onclick=()=>showSample(btn.dataset.sample))
$('toastDemo').onclick=()=>notify('设置已保存')
$('choices').onclick=e=>{
  if(e.target.matches('button')){
    $('choice').textContent=e.target.textContent
    $('choices').hidePopover()
  }
}
$('choices').ontoggle=()=>{
  if(!$('choices').matches(':popover-open'))return
  const rect=document.querySelector('[popovertarget]').getBoundingClientRect()
  const box=$('choices')
  box.style.left=Math.min(rect.left,innerWidth-box.offsetWidth-8)+'px'
  box.style.top=(rect.bottom+box.offsetHeight+8>innerHeight?rect.top-box.offsetHeight-6:rect.bottom+6)+'px'
}
const hint=document.querySelector('.hint')
document.addEventListener('keydown',e=>{if(e.key==='Escape')hint.classList.add('dismissed')})
hint.onmouseenter=hint.onfocusin=()=>hint.classList.remove('dismissed')
let pageNumber=1
function paginate(step){
  pageNumber+=step
  $('page').textContent=`${pageNumber} / 3`
  $('prev').disabled=pageNumber===1
  $('next').disabled=pageNumber===3
}
$('prev').onclick=()=>paginate(-1)
$('next').onclick=()=>paginate(1)
paginate(0)
