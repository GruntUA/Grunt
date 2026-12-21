"""Shared test fixtures — single test engine and session override."""

import logging

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from grunt.config import settings
from grunt.db.dialects import dialect_for
from grunt.db.session import get_engine as _get_engine_dep
from grunt.db.session import get_session
from grunt.document.serde import to_json
from grunt.main import app
from grunt.metadata.compiler import compile_doctype_to_table
from grunt.metadata.registry import doctype_registry
from grunt.site.manager import current_site
from grunt.testkit import (
    TestSchema,
    bind_test_site,
    hold_task_queue,
    isolate_from_redis,
    worker_database_url,
)

# Disable rate limiting for tests
settings.rate_limit_enabled = False

# Fixed DocType-registry key for the whole test process. Set explicitly via
# the same ContextVar production code uses (see grunt.metadata.registry),
# rather than relying on SiteManager.get_active_site()'s file-based fallback
# — several tests monkeypatch site_manager.bench_dir/sites_dir mid-test to
# simulate a different site, which would otherwise change which registry
# instance resolves and silently "lose" whatever setup_db just loaded.
_TEST_SITE = "__pytest__"

# ── Single shared test engine ─────────────────────────────────────────────
# Override via env to test against PostgreSQL or MySQL:
#   TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost/grunt_test pytest
#   TEST_DATABASE_URL=mysql+aiomysql://user:pass@localhost/grunt_test pytest

TEST_DB_URL = worker_database_url()  # an xdist worker gets its own server database

test_engine = create_async_engine(
    TEST_DB_URL,
    echo=False,
    json_serializer=to_json,
    connect_args=dialect_for(TEST_DB_URL).connect_args(TEST_DB_URL),  # e.g. a UTC session
)
dialect_for(test_engine).attach_functions(test_engine)  # same Unicode lower() as sites
TestSessionLocal = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
bind_test_site(test_engine, TestSessionLocal)
test_schema = TestSchema(test_engine)
hold_task_queue()
isolate_from_redis()


@pytest.fixture(autouse=True)
def _restore_grunt_context():
    """Every test starts in the context the previous one found.

    A *sync* test that sets the session/user/engine (``set_session(mock)``)
    does it outside any task - in the context every later test on the worker
    inherits. Its mock session then turns up in some unrelated test's
    permission check (a share lookup on an ``AsyncMock`` -
    ``UnknownDatabaseError``), depending only on which tests share the worker.
    """
    from grunt.local import (
        _bootstrap_ctx,
        _engine_ctx,
        _messages_ctx,
        _session_ctx,
        _site_ctx,
        _user_ctx,
    )

    saved = [
        (var, var.get())
        for var in (_session_ctx, _engine_ctx, _user_ctx, _site_ctx, _messages_ctx, _bootstrap_ctx)
    ]
    yield
    for var, value in saved:
        var.set(value)  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _default_csp():
    """The CSP middleware serves only its default policy.

    The real one reads System Settings in a session of its own, from the pool
    of the test engine. A sync ``TestClient`` runs the app in an event loop of
    its own, where a pooled asyncpg connection breaks and stays in its
    transaction - holding the lock the next test's TRUNCATE waits for, so
    Postgres runs hang. Tests of the policy call the original.

    Not through ``monkeypatch``: requested by every test, it would be set up
    before the test's own fixtures and undone after their teardown - when a
    test's patch of the per-site ``doctype_registry`` proxy is undone by
    ``delattr`` on whichever site is current by then.
    """
    from grunt.middleware import security

    async def default_policy() -> tuple[dict[str, str], bool]:
        return {}, False

    original = security.site_policy
    security.site_policy = default_policy
    yield
    security.site_policy = original


async def override_get_session():
    async with TestSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


app.dependency_overrides[get_session] = override_get_session


async def override_get_engine():
    return test_engine


app.dependency_overrides[_get_engine_dep] = override_get_engine


@pytest.fixture(autouse=True)
async def setup_db():
    """Create tables before each test, drop after. Clear registry."""
    site_token = current_site.set(_TEST_SITE)
    try:
        doctype_registry.reset()

        # Tables were just dropped/recreated directly (not through
        # DocumentAPI), so grunt.doc_cache doesn't know to invalidate —
        # without this, a later test reusing the same test email (several
        # files use "admin@grunt.example.com") could read another test's
        # cached roles/is_active for a document that no longer exists.
        import grunt

        await grunt.doc_cache.invalidate_all()

        from grunt.workflow.registry import clear_cache as _clear_workflow_cache

        _clear_workflow_cache()

        # Roles are cached per site in the process (grunt.permissions.role_props).
        from grunt.permissions.role_props import _ROLES

        _ROLES.clear()

        # Compile and create core doctype tables from JSON files, and register in doctype_registry
        import json

        from grunt.metadata.doctype import DocType as _DocType
        from grunt.startup.doctypes import _find_doctype_dirs

        _dt_files = sorted(f for d in _find_doctype_dirs() for f in d.glob("**/*.json"))
        for _dt_file in _dt_files:
            try:
                _dt_data = json.loads(_dt_file.read_text())
                _dt_obj = _DocType.model_validate(_dt_data)
                compile_doctype_to_table(_dt_obj)
                doctype_registry._doctypes[_dt_obj.name] = _dt_obj
            except Exception as exc:
                # Log and continue so a single bad doctype file does not break all tests.
                logging.getLogger(__name__).warning(
                    "Failed to load or compile doctype from %s: %s", _dt_file, exc
                )
        # The schema is made once; tables keep their compiled Table objects
        # (compile_doctype_to_table returns them from its cache) and are just
        # emptied - see grunt.testkit.TestSchema.
        await test_schema.prepare()

        # Seed a permissive SystemSettings row so the production password /
        # registration policy (grunt/auth/password_policy.py, register gate) does
        # not block unrelated tests. Tests that exercise the policy set strict
        # values themselves.
        from datetime import UTC, datetime

        from grunt.db.cached import clear_cached

        try:
            _ss = compile_doctype_to_table(doctype_registry._doctypes["SystemSettings"])
            _now = datetime.now(UTC)
            async with test_engine.begin() as conn:
                await conn.execute(
                    _ss.insert().values(
                        name="SystemSettings",
                        owner="system",
                        created_at=_now,
                        modified_at=_now,
                        modified_by="system",
                        allow_user_registration=True,
                        password_min_length=1,
                        password_require_uppercase=False,
                        password_require_lowercase=False,
                        password_require_numbers=False,
                        password_require_symbols=False,
                        enable_web_push=False,
                    )
                )
        except Exception as exc:  # pragma: no cover - defensive
            logging.getLogger(__name__).warning("SystemSettings test seed failed: %s", exc)
        clear_cached()  # written past the document API

        # Every site has System Manager holding every permission (migration 0025,
        # ensure_system_manager) - tests acting as an administrator rely on it.
        _now = datetime.now(UTC)
        try:
            _role = compile_doctype_to_table(doctype_registry._doctypes["Role"])
            async with test_engine.begin() as conn:
                await conn.execute(
                    _role.insert().values(
                        name="System Manager",
                        role_name="System Manager",
                        permissions=["*"],
                        owner="system",
                        created_at=_now,
                        modified_at=_now,
                        modified_by="system",
                    )
                )
        except Exception as exc:  # pragma: no cover - defensive
            logging.getLogger(__name__).warning("Role test seed failed: %s", exc)

        yield

        await test_schema.finish()  # drops it only if this test changed it
    finally:
        current_site.reset(site_token)


@pytest.fixture
async def db_session(setup_db):
    """Provide a database session backed by test_engine.

    Use this fixture instead of importing TestSessionLocal directly,
    to avoid the double-import issue (conftest loaded by pytest vs tests.conftest).
    """
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
def engine(setup_db):
    """Provide the test engine instance."""
    return test_engine


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def ctx(db_session: AsyncSession, engine: AsyncEngine):
    """Provide an active grunt context with SYSTEM_USER for tests."""
    import grunt
    from grunt.auth.doctypes.User.user import SYSTEM_USER

    async with grunt.context(db_session, engine, SYSTEM_USER):
        yield grunt


@pytest.fixture
async def standard_notifications(ctx, db_session: AsyncSession, engine: AsyncEngine):
    """The core's standard ``Notification`` rules (what code events send) -
    the test database starts without records; request this where a test
    expects a task, a mention, a reminder… to notify someone."""
    from grunt.standard_records import apply_records

    await apply_records("grunt", db_session, engine, doctype="Notification")
    await db_session.commit()


@pytest.fixture
async def auth_headers(client: AsyncClient) -> dict[str, str]:
    """Register a System Manager user and return auth headers."""
    r_reg = await client.post(
        "/api/v1/method/grunt.auth.user_api.register_full_name_api",
        json={"email": "admin@grunt.example.com", "password": "secret", "full_name": "Admin User"},
    )
    assert r_reg.status_code in (201, 200, 409)  # 409 if user somehow persisted

    resp = await client.post(
        "/api/v1/method/grunt.auth.user_api.login_api",
        json={"email": "admin@grunt.example.com", "password": "secret"},
    )
    assert resp.status_code == 200, f"Auth failed: {resp.text}"
    token = resp.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}
