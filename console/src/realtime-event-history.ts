// Browser debugging only. Never mutate or forward this projection back to the call.
export const MAX_EVENT_COUNT = 5_000
export const MAX_EVENT_HISTORY_BYTES = 2 * 1024 * 1024
const MAX_EVENT_BYTES = 32 * 1024
const MAX_LABEL_CHARS = 128
const encoder = new TextEncoder()
const mediaFields = new Set([
  'audio', 'audio_data', 'audio_base64', 'audio_b64', 'audio_url', 'audio_chunk', 'audio_bytes',
  'input_audio', 'output_audio', 'ref_audio', 'tts_ref_audio', 'reference_audio', 'pcm', 'pcm16',
  'image', 'image_data', 'image_base64', 'image_b64', 'image_url', 'image_bytes', 'input_image', 'output_image',
  'video', 'video_data', 'video_base64', 'video_url', 'video_frame', 'video_frames', 'frames_base64',
  'binary', 'binary_data', 'binary_payload', 'base64', 'b64', 'b64_json', 'bytes',
])
const mediaDelta = /(?:^|[._])(?:audio|image|video|media|binary)[._]delta$/i
const invalidType = '无效 JSON'
type Direction = '发送' | '接收'
export type WireEvent = {id:number;at:string;direction:Direction;type:string;raw:string}
type MeasuredEntry = {entry:WireEvent;bytes:number}

function mediaPlaceholder(value:unknown) {
  if(typeof value==='string')return {omitted:'media',characters:value.length}
  if(Array.isArray(value))return {omitted:'media',items:value.length}
  return {omitted:'media'}
}
function reportMetadata(payload:unknown) {
  if(!payload||typeof payload!=='object')return {}
  const record=payload as Record<string,unknown>
  return Object.fromEntries(['event_id','request_id','response_id','item_id','input_item_id','call_id'].flatMap(key=>{
    const value=record[key]
    return typeof value==='string'&&value.length<=MAX_LABEL_CHARS&&/^[\w.:-]+$/.test(value)?[[key,value]]:[]
  }))
}
function project(type:string,payload:unknown,characters:number,binaryBytes?:number) {
  if(binaryBytes!==undefined)return JSON.stringify({type,omitted:'binary',bytes:binaryBytes})
  if(/^response\.reasoning(?:[._]|$)/.test(type))
    return JSON.stringify({type,...reportMetadata(payload),omitted:'reasoning_summary'})
  if(type===invalidType)return JSON.stringify({type,omitted:'invalid_json',characters})
  const oversized=()=>JSON.stringify({type,...reportMetadata(payload),omitted:'event_too_large',characters})
  // Do not walk or duplicate giant payloads just to display a preview.
  if(characters>MAX_EVENT_BYTES)return oversized()
  try {
    const isMediaDelta=mediaDelta.test(type)
    const raw=JSON.stringify(payload,function(key,value:unknown){
      const field=key.replace(/[A-Z]/g,c=>'_'+c.toLowerCase()).toLowerCase()
      const parent=this as {type?:unknown;mime_type?:unknown;mimeType?:unknown}
      const mediaParent=typeof parent.type==='string'&&/^(?:input_|output_)?(?:audio|image|video|binary)(?:\/|$)/i.test(parent.type)
      const mime=parent.mime_type??parent.mimeType
      const mediaMime=typeof mime==='string'&&/^(?:audio|image|video)\/|^application\/octet-stream$/i.test(mime)
      const blockType=value&&typeof value==='object'?(value as {type?:unknown}).type:undefined
      if((typeof blockType==='string'&&/^(?:reasoning|thinking|redacted_thinking)(?:[._]|$)/.test(blockType))||
        (value!=null&&typeof value!=='boolean'&&typeof value!=='number'&&/^(?:reasoning(?:_content|_summary|_summary_text|_text|_details|_signature)?|thinking(?:_content|_text|_signature)?|redacted_thinking)$/.test(field)))
        return {omitted:'reasoning_summary'}
      if(value!=null&&typeof value!=='number'&&typeof value!=='boolean'&&(mediaFields.has(field)
        ||((field==='delta'||field==='data'||field==='payload'||field==='chunk')&&(isMediaDelta||mediaParent||mediaMime))
        ||(typeof value==='string'&&/^data:(?:(?:audio|image|video)\/|[^,]*;base64,)/i.test(value))))return mediaPlaceholder(value)
      return value
    })??'null'
    return encoder.encode(raw).length>MAX_EVENT_BYTES?oversized():raw
  } catch {
    return JSON.stringify({type,...reportMetadata(payload),omitted:'event_not_previewable',characters})
  }
}

export class RealtimeEventHistory {
  private readonly entries = new Array<MeasuredEntry|undefined>(MAX_EVENT_COUNT)
  private first = 0
  private count = 0
  private bytes = 0
  private nextId = 0
  private evictions = 0
  get revision(){return this.nextId}
  get length(){return this.count}
  get dropped(){return this.evictions}
  get retainedBytes(){return this.bytes}
  append(direction:Direction,reportedType:string,payload:unknown,characters:number,binaryBytes?:number) {
    const type=reportedType.length>0&&reportedType.length<=MAX_LABEL_CHARS?reportedType:'unknown'
    const raw=project(type,payload,characters,binaryBytes)
    const entry={id:this.nextId++,at:new Date().toISOString(),direction,type,raw}
    // Count the whole retained record, including the JSON export's quoting/escaping.
    const bytes=encoder.encode(JSON.stringify(entry)).length+1
    while(this.count>=MAX_EVENT_COUNT||this.bytes+bytes>MAX_EVENT_HISTORY_BYTES){
      this.bytes-=this.entries[this.first]!.bytes
      this.entries[this.first]=undefined
      this.first=(this.first+1)%MAX_EVENT_COUNT
      this.count--
      this.evictions++
    }
    this.entries[(this.first+this.count)%MAX_EVENT_COUNT]={entry,bytes}
    this.count++
    this.bytes+=bytes
  }
  snapshot():WireEvent[]{
    return Array.from({length:this.count},(_,i)=>this.entries[(this.first+i)%MAX_EVENT_COUNT]!.entry)
  }
  clear(){
    this.entries.fill(undefined)
    this.first=this.count=this.bytes=this.evictions=0
    this.nextId++
  }
}
