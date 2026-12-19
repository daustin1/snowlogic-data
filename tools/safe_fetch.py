"""The only way the collector reaches the network.

HTTPS to allowlisted hosts that resolve to public addresses, redirects checked one by one,
robots.txt honoured, bounded size, time, retries and per-host rate. A refusal is final: nothing
here imitates a browser or works around a block.
"""
from __future__ import annotations

import ipaddress
import re
import collections
import socket
import threading
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

AGENT = "SnowLogicCollector"
USER_AGENT = f"{AGENT}/1.0"  # plain product name: some hosts drop "Mozilla/5.0 (compatible; ...)"
MAX_BYTES = 3_000_000          # after decompression
MAX_REDIRECTS = 5
ATTEMPTS = 3
TIMEOUT = (6, 15)              # connect, read
DEADLINE = 30                  # one response, seconds
MIN_INTERVAL = 1.0             # between requests to one host
MAX_CRAWL_DELAY = 30           # a robots.txt Crawl-delay is honoured up to this
MAX_RETRY_AFTER = 30
RETRY_STATUS = (429, 500, 502, 503, 504)

# Refusals that arrive as a short page, sometimes with status 200.
CHALLENGE = re.compile(r"<title>\s*(?:Access Denied|403 Forbidden|Just a moment)|system cannot process your request"
                       r"|cf-chl|challenge-platform|px-captcha", re.I)


class FetchError(Exception):
    """The page could not be read."""


class Blocked(FetchError):
    """The site, or our own rules, said no."""


def is_challenge(html: str) -> bool:
    return len(html) < 8000 and CHALLENGE.search(html) is not None


class Fetcher:
    def __init__(self, hosts, session_factory=requests.Session, resolver=socket.getaddrinfo,
                 sleep=time.sleep, clock=time.monotonic, limits=None):
        self.hosts = frozenset(h.lower() for h in hosts)
        self.limits = dict(limits or {})  # host -> response cap, where MAX_BYTES is too small
        self.session_factory, self.resolver, self.sleep, self.clock = session_factory, resolver, sleep, clock
        self.requests: collections.Counter = collections.Counter()  # by host, robots.txt and retries included
        self.retries: collections.Counter = collections.Counter()
        self._guard = threading.Lock()
        self._locks: dict = {}
        self._last: dict = {}
        self._robots: dict = {}
        self._delay: dict = {}

    def check(self, url: str) -> str:
        """The host, if this URL may be requested at all."""
        try:
            o = urlsplit(url)
            port = o.port
        except ValueError:
            raise Blocked("unreadable URL")
        host = (o.hostname or "").lower()
        if o.scheme != "https" or o.username or o.password or port not in (None, 443):
            raise Blocked(f"not a plain https URL: {url[:80]}")
        if host not in self.hosts:
            raise Blocked(f"host not allowlisted: {host}")
        try:
            addresses = [ipaddress.ip_address(a[4][0]) for a in self.resolver(host, 443)]
        except (OSError, ValueError) as e:
            raise FetchError(f"cannot resolve {host}: {type(e).__name__}")
        if not addresses or not all(a.is_global and not a.is_multicast for a in addresses):
            raise Blocked(f"{host} resolves to a non-public address")
        return host

    def _once(self, url: str, host: str):
        """One request, rate limited per host. Returns (status, headers, text)."""
        with self._guard:
            lock = self._locks.setdefault(host, threading.Lock())
        with lock:
            interval = self._delay.get(host, MIN_INTERVAL)
            wait = self._last.get(host, -interval) + interval - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.requests[host] += 1
            session = self.session_factory()
            session.trust_env = False  # no proxies, .netrc or CA overrides from the environment
            try:
                with session.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT,
                                 allow_redirects=False, stream=True) as r:
                    length, cap = r.headers.get("Content-Length", ""), self.limits.get(host, MAX_BYTES)
                    if length.isdigit() and int(length) > cap:
                        raise Blocked("response too large")
                    body, began = bytearray(), self.clock()
                    for chunk in r.iter_content(16384):
                        body += chunk
                        if len(body) > cap:
                            raise Blocked("response too large")
                        if self.clock() - began > DEADLINE:
                            raise FetchError("response too slow")
                    try:
                        text = body.decode(r.encoding or "utf-8", "replace")
                    except LookupError:
                        text = body.decode("utf-8", "replace")
                    return r.status_code, r.headers, text
            finally:
                self._last[host] = self.clock()
                session.close()

    def _request(self, url: str, host: str):
        """[_once] with backoff for dropped connections, 429 and 5xx."""
        for attempt in range(ATTEMPTS):
            delay = 2 ** (attempt + 1)
            try:
                status, headers, text = self._once(url, host)
                if status not in RETRY_STATUS:
                    return status, headers, text
                after = headers.get("Retry-After", "")
                if after:
                    if not after.isdigit() or int(after) > MAX_RETRY_AFTER:
                        raise FetchError(f"HTTP {status}, asked to come back later")
                    delay = max(delay, int(after))
                error = FetchError(f"HTTP {status}")
            except requests.exceptions.SSLError:
                raise FetchError("TLS certificate or handshake failed")  # never retried or relaxed
            except (requests.Timeout, requests.ConnectionError) as e:
                error = FetchError(type(e).__name__)
            except requests.RequestException as e:
                raise FetchError(type(e).__name__)
            if attempt < ATTEMPTS - 1:
                self.retries[host] += 1
                self.sleep(delay)
        raise error

    def _robots_for(self, url: str, host: str) -> RobotFileParser:
        if host not in self._robots:
            status, _, text = self._follow(f"https://{host}/robots.txt", robots=False)
            parser = RobotFileParser()
            if status == 200:
                parser.parse(text.splitlines())
            elif status in (404, 410):
                parser.parse([])
            else:  # refused or broken: treat as "no"
                parser.parse(["User-agent: *", "Disallow: /"])
            self._robots[host] = parser
            asked = parser.crawl_delay(AGENT)
            if asked:
                self._delay[host] = max(MIN_INTERVAL, min(float(asked), MAX_CRAWL_DELAY))
        return self._robots[host]

    def _follow(self, url: str, robots: bool):
        for _ in range(MAX_REDIRECTS + 1):
            host = self.check(url)
            if robots and not self._robots_for(url, host).can_fetch(AGENT, url):
                raise Blocked("disallowed by robots.txt")
            status, headers, text = self._request(url, host)
            if status not in (301, 302, 303, 307, 308):
                return status, headers, text
            url = urljoin(url, headers.get("Location", ""))
        raise Blocked("too many redirects")

    def get(self, url: str) -> str:
        status, _, text = self._follow(url, robots=True)
        if status == 403 or is_challenge(text):
            raise Blocked(f"HTTP {status} or bot check")
        if status != 200:
            raise FetchError(f"HTTP {status}")
        if not text.strip():
            raise FetchError("empty response")
        return text
