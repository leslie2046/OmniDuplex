import type { Page } from '@playwright/test'
export async function modelSchema(page:Page){
  const llm={features:['文本生成'],parameters:['temperature','max_tokens']}
  const fixed={features:['服务端配置'],parameters:[]}
  await page.route('**/api/me/apps/model-schema',r=>r.fulfill({json:{
    profiles:{'cascade-api':llm,'cascade-local':llm,asr:fixed,judge:fixed,tts:fixed},
    providers:{},rules:{temperature:{label:'温度',min:0,max:2,step:0.1,default:0.7},
      max_tokens:{label:'最大输出 Token',min:1,max:32768,step:1,default:1024}}
  }}))
}
