import { fileURLToPath, URL } from 'node:url'
// vitest/config re-exports Vite's defineConfig and additionally types the
// `test` field, so a single config file covers both build and unit tests.
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Backend dev target. Override with API_PROXY_TARGET when the backend runs
// elsewhere (mirrors staffos-portal/vite.config.ts).
const apiTarget = process.env.API_PROXY_TARGET || 'http://localhost:4510'

export default defineConfig({
  // Served from the origin root. The workbench is the sole frontend —
  // portal's Vue app has been removed and its responsibilities merged here.
  base: '/',
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 4519,
    host: '0.0.0.0',
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
        ws: true,
        // SSE: never buffer the chat stream.
        configure: (proxy) => {
          proxy.on('proxyRes', (proxyRes) => {
            proxyRes.headers['cache-control'] = 'no-cache'
          })
        },
      },
    },
  },
  test: {
    environment: 'happy-dom',
    globals: true,
    // 只在 npm run test:coverage 时生效。include 覆盖全部源码，没有测试的文件按 0% 计入，
    // CI 用 cobertura 报告计算本次改动行的覆盖率
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/**/*.test.{ts,tsx}', 'src/**/*.d.ts'],
      reporter: ['text-summary', 'cobertura'],
    },
  },
})
