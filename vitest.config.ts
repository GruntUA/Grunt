import { defineConfig, type Plugin } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import path from 'path'

const rootDir = import.meta.dirname

// `grunt test <app>` sets GRUNT_TEST_APP: then this config runs that app's
// frontend specs instead of the framework's. App pieces (desk/, file_sources/,
// dashboard_widgets/, field_appearances/) are built by this package's Vite, so they are tested
// with its node_modules, aliases and setup too.
const testApp = process.env.GRUNT_TEST_APP
const appDir = testApp ? path.resolve(rootDir, '..', testApp) : null

/**
 * Bare imports in the apps' files (`vue-input-otp`, `@vue/test-utils`) resolve
 * as if imported from this package: apps have no node_modules of their own.
 * In the dev server Vite's dependency pre-bundling hides this; tests have none.
 * The framework's own specs need it too: core/fileSources.ts globs the apps'
 * file_sources/ on this bench.
 */
function appBareImports(): Plugin {
  const appsPrefix = path.resolve(rootDir, '..') + path.sep
  const ownPrefix = rootDir + path.sep
  const importer = path.join(rootDir, 'index.html')
  return {
    name: 'grunt-app-bare-imports',
    enforce: 'pre',
    resolveId(source, from, options) {
      if (!from?.startsWith(appsPrefix) || from.startsWith(ownPrefix)) return null
      if (!/^[\w@]/.test(source) || source.startsWith('@/')) return null
      return this.resolve(source, importer, { ...options, skipSelf: true })
    },
  }
}

const APP_SPEC_GLOBS = ['{desk,file_sources,dashboard_widgets,field_appearances}/**/*.spec.ts']

export default defineConfig({
  plugins: [vue(), appBareImports()],
  // The app's specs live outside this package's root.
  ...(appDir ? { server: { fs: { allow: [rootDir, appDir] } } } : {}),
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./frontend/src/__tests__/setup.ts'],
    ...(appDir ? { include: APP_SPEC_GLOBS.map((g) => path.join(appDir, g)) } : { include: ['./frontend/src/**/*.spec.ts'] }),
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
