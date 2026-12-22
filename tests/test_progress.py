"""Regression tests for progress accounting. No listeners or live HTTP."""

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app
import crawler
import engine


SITE = "https://gallery.example/"
LOCAL = "http://127.0.0.1"
from PIL import Image
sample = io.BytesIO()
Image.new("RGB", (72, 72), "teal").save(sample, "JPEG")
PHOTO = sample.getvalue()


def html(contents):
    return crawler._Reply(200, "text/html", contents.encode())


class Progress(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(crawler._Session, "request", self.request))
        self.enterContext(patch.object(crawler.socket, "getaddrinfo", side_effect=AssertionError("Offline only")))
        self.state = app.State(SITE)
        self.client = app.create_app(self.state).test_client()
        self.routes = {SITE+"robots.txt": crawler._Reply(404)}
        self.release = threading.Event()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.release.set()
        if self.state.job:
            self.state.job.control.stop()
            if self.state.job.thread:
                self.state.job.thread.join(10)
            self.state.job.temp.cleanup()

    def request(self, url, kind):
        result = self.routes[url]
        return result() if callable(result) else result

    def job(self, **kwargs):
        settings = dict(url=SITE, max_pages=0, max_images=0, external_images=False,
                        use_extra_parser=False, workers=1, delay=0)
        self.state.job = engine.Job({**settings, **kwargs}, None)
        return self.state.job

    def status(self):
        with self.client.get("/api/status", base_url=LOCAL) as response:
            self.assertEqual(response.status_code, 200)
            return response.get_json()

    def action(self, action):
        with self.client.post("/api/action/"+action, base_url=LOCAL,
                              headers={"X-FrameScout":"1"}) as response:
            self.assertEqual(response.status_code, 200)

    def finish(self, phase="complete"):
        self.state.job.thread.join(10)
        status = self.status()
        self.assertFalse(status["running"])
        self.assertEqual(status["phase"], phase, status)
        return status

    def test_analysis_backlog_duplicates_and_errors(self):
        self.assertEqual(self.status()["image_remaining"], 0)
        job = self.job()
        self.assertIsNone(self.status()["eta_seconds"])
        self.routes.update({
            SITE:html('<a href="/detail">detail</a>'),
            SITE+"detail":html('<img src="err.jpg"><img src="invalid.jpg"><img src="good.jpg">'
                               '<img src="copy.jpg"><img src="good.jpg"><img src="https://else.example/a.jpg">'),
            SITE+"good.jpg":crawler._Reply(200,"image/jpeg",PHOTO),
            SITE+"copy.jpg":crawler._Reply(200,"image/jpeg",PHOTO),
            SITE+"invalid.jpg":crawler._Reply(200,"image/jpeg",b"bad"),
            SITE+"err.jpg":crawler._Reply(404),
        })
        entered = threading.Event()
        analyze = engine.analyze
        def delayed(data, matcher):
            if data == PHOTO:
                entered.set()
                self.assertTrue(self.release.wait(8))
            return analyze(data, matcher)
        with patch.object(engine, "analyze", delayed):
            job.start()
            self.assertTrue(entered.wait(5))
            for _ in range(120):
                current = self.status()
                if current["image_done"] == 3:
                    break
                time.sleep(.01)
            self.assertEqual(current["current_page"], SITE+"detail")
            self.assertTrue(current["mapping_done"])
            self.assertEqual(current["requests"],4)
            self.assertEqual(current["image_total"],4)
            self.assertEqual(current["image_done"],3)
            self.assertEqual(current["image_remaining"],1)
            self.assertEqual(current["photos"],0)
            self.assertGreater(current["eta_seconds"],0)
            self.assertGreater(current["rate"],0)
            self.action("pause")
            self.assertIsNone(self.status()["eta_seconds"])
            self.action("resume")
            self.assertGreater(self.status()["eta_seconds"],0)
            self.release.set()
            result = self.finish()
        self.assertEqual(result["image_done"],4)
        self.assertEqual(result["image_remaining"],0)
        self.assertEqual(result["eta_seconds"],0)
        self.assertEqual(result["skipped"],3)
        self.assertEqual(result["photos"],1)
        job.start(review=True)
        reviewed = self.finish()
        self.assertEqual(reviewed["image_done"],1)
        self.assertEqual(reviewed["image_total"],1)
        self.assertEqual(reviewed["current_page"],SITE+"detail")
        self.assertEqual(reviewed["review"],1)

    def test_queue_cap_and_running_requests(self):
        job = self.job(max_images=5, workers=3)
        started = threading.Event()
        def wait_image():
            started.set()
            self.assertTrue(self.release.wait(5))
            return crawler._Reply(404)
        self.routes[SITE] = html("".join(f'<img src="/x{i}.jpg">' for i in range(20)))
        self.routes.update({SITE+f"x{i}.jpg":wait_image for i in range(5)})
        job.start()
        self.assertTrue(started.wait(5))
        status = self.status()
        self.assertTrue(status["mapping_done"])
        self.assertEqual(status["image_total"],5)
        self.assertEqual(status["image_done"],0)
        self.assertEqual(status["image_remaining"],5)
        self.assertIsNone(status["eta_seconds"])
        self.assertLessEqual(status["requests"],3)
        self.release.set()
        done = self.finish()
        self.assertEqual(done["requests"],5)
        self.assertEqual(done["image_done"],5)
        self.assertEqual(done["image_total"],5)
        self.assertEqual(done["image_remaining"],0)

    def test_mapping_and_stop(self):
        job = self.job()
        entered = threading.Event()
        def second():
            entered.set()
            self.assertTrue(self.release.wait(5))
            return html("")
        self.routes[SITE] = html('<img src="/unused.jpg"><a href="/two">more</a>')
        self.routes[SITE+"unused.jpg"] = crawler._Reply(404)
        self.routes[SITE+"two"] = second
        job.start()
        self.assertTrue(entered.wait(5))
        status = self.status()
        self.assertFalse(status["mapping_done"])
        self.assertTrue(status["eta_estimate"])
        self.assertEqual(status["image_done"],1)
        self.action("stop")
        self.release.set()
        self.assertIsNone(self.finish("stopped")["eta_seconds"])

    def test_failed_start(self):
        self.routes[SITE] = crawler._Reply(403)
        self.job().start()
        status = self.finish("failed")
        self.assertIsNone(status["eta_seconds"])
        self.assertFalse(status["mapping_done"])
        self.assertEqual(status["image_done"],0)

    def test_rolling_throughput_ignores_paused_time(self):
        with patch.object(engine, "time") as clock:
            clock.monotonic.return_value = 100
            job = self.job()
            job.data.update(phase="scanning",image_total=25)
            with patch.object(job, "active", return_value=True):
                clock.monotonic.return_value = 110
                for _ in range(5):
                    job.finished_image()
                self.assertEqual(job.snapshot()["eta_seconds"],40)
                self.assertEqual(job.snapshot()["rate"],30)
                job.control.pause()
                clock.monotonic.return_value = 710
                self.assertIsNone(job.snapshot()["eta_seconds"])
                job.control.resume()
                self.assertEqual(job.snapshot()["eta_seconds"],40)
                clock.monotonic.return_value = 771
                self.assertEqual(job.snapshot()["rate"],0)
                self.assertIsNone(job.snapshot()["eta_seconds"])

    def test_complete_compact_graph(self):
        job = self.job()
        with closing(job.connection()) as db:
            for i in reversed(range(340)):
                db.execute("INSERT INTO pages(id,url,links,image_count) VALUES(?,?,?,?)",
                           (2*i+1, SITE+str(i), json.dumps([SITE+str((i+1)%340),SITE+"unmapped"]),i))
            db.commit()
        with self.client.get("/api/list/network",base_url=LOCAL) as page:
            self.assertEqual(len(page.get_json()),300)
        with self.client.get("/api/list/network?full=1",base_url=LOCAL) as page:
            nodes = page.get_json()["nodes"]
            self.assertEqual(len(nodes),340)
            self.assertEqual(nodes[0],[SITE+"0",0,[1]])
            self.assertEqual(nodes[299],[SITE+"299",299,[300]])
            self.assertEqual(nodes[-1],[SITE+"339",339,[0]])


if __name__ == "__main__":
    unittest.main()
