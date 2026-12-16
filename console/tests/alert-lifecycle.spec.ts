import {expect,test} from '@playwright/test'
import {alertLifecycles,alertDuration,type AlertEvent} from '../src/alert-lifecycle'
const event=(id:number,key:string,transition:AlertEvent['transition']):AlertEvent=>({
  id,alert_key:key,transition,service:'cascade-local',subject:'node:GPU 0',rule:'gpu_memory_high',
  severity:'warning',created_at:new Date(id*60000).toISOString()
})
test('告警按稳定身份而非显示名称关联，缺失触发记录不估算时长',()=>{
  const a=event(1,'device-a','firing'), b=event(2,'device-b','firing')
  const recovery=event(3,'device-a','resolved'), missing=event(4,'device-c','resolved')
  const again=event(5,'device-a','firing')
  const result=alertLifecycles([again,missing,recovery,b,a])
  expect(result.open.get('device-a')).toEqual(again)
  expect(result.open.get('device-b')).toEqual(b)
  expect(result.resolved[1]).toEqual({trigger:a,recovery})
  expect(alertDuration(a,recovery)).toBe('2 分 0 秒')
  expect(result.resolved[0].trigger).toBeUndefined()
  expect(alertDuration(undefined,missing)).toBe('—')
})
