"""All automated tests are offline, including future unguarded test modules.

Permit loopback for Windows asyncio self-pipes. Reject external DNS and socket
connections before transmission; individual transport tests use local doubles.
"""

import ipaddress
import socket

import pytest


def _loopback(host):
    if host in (None, "", "localhost", b"localhost"):
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def offline_suite(monkeypatch):
    monkeypatch.delenv("JUHE_API_KEY", raising=False)
    dns, connect, connect_ex = socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex

    def guarded_dns(host, *args, **kwargs):
        if not _loopback(host):
            raise AssertionError("Offline tests forbid external DNS")
        return dns(host, *args, **kwargs)

    def guard(method):
        def guarded(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                if not isinstance(address, tuple) or not _loopback(address[0]):
                    raise AssertionError("Offline tests forbid external socket connections")
            return method(sock, address)
        return guarded

    monkeypatch.setattr(socket, "getaddrinfo", guarded_dns)
    monkeypatch.setattr(socket.socket, "connect", guard(connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(connect_ex))
