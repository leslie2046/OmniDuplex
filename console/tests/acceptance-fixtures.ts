import { defineConfig, mergeConfig } from 'vite'
import baseConfig from '../vite.config'
import type { Plugin } from 'vite'
import type { ApiResponse } from '../src/api-contract'

// Playwright routes take precedence. Only supply background reads that otherwise
// reach the development proxy when a test does not need these optional lists.
const lists = [
  '/api/me/apps/available-api-models',
  '/api/me/apps/available-api-asr-models',
  '/api/me/apps/available-api-tts-models',
  '/api/admin/inference/maintenance',
  '/api/admin/inference/native-probes',
  '/api/admin/inference/rolling-jobs',
  '/api/admin/inference/rolling-jobs/targets',
] as const
const empty: ApiResponse<typeof lists[number]> = []
const noLocalModels: ApiResponse<'/api/me/apps/local-models'> = {cascade:{local:{},managed:{}},aura:{local:{},managed:{}}}
const noTools: ApiResponse<'/api/me/apps/{aid}/mcp'> = {executor_enabled:false, tools:[], version:0}

export const acceptanceFixtures: Plugin = {
  name: 'console-acceptance-fixtures',
  configurePreviewServer(server) {
    server.middlewares.use((req, res, next) => {
      if (req.method !== 'GET') return next()
      const path = req.url?.split('?')[0] ?? ''
      const body = lists.some(route => route === path) ? empty
        : path === '/api/me/apps/local-models' ? noLocalModels
        : /^\/api\/me\/apps\/(local|app_demo)\/mcp$/.test(path) ? noTools : undefined
      if (!body) return next()
      res.setHeader('Content-Type', 'application/json')
      res.end(JSON.stringify(body))
    })
  },
}

export default defineConfig(env => mergeConfig(baseConfig(env), {plugins:[acceptanceFixtures]}))
