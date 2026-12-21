const get = id => document.getElementById(id)
const params = new URLSearchParams(location.search)
const admin = params.get('role') !== 'user'
const dialog = get('editor')
const cards = get('cards')
const register = get('register')
const legacy = 'Legacy_Weather_Service_001'
const services = [
  {name:'聚合数据', label:'juhe', enabled:true, tools:4, apps:1},
  {name:'天气工具', label:'weather', enabled:false, tools:2, apps:0},
]
if (params.get('state') === 'legacy') services[1].label = legacy
const hint = 'MCP 服务器的唯一标识。支持小写字母、数字、下划线和连字符，最多 24 个字符。'
const format = /^[a-z0-9_-]{1,24}$/
let selected
let focusReturn

function escapeText(value) {
  const node = document.createElement('span')
  node.textContent = value
  return node.innerHTML
}
function iconsIn(root = document) {
  root.querySelectorAll('[data-icon]').forEach(node => {
    node.innerHTML = icons[node.dataset.icon]
    node.setAttribute('aria-hidden','true')
  })
}
function renderCards() {
  const search = get('search').value.trim().toLowerCase()
  const status = get('status').value
  const rows = services.map((service,index)=>({...service,index})).filter(service =>
    (!status || (status==='enabled')===service.enabled) && (service.name+' '+service.label).toLowerCase().includes(search))
  cards.innerHTML = rows.length ? rows.map(service =>
    '<button type="button" class="mcp-card" data-entry="'+service.index+'" aria-haspopup="dialog"><span class="ident">'
    + '<i class="mcp-logo" data-icon="Mcp"></i><span><strong>'+escapeText(service.name)+'</strong><br><small>'+escapeText(service.label)+'</small></span></span>'
    + '<span class="between"><small>'+service.tools+' 个工具 · 引用 '+service.apps+' 个应用</small><span class="dot'+(service.enabled?'':' off')+'">'+(service.enabled?'已启用':'已停用')+'</span></span></button>').join('')
    : '<p>暂无匹配的 MCP 服务</p>'
  iconsIn(cards)
}

function showEditor(record, trigger, duplicate = false) {
  selected = record
  focusReturn = trigger
  const replacingLegacy = record && !format.test(record.label)
  const metadata = admin ? '<div class="mcp-id-field"><label for="service-id">服务标识</label><input id="service-id" name="identifier" maxlength="'
    + Math.max(24,record?.label.length??0) + '" placeholder="例如：juhe" required autocomplete="off" spellcheck="false" aria-describedby="service-id-hint service-id-error">'
    + '<small id="service-id-hint">'+hint+'</small><small id="service-id-error" data-id-error role="alert" hidden></small>'
    + (replacingLegacy?'<small>保留原标识时可继续保存。更换标识时请使用上方格式。</small>':'')
    + '</div><label class="field">Endpoint<input name="endpoint" type="url" required placeholder="https://mcp.example.com/mcp"></label>'
    + '<label class="field">Authorization（可选）<input name="authorization" type="password" placeholder="Bearer token" autocomplete="off"></label>'
    + '<div class="info"><i data-icon="Info"></i><span>支持 Streamable HTTP。配置和凭据加密存储，修改连接后需重新更新工具目录。</span></div>'
    : '<div class="info"><i data-icon="Info"></i><span>连接地址和访问凭证由管理员维护。</span></div>'
  odDialog(dialog,{title:record?'管理服务':'注册 MCP 服务',submit:'保存',content:
    '<div class="mcp-name-field"><label class="field">服务名称<input name="name" maxlength="64" placeholder="例如：聚合数据" required></label>'
    + '<i class="mcp-logo" data-icon="Mcp"></i></div>'+metadata})
  iconsIn(dialog)
  const form = dialog.querySelector('form')
  const name = form.elements.namedItem('name')
  const identifier = form.elements.namedItem('identifier')
  const endpoint = form.elements.namedItem('endpoint')
  if (record) {
    name.value = record.name
    if (admin) {
      identifier.value = record.label
      endpoint.value = 'https://mcp.example.com/mcp'
    }
  }
  if (duplicate) {
    name.value = '聚合天气'
    identifier.value = 'juhe'
    endpoint.value = 'https://weather.example.com/mcp'
    identifier.focus()
  }
  const save = form.querySelector('button.primary')
  function validate(showError) {
    const value = identifier?.value ?? ''
    let error = ''
    if (admin && value && value !== record?.label) {
      if (!format.test(value)) error = '请输入 1 至 24 个小写字母、数字、下划线或连字符。'
      else if (services.some(service=>service!==record && service.label===value)) error = '此服务标识已被使用，请换一个。'
    }
    if (identifier) {
      const message = get('service-id-error')
      message.textContent = showError ? error : ''
      message.hidden = !showError || !error
      identifier.setAttribute('aria-invalid',String(showError && !!error))
    }
    save.disabled = !name.value.trim() || !form.checkValidity() || !!error
    return !error && !save.disabled
  }
  form.addEventListener('input',()=>validate(true))
  identifier?.addEventListener('blur',()=>validate(true))
  form.addEventListener('submit',event=>{
    event.preventDefault()
    if (!validate(true)) return
    if (selected) {
      selected.name = name.value.trim()
      if (identifier) selected.label = identifier.value
    } else services.push({name:name.value.trim(),label:identifier.value,enabled:true,tools:0,apps:0})
    renderCards()
    get('feedback').textContent = '演示配置已保存'
    get('feedback').hidden = false
    dialog.close()
  })
  validate(duplicate)
}

iconsIn()
document.documentElement.dataset.theme = params.get('theme')==='dark'?'dark':'light'
get('theme').addEventListener('click',()=>{
  const dark = document.documentElement.dataset.theme==='dark'
  document.documentElement.dataset.theme = dark?'light':'dark'
  get('theme').innerHTML = icons[dark?'Moon':'Sun']
})
function toggleSidebar(){
  get('nav-toggle').setAttribute('aria-expanded',String(document.body.classList.toggle('fold')))
}
get('nav-toggle').addEventListener('click',toggleSidebar)
document.querySelector('.veil').addEventListener('click',()=>{
  toggleSidebar()
  get('nav-toggle').focus()
})
if (!admin) {
  register.hidden = true
  get('role').textContent = '普通用户'
}
register.addEventListener('click',()=>showEditor(undefined,register))
cards.addEventListener('click',event=>{
  const trigger = event.target.closest('[data-entry]')
  if (trigger) showEditor(services[Number(trigger.dataset.entry)],trigger)
})
get('search').addEventListener('input',renderCards)
get('status').addEventListener('change',renderCards)
dialog.addEventListener('click',event=>{
  if(event.target.closest('[data-do=close]') || event.target===dialog)dialog.close()
})
dialog.addEventListener('close',()=>{
  const next = focusReturn?.isConnected ? focusReturn : cards.querySelector('[data-entry="'+services.indexOf(selected)+'"]') ?? register
  next?.focus({preventScroll:true})
})
renderCards()
const state = params.get('state')
if(state==='edit' || state==='legacy') cards.querySelector('[data-entry="'+(state==='legacy'?1:0)+'"]').click()
else if(admin && state!=='list') showEditor(undefined,register,state==='duplicate')
