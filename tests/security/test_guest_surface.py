"""Everything a visitor who is not signed in can call, by name.

A method is closed to guests unless it says ``allow_guest=True``, a route
unless its router lets them in. Opening one more is a decision: it fails here
until it is added to the list.
"""

from pathlib import Path

from starlette.routing import Route, WebSocketRoute

import grunt
from grunt.api.typegen import collect_methods
from grunt.main import app

GUEST_METHODS = {
    "grunt.api.v1.share.get_shared_document",
    "grunt.api.v1.site_config.get_public_config",
    "grunt.api.v1.translations.get_translations",
    "grunt.auth.password_policy.password_policy_api",
    "grunt.auth.user_api.change_expired_password_api",
    "grunt.auth.user_api.confirm_email_change_api",
    "grunt.auth.user_api.forgot_password_api",
    "grunt.auth.user_api.login_api",
    "grunt.auth.user_api.logout_api",
    "grunt.auth.user_api.mfa_enroll_begin",
    "grunt.auth.user_api.mfa_enroll_complete",
    "grunt.auth.user_api.mfa_login_api",
    "grunt.auth.user_api.refresh_api",
    "grunt.auth.user_api.register",
    "grunt.auth.user_api.register_full_name_api",
    "grunt.auth.user_api.reset_password_api",
    "grunt.backups.api.download",
    "grunt.captcha.api.get_widget",
    "grunt.email.unsubscribe.unsubscribe",
    "grunt.integrations.oauth.callback",
    "grunt.storage.cloud.oauth.callback",
    "grunt.storage.doctypes.File.file.get_content",
    "grunt.website.views.record_view",
}

# Under /api: the dispatcher checks the method itself, the sockets their token
# (grunt.api.v1.ws), a webhook its secret, a file its signature.
GUEST_ROUTES = {
    "/api/docs",
    "/api/redoc",
    "/api/v1/auth/methods",
    "/api/v1/auth/{name}/begin",
    "/api/v1/auth/{name}/complete",
    "/api/v1/files/{filename}",
    "/api/v1/health",
    "/api/v1/icons/{name}.svg",
    "/api/v1/method/{path:path}",
    "/api/v1/oauth/{provider}/authorize",
    "/api/v1/oauth/{provider}/callback",
    "/api/v1/ready",
    "/api/v1/webhooks/incoming/{slug}",
    "/api/v1/ws/public/{channel:path}",
    "/api/v1/ws/site",
    "/api/v1/ws/user",
    "/api/v1/ws/{doctype}",
    "/api/v1/ws/{doctype}/{doc_id:path}",
}


def _calls(dependant) -> set[str]:
    names = {getattr(dependant.call, "__name__", "")}
    return names.union(*(_calls(d) for d in dependant.dependencies))


def _guest_routes(routes, prefix: str = "", guarded: bool = False) -> set[str]:
    found: set[str] = set()
    for route in routes:
        if (router := getattr(route, "original_router", None)) is not None:
            context = route.include_context
            by_include = {d.dependency.__name__ for d in context.dependencies or ()}
            found |= _guest_routes(
                router.routes,
                prefix + (context.prefix or ""),
                guarded or bool(by_include & {"current_user", "grunt_context"}),
            )
        elif isinstance(route, Route | WebSocketRoute):
            path = prefix + route.path
            # A plain Starlette route has no dependencies: nothing guards it.
            dependant = getattr(route, "dependant", None)
            guarded_here = dependant is not None and "current_user" in _calls(dependant)
            if path.startswith("/api/") and not guarded and not guarded_here:
                found.add(path)
    return found


def test_guest_methods():
    methods = collect_methods(Path(grunt.__file__).parent, "grunt")
    assert len(methods) > 100  # the collector sees them at all
    assert {m.path for m in methods if m.fn._allow_guest} == GUEST_METHODS


def test_guest_routes():
    assert _guest_routes(app.routes) == GUEST_ROUTES


async def test_a_closed_method_answers_a_guest_with_401(client):
    base = "/api/v1/method"
    for verb, path in (
        ("POST", "grunt.backups.api.backup_now"),
        ("GET", "grunt.auth.user_api.whoami"),
    ):
        assert (await client.request(verb, f"{base}/{path}")).status_code == 401
    # Open, but only to a signed link.
    r = await client.get(f"{base}/grunt.backups.api.download?file=x&exp=1&sig=x")
    assert r.status_code == 403
