"""Crash-safe job checkpoints, using only the offline gallery fixtures."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
QA = Path(tempfile.gettempdir())
sys.path.insert(0, str(ROOT))

import crawler
import engine


HOME = "https://gallery.example/"


def html(contents):
    return crawler._Reply(200, "text/html", contents.encode())


def jpg(name):
    from io import BytesIO
    from PIL import Image
    buf=BytesIO()
    width=96+64*["coffee","camera","rocket","portrait","chelsea"].index(name)
    Image.new("RGB",(width,96), (sum(map(ord,name))%255,len(name)*12,22)).save(buf,"JPEG")
    return crawler._Reply(200,"image/jpeg",buf.getvalue())


class Persistence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=QA)))
        self.enterContext(patch.object(crawler._Session, "request", self.request))
        self.enterContext(patch.object(crawler.socket, "getaddrinfo", side_effect=AssertionError("Offline only")))
        self.routes = {HOME+"robots.txt":crawler._Reply(404)}
        self.visits = []
        self.settings = dict(url=HOME,max_pages=0,max_images=0,workers=1,delay=.015,
                             external_images=False,use_sitemap=True,use_extra_parser=False)

    def request(self,url,kind):
        self.visits.append((kind,url))
        route = self.routes[url]
        return route() if callable(route) else route

    def job(self):
        job = engine.Job(self.settings,None,root=self.root)
        self.assertIsNone(job.temp)
        self.assertEqual(job.key,self.root.name)
        self.assertFalse(job.active())
        return job

    def finish(self,job,phase="complete"):
        job.thread.join(timeout=10)
        status = job.snapshot()
        self.assertFalse(status["running"],status)
        self.assertEqual(status["phase"],phase,status)
        return status

    def test_http_success_with_browser_verification(self):
        self.routes[HOME]=html("<title>One moment</title><script></script>"
                               "Please wait while your request is being verified...")
        job=self.job()
        job.start()
        halted=self.finish(job,"failed")
        self.assertIn("verification screen",halted["error"])
        self.assertEqual(halted["requests"],0)
        self.assertEqual(halted["pages"],0)

    def test_primary_429_then_resume_without_skip_storm(self):
        self.routes.update({
            HOME:html('<img src="good.jpg"><img src="broken.jpg"><img src="blocked.jpg">'
                      '<img src="other.jpg"><img src="extra.jpg">'),
            HOME+"good.jpg":jpg("coffee"),
            HOME+"broken.jpg":crawler._Reply(404),
            HOME+"blocked.jpg":crawler._Reply(429),
            HOME+"other.jpg":jpg("rocket"),
        })
        self.settings["max_images"]=4
        job = self.job()
        job.start()
        halted = self.finish(job,"failed")
        self.assertIn("429",halted["error"])
        self.assertEqual(halted["skipped"],1)
        self.assertEqual(halted["photos"],1)
        self.assertNotIn(("image",HOME+"other.jpg"),self.visits)
        self.routes[HOME+"blocked.jpg"] = jpg("portrait")
        self.visits.clear()
        resumed = self.job()

        resumed.restore(dict(halted,photos=0,bytes=0,pages=0),halted["log"])
        self.assertEqual(self.visits,[])
        self.assertEqual(resumed.snapshot()["image_done"],2)
        self.assertEqual(resumed.snapshot()["image_remaining"],2)
        self.assertEqual(resumed.snapshot()["pages"],1)
        with patch.object(engine.hashlib,"file_digest",side_effect=AssertionError("No second hashing pass")):
            resumed.start(resume=True)
            final = self.finish(resumed)
        self.assertEqual(final["image_done"],4)
        self.assertEqual(final["requests"],4)
        self.assertEqual(final["photos"],3)
        self.assertEqual(final["image_remaining"],0)
        self.assertEqual([url for kind,url in self.visits if kind!="robots"],
                         [HOME+"blocked.jpg",HOME+"other.jpg"])

    def test_resume_frontier_including_sitemap_photos(self):
        self.routes.update({
            HOME+"robots.txt":crawler._Reply(200,"text/plain",b"Sitemap: /map.xml"),
            HOME+"map.xml": crawler._Reply(200,"application/xml",b'''<urlset>
                 <url><loc>/from-map</loc><image><loc>/only.jpg</loc></image></url></urlset>'''),
            HOME:html('<a href="/news">news</a>'),
            HOME+"news":crawler._Reply(503),
            HOME+"from-map":html("article"),
            HOME+"only.jpg":jpg("coffee")
        })
        job = self.job()
        job.start()
        halted = self.finish(job,"failed")
        self.assertIn("503",halted["error"])
        self.routes[HOME+"news"]=html('<a href="/more">more</a>')
        self.routes[HOME+"more"]=html("")
        self.visits.clear()
        resumed=self.job()
        resumed.restore({},[])
        resumed.start(resume=True)
        status=self.finish(resumed)
        self.assertEqual(status["pages"],4)
        self.assertEqual(status["photos"],1)
        self.assertNotIn(("page",HOME),self.visits)
        self.assertNotIn(("sitemap",HOME+"map.xml"),self.visits)
        self.assertIn(("image",HOME+"only.jpg"),self.visits)
        self.assertIn(("page",HOME+"more"),self.visits)
        self.visits.clear()
        finished=self.job()
        finished.start(resume=True)
        self.assertEqual(self.finish(finished)["image_done"],1)
        self.assertEqual(self.visits,[])

    def test_external_throttle_leaves_only_that_host_pending(self):
        cdn = "https://cdn.example/"
        self.settings["external_images"] = True
        self.routes.update({
            HOME:html(f'<img src="{cdn}one.jpg"><img src="{cdn}two.jpg">'
                      '<img src="local.jpg"><a href="gallery">more</a>'),
            HOME+"gallery":html(f'<img src="{cdn}three.jpg"><img src="next.jpg">'),
            HOME+"local.jpg":jpg("camera"),
            HOME+"next.jpg":jpg("coffee"),
            cdn+"robots.txt":crawler._Reply(404),
            cdn+"one.jpg":crawler._Reply(429),
        })
        job=self.job()
        job.start()
        stopped=self.finish(job,"failed")
        self.assertIn("429",stopped["error"])
        self.assertEqual(stopped["photos"],2)
        self.assertEqual(stopped["skipped"],0)
        self.assertEqual(stopped["image_remaining"],3)
        self.assertNotIn(("image",cdn+"two.jpg"),self.visits)
        self.assertNotIn(("image",cdn+"three.jpg"),self.visits)
        self.routes.update({cdn+"one.jpg":jpg("rocket"),cdn+"two.jpg":jpg("portrait"),
                            cdn+"three.jpg":jpg("chelsea")})
        self.visits.clear()
        resumed=self.job()
        resumed.restore(stopped,[])
        resumed.start(resume=True)
        status=self.finish(resumed)
        self.assertEqual(status["photos"],5)
        self.assertEqual(status["image_done"],5)
        self.assertEqual(status["image_remaining"],0)
        self.assertTrue(all(u.startswith(cdn) for k,u in self.visits))

    def test_old_graph_migration_no_remap_and_new_import(self):
        saved = HOME+"saved.jpg"
        pending = HOME+"new.jpg"
        duplicate = HOME+"copy.jpg"
        original = jpg("coffee")
        (self.root/"1.jpg").write_bytes(original.data)
        (self.root/"1.thumb").write_bytes(original.data)
        with closing(sqlite3.connect(self.root/"index.sqlite")) as db, db:
            db.executescript(engine.SCHEMA)
            db.execute("INSERT INTO pages(url,links,images) VALUES(?,?,?)",
                       (HOME,json.dumps([HOME+"not-mapped"]),json.dumps([saved,pending,duplicate])))
            db.execute("INSERT INTO photos(url,page,ext,bytes) VALUES(?,?,?,?)",
                       (saved,HOME,"jpg",len(original.data)))
            db.execute("INSERT INTO aliases VALUES(?,?)",(saved,saved))
        self.routes[pending] = jpg("rocket")
        self.routes[duplicate] = original
        migrated = self.job()
        migrated.restore({"mapping_done":True,"requests":126097},["checkpoint"])
        self.assertEqual(migrated.snapshot()["image_remaining"],2)
        self.assertEqual(migrated.snapshot()["bytes"],len(original.data))
        migrated.start(resume=True)
        state = self.finish(migrated)
        self.assertEqual(state["photos"],2)
        self.assertEqual(state["image_done"],3)
        self.assertFalse(any(kind=="page" for kind,url in self.visits))
        with closing(migrated.connection()) as db, db:
            db.execute("INSERT INTO pages(url,links,images) VALUES(?,?,?)",
                       (HOME+"later","[]",json.dumps([HOME+"later.jpg"])))
        self.routes[HOME+"later.jpg"] = jpg("camera")
        self.visits.clear()
        other = self.job()
        other.restore(state,[])
        self.assertEqual(other.snapshot()["image_remaining"],1)
        other.start(resume=True)
        result=self.finish(other)
        self.assertEqual(result["photos"],3)
        self.assertEqual(result["image_done"],4)
        self.assertEqual([url for kind,url in self.visits if kind!="robots"],[HOME+"later.jpg"])
        final = self.job()
        with patch.object(engine.json, "loads", side_effect=AssertionError("Already imported")):
            final.restore(result,[])
        self.assertEqual(final.snapshot()["image_remaining"],0)

    def test_hash_legacy_files_only_when_a_length_matches(self):
        stored = [jpg("coffee"),jpg("portrait"),jpg("camera")]
        saved = [HOME+f"saved{i}.jpg" for i in range(len(stored))]
        self.assertEqual(len(set(len(r.data) for r in stored)),3)
        with closing(sqlite3.connect(self.root/"index.sqlite")) as db, db:
            db.executescript(engine.SCHEMA)
            db.execute("INSERT INTO pages(url,links,images) VALUES(?,?,?)",
                       (HOME,"[]",json.dumps(saved+[HOME+"fresh.jpg",HOME+"same.jpg"])))
            for i,(url,photo) in enumerate(zip(saved,stored),1):
                db.execute("INSERT INTO photos(url,page,ext,bytes) VALUES(?,?,?,?)",
                           (url,HOME,"jpg",len(photo.data)))
                (self.root/f"{i}.jpg").write_bytes(photo.data)
        reads = []
        original_digest = engine.hashlib.file_digest
        def watch(file,algo):
            reads.append(Path(file.name).name)
            return original_digest(file,algo)
        def fresh():
            self.assertEqual(reads,[])
            return jpg("rocket")
        def same():
            self.assertEqual(reads,[])
            return stored[1]
        self.routes.update({HOME+"fresh.jpg":fresh,HOME+"same.jpg":same})
        with patch.object(engine.hashlib,"file_digest",watch):
            job=self.job()
            job.restore({"mapping_done":True},[])
            job.start(resume=True)
            status=self.finish(job)
        self.assertEqual(status["reused"],3)
        self.assertEqual(status["photos"],4)
        self.assertEqual(reads,["2.jpg"])
        with closing(job.connection()) as db, db:
            self.assertEqual({r[0] for r in db.execute("SELECT url FROM digests")}, {saved[1],HOME+"fresh.jpg"})
            db.execute("INSERT INTO pages(url,links,images) VALUES(?,?,?)",
                       (HOME+"later","[]",json.dumps([HOME+"same-again.jpg"])))
        self.routes[HOME+"same-again.jpg"] = stored[1]
        with patch.object(engine.hashlib,"file_digest",side_effect=AssertionError("Digests must persist")):
            resumed=self.job()
            resumed.restore(status,[])
            resumed.start(resume=True)
            self.assertEqual(self.finish(resumed)["photos"],4)

    def test_review_resume(self):
        self.routes.update({HOME:html('<img src="one.jpg"><img src="two.jpg">'),
                            HOME+"one.jpg":jpg("coffee"),HOME+"two.jpg":jpg("camera")})
        job=self.job()
        job.start()
        self.finish(job)
        self.visits.clear()
        decode=engine.decode
        def first_only(*args):
            job.control.stop()
            return decode(*args)
        with patch.object(engine,"decode",first_only):
            job.start(review=True)
            state=self.finish(job,"stopped")
        resumed=self.job()
        resumed.restore(state,[],review=True)
        self.assertEqual(resumed.snapshot()["image_remaining"],1)
        with patch.object(engine,"decode",wraps=decode) as opened:
            resumed.start(review=True,resume=True)
            state=self.finish(resumed)
            self.assertEqual(opened.call_count,1)
        self.assertEqual(state["review"],2)
        self.assertEqual(self.visits,[])


if __name__=="__main__":
    unittest.main()
