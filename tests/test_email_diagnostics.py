"""Checking an email account step by step (#486): each step reported with the
server's reply, the first failure of a server ends its checks, secrets masked."""

from types import SimpleNamespace

import pytest

import grunt.email.diagnostics as diag

ACCOUNT = {
    "email_address": "me@example.com",
    "smtp_server": "smtp.example.com",
    "smtp_port": 587,
    "use_tls": True,
    "smtp_password": "s3cret-pass",
    "enable_outgoing": True,
    "enable_incoming": True,
    "imap_server": "imap.example.com",
    "imap_port": 993,
    "use_ssl": True,
    "imap_folders": "INBOX, Archive",
}


class FakeSMTP:
    fail_login = False

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.is_connected = False
        self.transport = None

    async def connect(self):
        self.is_connected = True
        return SimpleNamespace(code=220, message="smtp.example.com ESMTP ready")

    async def login(self, user, password):
        if self.fail_login:
            raise RuntimeError(f"535 bad credentials for {user} / {password}")
        return SimpleNamespace(code=235, message="2.7.0 Accepted")

    async def quit(self):
        self.is_connected = False


class FakeIMAP:
    def __init__(self, host, port, timeout=10):
        self.selected = []

    async def wait_hello_from_server(self):
        return None

    async def login(self, user, password):
        return SimpleNamespace(result="OK", lines=[b"LOGIN completed"])

    async def select(self, folder):
        self.selected.append(folder)
        if folder == "Archive":
            return SimpleNamespace(result="NO", lines=[b"Mailbox does not exist"])
        return SimpleNamespace(result="OK", lines=[b"12 EXISTS"])

    async def logout(self):
        return None


@pytest.fixture
def fakes(monkeypatch):
    async def resolve(host, port):
        return [(None, None, None, None, ("192.0.2.1", port))]

    class Loop:
        getaddrinfo = staticmethod(resolve)

    monkeypatch.setattr(diag.asyncio, "get_running_loop", lambda: Loop())
    monkeypatch.setattr(diag.aiosmtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(diag.aioimaplib, "IMAP4_SSL", FakeIMAP)
    FakeSMTP.fail_login = False


def _steps(steps, service):
    return [(s["step"], s["ok"]) for s in steps if s["service"] == service]


async def test_every_step_is_reported(fakes):
    steps = await diag.check_account(dict(ACCOUNT))

    assert _steps(steps, "smtp") == [
        ("dns", True),
        ("connect", True),
        ("tls", False),
        ("auth", True),
    ]
    assert _steps(steps, "imap") == [
        ("dns", True), ("connect", True), ("tls", False), ("auth", True),
        ("folder", True), ("folder", False),
    ]  # fmt: skip
    folders = [s["detail"] for s in steps if s["step"] == "folder"]
    assert folders == ["INBOX: 12 EXISTS", "Archive: Mailbox does not exist"]
    assert steps[1]["detail"] == "220 smtp.example.com ESMTP ready"


async def test_a_failed_sign_in_ends_and_masks_the_password(fakes):
    FakeSMTP.fail_login = True

    steps = await diag.check_account({**ACCOUNT, "enable_incoming": False})

    auth = steps[-1]
    assert (auth["step"], auth["ok"]) == ("auth", False)
    assert "s3cret-pass" not in auth["detail"]
    assert "***" in auth["detail"]


async def test_no_server_name(fakes):
    steps = await diag.check_account({"enable_outgoing": True})

    assert _steps(steps, "smtp") == [("connect", False)]


def test_a_short_password_is_masked_as_a_word():
    report = diag._Report(["ab"])
    report.add("imap", "auth", False, "NO login ab failed, bad abc")

    assert report.steps[0].detail == "NO login *** failed, bad abc"


async def test_the_imap_socket_is_closed(fakes, monkeypatch):
    closed = []

    class Hello(FakeIMAP):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.protocol = SimpleNamespace(
                transport=SimpleNamespace(close=lambda: closed.append(1))
            )

        async def wait_hello_from_server(self):
            raise TimeoutError

        async def logout(self):
            raise RuntimeError("LOGOUT not allowed in CONNECTED")

    monkeypatch.setattr(diag.aioimaplib, "IMAP4_SSL", Hello)
    await diag.check_account({**ACCOUNT, "enable_outgoing": False})

    assert closed == [1]
