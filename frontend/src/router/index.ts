import { createRouter, createWebHistory, type RouteLocationNormalized } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { loadSiteConfig } from '@/core/composables/useSiteConfig'
import { setPageTitle } from '@/core/composables/usePageTitle'
import { i18n } from '@/plugins/i18n'
import { useDocTypeStore } from '@/stores/doctype'
import { afterLoginTarget, isSpaPath, loginLocation, rememberLoginRedirect, websiteHome } from '@/core/loginRedirect'

const router = createRouter({
  history: createWebHistory('/'),
  routes: [
    // Auth
    {
      path: '/login',
      name: 'login',
      component: () => import('@/pages/auth/Login.vue'),
      meta: { public: true },
    },
    {
      // Same combined component as /login - it switches to the sign-up form
      // based on the path.
      path: '/signup',
      name: 'register',
      component: () => import('@/pages/auth/Login.vue'),
      meta: { public: true },
    },
    {
      path: '/forgot-password',
      name: 'forgot-password',
      component: () => import('@/pages/auth/ForgotPassword.vue'),
      meta: { public: true },
    },
    {
      path: '/reset-password',
      name: 'reset-password',
      component: () => import('@/pages/auth/ResetPassword.vue'),
      meta: { public: true },
    },
    {
      path: '/confirm-email',
      name: 'confirm-email',
      component: () => import('@/pages/auth/ConfirmEmail.vue'),
      meta: { public: true },
    },
    {
      path: '/mfa-verify',
      name: 'mfa-verify',
      component: () => import('@/pages/auth/MfaVerify.vue'),
      meta: { public: true },
    },


    // Desk (app launcher)
    {
      path: '/app',
      name: 'desk',
      component: () => import('@/pages/DeskPage.vue'),
    },
    {
      path: '/app/:workspaceName',
      component: () => import('@/pages/app/AppLayout.vue'),
      props: true,
      children: [
        {
          path: '',
          name: 'workspace-home',
          component: () => import('@/pages/app/AppHome.vue'),
          props: true,
        },
        {
          // `:id` == "new" is the create sentinel (matches the rest of the app -
          // scripting executor, useLinkCreate - which all treat "new" this way);
          // map it to a null id so DocTypeForm renders a blank form.
          path: ':doctype/:id(.*)',
          name: 'workspace-form',
          component: () => import('@/pages/app/AppFormView.vue'),
          props: (route) => ({
            workspaceName: route.params.workspaceName,
            doctype: route.params.doctype,
            id: route.params.id === 'new' ? null : route.params.id,
          }),
        },
        {
          path: ':doctype',
          name: 'workspace-list',
          component: () => import('@/pages/app/AppListView.vue'),
          props: true,
        },
        {
          path: 'report/:reportName',
          name: 'workspace-report',
          sensitive: true,
          component: () => import('@/pages/reports/ReportView.vue'),
          props: true,
        },
        {
          path: 'report-builder/:reportName?',
          name: 'report-builder',
          sensitive: true,
          component: () => import('@/pages/reports/QueryReportBuilder.vue'),
          props: true,
        },
        {
          path: 'page/:pageName',
          name: 'workspace-page',
          sensitive: true,
          component: () => import('@/pages/app/AppPage.vue'),
          props: true,
        },
        {
          path: 'search',
          name: 'workspace-search',
          component: () => import('@/pages/app/SearchResultsPage.vue'),
          props: true,
        },
        {
          // The file library is the File list now (folders in its tree panel).
          path: 'files',
          redirect: (to) => `/app/${String(to.params.workspaceName)}/File`,
        },
      ],
    },
    // Legacy bare workspace URLs (old bookmarks: /letter/IncomingLetter/…) ->
    // canonical /app/…. Static routes (/login, /403, …) rank above this.
    // New links are built with core/workspaceUrl (docUrl / workspaceUrl).
    {
      path: '/:workspaceName/:rest(.*)*',
      redirect: (to) => '/app' + to.fullPath,
    },
    // 403 forbidden
    {
      path: '/403',
      name: 'forbidden',
      component: () => import('@/pages/errors/Forbidden.vue'),
      meta: { public: true },
    },
    // 404 catch-all
    {
      path: '/:pathMatch(.*)*',
      name: 'not-found',
      component: () => import('@/pages/errors/NotFound.vue'),
      meta: { public: true },
    },
  ],
})

router.beforeEach(async (to) => {
  // Branding / locale / date-format config must be ready before the first paint.
  await loadSiteConfig()

  const auth = useAuthStore()
  // The session cookie (or this tab's impersonation) turned into an access
  // token and a profile - once per page load.
  await auth.restore()

  // Already-authenticated visitor hits the login page directly (e.g. via a
  // bookmark or /login link) - send them straight to the desk instead of
  // showing the form again.
  if ((to.name === 'login' || to.name === 'register') && auth.isLoggedIn) {
    rememberLoginRedirect(to.query.redirect)
    const site = websiteHome(router, auth.user?.home_page)
    if (site) {
      window.location.assign(site)
      return false
    }
    return afterLoginTarget(auth.user?.home_page)
  }

  if (to.meta.public) return true
  if (!auth.isLoggedIn) return loginLocation(to.fullPath)

  // Site-only users (Role.site_only) work on the website, not in the workspace.
  if (auth.user?.site_only) {
    const home = auth.user.home_page
    window.location.assign(home && !isSpaPath(router, home) ? home : '/')
    return false
  }

  // A singleton's only document lives at /app/<ws>/<DocType>; a long
  // /<DocType>/<id> URL (old bookmarks, links from the server) collapses to it.
  if (to.name === 'workspace-form' && to.params.id !== 'new') {
    const dt = await useDocTypeStore().get(String(to.params.doctype)).catch(() => null)
    if (dt?.is_singleton) {
      return { name: 'workspace-list', params: { workspaceName: to.params.workspaceName, doctype: to.params.doctype }, query: to.query, hash: to.hash, replace: true }
    }
  }
  return true
})

/**
 * Param-derived default tab title, applied on every navigation. Pages that load
 * richer data (a document title, a DocType/Page/Report label) refine this by
 * calling `setPageTitle()` after their data resolves.
 */
function routeTitle(to: RouteLocationNormalized): string {
  const t = i18n.global.t
  // Route params can be `string | string[]` (repeatable segments) - flatten.
  const s = (v: unknown): string => (Array.isArray(v) ? v.join('/') : String(v ?? ''))
  const p = to.params
  const q = to.query as Record<string, unknown>
  switch (to.name) {
    case 'login': return t('Sign in')
    case 'register': return t('Sign up')
    case 'forgot-password': return t('Reset password')
    case 'reset-password': return t('Reset password')
    case 'confirm-email': return t('Confirm email')
    case 'mfa-verify': return t('Two-factor authentication')
    case 'desk': return t('Home')
    case 'forbidden': return t('Access denied')
    case 'not-found': return t('Page not found')
    case 'workspace-search': {
      const term = String(q.q ?? '').trim()
      return term ? `${t('Search')}: ${term}` : t('Search')
    }
    case 'workspace-home': return s(p.workspaceName)
    case 'workspace-form':
      return !p.id || p.id === 'new' ? `${t('New')} ${s(p.doctype)}`.trim() : s(p.id)
    case 'workspace-list': return s(p.doctype)
    case 'workspace-page': return s(p.pageName)
    case 'workspace-report':
    case 'report-builder': return s(p.reportName)
    default: return ''
  }
}

router.afterEach((to) => {
  setPageTitle(routeTitle(to))
})

// A lazy route chunk failed to load (network blip, or a deploy replaced the hashed
// files). Do a full page load of the target once; the timestamp guard stops a reload loop.
const CHUNK_RELOAD_KEY = 'grunt:chunk-reload'
router.onError((error, to) => {
  if (!/dynamically imported module|Importing a module script failed|error loading dynamically/i.test(String(error?.message))) return
  try {
    const last = Number(sessionStorage.getItem(CHUNK_RELOAD_KEY) || 0)
    if (Date.now() - last < 10_000) return
    sessionStorage.setItem(CHUNK_RELOAD_KEY, String(Date.now()))
  } catch {
    return
  }
  window.location.assign(to.fullPath)
})

export default router
