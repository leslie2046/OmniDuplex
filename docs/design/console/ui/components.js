
// Shared markup preserves the console's data-do and form dispatch contracts.
function odDialog(node,{title,content,submit='',danger=false,drawer=false}){
  node.className=drawer?'drawer':''
  node.innerHTML=`<div class="between"><h2 id="dialogTitle">${title}</h2>
    <button type="button" class="ghost" aria-label="关闭" data-do="close">${icons.X}</button></div>
    <form data-form="dialog" class="stack topspace">${content}
    <small class="danger" role="alert" id="err" hidden></small>
    ${submit?`<div class="actions"><button type="button" data-do="close">取消</button>
    <button class="${danger?'negative':'primary'}">${submit}</button></div>`:''}</form>`
  if(!node.open)node.showModal()
  node.scrollTop=0
  const focus=danger?node.querySelector('.actions [data-do=close]'):node.querySelector('input:not([disabled],[type=hidden]),textarea:not([disabled]),select:not([disabled])')
  ;(focus||node.querySelector('[data-do=close]')).focus({preventScroll:true})
}
