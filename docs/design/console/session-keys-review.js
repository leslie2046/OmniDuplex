if (view === 'keys') {
  const keys = [
    {id:1,name:'集成测试',prefix:'od_demo_int01',state:'on',created:'2026-12-20T02:18:00Z',expiry:'2027-01-31T16:00:00Z',used:'2026-12-21T03:22:23Z'},
    {id:2,name:'预发布',prefix:'od_demo_stage02',state:'off',created:'2026-12-19T02:10:00Z'},
    {id:3,name:'旧版测试',prefix:'od_demo_old03',state:'revoked',created:'2026-12-17T05:07:00Z'},
    {id:4,name:'临时验证',prefix:'od_demo_temp04',state:'expired',created:'2026-12-17T05:07:00Z',expiry:'2026-12-20T02:00:00Z'},
  ]
  const dialog = byId('key-dialog')
  const results = byId('key-records')
  const feedback = byId('key-feedback')
  const states = {on:'启用',off:'停用',expired:'已到期',revoked:'已吊销'}
  let returnTo
  let action
  let selected
  let nextId = 5

  function escapeName(value) {
    const span = document.createElement('span')
    span.textContent = value
    return span.innerHTML
  }

  function controls(key) {
    const prefix = '<div class="row key-prefix"><code>' + key.prefix + '…</code><button type="button" class="ghost icon-button" data-copy-prefix="' + key.id + '" aria-label="复制 API Key 前缀" title="复制 API Key 前缀">' + icon('Copy') + '</button></div>'
    const toggleable = key.state === 'on' || key.state === 'off'
    const state = !toggleable ? '<span class="dot off">' + states[key.state] + '</span>'
      : '<button type="button" class="key-switch" role="switch" aria-label="启用 ' + key.prefix + '" aria-checked="' + (key.state === 'on') + '" data-toggle-key="' + key.id + '"><span aria-hidden="true"></span>' + states[key.state] + '</button>'
    const reset = toggleable ? '<button type="button" class="text" data-reset-key="' + key.id + '">重置</button>' : ''
    const actions = '<div class="row key-actions">' + reset + '<button type="button" class="text danger" data-delete-key="' + key.id + '">删除</button></div>'
    const name = '<button type="button" class="text key-name" data-key-info="' + key.id + '">' + escapeName(key.name) + '</button>'
    const expiry = key.expiryText || (key.expiry?time(key.expiry):'长期有效')
    return {prefix,state,actions,name,expiry}
  }

  function renderKeys() {
    const q = byId('key-search').value.trim().toLowerCase()
    const state = byId('key-state').value
    const rows = keys.filter(key => (!state || key.state === state) && [key.name,key.prefix].some(value => value.toLowerCase().includes(q)))
    if (!rows.length) {
      results.innerHTML = '<p class="empty-records">没有匹配的密钥</p>'
      return
    }
    const headers = ['名称','API Key','状态','到期日期','最近使用','操作']
    const tableRows = rows.map(key=>{
      const {prefix,state,actions,name,expiry} = controls(key)
      return '<tr><td>' + name + '</td><td>' + prefix + '</td><td>' + state + '</td><td>' + expiry
        + '</td><td>' + time(key.used) + '</td><td>' + actions + '</td></tr>'
    }).join('')
    const cards = rows.map(key=>{
      const {prefix,state,actions,name,expiry} = controls(key)
      return '<article class="record-card"><div>' + name + '</div>' + prefix
        + '<dl class="record-facts"><div><dt>到期日期</dt><dd>' + expiry + '</dd></div><div><dt>最近使用</dt><dd>' + time(key.used) + '</dd></div></dl>'
        + '<div class="between">' + state + actions + '</div></article>'
    }).join('')
    results.innerHTML = '<div class="wide"><table class="records key-records"><thead><tr>' + headers.map(header=>'<th scope="col">'+header+'</th>').join('')
      + '</tr></thead><tbody>' + tableRows + '</tbody></table></div><div class="narrow">' + cards + '</div><small>共 ' + rows.length + ' 把密钥</small>'
  }

  function findVisible(selector) {
    return [...results.querySelectorAll(selector)].find(button=>button.getClientRects().length)
  }

  async function copyKey(button,value,target) {
    try {
      await navigator.clipboard.writeText(value)
      feedback.textContent = '已复制' + target
      if (dialog.open) dialog.querySelector('[data-copy-feedback]').textContent = '已复制' + target
      button.innerHTML = icon('Check')
    } catch {
      const message = '复制失败，可手动复制' + target
      if (dialog.open) dialog.querySelector('[data-copy-feedback]').textContent = message
      else feedback.textContent = message
    }
  }

  function openKeyDialog(kind,key,trigger) {
    action = kind
    selected = key
    returnTo = trigger
    if (kind === 'create') {
      odDialog(dialog,{title:'创建 API 密钥',
        content:'<label class="field">名称<input name="name" maxlength="64" required></label><label class="field">到期时间（'+zones[zone][1]+'，留空长期有效）<input type="datetime-local" name="expiry"></label>',
        submit:'创建 API 密钥'})
    } else if (kind === 'detail') {
      odDialog(dialog,{title:'密钥权限与工具',drawer:true,content:'<dl class="detail-facts"><dt>名称</dt><dd>'+escapeName(key.name)
        +'</dd><dt>API Key</dt><dd><code>'+key.prefix+'…</code></dd><dt>密钥状态</dt><dd>'+states[key.state]
        +'</dd><dt>所属应用</dt><dd>API 级联应用</dd><dt>到期日期</dt><dd>'+controls(key).expiry+'</dd><dt>权限范围</dt><dd>当前应用</dd></dl>'})
    } else if (kind === 'delete') {
      odDialog(dialog,{title:'删除 API 密钥？',
        content:'<p>删除「'+escapeName(key.name)+'」后，使用该密钥的连接将断开。这项操作无法撤销。</p>',submit:'确认删除',danger:true})
    } else if (kind === 'disable') {
      odDialog(dialog,{title:'停用 API Key？',
        content:'<p>停用「'+escapeName(key.name)+'」后，使用该密钥的连接将断开。可在列表重新启用。</p>',submit:'确认停用',danger:true})
    } else {
      odDialog(dialog,{title:'重置 API Key？',
        content:'<p>重置后旧密钥立即失效，使用旧密钥的连接会断开。新密钥只显示一次，请及时更新客户端。</p>',submit:'确认重置',danger:true})
    }
  }

  function showIssued(key) {
    const sample = key.prefix + '_preview_only_000000'
    odDialog(dialog,{title:'保存新的 API Key',content:'<div class="info"><span>请现在保存完整密钥，关闭后只能查看前缀。</span></div>'
      + '<div class="row key-prefix"><code>' + sample + '</code><button type="button" class="ghost icon-button" aria-label="复制完整 API Key" data-copy-full>' + icon('Copy') + '</button></div>'
      + '<small data-copy-feedback role="status"></small><div class="actions"><button type="button" class="primary" data-do="close">完成</button></div>'})
    dialog.querySelector('[data-copy-full]').addEventListener('click',event=>void copyKey(event.currentTarget,sample,'完整 API Key'))
  }

  for (const id of ['key-search','key-state']) byId(id).addEventListener(id==='key-search'?'input':'change',renderKeys)
  byId('create-key').addEventListener('click',event=>openKeyDialog('create',undefined,event.currentTarget))
  results.addEventListener('click',event=>{
    const button = event.target.closest('button')
    if (!button) return
    const id=Number(button.dataset.copyPrefix??button.dataset.toggleKey??button.dataset.resetKey??button.dataset.deleteKey??button.dataset.keyInfo)
    const key=keys.find(item=>item.id===id)
    if (!key) return
    if (button.hasAttribute('data-copy-prefix')) void copyKey(button,key.prefix,'API Key 前缀')
    else if (button.hasAttribute('data-key-info')) openKeyDialog('detail',key,button)
    else if (button.hasAttribute('data-delete-key')) openKeyDialog('delete',key,button)
    else if (button.hasAttribute('data-reset-key')) openKeyDialog('reset',key,button)
    else if (key.state === 'on') openKeyDialog('disable',key,button)
    else {
      key.state='on'
      renderKeys()
      findVisible('[data-toggle-key="'+id+'"]')?.focus()
      feedback.textContent='密钥已启用'
    }
  })
  dialog.addEventListener('click',event=>{
    if (event.target.closest('[data-do="close"]')||event.target===dialog) dialog.close()
  })
  dialog.addEventListener('close',()=>{
    if(returnTo?.isConnected) returnTo.focus()
    else if(selected) (findVisible('[data-toggle-key="'+selected.id+'"]')??byId('create-key')).focus()
  })
  dialog.addEventListener('submit',event=>{
    event.preventDefault()
    if (action==='delete') {
      keys.splice(keys.indexOf(selected),1)
      renderKeys()
      feedback.textContent='密钥已删除'
      dialog.close()
      return
    }
    if (action==='disable') {
      selected.state='off'
      renderKeys()
      feedback.textContent='密钥已停用'
      dialog.close()
      return
    }
    const form = new FormData(event.target)
    const name = action==='create' ? form.get('name').trim() : selected.name
    if (!name) return
    const state = action==='reset' ? selected.state : 'on'
    if (action==='reset') selected.state='revoked'
    const id = nextId++
    const expiry = action==='reset'?selected.expiry:undefined
    const expiryText = action==='reset'?selected.expiryText:escapeName(form.get('expiry').replace('T',' '))
    const key = {id,name,prefix:'od_demo_key0'+id,state,created:sampleNow.toISOString(),expiry,expiryText}
    keys.unshift(key)
    selected=key
    renderKeys()
    showIssued(key)
  })
  renderKeys()
  if (params.get('key')==='create') byId('create-key').click()
  if (params.get('key')==='reset') findVisible('[data-reset-key="1"]').click()
}
