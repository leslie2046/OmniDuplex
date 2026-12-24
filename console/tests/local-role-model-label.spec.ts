import {expect,test} from '@playwright/test'
import {historyModel,localName} from '../src/model-display'

test('本地四个角色、未知、原始命名空间与历史 API 身份',()=>{
  expect(localName('Qwen/Qwen3-ASR-1.7B','asr')).toBe('本地ASR/Qwen3-ASR-1.7B')
  expect(localName('Qwen/Qwen3.5-4B','llm')).toBe('本地LLM/Qwen3.5-4B')
  expect(localName('Qwen/Qwen3-TTS','tts')).toBe('本地TTS/Qwen3-TTS')
  expect(localName('Qwen/Qwen3-Judge','judge')).toBe('本地Judge/Qwen3-Judge')
  expect(localName('some-org/other-model','llm')).toBe('本地LLM/some-org/other-model')
  expect(localName(undefined,'asr')).toBe('本地ASR/型号未上报')
  expect(historyModel('DeepSeek / deepseek-chat','deepseek-chat','llm')).toBe('DeepSeek / deepseek-chat')
  expect(historyModel('Qwen / Qwen3-ASR-1.7B',null,'asr')).toBe('本地ASR/Qwen3-ASR-1.7B')
  expect(historyModel(null,null,'tts')).toBe('服务默认（型号未记录）')
})
