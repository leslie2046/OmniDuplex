import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: 'tests',
  workers: 1,
  timeout: 60_000,
  forbidOnly: true,
  updateSnapshots: 'none',
  snapshotPathTemplate: '{testDir}/baselines/{arg}{ext}',
  use: {
    baseURL: 'http://127.0.0.1:4173',
    locale: 'zh-CN',
    reducedMotion: 'reduce',
    trace: 'retain-on-failure',
    viewport: {width: 1440, height: 920}
  },
  expect: { toHaveScreenshot: { animations: 'disabled', maxDiffPixelRatio: 0.003 } },
  webServer: {
    command: 'npm run preview -- --config tests/acceptance-fixtures.ts',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: false
  }
})
