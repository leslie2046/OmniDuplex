import type { Page } from '@playwright/test'
export async function modelSchema(page:Page){
  const llm={features:['文本生成'],parameters:['temperature','max_tokens']}
  const local={...llm,parameters:[...llm.parameters,'top_p','top_k','min_p','presence_penalty','repetition_penalty']}
  const fixed={features:['服务端配置'],parameters:[]}
  await page.route('**/api/me/apps/model-schema',r=>r.fulfill({json:{
    profiles:{'cascade-api':llm,'cascade-local':local,asr:fixed,judge:fixed,tts:{features:['语音合成'],parameters:['tts_speaker','tts_language','tts_instruct']}},
    providers:{},rules:{temperature:{label:'温度',min:0,max:2,step:0.1,default:0.7},
      top_p:{label:'Top P',min:0.01,max:1,step:0.01},
      top_k:{label:'Top K',min:-1,max:100000,step:1,exclude:[0]},
      min_p:{label:'Min P',min:0,max:1,step:0.01},
      presence_penalty:{label:'Presence Penalty',min:-2,max:2,step:0.01},
      repetition_penalty:{label:'Repetition Penalty',min:0.01,max:2,step:0.01},
      tts_speaker:{label:'音色',length:128},tts_language:{label:'合成语言',length:128},
      tts_instruct:{label:'语音合成提示词',length:1000},
      max_tokens:{label:'最大输出 Token',min:1,max:32768,step:1,default:1024}}
  }}))
}
