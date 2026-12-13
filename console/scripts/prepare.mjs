import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import postcss from 'postcss'

// Keep the archive directly openable via file://. Build inputs only flow out of it.
const source = fileURLToPath(new URL('../../docs/design/console/ui/', import.meta.url))
const output = fileURLToPath(new URL('../.generated/', import.meta.url))
await mkdir(output, { recursive: true })
const css = await readFile(join(source, 'tokens.css'), 'utf8')
const light = {}, dark = {}
postcss.parse(css).walkRules(rule => {
  const target = rule.selector === ':root' ? light : rule.selector === ':root[data-theme="dark"]' ? dark : null
  if (target) rule.walkDecls(/^--od-/, decl => { target[decl.prop.slice(5)] = decl.value })
})
if (!light.action || !dark.action) throw Error('Missing light or dark tokens')
const icons = await readFile(join(source, 'icons.js'), 'utf8')
const paths = icons.match(/const odPaths\s*=\s*(\{[\s\S]*?\n\})/)
if (!paths) throw Error('Missing OmniDuplex icon paths')
await writeFile(join(output,'tokens.css'), css)
await writeFile(join(output,'design.ts'),
  'export const palette = ' + JSON.stringify({light, dark:{...light,...dark}}) + ' as const\n' +
  'export const paths = ' + paths[1] + ' as const\n')

const wave = await readFile(new URL('../../.agents/skills/omniduplex-frontend-design/assets/wave.svg', import.meta.url), 'utf8')
await writeFile(join(output, 'wave.svg'), wave)
