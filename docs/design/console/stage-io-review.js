// Synthetic data only. Real content is requested from the private Stage endpoint on expansion.
const stageIOEscape=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
function stageIOReviewNativeId(value){
 return '<div class="stageIOReviewId"><b>原生请求 ID</b><button type="button" data-native-id="'+value+'" aria-label="复制原生请求 ID"><code>native_'+value.slice(0,12)+'</code></button><small role="status"></small></div>'
}
document.addEventListener('click',async e=>{
 const button=e.target.closest?.('[data-native-id]');if(!button)return
 e.stopImmediatePropagation()
 const value=button.dataset.nativeId
 try{await navigator.clipboard.writeText(value);button.nextElementSibling.textContent='已复制'}catch{button.querySelector('code').textContent=value;button.nextElementSibling.textContent='请手动复制'}
},true)
function stageIOReview(name,input,answer,{tool=false,ignored=false,partial=false,missing=false}={}){
 const fields=/ASR/.test(name)?[['输入','[音频]'],['输出',input]]:
   /响应判定/.test(name)?[['输入',input],['系统提示词','判断本次请求是否需要回复。'],['上下文','当前轮 · 模拟'],['输出 · 判定结果',ignored?'NO':'YES']]:
   name==='LLM'?[['输入',input],['系统提示词','你是出行助手。使用已授权工具查询。'],['上下文','已授权工具的当前可见结果 · 模拟'],tool?['输出 · 工具调用','本次请求仅发起工具调用，不产生最终回答。']:['Final Answer',answer]]:
   /语音合成/.test(name)?[['输入',answer],['输出','[音频]']]:[]
 return '<section class="stageIOReview"><small>Stage 输入与输出 · 模拟数据 '+(partial?'· 部分已记录':'')+'</small>'+
  (missing||!fields.length?'<small>未记录 Stage 输入和输出（旧记录、未上报或内容已删除）。</small>':fields.map(([label,value])=>'<div class="stageIOReviewBlock"><div class="stageIOReviewHead"><b>'+label+'</b>'+(value==='[音频]'?'':'<div><button type="button" data-stage-io="copy" aria-label="复制 '+label+'">'+icons.Copy+'</button><button type="button" data-stage-io="zoom" aria-label="放大 '+label+'">'+icons.ArrowUpRight+'</button></div>')+'</div><pre tabindex="0">'+stageIOEscape(value)+'</pre></div>').join(''))+
  '<small>仅本请求的平台真实可观测内容；音频仅显示占位，不保存录音或 Base64。</small></section>'
}
document.addEventListener('click',async e=>{
 const b=e.target.closest?.('[data-stage-io]');if(!b)return
 e.stopImmediatePropagation()
 const pre=b.closest('.stageIOReviewBlock').querySelector('pre')
 if(b.dataset.stageIo==='copy'){
   try{await navigator.clipboard.writeText(pre.textContent);b.title='已复制'}catch{const range=document.createRange();range.selectNodeContents(pre);getSelection().removeAllRanges();getSelection().addRange(range);b.title='请手动复制'}
 }else{
   const dialog=document.createElement('dialog');dialog.className='stageIOReviewDialog'
   const title=document.createElement('h3');title.textContent=b.closest('.stageIOReviewBlock').querySelector('b').textContent
   const content=document.createElement('pre');content.textContent=pre.textContent
   const close=document.createElement('button');close.textContent='关闭';close.type='button'
   dialog.append(title,close,content);document.body.append(dialog)
   close.onclick=()=>dialog.close();dialog.onclose=()=>{dialog.remove();b.focus()};dialog.showModal()
 }
},true)

// Tool activity is separate from Native Stage. Content here is synthetic only.
function toolIOReviewExample(name,status){
 const fields=[['输入',JSON.stringify({query:name},null,2)],['输出',status==='执行中'?'未记录：等待工具返回':status==='已打断'?'未记录：本调用已取消':JSON.stringify(status==='超时'?{error:'tool_timeout'}:{result:'模拟结果'},null,2)]]
 return '<section class="stageIOReview"><small>工具输入与输出 · 模拟数据</small>'+fields.map(([label,value])=>'<div class="stageIOReviewBlock"><div class="stageIOReviewHead"><b>'+label+'</b><div><button type="button" data-stage-io="copy" aria-label="复制 '+label+'">'+icons.Copy+'</button><button type="button" data-stage-io="zoom" aria-label="放大 '+label+'">'+icons.ArrowUpRight+'</button></div></div><pre tabindex="0">'+stageIOEscape(value)+'</pre></div>').join('')+'<small>仅展示该调用已实际记录且有权查看的内容。</small></section>'
}
