"""Offline tests for complementary metadata and HTML discovery."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import crawler
from parser_extra import enrich, merge_extra, parse_extra


SITE = "https://album.example/"


def parse(markup, robots=""):
    data = markup.encode()
    document = crawler._Discovery(SITE, crawler._Reply(200, "text/html", data, robots=robots))
    enrich(document, SITE, data)
    return document


class ExtraParserTests(unittest.TestCase):
    def test_lazy_embedded_players_do_not_enter_photo_queue(self):
        doc=parse('<iframe data-lazy-src="https://maps.example/maps/embed?pb=1"></iframe>'
                  '<iframe data-lazy-src="https://video.example/post/embed/"></iframe>'
                  '<iframe data-lazy-src="/gallery"></iframe>'
                  '<video poster="cover.jpg" data-lazy-src="/play"><source data-lazy-src="/stream"></video>'
                  '<img data-lazy-src="/render?id=31"><embed data-lazy-src="/poster.webp">'
                  '<iframe type="image/png" data-lazy-src="/icon"></iframe>')
        self.assertEqual(list(doc.links),[SITE+"gallery"])
        self.assertEqual(set(doc.images),{SITE+"cover.jpg",SITE+"render?id=31",SITE+"poster.webp",SITE+"icon"})

    def test_share_widget_article_is_not_an_image(self):
        doc=parse('<span data-full-url="/blog/article"></span>'
                  '<a href="/blog/article">Visit</a><img data-full-url="/photos/render?id=34">'
                  '<div data-full-url="/gallery/large.jpg"></div>')
        self.assertIn(SITE+"blog/article",doc.links)
        self.assertNotIn(SITE+"blog/article",doc.images)
        self.assertIn(SITE+"photos/render?id=34",doc.images)
        self.assertIn(SITE+"gallery/large.jpg",doc.images)

    def test_json_and_no_script_execution(self):
        doc = parse(r"""
            <script type="application/ld+json">
              {"@graph": [
                {"@type": "Article", "url": "/post", "image": ["a.jpg", {"url":"x.webp"}]},
                {"@type": "ImageObject", "contentUrl": "https:\/\/album.example\/original?id=3"},
                {"@type": "VideoObject", "contentUrl": "movie.mp4", "thumbnailUrl":"preview.png"},
                {"@type": "Organization", "sameAs": "https://other.example"}
              ]}
            </script>
            <script type="application/json">
              {"props":{"featured_image":{"src":"/featured.jpg"}, "unrelated":"unrelated.jpg"}}
            </script>
            <script type="application/json">invalid JSON</script>
            <script>const text = '<img src="fiction.jpg">';</script>
            <div data-gallery='[{"src":"one.avif"}, {"url":"two.jpg"}]'></div>
        """)
        self.assertEqual(list(doc.links), [SITE + "post"])
        self.assertEqual(list(doc.images), [
            SITE + file for file in ("a.jpg", "x.webp", "original?id=3", "preview.png",
                                     "featured.jpg", "one.avif", "two.jpg")])

    def test_gallery_and_escaped_fallback(self):
        doc = parse("""
            <base href="/gallery/">
            <div data-pswp-src="original.jpg"></div>
            <noscript>&lt;img src=&quot;hidden.png&quot;&gt;</noscript>
            <amp-img src="amp.jpeg"></amp-img>
            <link rel="preload" as="image" imagesrcset="a.avif 1x,b.webp 2x">
            <div data-bgset="abc.jpg,def.jpg"></div>
            <img data-orig-file="full.jpg">
            <span data-lazy-background="url('background.webp')"></span>
            <div data-href="../album/next"></div>
            <figure data-url="large.webp"></figure>
        """)
        self.assertEqual(set(doc.images), {
            SITE+"gallery/"+f for f in ("original.jpg", "hidden.png", "amp.jpeg",
                                        "a.avif", "b.webp", "abc.jpg", "def.jpg",
                                        "full.jpg", "background.webp", "large.webp")})
        self.assertEqual(list(doc.links), [SITE + "album/next"])

    def test_scope_and_rel(self):
        doc = parse("""
            <a rel="nofollow" data-pswp-src="/no-photo.jpg" href="do-not-index"></a>
            <div data-url="/account/"></div><article data-href="/news/"></article>
            <div data-link="//other.example/news"></div>
            <figure data-link="/cart/"></figure>
            <figure data-link="/?action=logout"></figure>
            <div data-src="javascript:invalid"></div>
            <div data-pswp-src="http://127.0.0.1/local.jpg"></div>
            <img data-echo="//cdn.example/image.jpg">
        """)
        self.assertEqual(list(doc.links), [SITE+"news/"])

        self.assertEqual(list(doc.images), ["https://cdn.example/image.jpg"])

    def test_meta_and_header_directives(self):
        body = """
            <img src="/included.jpg"><a href="/news/">News</a>
            <img data-echo="extra.jpg"><div data-href="/another/"></div>
        """
        for directive in ("nofollow", "none"):
            self.assertFalse(parse(body, directive).links)
            self.assertFalse(parse(f'<meta name="robots" content="{directive}">' + body).links)
        self.assertFalse(parse(body, "noimageindex").images)
        self.assertFalse(parse('<meta name="FrameScout" content="NOIMAGEINDEX">' + body).references)
        self.assertEqual(len(parse(body, "noimageindex").links), 2)

    def test_parallel_merge_preserves_primary_occurrences(self):
        source = b"""
            <img src="/one.jpg"><img src="/one.jpg">
            <img data-echo="/one.jpg?utm_source=x">
            <article data-href="/story"></article>
            <img data-retina="/two.jpg">
        """
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(parse_extra, source, SITE)
            doc = crawler._Discovery(SITE, crawler._Reply(200, "text/html", source))
            merge_extra(doc, future.result())
            merge_extra(doc, future.result())
        self.assertEqual(list(doc.images), [SITE+"one.jpg", SITE+"two.jpg"])
        self.assertEqual(doc.references, [SITE+"one.jpg", SITE+"one.jpg", SITE+"two.jpg"])
        self.assertEqual(list(doc.links), [SITE+"story"])


if __name__ == "__main__":
    unittest.main()
