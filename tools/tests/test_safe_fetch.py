"""The fetcher against a fake network."""
import sys
import unittest
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import safe_fetch as sf  # noqa: E402


class Response:
    encoding = "utf-8"

    def __init__(self, status=200, body=b"ok", headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]


def fetcher(routes, address="93.184.216.34", hosts=("ok.example",)):
    calls, sleeps = [], []

    class Session:
        trust_env = True

        def get(self, url, **kw):
            assert kw["allow_redirects"] is False and kw["stream"] is True and "verify" not in kw
            assert self.trust_env is False
            calls.append(url)
            if url.endswith("/robots.txt"):
                return routes.get(url, Response(404))
            r = routes[url]
            r = r.pop(0) if isinstance(r, list) else r
            if isinstance(r, Exception):
                raise r
            return r

        def close(self):
            pass

    f = sf.Fetcher(hosts, Session, lambda h, p: [(0, 0, 0, "", (address, p))], sleeps.append, lambda: 0.0)
    return f, calls, sleeps


PAGE = "https://ok.example/p"


class SafeFetch(unittest.TestCase):
    def test_reads_an_allowed_page(self):
        self.assertEqual("ok", fetcher({PAGE: Response()})[0].get(PAGE))

    def test_rejects_urls_before_any_request(self):
        f, calls, _ = fetcher({})
        for url in ("http://ok.example/", "https://other.example/", "https://u:p@ok.example/",
                    "https://ok.example:8443/", "file:///etc/passwd", "https://ok.example.evil.com/"):
            with self.assertRaises(sf.Blocked, msg=url):
                f.get(url)
        self.assertEqual([], calls)

    def test_rejects_private_and_metadata_addresses(self):
        for address in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "fd00::1"):
            f, calls, _ = fetcher({}, address)
            with self.assertRaises(sf.Blocked, msg=address):
                f.get(PAGE)
            self.assertEqual([], calls)

    def test_redirects_are_checked_one_by_one(self):
        f, calls, _ = fetcher({PAGE: Response(302, headers={"Location": "https://169.254.169.254/latest"})})
        with self.assertRaises(sf.Blocked):
            f.get(PAGE)
        self.assertNotIn("https://169.254.169.254/latest", calls)
        f, _, _ = fetcher({PAGE: Response(302, headers={"Location": "/p"})})
        with self.assertRaises(sf.Blocked):
            f.get(PAGE)

    def test_size_limit(self):
        for r in (Response(body=b"x" * (sf.MAX_BYTES + 1)),
                  Response(headers={"Content-Length": str(sf.MAX_BYTES + 1)})):
            with self.assertRaises(sf.Blocked):
                fetcher({PAGE: r})[0].get(PAGE)

    def test_refusals_are_final(self):
        for r in (Response(403), Response(body=b"<title>Just a moment</title>")):
            f, calls, _ = fetcher({PAGE: r})
            with self.assertRaises(sf.Blocked):
                f.get(PAGE)
            self.assertEqual(1, calls.count(PAGE))

    def test_backoff_then_success_and_bounded_failure(self):
        f, calls, sleeps = fetcher({PAGE: [Response(503), Response(429, headers={"Retry-After": "9"}), Response()]})
        self.assertEqual("ok", f.get(PAGE))
        self.assertIn(9, sleeps)
        f, calls, _ = fetcher({PAGE: Response(503)})
        with self.assertRaises(sf.FetchError):
            f.get(PAGE)
        self.assertEqual(sf.ATTEMPTS, calls.count(PAGE))
        f, calls, _ = fetcher({PAGE: Response(429, headers={"Retry-After": "3600"})})
        with self.assertRaises(sf.FetchError):
            f.get(PAGE)
        self.assertEqual(1, calls.count(PAGE))

    def test_bad_certificate_is_not_retried(self):
        f, calls, _ = fetcher({PAGE: requests.exceptions.SSLError("bad")})
        with self.assertRaises(sf.FetchError):
            f.get(PAGE)
        self.assertEqual(1, calls.count("https://ok.example/robots.txt") + calls.count(PAGE) - 1)

    def test_robots(self):
        robots = "https://ok.example/robots.txt"
        for answer in (Response(body=b"User-agent: *\nDisallow: /p"), Response(403)):
            f, calls, _ = fetcher({robots: answer, PAGE: Response()})
            with self.assertRaises(sf.Blocked):
                f.get(PAGE)
            self.assertNotIn(PAGE, calls)

    def test_crawl_delay_is_honoured(self):
        robots = "https://ok.example/robots.txt"
        f, _, sleeps = fetcher({robots: Response(body=b"User-agent: *\nAllow: /\nCrawl-delay: 10"), PAGE: Response()})
        f.get(PAGE)
        self.assertIn(10.0, sleeps)

    def test_the_client_names_itself_and_nothing_else(self):
        self.assertTrue(sf.USER_AGENT.startswith(sf.AGENT))
        for browser in ("Mozilla", "Chrome", "Safari"):
            self.assertNotIn(browser, sf.USER_AGENT)

    def test_every_request_and_retry_is_counted(self):
        f, calls, _ = fetcher({PAGE: [Response(503), Response()]})
        f.get(PAGE)
        self.assertEqual(len(calls), sum(f.requests.values()))
        self.assertEqual(1, sum(f.retries.values()))

    def test_a_redirect_to_an_unlisted_host_is_never_requested(self):
        f, calls, _ = fetcher({PAGE: Response(302, headers={"Location": "https://www.vail.example/x"})})
        with self.assertRaises(sf.Blocked):
            f.get(PAGE)
        self.assertFalse([u for u in calls if "vail" in u])

    def test_empty_body_is_a_failure(self):
        with self.assertRaises(sf.FetchError):
            fetcher({PAGE: Response(body=b"  ")})[0].get(PAGE)


if __name__ == "__main__":
    unittest.main()
