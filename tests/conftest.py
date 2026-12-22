from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_db
from app.main import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr("app.main.Base.metadata.create_all", lambda *args, **kwargs: None)

    def mock_get_db():
        db = MagicMock()
        yield db

    app.dependency_overrides[get_db] = mock_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _no_background_review_notifications(monkeypatch):
    """Review notifications are delivered from a background thread that opens its own database session and looks
    people up over the network. Tests that exercise a review route must not start it; the tests that care about
    notifications either record the dispatch or call the delivery functions directly."""
    from app.services import review_notifications

    monkeypatch.setattr(review_notifications, "_dispatch", lambda fn, *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _no_background_calendar_sync(monkeypatch):
    """Calendar sync and customer invitations run in a background thread after every booking / event / training change. Tests that cover
    them call the work directly (tests/test_calendar_sync_and_invites.py); everywhere else they must not reach Google, Microsoft or SMTP."""
    from app.services import scheduling_sync

    monkeypatch.setattr(scheduling_sync, "_dispatch", lambda fn, *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _no_background_provider_notifications(monkeypatch):
    """Provider application notifications run in a background thread with their own database session; tests/test_provider_identity.py runs them
    directly."""
    from app.services import provider_notifications

    monkeypatch.setattr(provider_notifications, "_dispatch", lambda fn, *args: None)
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_emails", lambda token=None: [])     # never the real directory


@pytest.fixture(autouse=True)
def _no_background_reschedule_email(monkeypatch):
    """The e-mail with accept / decline links is sent from a background thread; tests/test_reschedule_email.py captures it."""
    from app.services import reschedule_email

    monkeypatch.setattr(reschedule_email, "_dispatch", lambda fn, *args: None)


# ---------------------------------------------------------------------------------------------------------------
# No test may reach a real mail server or any other machine. Everything outside this computer is refused, so a test
# that forgets to fake an e-mail, a payment gateway or an identity service fails at once with a clear message
# instead of using the .env settings of whoever runs the tests (real SMTP login, real calls, minutes of timeouts).
# The PostgreSQL in .env is refused too: tests use SQLite, and must never touch a developer's real database.
# Fake the call in the test. A test that really needs the network says so with @pytest.mark.allow_network.
# ---------------------------------------------------------------------------------------------------------------

_LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1", "0.0.0.0", "testserver"}


def _is_local(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    host = str(host).strip("[]").lower()
    return host in _LOCAL_HOSTS or host.startswith("127.") or host.endswith(".localhost")


def _blocked(what: str) -> OSError:
    return ConnectionRefusedError(f"Blocked in tests: {what}. Fake it in the test (or mark the test @pytest.mark.allow_network).")


def pytest_configure(config):
    config.addinivalue_line("markers", "allow_network: the test may connect to machines outside this computer (e-mail, internet)")


@pytest.fixture(autouse=True)
def _no_outside_network(request, monkeypatch):
    if request.node.get_closest_marker("allow_network"):
        return
    import smtplib
    import socket

    real_connect, real_connect_ex, real_getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def connect(self, address):
        if isinstance(address, tuple) and not _is_local(address[0]):
            raise _blocked(f"connecting to {address[0]}:{address[1] if len(address) > 1 else ''}")
        return real_connect(self, address)

    def connect_ex(self, address):
        if isinstance(address, tuple) and not _is_local(address[0]):
            raise _blocked(f"connecting to {address[0]}:{address[1] if len(address) > 1 else ''}")
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            raise socket.gaierror(f"Blocked in tests: looking up {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    def smtp_connect(self, host="localhost", port=0, source_address=None):
        raise _blocked(f"sending e-mail through {host}:{port}")

    def postgres_connect(*args, **kwargs):
        raise psycopg2.OperationalError("Blocked in tests: they use SQLite, never the PostgreSQL in .env. Give the test its own session (or mark it @pytest.mark.allow_network).")

    try:                                      # PostgreSQL's driver talks through libpq, not Python sockets: guard it by name
        import psycopg2
    except ImportError:
        psycopg2 = None
    if psycopg2 is not None:
        monkeypatch.setattr(psycopg2, "connect", postgres_connect)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(smtplib.SMTP, "connect", smtp_connect)       # also covers SMTP_SSL; tests that replace smtplib.SMTP with a fake are unaffected


@pytest.fixture(autouse=True)
def _no_background_provider_ai_checks(monkeypatch):
    """The AI document review after a submit runs in a background thread with its own session; tests/test_provider_verification.py runs it directly."""
    from app.services import provider_verification

    monkeypatch.setattr(provider_verification, "_dispatch", lambda fn, *args: None)
