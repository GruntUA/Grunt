"""Password hashing (bcrypt), off the event loop.

A leaf: the ``User`` controller (hashing on save) and :mod:`grunt.auth.users`
(authentication) both use it without importing each other.

bcrypt reads at most 72 bytes - and bcrypt 5 refuses a longer password instead
of cutting it, which a 37-letter Cyrillic passphrase already is. So the
password is first reduced to a fixed 44 bytes: an HMAC-SHA256 with the site's
pepper when it has one - a leaked database without that key then gives nothing
to guess passwords against - else a plain SHA-256.

The pepper is ``PASSWORD_PEPPER`` in the site's own ``sites/<site>/.env``
(``grunt site create`` writes one), read through ``site_manager`` for the
request's site - so the server, the worker and the CLI agree whatever
``.env`` the process was started with (#473); ``settings.password_pepper``
(the process environment, a one-site container) is the fallback. It is read
once per site per process: a pepper added later takes a restart. A site that
already used the fallback must keep that same value when it moves into its
own ``.env``: another value no longer verifies the stored hashes.

The scheme is the stored hash's prefix:

* ``hmac-sha256$<bcrypt>`` - peppered;
* ``sha256$<bcrypt>`` - no pepper on the site;
* ``$2b$…`` - the hashes written before, bcrypt of the raw password (cut to
  72 bytes, as bcrypt did then).

Every scheme still verifies; :func:`needs_rehash` tells sign-in when a stored
hash is not the site's current scheme, so it is rewritten with the password
the user just typed. Losing the pepper locks every peppered password out (they
can only be reset) - keep it with the site's backups, like ``SECRET_KEY``.
"""

import base64
import functools
import hashlib
import hmac

import anyio.to_thread
import bcrypt

from grunt.config import settings
lazy from grunt.site.manager import site_manager

_PEPPERED = "hmac-sha256$"
_DIGESTED = "sha256$"


@functools.cache
def _site_pepper(site: str) -> str | None:
    # read_site_env raises on an unreadable file, so a failed read is not
    # cached as "no pepper" - that would lock peppered passwords out until
    # a restart and hash new ones without it.
    return site_manager.read_site_env(site).get("PASSWORD_PEPPER") or None


def _pepper() -> bytes | None:
    try:
        site = site_manager.get_active_site()
    except ValueError:
        site = None
    pepper = (_site_pepper(site) if site else None) or settings.password_pepper
    return pepper.encode() if pepper else None


def _digest(plain: str, pepper: bytes | None) -> bytes:
    data = plain.encode()
    raw = hmac.new(pepper, data, hashlib.sha256) if pepper else hashlib.sha256(data)
    return base64.b64encode(raw.digest())


def _hash_password_sync(plain: str, pepper: bytes | None) -> str:
    prefix = _PEPPERED if pepper else _DIGESTED
    return prefix + bcrypt.hashpw(_digest(plain, pepper), bcrypt.gensalt()).decode()


def _verify_password_sync(plain: str, hashed: str, pepper: bytes | None) -> bool:
    try:
        if hashed.startswith(_PEPPERED):
            if pepper is None:
                return False  # the site lost its pepper - only a reset helps
            secret, stored = _digest(plain, pepper), hashed.removeprefix(_PEPPERED)
        elif hashed.startswith(_DIGESTED):
            secret, stored = _digest(plain, None), hashed.removeprefix(_DIGESTED)
        else:
            # bcrypt before 5 cut the password to 72 bytes when it hashed it -
            # cut it the same way, or a long password could never sign in
            # (bcrypt 5 refuses it) to have the hash rewritten.
            secret, stored = plain.encode()[:72], hashed
        return bcrypt.checkpw(secret, stored.encode())
    except AttributeError, ValueError:
        return False


def has_pepper() -> bool:
    """Whether the active site keys its password hashes with a pepper."""
    return _pepper() is not None


def needs_rehash(hashed: str | None) -> bool:
    """Whether a stored hash is not in the site's current scheme (an older
    one, or written before the site got its pepper)."""
    if not hashed:
        return False
    return not hashed.startswith(_PEPPERED if _pepper() else _DIGESTED)


# The pepper is looked up here, on the event loop: the request's site is a
# context variable the worker thread need not see.


async def hash_password(plain: str) -> str:
    """Hash a password off the event loop.

    bcrypt is deliberately slow (~100ms+); running it inline would block every
    other request served by the same worker for that whole time.
    """
    return await anyio.to_thread.run_sync(_hash_password_sync, plain, _pepper())


async def verify_password(plain: str, hashed: str | None) -> bool:
    """Verify a password off the event loop (see :func:`hash_password`)."""
    if not hashed:
        return False
    return await anyio.to_thread.run_sync(_verify_password_sync, plain, hashed, _pepper())
