import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import path from 'path'

const rootDir = import.meta.dirname

export default defineConfig({
  plugins: [vue()],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./frontend/src/__tests__/setup.ts'],
    include: ['./frontend/src/**/*.spec.ts'],
    // Node >=24 ships a built-in (file-backed) localStorage global that shadows
    // jsdom's implementation and resolves to `undefined` without --localstorage-file.
    // Disable it so the jsdom environment owns Web Storage.
    execArgv: ['--no-experimental-webstorage'],
    server: {
      deps: {
        // @unovis/vue 1.8 re-exports directories of @unovis/ts
        // (`export … from '@unovis/ts/components/annotations'`): Node's ESM loader
        // rejects that, Vite resolves it - as in the browser build.
        inline: [/@unovis\//],
      },
    },
  },
  resolve: {
    // As in vite.config.ts: app pieces (@apps/<app>/file_sources, desk/…) have
    // no node_modules of their own, so bare imports resolve to the framework's.
    dedupe: ['vue', 'vue-router', 'pinia', 'vue-i18n', 'reka-ui', '@lucide/vue'],
    alias: {
      '@': path.resolve(rootDir, './frontend/src'),
      '@apps': path.resolve(rootDir, '../'),
    },
  },
})
