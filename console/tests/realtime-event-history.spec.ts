import {test,expect} from '@playwright/test'
import {MAX_EVENT_COUNT,MAX_EVENT_HISTORY_BYTES,RealtimeEventHistory} from '../src/realtime-event-history'

const append=(history:RealtimeEventHistory,event:{type:string;[key:string]:unknown})=>
  history.append('接收',event.type,event,JSON.stringify(event).length)

test('实时日志预览去除音频、图像和视频，保留协议 ID、文本和错误',()=>{
  const history=new RealtimeEventHistory()
  const media=Buffer.from('synthetic media fixture').toString('base64')
  const input={type:'input_audio_buffer.append',event_id:'evt-1',audio:media,video_frames:[media]}
  const output={type:'response.output_audio.delta',response_id:'rsp-1',delta:media}
  const secondOutput={type:'response.output_audio.delta',response_id:'rsp-2',delta:media}
  append(history,input)
  append(history,output)
  append(history,secondOutput)
  append(history,{type:'provider.future',item:{content:[
    {type:'input_image',image_url:{url:'data:image/png;base64,'+media}},
    {type:'bytes',mime_type:'application/octet-stream',payload:media,bytes:23},
    {type:'input_audio',data:media},
    {type:'output_text',text:'保留普通文本'},
    {type:'extension',source:'data:image/png;base64,'+media},
  ]}})
  append(history,{type:'response.output_text.delta',response_id:'rsp-1',delta:'保留文字分片'})
  append(history,{type:'error',error:{code:'bad_request',message:'参数不可用'}})
  const rows=history.snapshot()
  expect(JSON.stringify(rows)).not.toContain(media)
  expect(JSON.parse(rows[0].raw)).toEqual({type:input.type,event_id:'evt-1',audio:{omitted:'media',characters:media.length},video_frames:{omitted:'media',items:1}})
  expect(JSON.parse(rows[1].raw)).toEqual({type:output.type,response_id:'rsp-1',delta:{omitted:'media',characters:media.length}})
  expect(JSON.parse(rows[2].raw)).toEqual({type:secondOutput.type,response_id:'rsp-2',delta:{omitted:'media',characters:media.length}})
  expect(JSON.parse(rows[3].raw).item.content[1].bytes).toBe(23)
  expect(rows[3].raw).toContain('保留普通文本')
  expect(rows[4].raw).toContain('保留文字分片')
  expect(rows[5].raw).toContain('参数不可用')
  expect(input.audio).toBe(media)
  expect(output.delta).toBe(media)
})

test('超量、无效 JSON、未知和二进制事件保留合法预览而不保存原始大字段',()=>{
  const history=new RealtimeEventHistory()
  append(history,{type:'provider.future',response_id:'rsp-1',payload:'巨大内容'.repeat(20_000)})
  append(history,{type:'provider.unicode',item_id:'it-1',text:'体'.repeat(16_000)})
  history.append('接收','无效 JSON',undefined,83)
  history.append('接收','无效 JSON',undefined,0,1024)
  const entries=history.snapshot().map(({raw})=>JSON.parse(raw))
  expect(entries[0]).toMatchObject({type:'provider.future',response_id:'rsp-1',omitted:'event_too_large'})
  expect(entries[1]).toMatchObject({type:'provider.unicode',item_id:'it-1',omitted:'event_too_large'})
  expect(entries[2]).toEqual({type:'无效 JSON',omitted:'invalid_json',characters:83})
  expect(entries[3]).toEqual({type:'无效 JSON',omitted:'binary',bytes:1024})
  expect(entries[0]).not.toHaveProperty('payload')
  expect(entries[1]).not.toHaveProperty('text')
})

test('模拟半小时音频帧，条数有界且环绕后顺序准确，清空后继续记录',()=>{
  const history=new RealtimeEventHistory()
  const audio=Buffer.alloc(640,67).toString('base64')
  for(let i=0;i<90_000;i++)history.append('发送','input_audio_buffer.append',{type:'input_audio_buffer.append',audio,frame:i},920)
  expect(history.length).toBe(MAX_EVENT_COUNT)
  expect(history.dropped).toBe(85_000)
  expect(history.retainedBytes).toBeLessThan(MAX_EVENT_HISTORY_BYTES)
  const retained=history.snapshot()
  expect(retained.map(({raw})=>JSON.parse(raw).frame)).toEqual(Array.from({length:MAX_EVENT_COUNT},(_,i)=>85_000+i))
  expect(retained[0].raw).not.toContain(audio)
  const revision=history.revision
  history.clear()
  expect(history.revision).toBeGreaterThan(revision)
  expect(history.retainedBytes).toBe(0)
  expect(history.dropped).toBe(0)
  expect(history.snapshot()).toEqual([])
  append(history,{type:'response.done',response_id:'new'})
  expect(history.snapshot()[0].id).toBeGreaterThan(retained.at(-1)!.id)
})

test('较大的普通文本事件在到达条数上限前触发字节上限，只从头部淘汰',()=>{
  const history=new RealtimeEventHistory()
  for(let i=0;i<300;i++)append(history,{type:'provider.text',i,text:'体积'.repeat(3600)})
  const rows=history.snapshot()
  const first=JSON.parse(rows[0].raw).i
  expect(first).toBeGreaterThan(0)
  expect(history.dropped).toBe(first)
  expect(rows.map(({raw})=>JSON.parse(raw).i)).toEqual(Array.from({length:300-first},(_,i)=>first+i))
  expect(history.retainedBytes).toBeLessThanOrEqual(MAX_EVENT_HISTORY_BYTES)
  expect(history.retainedBytes).toBeGreaterThan(MAX_EVENT_HISTORY_BYTES-32*1024)
})
