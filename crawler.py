"""Cancellable public photo discovery with a shared request rate and no browser cookies."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import random
import re
import socket
import ssl
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import urllib3
import certifi
from functools import lru_cache

@lru_cache(maxsize=1)
def _trusted_context():
    context=ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


_AGENT = "FrameScout"
_LIMITS = {"page": 3 * 1024**2, "image": 16 * 1024**2, "robots": 512 * 1024,
           "sitemap": 16 * 1024**2, "stylesheet": 3 * 1024**2}
_PHOTO = (".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".apng", ".webp", ".gif",
          ".bmp", ".tif", ".tiff", ".avif", ".avifs", ".heic", ".heif", ".hif",
          ".svg", ".svgz", ".ico", ".icns", ".jxl", ".jp2", ".j2k", ".jpf", ".jpx",
          ".jxr", ".pcx", ".tga", ".ppm", ".pbm", ".pgm", ".pnm", ".psd", ".dib",
          ".xbm", ".xpm", ".qoi", ".dds", ".hdr", ".exr", ".dng", ".raw", ".cur",
          ".sgi", ".rgb", ".rgba", ".bw", ".mpo", ".jpc", ".j2c", ".jph")
_OTHER = (".js", ".css", ".woff", ".woff2", ".ttf", ".pdf", ".doc",
          ".docx", ".mp3", ".mp4", ".wav", ".mov", ".avi", ".webm", ".mkv", ".ogg",
          ".xml", ".json", ".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".msi")
_TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "igshid", "mc_cid", "mc_eid",
             "_ga", "_gl", "gbraid", "wbraid", "mkt_tok", "replytocom", "yclid", "srsltid"}


@dataclass(frozen=True)
class ImageItem:
    data: bytes
    url: str
    page_url: str
    requested_url: str = field(default="", compare=False)


class CrawlError(RuntimeError):
    """Failure to access a resource, including an inaccessible starting page."""


class _RobotsError(CrawlError):
    """One unavailable policy may affect many URLs on the same origin."""


class _TransientDownload(CrawlError):
    """Interrupted transfer, eligible for a single additional GET."""


class _Stopped(Exception):
    pass


class _Suspended(Exception):
    """Propagate site-wide backoff past per-resource skip handlers."""


class _Deferred(Exception):
    """Keep images on a rate-limited external origin pending for a later run."""


def _public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return _public(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip.is_site_local:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def normalize_url(url: str) -> str:
    """Validate a URL without performing DNS or other network operations."""
    url = url.strip()
    if not url or len(url) > 8192 or re.search(r"[\\\x00-\x1f\x7f]", url):
        raise ValueError("Enter a valid website address.")
    if url.startswith("//"):
        url = "https:" + url
    elif "://" not in url.split("?", 1)[0]:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise ValueError("Use an HTTP or HTTPS website address without a login.")
    if parts.port not in (None, 443 if parts.scheme == "https" else 80) or parts.netloc.endswith(":"):
        raise ValueError("Use a website on the standard HTTP or HTTPS port.")
    host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if "%" in host:
        raise ValueError("Invalid website hostname.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if (len(host) > 253 or "." not in host or host.endswith((".localhost", ".local", ".home.arpa"))
                or not any(c.isalpha() for c in host.rsplit(".", 1)[-1])
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", s) for s in host.split("."))):
            raise ValueError("Enter a public hostname such as example.org.")
    else:
        if not _public(host):
            raise ValueError("Only public websites are supported.")
        host = f"[{ip}]" if ip.version == 6 else str(ip)
    safe = "/!$&'()*+,;=:@%-._~"
    path = quote(parts.path or "/", safe=safe)


    params = []
    for pair in parts.query.split("&"):
        key = unquote(pair.partition("=")[0]).lower()
        if pair and key not in _TRACKING and not key.startswith("utm_"):
            params.append(pair)
    query = quote("&".join(params), safe=safe + "?")
    return urlunsplit((parts.scheme, host, path, query, ""))


def _join(base: str, raw: str) -> str | None:
    raw = raw.strip()
    if not raw or len(raw) > 8192 or raw.startswith("#"):
        return None
    try:
        full = urljoin(base, raw)
        if urlsplit(full).scheme in ("http", "https"):
            return normalize_url(full)
    except ValueError:
        pass
    return None


def _same_site(url, site):
    return urlsplit(url).hostname.removeprefix("www.") == site.removeprefix("www.")


def _image_type(mime, url):
    if urlsplit(url).path.lower().endswith((".svg", ".svgz")) and mime in (
            "application/gzip", "application/x-gzip", "application/xml", "text/xml"):
        return True
    return mime.startswith("image/") or mime in (
        "", "application/octet-stream", "binary/octet-stream", "application/svg+xml",
        "application/x-icon", "application/x-ico", "application/x-jxl")


def _direct_image(mime, url):
    return mime.startswith("image/") or (
        urlsplit(url).path.lower().endswith(_PHOTO) and _image_type(mime, url))


def _pool(scheme, host, size=1):


    endpoints = socket.getaddrinfo(host, 443 if scheme == "https" else 80,
                                   type=socket.SOCK_STREAM)
    if not endpoints or any(not _public(e[4][0]) for e in endpoints):
        raise CrawlError("The host does not resolve exclusively to public addresses.")
    ip = min(endpoints, key=lambda e: e[0] != socket.AF_INET)[4][0]
    options = dict(maxsize=size, block=True) if size > 1 else {}
    if scheme == "https":
        return urllib3.HTTPSConnectionPool(ip, server_hostname=host, cert_reqs="CERT_REQUIRED",
                                          ssl_context=_trusted_context(), **options)
    return urllib3.HTTPConnectionPool(ip, **options)


def _matches(pattern: str, path: str) -> bool:
    """Match robots.txt * and final $ without backtracking on untrusted regexes."""
    anchored = pattern.endswith("$")
    bits = pattern.removesuffix("$").split("*")
    if len(bits) == 1:
        return path == bits[0] if anchored else path.startswith(bits[0])
    if not path.startswith(bits[0]):
        return False
    pos = len(bits[0])
    for piece in bits[1:-1]:
        found = path.find(piece, pos)
        if found < 0:
            return False
        pos = found + len(piece)
    return path.endswith(bits[-1], pos) if anchored else path.find(bits[-1], pos) >= 0


class _Robots:
    def __init__(self, data: bytes):
        self.delay = 0.0
        self.rules = []
        self.sitemaps = []
        groups = []
        agents, lines = [], []
        for line in data.decode("utf-8-sig", "replace").splitlines():
            key, _, val = line.partition("#")[0].partition(":")
            key, val = key.strip().lower(), val.strip()
            if key == "sitemap" and val:
                self.sitemaps.append(val)
            elif key == "user-agent":
                if lines:
                    groups.append((agents, lines))
                    agents, lines = [], []
                agents.append(val.lower())
            elif agents and key in ("allow", "disallow", "crawl-delay", "request-rate"):
                lines.append((key, val))
        groups.append((agents, lines))
        agent = _AGENT.lower() if any(_AGENT.lower() in a for a, _ in groups) else "*"
        for agents, lines in groups:
            if agent not in agents:
                continue
            for key, val in lines:
                if key in ("allow", "disallow") and val:
                    self.rules.append((unquote(val), key == "allow"))
                if key == "crawl-delay" and re.fullmatch(r"\d{1,9}(?:\.\d+)?", val):
                    self.delay = max(self.delay, float(val))
                if key == "request-rate" and re.fullmatch(r"[1-9]\d{0,8}/\d{1,9}", val):
                    count, seconds = map(int, val.split("/"))
                    self.delay = max(self.delay, seconds / count)

    def allows(self, target: str) -> bool:
        path = unquote(target)
        return max(((len(rule), allow) for rule, allow in self.rules if _matches(rule, path)),
                   default=(0, True))[1]


@dataclass
class _Reply:
    status: int
    mime: str = ""
    data: bytes = b""
    location: str = ""
    robots: str = ""
    retry_after: str = ""
    collection_pages: str = ""


def _retry_delay(value, now, count):
    """Treat the server's deadline as a minimum, including on repeated 503s."""
    header = str(value or "").strip()
    seconds = 0.0
    try:
        if re.fullmatch(r"[0-9]+", header):
            seconds = float(int(header))
        elif header:
            target = parsedate_to_datetime(header)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            seconds = target.timestamp() - now
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    if seconds > 0:

        floor = 1 if count == 1 else min(3600, 30 * 2 ** min(7, count - 2))
        return max(seconds, floor)
    base = min(3600, 60 * 2 ** min(6, max(0, count - 1)))
    return min(3600, base + random.uniform(0, base / 5))


@dataclass
class _HostPace:
    """One cooldown and one recovery request across all jobs for a host."""

    retry_at: float = 0
    status: int = 0
    count: int = 0
    next_start: float = 0
    generation: int = 0
    testing: bool = False
    successes: int = 0

    def reserve(self, interval):
        if self.testing:
            return 0.2, None
        now = time.monotonic()
        remaining = max(self.retry_at - time.time(), self.next_start - now)
        if remaining > 0:
            return remaining, None
        self.testing = self.retry_at > 0


        recovery_gap = min(10, 2 ** min(4, self.count - 1)) if self.count else 0
        self.next_start = now + max(interval, recovery_gap)
        return 0, self.generation

    def received(self, generation, reply):
        if reply is not None and reply.status in (429, 503):
            now = time.time()


            if generation == self.generation or not self.retry_at or self.testing:
                self.generation += 1
                self.count += 1
                self.successes = 0
                self.testing = False
            until = now + _retry_delay(reply.retry_after, now, self.count)
            if until > self.retry_at:
                self.retry_at = until
                self.status = reply.status
            return
        if generation != self.generation:
            return
        self.testing = False
        self.retry_at = 0
        if self.count and reply is not None and reply.status < 500:
            self.successes += 1
            if self.successes >= 30:
                self.count = self.successes = self.status = 0

    def state(self):
        return self.retry_at, self.status, self.count


_HOSTS = {}
_HOST_LOCK = threading.Lock()


def restore_cooldowns(records):
    """Merge saved wall-clock deadlines without shortening another job's wait."""
    with _HOST_LOCK:
        for host, (deadline, status, count) in records.items():
            if deadline <= 0 or deadline < time.time() - 3600:
                continue
            pace = _HOSTS.setdefault(host.lower().removeprefix("www."), _HostPace())
            if deadline > pace.retry_at:
                pace.retry_at, pace.status = deadline, status
                pace.count = max(1, count, pace.count)
                pace.generation += 1
                pace.testing = False


def _read(response, limit, stop, deadline):
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if encoding not in ("", "identity", "gzip"):
        raise CrawlError("Unsupported HTTP encoding.")
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
    data = bytearray()
    received = 0

    cancel = getattr(stop, "cancel", stop)
    while True:
        if cancel.is_set():
            raise _Stopped()
        if time.monotonic() > deadline:
            raise _TransientDownload("Download timed out.")
        chunk = response.read1(65536, decode_content=False)
        if not chunk:
            break
        received += len(chunk)
        data.extend(inflater.decompress(chunk, limit + 1 - len(data)) if inflater else chunk)
        if max(received, len(data)) > limit:
            raise CrawlError("File exceeds the download size limit.")
    if inflater and not inflater.eof:
        raise _TransientDownload("Incomplete download.")
    return bytes(data)


class _Session:
    def __init__(self, stop, delay, workers=1, speed=None, auto_backoff=False, on_retry=None):
        self.stop, self.delay = stop, max(0.0, delay)
        self.workers = max(1, min(8, int(workers)))
        self.speed = speed
        self.auto_backoff = auto_backoff
        self.on_retry = on_retry
        self.reported = {}
        self.notice_lock = threading.Lock()
        self.owner = threading.get_ident()
        self.primary = None
        self.mapped_pages = set()
        self.landing=None
        self.site = None
        self.suspended = ""
        self.deferred = {}
        self.parallel = self.workers > 1 or speed is not None
        self.closing = threading.Event()
        self.lock = threading.Lock()
        self.clock = threading.Lock()
        self.pools, self.rules, self.blocked = {}, {}, {}
        self.rule_locks = {}
        self.policy_errors = {}
        self.notices = deque()
        self.next_at = 0.0
        self.last_start = 0.0

    def tune(self):


        if self.speed is not None and threading.get_ident() == self.owner:
            workers, delay = self.speed()
            self.workers = max(1, min(8, int(workers)))
            self.delay = max(0.0, float(delay))

    def check(self):
        if self.suspended:
            raise _Suspended(self.suspended)
        gate = getattr(self.stop, "gate", None)
        while gate is not None and not gate.wait(0.1):
            if self.closing.is_set() or self.stop.cancel.is_set():
                raise _Stopped()
        if self.closing.is_set() or getattr(self.stop, "cancel", self.stop).is_set():
            raise _Stopped()

    def check_origin(self, origin):
        with self.lock:
            if self.suspended:
                raise _Suspended(self.suspended)
            if origin in self.deferred:
                raise _Deferred(self.deferred[origin])
            if origin in self.policy_errors:
                raise _RobotsError(self.policy_errors[origin])
            if origin in self.blocked:
                raise CrawlError(self.blocked[origin])

    def deferred_url(self, url):
        parts = urlsplit(url)
        with self.lock:
            return f"{parts.scheme}://{parts.netloc}" in self.deferred

    def notice(self, host, pace):
        if self.on_retry is None:
            return
        with self.notice_lock:
            with _HOST_LOCK:
                state = pace.state()
            if self.reported.get(host, (0, 0, 0)) != state:
                self.reported[host] = state
                self.on_retry(host, *state)

    def paced_start(self, host, minimum):
        """Check both the job's start spacing and the shared host cooldown."""
        with _HOST_LOCK:
            pace = _HOSTS.setdefault(host, _HostPace())
        cancel = getattr(self.stop, "cancel", self.stop)
        while True:
            self.check()
            self.tune()
            with self.clock:
                now = time.monotonic()
                remaining = max(self.next_at, self.last_start + self.delay) - now
                if remaining <= 0:
                    with _HOST_LOCK:
                        remaining, generation = pace.reserve(max(self.delay, minimum))
                    if remaining <= 0:
                        self.last_start = now
                        self.next_at = now + minimum
            self.notice(host, pace)
            if remaining <= 0:
                return pace, generation


            if cancel.wait(min(remaining, 0.2)):
                raise _Stopped()

    def exchange(self, url, kind, origin, minimum):
        host = urlsplit(url).hostname.removeprefix("www.")
        retried = False
        while True:
            if self.auto_backoff:
                pace, generation = self.paced_start(host, minimum)
            else:
                self.throttle(origin, minimum)
            reply = None
            try:
                reply = self.request(url, kind)
            except (_TransientDownload, TimeoutError, ConnectionResetError, ConnectionAbortedError,
                    urllib3.exceptions.TimeoutError, urllib3.exceptions.ProtocolError) as exc:
                if retried or not self.auto_backoff:
                    raise CrawlError(f"Download failed ({exc}).") from exc
            except (OSError, ValueError, zlib.error, urllib3.exceptions.HTTPError) as exc:
                raise CrawlError(f"Download failed ({exc}).") from exc
            finally:
                if self.auto_backoff:
                    with _HOST_LOCK:
                        pace.received(generation, reply)
                    self.notice(host, pace)
            if self.auto_backoff and not retried and (
                    reply is None or reply.status in (408, 502, 504) and not reply.retry_after):
                retried = True
                self.notices.append(f"Temporary connection error on {host}. Retrying once.")
                cancel = getattr(self.stop, "cancel", self.stop)
                if cancel.wait(1.0):
                    raise _Stopped()
                continue
            if not self.auto_backoff or reply.status not in (429, 503):
                return reply

    def throttle(self, origin, minimum):




        while not self.clock.acquire(timeout=0.1):
            self.check()
            self.tune()
        try:
            cancel = getattr(self.stop, "cancel", self.stop)
            while True:
                self.check()
                self.tune()
                self.check_origin(origin)
                now = time.monotonic()
                remaining = max(self.next_at, self.last_start + self.delay) - now
                if remaining <= 0:


                    self.last_start = time.monotonic()
                    self.next_at = self.last_start + minimum
                    return
                pause = min(remaining, 0.1) if self.parallel else remaining
                if cancel.wait(pause):
                    raise _Stopped()
        finally:
            self.clock.release()

    def close(self):
        self.closing.set()
        for pool in self.pools.values():
            pool.close()

    def request(self, url, kind):
        parts = urlsplit(url)
        origin = (parts.scheme, parts.hostname)


        with self.lock:
            pool = self.pools.get(origin)
            temporary = pool is None and len(self.pools) >= 12
            if pool is None:
                pool = _pool(*origin, size=8 if self.parallel else 1)
                if not temporary:
                    self.pools[origin] = pool
        headers = {"Host": parts.netloc, "User-Agent": _AGENT + "/1.0", "Accept-Encoding": "gzip"}
        target = parts.path + ("?" + parts.query if parts.query else "")
        deadline = time.monotonic() + 24
        response = None
        try:
            response = pool.urlopen(
                "GET", target, headers=headers, preload_content=False, redirect=False,
                retries=False, timeout=urllib3.Timeout(connect=5, read=6))
            mime = response.headers.get("Content-Type", "").partition(";")[0].lower().strip()
            result = _Reply(response.status, mime, location=response.headers.get("Location", ""),
                            robots=response.headers.get("X-Robots-Tag", ""),
                            retry_after=response.headers.get("Retry-After", ""),
                            collection_pages=response.headers.get("X-WP-TotalPages", ""))
            if 200 <= response.status < 300:
                if kind == "image" and not _image_type(mime, url):
                    raise CrawlError("Expected an image.")
                limit = _LIMITS["image" if kind == "page" and _direct_image(mime, url) else kind]
                result.data = _read(response, limit, self.stop, deadline)
            return result
        finally:
            if response is not None:
                response.close()
                response.release_conn()
            if temporary:
                pool.close()

    def policy(self, origin, external_asset=False):
        with self.lock:
            guard = self.rule_locks.setdefault(origin, threading.Lock())
        with guard:


            self.check_origin(origin)
            if origin not in self.rules:
                try:
                    _, robots = self.fetch(origin + "/robots.txt", "robots",
                                           external_asset=external_asset)
                except CrawlError as exc:
                    hostname = urlsplit(origin).hostname
                    message = str(exc) if isinstance(exc, _RobotsError) else (
                        f"Cannot check robots.txt for {hostname} ({exc})")
                    with self.lock:
                        self.policy_errors[origin] = message
                    raise _RobotsError(message) from exc
                self.rules[origin] = _Robots(robots.data)
                delay = self.rules[origin].delay
                if 0 < delay <= 1800:
                    with self.clock:
                        self.next_at = max(self.next_at, time.monotonic() + delay)
            return self.rules[origin]

    def fetch(self, url, kind, external=False, external_asset=False):
        original = urlsplit(url)
        seen = set()
        for _ in range(6):
            self.check()
            if url in seen:
                raise CrawlError("Redirect loop.")
            seen.add(url)
            parts = urlsplit(url)
            origin = f"{parts.scheme}://{parts.netloc}"
            if kind != "image" and _account_or_action(parts):
                raise CrawlError("Skipped an account or action link.")
            self.check_origin(origin)
            interval = 0.0
            if kind != "robots":
                asset = (kind == "image" and external and self.site is not None
                         and not _same_site(url, self.site))
                policy = self.policy(origin, external_asset=asset)
                if not policy.allows(url[len(origin):]):
                    raise CrawlError("Disallowed by robots.txt.")
                interval = policy.delay
                if interval > 1800:
                    raise CrawlError("The site's crawl delay exceeds 30 minutes.")
            reply = self.exchange(url, kind, origin, interval)
            if reply.status in (301, 302, 303, 307, 308):
                dest = _join(url, reply.location)
                if not dest:
                    raise CrawlError("Invalid or non-public redirect.")
                target = urlsplit(dest)
                if (kind in ("robots","page") and parts.scheme=="https" and
                        target.hostname != parts.hostname and target.scheme != "https"):
                    if not _same_site(dest, parts.hostname):
                        raise CrawlError("Refusing an insecure cross-host robots.txt redirect." if kind=="robots"
                                         else "Refusing an insecure cross-host redirect.")


                    dest = target._replace(scheme="https").geturl()
                    target = urlsplit(dest)
                if kind != "robots" and not external and not _same_site(dest, original.hostname) and not (kind=="page" and self.landing and original.geturl()==self.landing and target.scheme=="https"):
                    raise CrawlError(f"Redirect leaves this website. Destination {dest}")
                if parts.scheme == "https" and target.scheme != "https":
                    raise CrawlError("Refusing a redirect from HTTPS to HTTP.")


                if kind == "page" and dest in self.mapped_pages:
                    return dest, _Reply(208)
                url = dest
                continue
            if kind == "robots" and reply.status in (404, 410):
                return url, _Reply(200)
            if (kind == "robots" and external_asset and reply.status in (400, 403)
                    and parts.path == "/robots.txt" and not _same_site(url, self.site)):


                self.notices.append(f"{original.hostname} returned HTTP {reply.status} for robots.txt. "
                                    "Checking public image URLs on this host.")
                return url, _Reply(200)
            if reply.status in (429, 503):
                with self.lock:
                    self.blocked[origin] = f"Host paused after HTTP {reply.status}."
                    if self.primary and _same_site(url, self.primary):
                        self.suspended = (f"{parts.hostname} returned HTTP {reply.status}. "
                                          "The scan stopped to respect the site's request limits. "
                                          "Wait before resuming with a longer delay.")
                        raise _Suspended(self.suspended)
                    if self.primary:
                        self.deferred[origin] = f"{parts.hostname} returned HTTP {reply.status}."
                        raise _Deferred(self.deferred[origin])
            if not 200 <= reply.status < 300:
                raise CrawlError(f"HTTP {reply.status}")
            return url, reply
        raise CrawlError("Too many redirects.")


_CSS_URL = re.compile(r"""url\(\s*+['"]?([^'")]{1,8192}+)['"]?\s*+\)""", re.I)
_BACKGROUND = re.compile(r"\bbackground(?:-image)?\s*+:([^;}]{1,16384})", re.I)
_SRCSET = re.compile(r"([^,\s]\S*)(?:\s+\d+(?:\.\d+)?[wx])?")
_MENU = {"header", "nav", "footer"}
_ACTION = re.compile(
    r"/(?:wp-admin|wp-login|log[-_]?in|log[-_]?out|sign[-_]?(?:in|up|out)|inloggen|uitloggen|"
    r"(?:my[-_]?)?account|profile|register|registreren|checkout|cart|basket|winkelwagen|"
    r"add[-_]to[-_]cart|delete|unsubscribe|reset[-_]password)(?:\.php|\.html?)?(?:/|$)", re.I)
_QUERY_ACTION = re.compile(r"(?:^|&)(?:action|logout|add[-_]to[-_]cart|_wpnonce|delete)(?:=|&|$)", re.I)
_ARCHIVE = re.compile(r"/(?:category|categories|categorie|tag|tags|archive|author|taxonomy)(?:/|$)", re.I)


def _account_or_action(parts):
    return _ACTION.search(unquote(parts.path)) or _QUERY_ACTION.search(unquote(parts.query))


def _article_link(url, site):
    p = urlsplit(url)
    if not _same_site(url, site):
        return False
    return not unquote(p.path).lower().endswith(_OTHER + _PHOTO) and not _account_or_action(p)


def _is_archive(url):
    return bool(_ARCHIVE.search(urlsplit(url).path))


def _sitemap_pages(session, source, limit, report, sitemap_images):
    """Read only same-site sitemap files announced in robots.txt, including indexes."""
    parts = urlsplit(source)
    origin = f"{parts.scheme}://{parts.netloc}"
    policy = session.rules.get(origin)
    if not policy or not policy.sitemaps:
        return {}
    normal, archives = deque(), deque()
    queued = set()
    read = 0
    pages = {}

    def enqueue(base, raw, depth=0):
        target = _join(base, raw)
        if not target or target in queued or not _same_site(target, parts.hostname):
            return
        queued.add(target)
        if depth > 8:
            report("skip", f"Sitemap nesting exceeds eight indexes - {target}")
            return
        path = urlsplit(target).path.lower()
        queue = archives if re.search(r"category|taxonom|tag|author", path) else normal
        queue.append((target, depth))

    for location in policy.sitemaps:
        enqueue(origin + "/", location)
    while (normal or archives) and not session.stop.is_set():
        if limit and read >= 6:
            break
        target, depth = (normal or archives).popleft()
        read += 1
        report("status", f"Reading sitemap {target}")
        try:
            actual, result = session.fetch(target, "sitemap")
            data = result.data
            if data.startswith(b"\x1f\x8b"):
                inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
                data = inflater.decompress(data, _LIMITS["sitemap"] + 1)
                if not inflater.eof or len(data) > _LIMITS["sitemap"]:
                    raise CrawlError("Incomplete or oversized sitemap.")
            if b"\x00" in data or b"<!DOCTYPE" in data.upper():
                raise CrawlError("Unsupported sitemap XML.")
            root = ET.fromstring(data)
            kind = root.tag.rsplit("}", 1)[-1]
            if kind not in ("sitemapindex", "urlset"):
                raise CrawlError("Expected a sitemap.")
            for record in root:
                if session.stop.is_set():
                    raise _Stopped()
                loc = record.findtext("{*}loc")
                if not loc:
                    continue
                if kind == "sitemapindex":
                    enqueue(actual, loc, depth + 1)
                else:
                    link = _join(actual, loc)
                    if link and _article_link(link, parts.hostname):
                        pages[link] = _is_archive(link)
                        for item in record.findall("{*}image/{*}loc"):
                            image = _join(actual, item.text or "")
                            if image:
                                sitemap_images.setdefault(link, {})[image] = None
                        if limit and len(pages) >= 2 * limit:
                            return pages
                    elif link and _same_site(link, parts.hostname) and urlsplit(link).path.lower().endswith(_PHOTO):

                        sitemap_images.setdefault(source, {})[link] = None
        except (CrawlError, ET.ParseError, ValueError, LookupError, zlib.error) as exc:
            report("skip", f"Could not read sitemap ({exc}) - {target}")
    return pages


def public_media(session, source, document, report):
    """Only follow an advertised, same-site WordPress media collection."""
    root = document.api_root
    host = urlsplit(source).hostname
    if not root or document.directives.intersection({"nofollow","none","noimageindex"}):
        return
    parts = urlsplit(root)
    if (parts.scheme != "https" or not _same_site(root, host) or parts.query
            or not parts.path.endswith("/wp-json/")):
        return
    try:
        _, index = session.fetch(root, "page")
        if not index.mime.endswith("json"):
            return
        route = json.loads(index.data).get("routes",{}).get("/wp/v2/media",{})
        if "GET" not in route.get("methods",[]):
            return
        number, last, seen = 1, 1, set()
        while number <= last:
            session.check()
            endpoint=(root+"wp/v2/media?media_type=image&per_page=100&page="+str(number)
                      +"&_fields=source_url,link,media_details")
            _, reply = session.fetch(endpoint, "page")
            if not reply.mime.endswith("json"):
                return
            items = json.loads(reply.data)
            if not isinstance(items,list) or not items:
                return
            if number==1:
                last=max(1,int(reply.collection_pages or 1))
            report("status",f"Checking the public image collection ({number:,} of {last:,}).")
            before=len(seen)
            for entry in items:
                if not isinstance(entry,dict):
                    continue
                page=_join(source,entry.get("link") or "")
                if not page or not _article_link(page,host):
                    page=source
                details=entry.get("media_details")
                sizes=details.get("sizes",{}) if isinstance(details,dict) else {}
                variants=[entry]+[v for v in sizes.values() if isinstance(v,dict)] if isinstance(sizes,dict) else [entry]
                for variant in variants:
                    raw=variant.get("source_url")
                    url=_join(source,raw) if isinstance(raw,str) and raw else None
                    if (url and url not in seen and _same_site(url,host)
                            and not _account_or_action(urlsplit(url))):
                        seen.add(url)
                        yield url,page
            if len(seen)==before:
                return
            number+=1
    except (CrawlError,ValueError,TypeError,AttributeError,RecursionError) as exc:
        report("skip",f"Could not finish the public image collection ({exc}) - {root}")


def _page_links(links, mapped, limit):


    main = [url for url, low in links.items() if not low]
    split = max(1, (limit - 1) * 3 // 4) if limit else len(main)
    yield from ((link, False) for link in main[:split])
    yield from ((link, False) for link, low in mapped.items() if not low and link not in links)
    yield from ((link, False) for link in main[split:])
    yield from ((link, True) for link, low in links.items() if low)
    yield from ((link, True) for link, low in mapped.items() if low)


def _stylesheet_images(session, url, cache, report):
    """Cache same-site CSS background URLs so shared themes are fetched once."""
    if url not in cache:
        cache[url] = {}
        try:
            actual, result = session.fetch(url, "stylesheet")
            if result.mime not in ("text/css", "text/plain", ""):
                raise CrawlError("Expected CSS.")
            css = re.sub(r"/\*.*?(?:\*/|\Z)", "", result.data.decode("utf-8", "replace"), flags=re.S)
            for rule in _BACKGROUND.finditer(css):
                for match in _CSS_URL.finditer(rule.group(1)):
                    image = _join(actual, match.group(1))
                    if image and not urlsplit(image).path.lower().endswith(_OTHER):
                        cache[url][image] = None
        except CrawlError as exc:
            report("skip", f"Could not read stylesheet ({exc}) - {url}")
    return cache[url]


class _Discovery(HTMLParser):
    """Only collect URLs explicitly present in page markup. Never execute scripts."""

    def __init__(self, base: str, response: _Reply):
        super().__init__()
        self.base = base
        self.base_set = False
        self.menu_depth = 0
        self.style = False
        self.images, self.alternates, self.links = {}, {}, {}
        self.stylesheets = {}
        self.api_root = None
        self.references = []
        self.directives = set()
        self.robots(response.robots)
        self.feed(response.data.decode("utf-8", "replace"))
        self.close()
        self.images.update(self.alternates)
        self.apply_directives()

    def apply_directives(self):
        if self.directives.intersection({"nofollow", "none"}):
            self.links.clear()
        if "noimageindex" in self.directives:
            self.images.clear()
            self.references.clear()
            self.stylesheets.clear()

    def robots(self, content):
        self.directives.update(re.split(r"[,\s]+", content.lower()))

    def handle_starttag(self, tag, attrs):
        if tag in _MENU:
            self.menu_depth += 1
        if tag == "style":
            self.style = True
        a = {key: value or "" for key, value in attrs}
        rel = a.get("rel", "").lower().split()
        if tag=="link" and "https://api.w.org/" in rel and "nofollow" not in rel:
            self.api_root=_join(self.base,a.get("href",""))
        if tag == "base" and not self.base_set:
            base = _join(self.base, a.get("href", ""))
            if base:
                self.base, self.base_set = base, True
        if tag == "meta":
            name = (a.get("property") or a.get("name", "")).lower()
            if name in ("robots", _AGENT.lower()):
                self.robots(a.get("content", ""))
            if name in ("og:image", "og:image:url", "og:image:secure_url",
                        "twitter:image", "twitter:image:src") or a.get("itemprop") == "image":
                self.image(a.get("content", ""))
        if tag in ("a", "area", "link", "iframe", "frame", "object", "embed") and "nofollow" not in rel:
            key = {"iframe": "src", "frame": "src", "object": "data", "embed": "src"}.get(tag, "href")
            target = _join(self.base, a.get(key, ""))
            if target:
                path = urlsplit(target).path.lower()
                if tag == "link" and "stylesheet" in rel:
                    self.stylesheets[target] = None
                elif (path.endswith(_PHOTO) or a.get("type", "").startswith("image/")
                      or "image_src" in rel or a.get("as") == "image" or "icon" in rel):
                    self.references.append(target)
                    bucket = self.alternates if any("icon" in value for value in rel) else self.images
                    bucket[target] = None
                elif not path.endswith(_OTHER) and (tag != "link" or (
                        a.get("type", "").lower() in ("", "text/html", "application/xhtml+xml") and
                        {"next", "prev", "canonical", "alternate", "first", "last", "up"}.intersection(rel))):
                    low = "tag" in rel or _is_archive(target) or (self.menu_depth > 0 and "next" not in rel)
                    if not low and self.links.get(target):
                        del self.links[target]
                    self.links[target] = low and self.links.get(target, True)
        if tag in ("img", "picture", "source", "image") or a.get("type") == "image":
            for key in ("data-original", "data-src", "data-lazy-src", "data-original-src",
                        "data-lazy", "data-full", "data-zoom-image", "data-large_image", "src"):
                src = a.get(key, "")
                if (tag != "source" or a.get("type", "").startswith("image/")
                        or src.partition("?")[0].lower().endswith(_PHOTO)):
                    self.image(src)
            if tag == "image":
                self.image(a.get("href") or a.get("xlink:href", ""))
            for key in ("data-srcset", "data-lazy-srcset", "srcset"):
                for match in _SRCSET.finditer(a.get(key, "")):
                    self.image(match.group(1).rstrip(","), alternate=True)
        for key in ("data-bg", "data-background", "data-background-image", "style", "poster", "background",
                    "data-image", "data-full-image", "data-large-image", "data-thumb", "data-poster"):
            val = a.get(key)
            if val:
                if key == "style" or "url(" in val.lower():
                    for match in _CSS_URL.finditer(val):
                        self.image(match.group(1))
                else:
                    self.image(val)

    def handle_data(self, data):
        if self.style:
            for rule in _BACKGROUND.finditer(data):
                for match in _CSS_URL.finditer(rule.group(1)):
                    self.image(match.group(1), alternate=True)

    def handle_endtag(self, tag):
        if tag in _MENU:
            self.menu_depth = max(0, self.menu_depth - 1)
        if tag == "style":
            self.style = False

    def image(self, src, alternate=False):
        if src:
            target = _join(self.base, src)
            if target and not urlsplit(target).path.lower().endswith(_OTHER):
                self.references.append(target)
                (self.alternates if alternate else self.images)[target] = None


def _discover(source, reply, use_extra, parser, report):
    if not use_extra:
        return _Discovery(source, reply)
    from parser_extra import enrich, merge_extra, parse_extra
    extra = parser.submit(parse_extra, reply.data, source) if parser else None
    document = _Discovery(source, reply)
    try:
        if extra is None:
            enrich(document, source, reply.data)
        else:
            merge_extra(document, extra.result())
    except Exception as exc:
        report("skip", f"Extra parser could not read this page ({exc}) - {source}")
    document.apply_directives()
    return document


class _Downloads:
    """Keep waiting URLs lightweight and bound concurrent transfers to eight.

    Worker threads fetch bytes only. All result, alias and progress callbacks
    run on the caller, including when a live scan changes its speed.
    """
    def __init__(self, session, external, report, aliases, existing, cached_hashes, load_digests):
        self.session = session
        self.external = external
        self.report = report
        self.aliases = aliases
        self.cached = set(existing or {})
        self.cached.update((existing or {}).values())
        self.hashes = dict(cached_hashes or {})
        self.load_digests = load_digests
        self.cached.update(self.hashes.values())
        self.seen = self.cached.copy()
        self.resolved = set()
        self.notices = set()
        self.count = 0
        self.waiting = deque()
        self.active = {}
        self.pool = (ThreadPoolExecutor(max_workers=8, thread_name_prefix="FrameScout-photo")
                     if session.parallel else None)

    def close(self):
        self.session.closing.set()
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def notices_pending(self):
        while self.session.notices:
            self.report("status", self.session.notices.popleft())

    def consume(self, requested, page, fetch):
        try:
            resolved, reply = fetch()
            self.notices_pending()
            self.session.check()
            self.resolved.add(resolved)
            self.seen.add(resolved)
            if not reply.data or not _image_type(reply.mime, resolved):
                raise CrawlError("Expected an image.")
            digest = hashlib.sha256(reply.data).digest()
            if digest not in self.hashes and self.load_digests is not None:


                self.hashes.update(self.load_digests(len(reply.data)))
                self.session.check()
            if digest in self.hashes:
                if self.aliases is not None:
                    self.aliases(requested, self.hashes[digest])
                    if resolved not in (requested, self.hashes[digest]):
                        self.aliases(resolved, self.hashes[digest])
                self.report("skip", f"Duplicate image - {requested}")
                self.report("image_done", requested)
            else:
                self.hashes[digest] = resolved
                yield ImageItem(reply.data, resolved, page, requested)
        except _Deferred as exc:
            if str(exc) not in self.notices:
                self.notices.add(str(exc))
                self.report("status", f"{exc} Saving these requests for later and continuing other hosts.")
        except CrawlError as exc:


            self.session.check()
            self.notices_pending()
            if isinstance(exc, _RobotsError) and str(exc) in self.notices:
                self.report("skip_silent", str(exc))
            else:
                if isinstance(exc, _RobotsError):
                    self.notices.add(str(exc))
                self.report("skip", f"{exc} - {requested}")
            self.report("image_done", requested)

    def started(self, photo, page):
        self.count += 1
        self.report("image_source", page)
        self.report("image", photo)

    def add(self, photo, page, direct=None):
        self.seen.add(photo)


        self.report("image_total", str(self.count + len(self.waiting) + 1))
        if self.pool is not None and direct is None:
            self.waiting.append((photo, page))
            return
        self.started(photo, page)
        if direct:
            path, reply = direct
            yield from self.consume(path, page, lambda: (photo, reply))
        else:
            yield from self.consume(photo, page, lambda: self.session.fetch(photo, "image", self.external))

    def fill(self, slots):
        while self.waiting and len(self.active) < slots:
            self.session.check()
            photo, page = self.waiting.popleft()
            if photo in self.resolved:

                self.report("image_merged", photo)
                self.report("image_total", str(self.count + len(self.waiting)))
                continue
            if self.session.deferred_url(photo):


                self.count += 1
                continue
            self.started(photo, page)
            future = self.pool.submit(self.session.fetch, photo, "image", self.external)
            self.active[future] = (photo, page)

    def pump(self, drain=False):
        """Process up to a batch per page, or drain remaining work at the end."""
        completed = 0
        while self.waiting or self.active:
            self.session.check()
            self.session.tune()
            workers = self.session.workers
            background = not drain and workers > 1

            slots = workers - 1 if background else workers
            self.fill(slots)
            if not self.active:
                break
            ready = next((f for f in self.active if f.done()), None)
            if background and len(self.active) <= slots and (ready is None or completed >= slots):
                return
            if ready is None:
                wait(self.active, timeout=0.1, return_when=FIRST_COMPLETED)
                continue
            photo, page = self.active.pop(ready)
            self.fill(slots)
            yield from self.consume(photo, page, ready.result)
            del ready
            completed += 1
        if drain and self.session.deferred:
            self.session.check()
            message = next(iter(self.session.deferred.values()))
            raise CrawlError(f"{message} Other available downloads finished. "
                             "Wait before resuming the remaining images.")


def crawl(url: str, *, max_pages: int, max_images: int, external_images: bool, delay: float,
          stop: threading.Event, report: Callable[[str, str], None],
          use_sitemap: bool = False,
          graph: Callable[[str, list[str], list[str]], None] | None = None,
          aliases: Callable[[str, str], None] | None = None,
          workers: int = 1, use_extra_parser: bool = False,
          existing: dict[str, str] | None = None, cached_hashes: dict[bytes, str] | None = None,
          speed: Callable[[], tuple[int, float]] | None = None,
          prioritize: Callable[[Iterable[str]], Iterable[str]] | None = None,
          checkpoint=None, suspend_on_limit: bool = False,
          load_digests: Callable[[int], dict[bytes, str]] | None = None,
          auto_backoff: bool = False, on_retry: Callable[[str, float, int, int], None] | None = None
          ) -> Iterator[ImageItem]:
    """Walk HTML links in breadth-first order, emitting unique photos as they arrive.

    A zero limit leaves that dimension uncapped. Positive limits count attempts,
    including failed requests. The graph callback receives actual page links
    and in-scope image references before download deduplication. The aliases
    callback links duplicate image URLs to the first copy's resolved URL.
    """
    start = normalize_url(url)
    if max_pages < 0 or max_images < 0:
        raise ValueError("Search limits cannot be negative.")
    session = _Session(stop, delay, workers, speed, auto_backoff, on_retry)
    session.site = urlsplit(start).hostname
    if checkpoint is not None or suspend_on_limit:
        session.primary = urlsplit(start).hostname
    if checkpoint is not None:
        session.parallel = True
    downloads = _Downloads(session, external_images, report, aliases, existing, cached_hashes, load_digests)
    parser = (ThreadPoolExecutor(max_workers=1, thread_name_prefix="FrameScout-parser")
              if session.parallel and use_extra_parser else None)
    pages, menus = deque([(start, None)]), deque()
    scheduled = {start}
    extra_canonicals = 0
    visited = set()
    stylesheets, sitemap_images = {}, {}
    page_count = 0
    page_limit = external_skipped = False
    site = None
    try:
        if checkpoint is not None and checkpoint.has_history():


            site = urlsplit(start).hostname
            pages.clear()
            page_count, visited, pending, sitemap_images = checkpoint.pages()
            session.mapped_pages.update(u for u, in checkpoint.db.execute(
                "SELECT actual FROM page_queue WHERE state=1 AND actual IS NOT NULL"))
            scheduled.update(visited)
            for link, parent, low in pending:
                if link not in visited and _same_site(link, site):
                    scheduled.add(link)
                    (menus if low else pages).append((link, parent))


            extra_canonicals = len(scheduled) - checkpoint.db.execute(
                "SELECT COUNT(*) FROM page_queue").fetchone()[0]
            report("discovered", str(len(scheduled) - extra_canonicals))
            downloads.count, finished = checkpoint.images()
            downloads.seen.update(finished)
            if max_images and downloads.count >= max_images:
                report("mapping_done", "1")
                report("status", f"Image limit reached ({max_images}).")
                return
            for photo, parent in checkpoint.pending_images():
                session.check()
                if photo in downloads.seen:
                    continue
                if not external_images and not _same_site(photo, site):
                    continue
                downloads.seen.add(photo)
                downloads.waiting.append((photo, parent))
                if max_images and downloads.count + len(downloads.waiting) >= max_images:
                    report("image_total", str(max_images))
                    report("mapping_done", "1")
                    yield from downloads.pump(drain=True)
                    if downloads.count >= max_images:
                        report("status", f"Image limit reached ({max_images}).")
                        return
                    report("mapping_done", "0")
            report("image_total", str(downloads.count + len(downloads.waiting)))
            if external_images and not max_images and not max_pages:
                from offsite import supplement
                yield from supplement(session,downloads,checkpoint,site,report,use_extra_parser,parser)
        while (pages or menus) and not stop.is_set():
            if max_pages and page_count >= max_pages:
                page_limit = True
                break
            yield from downloads.pump()
            path, parent = (pages or menus).popleft()
            if path in visited or path in downloads.seen:
                if checkpoint is not None:
                    checkpoint.omit_page(path)
                    report("page_merged",path)
                continue
            visited.add(path)
            page_count += 1
            report("page", path)
            additions = []
            try:
                session.landing=start if page_count==1 and path==start and auto_backoff and not urlsplit(start).path.strip("/") else None
                source, reply = session.fetch(path, "page")
                if session.landing and source!=path:
                    site=session.site=session.primary=urlsplit(source).hostname
                    report("landing",source)
                session.landing=None
                if source != path and source in session.mapped_pages:
                    if checkpoint is not None:
                        checkpoint.failed_page(path,"Redirect to a mapped page",source)
                        report("page_redirects",path)
                    report("skip", f"Redirected to a visited page - {path}")
                    continue
                visited.add(source)
                site = site or urlsplit(source).hostname
                direct = _direct_image(reply.mime, source)
                if direct:
                    images = [source]
                    references, links = [source], {}
                    source_page = parent or source
                elif reply.mime in ("", "text/html", "application/xhtml+xml"):
                    document = _discover(source, reply, use_extra_parser, parser, report)
                    if page_count == 1 and not document.images and not document.links:
                        shell = reply.data[:65536].lower()
                        if b"<script" in shell and (
                                b"your request is being verified" in shell
                                or b"verify you are human" in shell
                                or b"checking your browser" in shell):
                            raise _Suspended("The site returned a browser verification screen. "
                                             "No photos were available for comparison. "
                                             "This search requires a publicly accessible page.")
                    images = document.images
                    source_page = source
                    references = document.references
                    links = {link: low for link, low in document.links.items()
                             if link not in (path, source) and _article_link(link, site)}
                    mapped = {}
                    if (use_sitemap and page_count == 1 and max_pages != 1
                            and not document.directives.intersection({"nofollow", "none"})):
                        mapped = _sitemap_pages(session, source, max_pages, report, sitemap_images)
                        if not max_pages and not max_images and document.api_root:
                            for media_url, _ in public_media(session,source,document,report):
                                sitemap_images.setdefault(source,{})[media_url]=None
                    if "noimageindex" not in document.directives:
                        for key in (path, source):
                            extra = sitemap_images.pop(key, {})
                            images.update(extra)
                            references.extend(extra)
                        if not max_pages:
                            for sheet in document.stylesheets:
                                if _same_site(sheet, site):
                                    extra = _stylesheet_images(session, sheet, stylesheets, report)
                                    images.update(extra)
                                    references.extend(extra)
                    for link, low in _page_links(links, mapped, max_pages):
                        if link in scheduled or link in visited:
                            continue


                        queue = menus if low and max_pages else pages
                        if max_pages and page_count + len(queue) >= max_pages:
                            page_limit = True
                            break
                        scheduled.add(link)
                        queue.append((link, source))
                        if checkpoint is not None:
                            additions.append((link, source, queue is menus))
                else:
                    raise CrawlError(f"Expected a web page, received {reply.mime}.")
            except (CrawlError, ValueError, AssertionError) as exc:
                session.check()
                report("skip", f"{exc} - {path}")
                if page_count == 1:
                    raise CrawlError(f"Could not read the starting page. {exc}") from exc
                if checkpoint is not None:
                    checkpoint.failed_page(path,str(exc))
                    report("page_failed",path)
                continue
            session.mapped_pages.add(source)
            candidates = prioritize(images) if prioritize is not None else images
            if checkpoint is not None:
                candidates = list(candidates)


                checkpoint.stage(path, source, additions, sitemap_images if page_count == 1 else {},
                                 [(photo, source_page) for photo in candidates
                                  if photo not in downloads.seen and (external_images or _same_site(photo, site))])
            if graph is not None:
                report("discovered", str(len(scheduled) - extra_canonicals))
                graph(source, list(links), [item for item in references if external_images or _same_site(item, site)])
            if downloads.cached and any(photo in downloads.cached for photo in images):
                report("reused", source_page)
            for photo in candidates:
                if stop.is_set():
                    return
                if photo in downloads.seen:
                    continue
                if not external_images and not _same_site(photo, site):
                    external_skipped = True
                    continue
                yield from downloads.add(photo, source_page, (path, reply) if direct else None)
                if max_images and downloads.count + len(downloads.waiting) >= max_images:
                    report("mapping_done", "1")
                    yield from downloads.pump(drain=True)
                    if downloads.count >= max_images:
                        report("status", f"Image limit reached ({max_images}).")
                        return


                    report("mapping_done", "0")
        if not stop.is_set():
            report("mapping_done", "1")
        yield from downloads.pump(drain=True)
        if page_limit and not stop.is_set():
            report("status", f"Page limit reached ({max_pages}).")
        if external_skipped and not stop.is_set():
            report("status", "Some images were hosted on other domains and excluded.")
    except _Suspended as exc:
        raise CrawlError(str(exc)) from exc
    except _Stopped:
        return
    finally:
        downloads.close()
        if parser:
            parser.shutdown(wait=True, cancel_futures=True)
        session.close()
