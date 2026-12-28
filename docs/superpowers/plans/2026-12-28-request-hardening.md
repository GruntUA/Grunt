# Request hardening Implementation Plan

**Goal:** close the holes in [the design](../specs/2026-12-28-request-hardening-design.md).

- [x] Method roots: `grunt/api/method_roots.py` (`allow_method_roots`, `is_method_path`),
      used by `find_whitelisted_method`; registered by the app loader and `grunt.testkit`
- [x] Argument types: `grunt/api/arguments.py` (`check_arguments`), called by the dispatcher
- [x] Auth providers: `AuthFlowContext.text()` for string fields of `begin` / `complete`
- [x] Access log: outside the rate limiter, `ip` and `user`, a line for a 500
- [x] `auth.login` / `auth.login_failed` events
- [x] `client_ip`: the walk from the right
- [x] Email codes: per-address limit, no mail to strangers while registration is closed
- [x] Guest surface test: methods and routes
- [x] Core and app test suites, ruff, pyright
