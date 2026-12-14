import { defineConfig } from '@playwright/test'
import config from './playwright.config'

export default defineConfig({
  ...config,
  testMatch: '**/users.visual.ts',
  outputDir: 'test-results/users-visual',
  snapshotPathTemplate: '{testDir}/baselines/users/{arg}{ext}',
  use: {
    ...config.use,
    browserName: 'chromium',
    deviceScaleFactor: 1,
    timezoneId: 'Asia/Shanghai'
  },
  webServer: {
    ...config.webServer,
    command: 'npm exec -- vite preview --host 127.0.0.1 --port 4173 --strictPort'
  }
})
