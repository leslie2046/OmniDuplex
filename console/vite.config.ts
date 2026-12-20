import { fileURLToPath } from 'node:url'
import { defineConfig, searchForWorkspaceRoot } from 'vite'

const providerLogos = fileURLToPath(new URL('../docs/design/console/ui/provider-logos/', import.meta.url))

export default defineConfig(({ mode }) => ({
  server: {
    host: '127.0.0.1',
    strictPort: true,
    fs: { allow: [searchForWorkspaceRoot(process.cwd()), providerLogos] },
    proxy: {
      '/api': 'http://127.0.0.1:8145',
      '/auth': 'http://127.0.0.1:8145',
      '/v1/realtime': { target: 'http://127.0.0.1:8145', ws: true }
    }
  },
  build: {
    outDir: mode === 'acceptance' ? 'test-dist' : 'dist',
    rollupOptions: {
      input: mode === 'acceptance' ? ['index.html', 'samples.html'] : 'index.html',
      onwarn(warning, warn) {
        // This preview is client-only. Ant Design also ships React Server Component markers.
        if (warning.code === 'MODULE_LEVEL_DIRECTIVE' && warning.message.includes('use client')) return
        warn(warning)
      },
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/react-dom/')) return 'react-dom'
          if (/\/node_modules\/(rc-|@rc-component\/)/.test(id)) return 'rc'
        }
      }
    }
  }
}))
