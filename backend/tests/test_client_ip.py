"""The rate limiter keys on the end client, not on Render's internal proxy."""

from starlette.requests import Request

from config import settings
from rate_limiter import client_ip, limiter


def _request(headers: dict[str, str], peer: str = "10.0.0.7") -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/health",
            "headers": [
                (name.lower().encode(), value.encode())
                for name, value in headers.items()
            ],
            "client": (peer, 443),
        }
    )


def test_cloudflare_client_header_wins_over_forwarded_for():
    request = _request(
        {
            "CF-Connecting-IP": "203.0.113.9",
            "X-Forwarded-For": "198.51.100.1, 203.0.113.9",
        }
    )
    assert client_ip(request) == "203.0.113.9"


def test_true_client_ip_is_preferred():
    request = _request({"True-Client-IP": "2001:db8::1", "CF-Connecting-IP": "x"})
    assert client_ip(request) == "2001:db8::1"


def test_forwarded_for_is_the_fallback_and_skips_garbage():
    request = _request({"X-Forwarded-For": "not-an-ip, 198.51.100.4, 10.0.0.2"})
    assert client_ip(request) == "198.51.100.4"


def test_invalid_edge_header_falls_through():
    request = _request({"CF-Connecting-IP": "<script>"}, peer="192.0.2.5")
    assert client_ip(request) == "192.0.2.5"


def test_two_users_behind_the_same_proxy_get_different_keys():
    first = _request({"CF-Connecting-IP": "203.0.113.1"}, peer="10.0.0.7")
    second = _request({"CF-Connecting-IP": "203.0.113.2"}, peer="10.0.0.7")
    assert client_ip(first) != client_ip(second)


def test_proxy_headers_are_ignored_when_trust_is_disabled(monkeypatch):
    monkeypatch.setattr(settings, "trust_proxy_headers", False)
    request = _request({"CF-Connecting-IP": "203.0.113.9"}, peer="192.0.2.5")
    assert client_ip(request) == "192.0.2.5"


def test_webhook_has_no_shared_ip_limit():
    import main  # noqa: F401  (registers the decorated routes)

    limited = set(limiter._route_limits)
    assert "main.telegram_webhook" not in limited
    assert "main.health_check" in limited
