"""Offline checks that personal HTTP(S) destinations and credentials stay within policy."""
from io import BytesIO
import ipaddress
import os
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("WORKER_SECRET", uuid4().hex)
import requests
from service.connections import endpoint_request, form_config, post, public_address
from unittest import TestCase
from urllib3 import HTTPConnectionPool, HTTPResponse
from werkzeug.exceptions import BadRequest

PUBLIC = ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"]
BLOCKED = [
    "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
    "::1", "::", "fe80::1", "fc00::1", "ff02::1", "2001:db8::1", "fec0::1", "4000::1", "2002:7f00:1::1",
    "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",
    "::127.0.0.1", "::a9fe:a9fe", "::a00:1",
    "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "64:ff9b::a00:1", "64:ff9b::c0a8:101",
]


def resolving_to(*addresses):
    def lookup(host, port, **kwargs):
        return [(10 if ":" in a else 2, 1, 6, "", (a, port)) for a in addresses]
    return patch("socket.getaddrinfo", lookup)


@patch.dict(os.environ, {"PERSONAL_CONNECTION_ORIGINS": "", "DATABASE_URL": ""})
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
    check = TestCase()
    url = "http://example.test:8080/mcp"
    headers = {"x-api-key": "sample"}
    for kind, transport in (("servers", "http"), ("servers", "sse"), ("agents", "stream"), ("agents", "jsonrpc")):
        form = {"url": url, "transport": transport}
        form_config(form, kind, True, {})
        with check.assertRaises(BadRequest):
            form_config({**form, "token": "sample"}, kind, True, {})
    with check.assertRaises(requests.ConnectionError):
        endpoint_request(entry, "GET", url, headers=headers)
    # No real network calls. Inspect the actual pool and prepared request.
    def pinned(address, target, port, **kwargs):
        redirect = HTTPResponse(body=BytesIO(), preload_content=False, status=302, headers={"Location": "https://example.test/new"})
        with resolving_to(address), patch.object(HTTPConnectionPool, "urlopen", autospec=True, return_value=redirect) as send:
            response = endpoint_request(entry, "POST", target, **kwargs)
            assert response.status_code == 302
            send.assert_called_once()
            pool = send.call_args.args[0]
            assert (pool.host, pool.port) == (address, port)
            assert send.call_args.kwargs["headers"]["Host"] == target.split("/")[2]
            if target.startswith("https:"):
                assert pool.assert_hostname == pool.conn_kw["server_hostname"] == "example.test"

    pinned("8.8.8.8", url, 8080)
    pinned("8.8.8.8", "https://example.test/mcp", 443, headers=headers)
    for invalid in ("http://*.test:8080", "http://example.test:8080/path", "http://example.test:8080?x",
                    "https://example.test:8080", "http://example.test", "http://example.test.evil:8080",
                    "http://user@example.test:8080"):
        with patch.dict(os.environ, {"PERSONAL_CONNECTION_ORIGINS": invalid}), resolving_to("10.0.0.1"):
            with check.assertRaises(requests.ConnectionError):
                endpoint_request(entry, "GET", url)
    trusted = "http://EXAMPLE.test:8080, https://example.test:443"
    with patch.dict(os.environ, {"PERSONAL_CONNECTION_ORIGINS": trusted}):
        saved = form_config({"url": url, "token": "sample"}, "agents", True, {})
        pinned("10.1.2.3", url, 8080, headers=headers)
        pinned("fd00::42", "https://example.test/mcp", 443)
        with check.assertRaises(BadRequest):
            form_config({"url": url, "model_id": "model"}, "models", True, {})
        with resolving_to("10.1.2.3"):
            for target in (url, "https://example.test/mcp"):
                with check.assertRaises(requests.ConnectionError):
                    post(entry, target)
        for address in BLOCKED:
            if address in ("10.0.0.1", "172.16.0.1", "192.168.1.1", "fc00::1"): continue
            with resolving_to("10.1.2.3", address), check.assertRaises(requests.ConnectionError):
                endpoint_request(entry, "GET", url)
    with check.assertRaises(requests.ConnectionError):
        endpoint_request({**entry, **saved}, "POST", url)
    with check.assertRaises(BadRequest):
        form_config({"url": url}, "agents", True, saved)
    print("Personal endpoint address, origin, credential, redirect and model checks passed.")


if __name__ == "__main__":
    main()
