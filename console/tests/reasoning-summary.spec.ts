import {expect,test} from '@playwright/test'
import {ReasoningSummaries,reasoningDelta,reasoningDone,type ReasoningSummary} from '../src/reasoning-summary'
import {RealtimeEventHistory} from '../src/realtime-event-history'

const delta=(id:string,segment:string,text:string)=>({type:reasoningDelta,response_id:id,segment_id:segment,delta:text})
const done=(id:string,segment:string,status:string,duration_ms?:number)=>({type:reasoningDone,response_id:id,segment_id:segment,status,duration_ms})

test('summary is scoped by live response, ordered by segment, bounded and terminal',()=>{
  const rows:ReasoningSummary[]=[]
  const tracker=new ReasoningSummaries(row=>rows.push(row))
  tracker.accept(delta('r1','s1','late before created'))
  expect(rows).toHaveLength(0)
  tracker.open('r1')
  tracker.accept(delta('r1','s1','public '))
  tracker.accept(delta('r2','s1','foreign'))
  tracker.accept(delta('r1','s1','summary'))
  tracker.accept(delta('r1','s2','second'))
  expect(rows.map(row=>row.text)).toEqual(['public ','public summary','second'])
  expect(rows[0].id).toBe(rows[1].id)
  expect(rows[2].id).not.toBe(rows[1].id)
  tracker.accept(done('r1','s1','completed',1240))
  tracker.accept(done('r1','s1','failed'))
  tracker.accept(delta('r1','s1','late delta'))
  expect(rows.at(-1)).toMatchObject({text:'public summary',status:'completed',duration_ms:1240})
  tracker.finish('r1','cancelled')
  expect(rows.at(-1)).toMatchObject({text:'second',status:'cancelled'})
  tracker.open('r2')
  tracker.accept(delta('r1','s2','cross response late'))
  tracker.accept(done('r2','empty','completed'))
  expect(rows.at(-1)).toMatchObject({responseId:'r2',text:'',status:'completed'})
  expect(rows.at(-1)).not.toHaveProperty('duration_ms')
  tracker.accept(delta('r2','long','x'.repeat(65000)))
  expect(rows.at(-1)?.text.length).toBe(16000)
  tracker.stop(true)
  const count=rows.length
  tracker.accept(delta('r2','late','late after disconnect'))
  expect(rows).toHaveLength(count)
})

test('reasoning diagnostics and unknown nested reasoning fields never enter debug/export content',()=>{
  const h=new RealtimeEventHistory()
  for(const event of [delta('r1','s1','PUBLIC-SUMMARY-SECRET'),done('r1','s1','completed'),
    {type:'response.output_text.delta',delta:'ordinary answer',provider:{reasoning_content:'HIDDEN-REASONING',thinking:{text:'HIDDEN-BLOCK'},content:[{type:'redacted_thinking',data:'PRIVATE-DATA',signature:'PRIVATE-SIGNATURE'}]}}]){
    h.append('接收',event.type,event,JSON.stringify(event).length)
  }
  const exported=JSON.stringify(h.snapshot())
  expect(exported).not.toContain('PUBLIC-SUMMARY-SECRET')
  expect(exported).not.toContain('HIDDEN-REASONING')
  expect(exported).not.toContain('HIDDEN-BLOCK')
  expect(exported).not.toContain('PRIVATE-DATA')
  expect(exported).not.toContain('PRIVATE-SIGNATURE')
  expect(exported).toContain('ordinary answer')
  expect(JSON.parse(h.snapshot()[0].raw)).toEqual({type:reasoningDelta,response_id:'r1',omitted:'reasoning_summary'})
})

test('configured mode may report neutral absence only after actual completed response',()=>{
  const rows:ReasoningSummary[]=[]
  const tracker=new ReasoningSummaries(row=>rows.push(row),true)
  tracker.open('r1')
  expect(rows).toHaveLength(0)
  tracker.finish('r1','completed',false) // internal tool continuation
  expect(rows).toHaveLength(0)
  tracker.open('r2')
  tracker.finish('r2','completed')
  expect(rows).toHaveLength(1)
  expect(rows[0]).toMatchObject({responseId:'r2',text:'',status:'completed'})
  expect(rows[0]).not.toHaveProperty('duration_ms')
  tracker.finish('r2','completed')
  tracker.open('r3')
  tracker.finish('r3','cancelled')
  expect(rows).toHaveLength(1)
  const unconfigured=new ReasoningSummaries(row=>rows.push(row))
  unconfigured.open('r4');unconfigured.finish('r4','completed')
  expect(rows).toHaveLength(1)
})
