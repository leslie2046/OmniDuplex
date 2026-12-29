import {expect,test} from '@playwright/test'
import {realtimeGatewayUrl,realtimeSessionFields} from '../src/realtime-wire'

test('唯一新版 Gateway 路径与 Playground 显式诊断订阅',()=>{
  expect(realtimeGatewayUrl('https://console.test','cascade',['performance','mcp']).toString()).toBe(
    'wss://console.test/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp')
  expect(realtimeGatewayUrl('https://console.test','cascade',['performance','mcp','reasoning']).toString()).toBe(
    'wss://console.test/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance%2Cmcp%2Creasoning')
  expect(realtimeGatewayUrl('http://localhost:8145','minicpm-o').toString()).toBe(
    'ws://localhost:8145/v1/realtime?model=minicpm-o&protocol=od-v2')
})

for(const textOnly of [true,false])for(const audio of [true,false])
  test(`GA session.update 独立输入输出、新格式与采样参数 · ${textOnly} / ${audio}`,()=>{
    const session=realtimeSessionFields('cascade',textOnly,audio,480)
    expect(session).toMatchObject({type:'realtime',model:'cascade',output_modalities:audio?['audio']:['text'],max_output_tokens:480})
    expect(session).not.toHaveProperty('modalities')
    expect(session).not.toHaveProperty('max_tokens')
    expect(session).not.toHaveProperty('max_response_output_tokens')
    if(textOnly)expect(session.turn_detection).toBeNull()
    else expect(session).not.toHaveProperty('turn_detection')
    if(!textOnly||audio)expect(session).toMatchObject({
      audio:{input:{format:{type:'audio/pcm',rate:16000}},output:{format:{type:'audio/pcm',rate:24000}}},
      playback_commit_policy:'ack_only',
    })
    else expect(session).not.toHaveProperty('audio')
  })
