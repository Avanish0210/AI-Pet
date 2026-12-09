"""URL minimization helpers shared by the observer and its API boundary."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SENSITIVE_KEY_PARTS = (
    "token",
    "auth",
    "authcode",
    "authorization",
    "password",
    "passwd",
    "secret",
    "secretkey",
    "session",
    "sessionid",
    "sessionkey",
    "credential",
    "apikey",
    "accesskey",
    "privatekey",
    "signature",
    "sig",
    "jwt",
    "bearer",
    "nonce",
    "verifier",
    "email",
    "oauthcode",
    "state",
)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def normalize_domain(value: str) -> str:
    """Normalize a hostname for comparisons, removing a leading www label."""

    domain = value.strip().rstrip(".").casefold()
    if domain.startswith("www."):
        domain = domain[4:]
    try:
        return ipaddress.ip_address(domain.strip("[]")).compressed.casefold()
    except ValueError:
        try:
            return domain.encode("idna").decode("ascii")
        except UnicodeError:
            return ""


def sanitize_url(value: str | None) -> tuple[str, str] | None:
    """Accept only web URLs and remove credentials, sensitive params, and fragments."""

    if not value or len(value) > 8192:
        return None
    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
            return None
        raw_host = parsed.hostname
        try:
            host = ipaddress.ip_address(raw_host).compressed.casefold()
        except ValueError:
            host = raw_host.encode("idna").decode("ascii").casefold().rstrip(".")
        if not host:
            return None
        domain = normalize_domain(host)
        if not domain:
            return None
        try:
            port = parsed.port
        except ValueError:
            return None
        default_port = (parsed.scheme.casefold() == "http" and port == 80) or (
            parsed.scheme.casefold() == "https" and port == 443
        )
        host_for_url = f"[{host}]" if ":" in host else host
        netloc = host_for_url if not port or default_port else f"{host_for_url}:{port}"
        kept_query = []
        for key, item in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=200):
            normalized_key = re.sub(r"[^a-z0-9]", "", key.casefold())
            if any(
                normalized_key == part or normalized_key.endswith(part)
                for part in _SENSITIVE_KEY_PARTS
            ):
                continue
            kept_query.append((key, item))
        clean_path = _CONTROL_CHARS.sub("", parsed.path)[:4096] or "/"
        safe_url = urlunsplit(
            (parsed.scheme.casefold(), netloc, clean_path, urlencode(kept_query, doseq=True), "")
        )
        return safe_url[:4096], domain
    except (UnicodeError, ValueError):
        return None


def is_excluded_domain(domain: str, excluded_domains: tuple[str, ...] | list[str]) -> bool:
    target = normalize_domain(domain)
    for configured in excluded_domains:
        excluded = normalize_domain(configured.lstrip("*."))
        if excluded and (target == excluded or target.endswith("." + excluded)):
            return True
    return False


def sanitize_title(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(_CONTROL_CHARS.sub("", value).split())[:512]
