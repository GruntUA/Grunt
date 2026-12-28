# Request hardening and a usable access log

## Why

An automated scan of a public site showed that a guest can make the server do
work it should refuse, and that the log cannot tell afterwards who did what.

## Goals

- A method path imports nothing but the framework and the loaded apps; a
  malformed or foreign path is a 404.
- An argument of the wrong type is a 422, not a 500 (and so no ErrorLog row).
- Every request, a 500 and a 429 included, leaves an access line with the
  client's address and the signed-in user's id.
- Sign-ins and failed sign-ins are logged with the address.
- A client cannot choose its own address with a header.
- Email codes: a limit per address; nothing is mailed to an unknown address
  while registration is closed, and the answer does not tell.
- A test lists everything a guest can call.

Not here: file content checks, form spam, alerts, fail2ban.

## Approaches

1. **Fix at the shared chokepoints (chosen)** - dispatcher, middleware,
   `client_ip`. Every method of every app gains from it.
2. Fix `login_api` and the other reported methods one by one: smaller, but the
   next method has the same hole.
3. Full pydantic validation of every call: strictest, but methods annotated
   loosely today (`dict` given as JSON text) would start failing.

## Decisions

- **Method roots**: `grunt` plus what the app loader loaded; tests add their own.
- **Argument types**: only parameters made of `str`/`int`/`float`/`bool` (and
  `None`) are checked. `null` and, for a non-string, `""` pass as before; a
  number for a `str` becomes text; a numeric string for an `int` a number.
- **Client address** behind a trusted proxy: walk `X-Forwarded-For` and then
  `X-Real-IP` from the right, past trusted proxies and Cloudflare edges. The
  first other address is the client. `CF-Connecting-IP` counts only when there
  is none. A proxy or tunnel on another host has to be listed in
  `trusted_proxies`. Guessing it from its private address would let anyone on
  that network choose their own address with a header.
- **Email codes**: 5 per address in 15 minutes, 5 `begin` calls a minute per IP.
