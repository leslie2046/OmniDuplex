import type { ApiBody } from './api-contract'
import { useState } from 'react'
import { Alert, Button, Input } from './ui'
import { queries } from './client'

export default function LocalLogin({onCancel}:{onCancel:()=>void}){
  const [username,setUsername]=useState('')
  const [password,setPassword]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  async function submit(){
    if(busy||!username||!password)return
    setBusy(true);setError('')
    try{
      const response=await fetch('/auth/local/login',{method:'POST',credentials:'same-origin',cache:'no-store',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({username,password} satisfies ApiBody<'/auth/local/login','post'>)})
      setPassword('')
      if(!response.ok){
        setError(response.status===429?'登录尝试过多，请至少一分钟后重试。':response.status===401?'用户名或密码错误。':'无法完成本地登录，请稍后重试。')
        return
      }
      queries.clear()
      location.replace('/')
    }catch{setPassword('');setError('本地登录服务不可用。')}
    finally{setBusy(false)}
  }
  return <form className="appForm localLogin" onSubmit={e=>{e.preventDefault();void submit()}}>
    <label>用户名<Input name="username" autoComplete="username" maxLength={64} value={username} disabled={busy} onChange={e=>setUsername(e.target.value)} required/></label>
    <label>密码<Input.Password name="password" autoComplete="current-password" maxLength={256} value={password} disabled={busy} onChange={e=>setPassword(e.target.value)} required/></label>
    {error&&<Alert type="error" message={error}/>}
    <Button type="primary" htmlType="submit" block loading={busy} disabled={!username||!password}>登录超级管理员</Button>
    <Button type="link" disabled={busy} onClick={onCancel}>返回 OIDC 登录</Button>
  </form>
}
