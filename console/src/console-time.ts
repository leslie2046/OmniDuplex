import type { Schema } from './api-contract'

export type ConsoleTimeZone=NonNullable<Schema['Me']['time_zone']>
export const defaultConsoleZone:ConsoleTimeZone='UTC+08:00'

const legacyZones:Readonly<Record<string,{iana:string;label:string}>>={
  'UTC+08:00':{iana:'Etc/GMT-8',label:'UTC+08:00'},
  UTC:{iana:'UTC',label:'UTC±00:00'},
  'UTC-08:00':{iana:'Etc/GMT+8',label:'UTC−08:00'},
}
const browserAliases:Readonly<Record<string,string>>={
  'Asia/Ho_Chi_Minh':'Asia/Saigon','Asia/Kolkata':'Asia/Calcutta','Asia/Kathmandu':'Asia/Katmandu',
  'America/Coyhaique':'','Europe/Kyiv':'Europe/Kiev',
}
const resolvedZones=new Map<string,string|null>()
const zoneLabels=new Map<string,string>()
export function browserZone(zone:string){
  if(!resolvedZones.has(zone)){
    let result:string|null=null
    for(const candidate of [zone,browserAliases[zone]]){
      if(!candidate)continue
      try{new Intl.DateTimeFormat('zh-CN',{timeZone:candidate});result=candidate;break}catch(e){
        if(!(e instanceof RangeError))throw e
      }
    }
    resolvedZones.set(zone,result)
  }
  return resolvedZones.get(zone)??null
}
export function isLegacyConsoleZone(zone:string){return Object.hasOwn(legacyZones,zone)}
export function consoleZone(zone?:ConsoleTimeZone|null){
  const id=zone??defaultConsoleZone
  if(isLegacyConsoleZone(id))return {...legacyZones[id],supported:true}
  const iana=browserZone(id)
  if(!iana)return {iana:'UTC',label:'UTC（浏览器不支持站点时区）',supported:false}
  if(!zoneLabels.has(id)){
    const label=new Intl.DateTimeFormat('zh-CN',{timeZone:iana,timeZoneName:'longGeneric'})
      .formatToParts(new Date()).find(part=>part.type==='timeZoneName')?.value
    zoneLabels.set(id,label&&/[\p{Script=Han}]/u.test(label)&&!/[A-Za-z]/.test(label)?label:'站点时区')
  }
  return {iana,label:zoneLabels.get(id)!,supported:true}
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

// Discover both offsets around a clock transition, then round-trip each candidate.
// This preserves the earlier instant in a repeated hour and rejects a skipped time.
export function consoleDateTimeToIso(value:string,zone?:ConsoleTimeZone){
  const {iana,supported}=consoleZone(zone)
  if(!supported)throw new Error('此浏览器不支持站点时区，无法设置到期时间。')
  const wall=Date.parse(value+'Z')
  if(Number.isFinite(wall)){
    const offsets=new Set<number>()
    const readOffset=new Intl.DateTimeFormat('en-GB',{timeZone:iana,timeZoneName:'longOffset'})
    for(let h=-36;h<=36;h+=6){
      const label=readOffset.formatToParts(wall+h*3600000).find(part=>part.type==='timeZoneName')?.value
      if(label==='GMT'){offsets.add(0);continue}
      const match=label?.match(/^GMT([+-])(\d{2}):(\d{2})(?::(\d{2}))?$/)
      if(match)offsets.add((match[1]==='-'?-1:1)*(+match[2]*3600 + +match[3]*60 + +(match[4]??0))*1000)
    }
    const candidates=[...offsets].map(offset=>wall-offset).sort((a,b)=>a-b)
    for(const candidate of candidates){
      if(zonedDate(candidate,zone)+'T'+zonedClock(candidate,zone).slice(0,5)===value)
        return new Date(candidate).toISOString()
    }
  }
  throw new Error('所选时区中该时间不存在，请重新选择。')
}
