// The server is the only source of persisted credential previews. Never use a
// preview as a write payload. Legacy servers without preview fields still work.
type Endpoint={configured:boolean;endpoint_host:string;endpoint_preview?:string|null;has_authorization:boolean;authorization_preview?:string|null}
type Provider={has_api_key:boolean;api_key_preview?:string|null}
export function containsMask(value:string){
  return /\*{6,}/.test(value)||/(?:%2a){6,}/i.test(value)
}
export function maskedEndpoint(server?:Endpoint){
  return server?.endpoint_preview||(server?.configured&&server.endpoint_host?server.endpoint_host+'/******':'')
}
export function maskedAuthorization(server?:Endpoint){
  return server?.authorization_preview||(server?.has_authorization?'********':'')
}
export function maskedApiKey(provider?:Provider){
  return provider?.api_key_preview||(provider?.has_api_key?'********':'')
}
