// Display only. Never use a shortened ID as a request, correlation or storage key.
export type CorrelationKind = 'ses'|'evt'|'item'|'input'|'res'|'native'|'call'|'req'
const aliases:Partial<Record<CorrelationKind,readonly string[]>>={ses:['ses_','sess_'],evt:['evt_','event_'],res:['res_','resp_','response_','resp-'],call:['call_','call-'],req:['req_','request_','req-','request-']}
function payload(kind:CorrelationKind, value:string) {
  const existing=(aliases[kind]??[kind+'_']).find(prefix=>value.startsWith(prefix))
  return existing ? value.slice(existing.length) : value
}
export function correlationLabel(kind:CorrelationKind, value:string|null|undefined, peers:readonly (string|null|undefined)[]=[]){
  if(!value)return '—'
  const part=payload(kind,value)
  const others=[...new Set(peers)].filter((peer):peer is string=>!!peer&&peer!==value).map(peer=>payload(kind,peer))
  // The exceptionally ambiguous alias pair must remain distinguishable.
  if(others.includes(part))return kind+'_'+part+' ('+value+')'
  let length=12
  while(length<part.length&&others.some(other=>other.slice(0,length)===part.slice(0,length)))length++
  return kind+'_'+part.slice(0,length)
}
