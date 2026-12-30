import type { Page } from '@playwright/test'
import type { Schema } from '../src/api-contract'

export async function localLlmCatalog(page:Page,profile:Schema['ModelProfile']){
  await page.route('**/api/me/apps/available-api-models',r=>r.fulfill({json:[{
    id:'local-llm',label:'本地 LLM',alias:'本地 LLM',model_id:'local',provider_name:'本地推理',
    binding_id:null,binding_ids:[null,'local-llm'],default_for_api_speech:true,profile
  }]}))
}

export async function modelSchema(page:Page,localTtsInstructions=true){
  const llm={features:['文本生成'],parameters:['temperature','max_tokens']}
  const local={...llm,parameters:[...llm.parameters,'top_p','top_k','min_p','presence_penalty','repetition_penalty']}
  const fixed={features:['服务端配置'],parameters:[]}
  await localLlmCatalog(page,local)
  await page.route('**/api/me/apps/model-schema',r=>r.fulfill({json:{
    profiles:{hosted_llm:llm,cascade:local,asr:fixed,local_asr:{...fixed,models:['Qwen/Qwen3-ASR-0.6B','Qwen/Qwen3-ASR-1.7B'],asr_parameters:[{name:'temperature',scope:'upstream',type:'float',label:{zh_Hans:'温度'},min:0,max:2,step:0.01,default:0},{name:'max_tokens',scope:'upstream',type:'int',label:{zh_Hans:'最大输出 Token'},min:1,max:2048,step:1,default:256}]},judge:fixed,tts:{features:['语音合成'],parameters:['tts_speaker','tts_language','tts_instruct']},cascade_tts:{features:['语音合成'],parameters:['tts_speaker','tts_language',...(localTtsInstructions?['tts_instruct']:[])]}},
    local_tts_default_voices:{'Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice':'vivian','Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice':'vivian'},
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
