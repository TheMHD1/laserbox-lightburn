"""Keep tests independent of any real machine on the author's LAN."""
import ipaddress
import socket

import pytest


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    original = socket.socket.connect

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                raise AssertionError("Tests may only connect to loopback addresses")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
