import type { components } from './api'

type AppModel = components['schemas']['AppView']['model']

export const appModes: Record<AppModel,string> = {
  'cascade-local':'本地级联',
  aura:'AURA 2',
  'cascade-api':'API 级联',
  'minicpm-o':'端到端'
}

export type RealtimeModel = 'cascade-local'|'aura'

export function isRealtimeModel(model:AppModel):model is RealtimeModel {
  return model==='cascade-local'||model==='aura'
}
