import type { Schema } from './api-contract'

export type ConsoleTimeZone=NonNullable<Schema['Me']['time_zone']>
export const defaultConsoleZone:ConsoleTimeZone='UTC+08:00'

export const consoleZones:Record<ConsoleTimeZone,{iana:string;label:string;option:string}>={
  'UTC+08:00':{iana:'Etc/GMT-8',label:'UTC+08:00',option:'UTC+08:00 · 固定偏移'},
  UTC:{iana:'UTC',label:'UTC±00:00',option:'UTC±00:00 · 协调世界时'},
  'UTC-08:00':{iana:'Etc/GMT+8',label:'UTC−08:00',option:'UTC−08:00 · 固定偏移'},
  'America/Los_Angeles':{iana:'America/Los_Angeles',label:'America/Los_Angeles',option:'America/Los_Angeles · 随夏令时调整'},
}

export function consoleZone(zone?:ConsoleTimeZone|null){
  return consoleZones[zone??defaultConsoleZone]??consoleZones[defaultConsoleZone]
}

const dates=new Map<string,Intl.DateTimeFormat>()
const clocks=new Map<string,Intl.DateTimeFormat>()

export function zonedDate(value:Date|string|number,zone?:ConsoleTimeZone){
  const timeZone=consoleZone(zone).iana
  let formatter=dates.get(timeZone)
  if(!formatter){
    formatter=new Intl.DateTimeFormat('sv-SE',{timeZone,year:'numeric',month:'2-digit',day:'2-digit'})
    dates.set(timeZone,formatter)
  }
  return formatter.format(new Date(value))
}

export function zonedClock(value:Date|string|number,zone?:ConsoleTimeZone,milliseconds=false){
  const timeZone=consoleZone(zone).iana
  const key=timeZone+':'+milliseconds
  let formatter=clocks.get(key)
  if(!formatter){
    formatter=new Intl.DateTimeFormat('en-GB',{timeZone,hour:'2-digit',minute:'2-digit',
      second:'2-digit',fractionalSecondDigits:milliseconds?3:undefined,hourCycle:'h23'})
    clocks.set(key,formatter)
  }
  return formatter.format(new Date(value))
}

export function zonedStamp(value:string|null|undefined,zone?:ConsoleTimeZone){
  if(!value||!Number.isFinite(Date.parse(value)))return '—'
  return zonedDate(value,zone)+' '+zonedClock(value,zone)
}

export function relativeConsoleDate(zone?:ConsoleTimeZone,daysAgo=0){
  const today=Date.parse(zonedDate(Date.now(),zone))
  return new Date(today-daysAgo*86400000).toISOString().slice(0,10)
}

// Check the wall clock against each supported offset. Choose the first occurrence
// during a fall-back and reject nonexistent times in the spring-forward gap.
export function consoleDateTimeToIso(value:string,zone?:ConsoleTimeZone){
  const wall=Date.parse(value+'Z')
  if(Number.isFinite(wall))for(const offset of [8,0,-7,-8]){
    const time=wall-offset*3600000
    if(zonedDate(time,zone)+'T'+zonedClock(time,zone).slice(0,5)===value)return new Date(time).toISOString()
  }
  throw new Error('所选时区中该时间不存在，请重新选择。')
}
