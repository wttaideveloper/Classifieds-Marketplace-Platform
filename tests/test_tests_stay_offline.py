"""The test suite cannot reach a real mail server or any machine outside this computer (tests/conftest.py)."""
import smtplib
import socket

import pytest


def test_no_test_can_send_real_e_mail():
    with pytest.raises(ConnectionRefusedError, match="Blocked in tests"):
        smtplib.SMTP("smtp.gmail.com", 587, timeout=5)
    with pytest.raises(ConnectionRefusedError, match="Blocked in tests"):
        smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=5)


def test_other_machines_cannot_be_reached_or_looked_up():
    with pytest.raises(OSError, match="Blocked in tests"):
        socket.create_connection(("93.184.216.34", 80), timeout=2)
    with pytest.raises(socket.gaierror, match="Blocked in tests"):
        socket.getaddrinfo("example.com", 443)


def test_the_postgresql_in_the_settings_cannot_be_used():
    import psycopg2

    with pytest.raises(psycopg2.OperationalError, match="Blocked in tests"):
        psycopg2.connect("host=localhost port=5432 dbname=anything")


def test_this_computer_still_works():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.create_connection(server.getsockname(), timeout=2):
            pass
    assert socket.getaddrinfo("localhost", 80)


def test_a_test_can_replace_smtp_with_its_own_fake(monkeypatch):
    sent = []

    class Fake:
        def __init__(self, host, port, **kw):
            sent.append((host, port))

    monkeypatch.setattr(smtplib, "SMTP", Fake)
    smtplib.SMTP("mail.example.test", 25)
    assert sent == [("mail.example.test", 25)]


@pytest.mark.allow_network
def test_the_marker_lifts_the_guard():
    assert smtplib.SMTP.connect.__code__.co_filename.endswith("smtplib.py")        # the real one, not the guard
