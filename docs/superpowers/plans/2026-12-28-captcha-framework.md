# CAPTCHA in the framework - Implementation Plan (1 of 3)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** the framework asks for a CAPTCHA at sign-in, registration, password recovery and emailed codes when an installed app supplies the policy and the provider.

**Architecture:** `grunt/captcha/` holds a registry of places, providers and one policy, filled from three hook keys, and `require_captcha`, called next to each protected action. Providers ship one browser module; Vue pages and server-rendered pages mount the same one. The framework itself has no provider.

**Tech Stack:** Python 3.15, FastAPI, Vue 3, pytest, vitest.

**Spec:** [2026-12-28-captcha-providers-design.md](../specs/2026-12-28-captcha-providers-design.md)

Next plans, written once this contract is merged: 2 - the `captcha` app (ALTCHA, Turnstile, hCaptcha, settings, CSP warning); 3 - `mlt_portal`, `cms`, grunt-agent-skills.

## Global Constraints

- Branch `feat/captcha` from `origin/develop` (it has #547), in the main working copy, once it is free of `feat/file-content-check`.
- **No commits without the owner's approval.** Each task ends with a checkpoint: tests and `ruff check` / `ruff format` pass, changes stay uncommitted. 
- Python: `../../.venv/bin/python -m pytest`; never bare `uv sync` / `uv run`.
- Failures counted for 15 minutes; threshold 3 by default.
- Header `X-Captcha-Token`; form field `captcha_token`.
- Errors: 403 `CAPTCHA_REQUIRED`, 403 `CAPTCHA_FAILED`, 503 `CAPTCHA_UNAVAILABLE`; `details` = `[{"place": <name>}]`.
- Without a policy, or on a site where the app that declared it is not installed, every place is off.
- User-facing strings through `_()` / `t()`, with Ukrainian translations. `components/ui/` is not edited.

## Review Focus

1. Several sites in one process, the app installed on one: the others ask for nothing (Task 1).
2. Registration signs the new user in at once with a token already spent: the page must ask again, not show an error or lose the input (Task 6).
3. `Ivan@X.ua ` and `ivan@x.ua` typed at sign-in: one failure counter (Task 2).
4. The provider's browser module fails to load (blocked, offline): the page says so and does not spin forever (Task 5).
5. The policy itself raises (broken settings): sign-in goes through and logs an error, other places refuse (Task 2).

## Files

| File | Responsibility |
|---|---|
| `grunt/captcha/base.py` | `Mode`, `Verdict`, `Place`, `Rule`, `CaptchaProvider`, `CaptchaPolicy` |
| `grunt/captcha/registry.py` | declarations from hooks, lazy import, current site's policy |
| `grunt/captcha/failures.py` | failed sign-ins per address and per IP |
| `grunt/captcha/service.py` | `require_captcha`, `captcha_widget` |
| `grunt/captcha/api.py` | guest method for the sign-in pages |
| `grunt/captcha/website.py` | `captcha_html` for Jinja |
| `grunt/cli/captcha.py` | `grunt captcha disable` |
| `public/captcha.js` (the directory served at `/assets/grunt`) | mounts widgets on server-rendered pages |
| `frontend/src/components/auth/CaptchaWidget.vue`, `frontend/src/core/captcha.ts` | the widget on Vue pages |

---

### Task 1: Contract and registry

**Files:** create `grunt/captcha/{__init__,base,registry}.py`; modify `grunt/apps/consumers.py`, `grunt/core_hooks.py`; test `tests/test_captcha_registry.py`.

**Produces:**

```python
class Mode(StrEnum):    NEVER = "never"; ALWAYS = "always"; AFTER_FAILURES = "after_failures"; AS_ASKED = "as_asked"
class Verdict(StrEnum): PASSED = "passed"; REFUSED = "refused"; UNAVAILABLE = "unavailable"

@dataclass(frozen=True, slots=True)
class Place:
    name: str; label: str; modes: tuple[Mode, ...]; default: Mode
    pass_when_unavailable: bool = False

@dataclass(frozen=True, slots=True)
class Rule:
    mode: Mode; provider: CaptchaProvider; max_failures: int = 3

class CaptchaProvider:
    name: ClassVar[str]; label: ClassVar[str]
    needs: ClassVar[tuple[str, ...]] = ()      # settings it cannot work without
    module: ClassVar[str]                      # URL of its browser module
    async def options(self, place: str) -> dict[str, Any]     # public; passed to mount()
    async def verify(self, token: str, ip: str | None, place: str) -> Verdict

class CaptchaPolicy:
    async def rule(self, place: Place) -> Rule | None          # None: off
    async def disable(self) -> None

# registry.py
def declare_place(place: Place, app: str) -> None
def declare_provider(path: str, app: str) -> None
def declare_policy(path: str, app: str) -> None
def places() -> list[Place]; def place(name: str) -> Place
def providers() -> dict[str, type[CaptchaProvider]]
def policy() -> CaptchaPolicy | None
```

Hook keys: `captcha_places: list[Place]`, `captcha_providers: list[str]`, `captcha_policy: str`. Lists and lookups leave out declarations of apps not in `site_apps()`; the framework's own (`grunt`) always count. `place()` of an unknown name raises `KeyError`: a programming error.

Places in `core_hooks.py`: `login` (never, always, after_failures; default after_failures; `pass_when_unavailable=True`), `registration`, `password_recovery`, `email_code` (each never, always; default always).

- [x] Write the tests, following `tests/test_auth_provider_registry.py`: `test_core_places` (the four names, modes and defaults above); `test_provider_is_imported_on_first_use`; `test_broken_provider_path_is_logged_and_skipped`; `test_app_not_on_this_site_is_left_out` (`site_apps` patched to `[]`: `policy() is None`, its place and provider absent; patched to include the app: present); `test_unknown_place_raises`.
- [x] Run `pytest tests/test_captcha_registry.py`: fails, no module `grunt.captcha`.
- [x] Implement; imports stay lazy as in `grunt/auth/providers/registry.py`.
- [x] Run again: passes. Checkpoint.

### Task 2: The check

**Files:** create `grunt/captcha/{failures,service}.py`; modify `grunt/middleware/rate_limit.py` (`FixedWindowCounter`); test `tests/test_captcha_service.py`.

**Consumes:** Task 1.

**Produces:**

```python
# FixedWindowCounter
async def peek(self, key: str) -> int      # count in the current window, not incremented
async def clear(self, key: str) -> None

# failures.py - FixedWindowCounter(900), keys "captcha-fail:id:<sha256>" and "captcha-fail:ip:<ip>"
async def count(identity: str | None, ip: str | None) -> None
async def reached(identity: str | None, ip: str | None, limit: int) -> bool   # either one >= limit
async def forget(identity: str | None) -> None

# service.py
TOKEN_HEADER = "X-Captcha-Token"; TOKEN_FIELD = "captcha_token"
async def require_captcha(place: str, request: Request | None, *, token: str | None = None,
                          identity: str | None = None, wanted: bool = True) -> None
async def captcha_widget(place: str, *, wanted: bool = True) -> dict[str, Any] | None
    # {"place", "provider", "module", "options", "required"}; required = mode is not after_failures
```

The site name is part of the failure keys; identity is stripped and casefolded. `token` defaults to the header. No request (a call from code, not HTTP) passes.

Order inside `require_captcha`: rule -> `None`/`NEVER` passes; `AS_ASKED` with `wanted=False` passes; `AFTER_FAILURES` below the limit passes; no token -> `CAPTCHA_REQUIRED`; `verify`. An exception from the policy or `verify` counts as `UNAVAILABLE` and is logged with `log.exception`. `UNAVAILABLE` with `pass_when_unavailable` passes and logs `captcha.unavailable_let_through` as an error.

- [x] Write the tests with a fake policy and provider: `test_no_policy_passes`; `test_modes` (parametrized over the order above); `test_token_from_header_and_argument`; `test_verdicts` (status, code, `details == [{"place": ...}]`); `test_unavailable_lets_sign_in_through_only`; `test_policy_error_is_an_outage` (sign-in passes, registration 503); `test_failures_by_address_and_by_ip`; `test_identity_is_normalized` (`" Ivan@X.ua "` and `ivan@x.ua`); `test_failures_expire` (after 900 s); `test_forget_keeps_the_ip_count`; `test_failures_are_per_site`; `test_widget_is_none_when_off`.
- [x] Run: fails. Implement. Run: passes, along with the existing rate limiter tests. Checkpoint.

### Task 3: Sign-in, registration, recovery, emailed code

**Files:** modify `grunt/auth/user_api.py`, `grunt/auth/providers/email_link.py`, `grunt/auth/login.py`; create `grunt/captcha/api.py`; modify `tests/security/test_guest_surface.py`; test `tests/test_captcha_auth.py`.

**Consumes:** Task 2. **Produces:** `grunt.captcha.api.get_widget(place: str) -> dict | None`, `@whitelist(method="GET", allow_guest=True)`; an unknown place is a 404.

- `login_api`: `require_captcha("login", request, identity=email)` first; `failures.count` on refused credentials, known address or not, and on a locked account; `failures.forget(email)` in `issue_login`.
- `register`, `register_full_name_api`: gain `request: Request | None = None`; check first, before the password policy and the existing-address answer.
- `forgot_password_api`: check first.
- `EmailLinkProvider.begin`: check before `_limit_requests`, so a bot cannot use up someone's codes.

- [x] Write the tests: `test_third_failure_asks_for_captcha` (three 401, then 403 `CAPTCHA_REQUIRED` even with the right password, then 200 with password and token); `test_unknown_address_behaves_the_same` (identical statuses and codes); `test_password_is_not_checked_without_captcha` (`authenticate` not called); `test_registration_needs_captcha` (both methods; no user created); `test_recovery_needs_captcha` (nothing queued); `test_email_code_needs_captcha_before_the_address_limit`; `test_second_factor_and_code_entry_are_not_covered`; `test_nothing_changes_without_the_app`; `test_get_widget` (dict, `None`, 404).
- [x] Run: fails. Implement; add `grunt.captcha.api.get_widget` to `GUEST_METHODS`; regenerate the method types with the project's typegen command.
- [x] Run these, `tests/security`, `tests/test_email_login.py`, `tests/test_login_policy.py`: pass. Checkpoint.

### Task 4: Server-rendered pages

**Files:** create `grunt/captcha/website.py`, `public/captcha.js`; modify `grunt/website/router.py` (Jinja global beside `spa_assets`); test `tests/test_captcha_website.py`, `frontend/src/core/__tests__/captchaPage.spec.ts`.

**Produces:** `captcha_html(widget: dict | None) -> Markup`: empty for `None`, else `<div data-captcha="<JSON>">` holding `<input type="hidden" name="captcha_token">`, a `<noscript>` message and `<script type="module" src="/assets/grunt/captcha.js">`.

**Browser module contract**, also for providers in plan 2:

```ts
export function mount(element: HTMLElement, options: Record<string, unknown> & { lang: string }):
  Promise<{ token(): Promise<string | null>; reset(): void; destroy(): void }>
```

`captcha.js` imports `module`, mounts it, and on submit holds the form, awaits `token()`, fills the field and submits with the button that was pressed. `null` leaves the form in place with a message. A failed import shows "CAPTCHA could not be loaded. Reload the page." in the widget's place.

- [x] Tests: `test_html_escapes_options` (an option with `"><script>` yields no tag), `test_no_widget_no_markup`; in vitest: fills the field and submits once; `null` does not submit; a failed import shows the message.
- [x] Run: fail. Implement. Run: pass. Checkpoint.

### Task 5: The Vue widget

**Files:** create `frontend/src/core/captcha.ts`, `frontend/src/components/auth/CaptchaWidget.vue`; modify `frontend/src/core/api/call.ts`, `frontend/src/core/api/auth.ts`, `frontend/src/core/api/auth-admin.ts`, `frontend/src/stores/auth.ts`; test `frontend/src/components/auth/__tests__/CaptchaWidget.spec.ts`.

**Consumes:** `get_widget`, the module contract.

**Produces:**

```ts
// call.ts: same typing as call(), plus headers
callWithHeaders(headers: Record<string, string>, name, args)
// captcha.ts
useCaptcha(place: string): {
  visible: Ref<boolean>; widget: Ref<CaptchaInfo | null>
  run<T>(action: (headers: Record<string, string>) => Promise<T>): Promise<T>
}
```

`run` adds the token when the widget is visible, and resets it after any failure. On `CAPTCHA_REQUIRED` it shows the widget and rethrows, so the page can say what to do. `authApi.register`, `authApi.begin`, `forgotPassword` and the store's `login` take an optional last `headers` argument. `CaptchaWidget.vue` imports the module by URL (`/* @vite-ignore */`), passes the page's language and calls `destroy()` on unmount.

- [x] Tests: hidden when `required` is false, shown after `CAPTCHA_REQUIRED`; the header is sent; reset after a 401; module load failure shows a message; `destroy` on unmount.
- [x] Run `npx vitest run`: fail. Implement. Run: pass, no unhandled rejections; `npm run typecheck`, `npm run lint` clean. Checkpoint.

### Task 6: Sign-in pages

**Files:** modify `frontend/src/pages/auth/Login.vue`, `ForgotPassword.vue`; test `frontend/src/pages/auth/__tests__/captcha.spec.ts`.

Places: `login`, `registration`, `email_code` on `Login.vue`, `password_recovery` on `ForgotPassword.vue`. The widget sits above the button it guards. Message on `CAPTCHA_REQUIRED`: "Confirm that you are not a robot and try again" / «Підтвердьте, що ви не робот, і спробуйте ще раз».

- [x] Tests: the widget appears after `CAPTCHA_REQUIRED` and email and password stay; switching to sign-up swaps the widget; sending a code again needs a new token; `test registration then sign-in asks again`: register succeeds, login answers `CAPTCHA_REQUIRED` -> the page is on sign-in, both fields filled, widget shown, `register` not called a second time.
- [x] Run: fail. Implement. Run: pass. Checkpoint.

### Task 7: Turnstile leaves the framework

**Files:** delete `grunt/utils/captcha.py`; create `grunt/cli/captcha.py`; modify `grunt/config.py`, SystemSettings JSON and controller, `grunt/monitoring/health.py`, `grunt/cli/main.py`, `docs/deployment/env-vars.md`, `FRAMEWORK_INVENTORY.md`; test `tests/test_captcha_operations.py`.

No compatibility code (owner, 28.12): old settings are not read and nothing warns about them.

`grunt captcha disable [--site]` calls `policy().disable()`; with no policy it says CAPTCHA is not installed and exits 0. The health report shows an error when the app is installed but its policy will not load.

- [x] Tests: `test_health_reports_an_app_that_will_not_load`, `test_disable_command`, `test_disable_command_without_the_app`.
- [x] Run: fail. Implement; the removal is a BREAKING changelog entry. Run: pass. Checkpoint.

### Task 8: Whole check

- [x] Translations extracted and filled in Ukrainian with the project's i18n command.
- [x] Full pytest and vitest, ruff, pyright, `npm run typecheck`, `npm run lint`.
- [x] In a browser with a throwaway provider app: sign-in after three failures, registration, recovery, emailed code; keyboard only; module blocked.
- [x] Report to the owner; commit, push and PR to `develop` after their yes. `cms` and `mlt_portal` import the deleted module (lazily), so on dev2, which runs this working copy, the pages `/form/*` and `/zvernennia` fail from Task 7 until plan 3. No release of the framework before plans 2 and 3 are done.
