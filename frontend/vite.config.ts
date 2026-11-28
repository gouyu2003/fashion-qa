import { defineConfig } from 'vitest/config'
import { loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'MAQA_DEV_')
  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      port: Number(env.MAQA_DEV_WEB_PORT ?? 5273),
      strictPort: true,
      proxy: {
        '/api': {
          target: `http://127.0.0.1:${env.MAQA_DEV_API_PORT ?? 8100}`,
          changeOrigin: true,
        },
      },
    },
    test: {
      environment: 'jsdom',
      // The forks pool copies transformed modules to disk, where renames can fail in Windows sandboxes.
      pool: 'threads',
      // Keep jsdom suites from competing for CPU on shared runners.
      maxWorkers: 2,
      testTimeout: 15_000,
      setupFiles: './src/test/setup.ts',
    },
  }
})
