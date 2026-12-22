"""Canned request timing, concurrency, callback and live-cache regressions."""
import hashlib
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawler as c


SITE = "https://gallery.example/"
CDN = "https://cdn.example/"


def html(contents):
    return c._Reply(200, "text/html", contents.encode())


def images(n):
    return "".join(f'<img src="/photo{i}.jpg">' for i in range(n))


class Parallel(unittest.TestCase):
    def setUp(self):
        self.control = threading.Event()
        self.lock = threading.Lock()
        self.starts = []
        self.events = []
        self.graph = []
        self.aliases = []
        self.active = self.peak = 0
        self.latency = 0.02
        self.owner = threading.get_ident()
        self.routes = {SITE:html(images(12))}

    def request(self, url, kind):
        with self.lock:
            self.starts.append((time.monotonic(), kind, url))
            self.active += 1
            self.peak = max(self.active,self.peak)
        try:
            if kind == "image":
                time.sleep(self.latency)
            if url in self.routes:
                val = self.routes[url]
                return val() if callable(val) else val
            if kind == "robots":
                return c._Reply(404)
            if kind == "image":
                return c._Reply(200,"image/jpeg",url.encode())
            raise AssertionError(f"Unexpected URL {url}")
        finally:
            with self.lock:
                self.active -= 1

    def callback(self, items):
        def append(*args):
            self.assertEqual(self.owner, threading.get_ident())
            items.append(args)
        return append

    def scan(self, workers=4, max_pages=0, max_images=0, external=False, delay=0, **kwargs):
        self.owner = threading.get_ident()
        with patch.object(c._Session,"request",self.request):
            return list(c.crawl(SITE, max_pages=max_pages, max_images=max_images, delay=delay,
                                workers=workers, stop=self.control, external_images=external,
                                graph=self.callback(self.graph), aliases=self.callback(self.aliases),
                                report=self.callback(self.events), **kwargs))

    def test_limit_and_shared_start_rate(self):
        self.latency = .09
        got = self.scan(delay=.015,max_images=7)
        self.assertEqual(len(got),7)
        self.assertGreater(self.peak,1)
        self.assertLessEqual(self.peak,4)
        self.assertEqual(self.active,0)
        times = [t for t,k,url in self.starts]
        self.assertEqual(len(times),9)
        self.assertGreaterEqual(min(b-a for a,b in zip(times,times[1:])),.013)
        self.assertEqual(self.events[-1],("status","Image limit reached (7)."))

    def test_parallel_page_progress_and_worker_bound(self):
        self.routes[SITE] = html(images(42)+'<a href="next">Next</a>')
        self.routes[SITE+"next"] = html('<img src="photo1.jpg"><a href="last">Last</a>')
        self.routes[SITE+"last"] = html('<img src="extra.jpg">')
        got = self.scan()
        self.assertEqual(len(got),43)
        self.assertEqual(len(self.graph),3)
        visits = [url for _,_,url in self.starts]
        self.assertLess(visits.index(SITE+"last"),visits.index(SITE+"photo41.jpg"))
        self.assertLessEqual(self.peak,4)
        self.assertEqual(self.active,0)

    def test_page_and_download_are_simultaneous(self):
        image_ready, page_ready = threading.Event(), threading.Event()
        def image():
            image_ready.set()
            self.assertTrue(page_ready.wait(2))
            return c._Reply(200,"image/jpeg",b"bytes")
        def page():
            page_ready.set()
            self.assertTrue(image_ready.wait(2))
            return html("")
        self.routes = {SITE:html('<img src="photo"><a href="other">other</a>'),
                       SITE+"photo":image, SITE+"other":page}
        self.assertEqual(len(self.scan(workers=2)),1)
        self.assertEqual(self.peak,2)

    def test_early_generator_close_cleans_up(self):
        with patch.object(c._Session,"request",self.request):
            stream = c.crawl(SITE, max_pages=0, max_images=0, delay=.01, workers=4,
                             stop=self.control, external_images=False,
                             report=self.callback(self.events))
            next(stream)
            stream.close()
        self.assertEqual(self.active,0)
        self.assertLess(sum(k=="image" for _,k,u in self.starts),12)

    def test_extra_parser_and_scope(self):
        self.routes[SITE] = html('''<script type="application/ld+json">
            {"@type":"Article","image":"hidden.jpg"}</script>
            <a href="/none">none</a><a href="/more">more</a>''')
        self.routes[SITE+"more"] = html('''<div data-gallery='["/new.jpg", "https://else.example/ext.jpg"]'></div>''')
        self.routes[SITE+"none"] = html('''<meta name="robots" content="noimageindex,nofollow">
            <div data-gallery='["/secret.jpg"]'></div><a href="/private">private</a>''')
        for workers in (1,4):
            with self.subTest(workers=workers):
                got = self.scan(use_extra_parser=True,workers=workers)
                self.assertEqual({i.url for i in got},{SITE+"hidden.jpg", SITE+"new.jpg"})

    def test_saved_urls_hash_alias_and_prioritize(self):
        self.routes[SITE] = html('''<img src="saved.jpg"><img src="redirect.jpg">
            <img src="alias.jpg"><img src="new-300x200.jpg"><img src="new.jpg">''')
        self.routes[SITE+"alias.jpg"] = c._Reply(200,"image/jpeg",b"saved")
        known = {SITE+"redirect.jpg":SITE+"saved.jpg"}
        hashes = {hashlib.sha256(b"saved").digest():SITE+"saved.jpg"}

        def selective(urls):
            self.assertEqual(threading.get_ident(),self.owner)
            return [x for x in urls if "300x200" not in x]

        got = self.scan(existing=known,cached_hashes=hashes,prioritize=selective)
        self.assertEqual([i.url for i in got],[SITE+"new.jpg"])
        self.assertIn(("reused",SITE),self.events)
        self.assertEqual(self.aliases,[(SITE+"alias.jpg",SITE+"saved.jpg")])
        self.assertEqual(len(self.graph[0][2]),5)
        self.assertEqual({u for _,k,u in self.starts if k=="image"},{SITE+"alias.jpg",SITE+"new.jpg"})

    def test_throttle_respects_new_limits(self):
        self.latency=.05
        def speed():
            self.assertEqual(self.owner,threading.get_ident())
            reports = sum(k=="image" for k,m in self.events)
            return (1,0) if reports<2 else (4,.008)
        got=self.scan(workers=1,speed=speed)
        self.assertEqual(len(got),12)
        self.assertGreater(self.peak,1)
        self.assertLessEqual(self.peak,4)
        times = [t for t,k,u in self.starts if k=="image"]
        self.assertGreaterEqual(times[1]-times[0],.045)
        self.assertGreaterEqual(min(b-a for a,b in zip(times[3:],times[4:])),.006)

    def test_robots_and_shared_cdn(self):
        self.routes[SITE] = html("".join(f'<img src="{CDN}{i}.jpg">' for i in range(8)))
        self.routes[CDN+"robots.txt"] = c._Reply(200,"text/plain",
               b"User-agent: *\nDisallow: /0.jpg\nCrawl-delay: 0.025\n")
        got=self.scan(external=True)
        self.assertEqual(len(got),7)
        times=[t for t,k,u in self.starts if u.startswith(CDN)]
        self.assertEqual(len(times),8)
        self.assertGreaterEqual(min(b-a for a,b in zip(times,times[1:])),.023)

    def test_blocked_while_workers_wait(self):
        self.latency=0
        for status in (429,503):
            self.starts.clear()
            self.routes[SITE+"photo0.jpg"] = c._Reply(status)
            self.assertEqual(self.scan(delay=.025),[])
            self.assertEqual(sum(k=="image" for _,k,u in self.starts),1)
            self.assertTrue(any(str(status) in msg for k,msg in self.events if k=="skip"))

    def test_stop_interrupts_waiting_workers(self):
        def cancel():
            self.control.set()
            return c._Reply(200,"image/jpeg",b"x")
        self.routes[SITE+"photo0.jpg"] = cancel
        self.assertEqual(self.scan(delay=.04),[])
        self.assertEqual(self.active,0)
        self.assertLess(sum(k=="image" for _,k,u in self.starts),4)


if __name__ == "__main__":
    unittest.main()
