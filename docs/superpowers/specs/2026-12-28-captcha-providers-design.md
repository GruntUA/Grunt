# CAPTCHA: providers in an app, places in the framework

## Why

An automated scan of a public site filed fake submissions through its form and
ordered sign-in codes for other people's addresses. The framework knows one
CAPTCHA provider (Cloudflare Turnstile), its widget is written into the pages
of two apps, and the sign-in pages have none. An administrator should choose
the provider and where visitors meet it.

## Goals

- Several providers behind one contract: ALTCHA (self-hosted), Turnstile, hCaptcha.
- They live in an app, `captcha`, registered through `hooks.py`; another app can
  add a provider or a place.
- CAPTCHA at sign-in, registration, password recovery, emailed sign-in codes and
  public forms, each switched in the settings.

Not here: carrying over old Turnstile settings, actions of signed-in users, IP reputation, limits on submissions per
hour and marking suspicious submissions (separate work on the portal).

Failure even if it works technically: an administrator locked out by a provider
outage; a form that looks protected and is not.

## Approaches

1. **The framework knows the places, the app brings the providers (chosen)** -
   the check sits next to the action it protects. Cost: Turnstile moves out of
   the framework, so sites using it have to install the app.
2. Everything in the app, matching request paths: the sign-in page still needs a
   change in the framework, and renaming a method silently removes protection.
3. Turnstile stays, the app adds the rest: two settings pages, two code paths.

## The framework

`grunt/captcha/` replaces `grunt/utils/captcha.py`. Three hook keys:

| Key | Value |
|---|---|
| `captcha_places` | places: name, label, allowed modes, default mode, what to do in an outage |
| `captcha_providers` | provider classes, imported on first use (like `auth_providers`) |
| `captcha_policy` | the one class that says, for a place, which mode and provider apply |

Without a policy (app not installed) every place is off.

- `require_captcha(place, request, token=None, identity=None, wanted=True)`
  passes or raises. `wanted` is the form's own flag, for the "As the form asks" mode.
- `captcha_widget(place)` returns what a page needs to show the widget, or `None`.
- A guest `GET` method returns the same to the sign-in pages; it goes on the
  list in the guest surface test.

A **provider** has a name, a label, the settings it needs (the policy hands them
over), the origins its browser module loads from, the URL of that module and `verify(token, ip, place)`, which answers *passed*, *refused* or
*unavailable*. An outage is not a refusal.

### Places and modes

| Place | Modes | Default | Provider unavailable |
|---|---|---|---|
| Sign-in with a password | Never / Always / After failed attempts | After failed attempts | let through |
| Registration | Never / Always | Always | refuse |
| Password recovery | Never / Always | Always | refuse |
| Sign-in code by email | Never / Always | Always | refuse |
| CMS forms (from `cms`) | Never / Always / As the form asks | As the form asks | refuse |
| Appeals (from `mlt_portal`) | Never / Always | Always | refuse |

Defaults apply once a provider is chosen. Installing the app changes nothing.

Passkeys, external sign-in, the MFA step, entering an emailed code and API keys
are not covered: each has its own proof or lockout.

### Sign-in

- Failures are counted per address typed and per IP, for 15 minutes; reaching the
  threshold (3 by default) on either asks for a CAPTCHA. Unknown addresses count
  the same, so the answer does not tell which accounts exist.
- The check runs before the password is looked at.
- Letting through in an outage is logged as an error. Account lockout and rate
  limits stay in force.
- `grunt captcha disable --site <site>` switches CAPTCHA off from the server.

### Transport

- API calls carry the token in `X-Captcha-Token`: no method signature changes.
- Forms carry it in one hidden field, `captcha_token`, whatever the provider.
- Missing: 403 `CAPTCHA_REQUIRED`; refused: 403 `CAPTCHA_FAILED`; unavailable:
  503 `CAPTCHA_UNAVAILABLE`. `details` names the place. On `CAPTCHA_REQUIRED`
  the sign-in page shows the widget and keeps what was typed.
- A token serves one attempt. The page resets the widget after any failure.

### Browser

Each provider ships one JavaScript module, `mount(element, options)`, returning
`token()`, `reset()` and `destroy()`. Vue pages and server-rendered pages use
the same module; on the latter a small framework script mounts it and fills the
hidden field. No page names a provider. The widget follows the page's language
and works from the keyboard. Without JavaScript the form says why it cannot be
sent.

## The `captcha` app

Scaffolded with `grunt app create` and `grunt doctype scaffold`.

**CaptchaSettings** (single, System Manager only): provider; site key and secret
(only for providers that need them, and then required); failed attempts before
CAPTCHA; a table with a row per registered place and its mode. New places
appear by themselves; rows of removed apps are ignored. An empty provider means
off. On saving, a warning lists the origins missing from the site's Content
Security Policy, if it restricts scripts or frames.

**ALTCHA**
- Challenges and checks use the official `altcha` Python package (proof of work
  v2, PBKDF2/SHA-256). The widget file is kept in the app, not loaded from a CDN.
- The signing key is derived from the site's `SECRET_KEY`; nothing to configure.
- A challenge is signed for one site and one place, lives 20 minutes and is
  accepted once. The widget fetches a new one when it expires, so a long form
  is not lost.
- Used challenges are remembered in Redis (set if absent, with expiry), or in the
  process without Redis. Several workers without Redis could each accept a
  solution once: the same limit the rate limiter has.
- Difficulty aims at about a second on an ordinary phone, measured before release.
- The endpoint handing out challenges has its own rate limit.

**Turnstile, hCaptcha**: token checked at the provider's `siteverify`, 10 second
timeout. A network error, a 5xx or an error about our own keys is *unavailable*
and is logged; anything else unsuccessful is *refused*.

## Moving over

- A clean break, no compatibility code. `captcha_*` leave SystemSettings and
  `grunt.config`; a site with Turnstile enters its keys again in the app.
- `CAPTCHA_*` must be deleted from `.env` before the update: the server refuses
  unknown keys and will not start. The changelog says so (BREAKING).
- `appeals_captcha` leaves the portal settings; where it was off, the place is set
  to Never. `WebForm.captcha_enabled` stays.
- `cms` and `mlt_portal` need the new framework (`required_grunt`) and are
  updated together with it.

## Order

1. Framework: contract, hooks, places, sign-in pages, CLI. After #547, whose
   failed sign-in handling it uses.
2. The `captcha` app.
3. `mlt_portal`, then `cms`.
4. The developer guide in grunt-agent-skills.

## Tests

- Framework, with a fake provider: every mode at every place; the three answers;
  outage at sign-in and elsewhere; counting for known and unknown addresses; no
  app installed.
- App: ALTCHA solved, tampered, expired, replayed, from another place or site;
  Turnstile and hCaptcha against a mocked HTTP client; required keys.
- Frontend: the widget appears on `CAPTCHA_REQUIRED`, keeps the input, resets
  after a failure.
- By hand in a browser: all three providers on the sign-in page and the appeals form.

## Limits

Proof of work stops plain scripts and makes bulk spam dearer; it does not stop
a bot driving a real browser. Limits per hour remain necessary. Lagoo has its own
sign-in page, which will not show the widget until it is updated.

## Left to the builder

Names of modules and classes inside the packages, how the failure counter is
stored (next to the rate limiter's), the look of the widget within the existing
components.
