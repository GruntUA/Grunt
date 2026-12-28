"""FastAPI dependencies for authentication."""

from collections.abc import AsyncGenerator
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.auth.current import user_context
from grunt.auth.doctypes.User.user import User
from grunt.auth.service import decode_access_token
from grunt.auth.users import get_auth_context_user
from grunt.db.session import get_engine, get_session
from grunt.i18n import _
from grunt.i18n.middleware import apply_user_language
from grunt.local import READ_ONLY_KEY, _messages_ctx, _user_ctx, bind, unbind
from grunt.log import log
lazy from grunt.auth.api_key_service import authenticate_api_key
lazy from grunt.auth.doctypes.UserSession.user_session import client_ip

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/method/grunt.auth.user_api.login_api")
_oauth2_scheme_optional = OAuth2PasswordBearer(
    tokenUrl="/api/v1/method/grunt.auth.user_api.login_api",
    auto_error=False,
)


def note_user(request: Request, user: User | None) -> None:
    """Leave the signed-in user's id for the access log (RequestLoggingMiddleware)."""
    request.state.user_id = user.name if user is not None else None


async def current_user(
    request: Request,
    token: str | None = Depends(_oauth2_scheme_optional),
    session: AsyncSession = Depends(get_session),
) -> User:
    """Decode JWT or validate an API key and return the authenticated user.

    Auth priority:
    1. ``X-Api-Key: grnt_<key>`` header - static API key (for integrations/CI)
    2. ``Authorization: Bearer <jwt>`` header - standard JWT
    3. ``?token=<jwt>`` query parameter - for direct-navigation downloads
       (e.g. the xlsx export link) where the browser can't attach a header.
       WebSocket routes do NOT use this: they authenticate independently via
       ``api/v1/ws.py::authenticate_ws``, which reads its own ``token`` query
       param directly rather than going through this dependency.

    The JWT identifies the user, while mutable authorization attributes (roles
    and active status) are loaded from the database for each request. This
    makes role removals and account deactivation effective before the access
    token expires.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_("Could not validate credentials"),
        headers={"WWW-Authenticate": "Bearer"},
    )

    # 1. API Key
    api_key_header = request.headers.get("X-Api-Key")
    if api_key_header:
        user = await authenticate_api_key(api_key_header, session, client_ip(request))
        if user is None:
            raise credentials_exception
        note_user(request, user)
        # A read-only key reads: any other method is refused before it runs.
        if user.data.get(READ_ONLY_KEY) and request.method not in ("GET", "HEAD", "OPTIONS"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_("This API key may only read"),
            )

        _user_ctx.set(user)
        apply_user_language(request, user.language)
        return user

    # 2. JWT Bearer / query param
    if not token:
        token = request.query_params.get("token")
    if not token:
        raise credentials_exception

    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception
    email: str | None = payload.get("sub")
    if email is None:
        raise credentials_exception

    uid: str | None = payload.get("uid")
    if not uid:
        raise credentials_exception

    async with user_context(session):
        user = await get_auth_context_user(uid)
    if user is None or user.email != email or not user.is_active:
        raise credentials_exception

    # The device session this token was minted for (logout / session list).
    if payload.get("sid"):
        user.data["_sid"] = payload["sid"]

    # Impersonation session: the token authenticates as ``user`` but names the
    # System Manager who opened it. Stash it so ``whoami`` / audit can surface it.
    if payload.get("imp"):
        user.data["_impersonator"] = {
            "id": payload.get("imp"),
            "email": payload.get("imp_email"),
            "full_name": payload.get("imp_name"),
        }

    _user_ctx.set(user)
    note_user(request, user)
    apply_user_language(request, user.language)
    return user


async def optional_user(
    request: Request,
    token: str | None = Depends(_oauth2_scheme_optional),
    session: AsyncSession = Depends(get_session),
) -> User | None:
    """Return the authenticated user if a valid token is present, else None."""
    if not token:
        return None
    payload = decode_access_token(token)
    if payload is None:
        return None
    email: str | None = payload.get("sub")
    uid: str | None = payload.get("uid")
    if not email or not uid:
        return None

    async with user_context(session):
        user = await get_auth_context_user(uid)
    if user is None or user.email != email or not user.is_active:
        return None
    note_user(request, user)
    return user


async def grunt_context(
    session: AsyncSession = Depends(get_session),
    engine: AsyncEngine = Depends(get_engine),
    user: User = Depends(current_user),
) -> AsyncGenerator[None, Any]:
    """FastAPI dependency that sets up the grunt SDK context for the duration of a request.

    Automatically calls ``grunt.set_context`` before the endpoint runs and
    ``grunt.reset_context`` when it finishes (even on error).

    Usage::

        @router.get("/")
        async def my_endpoint(_: None = Depends(grunt_context)) -> dict:
            items = await documents.get_list("MyDocType", filters={"status": "Active"})
            return {"data": items}
    """
    tokens = bind(session, engine, user)
    _messages_ctx.set([])
    try:
        yield
    finally:
        from grunt.api.context import clear_messages, get_messages

        messages = get_messages()
        if messages and user:
            from grunt.api.v1.ws import manager

            for msg in messages:
                try:
                    await manager.send_to_user(user.name, {"event": "msgprint", "data": msg})
                except Exception:
                    log.warning("auth.msgprint_send_error", user=user.email)
        clear_messages()
        unbind(tokens)


async def grunt_context_optional(
    session: AsyncSession = Depends(get_session),
    engine: AsyncEngine = Depends(get_engine),
    user: User | None = Depends(optional_user),
) -> AsyncGenerator[None, Any]:
    """FastAPI dependency: sets up grunt SDK context for the request, with an optional user."""
    tokens = bind(session, engine, user)
    try:
        yield
    finally:
        unbind(tokens)
