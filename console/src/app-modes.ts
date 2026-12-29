import type { components } from './api'

type AppModel = components['schemas']['AppView']['model']

export const appModes: Record<AppModel,string> = {
  cascade:'全级联',
  'minicpm-o':'端到端'
}

export type RealtimeModel = 'cascade'|'minicpm-o'

export function isRealtimeModel(model:AppModel):model is RealtimeModel {
  return model==='cascade'||model==='minicpm-o'
}

export function canConnectApp(app:{model:AppModel}) {
  return isRealtimeModel(app.model)
}
