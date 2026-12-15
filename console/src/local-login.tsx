import type { ApiBody } from './api-contract'
import { useRef, useState } from 'react'
import { Alert, Button, Icon, Input } from './ui'
import { queries } from './client'

// Both login choices share this component; the local form is available only
// when the server reports an initialized local administrator.
export default function LocalLogin({enabled}:{enabled:boolean}){
  const [username,setUsername]=useState('')
  const [password,setPassword]=useState('')
  const [visible,setVisible]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const submitting=useRef(false)
  async function submit(){
    if(!enabled||submitting.current||!username||!password)return
    submitting.current=true
    setBusy(true);setError('')
    try{
      const response=await fetch('/auth/local/login',{method:'POST',credentials:'same-origin',cache:'no-store',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({username,password} satisfies ApiBody<'/auth/local/login','post'>)})
      setPassword('');setVisible(false)
      if(!response.ok){
        setError(response.status===429?'登录尝试过多，请至少一分钟后重试。':response.status===401?'用户名或密码错误，请重新输入。':'无法完成本地登录，请稍后重试。')
        return
      }
      queries.clear()
      location.replace('/')
    }catch{setPassword('');setVisible(false);setError('本地登录服务不可用。')}
    finally{submitting.current=false;setBusy(false)}
  }
  return <>
    {enabled&&<>
      <form className="localLogin" onSubmit={e=>{e.preventDefault();void submit()}}>
        <div className="loginField">
          <label htmlFor="local-username">用户名</label>
          <Input id="local-username" name="username" autoComplete="username" placeholder="请输入用户名" maxLength={64} value={username} disabled={busy} onChange={e=>setUsername(e.target.value)} required/>
        </div>
        <div className="loginField">
          <label htmlFor="local-password">密码</label>
          <div className="loginPassword">
            <Input id="local-password" name="password" type={visible?'text':'password'} autoComplete="current-password" placeholder="请输入密码" maxLength={256} value={password} disabled={busy} onChange={e=>setPassword(e.target.value)} required/>
            <Button className="passwordToggle" type="text" htmlType="button" aria-label={visible?'隐藏密码':'显示密码'} aria-pressed={visible}
              disabled={busy} onClick={()=>setVisible(v=>!v)} icon={<Icon name={visible?'EyeOff':'Eye'} size={18}/>}/>
          </div>
        </div>
        {error&&<Alert type="error" message={error}/>}
        <Button type="primary" htmlType="submit" block aria-label="登录" aria-busy={busy} loading={busy} disabled={busy}>登录</Button>
      </form>
      <div className="loginDivider">或</div>
    </>}
    <Button className="ssoLogin" type={enabled?'default':'primary'} href="/auth/login" disabled={busy}
      icon={<Icon name="LogIn"/>}>通过 SSO 登录</Button>
    <small className="ssoNote">首次使用 SSO 登录，平台可能需要管理员审批。</small>
  </>
}
