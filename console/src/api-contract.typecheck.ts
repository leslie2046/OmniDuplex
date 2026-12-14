// Compile-time assertions in a .ts file so skipLibCheck cannot skip them.
import type { ApiBody, ApiResponse } from './api-contract'

type Assert<T extends true>=T
type IsNever<T>=[T] extends [never]?true:false
type NotNever<T>=IsNever<T> extends true?false:true

type ProviderCatalog=ApiResponse<'/api/admin/providers'>
type McpCatalog=ApiResponse<'/api/admin/mcp'>
type Trace=ApiResponse<'/api/me/sessions/{session_id}/responses'>['items'][number]
type Login=ApiBody<'/auth/local/login','post'>
type CreateApp=ApiBody<'/api/me/apps','post'>

export type ContractAssertions=[
  Assert<NotNever<ProviderCatalog>>,
  Assert<NotNever<McpCatalog>>,
  Assert<'providers' extends keyof ProviderCatalog?true:false>,
  Assert<'servers' extends keyof McpCatalog?true:false>,
  Assert<'servers' extends keyof ProviderCatalog?false:true>,
  Assert<'providers' extends keyof McpCatalog?false:true>,
  Assert<NotNever<ApiResponse<'/api/me/apps','post',201>>>,
  Assert<IsNever<ApiResponse<'/v1/realtime/tickets','post',204>>>,
  Assert<NotNever<Login>>,
  Assert<'password' extends keyof Login?true:false>,
  Assert<'provider_model_id' extends keyof CreateApp?true:false>,
  Assert<Trace['browser_packet_to_playback_ms'] extends number|null?true:false>
]
