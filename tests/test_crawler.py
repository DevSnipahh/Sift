import gzip
import io
import socket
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


def html(contents, robots=""):
    return c._Reply(200, "text/html", contents.encode(), robots=robots)


def jpeg(contents):
    return c._Reply(200, "image/jpeg", contents)


def rules(contents):
    return c._Reply(200, "text/plain", contents.encode())


class CrawlerTest(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.events = []
        self.stop = threading.Event()
        self.routes = {}

    def fake_request(self, url, kind):
        self.requests.append((kind, url))
        if kind == "robots" and url not in self.routes:
            return c._Reply(404)
        if url not in self.routes:
            self.fail(f"Unexpected access to {url} ({kind})")
        val = self.routes[url]
        if isinstance(val, Exception):
            raise val
        return val

    def run_scan(self, url=SITE, max_pages=10, max_images=20, external=False, sitemap=False,
                 graph=None, aliases=None):
        with patch.object(c._Session, "request", self.fake_request):
            return list(c.crawl(url, max_pages=max_pages, max_images=max_images,
                                external_images=external, delay=0, stop=self.stop, use_sitemap=sitemap,
                                graph=graph, aliases=aliases,
                                report=lambda *args: self.events.append(args)))

    def test_walk(self):
        self.routes = {
            SITE: html('''<base href="/gallery/">
            <a href="./page2">2</a><a href="/page3">3</a>
            <a href="./page2#anything">duplicate</a>
            <a href="/do-not-follow" rel="nofollow">skip</a>
            <a href="https://else.example/">external</a>
            <a href="/index.pdf">pdf</a>
            <img src="first.jpg" data-src="first.jpg">
            <img src="data:image/jpeg;base64,xxx" data-lazy-src="/second.jpg">
            <source srcset="/tiny.jpg 320w, /big.jpg 2x">
            <div style="background-image:url('bg.jpg')"></div>
            <meta property="og:image" content="//gallery.example/cover.jpg">
            <a href="/full.jpg?suffix=720x">Click</a>
            <img src="https://cdn.example/external.jpg">
            '''),
            SITE + "gallery/page2": html('<img src="first.jpg"><a href="/">home</a><a href="/page4">4</a>'),
            SITE + "page3": html('<img src="/duplicate.jpg"><a href="/page4">4</a>'),
            SITE + "page4": html('<img data-original="/last.jpg">'),
            SITE + "duplicate.jpg": jpeg(b"gallery/first.jpg"),
        }
        names = ["gallery/first.jpg", "second.jpg", "gallery/bg.jpg", "cover.jpg",
                 "full.jpg?suffix=720x", "tiny.jpg", "big.jpg", "last.jpg"]
        self.routes.update({SITE + k: jpeg(k.encode()) for k in names})
        results = self.run_scan()
        self.assertEqual([x.url for x in results], [SITE + x for x in names])
        self.assertEqual(results[-1].page_url, SITE + "page4")
        self.assertEqual([x for k,x in self.requests if k == "page"],
                         [SITE, SITE + "gallery/page2", SITE + "page3", SITE + "page4"])
        self.assertEqual(sum(k == "skip" for k, _ in self.events), 1)
        self.assertTrue(any("excluded" in v for k,v in self.events if k == "status"))

    def test_limits(self):
        self.routes = {
            SITE: html('<img src="/first.jpg"><img src="/second.jpg"><a href="page2">2</a>'),
            SITE + "first.jpg": c._Reply(403),
            SITE + "second.jpg": jpeg(b"valid"),
        }
        self.assertEqual(self.run_scan(max_pages=1, max_images=1), [])
        self.assertEqual(len([k for k, _ in self.events if k == "image"]), 1)
        self.assertTrue(any("Image limit" in v for k,v in self.events if k == "status"))
        self.assertEqual(len(self.run_scan(max_pages=1)), 1)
        self.assertTrue(any("Page limit" in v for k,v in self.events if k == "status"))

    def test_graph_breadth_first_and_tracking(self):
        www = "https://www.gallery.example/"
        self.routes = {
            SITE: html('''<header><a href="/news">N</a></header><a href="/?fbclid=1">self</a>
                     <a href="/album?page=3&utm_source=myfriend">album</a>
                     <a href="/album?utm_campaign=promo&page=3#top">same album</a>
                     <img src="/photo.jpg?utm_medium=tag"><img src="/photo.jpg">
                     <a href="https://else.example/">offsite</a>'''),
            SITE+"album?page=3": html(f'''<img src="/photo.jpg"><a href="/">home</a>
                        <a href="/album?page=3&amp;gclid=123">self</a>
                        <iframe src="{www}embedded"></iframe>'''),
            SITE+"news": html('<a href="/story">story</a><a href="/?replytocom=20">reply</a>'),
            SITE+"story": html('<a href="/album?page=3&amp;utm_id=test">album again</a>'),
            www+"embedded": html(f'<img src="/footer.svg"><a href="{SITE}story">story</a>'),
            SITE+"photo.jpg": jpeg(b"photo"),
            www+"footer.svg": c._Reply(200,"image/svg+xml",b"<svg/>"),
        }
        graph = {}
        def capture(url, links, photos):
            if url == SITE:
                self.assertFalse(any(k == "image" for k,v in self.requests))
            graph[url] = (links, photos)
        got = self.run_scan(max_pages=0, max_images=0, graph=capture)
        self.assertEqual(list(graph), [SITE, SITE+"album?page=3", SITE+"news", www+"embedded", SITE+"story"])
        self.assertEqual(graph[SITE], ([SITE+"news", SITE+"album?page=3"], [SITE+"photo.jpg"]*2))
        self.assertEqual(graph[SITE+"album?page=3"], ([SITE, www+"embedded"], [SITE+"photo.jpg"]))
        self.assertEqual(graph[SITE+"story"], ([SITE+"album?page=3"], []))
        self.assertEqual([x.url for x in got], [SITE+"photo.jpg", www+"footer.svg"])
        self.assertEqual(sum(k=="image" for k,v in self.requests), 2)

    def test_zeros_are_independent(self):
        self.routes = {
            SITE: html('<a href="/page2">2</a><img src="/1.jpg"><img src="/2.jpg">'),
            SITE+"1.jpg": jpeg(b"a"),
            SITE+"2.jpg": jpeg(b"b"),
            SITE+"page2": html('<a href="/page3">3</a><img src="/3.jpg">'),
            SITE+"3.jpg": jpeg(b"c"),
        }
        self.assertEqual(len(self.run_scan(max_pages=1,max_images=0)), 2)
        graph = []
        self.assertEqual(len(self.run_scan(max_pages=0,max_images=3,graph=lambda *args: graph.append(args))), 3)
        self.assertEqual([row[0] for row in graph], [SITE, SITE+"page2"])
        self.assertEqual(graph[-1][1], [SITE+"page3"])
        with self.assertRaises(ValueError):
            self.run_scan(max_pages=-1)
        with self.assertRaises(ValueError):
            self.run_scan(max_images=-1)

    def test_graph_many_pages(self):
        count = 156
        for i in range(count):
            nxt = str(i+1) if i+1 < count else ""
            self.routes[SITE+(str(i) if i else "")] = html(
                f'<a href="/{nxt}?utm_content={i}">next</a><img src="/img-{i}.webp">')
            self.routes[SITE+f"img-{i}.webp"] = jpeg(str(i).encode())
        graph = []
        got = self.run_scan(max_pages=0,max_images=0,graph=lambda *args: graph.append(args))
        self.assertEqual(len(got), count)
        self.assertEqual(len(graph), count)
        self.assertEqual(graph[-1][1], [SITE])

    def test_aliases_and_resolved_sources(self):
        self.routes = {
            SITE: html('<img src="redirect.jpg"><img src="copy.png"><img src="actual.jpg">'),
            SITE+"redirect.jpg": c._Reply(301, location="/actual.jpg"),
            SITE+"actual.jpg": jpeg(b"picture"),
            SITE+"copy.png": jpeg(b"picture"),
        }
        aliases = []
        got = self.run_scan(aliases=lambda *args: aliases.append(args))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].requested_url, SITE+"redirect.jpg")
        self.assertEqual(got[0].url, SITE+"actual.jpg")
        self.assertEqual(aliases, [(SITE+"copy.png", SITE+"actual.jpg")])

    def test_formats_and_css(self):
        formats = ["jpg","jpeg","gif","png","apng","webp","avif","heif","heic",
                   "tiff","tif","bmp","ico","svg","jxl","jp2","psd","mpo","sgi","svgz"]
        stylesheet = '<link rel="stylesheet" href="/styles/theme.css">'
        self.routes = {
            SITE: html("".join(f'<a href="/item.{f}">photo</a>' for f in formats) +
                       stylesheet + '<a href="/archive">archive</a>'),
            SITE+"archive": html(stylesheet+'<link rel="stylesheet" href="https://else.example/theme.css">'),
            SITE+"styles/theme.css": c._Reply(200,"text/css",b'''
                     /* body {background: url('/unused.jpg')} */
                     .hero { background: white url("../hero.webp") no-repeat }
                     @font-face {src: url("font.woff2")}'''),
            SITE+"hero.webp": jpeg(b"css"),
            **{SITE+f"item.{f}": c._Reply(200,"application/octet-stream",f.encode()) for f in formats},
        }
        self.routes[SITE+"item.svgz"] = c._Reply(200,"application/gzip",b"svgz")
        graph = {}
        got = self.run_scan(max_pages=0,max_images=0,graph=lambda url,l,p:graph.update({url:p}))
        self.assertEqual([x.data for x in got], [f.encode() for f in formats]+[b"css"])
        self.assertEqual(graph[SITE+"archive"], [SITE+"hero.webp"])
        self.assertEqual(sum(k=="stylesheet" for k,x in self.requests), 1)

    def test_direct_image_redirect(self):
        self.routes = {
            SITE+"image": c._Reply(302,location="/item.svgz"),
            SITE+"item.svgz": c._Reply(200,"application/x-gzip",gzip.compress(b"<svg/>")),
        }
        got = self.run_scan(url=SITE+"image")
        self.assertEqual(got[0].requested_url, SITE+"image")
        self.assertEqual(got[0].url, SITE+"item.svgz")

    def test_many_sitemaps_and_image_metadata(self):
        www = "https://www.gallery.example/"
        self.routes = {
            SITE+"robots.txt": rules("Sitemap: /index.xml"),
            SITE+"index.xml": c._Reply(200,"application/xml",b'''<sitemapindex>
                <sitemap><loc>/list.xml</loc></sitemap>
                <sitemap><loc>/index.xml?utm_medium=email</loc></sitemap></sitemapindex>'''),
            SITE+"list.xml": c._Reply(200,"application/xml",("<sitemapindex>" +
                "".join(f"<sitemap><loc>{www}part{i}.xml</loc></sitemap>" for i in range(10)) +
                "</sitemapindex>").encode()),
            SITE: html(""),
        }
        for i in range(10):
            self.routes[www+f"part{i}.xml"] = c._Reply(200,"application/xml",f'''
            <urlset xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
            <url><loc>{SITE}article{i}</loc>
            <image:image><image:loc>{SITE}pic{i}.jpg</image:loc></image:image></url></urlset>'''.encode())
            self.routes[SITE+f"article{i}"] = html("")
            self.routes[SITE+f"pic{i}.jpg"] = jpeg(str(i).encode())
        graph = {}
        got = self.run_scan(max_pages=0,max_images=0,sitemap=True,graph=lambda url,l,p:graph.update({url:(l,p)}))
        self.assertEqual(len(graph),11)
        self.assertEqual(graph[SITE],([],[]))
        self.assertEqual(graph[SITE+"article9"],([],[SITE+"pic9.jpg"]))
        self.assertEqual(len(got),10)
        self.assertEqual(sum(k=="sitemap" for k,x in self.requests),12)

    def test_priority_and_actions(self):
        self.routes = {
            SITE: html('''<header><nav><a href="/news">N</a></nav></header>
                <a href="/category/story">cat</a>
                <a href="/login">login</a><a href="/logout?foo">logout</a>
                <a href="/wp-login.php">sign in</a><a href="/inloggen/">inloggen</a>
                <a href="/store?add-to-cart=123">cart</a><a href="/?action=logout">exit</a>
                <a href="/story">story</a><footer><a href="/about">about</a></footer>'''),
            SITE+"story": html('<a href="/story2">next</a>'),
            SITE+"story2": html(""),
            SITE+"news": html(""),
            SITE+"category/story": html(""),
            SITE+"about": html(""),
        }
        self.run_scan()
        self.assertEqual([x.removeprefix(SITE) for k,x in self.requests if k=="page"],
                         ["", "story", "story2", "news", "category/story", "about"])

    def test_styles_and_media_link(self):
        self.routes = {
            SITE: html('''<style>.hero{background-image:url("banner.jpg")}</style>
                          <a href="/export?id=42">view photo</a>
                          <source src="/fallback.png"><source src="/film.mp4">
                          <script>const text = '<img src="/fake.jpg">'</script>'''),
            SITE+"banner.jpg": jpeg(b"hero"),
            SITE+"fallback.png": jpeg(b"fallback"),
            SITE+"export?id=42": jpeg(b"export"),
        }
        got = self.run_scan()
        self.assertEqual([i.data for i in got], [b"fallback", b"hero", b"export"])
        self.assertEqual({i.page_url for i in got}, {SITE})

    def test_interrupted_delay(self):
        self.routes[SITE+"robots.txt"] = rules("User-agent: *\nCrawl-delay: 2\n")
        session = c._Session(self.stop, 0)
        with patch.object(c._Session, "request", self.fake_request), \
             patch.object(self.stop, "wait", side_effect=[False, True]) as waited, \
             self.assertRaises(c._Stopped):
            session.fetch(SITE, "page")
        self.assertGreater(waited.call_args.args[0], 1)

    def test_rate_limit(self):
        self.routes = {
            SITE: html('<img src="first.jpg"><img src="second.jpg"><a href="next"></a>'),
            SITE + "first.jpg": c._Reply(429),
        }
        self.assertEqual(self.run_scan(), [])
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(any("429" in v for k,v in self.events if k == "skip"))

    def test_sitemap(self):
        xml = b'''<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://gallery.example/story1</loc></url>
        <url><loc>https://other.example/photo</loc></url>
        <url><loc>https://gallery.example/inloggen</loc></url>
        <url><loc>https://gallery.example/older</loc></url>
        </urlset>'''
        self.routes = {
            SITE+"robots.txt": rules("Sitemap: /sitemap.xml\nSitemap: https://other.example/map.xml\n"),
            SITE: html("".join(f'<a href="/story{i}">{i}</a>' for i in range(1,5))),
            SITE+"sitemap.xml": c._Reply(200,"application/xml",b'''<sitemapindex>
                <sitemap><loc>/sitemap.xml</loc></sitemap>
                <sitemap><loc>/category-sitemap.xml</loc></sitemap>
                <sitemap><loc>/post-sitemap.xml.gz</loc></sitemap>
                <sitemap><loc>http://127.0.0.1/</loc></sitemap>
                </sitemapindex>'''),
            SITE+"post-sitemap.xml.gz": c._Reply(200,"application/gzip",gzip.compress(xml)),
            SITE+"category-sitemap.xml": c._Reply(200,"application/xml",b"<urlset/>"),
            SITE+"older": html('<img src="/old.jpg">'),
            SITE+"old.jpg": jpeg(b"old"),
            **{SITE+f"story{i}": html("") for i in range(1,5)},
        }
        self.assertEqual(self.run_scan(max_pages=4), [])
        self.assertFalse(any(k=="sitemap" for k,x in self.requests))
        self.requests.clear()
        self.assertEqual([i.data for i in self.run_scan(max_pages=4, sitemap=True)], [b"old"])
        self.assertEqual([x.removeprefix(SITE) for k,x in self.requests if k=="page"],
                         ["", "story1", "story2", "older"])
        self.assertEqual([x.removeprefix(SITE) for k,x in self.requests if k=="sitemap"],
                         ["sitemap.xml", "post-sitemap.xml.gz", "category-sitemap.xml"])

    def test_sitemap_bounded_and_robots(self):
        self.routes = {
            SITE+"robots.txt": rules("User-agent: *\nDisallow: /map0.xml\n"+
                                     "\n".join(f"Sitemap: /map{i}.xml" for i in range(9))),
            SITE: html('<a href="ok">page</a>'),
            SITE+"ok": html('<img src="photo.jpg">'),
            SITE+"photo.jpg": jpeg(b"ok"),
            SITE+"map1.xml": c._Reply(200, "application/xml", b'<!DOCTYPE urlset><urlset/>'),
            **{SITE+f"map{i}.xml": c._Reply(200, "application/xml", b"<urlset/>") for i in range(2,6)}
        }
        self.assertEqual([i.data for i in self.run_scan(sitemap=True)], [b"ok"])
        self.assertEqual(sum(k=="sitemap" for k,x in self.requests), 5)
        self.assertEqual(sum(k=="skip" for k,x in self.events), 2)

    def test_cdn_opt_in(self):
        self.routes = {
            SITE: html(f'<img src="{CDN}photo.jpg"><a href="{CDN}more/">external page</a>'),
            CDN + "photo.jpg": jpeg(b"cdn"),
        }
        self.assertEqual(self.run_scan(), [])
        self.assertEqual(self.requests, [("robots", SITE+"robots.txt"), ("page", SITE)])
        self.assertEqual(self.run_scan(external=True), [c.ImageItem(b"cdn", CDN+"photo.jpg", SITE)])
        self.assertIn(("robots", CDN+"robots.txt"), self.requests)

    def test_redirects(self):
        start = "https://www.gallery.example/"
        self.routes = {
            start: c._Reply(301, location=SITE),
            SITE: html('<img src="/photo"><img src="/other"><a href="more">more</a>'),
            SITE + "photo": c._Reply(302, location=CDN + "photo.jpg"),
            SITE + "other": c._Reply(302, location="http://127.0.0.1/secret"),
            SITE + "more": c._Reply(302, location=CDN+"more"),
            CDN + "photo.jpg": jpeg(b"cdn"),
        }
        self.assertEqual(self.run_scan(start), [])
        self.assertEqual(self.run_scan(start, external=True), [c.ImageItem(b"cdn", CDN+"photo.jpg", SITE)])

    def test_rules_and_x_robots(self):
        self.routes = {
            SITE + "robots.txt": rules("User-agent: *\nDisallow: /hidden\nDisallow: /*.gif$\nAllow: /hidden/photo\n"),
            SITE: html('<img src="hidden/other.jpg"><img src="/hidden/photo.jpg"><img src="/p.gif"><a href="/next">N</a><a href="/hidden">H</a>'),
            SITE+"hidden/photo.jpg": jpeg(b"ok"),
            SITE+"next": html('<a href="/nope">no</a><img src="/nope.jpg">', "nofollow, noimageindex"),
        }
        self.assertEqual([i.data for i in self.run_scan()], [b"ok"])
        self.assertEqual(sum(k == "skip" for k,_ in self.events), 3)
        self.assertEqual(sum(k == "robots" for k,_ in self.requests), 1)

    def test_start_exceptions(self):
        for result in (rules("User-agent: FrameScout\nDisallow: /"), c._Reply(403),
                       c._Reply(503), TimeoutError()):
            with self.subTest(result=result):
                self.routes[SITE+"robots.txt"] = result
                with self.assertRaisesRegex(c.CrawlError, "starting page"):
                    self.run_scan()
        self.assertFalse(any(k == "page" for k,_ in self.requests))

    def test_stopped(self):
        self.stop.set()
        self.assertEqual(self.run_scan(), [])
        self.assertEqual(self.requests, [])
        self.stop.clear()
        self.routes[SITE] = html('<img src="image"><a href="next"></a>')
        self.routes[SITE+"image"] = jpeg(b"a")
        with patch.object(c._Session, "request", self.fake_request):
            items = c.crawl(SITE, max_pages=20, max_images=20, external_images=False,
                            delay=0, stop=self.stop, report=lambda *args: None)
            self.assertEqual(next(items).data, b"a")
            self.stop.set()
            self.assertEqual(list(items), [])

    def test_normalize(self):
        self.assertEqual(c.normalize_url(" ExaMPle.COM/a b?q=x#abc "), "https://example.com/a%20b?q=x")
        self.assertEqual(c.normalize_url("//example.com:443"), "https://example.com/")
        self.assertEqual(c.normalize_url("http://example.com:80/x"), "http://example.com/x")
        for url in ("file:///a", "foo bar", "foo:bar", "ftp://example.com/test", "http://user:pass@example.com/",
                    "localhost", "http://127.0.0.1", "http://[::1]/", "http://[fc00::1]",
                    "http://169.254.169.254", "http://10.12.13.14", "http://172.26.3.2",
                    "http://[::ffff:127.0.0.1]", "http://224.0.0.2", "https://foo.org:8080/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                c.normalize_url(url)

    def test_pin(self):
        rows = [(socket.AF_INET, 1, 0, "", ("8.8.8.8", 443))]
        with patch.object(c.socket, "getaddrinfo", return_value=rows), \
             patch.object(c.urllib3, "HTTPSConnectionPool") as pool:
            c._pool("https", "example.org")
            pool.assert_called_once_with("8.8.8.8", server_hostname="example.org", cert_reqs="CERT_REQUIRED",
                                         ssl_context=c._trusted_context())
            self.assertEqual(c._trusted_context().verify_mode,c.ssl.CERT_REQUIRED)
            rows.append((socket.AF_INET, 1, 0, "", ("192.168.10.1", 443)))
            with self.assertRaises(c.CrawlError):
                c._pool("https", "example.org")

    def test_stream(self):
        for content in [b"test", b"a"*10_000_000]:
            response = c.urllib3.response.HTTPResponse(
                body=io.BytesIO(gzip.compress(content)), status=200, preload_content=False,
                headers={"Content-Encoding": "gzip"})
            if len(content) > 1024:
                with self.assertRaises(c.CrawlError):
                    c._read(response, 1024, self.stop, time.monotonic()+1)
            else:
                self.assertEqual(c._read(response, 1024, self.stop, time.monotonic()+1), content)


if __name__ == "__main__":
    unittest.main()
