import {expect,test} from '@playwright/test'
import {PlaybackBuffer,type PlaybackDiagnostics,type PlaybackPreset} from '../src/playback-buffer'

function harness(preset:PlaybackPreset) {
  let at=0,scheduled=0,seq=0
  const timers=new Map<number,{at:number;callback:()=>void}>()
  const starts:{name:string;start:number}[]=[]
  const metrics:PlaybackDiagnostics[]=[]
  const buffer=new PlaybackBuffer<{name:string;ms:number}>(preset,{
    clock:()=>at/1000,wall:()=>at,
    schedule:({name,ms})=>{
      const start=Math.max(at,scheduled)
      starts.push({name,start})
      scheduled=start+ms
      return {start:start/1000,end:scheduled/1000}
    },
    setTimer:(callback,delay)=>{timers.set(++seq,{at:at+delay,callback});return seq},
    clearTimer:ticket=>{timers.delete(ticket)},
    report:record=>metrics.push(record),
    failed:()=>{throw Error('unexpected scheduling error')}
  })
  return {buffer,starts,metrics,timers,chunk:(id:string,ms:number)=>buffer.append(id,{name:id,ms},ms,at),
    advance:(next:number)=>{
      while(true){
        const due=[...timers].filter(([,event])=>event.at<=next).sort((a,b)=>a[1].at-b[1].at)[0]
        if(!due)break
        const [ticket,event]=due;timers.delete(ticket);at=event.at;event.callback()
      }
      at=next
    }}
}

test('no buffer keeps immediate scheduling; balanced uses audio duration and stable holds longer',()=>{
  const raw=harness('none')
  raw.chunk('r',20)
  expect(raw.starts).toEqual([{name:'r',start:0}])
  expect(raw.metrics[0]).toEqual({estimatedStartMs:0,initialHoldMs:0,underruns:0,underrunMs:0,measuresUnderruns:false})
  for(const [preset,ms] of [['balanced',240],['stable',320]] as const){
    const h=harness(preset)
    h.chunk('r',ms-40)
    h.advance(19)
    expect(h.starts).toHaveLength(0)
    h.chunk('r',40)
    expect(h.starts[0].start).toBe(19)
    expect(h.timers.size).toBe(0)
  }
})
test('max wait is measured from the first held packet, not restarted by later packets',()=>{
  for(const [preset,deadline] of [['balanced',400],['stable',600]] as const){
    const h=harness(preset)
    h.chunk('r',20)
    h.advance(deadline-1)
    h.chunk('r',20)
    expect(h.starts).toHaveLength(0)
    h.advance(deadline)
    expect(h.starts[0].start).toBe(deadline)
    expect(h.metrics[0].initialHoldMs).toBe(deadline)
  }
})
test('underrun is counted when continuation actually resumes, and raises the rebuffer target',()=>{
  const h=harness('balanced')
  h.chunk('r',240)
  h.advance(300)
  h.chunk('r',240)
  expect(h.starts).toHaveLength(1)
  h.advance(350)
  h.chunk('r',40)
  expect(h.starts[1].start).toBe(350)
  expect(h.metrics.at(-1)).toMatchObject({underruns:1,underrunMs:110})
  h.buffer.done('r')
  expect(h.metrics.at(-1)?.underruns).toBe(1) // natural end is not a gap
})
test('success drains short tail, discards are scoped, and late packets do not recreate cancelled audio',()=>{
  const h=harness('stable')
  h.chunk('a',20)
  h.chunk('b',20)
  h.advance(13)
  h.buffer.discard('a')
  h.chunk('a',320)
  h.buffer.done('b')
  h.chunk('b',320)
  expect(h.starts).toEqual([{name:'b',start:13}])
  h.chunk('c',20)
  h.buffer.discard()
  h.advance(1000)
  h.chunk('c',320)
  expect(h.starts).toHaveLength(1)
  expect(h.timers.size).toBe(0)
})
