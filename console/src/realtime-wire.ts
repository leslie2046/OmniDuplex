/** Public Gateway wire shape; no legacy protocol or output-event aliases. */
export function realtimeGatewayUrl(origin:string,model:string,diagnostics:readonly ('performance'|'mcp'|'reasoning')[]=[]){
  const url=new URL('/v1/realtime',origin)
  url.protocol=url.protocol==='https:'?'wss:':'ws:'
  url.searchParams.set('model',model)
  url.searchParams.set('protocol','od-v2')
  if(diagnostics.length)url.searchParams.set('diagnostics',diagnostics.join(','))
  return url
}

export function realtimeSessionFields(model:string,textOnly:boolean,outputAudio:boolean,maxTokens?:number){
  return {
    type:'realtime' as const,model,
    output_modalities:outputAudio?['audio']:['text'],
    ...(!textOnly||outputAudio?{
      audio:{input:{format:{type:'audio/pcm',rate:16000}},output:{format:{type:'audio/pcm',rate:24000}}},
      playback_commit_policy:'ack_only'
    }:{}),
    ...(textOnly?{turn_detection:null}:{}),
    ...(maxTokens!=null?{max_output_tokens:maxTokens}:{})
  }
}
