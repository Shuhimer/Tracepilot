"""Offline checks that personal endpoints can only reach public addresses."""
import ipaddress
import os
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("WORKER_SECRET", uuid4().hex)
import requests
from service.connections import endpoint_request, public_address

PUBLIC = ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"]
BLOCKED = [
    "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
    "::1", "::", "fe80::1", "fc00::1", "ff02::1", "2001:db8::1",
    "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",
    "::127.0.0.1", "::a9fe:a9fe", "::a00:1",
    "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "64:ff9b::a00:1", "64:ff9b::c0a8:101",
]


def resolving_to(*addresses):
    def lookup(host, port, **kwargs):
        return [(10 if ":" in a else 2, 1, 6, "", (a, port)) for a in addresses]
    return patch("socket.getaddrinfo", lookup)


def main():
    for address in PUBLIC:
        assert public_address(ipaddress.ip_address(address)), address
    for address in BLOCKED:
        assert not public_address(ipaddress.ip_address(address)), address
    entry = {"personal": True}
    for address in BLOCKED:
        with resolving_to(address), patch.dict(os.environ, clear=False):
            try:
                endpoint_request(entry, "GET", "https://example.test/mcp", timeout=2)
            except requests.ConnectionError as error:
                assert "public IP" in str(error), (address, error)
            else:
                raise AssertionError(f"{address} was reachable")
    # One internal answer among public ones is enough to refuse the endpoint.
    with resolving_to("8.8.8.8", "64:ff9b::a9fe:a9fe"):
        try:
            endpoint_request(entry, "GET", "https://example.test/mcp", timeout=2)
        except requests.ConnectionError as error:
            assert "public IP" in str(error), error
        else:
            raise AssertionError("mixed answers were reachable")
    try:
        endpoint_request(entry, "GET", "http://example.test/mcp", timeout=2)
    except requests.ConnectionError as error:
        assert "HTTPS required" in str(error)
    else:
        raise AssertionError("plain HTTP was allowed")
    print(f"Personal endpoints accept {len(PUBLIC)} public forms and refuse {len(BLOCKED)} internal ones, including embedded IPv4.")


if __name__ == "__main__":
    main()
