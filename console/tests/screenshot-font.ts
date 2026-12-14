import type { Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

// Use the same bundled font for both the interface and form controls in pixel tests.
export async function screenshotFont(page: Page) {
  const dir = resolve('node_modules/@fontsource-variable/noto-sans-sc')
  await page.route('**/files/*.woff2', route => route.fulfill({
    path: join(dir, new URL(route.request().url()).pathname.slice(1)), contentType:'font/woff2'
  }))
  await page.addStyleTag({content: readFileSync(join(dir,'index.css'),'utf8') +
    '* {font-family:"Noto Sans SC Variable" !important}'})
  await page.evaluate(async () => { await document.fonts.ready })
}
