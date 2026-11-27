"""web_extract with a remote-fetch backend: a local DNS failure is not an SSRF block.

Egress-locked containers refuse DNS, so the local pre-flight resolve fails for every public host even
though exa/parallel/cloud Firecrawl fetch the page on their own servers. Everything else stays fail-closed.
"""

import asyncio
import json
import socket
from unittest.mock import patch

import pytest

import tools.web_tools as web
from tools.url_safety import async_is_safe_remote_fetch_url, is_safe_url

_PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for var in _PROXY_VARS:
        monkeypatch.delenv(var, raising=False)


def _dns_refused():
    return patch("socket.getaddrinfo", side_effect=socket.gaierror("refused"))


class TestAllowDnsFailure:
    def test_default_still_fails_closed(self):
        with _dns_refused():
            assert is_safe_url("https://example.com/") is False

    def test_hostname_passes_when_dns_fails(self):
        with _dns_refused():
            assert is_safe_url("https://example.com/", allow_dns_failure=True) is True
            assert asyncio.run(async_is_safe_remote_fetch_url("https://example.com/")) is True

    @pytest.mark.parametrize("url", [
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
        "http://127.0.0.1/",
        "http://10.0.0.5/",
        "file:///etc/passwd",
        "https://user:pw@example.com/",
    ])
    def test_other_checks_still_block(self, url):
        with _dns_refused():
            assert is_safe_url(url, allow_dns_failure=True) is False

    def test_resolved_private_answer_still_blocks(self):
        with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 0))]):
            assert is_safe_url("https://intranet.example/", allow_dns_failure=True) is False


@pytest.mark.parametrize("backend, api_url, expected", [
    ("exa", "", True),
    ("parallel", "", True),
    ("firecrawl", "", True),
    ("firecrawl", "http://firecrawl.lan:3002", False),
    ("tavily", "", False),
    ("searxng", "", False),
])
def test_extract_fetches_remotely(monkeypatch, backend, api_url, expected):
    monkeypatch.setattr(web, "_env_value", lambda name: api_url if name == "FIRECRAWL_API_URL" else "")
    assert web._extract_fetches_remotely(backend) is expected


def _run_extract(monkeypatch, backend):
    seen = []

    async def extract(provider, urls, fmt):
        seen.extend(urls)
        return [{"url": u, "title": "", "content": "ok"} for u in urls]
    monkeypatch.setattr(web, "_env_value", lambda name: "")
    monkeypatch.setattr(web, "_get_extract_backend", lambda: backend)
    monkeypatch.setattr(web, "_ensure_web_plugins_loaded", lambda: None)
    monkeypatch.setattr(web, "_resolve_extract_provider", lambda b: (object(), None))
    monkeypatch.setattr(web, "_extract_safe_urls", extract)
    with _dns_refused():
        out = asyncio.run(web.web_extract_tool(["https://example.com/", "http://169.254.169.254/"]))
    return seen, json.loads(out)


def test_remote_backend_extracts_public_host_without_local_dns(monkeypatch):
    seen, out = _run_extract(monkeypatch, "exa")
    assert seen == ["https://example.com/"]
    assert "private or internal" in json.dumps(out["results"][1])


def test_local_backend_keeps_dns_verdict(monkeypatch):
    seen, out = _run_extract(monkeypatch, "tavily")
    assert seen == []
    assert all("private or internal" in json.dumps(r) for r in out["results"])
