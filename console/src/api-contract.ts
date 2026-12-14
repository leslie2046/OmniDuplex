/** Compile-time HTTP contract. WebSocket events are intentionally separate. */
import type { components, paths } from './api'

export type Schema=components['schemas']
type JsonResponse<Op,Code extends number>=Op extends {
  responses:Record<Code,{content:{'application/json':infer Body}}>
}?Body:never
type JsonBody<Op>=Op extends {requestBody:{content:{'application/json':infer Body}}}?Body:never

/** Resolve by path/method to avoid ambiguous OpenAPI schema names (e.g. Catalog). */
export type ApiResponse<P extends keyof paths,M extends keyof paths[P]='get' & keyof paths[P],Code extends number=200>=
  JsonResponse<NonNullable<paths[P][M]>,Code>
export type ApiBody<P extends keyof paths,M extends keyof paths[P]>=JsonBody<NonNullable<paths[P][M]>>
