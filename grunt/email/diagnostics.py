"""Check an email account step by step - where a connection fails, and what
the server said.

:func:`check_account` signs in to the account's SMTP server and, when
incoming mail is on, its IMAP server and folders - nothing is sent or read.
Each step (address lookup, connection, encryption, sign-in, folder) is
reported with the server's reply; the first failure of a server ends its
checks. Secrets are masked in everything reported.
"""

import asyncio
import re
import ssl
from dataclasses import asdict, dataclass
from typing import Any, Literal

import aioimaplib
import aiosmtplib

from grunt.email.inbound import _folders, _quote_mailbox
from grunt.email.service import (
    oauth_token,
    oauth_user,
    smtp_connect_kwargs,
    smtp_sign_in,
    uses_oauth,
)
from grunt.i18n import _

TIMEOUT = 10  # seconds per step
MASK = "***"

Service = Literal["smtp", "imap"]


@dataclass(slots=True)
class Step:
    service: Service
    step: str  # dns | connect | tls | auth | folder
    ok: bool
    detail: str


class _Report:
    def __init__(self, secrets: list[str]) -> None:
        self.steps: list[Step] = []
        self.secrets = [s for s in secrets if s]

    def add(self, service: Service, step: str, ok: bool, detail: Any) -> bool:
        text = _text(detail)
        for secret in self.secrets:
            if len(secret) >= 3:
                text = text.replace(secret, MASK)
            else:  # a whole word only: not every "a" of the reply
                text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", MASK, text)
        self.steps.append(Step(service, step, ok, text))
        return ok


def _text(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode(errors="replace")
    if isinstance(value, (list, tuple)):
        return " ".join(_text(v) for v in value if v)
    return str(value or "").strip()


def _error(e: BaseException) -> str:
    if isinstance(e, TimeoutError):
        return _("No answer in %(n)s s") % {"n": TIMEOUT}
    return f"{type(e).__name__}: {e}"


def _tls_detail(transport: Any) -> tuple[bool, str]:
    sslobj = transport.get_extra_info("ssl_object") if transport is not None else None
    if not isinstance(sslobj, ssl.SSLObject):
        return False, _("Not encrypted")
    return True, f"{sslobj.version()} {(sslobj.cipher() or ('',))[0]}".strip()


async def _resolve(report: _Report, service: Service, host: str, port: int) -> bool:
    try:
        async with asyncio.timeout(TIMEOUT):
            infos = await asyncio.get_running_loop().getaddrinfo(host, port)
    except Exception as e:  # noqa: BLE001 - reported
        return report.add(service, "dns", False, _error(e))
    addresses = sorted({str(info[4][0]) for info in infos})
    return report.add(service, "dns", True, ", ".join(addresses))


async def _check_smtp(report: _Report, account: dict[str, Any]) -> None:
    host = str(account.get("smtp_server") or "").strip()
    port = int(account.get("smtp_port") or 587)
    if not host:
        report.add("smtp", "connect", False, _("No SMTP server"))
        return
    if not await _resolve(report, "smtp", host, port):
        return
    smtp = aiosmtplib.SMTP(
        timeout=TIMEOUT, **smtp_connect_kwargs(host, port, bool(account.get("use_tls")))
    )
    try:
        try:
            reply = await smtp.connect()
        except Exception as e:  # noqa: BLE001 - reported
            report.add("smtp", "connect", False, _error(e))
            return
        report.add("smtp", "connect", True, f"{reply.code} {reply.message}")
        encrypted, detail = _tls_detail(getattr(smtp, "transport", None))
        report.add("smtp", "tls", encrypted, detail)
        password = account.get("smtp_password")
        user = account.get("smtp_user") or account.get("email_address")
        if not (uses_oauth(account) or (user and password)):
            report.add("smtp", "auth", False, _("No user name or password"))
            return
        try:
            if uses_oauth(account):
                await smtp_sign_in(smtp, account)
                report.add("smtp", "auth", True, _("Signed in with OAuth"))
            else:
                reply = await smtp.login(str(user), str(password))
                report.add("smtp", "auth", True, f"{reply.code} {reply.message}")
        except Exception as e:  # noqa: BLE001 - reported
            report.add("smtp", "auth", False, _error(e))
    finally:
        if smtp.is_connected:
            try:
                await smtp.quit()
            except Exception:  # noqa: BLE001 - closing anyway
                smtp.close()


async def _check_imap(report: _Report, account: dict[str, Any]) -> None:
    host = str(account.get("imap_server") or "").strip()
    port = int(account.get("imap_port") or 993)
    if not host:
        report.add("imap", "connect", False, _("No IMAP server"))
        return
    if not await _resolve(report, "imap", host, port):
        return
    use_ssl = bool(account.get("use_ssl", True))
    imap = (
        aioimaplib.IMAP4_SSL(host, port, timeout=TIMEOUT)
        if use_ssl
        else aioimaplib.IMAP4(host, port, timeout=TIMEOUT)
    )
    try:
        try:
            async with asyncio.timeout(TIMEOUT):
                await imap.wait_hello_from_server()
        except Exception as e:  # noqa: BLE001 - reported
            report.add("imap", "connect", False, _error(e))
            return
        report.add("imap", "connect", True, f"{host}:{port}")
        protocol = getattr(imap, "protocol", None)
        encrypted, detail = _tls_detail(getattr(protocol, "transport", None))
        report.add("imap", "tls", encrypted, detail)
        try:
            async with asyncio.timeout(TIMEOUT):
                if uses_oauth(account):
                    token = await oauth_token(account)
                    reply = await imap.xoauth2(oauth_user(account), token)  # pyright: ignore[reportArgumentType]
                else:
                    user = str(account.get("email_address") or "")
                    reply = await imap.login(user, str(account.get("smtp_password") or ""))
        except Exception as e:  # noqa: BLE001 - reported
            report.add("imap", "auth", False, _error(e))
            return
        if not report.add("imap", "auth", reply.result == "OK", reply.lines):
            return
        for folder in _folders(account):
            try:
                async with asyncio.timeout(TIMEOUT):
                    reply = await imap.select(_quote_mailbox(folder))
            except Exception as e:  # noqa: BLE001 - reported
                report.add("imap", "folder", False, f"{folder}: {_error(e)}")
                continue
            report.add("imap", "folder", reply.result == "OK", [f"{folder}:", *reply.lines])
    finally:
        try:
            async with asyncio.timeout(TIMEOUT):
                await imap.logout()
        except Exception:  # noqa: BLE001, S110 - closing anyway
            pass
        # LOGOUT is refused before the greeting and lost on a timeout: the
        # socket would stay open until the server drops it.
        transport = getattr(getattr(imap, "protocol", None), "transport", None)
        if transport is not None:
            transport.close()


async def check_account(account: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps of signing in to *account*'s servers (an ``EmailAccount``
    dict with the real password): SMTP when outgoing mail is on - or nothing
    else is - and IMAP when incoming mail is on."""
    report = _Report([str(account.get("smtp_password") or "")])
    incoming = bool(account.get("enable_incoming"))
    if account.get("enable_outgoing") or not incoming:
        await _check_smtp(report, account)
    if incoming:
        await _check_imap(report, account)
    return [asdict(step) for step in report.steps]
