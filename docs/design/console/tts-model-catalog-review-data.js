/* Review fixtures. Voice IDs and counts are sampled from tts_providers.yaml. */
const ttsCatalogReview = {
  xfyun: {name:'讯飞开放平台', logo:'xunfei.ico', url:'https://cn-huabei-1.xf-yun.com', models:[
    ['x5_clone', 0, [], '标准版 · 增量文本'],
    ['x6_clone', 0, [], '多风格版 · 完整文本'],
  ]},
  minimax: {name:'MiniMax', logo:'minimax.svg', url:'https://api.minimaxi.com/v1', models:[
    ['speech-2.8-turbo', 327, ['female-shaonv','male-qn-qingse','female-yujie']],
    ['speech-2.6-turbo', 327, ['female-shaonv','male-qn-jingying','female-chengshu']],
    ['speech-02-turbo', 327, ['female-shaonv','male-qn-daxuesheng','female-tianmei']],
  ]},
  qwen: {name:'千问', logo:'qianwen.svg', url:'https://dashscope.aliyuncs.com/compatible-mode/v1', models:[
    ['qwen3-tts-flash-realtime', 48, ['Cherry','Serena','Ethan']],
    ['qwen-audio-3.1-tts-flash', 153, ['longanhuan_v3.1','longanlingxin_v3.1','xunanchuan_v3.1']],
    ['qwen-audio-3.0-tts-plus', 2, ['longanlingxin','longanlufeng']],
    ['qwen-audio-3.0-tts-flash', 12, ['longanfengyue','longanyuanfei','longanlingxi']],
    ['cosyvoice-v3-flash', 66, ['longanyang','longanhuan_v3','longhuhu_v3']],
    ['cosyvoice-v3-plus', 2, ['longanyang','longanhuan']],
    ['cosyvoice-v2', 106, ['longyingxiao','longjiqi','longhouge']],
    ['cosyvoice-v3.5-flash', 0, []],
    ['cosyvoice-v3.5-plus', 0, []],
  ]},
  volcengine: {name:'火山引擎', logo:'volcengine.svg', url:'https://openspeech.bytedance.com', models:[
    ['doubao-seed-tts-3.0', 69, ['multi_female_tuanzi_v3_uranus_bigtts','multi_male_taocheng_v3_uranus_bigtts','multi_male_m191_v3_uranus_bigtts']],
    ['seed-icl-2.0', 0, []],
  ]},
  openai: {name:'OpenAI', url:'https://api.openai.com/v1', models:[
    ['gpt-4o-mini-tts', 13, ['marin','cedar','alloy']],
    ['tts-1', 6, ['alloy','echo','fable']],
    ['tts-1-hd', 6, ['alloy','onyx','nova']],
  ]},
  vllm: {name:'vLLM', logo:'vllm.ico', url:'http://127.0.0.1:8000/v1', models:[
    ['Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice', 9, ['vivian','serena','uncle_fu']],
  ]},
}

function ttsReviewVoiceURL(provider, model, theme, connected) {
  return 'tts-voice-library-review.html?' + new URLSearchParams({
    provider, model, theme, ...(connected ? {} : {state:'unconfigured'}),
  })
}

function ttsReviewStoreKey(provider, model) {
  return 'omni-review-tts-catalog:' + provider + ':' + model
}

function ttsReviewStoredVoices(provider, model) {
  try { return JSON.parse(sessionStorage.getItem(ttsReviewStoreKey(provider, model))) }
  catch { return null }
}
