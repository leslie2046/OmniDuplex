import type { components } from './api'

type AppModel = components['schemas']['AppView']['model']

export const appModes: Record<AppModel,string> = {
  'cascade-local':'本地级联',
  aura:'AURA 2',
  'cascade-api':'API 级联',
  'minicpm-o':'端到端'
}

export type RealtimeModel = 'cascade-local'|'cascade-api'|'aura'

export function isRealtimeModel(model:AppModel):model is RealtimeModel {
  return model==='cascade-local'||model==='cascade-api'||model==='aura'
}

export function canConnectApp(app:{model:AppModel;provider_model_id?:string|null}){
  return isRealtimeModel(app.model)&&(app.model!=='cascade-api'||Boolean(app.provider_model_id))
}
