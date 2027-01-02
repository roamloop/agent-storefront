"""Finite public HTTPS reads. One origin, one request at a time, no cookies or redirects."""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import RLock
from urllib.parse import quote, unquote, urljoin, urlsplit

from . import USER_AGENT
from .catalog import CatalogValueError, catalog_json
from .observations import ACCESS_RESULTS, access_result, receipt_outcome
from .scanner import normalize_store_url

MAX_BODY = 4 * 1024 * 1024
MAX_CACHE = 12 * 1024 * 1024
MAX_OFFER_AGE = 900
ROBOTS = "/robots.txt"
# Never read paths which might change a cart, session or account, even if linked from a page.
UNSAFE = re.compile(
    r"(?:^|/)(?:cart|carts|buy|checkout[s]?|account|my-account|orders?|admin|login|logout|"
    r"add-to-cart|remove-item|register|unsubscribe|wp-admin|wp-login\.php)(?:[/;.?]|$)",
    re.IGNORECASE,
)


def utc():
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def public_addresses(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for *_, sockaddr in addresses:
        ip = ipaddress.ip_address(sockaddr[0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("Use a publicly reachable HTTPS domain")
    if not addresses:
        raise OSError("No address")
    return addresses


def safe_path(path):
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return False
    normalized = unquote(path)
    return (
        len(path) <= 1500
        and not any(ord(c) < 32 or c in "\\?#" for c in normalized)
        and not re.search(r"%[0-9a-f]{2}", normalized, re.IGNORECASE)
        and not UNSAFE.search(normalized)
        and not set(normalized.split("/")).intersection({".", ".."})
        and not normalized.startswith("//")
    )


def split_store(raw):
    """Accept a storefront or public product page. Drop tracking parameters and fragments."""
    if not isinstance(raw, str) or not raw.strip() or any(ord(c) < 32 for c in raw):
        raise ValueError("Provide a public HTTPS store URL")
    raw = raw.strip()
    u = urlsplit(raw if "://" in raw else "https://" + raw)
    origin = normalize_store_url(f"{u.scheme}://{u.netloc}")
    path = u.path or "/"
    if not safe_path(path):
        raise ValueError("Use a public home or product page, without cart or account paths")
    return origin, quote(path, safe="/%~.-_+")


def page_url(origin, raw):
    """Allow same-origin public links only. Queries are never taken from storefront markup."""
    if not isinstance(raw, str) or not raw or raw.startswith(("#", "?")):
        return None
    try:
        base, path = split_store(urljoin(origin + "/", raw))
        if base == origin:
            return origin + path
    except ValueError:
        pass
    return None


def check_profile(uri):
    if uri is None:
        return None
    u = urlsplit(uri)
    if (
        u.scheme != "https"
        or u.query
        or u.fragment
        or not u.hostname
        or u.username is not None
        or len(uri) > 1024
        or any(c.isspace() for c in uri)
        or "\\" in uri
        or not safe_path(u.path or "/")
    ):
        raise ValueError("Use a public HTTPS agent profile URI without credentials or query")
    normalize_store_url("https://" + u.netloc)
    try:
        public_addresses(u.hostname)
    except OSError:
        raise ValueError("The agent profile host could not be resolved") from None
    return uri


def _escaped(path):
    def convert(match):
        c = chr(int(match[0][1:], 16))
        return c if c in "-._~" or (c.isascii() and c.isalnum()) else match[0].upper()

    return re.sub(r"%[\da-fA-F]{2}", convert, quote(path, safe="/%?&=:$*'()+!,;@[]"))


def _matches(rule, path):
    """Prefix/glob matching without exponential regexp backtracking."""
    anchored = rule.endswith("$")
    parts = rule.removesuffix("$").split("*")
    if not path.startswith(parts[0]):
        return False
    cursor = len(parts[0])
    if len(parts) == 1:
        return not anchored or cursor == len(path)
    for part in parts[1:-1]:
        cursor = path.find(part, cursor)
        if cursor < 0:
            return False
        cursor += len(part)
    return path[cursor:].endswith(parts[-1]) if anchored else path.find(parts[-1], cursor) >= 0


class Rules:
    """Match the most specific user-agent group, then the longest path rule."""

    def __init__(self, text):
        self.groups = []
        agents, directives = [], []
        for line in text.lstrip("\ufeff").splitlines():
            key, sep, val = line.split("#", 1)[0].partition(":")
            key, val = key.strip().lower(), val.strip()
            if not sep:
                continue
            if key == "user-agent":
                if directives:
                    self.groups.append((agents, directives))
                    agents, directives = [], []
                if val:
                    agents.append(val.lower().split("/")[0])
            elif agents and key in ("allow", "disallow", "crawl-delay", "request-rate"):
                directives.append((key, val))
        if agents:
            self.groups.append((agents, directives))

    def _directives(self, agent):
        token = agent.split("/")[0].lower()
        candidates = [
            (
                max(
                    (len(a) for a in names if a and a != "*" and a in token),
                    default=0 if "*" in names else -1,
                ),
                rules,
            )
            for names, rules in self.groups
        ]
        best = max((s for s, _ in candidates), default=-1)
        for score, rules in candidates:
            if best >= 0 and score == best:
                yield from rules

    def delay(self):
        delay = 1.0
        for key, val in self._directives(USER_AGENT):
            if key == "crawl-delay" and re.fullmatch(r"\d+(?:\.\d+)?", val):
                delay = max(delay, float(val))
            elif key == "request-rate" and re.fullmatch(r"\d+\s*/\s*\d+", val):
                n, seconds = map(float, val.split("/"))
                delay = max(delay, seconds / n if n else math.inf)
        return delay

    def allows(self, path, agent=USER_AGENT):
        path = _escaped(path)
        best = (-1, True)
        for key, val in self._directives(agent):
            if key not in ("allow", "disallow") or not val:
                continue
            rule = _escaped(val)
            if _matches(rule, path):
                best = max(best, (len(rule.replace("*", "").removesuffix("$")), key == "allow"))
        return best[1]


@dataclass(frozen=True)
class Response:
    status: int | None = None
    body: bytes = field(default=b"", repr=False)
    media: str = ""
    error: str = ""
    observed: str = field(default_factory=utc)
    api_version: str = ""
    received_at: float | None = field(default=None, compare=False, repr=False)

    body_complete: bool = field(default=True, compare=False, repr=False)

    @property
    def text(self):
        return self.body.decode("utf-8-sig", "replace")

    @property
    def ok(self):
        return self.status == 200 and not self.error

    def json(self, *, catalog=False):
        if not self.ok or not (
            self.media.endswith(("/json", "+json", "/json-seq"))
            or self.media == "text/event-stream"
        ):
            return None
        raw = self.text
        # Keep exact numbers in catalog data, including streamed MCP results.
        # Discovery documents are passed through as ordinary JSON.
        decode = catalog_json if catalog else json.loads
        if self.media == "text/event-stream":
            # A stream can carry progress events before the response to our RPC.
            for event in re.split(r"\r?\n\r?\n", raw, maxsplit=128):
                payload = "\n".join(
                    line[5:].lstrip(" ") for line in event.splitlines() if line.startswith("data:")
                )
                if not payload or payload == "[DONE]":
                    continue
                try:
                    value = decode(payload)
                except CatalogValueError:
                    raise
                except (ValueError, RecursionError):
                    continue
                if (
                    isinstance(value, dict)
                    and value.get("id") == 1
                    and ("result" in value or "error" in value)
                ):
                    return value
            return None
        try:
            return decode(raw)
        except CatalogValueError:
            raise
        except (ValueError, RecursionError):
            return None

    def receipt(self):
        digest = None
        if (
            self.status is not None
            and self.body_complete
            and self.error not in ("size_limit", "timeout", "unavailable")
        ):
            digest = hashlib.sha256(self.body).hexdigest()
        return {
            "http_status": self.status,
            "outcome": receipt_outcome(self.status, self.error or "ok"),
            "utc": self.observed,
            "sha256": digest,
        }


def _read(host, path, payload, timeout):
    # Pin the resolved address for this connection, keep the hostname for TLS verification.
    started = time.monotonic()
    conn = http.client.HTTPSConnection(host, timeout=timeout, context=ssl.create_default_context())
    status = None
    try:
        addresses = public_addresses(host)
        address = next((a for a in addresses if a[0] == socket.AF_INET), addresses[0])
        conn._create_connection = lambda *_: socket.create_connection(address[4][:2], timeout)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
            "Connection": "close",
            "Accept": "application/json, text/event-stream"
            if payload
            else "application/json, text/plain, text/markdown, text/html;q=0.9, */*;q=0.1",
        }
        if payload:
            headers["Content-Type"] = "application/json"
        conn.request("POST" if payload else "GET", path, payload, headers)
        with conn.getresponse() as r:
            status = r.status
            media = r.headers.get_content_type()
            buf = bytearray()
            while len(buf) <= MAX_BODY:
                if time.monotonic() - started > timeout:
                    return Response(status, error="timeout")
                chunk = r.read1(min(65536, MAX_BODY + 1 - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
            if len(buf) > MAX_BODY:
                return Response(status, error="size_limit")
            if r.length:  # Truncated Content-Length.
                return Response(status, error="unavailable")
            body = bytes(buf)
            err = ""
            if (
                r.headers.get("cf-mitigated", "").lower() == "challenge"
                or 300 <= status < 400
                and re.search(
                    r"/(?:challenges?|captcha|cdn-cgi/challenge-platform|login|account/login)(?:[/#?]|$)",
                    r.headers.get("Location", ""),
                    re.IGNORECASE,
                )
            ):
                err = "challenge response"
            elif r.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
                err = "encoded_response"
            version = r.headers.get("X-Shopify-API-Version", "")
            return Response(status, body, media, err, api_version=version)
    except TimeoutError:
        return Response(status, error="timeout")
    except (ValueError, OSError, http.client.HTTPException):
        return Response(status, error="unavailable")
    finally:
        conn.close()


def _classify(res):
    if result := access_result(res.status):
        return result
    if res.error:
        return "challenge response" if res.error == "challenge" else res.error
    head = res.body[:32000].lower()
    if any(
        m in head
        for m in (
            b"cf-chl-",
            b"<title>just a moment",
            b"<title>attention required",
            b"<title>access denied",
            b"<title>captcha",
            b"verify you are human",
            b"verify that you are human",
            b"please complete the captcha",
            b"checking your browser",
            b"<title>robot check",
            b"<title>security check",
            b"<title>are you a robot",
        )
    ) or head.strip() in (b"captcha", b"access denied", b"forbidden"):
        return "challenge response"
    if res.media == "text/html" and (
        re.search(rb"<(?:form|iframe)\b[^>]{0,900}(?:/captcha|/challenge|challenge-form)", head)
        or re.fullmatch(
            rb"\s*(?:captcha|access denied|forbidden)[.!]?\s*", re.sub(rb"<[^>]+>", b"", head)
        )
    ):
        return "challenge response"
    if res.status is None:
        return "unavailable"
    if 300 <= res.status < 400:
        return "redirect"
    if res.status in (404, 410):
        return "not_found"
    if res.status != 200:
        return "http_error"
    if b'"errors"' in head or b'"error"' in head:
        data = res.json()
        if isinstance(data, dict):
            errors = data.get("errors") or data.get("error")
            if isinstance(errors, dict) and (result := access_result(errors.get("code"))):
                return result
            if errors and re.search(
                r"throttled|rate[_ ]limit|too many requests", str(errors), re.IGNORECASE
            ):
                return "rate-limited"
            if errors and re.search(r"access[_ ]denied|forbidden", str(errors), re.IGNORECASE):
                return "restricted"
    return ""


class Origin:
    """A strict per-store session. Durable refusal within the session, bounded in-memory TTL."""

    def __init__(self, origin, ttl=300, timeout=10.0, *, read=None):
        self.url = normalize_store_url(origin)
        self.host = urlsplit(self.url).hostname
        if type(ttl) is not int or not 0 <= ttl <= 86400:
            raise ValueError("cache-ttl must be 0–86400 seconds")
        if type(timeout) not in (int, float) or not 0 < timeout <= 30:
            raise ValueError("timeout must be in (0,30] seconds")
        self.ttl, self.timeout = ttl, timeout
        self._read = read or _read
        self._lock = RLock()
        self._cache = OrderedDict()
        self._last = None
        self._robots_at = None
        self.delay = 1.0
        self.rules = None
        self.stop = None
        self.receipts = {}
        self.observed_at = {}

    @property
    def access(self):
        if self.stop:
            return self.stop
        if any(d["outcome"] == "disallowed" for d in self.receipts.values()):
            return "robots-restricted"
        return "public"

    def limitations(self):
        if self.access == "public":
            return {}
        events = {
            k: {"http_status": r["http_status"], "outcome": r["outcome"]}
            for k, r in self.receipts.items()
            if r["outcome"] in (*ACCESS_RESULTS, "timeout", "unavailable", "disallowed")
            or (r["http_status"] or 0) >= 500
            or (k == "robots" and self.stop in ("robots-unconfirmed", "redirect", "crawl-delay"))
        }
        return {"access_detail": events} if events else {}

    def _send(self, path, payload):
        if self._last is not None:
            wait = self.delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
        res = self._read(self.host, path, payload, self.timeout)
        self._last = time.monotonic()
        err = _classify(res)
        if err in ACCESS_RESULTS:
            self.stop = err
        elif err in ("timeout", "unavailable") or (res.status or 0) >= 500:
            self.stop = "unavailable"
        return Response(
            res.status,
            res.body,
            res.media,
            err,
            res.observed,
            res.api_version,
            self._last,
            body_complete=res.body_complete
            and res.error not in ("size_limit", "timeout", "unavailable"),
        )

    def robots(self):
        with self._lock:
            if self.stop or (
                self._robots_at is not None and time.monotonic() - self._robots_at < 3600
            ):
                return self.rules
            doc = self._send(ROBOTS, None)
            self.receipts["robots"] = doc.receipt()
            self._robots_at = time.monotonic()
            if self.stop:
                return None
            if doc.error == "not_found":
                self.rules = Rules("")
            elif doc.ok and doc.media == "text/plain" and "<html" not in doc.text[:1024].lower():
                self.rules = Rules(doc.text)
            else:
                self.stop = "redirect" if doc.error == "redirect" else "robots-unconfirmed"
                return None
            self.delay = max(self.delay, self.rules.delay())
            if self.delay > 10:
                self.stop = "crawl-delay"
            return self.rules

    def get(self, label, path, body=None, *, catalog=False):
        with self._lock:
            self.robots()
            if self.stop:
                return Response(error="stopped")
            if (
                not safe_path(path.partition("?")[0])
                or not path.isascii()
                or any(c.isspace() or ord(c) < 32 or c == "#" for c in path)
            ):
                raise ValueError("Unsupported public catalog path")
            if not self.rules.allows(path):
                doc = Response(error="disallowed")
                self.receipts[label] = doc.receipt()
                return doc
            payload = (
                json.dumps(body, separators=(",", ":"), allow_nan=False).encode() if body else None
            )
            key = (path, payload)
            now = time.monotonic()
            if key in self._cache:
                expires, doc = self._cache.pop(key)
                # Re-read stale offers even when longer caching is requested for discovery.
                if now < expires and (not catalog or now - doc.received_at < MAX_OFFER_AGE):
                    self._cache[key] = (expires, doc)
                    self.receipts[label] = doc.receipt()
                    self.observed_at[label] = doc.received_at
                    return doc
            doc = self._send(path, payload)
            self.receipts[label] = doc.receipt()
            self.observed_at[label] = doc.received_at
            if not self.stop and self.ttl:
                self._cache[key] = (doc.received_at + self.ttl, doc)
                while (
                    len(self._cache) > 48
                    or sum(len(v.body) for _, v in self._cache.values()) > MAX_CACHE
                ):
                    self._cache.popitem(last=False)
            return doc
