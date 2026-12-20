"""Password hashes: no 72-byte limit, a per-site pepper, older hashes rewritten
on sign-in."""

import bcrypt
import pytest

from grunt.auth import passwords
from grunt.config import settings

LONG_UA = "Довга українська фраза-пароль, яка займає понад сімдесят два байти"


@pytest.fixture
def no_site_pepper(monkeypatch):
    """The test site's .env holds no pepper; the process setting decides."""
    monkeypatch.setattr(passwords, "_site_pepper", lambda site: None)
    monkeypatch.setattr(settings, "password_pepper", None)


@pytest.fixture
def peppered(no_site_pepper, monkeypatch):
    monkeypatch.setattr(settings, "password_pepper", "test-pepper")


@pytest.mark.asyncio
async def test_a_long_cyrillic_password_hashes_and_verifies(no_site_pepper):
    assert len(LONG_UA.encode()) > 72
    hashed = await passwords.hash_password(LONG_UA)
    assert hashed.startswith("sha256$")
    assert await passwords.verify_password(LONG_UA, hashed)
    # Not cut: a password that differs past byte 72 is another password.
    assert not await passwords.verify_password(LONG_UA + "!", hashed)


@pytest.mark.asyncio
async def test_a_peppered_hash_needs_the_pepper(peppered, monkeypatch):
    hashed = await passwords.hash_password("Str0ngPass")
    assert hashed.startswith("hmac-sha256$")
    assert await passwords.verify_password("Str0ngPass", hashed)
    assert not passwords.needs_rehash(hashed)

    monkeypatch.setattr(settings, "password_pepper", "another-pepper")
    assert not await passwords.verify_password("Str0ngPass", hashed)
    monkeypatch.setattr(settings, "password_pepper", None)
    assert not await passwords.verify_password("Str0ngPass", hashed)


@pytest.mark.asyncio
async def test_older_hashes_still_verify_and_need_a_rehash(peppered):
    legacy = bcrypt.hashpw(b"Str0ngPass", bcrypt.gensalt()).decode()
    assert await passwords.verify_password("Str0ngPass", legacy)
    assert passwords.needs_rehash(legacy)

    plain_digest = passwords._hash_password_sync("Str0ngPass", None)
    assert await passwords.verify_password("Str0ngPass", plain_digest)
    assert passwords.needs_rehash(plain_digest)  # the site has a pepper now


def test_the_site_env_pepper_wins(monkeypatch):
    from grunt.site.manager import site_manager

    passwords._site_pepper.cache_clear()
    monkeypatch.setattr(site_manager, "get_active_site", lambda: "s1.example")
    monkeypatch.setattr(
        site_manager, "read_site_env", lambda site: {"PASSWORD_PEPPER": f"pep-{site}"}
    )
    monkeypatch.setattr(settings, "password_pepper", "process-pepper")
    try:
        assert passwords._pepper() == b"pep-s1.example"
        assert passwords.has_pepper()
    finally:
        passwords._site_pepper.cache_clear()


@pytest.mark.asyncio
async def test_sign_in_rewrites_an_older_hash(ctx, peppered):
    from grunt.auth.users import authenticate, create_user

    email = "rehash@grunt.example.com"
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        user = await create_user(email, "Str0ngPass", "Re", "Hash", None)
        legacy = bcrypt.hashpw(b"Str0ngPass", bcrypt.gensalt()).decode()
        await ctx.db.set_value("User", user.id, "hashed_password", legacy)
        await ctx.db._session().commit()

        assert await authenticate(email, "Str0ngPass") is not None
        await ctx.db._session().commit()
        stored = await ctx.db.get_value("User", user.id, "hashed_password")
        assert stored.startswith("hmac-sha256$")
        assert await authenticate(email, "Str0ngPass") is not None  # and it still works
        assert await authenticate(email, "wrong") is None


@pytest.mark.asyncio
async def test_a_long_password_hashed_by_the_old_bcrypt_still_signs_in(peppered):
    """bcrypt before 5 kept the first 72 bytes; bcrypt 5 refuses more."""
    legacy = bcrypt.hashpw(LONG_UA.encode()[:72], bcrypt.gensalt()).decode()
    assert await passwords.verify_password(LONG_UA, legacy)
    assert passwords.needs_rehash(legacy)


def test_a_failed_env_read_is_not_cached_as_no_pepper(monkeypatch):
    from grunt.site.manager import site_manager

    passwords._site_pepper.cache_clear()
    monkeypatch.setattr(site_manager, "get_active_site", lambda: "s1.example")
    reads = iter([PermissionError("denied"), {"PASSWORD_PEPPER": "pep"}])

    def read(site):
        result = next(reads)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(site_manager, "read_site_env", read)
    try:
        with pytest.raises(PermissionError):
            passwords._pepper()
        assert passwords._pepper() == b"pep"  # read again, not a cached miss
    finally:
        passwords._site_pepper.cache_clear()


@pytest.mark.asyncio
async def test_a_rehash_does_not_undo_a_password_changed_meanwhile(ctx, peppered, monkeypatch):
    from grunt.auth import users

    email = "rehash-race@grunt.example.com"
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        user = await users.create_user(email, "Str0ngPass", "Re", "Hash", None)
        legacy = bcrypt.hashpw(b"Str0ngPass", bcrypt.gensalt()).decode()
        await ctx.db.set_value("User", user.id, "hashed_password", legacy)
        await ctx.db._session().commit()

        changed = await passwords.hash_password("N3wPassword")
        real_hash = users.hash_password

        async def hash_while_changed(plain):
            # The password is changed while sign-in is still hashing the old one.
            await ctx.db.set_value("User", user.id, "hashed_password", changed)
            return await real_hash(plain)

        monkeypatch.setattr(users, "hash_password", hash_while_changed)
        assert await users.authenticate(email, "Str0ngPass") is not None
        await ctx.db._session().commit()
        assert await ctx.db.get_value("User", user.id, "hashed_password") == changed
