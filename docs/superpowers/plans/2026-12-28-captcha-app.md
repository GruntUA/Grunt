# The `captcha` app - Implementation Plan (2 of 3)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** three working providers and their settings, built before the framework part is merged so that the contract can still change.

**Architecture:** an app `apps/captcha` with `CaptchaSettings`, a policy that reads it and three providers. Browser modules and the ALTCHA widget are plain files in `public/`.

**Tech Stack:** Python 3.15, `altcha` 2.6 (PyPI), ALTCHA widget 3.9.2 (npm, vendored), Turnstile and hCaptcha `siteverify`.

**Spec:** [2026-12-28-captcha-providers-design.md](../specs/2026-12-28-captcha-providers-design.md)

## Global Constraints

- Scaffold only with `grunt app create` / `grunt doctype scaffold`.
- No commits in the framework, no GitHub repository and no install on dev2 without the owner's approval; checks run on a throwaway bench.
- English source strings, Ukrainian in `locales/uk.po`.
- `required_grunt` names the development version with this contract.

## Task 1: What the providers need from the contract

Modify `grunt/captcha/base.py`.

- `CaptchaProvider.__init__(self, settings: Mapping[str, str] | None = None)`, kept as `self.settings`: the policy hands over the values named in `needs`. Without it a provider of another app has no way to get its keys.
- `CaptchaProvider.origins: ClassVar[tuple[str, ...]] = ()`: third-party origins its browser module loads from, for the CSP warning.
- Tests: settings reach the provider; no settings means an empty mapping.

## Task 2: App and settings

- `CaptchaSettings` (singleton, System Manager): `provider` (Select, options from the registry), `site_key`, `secret_key` (Password), `max_failures` (Int, 3, min 1), `places` (Table of `CaptchaPlaceRule`: `place`, `label`, `mode`).
- Policy: empty provider -> off; a place without a row -> its default mode; a provider that is gone or lacks a key -> raises (an outage, not "off"); `disable()` clears the provider.
- `validate`: required keys of the provider, a mode the place does not allow is refused, rows for new places are added, rows of removed places are dropped, CSP warning.
- The secret never leaves the server.

## Task 3: ALTCHA

- `GET captcha.altcha_api.challenge?place=` (guest, own rate limit): `create_challenge("PBKDF2/SHA-256", cost, counter=random, expires_at=+20 min, data={"place", "site"}, hmac_secret, hmac_key_secret)`.
- Keys: HMAC-SHA256 of the site's `SECRET_KEY` with two labels.
- `verify`: `verify_solution`, then place and site from the signed data, then "used once" by the challenge signature: Redis `SET NX EX`, else process memory.
- Tests: solved, tampered, expired, replayed, another place, another site, garbage.
- Browser module on `altcha/external` with its worker as a file (no `blob:` for CSP), language uk/en; `token()` returns the payload, starting the work if needed; expired -> a new challenge.
- Difficulty measured in a browser, about a second on an ordinary phone.

## Task 4: Turnstile and hCaptcha

- One `SiteverifyProvider` (form POST, 10 s timeout). Refused: `invalid-input-response`, `missing-input-response`, `timeout-or-duplicate`, `expired-input-response`, `already-seen-response`, or no codes. Everything else, network errors, 5xx and non-JSON: unavailable, logged without the secret.
- Tokens over 2048 (Turnstile) characters are refused without a call; hCaptcha documents no limit, so 8192 bounds the request.
- Turnstile sends `action` = the place and checks it in the answer when present. hCaptcha sends `sitekey`.
- Browser modules load the vendor script once with explicit rendering.

## Task 5: Whole check

- pytest, ruff, pyright of the app; browser checks of all three (official test keys) on sign-in and a server-rendered form.
- Review, then report with the contract changes made.
